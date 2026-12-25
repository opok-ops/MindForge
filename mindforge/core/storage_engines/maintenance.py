"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    EncryptedBlob,
    Importance,
    List,
    MemoryEntry,
    MemoryLayer,
    MemoryType,
    Optional,
    Path,
    PrivacyLevel,
    SecurityError,
    Tuple,
    _ACCESS_PERSIST_INTERVAL,
    _ACCESS_STATE_PRUNE_INTERVAL,
    _safe_json_loads,
    _safe_path,
    _validate_content_len,
    _with_rollback,
    _with_write_gate,
    datetime,
    json,
    logger,
    sqlite3,
    time,
    timezone,
    uuid,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class MaintenanceLifecycleMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    @staticmethod
    def _safe_json_loads(data: Optional[str], default: Any = None) -> Any:
        """安全解析 JSON，带深度+大小限制，损坏时返回默认值

        P2 #22 修复：统一委托给模块级 _safe_json_loads（有 max_depth/max_size 限制），
        此前 StorageEngine 版本直接 json.loads，深度嵌套 JSON 可导致栈溢出。
        """
        if not data:
            return default
        if not isinstance(data, str):
            return default
        try:
            return _safe_json_loads(data)
        except (ValueError, json.JSONDecodeError, TypeError):
            return default


    def _row_to_entry(self, row: sqlite3.Row) -> MemoryEntry:
        # v5.3.7 修复：tags/metadata 可能已经是 list/dict（非 JSON 字符串）
        # v6.4.2 perf: 一次构造列名集合，避免每行 5 次 row.keys() 分配 + 线性 in 扫描
        _rk = set(row.keys())
        raw_tags = row["tags"]
        if isinstance(raw_tags, (list, tuple)):
            tags_val = list(raw_tags)
        elif isinstance(raw_tags, str):
            try:
                tags_val = self._safe_json_loads(raw_tags, [])
            except (ValueError, json.JSONDecodeError):
                tags_val = []
        else:
            tags_val = []
        raw_meta = row["metadata"]
        if isinstance(raw_meta, dict):
            meta_val = raw_meta
        elif isinstance(raw_meta, str):
            try:
                meta_val = self._safe_json_loads(raw_meta, {})
            except (ValueError, json.JSONDecodeError):
                meta_val = {}
        else:
            meta_val = {}
        # v5.5.5 fix: 统一走 _downgrade_enum，兼容双重导入路径下的枚举类不一致
        return MemoryEntry(
            id=row["id"],
            content=row["content"] or "",
            category=row["category"],
            tags=tags_val,
            privacy=self._downgrade_enum(row["privacy"], PrivacyLevel, PrivacyLevel.INTERNAL),
            importance=self._downgrade_enum(row["importance"], Importance, Importance.MEDIUM),
            memory_type=self._downgrade_enum(row["memory_type"], MemoryType, MemoryType.TEXT),
            layer=self._downgrade_enum(row["layer"], MemoryLayer, MemoryLayer.SHORT_TERM),
            source_session=row["source_session"],
            source_agent=row["source_agent"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_accessed_at=row["last_accessed_at"],
            access_count=row["access_count"],
            consolidation_count=row["consolidation_count"],
            forgetting_score=row["forgetting_score"],
            strength=row["strength"],
            starred=bool(row["starred"]) if "starred" in _rk else False,
            pinned=bool(row["pinned"]) if "pinned" in _rk else False,
            expires_at=float(row["expires_at"]) if "expires_at" in _rk and row["expires_at"] else 0.0,
            valid_from=float(row["valid_from"]) if "valid_from" in _rk and row["valid_from"] else 0.0,
            valid_to=float(row["valid_to"]) if "valid_to" in _rk and row["valid_to"] else 0.0,
            metadata=meta_val,
            encrypted=bool(row["encrypted"]),
            ciphertext=row["ciphertext"],
            nonce=row["nonce"],
            salt=row["salt"],
        )


    def _update_access(self, entry: MemoryEntry, actor: str, session_id: str,
                       _batch: bool = False):
        """更新访问计数

        v5.1.2：不再每次 get 都写审计日志。
        v5.6.3 性能修复：此前每次 get 都立即 UPDATE+COMMIT（读路径写放大、
        闪存磨损、与写事务互斥）。改为进程内挂账：距上次落库超过
        _ACCESS_PERSIST_INTERVAL 秒才把累计增量一次落库；flush_access()/close()
        兜底刷盘。崩溃最多丢失一个间隔窗口的启发式访问计数。
        v5.6.4：挂账/刷盘加 RLock，批量刷盘用 swap 新字典，杜绝快照与 clear
        之间并发增量被清掉、以及单条与批量 flush 并发双写。
        """
        now = time.time()
        with self._access_lock:
            self._access_pending[entry.id] = (
                self._access_pending.get(entry.id, 0) + 1)
            # v6.5.7：记录本次访问时刻
            self._access_last_ts[entry.id] = now
            last = self._access_last_flush.get(entry.id, 0.0)
            if last == 0.0:
                # v6.4.2 perf: 首访起表。批量检索上下文（_batch=True，如
                # QueryEngine.search 的结果构建）首访只挂账，由调用方统一
                # 批量落库（search 尾部 flush_all_access，单次 executemany
                # + commit）；直连 get_memory 首访仍立即落库（v5.6.3 契约）。
                self._access_last_flush[entry.id] = now
                if _batch:
                    self._maybe_prune_access_locked(now)
                    return
            elif now - last < _ACCESS_PERSIST_INTERVAL:
                self._maybe_prune_access_locked(now)
                return
            self._flush_access_locked(entry.id, now)
            self._maybe_prune_access_locked(now)


    def _flush_access(self, memory_id: str, now: Optional[float] = None) -> None:
        """把单条记忆挂账的访问增量落库（线程安全入口）"""
        with self._access_lock:
            self._flush_access_locked(
                memory_id, now if now is not None else time.time())


    def _flush_access_locked(self, memory_id: str, now: float) -> None:
        """调用方必须持有 _access_lock

        v5.6.5 P0 #3：先执行 UPDATE 并 commit，**成功后**才移除挂账增量。
        旧实现先 pop 再 commit，commit 失败（磁盘满/busy_timeout）时这批
        访问计数永久丢失。现失败保留增量等待下轮重试，绝不丢计数。
        """
        inc = self._access_pending.get(memory_id, 0)
        if inc <= 0:
            return
        conn = self._get_conn()
        try:
            conn.execute("""
                UPDATE memories SET access_count = access_count + ?, last_accessed_at = ?
                WHERE id = ?
            """, (inc, now, memory_id))
            conn.commit()
        except Exception as e:
            # 落库失败：挂账增量原样保留，下次 _update_access/flush 重试
            logger.error("flush_access failed for %s: %s", memory_id, e)
            return
        # 成功后才扣减已落库部分（持锁执行；做差额扣减以兼容极端并发）
        pending_now = self._access_pending.get(memory_id, 0)
        if pending_now <= inc:
            self._access_pending.pop(memory_id, None)
        else:
            self._access_pending[memory_id] = pending_now - inc
        self._access_last_flush[memory_id] = now


    def _maybe_prune_access_locked(self, now: float) -> None:
        """调用方必须持有 _access_lock

        v5.6.5 P1 #4：周期回收 _access_last_flush 中已长期不再访问、且无
        挂账增量的记忆 ID，避免该字典随记忆总量/年龄无限线性增长。
        """
        if now - self._access_last_prune < _ACCESS_STATE_PRUNE_INTERVAL:
            return
        self._access_last_prune = now
        ttl = max(_ACCESS_PERSIST_INTERVAL * 2.0, 600.0)
        stale = [mid for mid, ts in self._access_last_flush.items()
                 if mid not in self._access_pending and now - ts > ttl]
        for mid in stale:
            self._access_last_flush.pop(mid, None)


    def flush_access(self) -> None:
        """把全部挂账访问计数落库（close 前调用）"""
        self._flush_all_access()


    def _flush_all_access(self) -> None:
        """单事务批量落库所有挂账增量。

        锁内把挂账字典 swap 成新字典（SQL IO 在锁外）：swap 之后新到达的
        访问增量进入新字典，绝不随旧字典丢弃；失败时把旧增量合并回当前
        字典，计数不丢。
        """
        with self._access_lock:
            # v6.6.2：record_search 改为立即短事务提交，search 审计不再
            # 挂账——本函数只负责访问计数批量落库。_search_audit_dirty
            # 标志随之废弃（属性保留仅为向后兼容）。
            if not self._access_pending:
                return
            now = time.time()
            pending = self._access_pending
            self._access_pending = {}

        items = [(inc, self._access_last_ts.get(mid, now), mid)
                 for mid, inc in pending.items()]
        conn = self._get_conn()
        try:
            if items:
                conn.executemany("""
                    UPDATE memories SET access_count = access_count + ?, last_accessed_at = ?
                    WHERE id = ?
                """, items)
            conn.commit()
        except Exception as e:
            # v6.6.2 修复（缺陷 #7 / P2-5）：失败路径先回滚线程连接——
            # executemany 已应用的 UPDATE 行必须撤销，否则与合并回的增量
            # 在下次 flush 成功 commit 时重复落库（双写）；遗留的打开
            # 写事务还会放大 P1-3 的写锁等待。挂账增量合并回 pending，
            # 计数不丢（与"绝不丢计数/差额扣减"的意图一致）。
            try:
                conn.rollback()
            except Exception:
                pass
            with self._access_lock:
                for inc, _, mid in items:
                    self._access_pending[mid] =                         self._access_pending.get(mid, 0) + inc
            logger.error("flush_all_access failed: %s", e)
            return
        with self._access_lock:
            for _, _, mid in items:
                self._access_last_flush[mid] = now
            self._maybe_prune_access_locked(now)


    def _add_audit(self, action: str, memory_id: str, actor: str,
                   session_id: str, privacy_level: str, details: Optional[dict] = None,
                   commit: bool = True):
        """添加审计记录

        v5.4.2 安全修复：审计写入失败不再静默吞没，改为 logging.error 记录。
        对 delete/purge/grant/revoke 等高敏操作，审计失败时抛出异常（fail-closed），
        防止在无审计记录下完成敏感操作。

        v5.6.0 新增 commit 参数：当 commit=False 时只执行 INSERT 不提交，
        让调用方在同一个事务中统一 commit，避免审计与数据操作之间的竞态。
        """
        # v5.4.0 安全加固：所有字段控制字符过滤 + 长度限制，防御审计日志污染
        ACTION_WHITELIST = {"add", "update", "delete", "restore", "purge", "export", "import",
                          "grant", "revoke", "merge", "access", "consolidate",
                          "forget", "share", "accept", "reject",
                          # v5.4.2 联邦 ACL + 共享冲突审计动作
                          "acl_deny", "acl_add_rule", "acl_remove_rule",
                          "conflict_detected", "conflict_resolved", "conflict_dismiss",
                          # v5.4.2 agent 高敏操作变体
                          "agent_purge", "agent_forget", "agent_merge", "agent_clean",
                          # v5.5.5 fix: agent_transfer 加入白名单，避免被降级为 other
                          "agent_transfer",
                          # v5.7.0 P2 fix: search 历史审计（此前白名单缺失，
                          # 即便写入也会被降级为 other，导致 search-history 恒为空）
                          "search",
                          # v5.5.0 新增审计动作
                          "deduplicate_merge", "recalibrate", "reinforce",
                          # v5.5.5 fix: evolve 加入白名单
                          "evolve",
                          # v5.7.6 新增：bi-temporal 取代 + GDPR 被遗忘权
                          "supersede", "gdpr_erase",
                          # v5.7.7 新增：Agent 治理 + 冲突调和 + 连接器
                          "agent_pin", "agent_decay_boost",
                          "conflict_expire", "conflict_reconcile",
                          "connector_ingest",
                          # v5.7.9 新增：知识图谱抽取
                          "graph_extract",
                          # v5.8.0 新增：经验蒸馏
                          "experience_record", "experience_distill",
                          # v6.0.0 新增：一键导入 / 结果学习 / 护照 / 遗忘 / 收尾
                          "import_chat", "outcome_learn",
                          "passport_import", "passport_revoke",
                          "follow_up_create", "follow_up_resolve",
                          "follow_up_nag",
                          "principled_forgetting",
                          # v6.0.0 新增：多 Agent 空间（正式化）与 6G 预览
                          "space_create", "space_delete", "space_join",
                          "space_leave", "space_share", "space_unshare",
                          "preview_channel_open", "preview_channel_close",
                          "preview_snapshot",
                          # v6.7.6 F2：schema 迁移审计（迁移同事务内写入）
                          "schema_migration"}
        # v5.4.2：高敏感操作，审计失败时 fail-closed
        HIGH_SENSITIVE_ACTIONS = {"delete", "purge", "grant", "revoke", "forget",
                                  "agent_purge", "agent_forget",
                                  # F2：审计写失败必须回滚整批迁移
                                  "schema_migration"}
        if action not in ACTION_WHITELIST:
            action = "other"  # 非白名单降级为 other
        memory_id = self._strip_control(str(memory_id))[:64]
        actor = self._strip_control(str(actor))[:128]
        session_id = self._strip_control(str(session_id))[:128]
        privacy_level = self._strip_control(str(privacy_level))[:32]
        clean_details = self._sanitize_metadata(details or {}, max_depth=3, max_string_len=500)

        conn = self._get_conn()
        record_id = str(uuid.uuid4())
        now = time.time()
        try:
            conn.execute("""
                INSERT INTO audit_log (id, action, memory_id, actor, session_id, privacy_level, timestamp, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record_id, action, memory_id, actor, session_id,
                privacy_level, now, json.dumps(clean_details, ensure_ascii=False)
            ))
            if commit:
                conn.commit()
        except sqlite3.Error as e:
            logger.error("审计日志写入失败 action=%s memory_id=%s error=%s", action, memory_id, e)
            if action in HIGH_SENSITIVE_ACTIONS:
                raise SecurityError(f"高敏感操作审计失败，拒绝执行: {action}") from e
        except Exception as e:
            logger.error("审计日志写入异常 action=%s memory_id=%s error=%s", action, memory_id, e)
            if action in HIGH_SENSITIVE_ACTIONS:
                raise SecurityError(f"高敏感操作审计失败，拒绝执行: {action}") from e


    def _close_conns(self):
        """关闭当前线程持有的 SQLite 连接（v5.4.6 线程安全改造）

        v6.5.7：遍历全连接表关闭其他线程遗留连接（v6.6.1 起为强引用
        集合，sqlite3.Connection 不支持弱引用，见 _get_conn 注释）。
        此前只关当前线程——probe/请求线程死掉后连接悬挂，Windows
        文件锁导致 unlink 失败（WinError 32）；且默认 check_same_thread
        下跨线程 close 必抛 ProgrammingError 被吞（本版修复）。
        """
        conn = getattr(self._conn_local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            self._conn_local.conn = None
        # v6.6.1 修复（缺陷 #5）：跨线程 close 用 _access_lock 串行化。
        # 只关属主线程已死亡的遗留连接——存活线程的连接绝不从外部关
        # （REST/请求线程可能正在使用，实测外部 close 触发 SQLite 原生
        # 层 access violation 硬崩溃，test_v576 TestAPI 复现）；存活线程
        # 的连接由其自己的 close_thread_conn 关闭。
        with self._access_lock:
            # v6.6.4 修复（缺陷 #10）：属主存活判定不得用 enumerate().ident。
            # 实测 pthread handle 复用是常态（连续 5 线程 ident 全同）——
            # ThreadingHTTPServer 每请求一线程，死线程的连接属主 ident 会
            # 被下一个请求线程撞上 → 误判「属主存活」→ skip → 连接永久
            # 悬挂，Windows WinError 32 只是概率性躲过、未根除（v6.6.1
            # 缺陷 #5 / v6.6.2 P3-7 的残余）。改为存 Thread 对象 +
            # is_alive()（基于 tstate_lock 状态，与 ident 复用无关）。
            owners = getattr(self, "_conn_owners", None) or {}
            for c in list(getattr(self, "_all_conns", ()) or ()):
                owner = owners.get(id(c))
                if owner is not None and owner.is_alive():
                    continue  # 属主存活：留给它自己关
                try:
                    c.close()
                except sqlite3.Error:
                    pass
                self._all_conns.discard(c)
                owners.pop(id(c), None)
        if conn is not None:
            # 当前线程连接已在方法开头关闭：从登记表移除
            if hasattr(self, "_conn_owners"):
                self._conn_owners.pop(id(conn), None)
            all_conns = getattr(self, "_all_conns", None)
            if all_conns is not None:
                all_conns.discard(conn)


    def close_thread_conn(self) -> None:
        """关闭当前线程持有的 SQLite 连接（v5.7.1 新增）

        ThreadingHTTPServer 每请求新建线程，线程结束后连接对象靠 GC 回收。
        长期高并发下未关闭连接堆积会占用 fd 与内存。本方法供请求线程在
        finally 中显式关闭本线程连接；挂账访问计数仍留在共享字典里，
        由后续 flush_access / close 落库，不丢。
        """
        try:
            self._close_conns()
        except Exception:
            logger.debug("close_thread_conn failed", exc_info=True)


    def checkpoint(self):
        """执行 WAL 检查点，确保所有数据落盘（v5.6.0 新增）

        在备份前调用，确保 WAL 文件中的事务完整写入主数据库文件，
        避免备份时数据不完整。
        """
        conn = self._get_conn()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()


    def close(self):
        # v5.6.3: 落库节流挂账的访问计数，避免 close 丢计数
        try:
            self.flush_access()
        finally:
            self._close_conns()


    def cleanup_expired(self, max_age_hours: int = 24, layer: str = "sensory") -> int:
        """清理过期记忆（v5.1.3 新增）

        Args:
            max_age_hours: 最大保留时长（小时），超过此时间的记忆将被软删除
            layer: 记忆层级（sensory/short_term/long_term/permanent）

        Returns:
            被清理的记忆数量
        """
        conn = self._get_conn()
        now = time.time()
        cutoff_time = now - (max_age_hours * 3600)

        rows = conn.execute("""
            SELECT id, category FROM memories
            WHERE layer = ? AND category != 'trash' AND created_at < ?
        """, (layer, cutoff_time)).fetchall()

        if not rows:
            return 0

        deleted_count = 0
        for row in rows:
            entry_id = row["id"]
            old_category = row["category"]

            try:
                # v6.6.1 修复（缺陷 #4）：UPDATE 前先抓取旧 FTS 值——
                # contentless FTS5 的 'delete' 命令必须与索引中的当前值
                # 精确匹配，此前用空串调 'delete' 造成词项/文档不一致
                # （fts5vocab 实测词项残留），是代码自注的 malformed 前兆。
                # 与 auto-expire（v5.6.9 P3）同模式：删旧值 → 以 trash 重插。
                old_fts = None
                if not self.encrypted:
                    old_fts = conn.execute(
                        "SELECT rowid, content, category, tags FROM memories "
                        "WHERE id = ? AND category != 'trash'",
                        (entry_id,)).fetchone()

                conn.execute("""
                    UPDATE memories SET
                        category = 'trash',
                        metadata = JSON_SET(metadata, '$.original_category', ?),
                        updated_at = ?
                    WHERE id = ?
                """, (old_category, now, entry_id))

                if old_fts is not None:
                    conn.execute("""
                        INSERT INTO memory_fts(memory_fts, rowid, content, category, tags)
                        VALUES('delete', ?, ?, ?, ?)
                    """, (old_fts[0], old_fts[1] or "",
                          old_fts[2] or "", old_fts[3] or "[]"))
                    conn.execute("""
                        INSERT INTO memory_fts (rowid, content, category, tags)
                        VALUES (?, ?, 'trash', ?)
                    """, (old_fts[0], old_fts[1] or "", old_fts[3] or "[]"))

                deleted_count += 1
            except (sqlite3.OperationalError, sqlite3.IntegrityError):
                logger.warning("FTS operation failed", exc_info=True)

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return deleted_count


    @_with_rollback
    @_with_write_gate
    def batch_add(self, entries: List[Dict[str, Any]],
                  chunk_size: Optional[int] = None) -> int:
        """批量添加记忆（v5.1.3 新增，v5.5.6 增强：支持 expires_at/pinned/metadata）

        Args:
            entries: 记忆条目列表，每个条目包含 content、category、tags 等字段
            chunk_size: v6.9.27 O16 可选分块大小——默认 None 保持单事务提交；
                指定正整数时每 chunk_size 条提交一次（缩短大导入持写锁时间），
                分块内部仍保留逐条 SAVEPOINT 容错。无论默认还是分块均写白名单
                动作 "add" 的审计日志（与数据同事务 commit）。

        Returns:
            成功添加的记忆数量
        """
        if chunk_size is not None:
            if isinstance(chunk_size, bool):
                raise ValueError("chunk_size 必须是正整数或 None")
            try:
                chunk_size = int(chunk_size)
            except (TypeError, ValueError) as exc:
                raise ValueError("chunk_size 必须是正整数或 None") from exc
            if chunk_size <= 0:
                raise ValueError("chunk_size 必须是正整数或 None")

        conn = self._get_conn()
        now = time.time()
        added_count = 0
        added_ids: List[str] = []

        # 分块边界：None 时整批一块（单事务）；否则按输入顺序每 chunk_size 条一块
        step = chunk_size if chunk_size is not None else max(len(entries), 1)
        for start_idx in range(0, len(entries), step):
            chunk_entries = entries[start_idx:start_idx + step]
            chunk_added = 0
            chunk_blind_pairs: List[Tuple[str, str]] = []
            for entry_data in chunk_entries:
                conn.execute("SAVEPOINT batch_add_entry")
                try:
                    entry_id = str(uuid.uuid4())
                    content = entry_data.get("content", "")
                    _validate_content_len(content)
                    category = entry_data.get("category", "general")
                    tags = entry_data.get("tags", [])
                    privacy_str = entry_data.get("privacy", "internal")
                    importance_str = entry_data.get("importance", "medium")
                    layer_str = entry_data.get("layer", "short_term")
                    expires_at = float(entry_data.get("expires_at", 0.0) or 0.0)
                    pinned = 1 if entry_data.get("pinned", False) else 0
                    starred = 1 if entry_data.get("starred", False) else 0
                    metadata = entry_data.get("metadata", {})
                    if not isinstance(metadata, dict):
                        metadata = {}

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

                    conn.execute("""
                        INSERT INTO memories (
                            id, content, ciphertext, nonce, salt, category, tags,
                            privacy, importance, memory_type, layer,
                            source_session, source_agent, created_at, updated_at,
                            last_accessed_at, access_count, consolidation_count,
                            forgetting_score, strength, starred, pinned, metadata, encrypted, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        entry_id, stored_content, ciphertext, nonce, salt,
                        category, json.dumps(tags, ensure_ascii=False),
                        privacy_str, importance_str, "text",
                        layer_str, "", "",
                        now, now, now,
                        0, 0, 0.0, 1.0, starred, pinned,
                        json.dumps(metadata, ensure_ascii=False), int(self.encrypted),
                        expires_at
                    ))

                    if not self.encrypted:
                        self._sync_fts(conn, entry_id, content, category, tags, mode="insert")

                    self._store_embedding(entry_id, content, commit=False)

                    conn.execute("RELEASE SAVEPOINT batch_add_entry")
                    added_count += 1
                    chunk_added += 1
                    added_ids.append(entry_id)
                    chunk_blind_pairs.append((entry_id, content))
                except (sqlite3.OperationalError, sqlite3.IntegrityError,
                        ValueError, SecurityError):
                    # F-fix-3：SecurityError（如 _seal_blob 加密失败）同样按
                    # 「该条回滚、其余保留」处理，不再让整批 batch_add 崩溃。
                    conn.execute("ROLLBACK TO SAVEPOINT batch_add_entry")
                    conn.execute("RELEASE SAVEPOINT batch_add_entry")
                    logger.warning("Batch entry failed and was rolled back", exc_info=True)

            # O16：默认与分块两种模式均写白名单 "add" 审计（commit=False 与数据同事务）
            self._add_audit(
                "add", added_ids[-1] if added_ids else "", "batch_add", "",
                "INTERNAL",
                details={
                    "operation": "batch_add",
                    "chunk_added": chunk_added,
                    "batch_added_total": added_count,
                    "chunk_index": start_idx // step,
                    "chunk_size": chunk_size,
                    "encrypted": bool(self.encrypted),
                },
                commit=False,
            )
            self._blind_index_sync_tx(conn, chunk_blind_pairs)
            conn.commit()

        return added_count


    def find_similar(self, content: str, limit: int = 5, threshold: float = 0.3,
                     scan_limit: int = 1000) -> List[MemoryEntry]:
        """查找相似记忆（v5.1.3 新增）

        使用简单的 Jaccard 相似度匹配，在低配电脑上也能快速运行

        Args:
            content: 参考内容
            limit: 返回数量限制
            threshold: 相似度阈值（0-1）
            scan_limit: v6.9.27 Y6 可选扫描上限（默认 1000，最新优先；
                <=0 表示不限制扫描条数），避免全表拉取并逐条解密造成内存峰值。
                返回契约（最多 limit 条按相似度降序）保持不变。

        Returns:
            相似记忆列表（按相似度降序）
        """
        import re

        conn = self._get_conn()
        # v5.6.6 P2：纳入加密条目（其 content 列为空），比较前在内存解密，明文不落盘
        sql = """
            SELECT * FROM memories WHERE category != 'trash'
            ORDER BY created_at DESC, rowid DESC
        """
        params: tuple = ()
        if scan_limit is not None and int(scan_limit) > 0:
            sql += " LIMIT ?"
            params = (int(scan_limit),)
        rows = conn.execute(sql, params).fetchall()

        def jaccard_similarity(s1: str, s2: str) -> float:
            words1 = set(re.findall(r'\w+', s1.lower()))
            words2 = set(re.findall(r'\w+', s2.lower()))
            if not words1 and not words2:
                return 0.0
            intersection = words1 & words2
            union = words1 | words2
            return len(intersection) / len(union)

        similarities = []
        for row in rows:
            entry_content = self._plaintext_for_index(self._row_to_entry(row))
            if entry_content:
                sim = jaccard_similarity(content, entry_content)
                if sim >= threshold:
                    similarities.append((sim, row))

        similarities.sort(key=lambda x: x[0], reverse=True)
        results = []
        for _sim, row in similarities[:limit]:
            entry = self._row_to_entry(row)
            entry.content = self._plaintext_for_index(entry)
            results.append(entry)

        return results


    def get_detailed_stats(self) -> Dict[str, Any]:
        """获取详细统计信息（v5.1.4 新增）"""
        conn = self._get_conn()

        stats = {}

        # Y6：合并重复全表扫描——原先 8 次对 memories 的非回收站标量聚合
        # 合并为 1 次条件聚合扫描，返回 key 与数值口径完全保持不变。
        agg = conn.execute("""
            SELECT
                SUM(CASE WHEN category != 'trash' THEN 1 ELSE 0 END) AS total,
                SUM(CASE WHEN category = 'trash' THEN 1 ELSE 0 END) AS trash,
                SUM(CASE WHEN starred = 1 AND category != 'trash' THEN 1 ELSE 0 END) AS starred,
                SUM(CASE WHEN encrypted = 1 AND category != 'trash' THEN 1 ELSE 0 END) AS encrypted,
                MIN(CASE WHEN category != 'trash' THEN created_at END) AS first_created,
                MAX(CASE WHEN category != 'trash' THEN created_at END) AS last_created,
                AVG(CASE WHEN category != 'trash' THEN access_count END) AS avg_access_count,
                AVG(CASE WHEN category != 'trash' THEN strength END) AS avg_strength,
                AVG(CASE WHEN category != 'trash' THEN forgetting_score END) AS avg_forgetting_score,
                MAX(CASE WHEN category != 'trash' THEN access_count END) AS max_access_count,
                MIN(CASE WHEN category != 'trash' THEN strength END) AS min_strength
            FROM memories
        """).fetchone()

        stats["total"] = int(agg["total"] or 0) if agg else 0
        stats["trash"] = int(agg["trash"] or 0) if agg else 0
        stats["starred"] = int(agg["starred"] or 0) if agg else 0
        stats["encrypted"] = int(agg["encrypted"] or 0) if agg else 0
        if agg and agg["first_created"]:
            stats["first_created"] = agg["first_created"]
            stats["last_created"] = agg["last_created"]
        else:
            stats["first_created"] = None
            stats["last_created"] = None
        stats["avg_access_count"] = round(agg["avg_access_count"], 2) if agg and agg["avg_access_count"] else 0
        stats["avg_strength"] = round(agg["avg_strength"], 2) if agg and agg["avg_strength"] else 0
        stats["avg_forgetting_score"] = round(agg["avg_forgetting_score"], 2) if agg and agg["avg_forgetting_score"] else 0
        stats["max_access_count"] = agg["max_access_count"] if agg and agg["max_access_count"] else 0
        stats["min_strength"] = round(agg["min_strength"], 2) if agg and agg["min_strength"] else 0

        stats["by_category"] = {}
        rows = conn.execute("""
            SELECT category, COUNT(*) FROM memories WHERE category != 'trash' GROUP BY category ORDER BY COUNT(*) DESC
        """).fetchall()
        for cat, cnt in rows:
            stats["by_category"][cat] = cnt

        stats["by_layer"] = {}
        rows = conn.execute("""
            SELECT layer, COUNT(*) FROM memories WHERE category != 'trash' GROUP BY layer ORDER BY COUNT(*) DESC
        """).fetchall()
        for lay, cnt in rows:
            stats["by_layer"][lay] = cnt

        stats["by_privacy"] = {}
        rows = conn.execute("""
            SELECT privacy, COUNT(*) FROM memories WHERE category != 'trash' GROUP BY privacy ORDER BY COUNT(*) DESC
        """).fetchall()
        for pri, cnt in rows:
            stats["by_privacy"][pri] = cnt

        stats["by_importance"] = {}
        rows = conn.execute("""
            SELECT importance, COUNT(*) FROM memories WHERE category != 'trash' GROUP BY importance ORDER BY COUNT(*) DESC
        """).fetchall()
        for imp, cnt in rows:
            stats["by_importance"][imp] = cnt

        row = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()
        stats["audit_records"] = row[0] if row else 0

        return stats


    def get_random_memories(self, count: int = 1,
                            category: Optional[str] = None,
                            layer: Optional[MemoryLayer] = None,
                            min_strength: Optional[float] = None) -> List[MemoryEntry]:
        """随机获取记忆（v5.1.7 新增）

        Args:
            count: 随机记忆数量
            category: 分类筛选
            layer: 记忆层级筛选
            min_strength: 最低记忆强度筛选

        Returns:
            随机记忆列表
        """
        conn = self._get_conn()
        query = "SELECT * FROM memories WHERE category != 'trash'"
        params = []

        if category:
            query += " AND category = ?"
            params.append(category)
        if layer:
            query += " AND layer = ?"
            params.append(layer.value)
        if min_strength is not None:
            query += " AND strength >= ?"
            params.append(min_strength)

        query += " ORDER BY RANDOM() LIMIT ?"
        params.append(count)

        rows = conn.execute(query, params).fetchall()
        results = [self._row_to_entry(row) for row in rows]

        if self.encrypted and self.encryption:
            for entry in results:
                try:
                    entry.content = self.encryption.decrypt(
                        EncryptedBlob(ciphertext=entry.ciphertext, nonce=entry.nonce, salt=entry.salt)
                    )
                except (ValueError, TypeError):
                    pass

        return results


    @_with_rollback
    def rename_tag(self, old_tag: str, new_tag: str) -> int:
        """重命名标签（v5.1.7 新增，v5.5.6 修复：大小写不敏感 + 空值防御）

        Args:
            old_tag: 旧标签名
            new_tag: 新标签名

        Returns:
            受影响的记忆条数
        """
        # v5.5.6 fix: 空值防御
        if not old_tag or not new_tag or not isinstance(old_tag, str) or not isinstance(new_tag, str):
            return 0
        old_tag = old_tag.strip()
        new_tag = new_tag.strip()
        if not old_tag or not new_tag:
            return 0

        conn = self._get_conn()
        count = 0

        rows = conn.execute("SELECT id, tags FROM memories WHERE category != 'trash'").fetchall()
        for row in rows:
            tags = self._safe_json_loads(row["tags"], [])
            # v5.5.6 fix: 大小写不敏感匹配，但保留其他标签的原始大小写
            new_tags = []
            changed = False
            for t in tags:
                if isinstance(t, str) and t.lower() == old_tag.lower():
                    new_tags.append(new_tag)
                    changed = True
                else:
                    new_tags.append(t)
            if changed:
                # 去重（重命名后可能产生重复标签）
                seen = set()
                deduped = []
                for t in new_tags:
                    key = t.lower() if isinstance(t, str) else str(t)
                    if key not in seen:
                        seen.add(key)
                        deduped.append(t)
                conn.execute("UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                             (json.dumps(deduped, ensure_ascii=False), time.time(), row["id"]))
                count += 1

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return count


    @_with_rollback
    def rename_category(self, old_cat: str, new_cat: str) -> int:
        """重命名分类（v5.1.7 新增）

        Args:
            old_cat: 旧分类名
            new_cat: 新分类名

        Returns:
            受影响的记忆条数
        """
        conn = self._get_conn()
        now = time.time()

        # v5.5.7 fix: 重命名分类前先读取受影响记录的 FTS 字段，用于同步 FTS 索引
        fts_rows = []
        if not self.encrypted:
            fts_rows = conn.execute(
                "SELECT rowid, content, category, tags FROM memories "
                "WHERE category = ? AND category != 'trash' AND encrypted = 0",
                (old_cat,)
            ).fetchall()

        cursor = conn.execute("""
            UPDATE memories SET category = ?, updated_at = ?
            WHERE category = ? AND category != 'trash'
        """, (new_cat, now, old_cat))

        count = cursor.rowcount

        # v5.5.7 fix: 同步更新 FTS 索引中的 category 字段（FTS5 不支持 UPDATE，先删后插）
        for fts_row in fts_rows:
            try:
                conn.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                    "VALUES('delete', ?, ?, ?, ?)",
                    (fts_row[0], fts_row[1] or "", fts_row[2] or "", fts_row[3] or "[]")
                )
                conn.execute(
                    "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                    (fts_row[0], fts_row[1] or "", new_cat, fts_row[3] or "[]")
                )
            except sqlite3.OperationalError as exc:
                # v6.7.6 F7：rename_category 带 @_with_rollback，
                # 任一行 FTS 同步失败即整批回滚，不留半同步索引。
                raise RuntimeError(
                    f"FTS rename 同步失败，拒绝提交不一致状态: {exc}") from exc

        # v6.5.7：写路径缓存失效（rename 影响全部含该 tag 的记忆）
        self._memory_cache.clear()
        conn.commit()
        return count


    def get_config_summary(self) -> Dict[str, Any]:
        """获取配置摘要（v5.1.7 新增）"""
        return {
            "db_path": str(self.db_path),
            "encrypted": self.encrypted,
            "db_size_mb": round(Path(self.db_path).stat().st_size / (1024 * 1024), 2) if Path(self.db_path).exists() else 0,
        }


    def get_db_version(self) -> int:
        """获取当前数据库版本（v5.1.8 新增；v6.7.6 保持真实值读取）"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM schema_version WHERE id = 1"
            ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.OperationalError:
            return 0


    def get_db_version_detail(self) -> Dict[str, Any]:
        """v6.7.6 F1（纯增量）：区分“版本表缺失”与“版本值 0”。"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM schema_version WHERE id = 1"
            ).fetchone()
            return {"table_exists": True, "value": int(row[0]) if row else 0}
        except sqlite3.OperationalError:
            return {"table_exists": False, "value": 0}


    def get_latest_db_version(self) -> int:
        """获取最新数据库版本（v5.1.8 新增）"""
        return self._LATEST_DB_VERSION


    @classmethod
    def _migration_text(cls, filename: str) -> str:
        """从包资源读取迁移脚本（源码树与 wheel 内均可）。"""
        from importlib.resources import files
        try:
            return files(cls._MIGRATIONS_PACKAGE).joinpath(
                filename).read_text(encoding="utf-8")
        except (ModuleNotFoundError, FileNotFoundError, OSError) as exc:
            raise RuntimeError(
                f"迁移脚本不可用：{filename}（请确认 {cls._MIGRATIONS_PACKAGE} "
                "已随包安装且 package-data 包含 *.sql）") from exc


    @classmethod
    def _discover_migration_scripts(cls) -> List[Dict[str, Any]]:
        """发现 000N_<desc>.<up|down>.sql，按 (版本, 方向, 文件名) 排序。"""
        import re as _re
        from importlib.resources import files
        pattern = _re.compile(r"^(\d{4})_([A-Za-z0-9_]+)\.(up|down)\.sql$")
        found: List[Dict[str, Any]] = []
        try:
            root = files(cls._MIGRATIONS_PACKAGE)
            for res in root.iterdir():
                match = pattern.match(res.name)
                if match and res.is_file():
                    found.append({
                        "version": int(match.group(1)),
                        "desc": match.group(2),
                        "direction": match.group(3),
                        "file": res.name,
                    })
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                f"迁移脚本包缺失：{cls._MIGRATIONS_PACKAGE}") from exc
        return sorted(found, key=lambda s: (
            s["version"], s["direction"], s["file"]))


    @staticmethod
    def _split_sql_statements(sql: str) -> List[str]:
        """按分号拆分迁移脚本，跳过空行与 -- 注释；不引入第三方 SQL 解析器。"""
        statements: List[str] = []
        buffer: List[str] = []
        for line in sql.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            buffer.append(line)
            if stripped.endswith(";"):
                statement = "\n".join(buffer).strip()
                if statement:
                    statements.append(statement)
                buffer = []
        tail = "\n".join(buffer).strip()
        if tail:
            statements.append(tail)
        return statements


    @staticmethod
    def _archived_memory_columns(conn: sqlite3.Connection) -> set:
        """v6.7.6 F-fix-1 / F24：PRAGMA 探测 archived_memories 现有列。

        迁移执行器（_init_db 存量库双保险与 migrate_to_latest）与 F24
        归档读写共用的唯一探测来源，保证「列是否存在」判定一致。
        """
        return {row[1] for row in conn.execute(
            "PRAGMA table_info(archived_memories)")}


    def _execute_sql_resource(self, conn: sqlite3.Connection,
                              filename: str, direction: str = "up") -> None:
        """在给定连接上执行一个迁移脚本（DDL 幂等冲突容忍，其余错误抛出）。"""
        for statement in self._split_sql_statements(
                self._migration_text(filename)):
            # v6.7.6 F-fix-1：ADD COLUMN 先探测后执行——_init_db 存量库
            # 双保险与后续 migrate_to_latest() 共用同一探测逻辑，两者
            # 先后执行不冲突、不重复 ADD，也不改 schema_version。
            add_col = self._ADD_COLUMN_RE.match(statement)
            if add_col is not None:
                existing = {c.lower()
                            for c in self._archived_memory_columns(conn)}
                if add_col.group(1).lower() in existing:
                    logger.info(
                        "迁移脚本 %s 跳过已存在列 archived_memories.%s"
                        "（PRAGMA 幂等探测）", filename, add_col.group(1))
                    continue
            try:
                conn.execute(statement)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                benign = (
                    "duplicate column name" in msg
                    or "already exists" in msg
                    or (direction == "down" and (
                        "no such column" in msg
                        or "cannot drop columns" in msg))
                )
                if benign:
                    logger.warning(
                        "迁移脚本 %s 跳过幂等 DDL 冲突：%s", filename, exc)
                    continue
                raise


    def _apply_migration_batch(self, scripts: List[Dict[str, Any]],
                               direction: str,
                               target_version: int) -> Dict[str, Any]:
        """整批单事务执行迁移：任一步失败回滚到起点版本。"""
        current = self.get_db_version()
        result: Dict[str, Any] = {
            "from_version": current,
            "to_version": target_version,
            "final_version": current,
            "applied": [],
            "scripts_applied": 0,
            "backup_path": None,
            "dry_run": False,
            "duration_ms": 0.0,
        }
        if not scripts:
            return result

        conn = self._get_conn()
        if conn.in_transaction:
            raise RuntimeError(
                "迁移前连接存在未提交事务，拒绝执行以避免半提交状态")
        # v0 库可能没有版本表；先建表（幂等），版本值仍保持真实 0。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                id INTEGER PRIMARY KEY,
                value INTEGER NOT NULL
            )
        """)
        # 升级前复用 backup() 钩子；备份失败即 fail-closed，不执行迁移。
        backup_path = self.backup(str(self.db_path.parent / "backups"))
        result["backup_path"] = str(backup_path)

        try:
            conn.execute("BEGIN")
            for script in scripts:
                self._execute_sql_resource(conn, script["file"], direction)
                # up: 应用 0002 后版本=2；down: 撤销 0002 后版本回退到 1。
                stamped_version = (script["version"] - 1
                                   if direction == "down" else script["version"])
                conn.execute(
                    "INSERT OR REPLACE INTO schema_version (id, value) "
                    "VALUES (1, ?)", (stamped_version,))
                result["applied"].append({
                    "version": script["version"],
                    "script": script["file"],
                    "direction": direction,
                })
            # 审计与迁移同事务：审计写入失败（SecurityError）即整批回滚。
            self._add_audit(
                "schema_migration", "", "system", "", "INTERNAL",
                details={
                    "from_version": current,
                    "to_version": target_version,
                    "direction": direction,
                    "applied": result["applied"],
                    "backup_path": result["backup_path"],
                },
                commit=False,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        result["final_version"] = target_version
        result["scripts_applied"] = len(scripts)
        # duration_ms 由公开调用方按真实起点计算覆盖（此处不重复计时）
        return result


    def migrate_to_latest(self, dry_run: bool = False) -> Dict[str, Any]:
        """迁移数据库到最新版本（v5.1.8 新增；v6.7.6 F2 纯增量 dry_run）。

        Returns:
            from_version / to_version / final_version / applied / scripts_applied
            / backup_path / dry_run / duration_ms。旧调用方读取的
            final_version 与 scripts_applied 字段语义保持不变。
        """
        start = time.time()
        current = self.get_db_version()
        target = self._LATEST_DB_VERSION
        pending = [
            script for script in self._discover_migration_scripts()
            if script["direction"] == "up"
            and current < script["version"] <= target
        ]
        if dry_run:
            return {
                "from_version": current,
                "to_version": target,
                "final_version": current,
                "applied": [{
                    "version": script["version"],
                    "script": script["file"],
                    "direction": "up",
                    "ddl": self._migration_text(script["file"]),
                } for script in pending],
                "scripts_applied": len(pending),
                "backup_path": None,
                "dry_run": True,
                "duration_ms": round((time.time() - start) * 1000, 2),
            }

        result = self._apply_migration_batch(pending, "up", target)
        result["duration_ms"] = round((time.time() - start) * 1000, 2)
        return result


    def migrate_down_to(self, target_version: int) -> Dict[str, Any]:
        """v6.7.6 F2（纯增量）：按 down 脚本降序回退到指定版本。"""
        start = time.time()
        current = self.get_db_version()
        if target_version >= current:
            raise ValueError(
                f"目标版本 v{target_version} 必须低于当前版本 v{current}")
        pending = sorted(
            [script for script in self._discover_migration_scripts()
             if script["direction"] == "down"
             and target_version < script["version"] <= current],
            key=lambda s: s["version"], reverse=True,
        )
        result = self._apply_migration_batch(pending, "down", target_version)
        result["duration_ms"] = round((time.time() - start) * 1000, 2)
        return result


    def export_as_excel(self,
                        output_path: str,
                        category: Optional[str] = None,
                        layer: Optional[MemoryLayer] = None,
                        starred_only: bool = False) -> Path:
        """导出记忆为 Excel 格式（v5.1.9 新增，v5.2.9 安全加固：路径校验 + CSV 公式注入防护）

        Args:
            output_path: 输出文件路径
            category: 限定分类
            layer: 限定层级
            starred_only: 仅导出收藏的记忆

        Returns:
            导出文件的 Path 对象
        """
        entries = self.list_memories(
            category=category,
            layer=layer,
            starred=starred_only if starred_only else None,
            limit=100000,
        )

        # v5.2.9 安全加固：路径校验
        out = _safe_path(output_path, allowed_exts={".xlsx", ".csv"})
        out.parent.mkdir(parents=True, exist_ok=True)

        # v5.2.9 安全加固：CSV/XLSX 公式注入防护
        def _cell_safe(v, max_len=5000):
            if v is None:
                return ""
            s = str(v)[:max_len]
            if s and s[0] in ("=", "+", "-", "@"):
                return "\t" + s
            return s

        try:
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "记忆数据"

            header_fill = PatternFill(start_color="4A90D9", end_color="4A90D9", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF")
            center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
            thin_border = Border(
                left=Side(style='thin'),
                right=Side(style='thin'),
                top=Side(style='thin'),
                bottom=Side(style='thin')
            )

            headers = [
                "ID", "内容", "分类", "标签", "隐私等级", "重要性",
                "类型", "层级", "访问次数", "创建时间", "更新时间", "收藏"
            ]
            ws.append(headers)

            for col_num, _header in enumerate(headers, 1):
                cell = ws.cell(row=1, column=col_num)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = center_align
                cell.border = thin_border

            def _fmt_time(ts: float) -> str:
                return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

            for row_num, entry in enumerate(entries, 2):
                ws.append([
                    _cell_safe(entry.id, 64),
                    _cell_safe(entry.content, 500),
                    _cell_safe(entry.category, 256),
                    _cell_safe(", ".join(entry.tags) if entry.tags else "", 1024),
                    _cell_safe(entry.privacy.value, 32),
                    _cell_safe(entry.importance.value, 32),
                    _cell_safe(entry.memory_type.value, 32),
                    _cell_safe(entry.layer.value, 32),
                    _cell_safe(entry.access_count, 32),
                    _cell_safe(_fmt_time(entry.created_at), 32),
                    _cell_safe(_fmt_time(entry.updated_at), 32),
                    "⭐" if entry.starred else "",
                ])

                for col_num in range(1, len(headers) + 1):
                    cell = ws.cell(row=row_num, column=col_num)
                    cell.border = thin_border
                    cell.alignment = center_align

            ws.column_dimensions['A'].width = 22
            ws.column_dimensions['B'].width = 50
            ws.column_dimensions['C'].width = 15
            ws.column_dimensions['D'].width = 25
            ws.column_dimensions['E'].width = 12
            ws.column_dimensions['F'].width = 10
            ws.column_dimensions['G'].width = 12
            ws.column_dimensions['H'].width = 14
            ws.column_dimensions['I'].width = 10
            ws.column_dimensions['J'].width = 18
            ws.column_dimensions['K'].width = 18
            ws.column_dimensions['L'].width = 6

            wb.save(str(out))
        except ImportError:
            import csv
            out_csv = Path(str(out).replace('.xlsx', '.csv'))
            with open(str(out_csv), 'w', encoding='utf-8-sig', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(["ID", "内容", "分类", "标签", "隐私等级", "重要性", "类型", "层级", "访问次数", "创建时间", "更新时间", "收藏"])
                for entry in entries:
                    writer.writerow([
                        _cell_safe(entry.id, 64),
                        _cell_safe(entry.content, 500),
                        _cell_safe(entry.category, 256),
                        _cell_safe(", ".join(entry.tags) if entry.tags else "", 1024),
                        _cell_safe(entry.privacy.value, 32),
                        _cell_safe(entry.importance.value, 32),
                        _cell_safe(entry.memory_type.value, 32),
                        _cell_safe(entry.layer.value, 32),
                        _cell_safe(entry.access_count, 32),
                        _cell_safe(entry.created_at, 32),
                        _cell_safe(entry.updated_at, 32),
                        _cell_safe(entry.starred, 8),
                    ])
            out = out_csv

        # v6.8.0 安全修复：0644 → 0600。Excel/CSV 导出含记忆明文（500 字符/
        # 条），与 JSON 导出及密钥文件（0600 惯例）对齐，杜绝同机其他用户可读。
        try:
            import stat
            import os
            os.chmod(out, stat.S_IRUSR | stat.S_IWUSR)
        except (OSError, ImportError):
            pass

        return out


    def import_from_excel(self,
                          input_path: str,
                          target_category: Optional[str] = None,
                          target_layer: Optional[MemoryLayer] = None) -> Dict[str, int]:
        """从 Excel 文件导入记忆（v5.1.9 新增，v5.2.9 安全加固：路径校验 + 长度限制 + 枚举白名单）

        Args:
            input_path: Excel 文件路径
            target_category: 目标分类（覆盖文件中的分类）
            target_layer: 目标记忆层级

        Returns:
            {imported, skipped, failed}
        """
        # v5.2.9 安全加固：路径校验 + 大小限制
        path = _safe_path(input_path, must_exist=True,
                          allowed_exts={".xlsx", ".xls", ".csv"},
                          max_size=500 * 1024 * 1024)

        entries = []
        _MAX_CONTENT = 50000  # v5.5.7 fix: 与 add_memory 的 50K 限制一致
        _MAX_CAT = 256
        _MAX_TAG = 128
        _MAX_TAGS = 64
        _MAX_ROWS = 100000

        try:
            import openpyxl
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            ws = wb.active

            headers = {}
            header_row = next(ws.iter_rows(values_only=True))
            for col_num, cell in enumerate(header_row, 1):
                h = str(cell).strip().lower() if cell is not None else ""
                if h:
                    headers[h] = col_num

            content_col = headers.get("内容", 2)
            category_col = headers.get("分类", 3)
            tags_col = headers.get("标签", 4)
            privacy_col = headers.get("隐私等级", 5)
            importance_col = headers.get("重要性", 6)
            layer_col = headers.get("层级", 8)

            row_count = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                row_count += 1
                if row_count > _MAX_ROWS:
                    break
                cell_content = row[content_col - 1] if content_col - 1 < len(row) else None
                if cell_content and str(cell_content).strip():
                    content = str(cell_content).strip()[:_MAX_CONTENT]
                    cat_cell = row[category_col - 1] if category_col - 1 < len(row) else None
                    category = target_category or (
                        str(cat_cell).strip()[:_MAX_CAT] if cat_cell else "general"
                    )
                    tags_cell = row[tags_col - 1] if tags_col - 1 < len(row) else None
                    tags_str = str(tags_cell).strip() if tags_cell else ""
                    tags = [t.strip()[:_MAX_TAG] for t in tags_str.split(',') if t.strip()][:_MAX_TAGS] if tags_str else []
                    priv_cell = row[privacy_col - 1] if privacy_col - 1 < len(row) else None
                    privacy_str = str(priv_cell).strip() if priv_cell else "internal"
                    imp_cell = row[importance_col - 1] if importance_col - 1 < len(row) else None
                    importance_str = str(imp_cell).strip() if imp_cell else "medium"
                    lay_cell = row[layer_col - 1] if layer_col - 1 < len(row) else None
                    layer_str = str(lay_cell).strip() if lay_cell else "short_term"

                    entries.append({
                        "content": content,
                        "category": category,
                        "tags": tags,
                        "privacy": privacy_str,
                        "importance": importance_str,
                        "layer": layer_str,
                    })
        except ImportError:
            import csv
            with open(str(path), 'r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f)
                row_count = 0
                for row in reader:
                    row_count += 1
                    if row_count > _MAX_ROWS:
                        break
                    if row.get("内容") and str(row["内容"]).strip():
                        content = str(row["内容"]).strip()[:_MAX_CONTENT]
                        cat_val = str(row.get("分类", "") or "general").strip()
                        category = target_category or (cat_val[:_MAX_CAT] if cat_val else "general")
                        tags_str = str(row.get("标签", ""))
                        tags = [t.strip()[:_MAX_TAG] for t in tags_str.split(',') if t.strip()][:_MAX_TAGS] if tags_str else []
                        privacy_str = str(row.get("隐私等级", "internal")).strip()
                        importance_str = str(row.get("重要性", "medium")).strip()
                        layer_str = str(row.get("层级", "short_term")).strip()

                        entries.append({
                            "content": content,
                            "category": category,
                            "tags": tags,
                            "privacy": privacy_str,
                            "importance": importance_str,
                            "layer": layer_str,
                        })

        imported = 0
        skipped = 0
        failed = 0

        # v5.2.9 安全加固：条数限制
        if len(entries) > _MAX_ROWS:
            entries = entries[:_MAX_ROWS]

        for entry_data in entries:
            try:
                existing = None
                rows = self._get_conn().execute(
                    "SELECT id FROM memories WHERE content = ? AND category = ?",
                    (entry_data["content"][:5000], entry_data["category"][:_MAX_CAT])
                ).fetchall()
                if rows:
                    existing = rows[0][0]

                if existing:
                    skipped += 1
                    continue

                self.add_memory(
                    content=entry_data["content"],
                    category=entry_data["category"],
                    tags=entry_data["tags"],
                    privacy=PrivacyLevel.from_string(entry_data["privacy"]),
                    importance=Importance.from_string(entry_data["importance"]),
                    layer=target_layer or MemoryLayer.from_string(entry_data["layer"]),
                )
                imported += 1
            except (ValueError, TypeError, KeyError):
                failed += 1

        return {"imported": imported, "skipped": skipped, "failed": failed}


    def copy_memory(self,
                    entry_id: str,
                    new_category: str,
                    actor: str = "",
                    session_id: str = "") -> bool:
        """复制记忆到新分类（v5.1.9 新增）

        创建一条新的记忆条目，内容与原条目相同，但分类为新分类。

        Args:
            entry_id: 原记忆 ID
            new_category: 新分类名
            actor: 操作者
            session_id: 会话 ID

        Returns:
            是否复制成功
        """
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            return False

        original = self._row_to_entry(row)

        new_entry = self.add_memory(
            content=original.content,
            category=new_category,
            tags=original.tags,
            privacy=original.privacy,
            importance=original.importance,
            memory_type=original.memory_type,
            layer=original.layer,
            source_session=original.source_session,
            source_agent=original.source_agent,
            starred=original.starred,
            metadata={"_copied_from": original.id, **original.metadata},
        )

        self._add_audit(
            "copy", entry_id, actor, session_id, original.privacy.value,
            details={"message": f"复制到 {new_category}", "new_id": new_entry.id}
        )
        return True


    def move_memory(self,
                    entry_id: str,
                    new_category: str,
                    actor: str = "",
                    session_id: str = "") -> bool:
        """移动记忆到新分类（v5.1.9 新增）

        修改记忆的分类为新分类，同时同步更新 FTS 索引。

        Args:
            entry_id: 记忆 ID
            new_category: 新分类名
            actor: 操作者
            session_id: 会话 ID

        Returns:
            是否移动成功
        """
        conn = self._get_conn()
        # v5.5.5 fix: 同时获取 privacy 用于审计日志
        row = conn.execute("SELECT category, privacy FROM memories WHERE id = ?", (entry_id,)).fetchone()
        if not row or row["category"] == "trash":
            return False

        old_category = row["category"]
        # v6.7.3 清理：now 死变量——updated_at 由 update_memory 内部统一设置

        self.update_memory(
            entry_id=entry_id,
            category=new_category,
            actor=actor,
            session_id=session_id,
        )

        self._add_audit(
            "move", entry_id, actor, session_id,
            row["privacy"] if row["privacy"] else "",
            details={"message": f"从 {old_category} 移动到 {new_category}"}
        )
        return True
