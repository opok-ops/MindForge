"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    EncryptedBlob,
    List,
    MemoryLayer,
    Optional,
    SecurityError,
    Tuple,
    _MAGIC_DERIVED_V2,
    _vector_dim_mismatch_warned,
    _with_rollback,
    base64,
    hashlib,
    hmac,
    json,
    logger,
    os,
    re,
    sqlite3,
    threading,
    time,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class SearchVectorMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    @property
    def embedding_engine(self):
        """懒加载 EmbeddingEngine 单例"""
        if not hasattr(self, '_embedding_eng'):
            try:
                from mindforge.core.embedding import EmbeddingEngine
                self._embedding_eng = EmbeddingEngine()
            except Exception:
                self._embedding_eng = None
        return self._embedding_eng


    def _seal_blob(self, raw: bytes) -> bytes:
        """将 v1 裸向量 bytes 封装为 v2 加密 blob。"""
        if self.encryption is None:
            raise SecurityError("派生数据加密需要可用的加密引擎")
        sealed = self.encryption.encrypt(base64.b64encode(raw).decode("ascii"))
        return (_MAGIC_DERIVED_V2 + sealed.nonce + sealed.salt
                + sealed.ciphertext)


    def _unseal_blob(self, blob):
        """按魔数判别格式：v1 原样返回；v2 解密并还原 float32 bytes。"""
        if blob is None:
            return blob
        raw = bytes(blob)
        if not raw.startswith(_MAGIC_DERIVED_V2):
            return raw  # v1 明文 float32：字节级兼容
        if len(raw) < 32 or self.encryption is None:
            raise SecurityError("加密向量 blob 格式损坏或缺少加密引擎")
        sealed = EncryptedBlob(
            ciphertext=raw[32:], nonce=raw[4:16], salt=raw[16:32],
            algorithm="AES-256-GCM", kdf_params=self.encryption.kdf_params,
        )
        return base64.b64decode(self.encryption.decrypt(sealed))


    def _get_encrypt_derived_meta(self) -> bool:
        """读取持久化开关状态；未迁移（无 meta 表）的旧库返回 False。"""
        try:
            row = self._get_conn().execute(
                "SELECT value FROM mindforge_meta "
                "WHERE key = 'encrypt_derived'").fetchone()
        except sqlite3.OperationalError:
            return False
        return bool(row and str(row[0]).strip().lower() in
                    {"1", "true", "yes", "on"})


    def _set_encrypt_derived_meta(self, enabled: bool) -> None:
        """持久化开关状态到 mindforge_meta（未迁移的旧库安全跳过）。"""
        try:
            conn = self._get_conn()
            conn.execute(
                "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                "VALUES('encrypt_derived', ?)", ("1" if enabled else "0",))
            conn.commit()
        except sqlite3.OperationalError:
            logger.debug("mindforge_meta 表不存在，跳过派生加密开关持久化")


    def _count_sealed_embeddings(self) -> int:
        """统计库中 v2 blob 数量（Q7/R-C1：rekey fail-closed 的依据）。"""
        try:
            row = self._get_conn().execute(
                "SELECT COUNT(*) FROM memory_embeddings "
                "WHERE substr(embedding, 1, 4) = ?",
                (_MAGIC_DERIVED_V2,)).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.OperationalError:
            return 0


    def _store_embedding(self, memory_id: str, text_content: str,
                         commit: bool = True):
        """为记忆生成并存储嵌入向量

        Args:
            memory_id: 记忆 ID
            text_content: 用于生成向量的文本（解密后的明文内容）
            commit: v6.7.6 纯增量参数（默认 True 保持旧行为）；
                F20 可将向量写入纳入调用方主事务（传 False）。
        """
        engine = self.embedding_engine
        if engine is None or not engine.is_available:
            return
        vec = engine.encode(text_content)
        if vec is None:
            return
        raw = engine.serialize(vec)
        # 默认关：blob 与 v6.7.5 字节级一致；开启且为加密库才封 v2。
        blob = self._seal_blob(raw) if self.encrypt_derived else raw
        now = time.time()
        conn = self._get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO memory_embeddings"
            " (memory_id, embedding, model_name, dimension, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (memory_id, blob, engine.model_name, engine.dimension, now, now)
        )
        if commit:
            conn.commit()


    def _delete_embedding(self, memory_id: str):
        """删除记忆的嵌入向量"""
        conn = self._get_conn()
        conn.execute(
            "DELETE FROM memory_embeddings WHERE memory_id = ?",
            (memory_id,)
        )
        conn.commit()


    def _get_all_embeddings(self, limit: int = 100000) -> list:
        """获取所有记忆的嵌入向量（用于向量召回）

        Returns:
            [(memory_id, embedding_blob), ...]
        """
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT me.memory_id, me.embedding"
            " FROM memory_embeddings me"
            " INNER JOIN memories m ON m.id = me.memory_id"
            " WHERE m.category != 'trash'"
            " LIMIT ?",
            (limit,)
        ).fetchall()
        # v6.7.6 F5：按魔数透明解封，v1/v2 混合库均可读取。
        return [(row[0], self._unseal_blob(row[1])) for row in rows]


    def _archived_crypto_columns_available(self) -> bool:
        """v6.7.6 F24：探测 0002 迁移是否已加归档密文列。

        未迁移的存量库没有这些列，按 DEFAULT（encrypted=0）走旧语义；
        本方法只做读取探测，不执行任何 DDL。F-fix-1：与迁移执行器共用
        _archived_memory_columns() 的同一 PRAGMA 探测来源。
        """
        cached = getattr(self, "_archived_crypto_cols", None)
        if cached is None:
            try:
                cols = self._archived_memory_columns(self._get_conn())
                cached = {"encrypted", "ciphertext", "nonce", "salt",
                          "kdf_params"}.issubset(cols)
            except sqlite3.Error:
                cached = False
            self._archived_crypto_cols = cached
        return cached


    def auto_archive(self, max_age_hours: int = 24,
                     layer: str = "sensory",
                     actor: str = "system") -> Dict[str, Any]:
        """自动归档过期记忆（v5.4.6 新增）

        将到期的感官层/短期层记忆移到 archived_memories 表，
        而非直接删除。可配置保留天数，支持手动恢复。

        Args:
            max_age_hours: 最大保留时长（小时）
            layer: 记忆层级（sensory/short_term）
            actor: 操作者

        Returns:
            {archived, layer, max_age_hours}
        """
        conn = self._get_conn()
        now = time.time()
        cutoff_time = now - (max_age_hours * 3600)

        # v6.7.6 F24：迁移后额外取加密字段，归档时保留原始密文态。
        select_cols = (
            "id, content, category, tags, privacy, importance,"
            " memory_type, layer, source_session, source_agent, metadata,"
            " created_at, updated_at"
        )
        crypto_cols = self._archived_crypto_columns_available()
        if crypto_cols:
            select_cols += ", encrypted, ciphertext, nonce, salt"
        rows = conn.execute(
            "SELECT " + select_cols
            + " FROM memories"
            # v6.5.8：created_at <= cutoff（Windows 15.6ms 计时精度下
            # max_age_hours=0 时 created_at 与 cutoff 同 tick，严格
            # < 恒 False → 归档 0 条；Linux 高精度时钟从未暴露）
            + " WHERE layer = ? AND category != 'trash' AND created_at <= ?",
            (layer, cutoff_time)
        ).fetchall()

        if not rows:
            return {"archived": 0, "failed": 0, "failed_ids": [],
                    "layer": layer, "max_age_hours": max_age_hours}

        archived_count = 0
        failed_ids: List[str] = []
        for row in rows:
            try:
                import uuid as _uuid
                archive_id = str(_uuid.uuid4())
                arch_cols = [
                    "id", "original_id", "content", "category", "tags",
                    "privacy", "importance", "memory_type", "layer",
                    "source_session", "source_agent", "metadata",
                    "original_created_at", "original_updated_at",
                    "archived_at", "archived_reason",
                ]
                arch_vals = [
                    archive_id, row["id"], row["content"], row["category"],
                    row["tags"], row["privacy"], row["importance"],
                    row["memory_type"], row["layer"], row["source_session"],
                    row["source_agent"], row["metadata"],
                    row["created_at"], row["updated_at"], now, "expired",
                ]
                if crypto_cols:
                    # v6.7.6 F24：密文随归档保留，恢复时可原样重建。
                    arch_cols += ["encrypted", "ciphertext", "nonce",
                                  "salt", "kdf_params"]
                    arch_vals += [
                        int(row["encrypted"] or 0), row["ciphertext"],
                        row["nonce"], row["salt"], "",
                    ]
                conn.execute(
                    "INSERT OR REPLACE INTO archived_memories ("
                    + ", ".join(arch_cols) + ") VALUES ("
                    + ", ".join(["?"] * len(arch_cols)) + ")",
                    arch_vals,
                )
                # v6.6.2 修复（P2）：contentless FTS5 的 'delete' 必须与索引
                # 中的当前值精确匹配——此前用空串调 'delete' 造成词项/文档
                # 不一致（v6.6.1 cleanup_expired 缺陷 #4 同款）。UPDATE 前先
                # 抓取旧 FTS 值：删旧值 → 以 trash 标记行重插。
                old_fts = None
                if not self.encrypted:
                    old_fts = conn.execute(
                        "SELECT rowid, content, category, tags FROM memories "
                        "WHERE id = ? AND category != 'trash'",
                        (row["id"],)).fetchone()
                # 软删除原记忆
                conn.execute(
                    "UPDATE memories SET category = 'trash',"
                    " metadata = JSON_SET(metadata, '$.archived_id', ?),"
                    " updated_at = ? WHERE id = ?",
                    (archive_id, now, row["id"])
                )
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
                # 删除嵌入向量
                conn.execute(
                    "DELETE FROM memory_embeddings WHERE memory_id = ?",
                    (row["id"],)
                )
                archived_count += 1
            except Exception as e:
                # v5.6.5 P1 #6：不再静默吞掉锁超时/磁盘满等严重错误，记录并计数
                failed_ids.append(row["id"])
                logger.error("auto_archive 归档失败 memory=%s: %s", row["id"], e)
                continue

        conn.commit()

        # 审计日志
        if archived_count > 0:
            try:
                conn.execute(
                    "INSERT INTO audit_log (id, memory_id, action, actor,"
                    " session_id, details, timestamp)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (str(_uuid.uuid4()), "", "auto_archive", actor, "",
                     json.dumps({"count": archived_count, "layer": layer,
                                 "max_age_hours": max_age_hours}), now)
                )
                conn.commit()
            except Exception as e:
                logger.error("auto_archive 审计日志写入失败: %s", e)
        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()

        return {"archived": archived_count, "failed": len(failed_ids),
                "failed_ids": failed_ids, "layer": layer,
                "max_age_hours": max_age_hours}


    def archive_memories_by_ids(self, memory_ids: List[str],
                                reason: str = "decayed",
                                actor: str = "system") -> int:
        """按记忆 ID 批量归档（v5.6.0 新增：衰减 GC 用）

        将指定的记忆从 memories 表移到 archived_memories 表，
        用于强度衰减后的自动归档。

        Args:
            memory_ids: 要归档的记忆 ID 列表
            reason: 归档原因（decayed/manual/expired）
            actor: 操作者

        Returns:
            成功归档的数量
        """
        if not memory_ids:
            return 0

        import uuid as _uuid
        conn = self._get_conn()
        now = time.time()
        archived_count = 0

        # v6.7.6 F24：与 auto_archive 同语义，迁移后保留密文态。
        crypto_cols = self._archived_crypto_columns_available()
        select_cols = (
            "id, content, category, tags, privacy, importance,"
            " memory_type, layer, source_session, source_agent, metadata,"
            " created_at, updated_at"
        )
        if crypto_cols:
            select_cols += ", encrypted, ciphertext, nonce, salt"
        for mid in memory_ids:
            row = conn.execute(
                "SELECT " + select_cols
                + " FROM memories WHERE id = ? AND category != 'trash'",
                (mid,)
            ).fetchone()
            if not row:
                continue

            try:
                archive_id = str(_uuid.uuid4())
                arch_cols = [
                    "id", "original_id", "content", "category", "tags",
                    "privacy", "importance", "memory_type", "layer",
                    "source_session", "source_agent", "metadata",
                    "original_created_at", "original_updated_at",
                    "archived_at", "archived_reason",
                ]
                arch_vals = [
                    archive_id, row["id"], row["content"], row["category"],
                    row["tags"], row["privacy"], row["importance"],
                    row["memory_type"], row["layer"], row["source_session"],
                    row["source_agent"], row["metadata"],
                    row["created_at"], row["updated_at"], now, reason,
                ]
                if crypto_cols:
                    arch_cols += ["encrypted", "ciphertext", "nonce",
                                  "salt", "kdf_params"]
                    arch_vals += [
                        int(row["encrypted"] or 0), row["ciphertext"],
                        row["nonce"], row["salt"], "",
                    ]
                conn.execute(
                    "INSERT OR REPLACE INTO archived_memories ("
                    + ", ".join(arch_cols) + ") VALUES ("
                    + ", ".join(["?"] * len(arch_cols)) + ")",
                    arch_vals,
                )
                # v6.6.2 修复（P2）：UPDATE 前先抓取旧 FTS 值，'delete' 用
                # 真实旧值而非空串（v6.6.1 cleanup_expired 同款），删旧值
                # → 以 trash 标记行重插，保持词项/文档一致。
                old_fts = None
                if not self.encrypted:
                    old_fts = conn.execute(
                        "SELECT rowid, content, category, tags FROM memories "
                        "WHERE id = ? AND category != 'trash'",
                        (mid,)).fetchone()
                conn.execute(
                    "UPDATE memories SET category = 'trash',"
                    " metadata = JSON_SET(metadata, '$.archived_id', ?),"
                    " updated_at = ? WHERE id = ?",
                    (archive_id, now, row["id"])
                )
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
                conn.execute(
                    "DELETE FROM memory_embeddings WHERE memory_id = ?",
                    (row["id"],)
                )
                archived_count += 1
            except Exception:
                continue

        conn.commit()

        # v6.5.7：写路径缓存失效
        for _mid in memory_ids:
            if isinstance(_mid, str) and _mid:
                self._memory_cache.invalidate(_mid)

        if archived_count > 0:
            try:
                conn.execute(
                    "INSERT INTO audit_log (id, memory_id, action, actor,"
                    " session_id, details, timestamp)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (str(_uuid.uuid4()), "", "archive_by_decay", actor, "",
                     json.dumps({"count": archived_count, "reason": reason,
                                 "memory_ids": memory_ids[:50]}), now)
                )
                conn.commit()
            except Exception as _audit_err:
                logger.warning("归档 %d 条记忆后写入审计日志失败: %s",
                               archived_count, _audit_err)

        return archived_count


    def list_archived(self, layer: Optional[str] = None,
                      category: Optional[str] = None,
                      limit: int = 50,
                      offset: int = 0) -> List[Dict[str, Any]]:
        """列出归档记忆（v5.4.6 新增）"""
        conn = self._get_conn()
        query = "SELECT * FROM archived_memories WHERE 1=1"
        params = []
        if layer:
            query += " AND layer = ?"
            params.append(layer)
        if category:
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY archived_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]


    @_with_rollback
    def restore_archived(self, archive_id: str,
                         actor: str = "system") -> Dict[str, Any]:
        """从归档恢复记忆（v5.4.6 新增）

        Args:
            archive_id: 归档记录 ID
            actor: 操作者

        Returns:
            {restored, memory_id, error}
        """
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM archived_memories WHERE id = ?",
            (archive_id,)
        ).fetchone()

        if not row:
            return {"restored": False, "error": "归档记录不存在"}

        now = time.time()
        original_id = row["original_id"]
        restored_ids = {original_id} if original_id else set()

        # 恢复到 memories 表（如果原记录还在 trash 中则恢复，否则新建）
        existing = conn.execute(
            "SELECT id FROM memories WHERE id = ?", (original_id,)
        ).fetchone()

        if existing:
            # 恢复原记录
            conn.execute(
                "UPDATE memories SET category = ?, updated_at = ?"
                " WHERE id = ?",
                (row["category"], now, original_id)
            )
            # 重新加入 FTS（先删 trash 旧项再插恢复值，避免同 rowid 重复行）
            if not self.encrypted:
                _old_fts = conn.execute(
                    "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                    (original_id,)).fetchone()
                if _old_fts is not None and _old_fts[2] != row["category"]:
                    self._sync_fts(conn, original_id, _old_fts[1],
                                   row["category"], row["tags"],
                                   mode="update", old_fts_row=_old_fts)
                else:
                    self._sync_fts(conn, original_id, row["content"],
                                   row["category"], row["tags"], mode="insert")
        else:
            # 原记录已硬删除，新建
            # v6.7.6 F24：按归档记录的加密状态重建，不再固定 encrypted=0。
            import uuid as _uuid
            row_keys = set(row.keys())
            enc = int(row["encrypted"] or 0) if "encrypted" in row_keys else 0
            cipher = row["ciphertext"] if "ciphertext" in row_keys else None
            nonce = row["nonce"] if "nonce" in row_keys else None
            salt = row["salt"] if "salt" in row_keys else None
            if enc == 1 and not (cipher and nonce and salt):
                # 旧归档记录缺密文：按明文内容恢复，保持 v6.7.5 语义，
                # 绝不产出 encrypted=1 但无密文的不可解空记录。
                enc = 0
            new_id = str(_uuid.uuid4())
            restored_ids.add(new_id)
            mem_cols = [
                "id", "content", "category", "tags", "privacy", "importance",
                "memory_type", "layer", "encrypted", "access_count",
                "strength", "forgetting_score", "source_session",
                "source_agent", "metadata", "created_at", "updated_at",
            ]
            mem_vals = [
                new_id, row["content"], row["category"], row["tags"],
                row["privacy"], row["importance"], row["memory_type"],
                row["layer"], enc, 0, 1.0, 0.0, row["source_session"],
                row["source_agent"], row["metadata"],
                row["original_created_at"], now,
            ]
            if enc == 1:
                mem_cols += ["ciphertext", "nonce", "salt"]
                mem_vals += [cipher, nonce, salt]
            conn.execute(
                "INSERT INTO memories (" + ", ".join(mem_cols) + ") VALUES ("
                + ", ".join(["?"] * len(mem_cols)) + ")",
                mem_vals,
            )
            if not self.encrypted:
                conn.execute(
                    "INSERT INTO memory_fts(rowid, content, category, tags)"
                    " VALUES((SELECT rowid FROM memories WHERE id = ?), ?, ?, ?)",
                    (new_id, row["content"], row["category"], row["tags"])
                )

        # 删除归档记录
        conn.execute("DELETE FROM archived_memories WHERE id = ?", (archive_id,))
        # Y6 修复：原代码 `for _mid in archive_id` 按字符遍历字符串，真正失效的
        # 是垃圾单字符 key；改为对 original_id 与新记录 id 精准失效缓存。
        for _mid in restored_ids:
            self._memory_cache.invalidate(_mid)
        # v6.9.29：恢复归档回 memories 后同事务同步盲索引（_blind_index_sync_tx
        # 内部自行判断 ready 与加密引擎，未 ready 时安全跳过）。明文仅在内存中
        # 用于计算 token HMAC，绝不写回 content 列或 FTS。先删旧 token_hash 再
        # 插入新哈希，保证恢复后无孤儿盲行且索引状态保持 ready。
        if self.encrypted and self.encryption and restored_ids:
            _blind_items: List[Tuple[str, str]] = []
            for _rid in sorted(restored_ids):
                _r = conn.execute(
                    "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
                    (_rid,)).fetchone()
                if _r is not None:
                    _blind_items.append(
                        (_rid, self._plaintext_for_index(self._row_to_entry(_r))))
            if _blind_items:
                self._blind_index_sync_tx(conn, _blind_items)
        conn.commit()

        return {"restored": True, "memory_id": original_id}


    def purge_archived(self, older_than_days: int = 90,
                       actor: str = "system") -> int:
        """永久删除过期的归档记忆（v5.4.6 新增）

        Args:
            older_than_days: 归档超过 N 天的记忆将被永久删除
            actor: 操作者

        Returns:
            删除数量
        """
        conn = self._get_conn()
        now = time.time()
        cutoff = now - (older_than_days * 86400)
        cursor = conn.execute(
            "DELETE FROM archived_memories WHERE archived_at < ?",
            (cutoff,)
        )
        count = cursor.rowcount
        conn.commit()
        return count


    @staticmethod
    def _deserialize_vector_fallback(blob: bytes, expected_dim: int) -> Optional[List[float]]:
        """engine 不可用时的通用向量反序列化（v5.4.7 新增）

        格式与 EmbeddingEngine.serialize 一致：float32 小端序。
        """
        import struct
        if not blob:
            return None
        count = len(blob) // 4
        if count != expected_dim:
            return None
        try:
            return list(struct.unpack(f'<{count}f', blob))
        except struct.error:
            return None


    @staticmethod
    def _cosine_similarity_batch_fallback(
        query_vec: List[float],
        candidates: List[Tuple[str, List[float]]],
        top_k: int = 20,
    ) -> List[Tuple[str, float]]:
        """engine 不可用时的批量余弦相似度计算（v5.4.7 新增）"""
        if not query_vec or not candidates:
            return []
        scored = []
        for mem_id, vec in candidates:
            if not vec or len(vec) != len(query_vec):
                continue
            dot = sum(a * b for a, b in zip(query_vec, vec, strict=True))
            norm1 = sum(a * a for a in query_vec) ** 0.5
            norm2 = sum(b * b for b in vec) ** 0.5
            if norm1 == 0.0 or norm2 == 0.0:
                continue
            score = max(-1.0, min(1.0, dot / (norm1 * norm2)))
            scored.append((mem_id, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]


    def _score_vector_chunk(self, vec, chunk, engine, heap, pool):
        """计算一个分块的余弦分并并入全局有界最小堆（v5.6.5 P2 #12）

        v6.5.0：chunk 元素为 (memory_id, raw_blob) 时走 numpy 零拷贝
        快路径——blob 拼接后 frombuffer 直接成 (N, dim) 矩阵，省去逐条
        Python 列表反序列化与 list→ndarray 转换（数千条库下扫描快
        一个数量级）。维度不齐或 numpy 不可用时回退原路径。
        """
        import heapq
        # v6.5.0 numpy 零拷贝快路径（raw blob 输入）
        if chunk and isinstance(chunk[0][1], (bytes, bytearray, memoryview)):
            try:
                import numpy as np
                dim = len(vec)
                blobs = [b for _, b in chunk]
                if dim > 0 and all(len(b) == dim * 4 for b in blobs):
                    q = np.asarray(vec, dtype=np.float32)
                    qn = float(np.linalg.norm(q))
                    if qn > 0:
                        mat = np.frombuffer(
                            b"".join(blobs), dtype='<f4'
                        ).reshape(len(blobs), dim)
                        norms = np.linalg.norm(mat, axis=1)
                        denom = norms * qn
                        ok = denom > 0
                        scores = np.zeros(len(blobs), dtype=np.float32)
                        scores[ok] = (mat[ok] @ q) / denom[ok]
                        for (mid, _), sc in zip(chunk, scores, strict=True):
                            sc = float(sc)
                            if len(heap) < pool:
                                heapq.heappush(heap, (sc, mid))
                            elif sc > heap[0][0]:
                                heapq.heapreplace(heap, (sc, mid))
                        return
            except ImportError:
                pass
            # v6.5.1 修复：无 numpy / 维度不齐时 blob 必须解码回 list 走
            # 兜底打分——此前 bytes 直传 cosine_similarity_batch 会被
            # 维度校验（len(blob)=4×dim ≠ dim）静默过滤成空结果，
            # vector 路在无 numpy 环境（如 Python 3.10 CI）整体失效
            dim = len(vec)
            decoded = []
            for mid, b in chunk:
                dv = (engine.deserialize(bytes(b)) if engine is not None
                      else self._deserialize_vector_fallback(bytes(b), dim))
                if dv and len(dv) == dim:
                    decoded.append((mid, dv))
            chunk = decoded
        # 原路径：engine 批量 cos（或纯 Python 兜底）
        if engine is not None and engine.is_available:
            part = engine.cosine_similarity_batch(vec, chunk, top_k=len(chunk))
        else:
            part = self._cosine_similarity_batch_fallback(vec, chunk, top_k=len(chunk))
        for mem_id, score in part:
            score = float(score)
            if len(heap) < pool:
                heapq.heappush(heap, (score, mem_id))
            elif score > heap[0][0]:
                heapq.heapreplace(heap, (score, mem_id))


    def vector_search(self, query: str = "", top_k: int = 20,
                      categories=None,
                      layers=None,
                      query_vector: Optional[List[float]] = None,
                      max_scan: Optional[int] = None,
                      ) -> List[Dict[str, Any]]:
        """向量语义搜索（v5.4.5 新增，v5.4.7 修复；v6.9.28 R3 取消 10 万硬顶）

        使用嵌入向量计算余弦相似度，召回语义相近但用词不同的记忆。

        v5.4.7 改进：支持传入预计算的 query_vector，当 embedding engine
        不可用时（如 sentence-transformers 被卸载），仍可利用已有向量检索。
        v6.9.28 R3：默认流式扫描全量嵌入表（无 100,000 条硬截断），配合有界
        最小堆使 Python 侧堆内存恒为 O(top_k)；max_scan 仅作显式可选上限。

        Args:
            query: 搜索查询（当 query_vector 未提供时，用于 encode）
            top_k: 返回前 k 个结果
            categories: 限定分类列表
            layers: 限定层级列表
            query_vector: 预计算的查询向量（可选）。提供后跳过 engine.encode()。
            max_scan: 可选扫描条数上限（默认 None/<=0 不限制，全量流式扫描）。

        Returns:
            [{entry, score, strategy: 'vector'}, ...]
        """
        if int(top_k) <= 0:
            return []
        engine = self.embedding_engine

        # 确定最终使用的查询向量
        vec = query_vector
        if vec is None:
            # 没有预计算向量，需要 engine 来 encode
            if engine is None or not engine.is_available:
                return []
            vec = engine.encode(query)
            if vec is None:
                return []

        # v5.6.5 P2 #12：分块流式扫描嵌入表并用有界最小堆维护全局 top-(top_k*2)，
        # 不再一次性 fetchall 全部 blob 并把每条都反序列化成 float 列表。
        pool = top_k * 2
        scan_chunk = 2048
        heap = []  # (score, mem_id) 最小堆
        # v6.9.29：categories / layers 条件下推到 SQL WHERE（仅参数化 ? 占位符，
        # 列名硬编码白名单），避免无关类别高分向量先占满 top_k*2 堆池导致过滤后
        # 结果远少于 top_k。空列表/None 保持原语义（不附加过滤），Python 侧
        # 过滤保留作兜底。表列名与取值：memories.category / memories.layer（存 .value）。
        _vec_where = ["m.category != 'trash'"]
        _vec_params: List[Any] = []
        if categories:
            _cats = list(categories)
            _vec_where.append(
                "m.category IN (" + ",".join(["?"] * len(_cats)) + ")")
            _vec_params.extend(_cats)
        if layers:
            _lyrs = [x.value if hasattr(x, "value") else str(x) for x in layers]
            _vec_where.append(
                "m.layer IN (" + ",".join(["?"] * len(_lyrs)) + ")")
            _vec_params.extend(_lyrs)
        _vec_base_sql = (
            "SELECT me.memory_id, me.embedding"
            " FROM memory_embeddings me"
            " INNER JOIN memories m ON m.id = me.memory_id"
            " WHERE " + " AND ".join(_vec_where) +
            " ORDER BY m.created_at DESC, me.rowid DESC"
        )
        if max_scan is not None and int(max_scan) > 0:
            cur = self._get_conn().execute(
                _vec_base_sql + " LIMIT ?", _vec_params + [int(max_scan)])
        else:
            cur = self._get_conn().execute(_vec_base_sql, _vec_params)
        chunk = []
        _dim_mismatch = 0
        for mem_id, blob in cur:
            # v6.7.6 F5：v2 blob 先按魔数解密成裸 float32，
            # 后续维度校验/打分逻辑与 v1 完全一致。
            blob = self._unseal_blob(blob)
            if engine and engine.is_available:
                # v6.5.0：raw blob 直传，维度由字节数校验，
                # _score_vector_chunk 内 numpy 零拷贝成矩阵
                if blob and len(blob) // 4 == len(vec):
                    chunk.append((mem_id, bytes(blob)))
                elif blob:
                    _dim_mismatch += 1
            else:
                # engine 不可用时，使用通用反序列化（float32 小端序）
                dv = self._deserialize_vector_fallback(blob, len(vec))
                if dv:
                    chunk.append((mem_id, dv))
            if len(chunk) >= scan_chunk:
                self._score_vector_chunk(vec, chunk, engine, heap, pool)
                chunk = []
        if chunk:
            self._score_vector_chunk(vec, chunk, engine, heap, pool)
        # v5.7.1：维度不匹配被静默跳过，只警告一次
        global _vector_dim_mismatch_warned
        if _dim_mismatch > 0 and not _vector_dim_mismatch_warned:
            _vector_dim_mismatch_warned = True
            logger.warning(
                "向量检索跳过 %d 条维度不匹配的旧嵌入（查询维度=%d）。"
                "换 embedding 模型后请运行 rebuild_embeddings() 全量重建。",
                _dim_mismatch, len(vec))
        if not heap:
            return []
        scored = [(mid, sc) for sc, mid in sorted(heap, key=lambda x: (-x[0], x[1]))]

        results = []
        for mem_id, score in scored:
            entry = self.get_memory(mem_id)
            if not entry:
                continue
            # 分类过滤
            if categories and entry.category not in categories:
                continue
            # 层级过滤
            if layers and entry.layer not in layers:
                continue
            # v6.7.3 修复（性能）：此前的 per-result decrypt_content()
            # 解密结果赋给 content_text 后从未被消费——加密库下每条
            # 向量命中都白做一次 AES-GCM 解密（top_k*3 条）。唯一消费
            # 方 query.search 融合阶段只读 entry.id/score，chunk 构造
            # 时自行按需解密（见 query.py v5.6.2 注释），此处保持
            # entry 密文态返回，docstring 未承诺明文。
            results.append({
                "entry": entry,
                "score": float(score),
                "strategy": "vector",
            })
            if len(results) >= top_k:
                break

        return results


    def rebuild_embeddings(self, batch_size: int = 100,
                           incremental: bool = True) -> Dict[str, Any]:
        """重建/增量构建记忆的嵌入向量（v5.4.5 新增，v5.4.6 增量模式）

        v5.4.6 改进：默认 incremental=True，只处理缺失嵌入的记忆，
        5000+ 记忆时体感差异明显。设 incremental=False 则全量重建。

        Args:
            batch_size: 批量编码大小
            incremental: True=只处理缺失项（默认），False=全量重建

        Returns:
            {success, total, embedded, skipped, errors, incremental}
        """
        engine = self.embedding_engine
        if engine is None or not engine.is_available:
            return {"success": False, "error": "EmbeddingEngine 不可用（未安装 sentence-transformers 或未配置后端）"}

        conn = self._get_conn()

        if incremental:
            # v5.4.6 增量模式：只处理缺失嵌入的记忆
            rows = conn.execute(
                "SELECT m.id, m.content FROM memories m"
                " LEFT JOIN memory_embeddings me ON m.id = me.memory_id"
                " WHERE m.category != 'trash' AND m.encrypted = 0"
                " AND me.memory_id IS NULL"
            ).fetchall()
            mode_label = "incremental"
        else:
            # 全量重建模式
            rows = conn.execute(
                "SELECT id, content FROM memories"
                " WHERE category != 'trash' AND encrypted = 0"
            ).fetchall()
            mode_label = "full"

        total = len(rows)
        embedded = 0
        skipped = 0
        errors = 0
        now = time.time()

        for i in range(0, total, batch_size):
            batch = rows[i:i + batch_size]
            texts = [row[1] or "" for row in batch]
            # 过滤空文本
            valid = [(batch[j][0], texts[j]) for j in range(len(batch)) if texts[j].strip()]
            if not valid:
                skipped += len(batch)
                continue

            vecs = engine.encode_batch([t for _, t in valid])
            if vecs is None:
                errors += len(valid)
                continue

            for (mem_id, _), vec in zip(valid, vecs, strict=True):
                if vec is None:
                    errors += 1
                    continue
                raw_vec = engine.serialize(vec)
                # v6.7.6 F5：重建路径遵循同一开关，避免混合格式。
                blob = self._seal_blob(raw_vec) if self.encrypt_derived else raw_vec
                conn.execute(
                    "INSERT OR REPLACE INTO memory_embeddings"
                    " (memory_id, embedding, model_name, dimension, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (mem_id, blob, engine.model_name, engine.dimension, now, now)
                )
                embedded += 1

        conn.commit()
        return {
            "success": True,
            "total": total,
            "embedded": embedded,
            "skipped": skipped,
            "errors": errors,
            "mode": mode_label,
        }


    @staticmethod
    def _blind_extract_tokens(text: str, max_tokens: int = 256) -> List[str]:
        """提取盲索引 token（ASCII 词 + 中文二元组），不存明文仅用于 HMAC。"""
        if not text:
            return []
        low = text.lower()
        out: List[str] = []
        seen = set()

        def _add(tok: str) -> None:
            if tok and tok not in seen and len(out) < max_tokens:
                seen.add(tok)
                out.append(tok)

        for m in re.finditer(r"[a-z0-9_]{2,}", low):
            _add(m.group(0)[:64])
            if len(out) >= max_tokens:
                return out
        for run in re.findall(r"[\u4e00-\u9fff]+", low):
            for i in range(len(run) - 1):
                _add(run[i:i + 2])
                if len(out) >= max_tokens:
                    return out
        return out


    def _blind_hmac_hexes(self, tokens: List[str]) -> List[str]:
        """由当前 DEK 域分离派生盲索引 HMAC 子密钥，计算 token 截断哈希。"""
        if not tokens or not self.encryption:
            return []
        dek = getattr(self.encryption, "_key", b"")
        if not dek:
            return []
        subkey = hmac.new(dek, b"mindforge-blind-index-v1", hashlib.sha256).digest()
        out: List[str] = []
        seen = set()
        for tok in tokens:
            th = hmac.new(subkey, tok.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
            if th not in seen:
                seen.add(th)
                out.append(th)
        return out


    @staticmethod
    def _blind_index_enabled() -> bool:
        val = os.environ.get("MINDFORGE_BLIND_INDEX", "1").strip().lower()
        return val not in ("0", "false", "off", "no")


    def _blind_index_is_ready(self, conn) -> bool:
        """检查盲索引是否已建好且绑定当前 key_generation。"""
        if not (self.encrypted and self.encryption) or not self._blind_index_enabled():
            return False
        try:
            rows = conn.execute(
                "SELECT key, value FROM mindforge_meta WHERE key IN "
                "('key_generation', 'blind_index_key_generation', 'blind_index_state')"
            ).fetchall()
        except sqlite3.OperationalError:
            return False
        meta = {r[0]: str(r[1]) for r in rows}
        kg = meta.get("key_generation", "1")
        return (meta.get("blind_index_state") == "ready"
                and bool(meta.get("blind_index_key_generation"))
                and meta.get("blind_index_key_generation") == kg)


    def _blind_mark_stale(self, conn) -> None:
        try:
            conn.execute(
                "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                "VALUES('blind_index_state', 'stale')")
        except sqlite3.OperationalError:
            pass


    def _blind_index_sync_tx(self, conn, items: List[Tuple[str, str]]) -> None:
        """在调用方已有事务内批量同步盲索引（批量 SQL，不另开事务）。

        v6.9.30 异常安全契约：同步任一步骤抛错时，先回滚当前连接未提交事务
        以清除部分盲索引写入，再用独立小事务把 ``blind_index_state`` 持久化为
        ``stale``（避免 ``stale`` 随业务回滚一并丢失），最后**原样重新抛出异常**，
        由调用方（``@_with_rollback`` 或直接异常传播）中止本次业务写入。
        绝不静默吞错提交，也绝不留下「ready + 残缺索引」。
        """
        if not items or not (self.encrypted and self.encryption):
            return
        if not self._blind_index_is_ready(conn):
            return
        try:
            conn.executemany(
                "DELETE FROM memory_blind_index WHERE memory_id = ?",
                [(mid,) for mid, _ in items])
            rows = []
            for mid, text in items:
                hashes = self._blind_hmac_hexes(self._blind_extract_tokens(text))
                rows.extend((th, mid) for th in hashes)
            if rows:
                conn.executemany(
                    "INSERT OR IGNORE INTO memory_blind_index(token_hash, memory_id) "
                    "VALUES (?, ?)", rows)
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                # 回滚本身失败（如 I/O 错误）时绝不继续 commit，直接向上抛错
                raise
            if not conn.in_transaction:
                # 仅在确认回滚彻底完成（无悬挂事务）后才写独立小事务 stale
                try:
                    self._blind_mark_stale(conn)
                    conn.commit()
                except sqlite3.Error:
                    pass
            raise


    def _blind_index_remove_tx(self, conn, memory_ids: List[str]) -> None:
        if not memory_ids or not (self.encrypted and self.encryption):
            return
        try:
            conn.executemany(
                "DELETE FROM memory_blind_index WHERE memory_id = ?",
                [(mid,) for mid in memory_ids])
        except sqlite3.OperationalError:
            pass


    def rebuild_blind_index(self) -> Dict[str, Any]:
        """流式全量重建加密库盲索引（fetchmany(1000)，内存有界）。

        v6.9.29 原子性与并发互斥契约：
        - 跨进程防重建风暴：使用独立锁文件 ``<db_path>.blind-index.lock``
          （非阻塞获取；与密钥 rekey 的 ``.key.lock`` 完全分离，绝不交叉持锁，
          无死锁环）。锁已被其他进程持有时不抛异常，返回
          ``success=False, error='rebuild lock busy'``，读路径回退窗口扫描。
        - 进 ``_write_gate`` 后 double-check：以实例级完成序号识别“本进程内
          其他线程在我们排队写闸期间已完成一次全量重建”——此时复查
          ``_blind_index_is_ready`` 为真即直接返回成功、不重复全扫；序号未变
          的顺序显式调用仍执行真实重建（保留运维强制重建与既有测试契约）。
        - 单事务原子提交：同一写事务内完成 ``BEGIN IMMEDIATE`` → 标记 building
          与 ``DELETE`` 旧索引 → ``fetchmany(1000)`` 流式读取并分批
          ``executemany`` 写入 token HMAC（中间绝不 commit）→ 同事务直接
          ``conn.execute`` 写入 ``blind_index_key_generation`` 与
          ``blind_index_state='ready'`` → 最后一次 ``conn.commit()``。
        - 互斥论证：``_write_gate`` 使本实例 ``add_memory`` / ``update_memory``
          等加密写路径（``@_with_write_gate``）在重建期间无法并发写入；其他进程
          的写事务则被 SQLite ``BEGIN IMMEDIATE`` 写锁阻塞到本事务 commit 之后，
          提交后它们看到 ready 并在各自业务事务内调用 ``_blind_index_sync_tx``
          增量同步。因此“清空→ready”之间没有任何写事务能插入提交，窗口丢写从根
          上消除；外部读事务也看不到未提交的 ``building``/残缺索引。任何异常先
          ``rollback()`` 保持库内一致，再用独立小事务把状态置 ``stale`` 并
          commit，绝不留下“ready 但索引残缺”的假 ready。
        """
        if not (self.encrypted and self.encryption):
            return {"success": False, "indexed": 0, "error": "blind index requires encryption"}
        from mindforge.core.filelock import exclusive_file_lock

        lock_file = str(self.db_path) + ".blind-index.lock"
        seq_before = getattr(self, "_blind_rebuild_completed_seq", 0)
        try:
            with exclusive_file_lock(lock_file, timeout=0.0):
                with self._write_gate:
                    conn = self._get_conn()
                    try:
                        # 进程内并发排队去重：等待写闸期间已有线程完成重建且 ready
                        if (getattr(self, "_blind_rebuild_completed_seq", 0) != seq_before
                                and self._blind_index_is_ready(conn)):
                            _cnt = int(conn.execute(
                                "SELECT COUNT(*) FROM memory_blind_index").fetchone()[0])
                            _gen_row = conn.execute(
                                "SELECT value FROM mindforge_meta WHERE key = 'key_generation'"
                            ).fetchone()
                            return {
                                "success": True,
                                "indexed": _cnt,
                                "key_generation": str(_gen_row[0]) if _gen_row else "1",
                                "already_ready": True,
                            }
                        # v6.9.30：调用约束——不得在外层未提交业务写事务内调用本方法。
                        # 若连接仍携带未提交事务（BEGIN IMMEDIATE 前置条件不满足），
                        # 拒绝重建且不执行 rollback，避免误回滚调用方外部业务事务。
                        if conn.in_transaction:
                            logger.warning(
                                "rebuild_blind_index 检测到连接存在未提交事务，拒绝执行"
                                "（请勿在外层业务写事务内调用）")
                            return {
                                "success": False,
                                "indexed": 0,
                                "error": "active uncommitted transaction on connection",
                            }
                        indexed = 0
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            cur_gen_row = conn.execute(
                                "SELECT value FROM mindforge_meta WHERE key = 'key_generation'"
                            ).fetchone()
                            start_gen = str(cur_gen_row[0]) if cur_gen_row else "1"
                            conn.execute(
                                "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                                "VALUES('blind_index_state', 'building')")
                            conn.execute("DELETE FROM memory_blind_index")

                            cur = conn.execute(
                                "SELECT * FROM memories WHERE category != 'trash' ORDER BY rowid")
                            buf: List[Tuple[str, str]] = []
                            try:
                                while True:
                                    batch = cur.fetchmany(1000)
                                    if not batch:
                                        break
                                    for row in batch:
                                        mid = row["id"]
                                        entry = self._row_to_entry(row)
                                        text = self._plaintext_for_index(entry)
                                        for th in self._blind_hmac_hexes(
                                                self._blind_extract_tokens(text)):
                                            buf.append((th, mid))
                                        indexed += 1
                                    if buf:
                                        conn.executemany(
                                            "INSERT OR IGNORE INTO memory_blind_index(token_hash, memory_id) "
                                            "VALUES (?, ?)", buf)
                                        buf.clear()
                            finally:
                                cur.close()

                            end_gen_row = conn.execute(
                                "SELECT value FROM mindforge_meta WHERE key = 'key_generation'"
                            ).fetchone()
                            end_gen = str(end_gen_row[0]) if end_gen_row else "1"
                            if end_gen != start_gen:
                                raise RuntimeError("key generation changed")
                            conn.execute(
                                "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                                "VALUES('blind_index_key_generation', ?)", (start_gen,))
                            conn.execute(
                                "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                                "VALUES('blind_index_state', 'ready')")
                            conn.commit()
                        except Exception:
                            conn.rollback()
                            raise
                        self._blind_rebuild_completed_seq = seq_before + 1
                        return {
                            "success": True, "indexed": indexed,
                            "key_generation": start_gen,
                        }
                    except Exception as exc:
                        try:
                            if conn.in_transaction:
                                conn.rollback()
                        except sqlite3.Error:
                            pass
                        try:
                            self._blind_mark_stale(conn)
                            conn.commit()
                        except sqlite3.Error:
                            pass
                        logger.warning("盲索引全量重建失败: %s", exc)
                        return {"success": False, "indexed": 0, "error": "rebuild failed"}
        except (TimeoutError, OSError) as lock_exc:
            # 仅捕获跨进程文件锁获取/释放异常（内层业务异常均已捕获并转为 dict）
            logger.warning(
                "盲索引重建锁繁忙（其他进程持有重建锁），跳过全量重建并回退窗口扫描: %s",
                lock_exc)
            return {"success": False, "indexed": 0, "error": "rebuild lock busy"}


    def _blind_entry_iter(self, conn, q_hashes: List[str], category: Optional[str],
                          layer: Optional[MemoryLayer], candidate_limit: int,
                          safe_offset: int, scanned_holder: Dict[str, int],
                          fallback):
        """盲索引候选流式迭代：按 HMAC 命中票数聚合取 memory_id，批量取行。

        第一批无候选时透明回退常规候选窗口扫描（保留纯错别字的近似召回）。
        """
        placeholders = ",".join(["?"] * len(q_hashes))
        sql = (
            "SELECT bi.memory_id AS mid, COUNT(DISTINCT bi.token_hash) AS hits "
            "FROM memory_blind_index bi "
            "INNER JOIN memories m ON m.id = bi.memory_id "
            f"WHERE m.category != 'trash' AND bi.token_hash IN ({placeholders})"
        )
        params: List[Any] = list(q_hashes)
        if category:
            sql += " AND m.category = ?"
            params.append(category)
        if layer:
            sql += " AND m.layer = ?"
            params.append(layer.value)
        sql += " GROUP BY bi.memory_id ORDER BY hits DESC, m.created_at DESC, bi.memory_id DESC"
        if candidate_limit > 0:
            sql += " LIMIT ? OFFSET ?"
            params.extend([candidate_limit, safe_offset])
        else:
            sql += " LIMIT -1 OFFSET ?"
            params.append(safe_offset)

        cur = conn.execute(sql, params)
        try:
            first_batch = cur.fetchmany(200)
            if not first_batch:
                yield from fallback()
                return
            batches = [first_batch]

            def _all_batches():
                yield batches[0]
                while True:
                    b = cur.fetchmany(200)
                    if not b:
                        break
                    yield b

            for b in _all_batches():
                ids = [r[0] for r in b]
                in_ph = ",".join(["?"] * len(ids))
                rows = conn.execute(
                    f"SELECT * FROM memories WHERE id IN ({in_ph})", ids).fetchall()
                row_map = {r["id"]: r for r in rows}
                for mid in ids:
                    row = row_map.get(mid)
                    if row is None:
                        continue
                    scanned_holder["n"] += 1
                    yield self._row_to_entry(row)
        finally:
            cur.close()


    def fuzzy_search(self,
                     query: str,
                     category: Optional[str] = None,
                     layer: Optional[MemoryLayer] = None,
                     limit: int = 20,
                     threshold: float = 0.3,
                     candidate_limit: Optional[int] = None,
                     offset: int = 0) -> List[Dict[str, Any]]:
        """模糊搜索记忆（v5.2.0 新增，v5.4.7 加入 SequenceMatcher 近似匹配）

        结合全文搜索、SequenceMatcher 近似匹配和词重叠计算，
        支持拼写纠错和近似匹配，无需额外依赖（使用标准库 difflib）。

        Args:
            query: 搜索关键词
            category: 限定分类
            layer: 限定层级
            limit: 返回结果数量
            threshold: 相似度阈值（0-1）

        Returns:
            带分数的搜索结果列表 [{entry, score, highlights}]
        """
        from difflib import SequenceMatcher

        # v5.5.6 fix: 防御 None / 非字符串 / 空查询
        self._last_fuzzy_meta = {}
        if query is None:
            return []
        if not isinstance(query, str):
            query = str(query)
        if not query.strip():
            return []

        conn = self._get_conn()
        query_lower = query.lower()

        # R2：候选预算默认提高到 50000（可用 candidate_limit 参数或环境变量
        # MINDFORGE_FUZZY_CANDIDATE_LIMIT 覆盖；candidate_limit<=0 表示不限），
        # 并支持 offset 分页；截断元信息写入 self._last_fuzzy_meta 供 query.py
        # 读取并透传到 RecallResult。候选排序默认新记忆优先（created_at DESC）。
        if candidate_limit is None:
            try:
                candidate_limit = int(os.environ.get(
                    "MINDFORGE_FUZZY_CANDIDATE_LIMIT", "50000"))
            except (TypeError, ValueError):
                candidate_limit = 50000
        candidate_limit = int(candidate_limit)
        safe_offset = max(0, int(offset))

        base_query = "SELECT * FROM memories WHERE category != 'trash'"
        count_query = "SELECT COUNT(*) FROM memories WHERE category != 'trash'"
        params = []

        if category:
            base_query += " AND category = ?"
            count_query += " AND category = ?"
            params.append(category)
        if layer:
            base_query += " AND layer = ?"
            count_query += " AND layer = ?"
            params.append(layer.value)

        cand_query = base_query
        query_params = list(params)
        if not self.encrypted:
            # 非加密库：content 有明文，保留 C 速度 SQL 预筛收窄候选集。
            # 加密库 content 恒为空串——旧的 `content LIKE ?` / `LENGTH(content)<...`
            # 预筛对密文无意义（只有 LENGTH('') < N 恒真误导），故加密库直接
            # 走解密后在内存打分的候选扫描，不再套空 content 预筛。
            conds = [
                "content LIKE ?", "category LIKE ?", "tags LIKE ?",
                "LENGTH(COALESCE(content, '')) < ?",
            ]
            params_or = [f"%{query_lower}%"] * 3 + [max(4 * len(query_lower), 8)]
            if len(query_lower) <= 16:
                for _ch in set(query_lower):
                    if "\u4e00" <= _ch <= "\u9fff":
                        conds.append("tags LIKE ?")
                        params_or.append(f"%{_ch}%")
            cand_query += " AND (" + " OR ".join(conds) + ")"
            query_params.extend(params_or)

        total_cand = int(conn.execute(count_query, params).fetchone()[0])
        # 新记忆优先；非加密库精确子串命中排最前，其余按 created_at DESC
        if self.encrypted:
            cand_query += " ORDER BY created_at DESC, rowid DESC"
        else:
            cand_query += (
                " ORDER BY (CASE WHEN content LIKE ? THEN 0 ELSE 1 END), "
                "created_at DESC, rowid DESC")
            query_params.append(f"%{query_lower}%")
        if candidate_limit > 0:
            cand_query += " LIMIT ? OFFSET ?"
            query_params.extend([candidate_limit, safe_offset])
        else:
            cand_query += " LIMIT -1 OFFSET ?"
            query_params.append(safe_offset)

        scanned_holder = {"n": 0}
        use_blind = False
        q_hashes: List[str] = []

        # v6.9.28 R3：仅当加密库常规候选窗口确实会截断（total_cand > candidate_limit>0）
        # 时优先走盲索引候选；小库/预算充足时保留全量窗口（不误触发截断告警、不丢拼写容错）。
        if (self.encrypted and self.encryption is not None
                and candidate_limit > 0 and total_cand > candidate_limit
                and self._blind_index_enabled()):
            if not self._blind_index_is_ready(conn):
                _rb_res: Dict[str, Any] = {}
                try:
                    _rb_res = self.rebuild_blind_index() or {}
                except Exception as exc:
                    _rb_res = {"error": str(exc)}
                    logger.warning("盲索引透明构建异常，回退候选窗口扫描: %s", exc)
                if not self._blind_index_is_ready(conn):
                    # 每次查询至多输出一次明确原因与候选规模的回退告警（不含明文）
                    logger.warning(
                        "盲索引未就绪，回退候选窗口扫描：reason=%s, total_candidates=%d, "
                        "candidate_limit=%d",
                        _rb_res.get("error", "state_not_ready_or_rebuild_skipped"),
                        total_cand, candidate_limit)
            if self._blind_index_is_ready(conn):
                q_hashes = self._blind_hmac_hexes(
                    self._blind_extract_tokens(query_lower, max_tokens=64))
                use_blind = bool(q_hashes)

        def _normal_iter():
            _cur = conn.execute(cand_query, query_params)
            try:
                for _r in _cur:
                    scanned_holder["n"] += 1
                    yield self._row_to_entry(_r)
            finally:
                _cur.close()

        fallback_used = {"flag": False}

        def _tracked_fallback_iter():
            # _blind_entry_iter 第一批无命中而实际回退窗口扫描时如实置位，
            # 使 blind_used 不被误标为 True（区分盲索引召回与窗口兜底）。
            fallback_used["flag"] = True
            return _normal_iter()

        if use_blind:
            entries = self._blind_entry_iter(
                conn, q_hashes, category, layer, candidate_limit, safe_offset,
                scanned_holder, fallback=_tracked_fallback_iter)
        else:
            entries = _normal_iter()

        # v5.6.3 性能修复：difflib.SequenceMatcher 对每条记忆的完整内容做序列
        # 比对（O(len(query)*len(content))），是 fuzzy_search 在千条以上规模的
        # 主要耗时（3k 条时约 0.5s/query）。这里预计算查询 bigram 与单字集合，
        # 对长文本先做零成本字符门槛剪枝（数学上不可能达到 ratio>0.4 的直接
        # 跳过 SequenceMatcher），短文本保留原逻辑。
        _ql = query_lower
        q_bigrams = {_ql[i:i + 2] for i in range(len(_ql) - 1)}
        q_chars = set(_ql)

        scored = []
        for entry in entries:
            # v5.6.6 P2（v5.5.7 遗留）：加密条目 content 为空，打分前在内存解密。
            # entry 为逐行新建的临时对象（非缓存/非共享），回填明文与正常读路径
            # get_memory 解密语义一致，后续高亮片段复用 entry.content 即可。
            entry.content = self._plaintext_for_index(entry)
            content_lower = entry.content.lower()
            tags_lower = [t.lower() for t in entry.tags]
            cat_lower = entry.category.lower()

            score = 0.0
            highlights = []

            # 1. 精确子串匹配（最高权重）
            if query_lower in content_lower:
                score += 0.8
                pos = content_lower.find(query_lower)
                highlights.append({
                    "field": "content",
                    "start": pos,
                    "end": pos + len(query),
                    "text": entry.content[max(0, pos - 20):pos + len(query) + 20]
                })

            if query_lower in cat_lower:
                score += 0.5

            for tag in tags_lower:
                if query_lower in tag:
                    score += 0.4
                    break

            # 2. SequenceMatcher 近似匹配（支持拼写纠错 / 近似词）
            if score < 0.8:
                # v6.4.1 终极剪枝（数学上限）：ratio = 2M/(m+n)，且 M <= m
                # （匹配字符数不可能超过较短串长度）。因此当
                # len(content) >= 4 * len(query) 时 ratio <= 2m/(5m) = 0.4，
                # 永远不可能超过 0.4 门槛——直接跳过，无需任何比对。
                # v5.6.3 的 bigram 剪枝对中文失效（高频单字随便共享 4 个），
                # 万条级库曾因此整库白跑（百万字实测 p95 881ms 的根因）。
                # 该剪枝对短 content（< 4×query 长度）不生效，语义无损。
                run_content_seq = True
                if len(content_lower) >= 4 * len(query_lower) and len(query_lower) >= 2:
                    run_content_seq = False
                elif len(content_lower) > max(2 * len(query_lower), 12):
                    # v5.6.3 保留：中长文本退回 bigram/单字门槛（此时数学
                    # 上限未封死，近似匹配仍有可能过阈值）
                    if q_bigrams:
                        shared_singles = len(q_chars & set(content_lower))
                        run_content_seq = (
                            shared_singles >= 4
                            or any(bg in content_lower for bg in q_bigrams)
                        )
                    else:
                        run_content_seq = bool(q_chars & set(content_lower))

                if run_content_seq:
                    seq_ratio = SequenceMatcher(None, query_lower, content_lower).ratio()
                    if seq_ratio > 0.4:
                        score += seq_ratio * 0.5
                        if not highlights:
                            pos = content_lower.find(query_lower[0])
                            if pos >= 0:
                                highlights.append({
                                    "field": "content",
                                    "start": max(0, pos - 20),
                                    "end": min(len(entry.content), pos + len(query) + 20),
                                    "text": entry.content[max(0, pos - 20):pos + len(query) + 20],
                                    "match_type": "fuzzy"
                                })

                # 标签近似匹配（标签短、数量少，逐条比对成本可忽略）
                for tag in tags_lower:
                    tag_ratio = SequenceMatcher(None, query_lower, tag).ratio()
                    if tag_ratio > 0.5:
                        score += tag_ratio * 0.3
                        break

            # 3. 词重叠兜底
            if score == 0:
                words = set(query_lower.split())
                content_words = set(content_lower.split())
                if words and content_words:
                    overlap = len(words & content_words)
                    score = overlap / max(len(words), 1) * 0.3

            if score >= threshold:
                scored.append({
                    "entry": entry,
                    "score": round(score, 4),
                    "highlights": highlights
                })

        scanned_n = scanned_holder["n"]
        end_pos = safe_offset + scanned_n
        blind_fallback = bool(fallback_used["flag"])
        blind_used = bool(use_blind and not blind_fallback and end_pos > safe_offset)
        # blind_used 仅在真正走盲索引候选产出且未回退窗口时为 True（bool 契约不变）。
        # candidate_truncated 对真实盲路径保持原“候选预算是否小于候选总数”口径；
        # 对窗口/回退路径按实际窗口扫描结束位置是否越过全部候选判断。
        truncated = (safe_offset + candidate_limit < total_cand) if blind_used else (end_pos < total_cand)
        self._last_fuzzy_meta = {
            "total_candidates": total_cand,
            "candidates_scanned": scanned_n,
            "candidate_limit": candidate_limit,
            "candidate_offset": safe_offset,
            "candidate_truncated": truncated,
            # candidate_coverage 按实际扫描/覆盖的候选比例计算并限制在 [0,1]，
            # 不再用候选预算上限（如 50000/60000=83.3%）冒充盲查只命中几十条时的覆盖。
            "candidate_coverage": (
                round(min(1.0, max(0.0, scanned_n / total_cand)), 6)
                if (blind_used and total_cand > 0)
                else (round(min(1.0, max(0.0, end_pos / total_cand)), 6)
                      if total_cand > 0 else 1.0)),
            "encrypted_scan": bool(self.encrypted),
            "blind_index": blind_used,
            "blind_fallback": blind_fallback,
        }
        if truncated:
            logger.warning(
                "fuzzy_search 候选预算截断：候选总数 %d，本次扫描 offset=%d 起 %d 条；"
                "可增大 candidate_limit 或分页 offset 提升覆盖",
                total_cand, safe_offset, scanned_n)

        scored.sort(key=lambda x: (-x["score"], x["entry"].id))
        return scored[:limit]


    def search_encrypted_fallback(self,
                                  query: str,
                                  category: Optional[str] = None,
                                  layer: Optional[MemoryLayer] = None,
                                  limit: int = 20,
                                  threshold: float = 0.1) -> List[Dict[str, Any]]:
        """加密模式全量解密扫描兜底（v5.7.0 P1 新增）

        加密库的 content 列与 FTS5 刻意不落明文（磁盘静态加密），TF-IDF/fuzzy
        的进程内解密兜底依赖索引水合时机。本方法作为搜索路径的最终兜底：
        对 encrypted=1 的条目批量解密后在内存中做关键词匹配，牺牲性能换
        正确性，保证任何进程形态下关键词/模糊搜索对加密记忆都不 0 命中。

        明文只允许驻留进程内存，任何路径都不得把解密明文写回磁盘或 FTS5；
        单条密文损坏时跳过该条而不中断整体检索（密钥不符/损坏返回空串）。

        Args:
            query: 搜索关键词
            category: 限定分类（None=全部）
            layer: 限定层级（None=全部）
            limit: 返回结果数量
            threshold: 相似度阈值（默认 0.1，低于 fuzzy 的 0.3，兜底优先召回）

        Returns:
            带分数的搜索结果列表 [{entry, score, highlights}]；非加密库返回 []
        """
        if not self.encrypted:
            return []
        if query is None:
            return []
        if not isinstance(query, str):
            query = str(query)
        if not query.strip():
            return []

        # 复用 fuzzy_search 的内存解密 + 关键词打分（v5.6.6 起对加密条目
        # 逐条解密打分），再过滤出加密条目即为兜底召回集。
        hits = self.fuzzy_search(
            query, category=category, layer=layer,
            limit=limit, threshold=threshold)
        return [h for h in hits if h["entry"].encrypted]


    def record_search(self, query: str) -> None:
        """v5.7.0 P2：记录一次搜索（audit action='search'）。

        搜索历史此前为休眠功能：无任何写入路径，且 get_search_history 的 SQL
        引用了 audit_log 不存在的 query 列，恒返回空。本方法在搜索完成后由
        QueryEngine 调用；写入失败仅降级记录，不阻断搜索主路径。

        v6.2.0 增长治理：同一查询词在去抖窗口（默认 60s）内只落一条审计。
        之前「每次搜索一条」在交互式会话里会让 audit_log 以每小时数万行
        的速度膨胀，而其中绝大多数是同一词的重复采样。去抖后搜索历史
        的 count 语义从「检索调用次数」变为「独立查询会话次数」，后者
        才是 get_search_history 想表达的。合规类审计（写/删/导出）不采样。
        """
        q = (query or "").strip()[:128]
        if not q:
            return
        now = time.monotonic()
        try:
            with self._search_dedup_lock:
                last = self._search_dedup.get(q, 0.0)
                if now - last < self._SEARCH_DEDUP_SECONDS:
                    return
                self._search_dedup[q] = now
                # 防御内存增长：词表超上限时清最旧的一半
                if len(self._search_dedup) > 1024:
                    for k in sorted(self._search_dedup,
                                    key=self._search_dedup.get)[:512]:
                        del self._search_dedup[k]
        except AttributeError:
            # 兼容旧实例属性未初始化（防御，正常路径不会触发）
            self._search_dedup_lock = threading.Lock()
            self._search_dedup = {}
        try:
            # v6.6.2 修复（P1-3/P2-4）：search 审计改为立即短事务提交。
            # 此前 INSERT 挂账（commit=False）+ 全局 _search_audit_dirty
            # 标志、提交点在搜索尾部 flush——INSERT 在整个搜索期间持有
            # SQLite 写锁，并发写 busy_timeout 后抛 database is locked；
            # 且全局 dirty 标志 × per-thread 连接错配，并发下审计系统性
            # 丢失。立即 commit 后写锁窗口缩至单条 INSERT，跨线程不再
            # 丢账。search 审计为非合规数据（v6.2.0 定级），去抖语义不变。
            self._add_audit("search", q, "", "", "INTERNAL",
                            {"query": q}, commit=True)
        except Exception as _err:
            logger.warning("record_search 审计写入失败: %s", _err)
