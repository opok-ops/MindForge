"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    EncryptionEngine,
    Any,
    Dict,
    DramaGenre,
    DramaLine,
    DramaSeries,
    DramaStatus,
    EncryptedBlob,
    Importance,
    List,
    MemoryEntry,
    MemoryLayer,
    Optional,
    SecurityError,
    _MAGIC_TEXT_V1,
    __version__,
    _escape_like,
    _filter_unicode_ctrl,
    _safe_path,
    datetime,
    json,
    logger,
    sqlite3,
    time,
    timezone,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class CryptoAgentDramaStatsMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def _encrypt_text_field(self, value: Any,
                            engine: Optional["EncryptionEngine"] = None) -> str:
        """加密库下把文本列内容封装为 MFENC1: + JSON(EncryptedBlob) 密文。

        非加密库原样返回明文字符串；空字符串/None 保持原值不膨胀。
        """
        if value is None:
            return value
        s = value if isinstance(value, str) else str(value)
        if not self.encrypted or not s:
            return s
        eng = engine or self.encryption
        if eng is None:
            raise SecurityError("加密文本列写入缺少可用加密引擎")
        blob = eng.encrypt(s)
        return _MAGIC_TEXT_V1 + json.dumps(
            blob.to_dict(), ensure_ascii=True, separators=(",", ":"))


    def _decrypt_text_field(self, value: Any,
                            engine: Optional["EncryptionEngine"] = None) -> Any:
        """读路径透明解密：遇 MFENC1: 前缀解密，无前缀按明文兼容老数据。"""
        if not isinstance(value, str) or not value.startswith(_MAGIC_TEXT_V1):
            return value
        eng = engine or self.encryption
        if eng is None:
            raise SecurityError("加密文本列读取缺少可用解密引擎")
        payload = json.loads(value[len(_MAGIC_TEXT_V1):])
        blob = EncryptedBlob.from_dict(payload)
        return eng.decrypt(blob)


    def rekey_memories(self, old_engine: "EncryptionEngine", new_engine: "EncryptionEngine") -> int:
        """批量重加密所有加密数据（密钥更换 / KDF 参数升级用）

        使用旧引擎解密所有加密数据，再用新引擎重新加密并写回数据库。
        单个事务覆盖：memories、archived_memories（R1）、MFENC1 文本列
        （memory_evolutions.from_preview/to_preview/reason 与
        memory_notes.content，O1），并递增 mindforge_meta.key_generation
        （O12，供跨进程密钥代际校验）。失败时完全回滚。

        Args:
            old_engine: 旧加密引擎（用于解密现有数据）
            new_engine: 新加密引擎（用于重加密）

        Returns:
            重加密的 memories 记忆条数（保持既有返回契约；归档与文本列
            重加密计数记录于 self._last_rekey_details 并写日志）

        Raises:
            SecurityError: 解密失败时回滚并抛出
        """
        if not self.encrypted:
            return 0

        # v6.6.2（C3/P1）：rekey 全程持 _write_gate 写冻结。
        with self._write_gate:
            conn = self._get_conn()

            rows = conn.execute(
                "SELECT id, ciphertext, nonce, salt FROM memories WHERE encrypted = 1 AND ciphertext IS NOT NULL"
            ).fetchall()

            arch_rows = []
            if self._archived_crypto_columns_available():
                arch_rows = conn.execute(
                    "SELECT id, ciphertext, nonce, salt FROM archived_memories "
                    "WHERE encrypted = 1 AND ciphertext IS NOT NULL"
                ).fetchall()

            evo_rows = conn.execute(
                "SELECT id, from_preview, to_preview, reason FROM memory_evolutions"
            ).fetchall()
            note_rows = conn.execute(
                "SELECT id, content FROM memory_notes"
            ).fetchall()

            try:
                cursor = conn.cursor()
                # v6.6.2（C4/P2）：显式 BEGIN 前先提交同线程连接上的挂账事务
                if conn.in_transaction:
                    conn.commit()
                cursor.execute("BEGIN")

                count = 0
                for row in rows:
                    memory_id, ciphertext, nonce, salt = row[0], row[1], row[2], row[3]
                    # 空 salt/nonce/ciphertext 防御：残缺密文跳过而不产出坏新密文
                    if not ciphertext or not nonce or not salt:
                        logger.warning("rekey 跳过残缺密文记忆 id=%s", memory_id)
                        continue
                    plaintext = old_engine.decrypt(EncryptedBlob(
                        ciphertext=ciphertext, nonce=nonce, salt=salt))
                    new_blob = new_engine.encrypt(plaintext)
                    cursor.execute(
                        "UPDATE memories SET ciphertext = ?, nonce = ?, salt = ?, updated_at = ? WHERE id = ?",
                        (new_blob.ciphertext, new_blob.nonce, new_blob.salt, time.time(), memory_id),
                    )
                    count += 1

                arch_count = 0
                for row in arch_rows:
                    arch_id, ciphertext, nonce, salt = row[0], row[1], row[2], row[3]
                    if not ciphertext or not nonce or not salt:
                        logger.warning("rekey 跳过残缺归档密文 id=%s", arch_id)
                        continue
                    plaintext = old_engine.decrypt(EncryptedBlob(
                        ciphertext=ciphertext, nonce=nonce, salt=salt))
                    new_blob = new_engine.encrypt(plaintext)
                    cursor.execute(
                        "UPDATE archived_memories SET ciphertext = ?, nonce = ?, salt = ? WHERE id = ?",
                        (new_blob.ciphertext, new_blob.nonce, new_blob.salt, arch_id),
                    )
                    arch_count += 1

                # O1：MFENC1 文本列重加密（无前缀历史明文一并加密收敛，空串保持空串）
                text_rows_count = 0
                for evo_row in evo_rows:
                    vals = [evo_row[1], evo_row[2], evo_row[3]]
                    if not any(isinstance(v, str) and v for v in vals):
                        continue
                    new_vals = []
                    for v in vals:
                        if isinstance(v, str) and v:
                            pt = self._decrypt_text_field(v, engine=old_engine)
                            new_vals.append(self._encrypt_text_field(pt, engine=new_engine))
                        else:
                            new_vals.append(v)
                    cursor.execute(
                        "UPDATE memory_evolutions SET from_preview = ?, to_preview = ?, reason = ? WHERE id = ?",
                        (new_vals[0], new_vals[1], new_vals[2], evo_row[0]),
                    )
                    text_rows_count += 1

                for note_row in note_rows:
                    v = note_row[1]
                    if not (isinstance(v, str) and v):
                        continue
                    pt = self._decrypt_text_field(v, engine=old_engine)
                    cursor.execute(
                        "UPDATE memory_notes SET content = ? WHERE id = ?",
                        (self._encrypt_text_field(pt, engine=new_engine), note_row[0]),
                    )
                    text_rows_count += 1

                # O12：同事务递增 key_generation（缺行 INSERT，非整数按 1 计）
                new_gen = 2
                try:
                    gen_row = cursor.execute(
                        "SELECT value FROM mindforge_meta WHERE key = 'key_generation'"
                    ).fetchone()
                    try:
                        cur_gen = int(gen_row[0]) if gen_row else 1
                    except (TypeError, ValueError):
                        cur_gen = 1
                    if cur_gen < 1:
                        cur_gen = 1
                    new_gen = cur_gen + 1
                    cursor.execute(
                        "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                        "VALUES('key_generation', ?)", (str(new_gen),))
                except sqlite3.OperationalError:
                    # 未迁移库无 mindforge_meta 表时安全跳过（_init_db 已默认建表）
                    logger.warning("mindforge_meta 不可用，跳过 key_generation 递增")

                # v6.9.28 R3：rekey 后旧 DEK 派生的盲索引 HMAC 立即失效，同事务清空
                # 并标记 stale，下次盲索引检索在写闸内流式重建。
                try:
                    cursor.execute("DELETE FROM memory_blind_index")
                    cursor.execute(
                        "INSERT OR REPLACE INTO mindforge_meta(key, value) "
                        "VALUES('blind_index_state', 'stale')")
                except sqlite3.OperationalError:
                    pass

                cursor.execute("COMMIT")
                self._memory_cache.clear()
                # 引擎切换在写闸内完成
                self._set_encryption(new_engine)
                self._last_rekey_details = {
                    "memories": count,
                    "archived": arch_count,
                    "text_field_rows": text_rows_count,
                    "key_generation": new_gen,
                }
                logger.info(
                    "rekey 完成：memories=%d archived=%d text_rows=%d key_generation=%d",
                    count, arch_count, text_rows_count, new_gen)
                return count

            except Exception as e:
                conn.rollback()
                raise SecurityError(f"重加密失败，已回滚：{e}") from e


    def health_check(self) -> dict:
        """数据库健康检查（v5.0.5 新增）

        检查项目：
        - 数据库完整性（PRAGMA integrity_check）
        - 索引完整性（确认所有预期索引存在）
        - FTS 索引同步状态（检测孤立 FTS 记录）
        - 孤立审计日志（指向已不存在的 memory_id）
        - 孤立 FTS 记录（FTS 中的 rowid 在 memories 中已不存在）
        - 加密一致性（是否有标记 encrypted 但缺 ciphertext 的条目）

        Returns:
            {
                "status": "healthy" | "warning" | "critical",
                "integrity_check": str,
                "indexes": {"expected": int, "found": int, "missing": [...]},
                "fts_orphans": int,            # FTS 中有但 memories 中没有的
                "audit_orphans": int,          # 审计日志指向已删除的 memory_id
                "encrypted_inconsistent": int, # 标记加密但缺密文的
                "total_memories": int,
                "db_size_bytes": int,
                "recommendations": [...],
            }
        """
        conn = self._get_conn()

        # 1. 完整性检查
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]

        # 2. 索引检查
        expected_indexes = {
            "idx_category", "idx_privacy", "idx_layer", "idx_importance",
            "idx_created_at", "idx_memory_type", "idx_starred",
            "idx_audit_memory", "idx_audit_timestamp",
            "idx_kg_entity", "idx_relation_from", "idx_relation_to",
        }
        actual = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        found_indexes = {row[0] for row in actual}
        missing_indexes = expected_indexes - found_indexes

        # 3. FTS 孤立记录
        fts_orphans = conn.execute(
            "SELECT COUNT(*) FROM memory_fts WHERE rowid NOT IN (SELECT rowid FROM memories)"
        ).fetchone()[0]

        # 4. 审计日志孤立记录
        audit_orphans = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE memory_id != '' "
            "AND memory_id NOT IN (SELECT id FROM memories)"
        ).fetchone()[0]

        # 5. 加密一致性
        encrypted_inconsistent = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE encrypted = 1 "
            "AND (ciphertext IS NULL OR nonce IS NULL OR salt IS NULL)"
        ).fetchone()[0]

        # 6. 总数和大小
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        db_size = self.db_path.stat().st_size if self.db_path.exists() else 0

        # 生成建议
        recommendations = []
        status = "healthy"

        if integrity != "ok":
            status = "critical"
            recommendations.append("数据库完整性检查失败，建议立即从备份恢复")

        if missing_indexes:
            status = "warning" if status == "healthy" else status
            recommendations.append(f"缺失索引：{', '.join(missing_indexes)}，建议重建数据库")

        if fts_orphans > 0:
            status = "warning" if status == "healthy" else status
            recommendations.append(f"发现 {fts_orphans} 条孤立 FTS 记录，建议执行 vacuum")

        if audit_orphans > 0:
            recommendations.append(f"发现 {audit_orphans} 条孤立审计日志（不影响功能，可忽略）")

        if encrypted_inconsistent > 0:
            status = "critical"
            recommendations.append(f"{encrypted_inconsistent} 条加密记忆缺密文，数据可能损坏")

        if not recommendations:
            recommendations.append("一切正常，无需操作")

        return {
            "status": status,
            "integrity_check": integrity,
            "indexes": {
                "expected": len(expected_indexes),
                "found": len(found_indexes & expected_indexes),
                "missing": sorted(missing_indexes),
            },
            "fts_orphans": fts_orphans,
            "audit_orphans": audit_orphans,
            "encrypted_inconsistent": encrypted_inconsistent,
            "total_memories": total,
            "db_size_bytes": db_size,
            "recommendations": recommendations,
        }


    def summarize(self,
                  category: Optional[str] = None,
                  group_by: str = "category") -> dict:
        """生成记忆摘要（v5.0.5 新增）

        Args:
            category: 限定分类，None 表示全部
            group_by: 分组维度，支持 'category' | 'layer' | 'importance' | 'privacy'

        Returns:
            {
                "total": int,
                "grouped": {group_key: {"count": int, "latest": str, "oldest": str, "samples": [...]}},
                "recent_activity": {"last_7d": int, "last_30d": int},
                "top_tags": [...],
            }
        """
        conn = self._get_conn()
        now = time.time()

        valid_groups = {"category", "layer", "importance", "privacy"}
        if group_by not in valid_groups:
            group_by = "category"

        where = " WHERE 1=1"
        params = []
        if category:
            where += " AND category = ?"
            params.append(category)

        total = conn.execute(f"SELECT COUNT(*) FROM memories{where}", params).fetchone()[0]

        # 分组统计
        grouped = {}
        rows = conn.execute(
            f"SELECT {group_by}, COUNT(*), MAX(created_at), MIN(created_at) "
            f"FROM memories{where} GROUP BY {group_by} ORDER BY COUNT(*) DESC",
            params
        ).fetchall()
        for row in rows:
            key = row[0] or "unknown"
            count = row[1]
            latest_ts = row[2]
            oldest_ts = row[3]
            # 取该组前 3 条预览
            samples = conn.execute(
                f"SELECT content FROM memories{where} AND {group_by} = ? "
                f"ORDER BY created_at DESC LIMIT 3",
                params + [row[0]]
            ).fetchall()
            grouped[key] = {
                "count": count,
                "latest": datetime.fromtimestamp(latest_ts, tz=timezone.utc).strftime("%Y-%m-%d") if latest_ts else "",
                "oldest": datetime.fromtimestamp(oldest_ts, tz=timezone.utc).strftime("%Y-%m-%d") if oldest_ts else "",
                "samples": [r[0][:80] for r in samples],
            }

        # 近期活动
        last_7d = conn.execute(
            f"SELECT COUNT(*) FROM memories{where} AND created_at >= ?",
            params + [now - 7 * 86400]
        ).fetchone()[0]
        last_30d = conn.execute(
            f"SELECT COUNT(*) FROM memories{where} AND created_at >= ?",
            params + [now - 30 * 86400]
        ).fetchone()[0]

        # 热门标签
        tag_counts: Dict[str, int] = {}
        for row in conn.execute(f"SELECT tags FROM memories{where}", params):
            if row[0]:
                try:
                    for t in json.loads(row[0]):
                        tag_counts[t] = tag_counts.get(t, 0) + 1
                except (json.JSONDecodeError, TypeError):
                    pass
        top_tags = sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)[:10]

        return {
            "total": total,
            "grouped": grouped,
            "recent_activity": {
                "last_7d": last_7d,
                "last_30d": last_30d,
            },
            "top_tags": top_tags,
        }


    def agent_stats(self, agent_id: Optional[str] = None) -> Dict[str, Any]:
        """Agent 记忆统计（v5.2.2 新增）

        统计按 Agent 来源分组的记忆数据，支持查询特定 Agent。

        Args:
            agent_id: 指定 Agent ID（None 表示统计全部 Agent）

        Returns:
            {
                "total_agents": 总 Agent 数,
                "by_agent": {agent_id: {count, last_active, top_categories}},
                "agent_detail": 指定 Agent 的详情（如果提供了 agent_id）
            }
        """
        conn = self._get_conn()

        if agent_id:
            # 查询特定 Agent
            total = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE source_agent = ?",
                (agent_id,)
            ).fetchone()[0]

            categories = conn.execute(
                "SELECT category, COUNT(*) as cnt FROM memories WHERE source_agent = ? GROUP BY category ORDER BY cnt DESC LIMIT 10",
                (agent_id,)
            ).fetchall()

            last_active = conn.execute(
                "SELECT MAX(created_at) FROM memories WHERE source_agent = ?",
                (agent_id,)
            ).fetchone()[0] or 0

            layers = conn.execute(
                "SELECT layer, COUNT(*) as cnt FROM memories WHERE source_agent = ? GROUP BY layer",
                (agent_id,)
            ).fetchall()

            return {
                "agent_id": agent_id,
                "total_memories": total,
                "last_active": last_active,
                "by_category": {r[0]: r[1] for r in categories},
                "by_layer": {r[0]: r[1] for r in layers},
            }

        # 统计所有 Agent
        agents = conn.execute(
            "SELECT source_agent, COUNT(*) as cnt, MAX(created_at) as last_active "
            "FROM memories WHERE source_agent != '' GROUP BY source_agent ORDER BY cnt DESC"
        ).fetchall()

        by_agent = {}
        for row in agents:
            agent = row[0]
            count = row[1]
            last_active = row[2]

            # 获取每个 Agent 的 top 分类
            top_cats = conn.execute(
                "SELECT category, COUNT(*) as cnt FROM memories WHERE source_agent = ? "
                "GROUP BY category ORDER BY cnt DESC LIMIT 5",
                (agent,)
            ).fetchall()

            by_agent[agent] = {
                "count": count,
                "last_active": last_active,
                "top_categories": [r[0] for r in top_cats[:5]],
            }

        return {
            "total_agents": len(by_agent),
            "by_agent": by_agent,
        }


    def list_by_agent(self,
                      agent_id: str,
                      limit: int = 100,
                      offset: int = 0) -> List[MemoryEntry]:
        """列出特定 Agent 的记忆（v5.2.2 新增）"""
        conn = self._get_conn()
        # v5.5.5 fix: 排除回收站记忆
        rows = conn.execute(
            "SELECT * FROM memories WHERE source_agent = ? AND category != 'trash' ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (agent_id, limit, offset)
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]


    def evolve_memories(self,
                        dry_run: bool = False,
                        actor: str = "system",
                        session_id: str = "evolve") -> Dict[str, Any]:
        """记忆演化 - 基于艾宾浩斯遗忘曲线自动升级记忆层级（v5.2.2 新增）

        规则：
        - 短期记忆创建超过 24 小时且被访问过 → 升级为长期记忆
        - 长期记忆创建超过 7 天且收藏/重要 → 升级为永久记忆
        - 超过 30 天未访问的短期记忆 → 标记为待清理

        Args:
            dry_run: 仅统计不执行
            actor: 操作者
            session_id: 会话 ID

        Returns:
            演化统计结果
        """
        conn = self._get_conn()
        now = time.time()
        # v6.7.3 清理：day_seconds / short_to_long_days / long_to_perm_days /
        # stale_days 死变量——演化阈值已直接内联进下方 SQL（1 / 7 / 30 天
        # 硬编码），与 docstring 规则一一对应。若未来要把阈值做成可配置，
        # 应同步 SQL 与本处单一来源，不要只改变量。

        # 重新计算
        short_to_long = conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE layer = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= 1 "
            "AND access_count > 0",
            (MemoryLayer.SHORT_TERM.value,)
        ).fetchone()[0]

        long_to_perm = conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE layer = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= 7 "
            "AND (starred = 1 OR importance IN ('HIGH', 'CRITICAL'))",
            (MemoryLayer.LONG_TERM.value,)
        ).fetchone()[0]

        stale_short = conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE layer = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= 30 "
            "AND access_count = 0",
            (MemoryLayer.SHORT_TERM.value,)
        ).fetchone()[0]

        result = {
            "short_to_long": short_to_long,
            "long_to_permanent": long_to_perm,
            "stale_short_term": stale_short,
            "total_evolvable": short_to_long + long_to_perm,
            "executed": not dry_run,
        }

        if dry_run:
            return result

        # 执行升级
        upgraded_short = 0
        rows = conn.execute(
            "SELECT id, privacy FROM memories "
            "WHERE layer = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= 1 "
            "AND access_count > 0 LIMIT 200",
            (MemoryLayer.SHORT_TERM.value,)
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE memories SET layer = ?, updated_at = ? WHERE id = ?",
                (MemoryLayer.LONG_TERM.value, now, row[0])
            )
            self._add_audit(
                "evolve", row[0], actor, session_id,
                row[1] if row[1] else "",
                {"transition": "short_term→long_term"}
            )
            upgraded_short += 1

        upgraded_long = 0
        rows = conn.execute(
            "SELECT id, privacy FROM memories "
            "WHERE layer = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= 7 "
            "AND (starred = 1 OR importance IN ('HIGH', 'CRITICAL')) LIMIT 100",
            (MemoryLayer.LONG_TERM.value,)
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE memories SET layer = ?, updated_at = ? WHERE id = ?",
                (MemoryLayer.PERMANENT.value, now, row[0])
            )
            self._add_audit(
                "evolve", row[0], actor, session_id,
                row[1] if row[1] else "",
                {"transition": "long_term→permanent"}
            )
            upgraded_long += 1

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        result["upgraded_to_long"] = upgraded_short
        result["upgraded_to_permanent"] = upgraded_long
        return result


    def transfer_agent_memories(self,
                                from_agent: str,
                                to_agent: str,
                                category: Optional[str] = None,
                                actor: str = "system",
                                session_id: str = "transfer") -> Dict[str, Any]:
        """Agent 记忆迁移 - 将一个 Agent 的记忆转移给另一个（v5.2.2 新增）

        Args:
            from_agent: 源 Agent ID
            to_agent: 目标 Agent ID
            category: 可选，仅迁移指定分类
            actor: 操作者
            session_id: 会话 ID

        Returns:
            迁移统计
        """
        conn = self._get_conn()
        now = time.time()

        query = "SELECT id, privacy FROM memories WHERE source_agent = ? AND category != 'trash'"
        params = [from_agent]

        if category:
            query += " AND category = ?"
            params.append(category)

        rows = conn.execute(query, params).fetchall()
        total = len(rows)

        for row in rows:
            conn.execute(
                "UPDATE memories SET source_agent = ?, updated_at = ? WHERE id = ?",
                (to_agent, now, row["id"])
            )
            self._add_audit(
                "agent_transfer", row["id"], actor, session_id,
                row["privacy"] if row["privacy"] else "",
                {"from_agent": from_agent, "to_agent": to_agent}
            )

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return {
            "from_agent": from_agent,
            "to_agent": to_agent,
            "transferred": total,
            "category_filter": category,
        }


    def clean_agent_memories(self,
                             agent_id: str,
                             older_than_days: int = 90,
                             max_importance: Optional[str] = None,
                             dry_run: bool = False,
                             actor: str = "system",
                             session_id: str = "clean") -> Dict[str, Any]:
        """清理 Agent 的旧记忆（v5.2.2 新增）

        清理指定 Agent 创建的、超过指定天数、重要度低于等于指定级别的记忆，移入回收站。

        Args:
            agent_id: Agent ID
            older_than_days: 清理超过多少天的记忆
            max_importance: 最高清理的重要级别（LOW/MEDIUM/HIGH/CRITICAL），None 表示清理所有
            dry_run: 仅统计不执行
            actor: 操作者
            session_id: 会话 ID

        Returns:
            清理统计
        """
        conn = self._get_conn()
        now = time.time()

        importance_order = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
        clean_importances = []

        if max_importance:
            try:
                max_imp = Importance.from_string(max_importance)
                max_idx = importance_order.index(max_imp.value)
                clean_importances = importance_order[:max_idx + 1]
            except (ValueError, KeyError):
                clean_importances = importance_order
        else:
            clean_importances = importance_order

        query = (
            "SELECT id, content, privacy FROM memories "
            "WHERE source_agent = ? AND category != 'trash' "
            "AND (julianday('now') - julianday(created_at, 'unixepoch')) >= ? "
            "AND importance IN ({}) AND starred = 0"
        ).format(",".join(["?"] * len(clean_importances)))
        params = [agent_id, older_than_days] + clean_importances

        rows = conn.execute(query, params).fetchall()
        total = len(rows)

        result = {
            "agent_id": agent_id,
            "older_than_days": older_than_days,
            "max_importance": max_importance,
            "clean_importances": clean_importances,
            "to_clean": total,
            "cleaned": 0,
            "executed": not dry_run,
        }

        if dry_run:
            return result

        for row in rows:
            conn.execute(
                "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                (now, row[0])
            )
            self._add_audit("agent_clean", row[0], actor, session_id,
                             row[2] if row[2] else "")

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        result["cleaned"] = total
        return result


    def quality_score(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """记忆质量评分（v5.2.2 新增）"""
        entry = self.get_memory(memory_id)
        if not entry:
            return None

        import time
        now = time.time()

        scores = {}
        total = 0.0

        # 1. 内容长度评分（0-20分）
        content_len = len(entry.content)
        if 50 <= content_len <= 500:
            scores["content_length"] = 20
        elif content_len < 50:
            scores["content_length"] = max(5, content_len // 10)
        elif content_len <= 1000:
            scores["content_length"] = 15
        else:
            scores["content_length"] = 10
        total += scores["content_length"]

        # 2. 访问频率评分（0-25分）
        access_count = entry.access_count
        if access_count >= 10:
            scores["access_frequency"] = 25
        elif access_count >= 5:
            scores["access_frequency"] = 20
        elif access_count >= 2:
            scores["access_frequency"] = 15
        elif access_count >= 1:
            scores["access_frequency"] = 10
        else:
            scores["access_frequency"] = 5
        total += scores["access_frequency"]

        # 3. 收藏状态（0-15分）
        scores["starred"] = 15 if entry.starred else 0
        total += scores["starred"]

        # 4. 重要性评分（0-20分）
        importance_scores = {
            "CRITICAL": 20,
            "HIGH": 15,
            "MEDIUM": 10,
            "LOW": 5,
        }
        scores["importance"] = importance_scores.get(entry.importance.value, 10)
        total += scores["importance"]

        # 5. 标签丰富度（0-10分）
        tag_count = len(entry.tags)
        if tag_count >= 5:
            scores["tag_richness"] = 10
        elif tag_count >= 3:
            scores["tag_richness"] = 7
        elif tag_count >= 1:
            scores["tag_richness"] = 5
        else:
            scores["tag_richness"] = 0
        total += scores["tag_richness"]

        # 6. 时间衰减（0-10分）
        age_days = (now - entry.created_at) / 86400
        if age_days <= 1:
            scores["freshness"] = 10
        elif age_days <= 7:
            scores["freshness"] = 8
        elif age_days <= 30:
            scores["freshness"] = 6
        elif age_days <= 90:
            scores["freshness"] = 4
        else:
            scores["freshness"] = 2
        total += scores["freshness"]

        # 7. 记忆层级加分（0-5分）
        layer_scores = {
            "permanent": 5,
            "long_term": 3,
            "short_term": 1,
            "sensory": 0,
        }
        scores["layer_bonus"] = layer_scores.get(entry.layer.value, 0)
        total += scores["layer_bonus"]

        return {
            "memory_id": memory_id,
            "total_score": round(total, 1),
            "max_score": 100,
            "percentage": round(total, 1),
            "grade": self._score_to_grade(total),
            "breakdown": scores,
        }


    def _score_to_grade(self, score: float) -> str:
        """分数转等级"""
        if score >= 85:
            return "优秀"
        elif score >= 70:
            return "良好"
        elif score >= 55:
            return "中等"
        elif score >= 40:
            return "及格"
        else:
            return "需改进"


    def rank_agents(self,
                    by: str = "count",
                    limit: int = 20) -> List[Dict[str, Any]]:
        """Agent 排行榜（v5.2.9 新增）

        Args:
            by: 排序维度（count / last_active / avg_importance / starred）
            limit: 返回数量

        Returns:
            Agent 排名列表
        """
        conn = self._get_conn()
        # v5.2.9 安全加固：by 白名单枚举校验
        _ALLOWED = {"count", "last_active", "avg_importance", "starred"}
        if by not in _ALLOWED:
            by = "count"

        imp_weights = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "TRIVIAL": 0}

        rows = conn.execute(
            "SELECT source_agent, COUNT(*) as cnt, MAX(created_at) as last_active, "
            "SUM(starred) as starred_cnt FROM memories "
            "WHERE source_agent != '' GROUP BY source_agent"
        ).fetchall()

        result = []
        for r in rows:
            agent = r[0]
            count = r[1]
            last_active = r[2] or 0
            starred_cnt = r[3] or 0
            avg_imp = 0.0
            if count > 0:
                imps = conn.execute(
                    "SELECT importance FROM memories WHERE source_agent = ?", (agent,)
                ).fetchall()
                total_imp = sum(imp_weights.get(str(i[0]), 2) for i in imps)
                avg_imp = total_imp / count

            result.append({
                "agent_id": agent,
                "count": count,
                "last_active": last_active,
                "starred_count": starred_cnt,
                "avg_importance": round(avg_imp, 2),
            })

        sort_map = {
            "count": lambda x: -x["count"],
            "last_active": lambda x: -x["last_active"],
            "avg_importance": lambda x: -x["avg_importance"],
            "starred": lambda x: -x["starred_count"],
        }
        result.sort(key=sort_map[by])
        return result[:limit]


    def forget_agent_memories(self,
                              agent_id: str,
                              min_quality_score: int = 30,
                              older_than_days: int = 30,
                              dry_run: bool = False,
                              actor: str = "cli",
                              session_id: str = "forget") -> Dict[str, Any]:
        """遗忘 Agent 低质量旧记忆（v5.2.9 新增）

        Args:
            agent_id: 目标 Agent ID
            min_quality_score: 低于此质量分数的记忆才会被清理
            older_than_days: 只清理超过此天数未更新的记忆
            dry_run: 仅预览
            actor: 操作者
            session_id: 会话 ID

        Returns:
            {evaluated, selected, cleaned}
        """
        conn = self._get_conn()
        # v5.2.9 安全加固：数值边界
        min_quality_score = max(0, min(100, int(min_quality_score)))
        older_than_days = max(0, int(older_than_days))
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"evaluated": 0, "selected": 0, "cleaned": 0,
                    "error": "无效 agent_id"}

        now = time.time()
        cutoff = now - older_than_days * 86400

        mems = conn.execute(
            "SELECT id, source_agent, updated_at, privacy FROM memories "
            "WHERE source_agent = ? AND updated_at < ? AND category != 'trash'",
            (agent_id[:128], cutoff)
        ).fetchall()

        selected_ids = []
        # v5.5.5 fix: 记录 privacy 用于审计日志
        privacy_map = {}
        for r in mems:
            mid = r[0]
            privacy_map[mid] = r[3] if r[3] else ""
            qs = self.quality_score(mid)
            if qs and qs["total_score"] < min_quality_score:
                selected_ids.append(mid)

        if not dry_run and selected_ids:
            placeholders = ",".join("?" * len(selected_ids))
            conn.execute(
                f"UPDATE memories SET category='trash', updated_at=? "
                f"WHERE id IN ({placeholders})",
                [now] + selected_ids,
            )
            for mid in selected_ids:
                self._add_audit("agent_forget", mid, actor, session_id,
                                 privacy_map.get(mid, ""))
            # v6.5.7：写路径缓存失效
            self._memory_cache.clear()
            conn.commit()

        return {
            "agent_id": agent_id,
            "evaluated": len(mems),
            "selected": len(selected_ids),
            "cleaned": 0 if dry_run else len(selected_ids),
            "selected_ids": selected_ids[:20],
        }


    def list_lines_by_scene(self,
                            scene_id: str,
                            limit: int = 500,
                            offset: int = 0) -> List[DramaLine]:
        """按场次列出所有台词（v5.2.9 新增）"""
        conn = self._get_conn()
        # 安全：ID 长度限制
        sid = scene_id[:64] if isinstance(scene_id, str) else ""
        limit = max(1, min(10000, int(limit)))
        offset = max(0, int(offset))
        rows = conn.execute(
            "SELECT * FROM drama_lines WHERE scene_id = ? "
            "ORDER BY COALESCE(episode, 0), COALESCE(created_at, 0) LIMIT ? OFFSET ?",
            (sid, limit, offset),
        ).fetchall()
        return [self._row_to_line(r) for r in rows]


    def list_lines_by_character(self,
                                character_id: str,
                                drama_id: Optional[str] = None,
                                limit: int = 500,
                                offset: int = 0) -> List[DramaLine]:
        """按角色列出所有台词（v5.2.9 新增）"""
        conn = self._get_conn()
        cid = character_id[:64] if isinstance(character_id, str) else ""
        limit = max(1, min(10000, int(limit)))
        offset = max(0, int(offset))

        if drama_id:
            did = drama_id[:64] if isinstance(drama_id, str) else ""
            rows = conn.execute(
                "SELECT * FROM drama_lines WHERE character_id = ? AND drama_id = ? "
                "ORDER BY COALESCE(episode, 0), COALESCE(created_at, 0) LIMIT ? OFFSET ?",
                (cid, did, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM drama_lines WHERE character_id = ? "
                "ORDER BY drama_id, COALESCE(episode, 0), COALESCE(created_at, 0) LIMIT ? OFFSET ?",
                (cid, limit, offset),
            ).fetchall()
        return [self._row_to_line(r) for r in rows]


    def top_rated_dramas(self,
                         genre: Optional[str] = None,
                         min_rating: float = 0.0,
                         limit: int = 50) -> List[DramaSeries]:
        """高分短剧排行榜（v5.2.9 新增，别名 drama-stars）"""
        conn = self._get_conn()
        limit = max(1, min(1000, int(limit)))
        min_rating = max(0.0, min(10.0, float(min_rating)))

        sql = "SELECT * FROM drama_series WHERE rating >= ?"
        params: List[Any] = [min_rating]

        # 枚举白名单校验 genre
        _ALLOWED_GENRES = {g.value for g in DramaGenre}
        if genre:
            g = genre.strip().upper() if isinstance(genre, str) else ""
            if g in _ALLOWED_GENRES:
                sql += " AND genre = ?"
                params.append(g)

        sql += " ORDER BY rating DESC, current_episode DESC LIMIT ?"
        params.append(limit)

        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_drama(r) for r in rows]


    def import_dramas_from_json(self,
                                input_path: str,
                                skip_existing: bool = True) -> Dict[str, int]:
        """从 JSON 文件批量导入短剧（v5.2.9 新增）

        导入结构与 export_dramas 相同，包含：dramas[], scenes[], characters[], lines[]。

        Args:
            input_path: JSON 文件路径（已在核心层外部做路径校验更好，此处也再校验一次）
            skip_existing: 跳过已存在的短剧（按 title 匹配）

        Returns:
            {dramas, scenes, characters, lines, skipped, failed}
        """
        # v5.2.9 安全加固：路径二次校验
        safe_path = _safe_path(input_path, must_exist=True,
                               allowed_exts={".json"}, max_size=500 * 1024 * 1024)

        import json
        with open(str(safe_path), "r", encoding="utf-8") as f:
            data = json.load(f)

        stats = {"dramas": 0, "scenes": 0, "characters": 0, "lines": 0,
                 "skipped": 0, "failed": 0}

        conn = self._get_conn()
        dramas_raw = data.get("dramas", [])
        if len(dramas_raw) > 1000:
            dramas_raw = dramas_raw[:1000]

        for drama_data in dramas_raw:
            try:
                title = str(drama_data.get("title", ""))[:512]
                if not title:
                    stats["failed"] += 1
                    continue

                # skip_existing
                if skip_existing:
                    exists = conn.execute(
                        "SELECT id FROM drama_series WHERE title = ?", (title,)
                    ).fetchone()
                    if exists:
                        stats["skipped"] += 1
                        continue

                # 创建短剧
                genre_str = str(drama_data.get("genre", "OTHER"))[:64]
                try:
                    genre_enum = DramaGenre(genre_str)
                except ValueError:
                    genre_enum = DramaGenre.OTHER

                status_str = str(drama_data.get("status", "PLANNED"))[:64]
                try:
                    status_enum = DramaStatus(status_str)
                except ValueError:
                    status_enum = DramaStatus.PLANNED

                new_drama = self.add_drama(
                    title=title,
                    description=str(drama_data.get("description", ""))[:5000],
                    genre=genre_enum,
                    total_episodes=max(0, int(drama_data.get("total_episodes", 0) or 0)),
                    current_episode=max(0, int(drama_data.get("current_episode", 0) or 0)),
                    rating=max(0.0, min(10.0, float(drama_data.get("rating", 0) or 0))),
                    platform=str(drama_data.get("platform", ""))[:128],
                    cover_url=str(drama_data.get("cover_url", ""))[:512],
                    tags=list(drama_data.get("tags", []) or [])[:64],
                    status=status_enum,
                    metadata={"actors": list(drama_data.get("actors", []) or [])[:128],
                              "director": str(drama_data.get("director", ""))[:128]},
                )
                stats["dramas"] += 1
                new_did = new_drama.id

                # 导入场次
                for scene_data in drama_data.get("scenes", [])[:1000]:
                    try:
                        # v6.7.3 清理：返回值死赋值（s/c/l）——stats 手动计数
                        self.add_scene(
                            drama_id=new_did,
                            title=str(scene_data.get("title", ""))[:512],
                            content=str(scene_data.get("description", ""))[:5000],
                            episode=max(0, int(scene_data.get("episode", 0) or 0)),
                            scene_number=max(0, int(scene_data.get("scene_number", 0) or 0)),
                            location=str(scene_data.get("location", ""))[:256],
                            time_of_day=str(scene_data.get("time_of_day", ""))[:64],
                            metadata={"notes": str(scene_data.get("notes", ""))[:5000]},
                        )
                        stats["scenes"] += 1
                    except Exception:
                        stats["failed"] += 1

                # 导入角色
                for char_data in drama_data.get("characters", [])[:500]:
                    try:
                        self.add_character(
                            drama_id=new_did,
                            name=str(char_data.get("name", ""))[:128],
                            actor=str(char_data.get("actor_name", ""))[:128],
                            description=str(char_data.get("description", ""))[:5000],
                            role=str(char_data.get("role_type", "supporting"))[:64],
                            tags=list(char_data.get("tags", []) or [])[:64],
                        )
                        stats["characters"] += 1
                    except Exception:
                        stats["failed"] += 1

                # 导入台词
                for line_data in drama_data.get("lines", [])[:50000]:
                    try:
                        self.add_line(
                            drama_id=new_did,
                            scene_id=str(line_data.get("scene_id", ""))[:64],
                            character_id=str(line_data.get("character_id", ""))[:64],
                            line_text=str(line_data.get("line_text", ""))[:5000],
                            character_name=str(line_data.get("character_name", ""))[:128],
                            context=str(line_data.get("context", ""))[:5000],
                            episode=max(0, int(line_data.get("episode", 0) or 0)),
                            timestamp=str(line_data.get("timestamp", ""))[:32],
                            is_classic=bool(line_data.get("is_classic", False)),
                            tags=list(line_data.get("tags", []) or [])[:64],
                        )
                        stats["lines"] += 1
                    except Exception:
                        stats["failed"] += 1

            except Exception:
                stats["failed"] += 1

        return stats


    def agent_profile(self, agent_id: str) -> Dict[str, Any]:
        """Agent 记忆画像（v5.3.0 新增）

        聚合分析指定 Agent 的记忆全景：总量/质量分布/层级分布/分类分布/
        活跃时间线/知识领域（标签 Top-N）/收藏与置顶统计。

        Args:
            agent_id: Agent ID

        Returns:
            画像字典
        """
        # v5.3.0 安全加固：ID 长度限制
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"error": "无效 agent_id"}

        conn = self._get_conn()
        aid = agent_id[:128]

        total = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ?", (aid,)
        ).fetchone()[0]

        if total == 0:
            return {"agent_id": aid, "total_memories": 0, "message": "该 Agent 暂无记忆"}

        # 层级分布
        layers = conn.execute(
            "SELECT layer, COUNT(*) as cnt FROM memories WHERE source_agent = ? GROUP BY layer",
            (aid,)
        ).fetchall()

        # 分类分布 Top-10
        cats = conn.execute(
            "SELECT category, COUNT(*) as cnt FROM memories WHERE source_agent = ? "
            "GROUP BY category ORDER BY cnt DESC LIMIT 10",
            (aid,)
        ).fetchall()

        # 重要度分布
        imps = conn.execute(
            "SELECT importance, COUNT(*) as cnt FROM memories WHERE source_agent = ? GROUP BY importance",
            (aid,)
        ).fetchall()

        # 收藏/置顶统计
        starred = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ? AND starred = 1", (aid,)
        ).fetchone()[0]
        pinned = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ? AND pinned = 1", (aid,)
        ).fetchone()[0]

        # 标签 Top-10（知识领域）
        tag_rows = conn.execute(
            "SELECT tags FROM memories WHERE source_agent = ? AND tags != ''", (aid,)
        ).fetchall()
        tag_counter: Dict[str, int] = {}
        for r in tag_rows:
            for t in self._safe_json_loads(r[0], []):
                t = str(t)[:64]
                tag_counter[t] = tag_counter.get(t, 0) + 1
        top_tags = sorted(tag_counter.items(), key=lambda x: -x[1])[:10]

        # 活跃时间线（按天聚合，最近 30 天）
        now = time.time()
        cutoff = now - 30 * 86400
        timeline = conn.execute(
            "SELECT created_at FROM memories WHERE source_agent = ? AND created_at >= ?",
            (aid, cutoff)
        ).fetchall()
        daily: Dict[str, int] = {}
        for r in timeline:
            ts = r[0] or 0
            day = time.strftime("%Y-%m-%d", time.localtime(ts))
            daily[day] = daily.get(day, 0) + 1

        # 质量分布（采样最多 200 条，避免大 Agent 性能问题）
        sample_ids = conn.execute(
            "SELECT id FROM memories WHERE source_agent = ? LIMIT 200", (aid,)
        ).fetchall()
        quality_dist = {"优秀": 0, "良好": 0, "中等": 0, "及格": 0, "需改进": 0}
        for r in sample_ids:
            qs = self.quality_score(r[0])
            if qs:
                quality_dist[qs["grade"]] = quality_dist.get(qs["grade"], 0) + 1

        last_active = conn.execute(
            "SELECT MAX(created_at) FROM memories WHERE source_agent = ?", (aid,)
        ).fetchone()[0] or 0
        first_active = conn.execute(
            "SELECT MIN(created_at) FROM memories WHERE source_agent = ?", (aid,)
        ).fetchone()[0] or 0

        return {
            "agent_id": aid,
            "total_memories": total,
            "first_active": first_active,
            "last_active": last_active,
            "by_layer": {r[0]: r[1] for r in layers},
            "by_category": {r[0]: r[1] for r in cats},
            "by_importance": {r[0]: r[1] for r in imps},
            "starred_count": starred,
            "pinned_count": pinned,
            "top_tags": [{"tag": t, "count": c} for t, c in top_tags],
            "activity_timeline_30d": daily,
            "quality_distribution_sample": quality_dist,
            "quality_sample_size": len(sample_ids),
        }


    def merge_agent_memories(self,
                             from_agent: str,
                             to_agent: str,
                             dedup: str = "exact",
                             dry_run: bool = False,
                             actor: str = "cli",
                             session_id: str = "merge") -> Dict[str, Any]:
        """合并两个 Agent 的记忆（v5.3.0 新增）

        将 from_agent 的记忆迁移到 to_agent，支持去重：
        - exact: 内容完全相同则跳过
        - none: 不去重，全部迁移

        Args:
            from_agent: 源 Agent ID
            to_agent: 目标 Agent ID
            dedup: 去重模式（exact / none）
            dry_run: 仅预览
            actor: 操作者
            session_id: 会话 ID

        Returns:
            {evaluated, migrated, skipped_duplicates, failed}
        """
        # v5.3.0 安全加固
        if not from_agent or not isinstance(from_agent, str) or len(from_agent) > 128:
            return {"evaluated": 0, "migrated": 0, "error": "无效 from_agent"}
        if not to_agent or not isinstance(to_agent, str) or len(to_agent) > 128:
            return {"evaluated": 0, "migrated": 0, "error": "无效 to_agent"}
        if from_agent == to_agent:
            return {"evaluated": 0, "migrated": 0, "error": "源和目标 Agent 相同"}

        _ALLOWED_DEDUP = {"exact", "none"}
        if dedup not in _ALLOWED_DEDUP:
            dedup = "exact"

        conn = self._get_conn()
        fa = from_agent[:128]
        ta = to_agent[:128]

        src_rows = conn.execute(
            "SELECT id, content, privacy FROM memories WHERE source_agent = ? AND category != 'trash'", (fa,)
        ).fetchall()

        # 如果去重，预取目标 Agent 已有内容集合
        existing_contents: set = set()
        if dedup == "exact":
            tgt_rows = conn.execute(
                "SELECT content FROM memories WHERE source_agent = ? AND category != 'trash'", (ta,)
            ).fetchall()
            for r in tgt_rows:
                existing_contents.add(r[0])

        now = time.time()
        migrated = 0
        skipped = 0
        failed = 0

        for r in src_rows:
            mid = r[0]
            content = r[1]
            if dedup == "exact" and content in existing_contents:
                skipped += 1
                continue
            if not dry_run:
                try:
                    conn.execute(
                        "UPDATE memories SET source_agent = ?, updated_at = ? WHERE id = ?",
                        (ta, now, mid)
                    )
                    self._add_audit("agent_merge", mid, actor, session_id,
                                    r["privacy"] if r["privacy"] else "",
                                    {"from_agent": fa, "to_agent": ta})
                except Exception:
                    failed += 1
                    continue
            migrated += 1

        if not dry_run and migrated > 0:
            # v6.5.7：写路径缓存失效
            self._memory_cache.clear()
            conn.commit()

        return {
            "from_agent": fa,
            "to_agent": ta,
            "dedup": dedup,
            "evaluated": len(src_rows),
            "migrated": migrated,
            "skipped_duplicates": skipped,
            "failed": failed,
        }


    def export_agent_memories(self,
                              agent_id: str,
                              output_path: str,
                              include_audit: bool = False) -> Dict[str, Any]:
        """导出 Agent 全部记忆为独立 JSON 包（v5.3.0 新增）

        Args:
            agent_id: Agent ID
            output_path: 输出 JSON 路径
            include_audit: 是否包含审计日志

        Returns:
            {agent_id, total, file_path}
        """
        # v5.3.0 安全加固
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"error": "无效 agent_id"}

        # 路径校验
        path = _safe_path(output_path, allowed_exts={".json"})

        aid = agent_id[:128]
        entries = self.list_by_agent(agent_id=aid, limit=100000, offset=0)

        export_data: Dict[str, Any] = {
            "version": __version__,
            "export_type": "agent_memories",
            "agent_id": aid,
            "export_time": "",
            "total": len(entries),
            "memories": [],
        }
        from datetime import datetime
        export_data["export_time"] = datetime.now().isoformat()

        for e in entries:
            d = e.to_dict() if hasattr(e, "to_dict") else vars(e)
            export_data["memories"].append(d)

        if include_audit:
            conn = self._get_conn()
            audits = conn.execute(
                "SELECT * FROM audit_log WHERE memory_id IN "
                "(SELECT id FROM memories WHERE source_agent = ?) LIMIT 10000",
                (aid,)
            ).fetchall()
            export_data["audit_logs"] = [dict(r) for r in audits]

        path.parent.mkdir(parents=True, exist_ok=True)
        import json
        with open(str(path), "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2, default=str)

        # v6.8.0 安全修复：0644 → 0600。导出文件含记忆明文（可选含审计日志），
        # 与全库导出/密钥文件（mindforge.py 0600 惯例）对齐，杜绝同机其他用户可读。
        try:
            import stat
            import os
            os.chmod(str(path), stat.S_IRUSR | stat.S_IWUSR)
        except (OSError, ImportError):
            pass

        return {
            "agent_id": aid,
            "total": len(entries),
            "file_path": str(path),
        }


    def drama_detail_stats(self, drama_id: str) -> Optional[Dict[str, Any]]:
        """短剧深度统计（v5.3.0 新增）

        Args:
            drama_id: 短剧 ID

        Returns:
            包含台词数/角色数/场次数/总字数/经典占比等
        """
        conn = self._get_conn()
        did = drama_id[:64] if isinstance(drama_id, str) else ""
        if not did:
            return None

        drama = self.get_drama(did)
        if not drama:
            return None

        scene_count = conn.execute(
            "SELECT COUNT(*) FROM drama_scenes WHERE drama_id = ?", (did,)
        ).fetchone()[0]
        char_count = conn.execute(
            "SELECT COUNT(*) FROM drama_characters WHERE drama_id = ?", (did,)
        ).fetchone()[0]
        line_count = conn.execute(
            "SELECT COUNT(*) FROM drama_lines WHERE drama_id = ?", (did,)
        ).fetchone()[0]
        classic_count = conn.execute(
            "SELECT COUNT(*) FROM drama_lines WHERE drama_id = ? AND is_classic = 1", (did,)
        ).fetchone()[0]

        # 总字数 & 平均台词长度
        text_info = conn.execute(
            "SELECT SUM(LENGTH(line_text)) as total_chars, "
            "AVG(LENGTH(line_text)) as avg_len FROM drama_lines WHERE drama_id = ?",
            (did,)
        ).fetchone()
        total_chars = text_info[0] or 0
        avg_line_len = round(text_info[1] or 0, 1)

        # 每集台词数分布
        ep_dist = conn.execute(
            "SELECT episode, COUNT(*) as cnt FROM drama_lines "
            "WHERE drama_id = ? GROUP BY episode ORDER BY episode", (did,)
        ).fetchall()

        # 台词最多的角色 Top-5
        top_chars = conn.execute(
            "SELECT character_name, COUNT(*) as cnt FROM drama_lines "
            "WHERE drama_id = ? AND character_name != '' "
            "GROUP BY character_name ORDER BY cnt DESC LIMIT 5", (did,)
        ).fetchall()

        classic_ratio = round(classic_count / line_count * 100, 1) if line_count > 0 else 0.0

        return {
            "drama_id": did,
            "title": drama.title,
            "genre": drama.genre.value if hasattr(drama.genre, "value") else str(drama.genre),
            "status": drama.status.value if hasattr(drama.status, "value") else str(drama.status),
            "rating": drama.rating,
            "total_episodes": drama.total_episodes,
            "current_episode": drama.current_episode,
            "scene_count": scene_count,
            "character_count": char_count,
            "line_count": line_count,
            "classic_line_count": classic_count,
            "classic_ratio": classic_ratio,
            "total_text_chars": total_chars,
            "avg_line_length": avg_line_len,
            "episode_distribution": {str(r[0]): r[1] for r in ep_dist},
            "top_characters_by_lines": [
                {"name": r[0], "line_count": r[1]} for r in top_chars
            ],
        }


    def random_lines(self,
                     drama_id: Optional[str] = None,
                     character_id: Optional[str] = None,
                     is_classic: Optional[bool] = None,
                     count: int = 1) -> List[DramaLine]:
        """随机抽取台词（v5.3.0 新增）

        Args:
            drama_id: 限定短剧
            character_id: 限定角色
            is_classic: 仅经典台词
            count: 抽取数量

        Returns:
            随机台词列表
        """
        conn = self._get_conn()
        count = max(1, min(100, int(count)))

        sql = "SELECT * FROM drama_lines WHERE 1=1"
        params: List[Any] = []

        if drama_id:
            sql += " AND drama_id = ?"
            params.append(drama_id[:64])
        if character_id:
            sql += " AND character_id = ?"
            params.append(character_id[:64])
        if is_classic is not None:
            sql += " AND is_classic = ?"
            params.append(1 if is_classic else 0)

        sql += " ORDER BY RANDOM() LIMIT ?"
        params.append(count)

        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_line(r) for r in rows]


    def character_profile(self,
                          character_id: str,
                          drama_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """角色画像分析（v5.3.0 新增）

        Args:
            character_id: 角色 ID
            drama_id: 限定短剧（可选）

        Returns:
            角色画像：台词数/经典台词数/出场场次/平均台词长度/台词风格
        """
        conn = self._get_conn()
        cid = character_id[:64] if isinstance(character_id, str) else ""
        if not cid:
            return None

        # 查找角色信息
        char = None
        if drama_id:
            did = drama_id[:64]
            chars = conn.execute(
                "SELECT * FROM drama_characters WHERE id = ? AND drama_id = ?",
                (cid, did)
            ).fetchall()
        else:
            chars = conn.execute(
                "SELECT * FROM drama_characters WHERE id = ?", (cid,)
            ).fetchall()

        if chars:
            char = self._row_to_character(chars[0])
        else:
            # 可能角色 ID 不在 characters 表但台词中有记录
            name_row = conn.execute(
                "SELECT character_name FROM drama_lines WHERE character_id = ? LIMIT 1",
                (cid,)
            ).fetchone()
            if not name_row:
                return None

        # 统计台词
        if drama_id:
            did = drama_id[:64]
            line_sql = "SELECT COUNT(*), SUM(is_classic), SUM(LENGTH(line_text)), " \
                       "COUNT(DISTINCT scene_id) FROM drama_lines " \
                       "WHERE character_id = ? AND drama_id = ?"
            line_params = [cid, did]
        else:
            line_sql = "SELECT COUNT(*), SUM(is_classic), SUM(LENGTH(line_text)), " \
                       "COUNT(DISTINCT scene_id) FROM drama_lines " \
                       "WHERE character_id = ?"
            line_params = [cid]

        info = conn.execute(line_sql, line_params).fetchone()
        total_lines = info[0] or 0
        classic_lines = info[1] or 0
        total_chars = info[2] or 0
        scene_count = info[3] or 0

        avg_line_len = round(total_chars / total_lines, 1) if total_lines > 0 else 0.0

        # 出场短剧列表
        dramas = conn.execute(
            "SELECT DISTINCT drama_id FROM drama_lines WHERE character_id = ?", (cid,)
        ).fetchall()

        # 最长台词（代表性台词）
        longest = conn.execute(
            "SELECT line_text FROM drama_lines WHERE character_id = ? "
            "ORDER BY LENGTH(line_text) DESC LIMIT 1", (cid,)
        ).fetchone()
        longest_line = longest[0] if longest else ""

        # 经典台词数
        classic_ratio = round(classic_lines / total_lines * 100, 1) if total_lines > 0 else 0.0

        name = ""
        if char:
            name = char.name
        elif info:
            name_row = conn.execute(
                "SELECT character_name FROM drama_lines WHERE character_id = ? LIMIT 1", (cid,)
            ).fetchone()
            name = name_row[0] if name_row else ""

        return {
            "character_id": cid,
            "name": name,
            "drama_id": drama_id[:64] if drama_id else None,
            "total_lines": total_lines,
            "classic_lines": classic_lines,
            "classic_ratio": classic_ratio,
            "scene_appearances": scene_count,
            "drama_appearances": len(dramas),
            "drama_ids": [r[0] for r in dramas],
            "avg_line_length": avg_line_len,
            "total_text_chars": total_chars,
            "longest_line": longest_line[:300],
        }


    def search_agent_memories(self,
                              agent_id: str,
                              keyword: str,
                              limit: int = 50,
                              offset: int = 0) -> List[Any]:
        """在指定 Agent 的记忆中搜索关键词（v5.3.1 新增）

        Args:
            agent_id: Agent ID
            keyword: 搜索关键词
            limit: 返回数量上限
            offset: 偏移量

        Returns:
            匹配的记忆列表
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        kw = keyword[:200] if isinstance(keyword, str) else ""
        if not aid or not kw:
            return []

        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))

        # v5.3.1 安全加固：参数化查询防 SQL 注入；软删除通过 category='trash' 标记
        # v5.3.3 安全加固：LIKE 通配符转义，防 % 和 _ 注入
        pattern = f"%{_escape_like(kw)}%"
        rows = conn.execute(
            "SELECT * FROM memories WHERE source_agent = ? AND category != 'trash' "
            "AND (content LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\') "
            "ORDER BY importance DESC, created_at DESC LIMIT ? OFFSET ?",
            (aid, pattern, pattern, pattern, limit, offset)
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]


    def compare_agents(self,
                       agent_a: str,
                       agent_b: str) -> Dict[str, Any]:
        """对比两个 Agent 的记忆差异（v5.3.1 新增）

        Args:
            agent_a: Agent A ID
            agent_b: Agent B ID

        Returns:
            对比结果：各自记忆数、共同分类、独有分类、共同标签
        """
        conn = self._get_conn()
        aid_a = agent_a[:128] if isinstance(agent_a, str) else ""
        aid_b = agent_b[:128] if isinstance(agent_b, str) else ""
        if not aid_a or not aid_b:
            return {"error": "Agent ID 不能为空"}

        # 各自记忆总数（软删除通过 category='trash' 标记）
        count_a = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ? AND category != 'trash'",
            (aid_a,)
        ).fetchone()[0]
        count_b = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ? AND category != 'trash'",
            (aid_b,)
        ).fetchone()[0]

        # 各自分类集合
        cats_a = set(r[0] for r in conn.execute(
            "SELECT DISTINCT category FROM memories WHERE source_agent = ? AND category != 'trash' AND category IS NOT NULL",
            (aid_a,)
        ).fetchall())
        cats_b = set(r[0] for r in conn.execute(
            "SELECT DISTINCT category FROM memories WHERE source_agent = ? AND category != 'trash' AND category IS NOT NULL",
            (aid_b,)
        ).fetchall())

        # 各自标签集合
        tags_a = set()
        for r in conn.execute(
            "SELECT DISTINCT tags FROM memories WHERE source_agent = ? AND category != 'trash' AND tags IS NOT NULL",
            (aid_a,)
        ).fetchall():
            if r[0]:
                tags_a.update(t.strip() for t in r[0].split(",") if t.strip())
        tags_b = set()
        for r in conn.execute(
            "SELECT DISTINCT tags FROM memories WHERE source_agent = ? AND category != 'trash' AND tags IS NOT NULL",
            (aid_b,)
        ).fetchall():
            if r[0]:
                tags_b.update(t.strip() for t in r[0].split(",") if t.strip())

        # 平均重要度
        avg_a = conn.execute(
            "SELECT AVG(CASE importance WHEN 'CRITICAL' THEN 4 WHEN 'HIGH' THEN 3 WHEN 'MEDIUM' THEN 2 ELSE 1 END) "
            "FROM memories WHERE source_agent = ? AND category != 'trash'",
            (aid_a,)
        ).fetchone()[0] or 0
        avg_b = conn.execute(
            "SELECT AVG(CASE importance WHEN 'CRITICAL' THEN 4 WHEN 'HIGH' THEN 3 WHEN 'MEDIUM' THEN 2 ELSE 1 END) "
            "FROM memories WHERE source_agent = ? AND category != 'trash'",
            (aid_b,)
        ).fetchone()[0] or 0

        common_cats = sorted(cats_a & cats_b)
        only_a_cats = sorted(cats_a - cats_b)
        only_b_cats = sorted(cats_b - cats_a)
        common_tags = sorted(tags_a & tags_b)

        return {
            "agent_a": aid_a,
            "agent_b": aid_b,
            "count_a": count_a,
            "count_b": count_b,
            "avg_importance_a": round(avg_a, 2),
            "avg_importance_b": round(avg_b, 2),
            "common_categories": common_cats,
            "only_a_categories": only_a_cats,
            "only_b_categories": only_b_cats,
            "common_tags": common_tags[:50],
            "tags_a_count": len(tags_a),
            "tags_b_count": len(tags_b),
        }


    def search_dramas(self,
                      keyword: str,
                      genre: Optional[str] = None,
                      min_rating: float = 0.0,
                      limit: int = 50,
                      offset: int = 0) -> List[Any]:
        """按关键词搜索短剧（v5.3.1 新增）

        Args:
            keyword: 搜索关键词（匹配标题/描述/标签）
            genre: 类型过滤
            min_rating: 最低评分
            limit: 返回数量上限
            offset: 偏移量

        Returns:
            匹配的短剧列表
        """
        conn = self._get_conn()
        kw = keyword[:200] if isinstance(keyword, str) else ""
        if not kw:
            return []

        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))
        min_rating = max(0.0, min(10.0, float(min_rating)))

        # v5.3.3 安全加固：LIKE 通配符转义，防 % 和 _ 注入
        pattern = f"%{_escape_like(kw)}%"
        query = ("SELECT * FROM drama_series WHERE "
                 "(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')")
        params = [pattern, pattern, pattern]

        if genre:
            query += " AND genre = ?"
            params.append(genre)
        if min_rating > 0:
            query += " AND rating >= ?"
            params.append(min_rating)

        query += " ORDER BY rating DESC, updated_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        rows = conn.execute(query, params).fetchall()
        return [self._row_to_drama(r) for r in rows]


    def character_ranking(self,
                          drama_id: Optional[str] = None,
                          sort_by: str = "lines",
                          limit: int = 20) -> List[Dict[str, Any]]:
        """角色台词排行榜（v5.3.1 新增）

        Args:
            drama_id: 限定短剧（可选，不指定则全局排行）
            sort_by: 排序维度 lines/classic/scenes
            limit: 返回数量上限

        Returns:
            角色排行列表
        """
        conn = self._get_conn()
        limit = max(1, min(100, int(limit)))

        valid_sorts = {"lines": "total_lines", "classic": "classic_lines", "scenes": "scene_count"}
        sort_col = valid_sorts.get(sort_by, "total_lines")

        if drama_id:
            did = drama_id[:64] if isinstance(drama_id, str) else ""
            sql = (
                "SELECT character_id, character_name, "
                "COUNT(*) as total_lines, "
                "SUM(is_classic) as classic_lines, "
                "COUNT(DISTINCT scene_id) as scene_count, "
                "SUM(LENGTH(line_text)) as total_chars "
                "FROM drama_lines WHERE drama_id = ? "
                "GROUP BY character_id, character_name "
                f"ORDER BY {sort_col} DESC LIMIT ?"
            )
            rows = conn.execute(sql, (did, limit)).fetchall()
        else:
            sql = (
                "SELECT character_id, character_name, "
                "COUNT(*) as total_lines, "
                "SUM(is_classic) as classic_lines, "
                "COUNT(DISTINCT scene_id) as scene_count, "
                "SUM(LENGTH(line_text)) as total_chars "
                "FROM drama_lines "
                "GROUP BY character_id, character_name "
                f"ORDER BY {sort_col} DESC LIMIT ?"
            )
            rows = conn.execute(sql, (limit,)).fetchall()

        result = []
        for i, r in enumerate(rows):
            total = r[2] or 0
            classic = r[3] or 0
            scenes = r[4] or 0
            chars = r[5] or 0
            result.append({
                "rank": i + 1,
                "character_id": r[0] or "",
                "name": r[1] or "",
                "total_lines": total,
                "classic_lines": classic,
                "classic_ratio": round(classic / total * 100, 1) if total > 0 else 0.0,
                "scene_count": scenes,
                "total_chars": chars,
                "avg_line_length": round(chars / total, 1) if total > 0 else 0.0,
            })
        return result
