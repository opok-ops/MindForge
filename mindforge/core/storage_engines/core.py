"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    EncryptedBlob,
    EncryptionEngine,
    Importance,
    List,
    MAX_CONTENT_LEN,
    MemoryEntry,
    MemoryLayer,
    MemoryType,
    Optional,
    Path,
    PrivacyLevel,
    _ENTRY_CACHE_TTL,
    _ENUM_DOWNGRADE_MEMO,
    _XSS_RE,
    _sanitize_html,
    _validate_content_len,
    _with_rollback,
    _with_write_gate,
    json,
    logger,
    math,
    os,
    sqlite3,
    threading,
    time,
    uuid,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


def _is_network_fs(path: Path) -> bool:
    """动态转发到 storage._is_network_fs，保持对 storage 模块属性 patch 的兼容。"""
    from mindforge.core import storage as _storage_mod
    return _storage_mod._is_network_fs(path)


class CoreStorageMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    @property
    def encryption(self) -> Optional[EncryptionEngine]:
        """当前加密引擎（只读属性语义；写入统一走 _set_encryption）。"""
        return getattr(self, "_encryption_engine", None)


    @encryption.setter
    def encryption(self, engine: Optional[EncryptionEngine]) -> None:
        # v6.7.6 F12：兼容存量 `storage.encryption = engine` 写法，但把
        # 所有写入收敛到单点 setter，避免绕过写闸与缓存清空。
        self._set_encryption(engine)


    def _set_encryption(self, engine: Optional[EncryptionEngine]) -> None:
        """v6.7.6 F12：引擎切换唯一入口——写闸内切换并清空缓存。"""
        with self._write_gate:
            self._encryption_engine = engine
            # v6.9.29：同步 encrypted 布尔标志，避免经 setter 置空/更换引擎后
            # self.encrypted 残留旧值导致加解密分支不一致。
            self.encrypted = engine is not None
            if hasattr(self, "_memory_cache"):
                self._memory_cache.clear()


    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._conn_local, "conn", None)
        if conn is None:
            # v6.9.27 Y3：网络文件系统 fail-closed 开关——显式设置环境变量后
            # 拒绝在不可靠网络 FS 上打开 SQLite（即使 WAL 降级 DELETE 也不安全）。
            _net_fs = _is_network_fs(self.db_path)
            if _net_fs and os.environ.get(
                    "MINDFORGE_FAIL_ON_NETWORK_FS", "").strip().lower() in (
                    "1", "true", "yes", "on"):
                raise RuntimeError(
                    "数据库位于网络文件系统，且 MINDFORGE_FAIL_ON_NETWORK_FS=1，"
                    "fail-closed 拒绝打开。请将数据库放到本地磁盘或关闭该开关。")
            # v6.6.1 修复（缺陷 #5）：开启 check_same_thread=False——
            # 连接本身仍按线程局部使用，但 close()/checkpoint 兜底需要
            # 从其他线程关闭遗留连接；默认 True 时跨线程 close 必抛
            # ProgrammingError 被 _close_conns 吞掉，v6.5.7 的"关遗留
            # 连接"修复实际无效（Windows WinError 32 文件锁仍在）。
            # 跨线程 close 已用 _access_lock 串行化（见 _close_conns）。
            conn = sqlite3.connect(str(self.db_path), timeout=10.0,
                                   check_same_thread=False)
            # v6.5.7：注册到全连接表（弱引用，GC 后自动消失）——
            # close() 时可关闭其他线程遗留连接。Windows 上未关的
            # sqlite 连接会锁住文件（WinError 32），临时目录清理
            # 直接炸；Linux 无文件锁所以此前从未暴露。
            # v6.7.6 F21：注册段与 _close_conns 的注销段共用 _access_lock，
            # 消除 check-then-act 竞态；连接创建/PRAGMA 仍留在锁外（无 IO 放大）。
            with self._access_lock:
                try:
                    # v6.6.1 修复（缺陷 #5 续）：sqlite3.Connection 不支持弱
                    # 引用（TypeError: cannot create weak reference to
                    # 'sqlite3.Connection'），旧 WeakSet 注册被本 except 静默
                    # 吞掉，_all_conns 从未有成员——v6.5.7 的"关遗留连接"在
                    # 注册层就无效。改为强引用集合；_close_conns 关闭后统一
                    # clear，不泄漏。
                    if not hasattr(self, "_all_conns"):
                        self._all_conns = set()
                    if not hasattr(self, "_conn_owners"):
                        self._conn_owners = {}
                    self._all_conns.add(conn)
                    # v6.6.1：记录属主线程——_close_conns 只关属主已死亡的
                    # 遗留连接，绝不从外部关闭存活线程正在使用的连接
                    # （实测会触发 SQLite 原生层 access violation）。
                    # v6.6.4（缺陷 #10）：存 Thread 对象而非 ident——pthread
                    # handle 复用会让死线程 ident 撞上新线程（实测 5 连发全
                    # 同），ident 判活系统性误判；is_alive() 与复用无关。
                    self._conn_owners[id(conn)] = threading.current_thread()
                except Exception:
                    pass
            conn.row_factory = sqlite3.Row
            # v5.5.7 安全加固：网络文件系统不支持 WAL，检测后降级
            if _net_fs:
                import warnings
                _net_msg = (
                    "Database path appears to be on a network filesystem; "
                    "using DELETE journal mode (WAL not supported on network FS, "
                    "may cause SIGBUS crashes). Place the database on a local disk "
                    "for optimal performance and stability."
                )
                logger.warning(_net_msg)
                warnings.warn(_net_msg, RuntimeWarning, stacklevel=2)
                conn.execute("PRAGMA journal_mode=DELETE")
            else:
                conn.execute("PRAGMA journal_mode=WAL")
                # v6.4.3 fix: WAL 配套 synchronous=NORMAL（SQLite 官方推荐
                # 组合）。v6.4.2 文档宣称了该优化但代码从未落地——本补丁
                # 将其补齐：WAL+NORMAL 下 commit 免逐次 fsync，挂账批量
                # 落库（search 尾事务）不再付 fsync 代价。
                # 注意：synchronous 是 per-connection 参数，必须在每个
                # 新连接创建时设置，仅在 WAL 分支生效；网络 FS 降级
                # DELETE journal 的分支维持默认 FULL（远程盘耐久性语义
                # 从严，不做削弱）。
                conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            self._conn_local.conn = conn
        return conn


    def _init_db(self):
        # v6.7.6 F1/R-A1：new_db 在连接打开前由 __init__ 判定并保存；
        # 此处只读取，绝不事后重算（connect 会创建空文件导致误判）。
        new_db = getattr(self, "_is_new_db", not Path(self.db_path).exists())
        conn = self._get_conn()
        # Y6：executescript 会先隐式 COMMIT 破坏事务原子性——改用
        # 显式 BEGIN/COMMIT 逐条执行 DDL（失败整体回滚）。
        if conn.in_transaction:
            conn.commit()
        _ddl_sql = """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                content TEXT,
                ciphertext BLOB,
                nonce BLOB,
                salt BLOB,
                category TEXT DEFAULT 'general',
                tags TEXT DEFAULT '[]',
                privacy TEXT DEFAULT 'INTERNAL',
                importance TEXT DEFAULT 'MEDIUM',
                memory_type TEXT DEFAULT 'text',
                layer TEXT DEFAULT 'short_term',
                source_session TEXT DEFAULT '',
                source_agent TEXT DEFAULT '',
                created_at REAL,
                updated_at REAL,
                last_accessed_at REAL,
                access_count INTEGER DEFAULT 0,
                consolidation_count INTEGER DEFAULT 0,
                forgetting_score REAL DEFAULT 0.0,
                strength REAL DEFAULT 1.0,
                starred INTEGER DEFAULT 0,
                pinned INTEGER DEFAULT 0,
                valid_from REAL DEFAULT 0,
                valid_to REAL DEFAULT 0,
                metadata TEXT DEFAULT '{}',
                encrypted INTEGER DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_category ON memories(category);
            CREATE INDEX IF NOT EXISTS idx_privacy ON memories(privacy);
            CREATE INDEX IF NOT EXISTS idx_layer ON memories(layer);
            CREATE INDEX IF NOT EXISTS idx_importance ON memories(importance);
            CREATE INDEX IF NOT EXISTS idx_created_at ON memories(created_at);
            CREATE INDEX IF NOT EXISTS idx_memory_type ON memories(memory_type);
            CREATE INDEX IF NOT EXISTS idx_starred ON memories(starred);
            CREATE INDEX IF NOT EXISTS idx_pinned ON memories(pinned);

            -- 记忆关联（v5.2.5 新增）
            CREATE TABLE IF NOT EXISTS memory_links (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                target_id TEXT NOT NULL,
                link_type TEXT DEFAULT 'related',
                note TEXT DEFAULT '',
                created_at REAL,
                UNIQUE(source_id, target_id)
            );
            CREATE INDEX IF NOT EXISTS idx_link_source ON memory_links(source_id);
            CREATE INDEX IF NOT EXISTS idx_link_target ON memory_links(target_id);
            CREATE INDEX IF NOT EXISTS idx_link_type ON memory_links(link_type);

            -- 记忆版本历史（v5.2.7 新增）
            CREATE TABLE IF NOT EXISTS memory_versions (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                version_number INTEGER NOT NULL,
                content TEXT NOT NULL,
                category TEXT,
                tags TEXT,
                importance TEXT,
                actor TEXT DEFAULT '',
                changed_at REAL,
                FOREIGN KEY (memory_id) REFERENCES memories(id),
                UNIQUE(memory_id, version_number)
            );
            CREATE INDEX IF NOT EXISTS idx_versions_memory_id ON memory_versions(memory_id);
            CREATE INDEX IF NOT EXISTS idx_versions_changed_at ON memory_versions(changed_at);

            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                content, category, tags,
                content='',
                tokenize='trigram'
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id TEXT PRIMARY KEY,
                action TEXT,
                memory_id TEXT,
                actor TEXT,
                session_id TEXT,
                privacy_level TEXT,
                timestamp REAL,
                details TEXT DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_audit_memory ON audit_log(memory_id);
            CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp);

            CREATE TABLE IF NOT EXISTS knowledge_graph (
                id TEXT PRIMARY KEY,
                entity TEXT,
                entity_type TEXT,
                description TEXT,
                metadata TEXT DEFAULT '{}',
                created_at REAL
            );

            CREATE TABLE IF NOT EXISTS graph_relations (
                id TEXT PRIMARY KEY,
                from_entity TEXT,
                to_entity TEXT,
                relation_type TEXT,
                weight REAL DEFAULT 1.0,
                memory_ids TEXT DEFAULT '[]',
                metadata TEXT DEFAULT '{}',
                created_at REAL
            );

            CREATE INDEX IF NOT EXISTS idx_kg_entity ON knowledge_graph(entity);
            CREATE INDEX IF NOT EXISTS idx_relation_from ON graph_relations(from_entity);
            CREATE INDEX IF NOT EXISTS idx_relation_to ON graph_relations(to_entity);

            -- AI 短剧记忆模块（v5.2.1 新增）
            CREATE TABLE IF NOT EXISTS drama_series (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                genre TEXT DEFAULT 'other',
                total_episodes INTEGER DEFAULT 0,
                current_episode INTEGER DEFAULT 0,
                status TEXT DEFAULT 'planned',
                platform TEXT DEFAULT '',
                rating REAL DEFAULT 0.0,
                description TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                cover_url TEXT DEFAULT '',
                metadata TEXT DEFAULT '{}',
                created_at REAL,
                updated_at REAL,
                last_watched_at REAL DEFAULT 0.0
            );
            CREATE INDEX IF NOT EXISTS idx_drama_genre ON drama_series(genre);
            CREATE INDEX IF NOT EXISTS idx_drama_status ON drama_series(status);
            CREATE INDEX IF NOT EXISTS idx_drama_rating ON drama_series(rating);

            CREATE TABLE IF NOT EXISTS drama_scenes (
                id TEXT PRIMARY KEY,
                drama_id TEXT NOT NULL,
                episode INTEGER DEFAULT 0,
                scene_number INTEGER DEFAULT 0,
                title TEXT DEFAULT '',
                content TEXT DEFAULT '',
                location TEXT DEFAULT '',
                time_of_day TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                metadata TEXT DEFAULT '{}',
                created_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_scene_drama ON drama_scenes(drama_id);
            CREATE INDEX IF NOT EXISTS idx_scene_episode ON drama_scenes(episode);

            CREATE TABLE IF NOT EXISTS drama_characters (
                id TEXT PRIMARY KEY,
                drama_id TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT DEFAULT 'supporting',
                actor TEXT DEFAULT '',
                description TEXT DEFAULT '',
                personality TEXT DEFAULT '',
                avatar_url TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                metadata TEXT DEFAULT '{}',
                created_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_char_drama ON drama_characters(drama_id);
            CREATE INDEX IF NOT EXISTS idx_char_name ON drama_characters(name);

            CREATE TABLE IF NOT EXISTS drama_lines (
                id TEXT PRIMARY KEY,
                drama_id TEXT NOT NULL,
                scene_id TEXT DEFAULT '',
                character_id TEXT DEFAULT '',
                character_name TEXT DEFAULT '',
                line_text TEXT NOT NULL,
                context TEXT DEFAULT '',
                episode INTEGER DEFAULT 0,
                timestamp TEXT DEFAULT '',
                is_classic INTEGER DEFAULT 0,
                memory_id TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                metadata TEXT DEFAULT '{}',
                created_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_line_drama ON drama_lines(drama_id);
            CREATE INDEX IF NOT EXISTS idx_line_character ON drama_lines(character_id);
            CREATE INDEX IF NOT EXISTS idx_line_classic ON drama_lines(is_classic);

            -- 记忆笔记/批注（v5.2.4 新增）
            CREATE TABLE IF NOT EXISTS memory_notes (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                content TEXT NOT NULL,
                author TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                created_at REAL,
                updated_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_note_memory ON memory_notes(memory_id);
            CREATE INDEX IF NOT EXISTS idx_note_author ON memory_notes(author);

            -- 记忆模板（v5.2.4 新增）
            CREATE TABLE IF NOT EXISTS memory_templates (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                content_template TEXT NOT NULL,
                category TEXT DEFAULT 'general',
                tags TEXT DEFAULT '[]',
                importance TEXT DEFAULT 'MEDIUM',
                layer TEXT DEFAULT 'short_term',
                description TEXT DEFAULT '',
                use_count INTEGER DEFAULT 0,
                created_at REAL,
                updated_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_template_name ON memory_templates(name);
            CREATE INDEX IF NOT EXISTS idx_template_category ON memory_templates(category);

            -- 复习计划（v5.2.4 新增）
            CREATE TABLE IF NOT EXISTS review_schedules (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                scheduled_at REAL NOT NULL,
                interval_days REAL DEFAULT 1.0,
                review_count INTEGER DEFAULT 0,
                last_reviewed_at REAL DEFAULT 0.0,
                status TEXT DEFAULT 'pending',
                created_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_schedule_memory ON review_schedules(memory_id);
            CREATE INDEX IF NOT EXISTS idx_schedule_status ON review_schedules(status);
            CREATE INDEX IF NOT EXISTS idx_schedule_due ON review_schedules(scheduled_at);

            -- 记忆嵌入向量（v5.4.5 新增：向量检索）
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id TEXT PRIMARY KEY,
                embedding BLOB NOT NULL,
                model_name TEXT DEFAULT '',
                dimension INTEGER DEFAULT 0,
                created_at REAL,
                updated_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_embedding_model ON memory_embeddings(model_name);

            -- 归档记忆（v5.4.6 新增：auto-archive 机制）
            CREATE TABLE IF NOT EXISTS archived_memories (
                id TEXT PRIMARY KEY,
                original_id TEXT NOT NULL,
                content TEXT DEFAULT '',
                category TEXT DEFAULT 'general',
                tags TEXT DEFAULT '[]',
                privacy TEXT DEFAULT 'INTERNAL',
                importance TEXT DEFAULT 'MEDIUM',
                memory_type TEXT DEFAULT 'text',
                layer TEXT DEFAULT 'short_term',
                source_session TEXT DEFAULT '',
                source_agent TEXT DEFAULT '',
                metadata TEXT DEFAULT '{}',
                original_created_at REAL DEFAULT 0,
                original_updated_at REAL DEFAULT 0,
                archived_at REAL DEFAULT 0,
                archived_reason TEXT DEFAULT 'expired'
            );
            CREATE INDEX IF NOT EXISTS idx_archived_layer ON archived_memories(layer);
            CREATE INDEX IF NOT EXISTS idx_archived_category ON archived_memories(category);
            CREATE INDEX IF NOT EXISTS idx_archived_at ON archived_memories(archived_at);
            -- v6.0.0: 记忆演变记录（保留旧版本 + 讲清楚为什么变了）
            CREATE TABLE IF NOT EXISTS memory_evolutions (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                from_version INTEGER DEFAULT 0,
                to_version INTEGER DEFAULT 0,
                from_preview TEXT DEFAULT '',
                to_preview TEXT DEFAULT '',
                reason TEXT DEFAULT '',
                category TEXT DEFAULT '',
                actor TEXT DEFAULT '',
                created_at REAL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_evolutions_memory ON memory_evolutions(memory_id);
            CREATE INDEX IF NOT EXISTS idx_evolutions_created ON memory_evolutions(created_at);
        """
        try:
            conn.execute("BEGIN")
            for _stmt in self._split_sql_statements(_ddl_sql):
                conn.execute(_stmt)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        # v5.5.2 migration: add expires_at column for TTL support
        try:
            conn.execute("ALTER TABLE memories ADD COLUMN expires_at REAL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_expires_at ON memories(expires_at)")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

        # v5.7.6 migration: add valid_from/valid_to columns for bi-temporal facts
        try:
            conn.execute("ALTER TABLE memories ADD COLUMN valid_from REAL DEFAULT 0")
            conn.execute("ALTER TABLE memories ADD COLUMN valid_to REAL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_valid_to ON memories(valid_to)")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # columns already exist

        # v6.7.6 F1 + v6.9.27 Y1：版本表始终确保存在。
        # - 全新库：先成功执行 0002 迁移脚本，再同事务盖章 schema_version=2
        #   （不再先盖章后迁移导致迁移失败却留下 2 的假版本）；
        # - 已盖章 >=2 的库：直接跳过 0002，避免每次打开无条件重跑迁移；
        # - 未盖章存量旧库（version < 2 且非 new_db）：幂等执行 0002 双保险
        #   补齐 archived_memories 密文列，保留真实 schema_version 不变，
        #   由 doctor / migrate_to_latest() 如实报告与显式升级。
        if conn.in_transaction:
            conn.commit()
        try:
            conn.execute("BEGIN")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_version (
                    id INTEGER PRIMARY KEY,
                    value INTEGER NOT NULL
                )
            """)
            _vrow = conn.execute(
                "SELECT value FROM schema_version WHERE id = 1").fetchone()
            _cur_ver = int(_vrow[0]) if _vrow else 0
            if _cur_ver < self._LATEST_DB_VERSION:
                self._execute_sql_resource(conn, "0002_v676.up.sql", "up")
                if new_db:
                    conn.execute(
                        "INSERT OR REPLACE INTO schema_version (id, value) VALUES (1, ?)",
                        (self._LATEST_DB_VERSION,),
                    )
            # Y2：fts5vocab 虚表统一在初始化/迁移阶段创建，读路径不再 DDL
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts_v "
                "USING fts5vocab('memory_fts', 'row')")
            # O12：密钥代际计数器初始默认 '1'
            conn.execute(
                "INSERT OR IGNORE INTO mindforge_meta(key, value) "
                "VALUES('key_generation', '1')")
            # v6.9.28 R3：加密检索 keyed-hash 盲索引表（仅 HMAC 截断哈希，不落明文词项）
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_blind_index (
                    token_hash TEXT NOT NULL,
                    memory_id TEXT NOT NULL,
                    PRIMARY KEY (token_hash, memory_id)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_blind_index_mid "
                "ON memory_blind_index(memory_id)")
            conn.commit()
        except Exception:
            conn.rollback()
            raise


    @staticmethod
    def _strip_control(text: Optional[str]) -> str:
        """v5.4.0 安全加固：过滤控制字符（保留 \\t\\n\\r，过滤 \\x00-\\x1f 和 \\x7f）。
        同时做 str 类型强制，非字符串转空串。"""
        if text is None:
            return ""
        if not isinstance(text, str):
            text = str(text)
        out_chars = []
        for c in text:
            cp = ord(c)
            if cp >= 0x20 and cp != 0x7F:
                out_chars.append(c)
            elif c in "\n\r\t":
                out_chars.append(c)
        return "".join(out_chars)


    @staticmethod
    def _sanitize_tags(tags: Optional[List[Any]],
                       max_tag_len: int = 64,
                       max_tags: int = 64) -> List[str]:
        """v5.4.0 安全加固：tags 列表清洗——类型强制 + 控制字符过滤 + 长度限制 + 去重。"""
        if tags is None:
            return []
        # 只接受 list/tuple/set/frozenset；其他（str、dict 等）直接返回空防误转
        if isinstance(tags, str):
            return []
        if not isinstance(tags, (list, tuple, set, frozenset)):
            return []
        tags_list = list(tags)
        seen: set[str] = set()
        cleaned: list[str] = []
        for t in tags_list:
            if t is None:
                continue
            s = StorageEngine._strip_control(str(t)).strip()
            s = _XSS_RE.sub("", s)  # v5.4.8 安全修复：tags HTML 消毒
            if not s:
                continue
            if len(s) > max_tag_len:
                s = s[:max_tag_len]
            if s in seen:
                continue
            seen.add(s)
            cleaned.append(s)
            if len(cleaned) >= max_tags:
                break
        return cleaned


    @staticmethod
    def _sanitize_metadata(metadata: Optional[Dict[str, Any]],
                           max_depth: int = 5,
                           max_string_len: int = 2000) -> Dict[str, Any]:
        """v5.4.0 安全加固：metadata 递归清洗——控制字符过滤 + 深度限制 + 字符串长度限制。"""
        if metadata is None:
            return {}
        if not isinstance(metadata, dict):
            return {}

        def _sanitize(v, depth):
            if depth > max_depth:
                return None
            if v is None:
                return None
            if isinstance(v, bool):
                return v
            if isinstance(v, int):
                return v if abs(v) <= 2**63 else int(v // 2)
            if isinstance(v, float):
                if math.isnan(v) or math.isinf(v):
                    return None  # NaN/Inf JSON 不可序列化，剔除
                return v
            if isinstance(v, str):
                s = StorageEngine._strip_control(v)
                s = _XSS_RE.sub("", s)  # v5.4.8 安全修复：metadata HTML 消毒
                if len(s) > max_string_len:
                    s = s[:max_string_len]
                # 全空白字符串返回空串而非 None（用户可能存空格占位）
                return s
            if isinstance(v, (list, tuple, set, frozenset)):
                out = []
                for item in list(v)[:256]:
                    cleaned = _sanitize(item, depth + 1)
                    if cleaned is not None:
                        out.append(cleaned)
                return out
            if isinstance(v, dict):
                out = {}
                for k, val in list(v.items())[:256]:
                    raw_key = StorageEngine._strip_control(str(k))
                    cleaned_key = raw_key.strip()[:128]
                    if not cleaned_key:
                        continue
                    cleaned_val = _sanitize(val, depth + 1)
                    if cleaned_val is not None:
                        out[cleaned_key] = cleaned_val
                return out
            return None

        result = _sanitize(metadata, 0)
        return result if isinstance(result, dict) else {}


    @staticmethod
    def _downgrade_enum(value: Any, enum_cls: type, default: Any) -> Any:
        """v5.4.0 安全加固：枚举值降级——非法值自动降级到默认值。
        同时支持大小写（.value 匹配 / 原始大小写 / .name 匹配）。

        v5.5.4 fix: 兼容双重导入路径导致的枚举类不一致问题。
        当 isinstance() 因不同模块路径加载同名枚举而失败时，
        通过 .value / .name 属性匹配来识别。

        v6.4.2 perf: str 输入路径先查 memo（命中即免逐值遍历匹配）；
        key 含 default，不假设同一 value 恒定同一 default。
        """
        if isinstance(value, str):
            memo = _ENUM_DOWNGRADE_MEMO.setdefault(enum_cls, {})
            hit = memo.get((value, default))
            if hit is not None:
                return hit
            result = StorageEngine._downgrade_enum_slow(value, enum_cls, default)
            memo[(value, default)] = result
            return result
        return StorageEngine._downgrade_enum_slow(value, enum_cls, default)


    @staticmethod
    def _downgrade_enum_slow(value: Any, enum_cls: type, default: Any) -> Any:
        """未命中 memo 时的逐值匹配内核（原 _downgrade_enum 逻辑）。"""
        if isinstance(value, enum_cls):
            return value
        # 兼容双重导入：isinstance 失败但 value 有枚举属性时，用 .value 匹配
        if hasattr(value, 'value') and hasattr(value, 'name'):
            try:
                return enum_cls(value.value)
            except (ValueError, KeyError):
                pass
        if value is None:
            return default
        sval = str(value).strip()
        if not sval:
            return default
        # 处理 "Importance.LOW" → "LOW" 的情况（双重导入 str() 结果）
        if '.' in sval and not sval.startswith('.'):
            parts = sval.split('.')
            if len(parts) == 2:
                sval = parts[-1]
        # 1) value 精确匹配（大小写不敏感）
        for m in enum_cls:
            if m.value.lower() == sval.lower():
                return m
        # 2) name 精确匹配（大小写不敏感）
        try:
            return enum_cls[sval.upper()]
        except KeyError:
            pass
        try:
            return enum_cls[sval]
        except KeyError:
            pass
        return default


    @_with_rollback
    @_with_write_gate
    def add_memory(self,
                   content: str,
                   category: str = "general",
                   tags: Optional[List[str]] = None,
                   privacy: PrivacyLevel = PrivacyLevel.INTERNAL,
                   importance: Importance = Importance.MEDIUM,
                   memory_type: MemoryType = MemoryType.TEXT,
                   layer: MemoryLayer = MemoryLayer.SHORT_TERM,
                   source_session: str = "",
                   source_agent: str = "",
                   starred: bool = False,
                   pinned: bool = False,
                   expires_at: float = 0.0,
                   valid_from: float = 0.0,
                   valid_to: float = 0.0,
                   metadata: Optional[Dict[str, Any]] = None,
                   created_at: Optional[float] = None) -> MemoryEntry:
        """添加记忆

        v5.5.2 新增 expires_at 参数（TTL 过期时间戳，0=永不过期）。
        v5.5.6 新增 pinned 参数（置顶标记）。
        v5.7.6 新增 valid_from/valid_to 参数（bi-temporal 事实有效窗口，0=无边界）。
        v6.9.29 新增可选 created_at（导入历史对话保留原始创建时间戳，含 0.0；
        None 时使用当前时间，非有限数值抛 ValueError）。
        """
        # v5.4.7 修复 L-8：拒绝 None 或空内容
        if content is None:
            raise ValueError("content cannot be None")
        if isinstance(content, str) and not content.strip():
            raise ValueError("content cannot be empty or whitespace-only")
        # v5.3.9 安全加固：内容长度上限防 DoS（超限直接拒绝，不做静默截断）
        # v5.4.1 重构：统一走 _validate_content_len（模块级常量）
        _validate_content_len(content)
        if category and isinstance(category, str) and len(category) > 128:
            category = category[:128]
        if source_agent and isinstance(source_agent, str) and len(source_agent) > 128:
            source_agent = source_agent[:128]
        if source_session and isinstance(source_session, str) and len(source_session) > 128:
            source_session = source_session[:128]

        # v5.4.0 安全加固：控制字符过滤（所有字符串字段 + tags + metadata 递归）
        content = self._strip_control(content)
        content = _sanitize_html(content, max_len=MAX_CONTENT_LEN)  # v5.4.8 P0 修复：XSS 消毒（v6.9.27 O5：不静默截断到 1 万）
        category = self._strip_control(category)
        source_session = self._strip_control(source_session)
        source_agent = self._strip_control(source_agent)
        clean_tags = self._sanitize_tags(tags)
        clean_metadata = self._sanitize_metadata(metadata)

        # v5.4.0 安全加固：枚举值降级（非法值自动降级到默认值）
        importance = self._downgrade_enum(importance, Importance, Importance.MEDIUM)
        privacy = self._downgrade_enum(privacy, PrivacyLevel, PrivacyLevel.INTERNAL)
        layer = self._downgrade_enum(layer, MemoryLayer, MemoryLayer.SHORT_TERM)
        memory_type = self._downgrade_enum(memory_type, MemoryType, MemoryType.TEXT)

        # starred 类型强制
        starred = bool(starred)
        pinned = bool(pinned)

        now = time.time()
        created_ts = now
        if created_at is not None:
            if isinstance(created_at, bool):
                raise ValueError("created_at must be a finite epoch timestamp")
            try:
                created_ts = float(created_at)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(
                    f"created_at must be a finite number, got {created_at!r}") from None
            if not math.isfinite(created_ts):
                raise ValueError("created_at must be finite (not NaN or inf)")
        entry_id = str(uuid.uuid4())

        ciphertext = None
        nonce = None
        salt = None
        stored_content = content

        if self.encrypted and self.encryption:
            blob = self.encryption.encrypt(content)
            ciphertext = blob.ciphertext
            nonce = blob.nonce
            salt = blob.salt
            stored_content = ""

        entry = MemoryEntry(
            id=entry_id,
            content=stored_content,
            category=category,
            tags=clean_tags,
            privacy=privacy,
            importance=importance,
            memory_type=memory_type,
            layer=layer,
            source_session=source_session,
            source_agent=source_agent,
            created_at=created_ts,
            updated_at=now,
            last_accessed_at=now,
            metadata=clean_metadata,
            starred=starred,
            pinned=pinned,
            expires_at=float(expires_at) if expires_at else 0.0,
            valid_from=float(valid_from) if valid_from else 0.0,
            valid_to=float(valid_to) if valid_to else 0.0,
            encrypted=self.encrypted,
            ciphertext=ciphertext,
            nonce=nonce,
            salt=salt,
        )

        conn = self._get_conn()
        conn.execute("""
            INSERT INTO memories (
                id, content, ciphertext, nonce, salt, category, tags,
                privacy, importance, memory_type, layer,
                source_session, source_agent, created_at, updated_at,
                last_accessed_at, access_count, consolidation_count,
                forgetting_score, strength, starred, pinned, metadata, encrypted,
                expires_at, valid_from, valid_to
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            entry.id, entry.content, entry.ciphertext, entry.nonce, entry.salt,
            entry.category, json.dumps(entry.tags, ensure_ascii=False),
            entry.privacy.value, entry.importance.value, entry.memory_type.value,
            entry.layer.value, entry.source_session, entry.source_agent,
            entry.created_at, entry.updated_at, entry.last_accessed_at,
            entry.access_count, entry.consolidation_count,
            entry.forgetting_score, entry.strength, int(entry.starred),
            int(entry.pinned),
            json.dumps(entry.metadata, ensure_ascii=False), int(entry.encrypted),
            entry.expires_at, entry.valid_from, entry.valid_to
        ))

        if not self.encrypted:
            self._sync_fts(conn, entry.id, content, category, clean_tags, mode="insert")

        # v6.7.1 P2：审计 INSERT 并入主写事务（commit=False）——
        # 此前 audit 独立 commit 导致单条 add 2 次 fsync（40k 库探针：
        # 单条 add p50 1.82ms 中 commit 占主导；batch_add 因单事务
        # 0.036ms/条，两者 50 倍差距的根因即此）。审计语义不变：
        # 同事务原子提交，audit 失败仍按 fail-closed 抛异常回滚。
        self._add_audit("add", entry.id, source_agent, source_session,
                        privacy.value, commit=False)

        # v6.7.6 F20：向量写入纳入主事务（commit=False），位于 commit 之前。
        # 此前在 commit 后独立 try/except warning，失败会留下孤立记忆且
        # 永久漏召回；现在任一失败由 @_with_rollback 统一回滚。
        self._store_embedding(entry.id, content, commit=False)
        self._blind_index_sync_tx(conn, [(entry.id, content)])
        conn.commit()

        # v5.5.7 fix: 加密分支入库用空串，但返回值应保留明文 content（与 combined 版本对齐）
        entry.content = content
        return entry


    def get_memory(self, memory_id: str,
                   actor: str = "", session_id: str = "",
                   _batch_access: bool = False,
                   _auto_expire: bool = True) -> Optional[MemoryEntry]:
        """获取记忆

        v5.5.2: 自动过期检查——若 expires_at > 0 且已过期，自动移入回收站并返回 None。
        v5.6.3: 接入 v5.5.5 建立但此前读路径从未使用的 MemoryCache（命中时跳过
        SQL 与行反序列化）；缓存项带 _ENTRY_CACHE_TTL 兜底，写路径主动失效。
        v5.9.0: 参数类型校验——非 str memory_id 报友好 ValueError，替代
        MemoryCache 内部的 unhashable TypeError（"cannot use 'dict' as a dict key"）。
        """
        if not isinstance(memory_id, str):
            raise ValueError(
                f"memory_id 必须是字符串，收到 {type(memory_id).__name__}"
            )
        from dataclasses import asdict

        entry: Optional[MemoryEntry] = None
        cached = self._memory_cache.get(memory_id)
        if isinstance(cached, dict) and "entry" in cached:
            try:
                if time.monotonic() - float(cached.get("ts", 0)) <= _ENTRY_CACHE_TTL:
                    entry = MemoryEntry(**cached["entry"])
            except Exception:
                entry = None

        if entry is None:
            conn = self._get_conn()
            # v5.5.5 fix: 排除回收站记忆
            row = conn.execute(
                "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
                (memory_id,)).fetchone()
            if not row:
                return None

            entry = self._row_to_entry(row)
            try:
                self._memory_cache.set(memory_id, {
                    "entry": asdict(entry), "ts": time.monotonic()})
            except Exception:
                pass

        # v5.5.2: auto-expire check
        # v5.5.3 fix: 使用 UPDATE WHERE 防止并发竞态条件；静默失败避免重复写入
        if (_auto_expire and entry.expires_at and entry.expires_at > 0 and entry.expires_at <= time.time()):
            try:
                now = time.time()
                conn = self._get_conn()
                # v5.6.9 P3 修复：自动过期改 category 前先抓取旧 FTS 值，过期后同步 memory_fts
                old_fts = None
                if not self.encrypted:
                    old_fts = conn.execute(
                        "SELECT rowid, content, category, tags FROM memories WHERE id = ? AND category != 'trash'",
                        (memory_id,)).fetchone()
                result = conn.execute(
                    "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ? AND category != 'trash'",
                    (now, memory_id)
                )
                if result.rowcount > 0:
                    # v5.6.9 P3：与 update() 一致 —— 先删除旧 FTS 条目、再以 trash 重新插入
                    if old_fts is not None:
                        try:
                            conn.execute(
                                "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                                "VALUES('delete', ?, ?, ?, ?)",
                                (old_fts[0], old_fts[1] or "", old_fts[2] or "", old_fts[3] or "[]"))
                        except sqlite3.OperationalError:
                            logger.warning("FTS delete failed on auto-expire %s", memory_id, exc_info=True)
                        try:
                            conn.execute(
                                "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                                (old_fts[0], old_fts[1] or "", "trash", old_fts[3] or "[]"))
                        except sqlite3.OperationalError:
                            logger.warning("FTS insert failed on auto-expire %s", memory_id, exc_info=True)
                    conn.commit()
                    self._add_audit("forget", memory_id, actor, session_id,
                                     entry.privacy.value, details={"reason": "ttl_expired", "expires_at": entry.expires_at})
                else:
                    # 已被其他线程/进程处理，无需重复操作
                    pass
                self._memory_cache.invalidate(memory_id)
                self._access_pending.pop(memory_id, None)
                self._access_last_flush.pop(memory_id, None)
            except Exception as e:
                logger.error("auto-expire failed for %s: %s", memory_id, e)
                # 过期失败时仍返回原始记忆，避免数据不一致
                self._update_access(entry, actor, session_id)
                return entry
            return None

        self._update_access(entry, actor, session_id,
                            _batch=_batch_access)
        return entry


    def get_memories_by_ids(self, memory_ids: List[str]) -> List[Optional[MemoryEntry]]:
        """批量获取记忆（单次查询，避免 N+1）

        不做自动过期检查（批量场景下过期处理由调用方决定），
        不更新 access 记录（避免批量查询打满 DB 写入）。
        """
        if not memory_ids:
            return []
        conn = self._get_conn()
        placeholders = ",".join("?" * len(memory_ids))
        rows = conn.execute(
            f"SELECT * FROM memories WHERE id IN ({placeholders}) AND category != 'trash'",
            memory_ids
        ).fetchall()
        entry_map = {}
        for row in rows:
            try:
                entry = self._row_to_entry(row)
                # v6.6.1 修复（缺陷 #2）：批量读取路径同样不解密——
                # expand_context 等调用方拿到 content=''。与 search 路径
                # 对齐，加密条目解密回填（未加密条目恒等返回）。
                if getattr(entry, "encrypted", False) and not entry.content:
                    entry.content = self.decrypt_content(entry)
                entry_map[entry.id] = entry
            except Exception:
                pass
        return [entry_map.get(mid) for mid in memory_ids]


    def decrypt_content(self, entry: MemoryEntry) -> str:
        """解密记忆内容

        v6.7.6 F12：解密始终使用当前 ``self.encryption``。引擎会在 rekey
        写闸内切换（``_set_encryption``），切换由 ``_write_gate`` 串行化并
        同步清空缓存；因此解密看到的引擎与库中密文状态一致，不会出现
        「用新引擎去解旧密文」的窗口。

        P1-6 修复：重建 EncryptedBlob 时补齐 ``kdf_params``。此前丢弃该字段，
        导致密文级 KDF 参数版本化信息在解密路径上被抹掉（v5.6.0 设计的
        「旧密文用旧 KDF 参数解密」能力失效）。缺失时回退到当前引擎参数。
        """
        if not entry.encrypted or not self.encryption:
            return entry.content

        if entry.ciphertext and entry.nonce and entry.salt:
            entry_kdf = getattr(entry, "kdf_params", None)
            blob = EncryptedBlob(
                ciphertext=entry.ciphertext,
                nonce=entry.nonce,
                salt=entry.salt,
                kdf_params=entry_kdf or self.encryption.kdf_params,
            )
            return self.encryption.decrypt(blob)
        return entry.content


    def _plaintext_for_index(self, entry: MemoryEntry) -> str:
        """返回用于进程内检索（TF-IDF 水合 / fuzzy 打分）的明文。

        v5.6.6 P2 修复（v5.5.7 遗留）：非加密条目直接返回 content；加密条目用
        当前 ``self.encryption``（rekey 时由写闸串行切换）在内存中解密。
        明文仅用于进程内
        索引，调用方不得写入磁盘或 FTS5（保持磁盘静态加密）。解密失败
        （密钥不符/密文损坏）返回空串，由调用方跳过该条。
        """
        if not getattr(entry, "encrypted", False):
            return entry.content or ""
        if not self.encryption:
            return ""
        try:
            return self.decrypt_content(entry) or ""
        except Exception:
            logger.warning("记忆 %s 解密失败，内存检索跳过", entry.id)
            return ""


    def get_indexable_documents(self, limit: int = 100000,
                                offset: int = 0) -> Dict[str, str]:
        """返回可索引的 {memory_id: content} 映射（v5.2.8 新增）

        用于 IndexEngine 在新进程启动时水合 TF-IDF 内存索引，
        修复 CLI 跨进程搜索不到历史记忆的问题。
        跳过回收站。加密条目在内存中解密后返回（明文仅驻留进程内存，不写盘）。

        Args:
            limit: 最大加载条数（安全上限）
            offset: 按 created_at DESC 跳过的条数，默认 0 保持旧行为

        Returns:
            {memory_id: content} 字典
        """
        conn = self._get_conn()
        # v6.7.6 F19：默认 limit/offset 与 v6.7.5 一致（最新 10 万条）；
        # 超出部分不再静默丢失，而是记录 warning + 暴露 is_hydration_truncated()。
        safe_limit = max(0, int(limit))
        safe_offset = max(0, int(offset))
        total = int(conn.execute(
            "SELECT COUNT(*) FROM memories WHERE category != 'trash'"
        ).fetchone()[0])
        loaded = min(safe_limit, max(0, total - safe_offset))
        if safe_offset + loaded < total:
            self._hydration_truncated = True
            logger.warning(
                "索引水化截断：总计 %d 条，本次仅加载 %d..%d；"
                "更老记忆需分页或依赖 FTS/fuzzy（加密库 FTS 为空，"
                "截断会真实丢失老记忆召回）",
                total, safe_offset, safe_offset + loaded)
        else:
            self._hydration_truncated = False
        # v5.6.6 P2 修复（v5.5.7 遗留）：加密库 content 列为空，且 FTS5 刻意不
        # 落明文以保持磁盘静态加密。此前 WHERE encrypted = 0 直接排除加密条目，
        # 进程重启后 TF-IDF 内存索引不含任何加密记忆 → 关键词/模糊跨进程搜索
        # 0 命中（query 结果构建处的解密因此成为死路径）。现对加密条目在内存中
        # 逐条解密后返回：明文只存在于进程内存（运行期本就持有密钥与明文），
        # 绝不写入磁盘或 FTS5。
        # R3：游标 + fetchmany 分批拉取构建 docs，避免一次性 fetchall 最多 10 万行
        # 造成瞬时行对象内存峰值（返回契约仍为 {memory_id: content} 字典）。
        cur = conn.execute(
            "SELECT * FROM memories"
            " WHERE category != 'trash'"
            " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (safe_limit, safe_offset),
        )
        docs: Dict[str, str] = {}
        try:
            while True:
                batch = cur.fetchmany(1000)
                if not batch:
                    break
                for row in batch:
                    try:
                        entry = self._row_to_entry(row)
                        text = self._plaintext_for_index(entry)
                    except Exception:
                        # 单条反序列化/解密失败不影响其余记忆被索引
                        continue
                    if text:
                        docs[entry.id] = text
        finally:
            cur.close()
        return docs


    def is_hydration_truncated(self) -> bool:
        """v6.7.6 F19：最近一次索引水化是否发生截断（只读状态）。"""
        return bool(self._hydration_truncated)


    def list_memories(self,
                      category: Optional[str] = None,
                      layer: Optional[MemoryLayer] = None,
                      privacy: Optional[PrivacyLevel] = None,
                      starred: Optional[bool] = None,
                      pinned: Optional[bool] = None,
                      created_after: Optional[float] = None,
                      created_before: Optional[float] = None,
                      limit: int = 50,
                      offset: int = 0,
                      sort_by: str = "created_at",
                      sort_order: str = "desc") -> List[MemoryEntry]:
        """列出记忆（v5.2.5 新增 pinned 筛选和置顶优先排序）"""
        conn = self._get_conn()
        # v5.5.5 fix: 默认排除回收站记忆，但显式查询 trash 时除外
        if category == "trash":
            query = "SELECT * FROM memories WHERE 1=1"
        else:
            query = "SELECT * FROM memories WHERE category != 'trash'"
        params = []

        if category:
            query += " AND category = ?"
            params.append(category)
        if layer:
            query += " AND layer = ?"
            params.append(layer.value)
        if privacy:
            query += " AND privacy = ?"
            params.append(privacy.value)
        if starred is not None:
            query += " AND starred = ?"
            params.append(1 if starred else 0)
        if pinned is not None:
            query += " AND pinned = ?"
            params.append(1 if pinned else 0)
        if created_after is not None:
            query += " AND created_at >= ?"
            params.append(created_after)
        if created_before is not None:
            query += " AND created_at <= ?"
            params.append(created_before)

        valid_sort_columns = ["created_at", "updated_at", "last_accessed_at", "access_count", "strength", "forgetting_score"]
        if sort_by not in valid_sort_columns:
            sort_by = "created_at"
        sort_order = "DESC" if sort_order.lower() == "desc" else "ASC"

        # v5.2.5: 置顶记忆优先展示
        query += f" ORDER BY pinned DESC, {sort_by} {sort_order} LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        rows = conn.execute(query, params).fetchall()
        return [self._row_to_entry(row) for row in rows]


    @_with_rollback
    @_with_write_gate
    def update_memory(self,
                      entry_id: str,
                      content: Optional[str] = None,
                      category: Optional[str] = None,
                      tags: Optional[List[str]] = None,
                      privacy: Optional[PrivacyLevel] = None,
                      importance: Optional[Importance] = None,
                      layer: Optional[MemoryLayer] = None,
                      starred: Optional[bool] = None,
                      pinned: Optional[bool] = None,
                      metadata: Optional[Dict[str, Any]] = None,
                      valid_from: Optional[float] = None,
                      valid_to: Optional[float] = None,
                      actor: str = "",
                      session_id: str = "") -> bool:
        """更新记忆

        v5.0.6 修复：更新 content/category/tags 时同步刷新 FTS 索引，
        避免搜索返回旧内容（与 v5.0.5 的 delete FTS 修复对应）。

        contentless FTS5 表的 'delete' 命令需要索引中**当前的值**（旧值）才能
        正确从倒排索引中移除 token。因此必须：先读旧值 → 用旧值 delete FTS
        → 更新 memories 表 → 用新值 insert FTS。
        """
        conn = self._get_conn()
        now = time.time()

        # v5.4.0 安全加固：长度限制
        # v5.5.7 fix: 与 add_memory 一致，拒绝空内容/空白内容
        # P1-8 修复：删除本地 50000 影子常量，统一走模块级 MAX_CONTENT_LEN(1MB)。
        # 此前 add_memory 放行 1MB 而 update_memory 只放行 50K，导致
        # “能创建却永远无法更新”的不一致（超长记忆一旦落库即不可编辑）。
        if content is not None:
            if isinstance(content, str) and not content.strip():
                raise ValueError("content cannot be empty or whitespace-only")
            if isinstance(content, str) and len(content) > MAX_CONTENT_LEN:
                raise ValueError(f"content exceeds {MAX_CONTENT_LEN} chars (got {len(content)})")
            content = self._strip_control(content)
            content = _sanitize_html(content, max_len=MAX_CONTENT_LEN)  # v5.4.8 安全修复：XSS 消毒（v6.9.27 O5）
        if category is not None:
            if isinstance(category, str) and len(category) > 128:
                category = category[:128]
            category = self._strip_control(category)

        # v5.4.0 安全加固：控制字符过滤 + 枚举降级
        clean_tags = self._sanitize_tags(tags) if tags is not None else None
        clean_metadata = self._sanitize_metadata(metadata) if metadata is not None else None
        privacy_v = self._downgrade_enum(privacy, PrivacyLevel, None) if privacy is not None else None
        importance_v = self._downgrade_enum(importance, Importance, None) if importance is not None else None
        layer_v = self._downgrade_enum(layer, MemoryLayer, None) if layer is not None else None
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]

        updates = []
        params = []
        # v5.6.3: 内容变更，读缓存主动失效
        self._memory_cache.invalidate(entry_id)

        fts_dirty = False  # 是否需要刷新 FTS

        if content is not None:
            # v5.4.1 修复：update 路径此前绕过内容长度校验，可注入超长内容（DoS）
            _validate_content_len(content)
            if self.encrypted and self.encryption:
                blob = self.encryption.encrypt(content)
                updates.append("ciphertext = ?")
                updates.append("nonce = ?")
                updates.append("salt = ?")
                params.extend([blob.ciphertext, blob.nonce, blob.salt])
                updates.append("content = ?")
                params.append("")
            else:
                updates.append("content = ?")
                params.append(content)
                fts_dirty = True

        if category is not None:
            updates.append("category = ?")
            params.append(category)
            fts_dirty = True
        if clean_tags is not None:
            updates.append("tags = ?")
            params.append(json.dumps(clean_tags, ensure_ascii=False))
            fts_dirty = True
        if privacy_v is not None:
            updates.append("privacy = ?")
            params.append(privacy_v.value)
        if importance_v is not None:
            updates.append("importance = ?")
            params.append(importance_v.value)
        if layer_v is not None:
            updates.append("layer = ?")
            params.append(layer_v.value)
        if starred is not None:
            updates.append("starred = ?")
            params.append(1 if bool(starred) else 0)
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if bool(pinned) else 0)
        if clean_metadata is not None:
            updates.append("metadata = ?")
            params.append(json.dumps(clean_metadata, ensure_ascii=False))
        if valid_from is not None:
            updates.append("valid_from = ?")
            params.append(float(valid_from))
        if valid_to is not None:
            updates.append("valid_to = ?")
            params.append(float(valid_to))

        if not updates:
            return False

        # FTS 刷新步骤 1：更新前先读取旧值，用旧值删除 FTS 索引条目
        old_fts_row = None
        if fts_dirty and not self.encrypted:
            old_fts_row = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                (entry_id,)
            ).fetchone()
            if old_fts_row:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                        "VALUES('delete', ?, ?, ?, ?)",
                        (old_fts_row[0], old_fts_row[1] or "", old_fts_row[2] or "", old_fts_row[3] or "[]")
                    )
                except sqlite3.OperationalError as exc:
                    # v6.7.6 F7：FTS delete 失败不得静默提交不一致状态；
                    # update_memory 带 @_with_rollback，异常穿透后整条回滚。
                    raise RuntimeError(
                        f"FTS delete 失败，拒绝提交不一致状态: {exc}") from exc

        # v5.2.7: 更新前读取旧内容，用于保存历史版本
        old_entry = None
        if content is not None:
            old_row = conn.execute(
                "SELECT content, category, tags, importance FROM memories WHERE id = ?",
                (entry_id,)
            ).fetchone()
            if old_row:
                old_entry = {
                    "content": old_row[0] or "",
                    "category": old_row[1] or "",
                    "tags": old_row[2],
                    "importance": old_row[3] or "",
                }

        # 更新 memories 表
        updates.append("updated_at = ?")
        params.append(now)
        params.append(entry_id)
        cursor = conn.execute(f"UPDATE memories SET {', '.join(updates)} WHERE id = ?", params)
        if cursor.rowcount == 0:
            return False  # v5.4.7 修复 C-1：更新不存在的 ID 时返回 False

        # FTS 刷新步骤 2：用新值重新插入 FTS 索引条目
        if old_fts_row is not None:
            new_row = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                (entry_id,)
            ).fetchone()
            if new_row:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                        (new_row[0], new_row[1] or "", new_row[2] or "", new_row[3] or "[]")
                    )
                except sqlite3.OperationalError as exc:
                    # v6.7.6 F7：FTS insert 失败同样 fail-closed（见 delete 分支）
                    raise RuntimeError(
                        f"FTS insert 失败，拒绝提交不一致状态: {exc}") from exc

        if content is not None:
            self._blind_index_sync_tx(conn, [(entry_id, content)])
        conn.commit()

        self._add_audit("update", entry_id, actor, session_id,
                        privacy_v.value if privacy_v else "")

        # v5.2.7: 保存历史版本（仅当 content 变更时）
        # v6.9.30：移到主事务 commit（及审计）之后执行——save_version 内部自带
        # conn.commit()/rollback()，若在主事务内调用会提前提交 UPDATE 或回滚主事务，
        # 破坏「业务 UPDATE + 盲索引同步」单事务原子性。
        if content is not None and old_entry:
            try:
                old_tags = old_entry.get("tags", "")
                if isinstance(old_tags, str) and old_tags.startswith("["):
                    try:
                        old_tags = json.loads(old_tags)
                    except Exception:
                        pass
                self.save_version(
                    memory_id=entry_id,
                    content=old_entry.get("content", ""),
                    category=old_entry.get("category", ""),
                    tags=old_tags,
                    importance=old_entry.get("importance", ""),
                    actor=actor,
                )
            except Exception:
                pass  # 版本保存失败不影响主流程

        # v5.4.5: 内容变更时重新生成嵌入向量（失败不影响更新）
        # v5.7.0 P2：嵌入失败属检索能力降级，记录警告便于排查
        return True


    def supersede(self,
                  entry_id: str,
                  content: str,
                  category: Optional[str] = None,
                  tags: Optional[List[str]] = None,
                  privacy: Optional[PrivacyLevel] = None,
                  importance: Optional[Importance] = None,
                  layer: Optional[MemoryLayer] = None,
                  metadata: Optional[Dict[str, Any]] = None,
                  actor: str = "",
                  session_id: str = "",
                  valid_from: Optional[float] = None) -> Optional[str]:
        """Bi-temporal 事实取代（v5.7.6 新增）

        与 Zep/Graphiti 的「事实矛盾自动失效而非删除」对齐：
        若旧事实仍处于开放窗口（valid_to=0），先关闭其有效窗口
        （valid_to=now），再以 valid_from=now 创建新事实，并建立
        supersedes 关联，完整保留历史版本。

        Returns:
            新记忆 id；旧记忆不存在或已删除时返回 None。
        """
        conn = self._get_conn()
        old = self.get_memory(entry_id)
        if old is None or old.category == "trash":
            return None
        now = time.time()
        # 关闭旧事实的开放窗口（保留历史，不删除）
        if not old.valid_to:
            conn.execute(
                "UPDATE memories SET valid_to = ?, updated_at = ? WHERE id = ?",
                (now, now, entry_id)
            )
            try:
                self._memory_cache.invalidate(entry_id)
            except Exception:
                pass
        # 新事实继承旧条目未显式覆盖的字段
        new_cat = category if category is not None else old.category
        new_tags = tags if tags is not None else (list(old.tags) if old.tags else None)
        new_privacy = privacy if privacy is not None else old.privacy
        new_importance = importance if importance is not None else old.importance
        new_layer = layer if layer is not None else old.layer
        new_meta = metadata if metadata is not None else (dict(old.metadata) if old.metadata else None)
        new_entry = self.add_memory(
            content=content,
            category=new_cat,
            tags=new_tags,
            privacy=new_privacy,
            importance=new_importance,
            layer=new_layer,
            source_session=session_id or old.source_session,
            source_agent=actor or old.source_agent,
            metadata=new_meta,
            valid_from=float(valid_from) if valid_from else now,
        )
        # 建立 supersedes 关联（新 → 旧），并记录审计
        try:
            conn.execute(
                "INSERT OR IGNORE INTO memory_links (id, source_id, target_id, link_type, note, created_at) "
                "VALUES (?, ?, ?, 'supersedes', '', ?)",
                (str(uuid.uuid4()), new_entry.id, entry_id, now)
            )
        except sqlite3.OperationalError as _e:
            logger.warning("supersede 关联写入失败: %s", _e)
        self._add_audit("supersede", new_entry.id, actor, session_id,
                        new_privacy.value if new_privacy else "",
                        details={"supersedes": entry_id})
        conn.commit()
        return new_entry.id


    def valid_at(self,
                 timestamp: Optional[float] = None,
                 category: Optional[str] = None,
                 limit: int = 50) -> List[MemoryEntry]:
        """按事实有效时间查询（Bi-temporal as-of，v5.7.6 新增）

        返回在 timestamp（默认当前时间）处于有效窗口
        （valid_from <= ts 且（valid_to = 0 或 valid_to > ts））的记忆，
        排除回收站。timestamp 传 0 或 None 表示只看「当前有效」。
        """
        ts = time.time() if timestamp is None else float(timestamp)
        if not math.isfinite(ts):
            raise ValueError("timestamp 必须是有限的 epoch 秒（不接受 NaN / Infinity）")
        sql = ("SELECT * FROM memories WHERE category != 'trash' "
               "AND (valid_from = 0 OR valid_from <= ?) "
               "AND (valid_to = 0 OR valid_to > ?) ")
        params: List[Any] = [ts, ts]
        if category:
            sql += "AND category = ? "
            params.append(category)
        sql += "ORDER BY updated_at DESC LIMIT ?"
        params.append(int(limit))
        rows = self._get_conn().execute(sql, params).fetchall()
        return [self._row_to_entry(r) for r in rows]


    def agent_pin(self, entry_id: str,
                  importance: Optional[str] = None,
                  actor: str = "",
                  session_id: str = "") -> bool:
        """Agent 自主标记关键记忆（v5.7.7 新增）

        置顶（pinned=1）以冻结衰减（memory_decay.protect_pinned 默认跳过
        pinned 记忆），重置遗忘分（forgetting_score=0），可同时提升重要度。
        写入 agent_pin 审计。返回 False 表示记忆不存在或已在回收站。
        """
        conn = self._get_conn()
        row = conn.execute(
            "SELECT pinned, importance FROM memories "
            "WHERE id = ? AND category != 'trash'", (entry_id,)).fetchone()
        if not row:
            return False
        now = time.time()
        imp_v = None
        if importance:
            try:
                imp_v = self._downgrade_enum(
                    Importance.from_string(str(importance)), Importance, None)
            except Exception:
                imp_v = None
        updates = ["pinned = 1", "forgetting_score = 0", "updated_at = ?"]
        params: List[Any] = [now]
        if imp_v is not None:
            updates.append("importance = ?")
            params.append(imp_v.value if hasattr(imp_v, "value") else str(imp_v))
        params.append(entry_id)
        conn.execute(f"UPDATE memories SET {', '.join(updates)} WHERE id = ?", params)
        try:
            self._memory_cache.invalidate(entry_id)
        except Exception:
            pass
        conn.commit()
        self._add_audit("agent_pin", entry_id, actor, session_id, "",
                        details={"importance": importance or row[1]})
        return True


    def agent_forget(self, entry_id: str, reason: str = "",
                     actor: str = "", session_id: str = "") -> bool:
        """Agent 自主遗忘（v5.7.7 新增）

        软删除（移入回收站，可 restore 恢复），并写入 agent_forget 审计
        （含原因）。返回 False 表示记忆不存在或删除失败。
        """
        ok = self.delete_memory(entry_id, actor, session_id, hard_delete=False)
        if ok:
            self._add_audit("agent_forget", entry_id, actor, session_id, "",
                            details={"reason": (reason or "")[:500]})
        return ok


    def boost_forgetting(self, entry_id: str, amount: float = 1.0,
                         actor: str = "", session_id: str = "") -> bool:
        """Agent 标记「这条不再重要」：加速遗忘（v5.7.7 新增）

        提升 forgetting_score（封顶 10.0），使遗忘曲线更快将其降级/归档。
        写入 agent_decay_boost 审计。
        """
        conn = self._get_conn()
        row = conn.execute(
            "SELECT forgetting_score FROM memories "
            "WHERE id = ? AND category != 'trash'", (entry_id,)).fetchone()
        if not row:
            return False
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 1.0
        if amount <= 0:
            amount = 1.0
        new_score = min(10.0, float(row[0] or 0.0) + amount)
        now = time.time()
        conn.execute(
            "UPDATE memories SET forgetting_score = ?, updated_at = ? WHERE id = ?",
            (new_score, now, entry_id))
        try:
            self._memory_cache.invalidate(entry_id)
        except Exception:
            pass
        conn.commit()
        self._add_audit("agent_decay_boost", entry_id, actor, session_id, "",
                        details={"amount": amount, "score": new_score})
        return True


    def expire_memory(self, entry_id: str, actor: str = "",
                      session_id: str = "") -> bool:
        """关闭事实有效窗口（Bi-temporal 失效，v5.7.7 新增）

        若 valid_to=0（开放窗口）则置 valid_to=now；已关闭或已删除返回 False。
        用于冲突调和与「事实已过时」的显式失效——保留历史、不删除。
        """
        conn = self._get_conn()
        row = conn.execute(
            "SELECT valid_to, category FROM memories WHERE id = ?",
            (entry_id,)).fetchone()
        if not row or row[1] == "trash":
            return False
        if row[0] and float(row[0]) > 0:
            return False
        now = time.time()
        conn.execute(
            "UPDATE memories SET valid_to = ?, updated_at = ? WHERE id = ?",
            (now, now, entry_id))
        try:
            self._memory_cache.invalidate(entry_id)
        except Exception:
            pass
        conn.commit()
        self._add_audit("conflict_expire", entry_id, actor, session_id, "",
                        details={"valid_to": now})
        return True


    def reconcile_conflicts(self, memory_ids: Optional[List[str]] = None,
                            auto: bool = True) -> Dict[str, Any]:
        """冲突自动调和（Bi-temporal 版，v5.7.7 新增）

        基于 detect_conflicts 的 suggested_action：
          - keep_newer             → 自动关闭较旧一方的有效窗口（expire）
          - keep_higher_importance → 自动关闭低重要度一方的有效窗口
          - merge / review_needed  → 归入 needs_review（人工确认）
        auto=False 时仅报告不执行。写一条 conflict_reconcile 总账审计。
        注意：detect_conflicts 只扫描明文库（encrypted=0）。
        """
        conflicts = self.detect_conflicts(memory_ids)
        reconciled: List[Dict[str, Any]] = []
        needs_review: List[Dict[str, Any]] = []
        imp_map = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
        conn = self._get_conn()

        def _meta(mid: str):
            # v6.5.8：附带 created_at——Windows 15.6ms 计时精度下两条
            # add 的 updated_at 落同一 tick，older 判定的 `<=` 平局裁决
            # 永远指向扫描第一位（ORDER BY created_at DESC = 新的），
            # keep_newer 实际杀新的。created_at 作为平局决胜键。
            row = conn.execute(
                "SELECT updated_at, importance, created_at FROM memories WHERE id = ?",
                (mid,)).fetchone()
            if not row:
                return (0.0, "MEDIUM", 0.0)
            return (float(row[0] or 0.0), row[1] or "MEDIUM",
                    float(row[2] or 0.0))

        for c in conflicts:
            a_id, b_id = c["memory_a_id"], c["memory_b_id"]
            action = c["suggested_action"]
            if not auto:
                needs_review.append({**c, "status": "pending"})
                continue
            if action == "keep_newer":
                a_ts, _, a_ct = _meta(a_id)
                b_ts, _, b_ct = _meta(b_id)
                if a_ts != b_ts:
                    older = a_id if a_ts < b_ts else b_id
                else:
                    # updated_at 同 tick → created_at 决胜（老的创建早）
                    older = a_id if a_ct <= b_ct else b_id
                ok = self.expire_memory(older, actor="reconcile")
                reconciled.append({**c, "action_taken": "expire",
                                   "expired_id": older if ok else None})
            elif action == "keep_higher_importance":
                _, a_imp, _ct = _meta(a_id)
                _, b_imp, _ct2 = _meta(b_id)
                lower = a_id if imp_map.get(a_imp, 1) <= imp_map.get(b_imp, 1) else b_id
                ok = self.expire_memory(lower, actor="reconcile")
                reconciled.append({**c, "action_taken": "expire",
                                   "expired_id": lower if ok else None})
            else:
                needs_review.append({**c, "status": "needs_review"})

        self._add_audit("conflict_reconcile", "", "reconcile", "", "",
                        details={"reconciled": len(reconciled),
                                 "needs_review": len(needs_review)})
        return {"reconciled": reconciled, "needs_review": needs_review}
