"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    Importance,
    List,
    MAX_CONTENT_LEN,
    MemoryEntry,
    MemoryLayer,
    Optional,
    _escape_like,
    _sanitize_html,
    _with_rollback,
    json,
    logger,
    math,
    sqlite3,
    time,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class MemoryToolsMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def prune_audit_log(self, keep_days: float = 90.0,
                        actions: Optional[List[str]] = None) -> Dict[str, Any]:
        """裁剪高频低价值审计行，控制 audit_log 无限增长（v6.2.0 新增）

        默认只裁 ``search`` 类审计（高频、无合规价值），写/删/导出等
        合规相关审计一律保留——审计的意义在留痕，搜索流水不属于留痕义务。

        Args:
            keep_days: 保留最近 N 天的 search 审计（默认 90 天）
            actions: 允许裁剪的 action 列表（默认 ['search']，
                传空列表等于全部保留、无操作）

        Returns:
            {deleted, kept_search_rows, total_rows, cutoff_days}
        """
        if actions is None:
            actions = ["search"]
        actions = [a for a in actions if isinstance(a, str) and a.strip()]
        if not actions or keep_days <= 0:
            conn = self._get_conn()
            return {"deleted": 0,
                    "kept_search_rows": int(conn.execute(
                        "SELECT COUNT(*) FROM audit_log WHERE action='search'"
                    ).fetchone()[0]),
                    "total_rows": int(conn.execute(
                        "SELECT COUNT(*) FROM audit_log").fetchone()[0]),
                    "cutoff_days": keep_days}
        cutoff = time.time() - keep_days * 86400
        ph = ",".join(["?"] * len(actions))
        conn = self._get_conn()
        cur = conn.execute(
            f"DELETE FROM audit_log WHERE action IN ({ph}) AND timestamp < ?",
            actions + [cutoff])
        deleted = cur.rowcount
        conn.commit()
        kept = int(conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='search'").fetchone()[0])
        total = int(conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])
        # v6.2.0：去抖缓存同样过期，避免与裁剪后的库状态脱节
        try:
            with self._search_dedup_lock:
                self._search_dedup.clear()
        except AttributeError:
            pass
        return {"deleted": deleted, "kept_search_rows": kept,
                "total_rows": total, "cutoff_days": keep_days}


    def get_search_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        """获取搜索历史（v5.2.0 新增，v5.7.0 P2 修复）

        Args:
            limit: 返回条数

        Returns:
            搜索历史列表 [{query, count, last_used}]

        v5.7.0 P2：此前 SQL 引用 audit_log 不存在的 query 列，恒被
        OperationalError 吞掉返回空列表；现改为按 memory_id（即查询词）聚合。
        """
        conn = self._get_conn()
        try:
            rows = conn.execute("""
                SELECT memory_id, MAX(timestamp) as last_used, COUNT(*) as cnt
                FROM audit_log
                WHERE action = 'search'
                GROUP BY memory_id
                ORDER BY last_used DESC
                LIMIT ?
            """, (limit,)).fetchall()
            return [
                {"query": row["memory_id"], "count": row["cnt"], "last_used": row["last_used"]}
                for row in rows if row["memory_id"]
            ]
        except sqlite3.OperationalError:
            return []


    def batch_get_memories(self, memory_ids: List[str],
                           actor: str = "", session_id: str = "") -> List[MemoryEntry]:
        """批量获取记忆（v5.5.6 新增）

        单次 SQL 查询获取多条记忆，避免 N+1 查询。
        自动排除回收站和过期记忆。

        Args:
            memory_ids: 记忆 ID 列表
            actor: 操作者（审计用）
            session_id: 会话 ID

        Returns:
            按输入 ID 顺序排列的记忆列表（不存在的 ID 跳过）
        """
        if not memory_ids:
            return []
        # 去重并限制数量，防止 SQL 注入和性能问题
        unique_ids = []
        seen = set()
        for mid in memory_ids:
            if isinstance(mid, str) and mid and mid not in seen:
                seen.add(mid)
                unique_ids.append(mid)
        if not unique_ids:
            return []
        if len(unique_ids) > 10000:
            unique_ids = unique_ids[:10000]

        conn = self._get_conn()
        placeholders = ",".join(["?"] * len(unique_ids))
        rows = conn.execute(
            f"SELECT * FROM memories WHERE id IN ({placeholders}) AND category != 'trash'",
            unique_ids
        ).fetchall()

        # 按输入顺序排列
        id_to_row = {row["id"]: row for row in rows}
        now = time.time()
        result = []
        for mid in unique_ids:
            row = id_to_row.get(mid)
            if not row:
                continue
            entry = self._row_to_entry(row)
            # v5.5.2 兼容：过期记忆自动移入回收站
            if entry.expires_at and entry.expires_at > 0 and entry.expires_at <= now:
                try:
                    conn.execute(
                        "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ? AND category != 'trash'",
                        (now, mid)
                    )
                    conn.commit()
                except Exception as _exp_err:
                    logger.warning("记忆 %s 自动过期移入回收站失败: %s",
                                   mid, _exp_err)
                continue
            self._update_access(entry, actor, session_id)
            result.append(entry)
        return result


    def timeline_view(self, category: Optional[str] = None,
                      layer: Optional[MemoryLayer] = None,
                      limit: int = 500) -> Dict[str, List[MemoryEntry]]:
        """记忆时间线视图（v5.5.6 新增）

        按创建时间分组为：今天、昨天、本周、本月、更早。

        Args:
            category: 限定分类
            layer: 限定层级
            limit: 最大返回条数

        Returns:
            {"today": [...], "yesterday": [...], "this_week": [...], "this_month": [...], "earlier": [...]}
        """
        # v6.7.3 补清：now 死变量删除后残留的死 import（pyflakes F401）
        from datetime import datetime
        now_dt = datetime.now()
        today_start = datetime(now_dt.year, now_dt.month, now_dt.day).timestamp()
        yesterday_start = today_start - 86400
        # 本周一零点
        week_start = today_start - (now_dt.weekday() * 86400)
        # 本月1号零点
        month_start = datetime(now_dt.year, now_dt.month, 1).timestamp()

        entries = self.list_memories(
            category=category, layer=layer, limit=limit,
            sort_by="created_at", sort_order="desc"
        )

        result = {"today": [], "yesterday": [], "this_week": [], "this_month": [], "earlier": []}
        for e in entries:
            ts = e.created_at
            if ts >= today_start:
                result["today"].append(e)
            elif ts >= yesterday_start:
                result["yesterday"].append(e)
            elif ts >= week_start:
                result["this_week"].append(e)
            elif ts >= month_start:
                result["this_month"].append(e)
            else:
                result["earlier"].append(e)
        return result


    def search_suggestions(self, prefix: str, limit: int = 10,
                           category: Optional[str] = None) -> Dict[str, List[str]]:
        """搜索建议（v5.5.6 新增）

        基于已有标签和分类，返回与前缀匹配的自动补全建议。

        Args:
            prefix: 输入前缀（大小写不敏感）
            limit: 每类返回数量上限
            category: 限定分类范围

        Returns:
            {"tags": [...], "categories": [...]}
        """
        if not prefix or not isinstance(prefix, str):
            return {"tags": [], "categories": []}
        prefix_lower = prefix.lower().strip()
        if not prefix_lower:
            return {"tags": [], "categories": []}

        conn = self._get_conn()
        query = "SELECT tags, category FROM memories WHERE category != 'trash'"
        params = []
        if category:
            query += " AND category = ?"
            params.append(category)
        rows = conn.execute(query, params).fetchall()

        tag_set = set()
        cat_set = set()
        for row in rows:
            cat = row["category"]
            if cat and cat.lower().startswith(prefix_lower):
                cat_set.add(cat)
            raw_tags = row["tags"]
            if raw_tags:
                try:
                    tags = json.loads(raw_tags) if isinstance(raw_tags, str) else raw_tags
                    for t in tags:
                        if isinstance(t, str) and t.lower().startswith(prefix_lower):
                            tag_set.add(t)
                except (json.JSONDecodeError, TypeError):
                    pass

        return {
            "tags": sorted(tag_set)[:limit],
            "categories": sorted(cat_set)[:limit],
        }


    def check_duplicates(self, content: str,
                         similarity_threshold: float = 0.85,
                         category: Optional[str] = None,
                         limit: int = 5) -> List[Dict[str, Any]]:
        """添加前检测近重复记忆（v5.5.6 新增）

        使用 Jaccard 词重叠 + SequenceMatcher 综合判断，
        返回与给定内容高度相似的已有记忆。

        Args:
            content: 待检测内容
            similarity_threshold: 相似度阈值（0-1），默认 0.85
            category: 限定分类范围
            limit: 最大返回数量

        Returns:
            [{"entry": MemoryEntry, "similarity": float, "match_type": str}, ...]
        """
        if not content or not isinstance(content, str) or not content.strip():
            return []

        # v5.5.6 fix: 与 add() 一致，先消毒再比较（否则 <b>bold</b> 无法匹配存储的 bold text）
        content = self._strip_control(content)
        content = _sanitize_html(content, max_len=MAX_CONTENT_LEN)

        from difflib import SequenceMatcher
        import re

        conn = self._get_conn()
        # v5.6.6 P2：纳入加密条目，比较前在内存解密（明文不写盘）
        query = "SELECT * FROM memories WHERE category != 'trash'"
        params = []
        if category:
            query += " AND category = ?"
            params.append(category)
        rows = conn.execute(query, params).fetchall()

        content_lower = content.lower().strip()
        content_words = set(re.findall(r'\w+', content_lower))

        results = []
        for row in rows:
            entry = self._row_to_entry(row)
            # v5.6.6 P2：加密条目在内存解密后再比较
            entry_content = self._plaintext_for_index(entry).lower().strip()
            if not entry_content:
                continue

            # 完全相同
            if entry_content == content_lower:
                results.append({"entry": entry, "similarity": 1.0, "match_type": "exact"})
                continue

            # Jaccard 词重叠
            entry_words = set(re.findall(r'\w+', entry_content))
            if content_words and entry_words:
                jaccard = len(content_words & entry_words) / len(content_words | entry_words)
            else:
                jaccard = 0.0

            # SequenceMatcher
            seq_ratio = SequenceMatcher(None, content_lower, entry_content).ratio()

            # 综合相似度（加权平均）
            similarity = max(jaccard * 0.6 + seq_ratio * 0.4, seq_ratio * 0.8)

            if similarity >= similarity_threshold:
                match_type = "high" if similarity >= 0.95 else "partial"
                results.append({"entry": entry, "similarity": round(similarity, 4), "match_type": match_type})

        results.sort(key=lambda x: x["similarity"], reverse=True)
        return results[:limit]


    @_with_rollback
    def add_tags_to_ids(self, memory_ids: List[str], tags: List[str],
                        actor: str = "", session_id: str = "") -> int:
        """按 ID 列表批量添加标签（v5.5.6 新增）

        Args:
            memory_ids: 记忆 ID 列表
            tags: 要添加的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            实际更新的记忆条数
        """
        if not memory_ids or not tags:
            return 0
        # v5.5.7 fix: 使用 _sanitize_tags 做 XSS 消毒，与 batch_add_tags 对齐
        clean_tags = self._sanitize_tags(tags)
        if not clean_tags:
            return 0

        conn = self._get_conn()
        now = time.time()
        updated = 0
        for mid in memory_ids:
            if not isinstance(mid, str) or not mid:
                continue
            row = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ? AND category != 'trash'", (mid,)
            ).fetchone()
            if not row:
                continue
            existing = self._safe_json_loads(row["tags"], [])
            merged = list(existing)
            # v5.5.6 fix: 大小写不敏感去重，与 remove_tags_from_ids / rename_tag 一致
            existing_lower = {t.lower() for t in merged if isinstance(t, str)}
            for t in clean_tags:
                if t.lower() not in existing_lower:
                    merged.append(t)
                    existing_lower.add(t.lower())
            if len(merged) != len(existing):
                new_tags_json = json.dumps(merged, ensure_ascii=False)
                # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", row[3] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                conn.execute(
                    "UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                    (new_tags_json, now, mid)
                )
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", new_tags_json)
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                updated += 1
        # v6.5.7：写路径缓存失效（此前漏 invalidate——DB 已更新但
        # get_memory 读到进程内旧缓存，「写了没生效」假象，tag 批量
        # 操作 19 项测试随之暴露）
        for _mid in memory_ids:
            if isinstance(_mid, str) and _mid:
                self._memory_cache.invalidate(_mid)
        conn.commit()
        return updated


    @_with_rollback
    def remove_tags_from_ids(self, memory_ids: List[str], tags: List[str],
                             actor: str = "", session_id: str = "") -> int:
        """按 ID 列表批量移除标签（v5.5.6 新增）

        Args:
            memory_ids: 记忆 ID 列表
            tags: 要移除的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            实际更新的记忆条数
        """
        if not memory_ids or not tags:
            return 0
        remove_lower = {t.lower() for t in tags if isinstance(t, str)}
        if not remove_lower:
            return 0

        conn = self._get_conn()
        now = time.time()
        updated = 0
        for mid in memory_ids:
            if not isinstance(mid, str) or not mid:
                continue
            row = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ? AND category != 'trash'", (mid,)
            ).fetchone()
            if not row:
                continue
            existing = self._safe_json_loads(row["tags"], [])
            filtered = [t for t in existing if isinstance(t, str) and t.lower() not in remove_lower]
            if len(filtered) != len(existing):
                new_tags_json = json.dumps(filtered, ensure_ascii=False)
                # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", row[3] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                conn.execute(
                    "UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                    (new_tags_json, now, mid)
                )
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", new_tags_json)
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                updated += 1
        for _mid in memory_ids:
            if isinstance(_mid, str) and _mid:
                self._memory_cache.invalidate(_mid)  # v6.5.7 缓存失效
        conn.commit()
        return updated


    def highlight_text(self, text: str, query: str,
                       before_tag: str = "<mark>",
                       after_tag: str = "</mark>") -> str:
        """高亮搜索关键词（v5.2.0 新增，v5.5.2 增强多关键词+中文支持）

        Args:
            text: 原始文本
            query: 搜索关键词（支持空格分隔的多关键词）
            before_tag: 高亮起始标签
            after_tag: 高亮结束标签

        Returns:
            带高亮标记的文本
        """
        if not query or not text:
            return text

        import re

        # 提取所有关键词：按空白分割，同时保留原始完整查询
        keywords = []
        for kw in re.split(r'\s+', query.strip()):
            kw = kw.strip()
            if kw and kw not in keywords:
                keywords.append(kw)
        # 完整查询也作为一个关键词（如果不在列表中）
        full_query = query.strip()
        if full_query and full_query not in keywords:
            keywords.insert(0, full_query)

        if not keywords:
            return text

        # 按长度降序排列，避免短关键词先替换破坏长关键词
        keywords.sort(key=len, reverse=True)

        result = text
        # 占位符策略：先用唯一占位符替换匹配项，最后统一替换为高亮标签，
        # 避免短关键词匹配到已插入的标签内部（如 <mark> 中的 "mark"）
        placeholder_map = {}  # placeholder -> original matched text
        for i, kw in enumerate(keywords):
            if not kw:
                continue
            pattern = re.compile(re.escape(kw), re.IGNORECASE)
            placeholder_prefix = f"\x00MFHL{i}_"

            def _make_replacer(prefix, pi_counter):
                def replacer(m):
                    matched = m.group()
                    ph = f"{prefix}{pi_counter[0]}\x00"
                    placeholder_map[ph] = matched
                    pi_counter[0] += 1
                    return ph
                return replacer

            result = pattern.sub(_make_replacer(placeholder_prefix, [0]), result)

        # 第二阶段：将占位符替换为带高亮标签的原文（保留原始大小写）
        for ph, matched_text in placeholder_map.items():
            result = result.replace(ph, before_tag + matched_text + after_tag)

        return result


    def set_ttl(self, memory_id: str, ttl_seconds: float,
                actor: str = "", session_id: str = "") -> bool:
        """为记忆设置 TTL（存活时间）

        v5.5.2 新增。

        Args:
            memory_id: 记忆 ID
            ttl_seconds: 存活秒数；<= 0 表示取消过期（永不过期）
            actor: 操作者
            session_id: 会话 ID

        Returns:
            是否成功
        """
        # v5.4.0 安全加固
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]
        conn = self._get_conn()
        now = time.time()
        expires_at = (now + ttl_seconds) if ttl_seconds and ttl_seconds > 0 else 0.0
        # v5.5.5 fix: 获取 privacy 用于审计日志
        priv_row = conn.execute(
            "SELECT privacy FROM memories WHERE id = ? AND category != 'trash'",
            (memory_id,)
        ).fetchone()
        privacy_val = priv_row[0] if priv_row and priv_row[0] else ""
        cursor = conn.execute(
            "UPDATE memories SET expires_at = ?, updated_at = ? WHERE id = ? AND category != 'trash'",
            (expires_at, now, memory_id)
        )
        # v6.5.7：写路径缓存失效
        self._memory_cache.invalidate(memory_id)
        conn.commit()
        if cursor.rowcount > 0:
            self._add_audit("update", memory_id, actor, session_id, privacy_val,
                             details={"ttl_seconds": ttl_seconds, "expires_at": expires_at})
            return True
        return False


    def list_expired(self, limit: int = 1000) -> List[MemoryEntry]:
        """列出所有已过期但尚未清理的记忆

        v5.5.2 新增。

        Args:
            limit: 最大返回条数

        Returns:
            已过期记忆列表
        """
        conn = self._get_conn()
        now = time.time()
        rows = conn.execute(
            "SELECT * FROM memories WHERE expires_at > 0 AND expires_at <= ? AND category != 'trash' ORDER BY expires_at ASC LIMIT ?",
            (now, limit)
        ).fetchall()
        return [self._row_to_entry(row) for row in rows]


    def purge_expired(self, actor: str = "", session_id: str = "") -> int:
        """清理所有已过期记忆（移入回收站）

        v5.5.2 新增。

        Args:
            actor: 操作者
            session_id: 会话 ID

        Returns:
            清理的记忆条数
        """
        # v5.4.0 安全加固
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]
        conn = self._get_conn()
        now = time.time()
        expired_rows = conn.execute(
            "SELECT id, privacy FROM memories WHERE expires_at > 0 AND expires_at <= ? AND category != 'trash'",
            (now,)
        ).fetchall()
        if not expired_rows:
            return 0
        count = 0
        for row in expired_rows:
            conn.execute(
                "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                (now, row["id"])
            )
            self._add_audit("forget", row["id"], actor, session_id,
                             row["privacy"] if row["privacy"] else "",
                             details={"reason": "ttl_purge", "expires_at": now})
            count += 1
        # v6.5.7：写路径缓存失效
        # v6.5.7：写路径缓存失效（批量清理，直接 clear）
        self._memory_cache.clear()
        conn.commit()
        return count


    def batch_delete_by_category(self, category: str,
                                  actor: str = "", session_id: str = "",
                                  permanent: bool = False) -> int:
        """按分类批量删除记忆（移入回收站或永久删除）

        v5.5.2 新增。

        Args:
            category: 要删除的分类名称
            actor: 操作者
            session_id: 会话 ID
            permanent: True=永久删除，False=移入回收站

        Returns:
            删除的记忆条数
        """
        if not category:
            return 0
        # v5.4.0 安全加固
        category = self._strip_control(category)[:64]
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]
        conn = self._get_conn()
        now = time.time()
        rows = conn.execute(
            "SELECT id, privacy FROM memories WHERE category = ?",
            (category,)
        ).fetchall()
        if not rows:
            return 0
        count = 0
        for row in rows:
            if permanent:
                self._delete_memory_cascade(conn, row["id"])
            else:
                conn.execute(
                    "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                    (now, row["id"])
                )
            self._add_audit("delete", row["id"], actor, session_id,
                             row["privacy"] if row["privacy"] else "",
                             details={"reason": "batch_by_category", "category": category, "permanent": permanent})
            count += 1
        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return count


    def batch_delete_by_tag(self, tag: str,
                             actor: str = "", session_id: str = "",
                             permanent: bool = False) -> int:
        """按标签批量删除记忆（移入回收站或永久删除）

        v5.5.2 新增。

        Args:
            tag: 要删除的标签
            actor: 操作者
            session_id: 会话 ID
            permanent: True=永久删除，False=移入回收站

        Returns:
            删除的记忆条数
        """
        if not tag:
            return 0
        # v5.4.0 安全加固
        tag = self._strip_control(tag)[:64]
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]
        conn = self._get_conn()
        now = time.time()
        rows = conn.execute(
            "SELECT id, privacy, tags FROM memories WHERE tags LIKE ? AND category != 'trash'",
            (f'%"{_escape_like(tag)}"%',)
        ).fetchall()
        if not rows:
            return 0
        count = 0
        for row in rows:
            try:
                existing_tags = json.loads(row["tags"]) if isinstance(row["tags"], str) else row["tags"]
                if tag not in (existing_tags or []):
                    continue
            except (json.JSONDecodeError, TypeError):
                continue
            if permanent:
                self._delete_memory_cascade(conn, row["id"])
            else:
                conn.execute(
                    "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                    (now, row["id"])
                )
            self._add_audit("delete", row["id"], actor, session_id,
                             row["privacy"] if row["privacy"] else "",
                             details={"reason": "batch_by_tag", "tag": tag, "permanent": permanent})
            count += 1
        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return count


    def get_ids_by_tag(self, tag: str) -> List[str]:
        """获取包含指定标签的记忆 ID 列表（SQL 级过滤，避免全表加载）

        v5.5.4 新增：供 mindforge 层清理索引用，替代 list_memories 全表加载方案。

        Args:
            tag: 标签名

        Returns:
            匹配的记忆 ID 列表
        """
        if not tag:
            return []
        tag = self._strip_control(tag)[:64]
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, tags FROM memories WHERE tags LIKE ? AND category != 'trash'",
            (f'%"{_escape_like(tag)}"%',)
        ).fetchall()
        result = []
        for row in rows:
            try:
                existing_tags = json.loads(row["tags"]) if isinstance(row["tags"], str) else row["tags"]
                if tag in (existing_tags or []):
                    result.append(row["id"])
            except (json.JSONDecodeError, TypeError):
                continue
        return result


    def merge_memories(self, source_id: str, target_id: str,
                       actor: str = "", session_id: str = "") -> Optional[MemoryEntry]:
        """合并两条记忆

        v5.5.4 新增。

        合并规则：
        - 内容：按行去重合并（target 在前，source 在后）
        - 标签：取并集
        - 重要性：取较高值
        - 层级：取较深层级（数值更大）
        - 访问次数：相加
        - 元数据：合并（target 优先，source 补充不存在的 key）
        - source 记忆移入回收站（软删除）

        Args:
            source_id: 源记忆 ID（将被移入回收站）
            target_id: 目标记忆 ID（保留并吸收内容）
            actor: 操作者
            session_id: 会话 ID

        Returns:
            合并后的目标记忆条目，失败返回 None
        """
        if not source_id or not target_id or source_id == target_id:
            return None
        # v5.4.0 安全加固
        source_id = self._strip_control(source_id)[:64]
        target_id = self._strip_control(target_id)[:64]
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]

        conn = self._get_conn()
        now = time.time()

        # v5.6.3: 合并要相加访问计数，先把这两条的挂账落库
        self._flush_access(source_id)
        self._flush_access(target_id)

        source_row = conn.execute(
            "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
            (source_id,)
        ).fetchone()
        target_row = conn.execute(
            "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
            (target_id,)
        ).fetchone()
        if not source_row or not target_row:
            return None

        source = self._row_to_entry(source_row)
        target = self._row_to_entry(target_row)

        # v5.6.3: 合并改变 source/target，读缓存与访问挂账均失效
        self._memory_cache.invalidate(source_id)
        self._memory_cache.invalidate(target_id)

        # 内容按行去重合并
        target_lines = target.content.splitlines() if target.content else []
        source_lines = source.content.splitlines() if source.content else []
        seen = set(target_lines)
        merged_lines = list(target_lines)
        for line in source_lines:
            if line and line not in seen:
                merged_lines.append(line)
                seen.add(line)
        merged_content = "\n".join(merged_lines)

        # 标签取并集
        target_tags = set(target.tags or [])
        source_tags = set(source.tags or [])
        merged_tags = list(target_tags | source_tags)

        # 重要性取高
        # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入枚举类不一致
        source_imp = self._downgrade_enum(source.importance, Importance, Importance.MEDIUM)
        target_imp = self._downgrade_enum(target.importance, Importance, Importance.MEDIUM)
        merged_importance = target_imp if target_imp.to_int() >= source_imp.to_int() else source_imp
        merged_importance_val = merged_importance.value

        # 层级取深（数值更大的层级更深）
        # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入枚举类不一致
        source_layer = self._downgrade_enum(source.layer, MemoryLayer, MemoryLayer.SHORT_TERM)
        target_layer = self._downgrade_enum(target.layer, MemoryLayer, MemoryLayer.SHORT_TERM)
        merged_layer = target_layer if target_layer.to_int() >= source_layer.to_int() else source_layer

        # 访问次数相加
        merged_access_count = source.access_count + target.access_count

        # 元数据合并（target 优先）
        merged_metadata = dict(source.metadata or {})
        merged_metadata.update(target.metadata or {})

        # 平均 strength 和 forgetting_score
        merged_strength = (source.strength + target.strength) / 2
        merged_forgetting = (source.forgetting_score + target.forgetting_score) / 2
        merged_privacy = (target.privacy if target.privacy.to_int() >= source.privacy.to_int()
                          else source.privacy)

        # 更新目标记忆
        # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
        target_old_fts = None
        if not self.encrypted:
            target_old_fts = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                (target_id,)
            ).fetchone()
            if target_old_fts:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                        "VALUES('delete', ?, ?, ?, ?)",
                        (target_old_fts[0], target_old_fts[1] or "", target_old_fts[2] or "", target_old_fts[3] or "[]")
                    )
                except Exception:
                    logger.warning("FTS operation failed", exc_info=True)
        merged_tags_json = json.dumps(merged_tags, ensure_ascii=False)
        conn.execute(
            """UPDATE memories SET
                   content = ?, tags = ?, importance = ?, layer = ?, privacy = ?,
                   access_count = ?, metadata = ?, strength = ?,
                   forgetting_score = ?, updated_at = ?
               WHERE id = ?""",
            (
                merged_content,
                merged_tags_json,
                merged_importance_val,
                merged_layer.value,
                merged_privacy.value,
                merged_access_count,
                json.dumps(merged_metadata, ensure_ascii=False),
                merged_strength,
                merged_forgetting,
                now,
                target_id,
            )
        )
        if target_old_fts is not None:
            try:
                conn.execute(
                    "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                    (target_old_fts[0], merged_content or "", target_old_fts[2] or "", merged_tags_json)
                )
            except Exception:
                logger.warning("FTS operation failed", exc_info=True)

        # 源记忆移入回收站
        # v5.5.6 fix: 源记忆 category 变化也需要同步 FTS
        source_old_fts = None
        if not self.encrypted:
            source_old_fts = conn.execute(
                "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                (source_id,)
            ).fetchone()
            if source_old_fts:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                        "VALUES('delete', ?, ?, ?, ?)",
                        (source_old_fts[0], source_old_fts[1] or "", source_old_fts[2] or "", source_old_fts[3] or "[]")
                    )
                except Exception:
                    logger.warning("FTS operation failed", exc_info=True)
        conn.execute(
            "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
            (now, source_id)
        )
        if source_old_fts is not None:
            try:
                conn.execute(
                    "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                    (source_old_fts[0], source_old_fts[1] or "", "trash", source_old_fts[3] or "[]")
                )
            except Exception:
                logger.warning("FTS operation failed", exc_info=True)

        # 审计日志
        self._add_audit("update", target_id, actor, session_id, merged_privacy.value,
                         details={"action": "merge_from", "source_id": source_id})
        self._add_audit("delete", source_id, actor, session_id, source.privacy.value,
                         details={"reason": "merge_into", "target_id": target_id})

        conn.commit()

        # 返回更新后的目标记忆
        updated_row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (target_id,)
        ).fetchone()
        return self._row_to_entry(updated_row) if updated_row else None


    def memory_decay_weights(self, memory_id: str) -> Dict[str, float]:
        """计算单条记忆的综合权重（v5.5.5 新增）

        用于检索排序和自动分层，包含近期度、重要度、访问频率、强度四个维度。

        权重公式：
        - recency_weight = exp(-(now - last_accessed_at) / (7*86400))  # 7天半衰期
        - importance_weight = importance.to_int() / 3.0  # 0~1
        - access_weight = min(1.0, log(access_count + 1) / log(10))  # 访问次数对数缩放
        - strength_weight = min(1.0, max(0.0, strength))
        - final_score = 0.3*recency + 0.3*importance + 0.2*access + 0.2*strength

        Args:
            memory_id: 记忆 ID

        Returns:
            包含各权重分量和 final_score 的字典
        """
        from mindforge.core.types import Importance

        # v5.6.3: 权重读取 access_count/last_accessed_at 前刷该条挂账
        self._flush_access(memory_id)
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,)
        ).fetchone()
        if not row:
            return {
                "recency_weight": 0.0,
                "importance_weight": 0.0,
                "access_weight": 0.0,
                "strength_weight": 0.0,
                "final_score": 0.0,
            }

        entry = self._row_to_entry(row)
        now = time.time()

        # 1. 近期度权重（7天半衰期的指数衰减）
        time_since_access = now - entry.last_accessed_at if entry.last_accessed_at > 0 else now
        recency_weight = math.exp(-time_since_access / (7 * 86400))

        # 2. 重要度权重（0~1 归一化）
        # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入
        imp = self._downgrade_enum(entry.importance, Importance, Importance.MEDIUM)
        importance_weight = imp.to_int() / 3.0

        # 3. 访问次数权重（对数缩放，防止高访问次数过度主导）
        access_weight = min(1.0, math.log(entry.access_count + 1) / math.log(10))

        # 4. 强度权重（直接使用，钳位到 0~1）
        strength_weight = min(1.0, max(0.0, entry.strength))

        # 5. 综合得分
        final_score = (
            0.3 * recency_weight
            + 0.3 * importance_weight
            + 0.2 * access_weight
            + 0.2 * strength_weight
        )

        return {
            "recency_weight": round(recency_weight, 4),
            "importance_weight": round(importance_weight, 4),
            "access_weight": round(access_weight, 4),
            "strength_weight": round(strength_weight, 4),
            "final_score": round(final_score, 4),
        }


    def auto_layer_consolidate(self, dry_run: bool = False) -> Dict[str, Any]:
        """自动记忆分层整合（v5.5.5 核心功能）

        遍历所有非 trash 记忆，根据综合权重（memory_decay_weights）自动调整记忆层级。

        升级规则（从低层到高层）：
        - SHORT_TERM → LONG_TERM: final_score >= 0.6 且 access_count >= 3
        - LONG_TERM → PERMANENT: final_score >= 0.8 且 access_count >= 10 且 consolidation_count >= 2

        降级规则（从高层到低层）：
        - PERMANENT → LONG_TERM: final_score < 0.4 且 30天未访问
        - LONG_TERM → SHORT_TERM: final_score < 0.2 且 14天未访问

        低优先级标记：
        - SHORT_TERM 且 final_score < 0.1 且 7天未访问 → metadata._low_priority = true

        Args:
            dry_run: 是否仅模拟不实际修改（True 时只返回统计结果）

        Returns:
            统计字典，包含：
            - promoted: 升级的记忆数量
            - demoted: 降级的记忆数量
            - low_priority: 标记为低优先级的记忆数量
            - dry_run: 是否为试运行
            - details: 详细变更列表 [{id, action, from_layer, to_layer, final_score, reason}]
        """
        from mindforge.core.types import MemoryLayer

        # v5.6.3: 自动分层依赖 decay 权重（含访问统计），先刷全部挂账
        self._flush_all_access()
        conn = self._get_conn()
        now = time.time()

        rows = conn.execute(
            "SELECT * FROM memories WHERE category != 'trash'"
        ).fetchall()

        promoted = 0
        demoted = 0
        low_priority_count = 0
        details = []

        for row in rows:
            entry = self._row_to_entry(row)
            weights = self.memory_decay_weights(entry.id)
            final_score = weights["final_score"]
            time_since_access = now - entry.last_accessed_at if entry.last_accessed_at > 0 else float('inf')

            # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入
            layer = self._downgrade_enum(entry.layer, MemoryLayer, MemoryLayer.SHORT_TERM)
            new_layer = layer
            action = None
            reason = ""

            # === 升级检查 ===
            if layer == MemoryLayer.SHORT_TERM:
                if final_score >= 0.6 and entry.access_count >= 3:
                    new_layer = MemoryLayer.LONG_TERM
                    action = "promote"
                    reason = (f"SHORT_TERM→LONG_TERM: score={final_score}>=0.6, "
                              f"access_count={entry.access_count}>=3")
                    promoted += 1
                # 低优先级标记（仅 SHORT_TERM 层）
                elif final_score < 0.1 and time_since_access > 7 * 86400:
                    action = "low_priority"
                    reason = (f"SHORT_TERM low_priority: score={final_score}<0.1, "
                              f"idle_days={time_since_access / 86400:.1f}>7")
                    low_priority_count += 1

            elif layer == MemoryLayer.LONG_TERM:
                if final_score >= 0.8 and entry.access_count >= 10 and entry.consolidation_count >= 2:
                    new_layer = MemoryLayer.PERMANENT
                    action = "promote"
                    reason = (f"LONG_TERM→PERMANENT: score={final_score}>=0.8, "
                              f"access_count={entry.access_count}>=10, "
                              f"consolidation={entry.consolidation_count}>=2")
                    promoted += 1
                elif final_score < 0.2 and time_since_access > 14 * 86400:
                    new_layer = MemoryLayer.SHORT_TERM
                    action = "demote"
                    reason = (f"LONG_TERM→SHORT_TERM: score={final_score}<0.2, "
                              f"idle_days={time_since_access / 86400:.1f}>14")
                    demoted += 1

            elif layer == MemoryLayer.PERMANENT:
                if final_score < 0.4 and time_since_access > 30 * 86400:
                    new_layer = MemoryLayer.LONG_TERM
                    action = "demote"
                    reason = (f"PERMANENT→LONG_TERM: score={final_score}<0.4, "
                              f"idle_days={time_since_access / 86400:.1f}>30")
                    demoted += 1

            if action:
                details.append({
                    "id": entry.id,
                    "action": action,
                    "from_layer": layer.value,
                    "to_layer": new_layer.value,
                    "final_score": final_score,
                    "reason": reason,
                })

                if not dry_run:
                    if action in ("promote", "demote"):
                        conn.execute(
                            """UPDATE memories SET
                                   layer = ?,
                                   consolidation_count = consolidation_count + 1,
                                   updated_at = ?
                               WHERE id = ?""",
                            (new_layer.value, now, entry.id)
                        )
                        priv_val = entry.privacy.value if hasattr(entry.privacy, 'value') else str(entry.privacy)
                        self._add_audit(
                            "consolidate", entry.id, "system", "", priv_val,
                            details={
                                "action": action,
                                "from_layer": layer.value,
                                "to_layer": new_layer.value,
                                "score": final_score,
                            }
                        )
                    elif action == "low_priority":
                        metadata = dict(entry.metadata or {})
                        metadata["_low_priority"] = True
                        conn.execute(
                            "UPDATE memories SET metadata = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(metadata, ensure_ascii=False), now, entry.id)
                        )

        if not dry_run:
            # v6.5.7：写路径缓存失效
            self._memory_cache.clear()
            conn.commit()

        return {
            "promoted": promoted,
            "demoted": demoted,
            "low_priority": low_priority_count,
            "dry_run": dry_run,
            "details": details,
        }


    def layered_retrieval(self, query: str, limit: int = 20,
                          min_score: float = 0.1) -> List[MemoryEntry]:
        """分层检索（v5.5.5 新检索入口）

        按记忆层级优先级检索：PERMANENT（高）→ LONG_TERM（中）→ SHORT_TERM（低），
        每层按比例分配检索名额，使用 fuzzy_search 作为基础匹配，
        过滤低权重记忆后按综合权重排序返回。

        分层配额：
        - PERMANENT: limit * 0.3（高优先级）
        - LONG_TERM: limit * 0.5（中优先级）
        - SHORT_TERM: limit * 0.2（低优先级）

        Args:
            query: 搜索关键词
            limit: 返回结果总数上限
            min_score: 最低综合权重阈值（final_score 低于此值的记忆被过滤）

        Returns:
            按 final_score 降序排列的记忆条目列表，最多 limit 条
        """
        from mindforge.core.types import MemoryLayer

        # 各层检索配置：(层级, 配额比例)
        layer_config = [
            (MemoryLayer.PERMANENT, 0.3),
            (MemoryLayer.LONG_TERM, 0.5),
            (MemoryLayer.SHORT_TERM, 0.2),
        ]

        collected = []  # List of (entry, final_score)
        seen_ids = set()

        for layer, ratio in layer_config:
            layer_quota = max(1, int(limit * ratio))
            # 多取一些，供 min_score 过滤后仍能凑够配额
            search_results = self.fuzzy_search(query, layer=layer, limit=layer_quota * 3)

            layer_count = 0
            for result in search_results:
                entry = result["entry"]
                if entry.id in seen_ids:
                    continue

                weights = self.memory_decay_weights(entry.id)
                final_score = weights["final_score"]

                if final_score >= min_score:
                    collected.append((entry, final_score))
                    seen_ids.add(entry.id)
                    layer_count += 1

                if layer_count >= layer_quota:
                    break

        # 按 final_score 降序排列，取前 limit 条
        collected.sort(key=lambda x: x[1], reverse=True)
        return [entry for entry, _ in collected[:limit]]


    def get_memory_layers_stats(self) -> Dict[str, Any]:
        """获取各层记忆统计（v5.5.5 新增）

        统计每层的数量、平均重要度、平均访问次数、平均遗忘分数。

        Returns:
            以层级 value 为 key 的统计字典，每层包含：
            - count: 记忆数量
            - avg_importance: 平均重要度（0~3 数值）
            - avg_access_count: 平均访问次数
            - avg_forgetting_score: 平均遗忘分数
        """
        from mindforge.core.types import MemoryLayer

        conn = self._get_conn()

        rows = conn.execute("""
            SELECT layer,
                   COUNT(*) as count,
                   AVG(CASE importance
                       WHEN 'LOW' THEN 0
                       WHEN 'MEDIUM' THEN 1
                       WHEN 'HIGH' THEN 2
                       WHEN 'CRITICAL' THEN 3
                       ELSE 1 END) as avg_importance,
                   AVG(access_count) as avg_access_count,
                   AVG(forgetting_score) as avg_forgetting_score
            FROM memories
            WHERE category != 'trash'
            GROUP BY layer
        """).fetchall()

        stats: Dict[str, Any] = {}
        for row in rows:
            layer_val = row["layer"]
            try:
                layer = MemoryLayer(layer_val)
            except ValueError:
                continue
            stats[layer.value] = {
                "count": row["count"],
                "avg_importance": round(row["avg_importance"] or 0.0, 4),
                "avg_access_count": round(row["avg_access_count"] or 0.0, 4),
                "avg_forgetting_score": round(row["avg_forgetting_score"] or 0.0, 4),
            }

        # 确保所有层都有记录（即使数量为 0）
        for layer in MemoryLayer:
            if layer.value not in stats:
                stats[layer.value] = {
                    "count": 0,
                    "avg_importance": 0.0,
                    "avg_access_count": 0.0,
                    "avg_forgetting_score": 0.0,
                }

        return stats


    def most_accessed(self, limit: int = 10,
                      category: Optional[str] = None,
                      layer: Optional[MemoryLayer] = None) -> List[MemoryEntry]:
        """按访问次数降序返回最常访问的记忆

        v5.5.4 新增。

        Args:
            limit: 返回数量上限
            category: 按分类筛选（可选）
            layer: 按层级筛选（可选）

        Returns:
            记忆条目列表，按 access_count 降序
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

        # v5.6.3: 排序前刷挂账，保证访问计数排序正确
        self._flush_all_access()
        query += " ORDER BY access_count DESC, last_accessed_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))

        rows = conn.execute(query, params).fetchall()
        return [self._row_to_entry(row) for row in rows]


    def recently_accessed(self, limit: int = 10,
                          category: Optional[str] = None,
                          layer: Optional[MemoryLayer] = None) -> List[MemoryEntry]:
        """按最近访问时间降序返回最近访问的记忆

        v5.5.4 新增。

        Args:
            limit: 返回数量上限
            category: 按分类筛选（可选）
            layer: 按层级筛选（可选）

        Returns:
            记忆条目列表，按 last_accessed_at 降序
        """
        conn = self._get_conn()
        query = "SELECT * FROM memories WHERE category != 'trash' AND last_accessed_at > 0"
        params = []

        if category:
            query += " AND category = ?"
            params.append(category)
        if layer:
            query += " AND layer = ?"
            params.append(layer.value)

        # v5.6.3: 排序前刷挂账，保证最近访问时间排序正确
        self._flush_all_access()
        query += " ORDER BY last_accessed_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))

        rows = conn.execute(query, params).fetchall()
        return [self._row_to_entry(row) for row in rows]


    def bulk_update_by_filter(self,
                              category: Optional[str] = None,
                              tag: Optional[str] = None,
                              updates: Optional[Dict[str, Any]] = None,
                              actor: str = "",
                              session_id: str = "") -> int:
        """按分类或标签筛选后批量更新记忆

        v5.5.4 新增。

        支持的更新字段（updates dict 的 key）：
        - new_category: 新分类
        - new_layer: 新层级 (MemoryLayer)
        - new_importance: 新重要性 (0-10)
        - new_privacy: 新隐私级别 (PrivacyLevel)
        - add_tags: 要添加的标签列表
        - remove_tags: 要移除的标签列表
        - starred: 是否星标 (bool)
        - pinned: 是否置顶 (bool)

        Args:
            category: 按分类筛选（二选一或同时使用）
            tag: 按标签筛选（二选一或同时使用）
            updates: 要更新的字段字典
            actor: 操作者
            session_id: 会话 ID

        Returns:
            更新的记忆条数
        """
        if not updates or (not category and not tag):
            return 0
        # v5.4.0 安全加固
        if category:
            category = self._strip_control(category)[:64]
        if tag:
            tag = self._strip_control(tag)[:64]
        actor = self._strip_control(actor)[:128]
        session_id = self._strip_control(session_id)[:128]

        from mindforge.core.types import MemoryLayer, PrivacyLevel, Importance

        conn = self._get_conn()
        now = time.time()

        # 先筛选匹配的记忆
        query = "SELECT * FROM memories WHERE category != 'trash'"
        params = []
        if category:
            query += " AND category = ?"
            params.append(category)
        if tag:
            query += " AND tags LIKE ?"
            params.append(f'%"{_escape_like(tag)}"%')

        rows = conn.execute(query, params).fetchall()
        if not rows:
            return 0

        count = 0
        for row in rows:
            entry = self._row_to_entry(row)

            # 如果按 tag 筛选，在 Python 端再精确验证
            if tag:
                if tag not in (entry.tags or []):
                    continue

            # 构建更新字段
            new_entry_tags = list(entry.tags or [])
            new_category = entry.category
            new_layer = entry.layer
            new_importance = entry.importance
            new_privacy = entry.privacy
            new_starred = entry.starred
            new_pinned = entry.pinned
            new_metadata = dict(entry.metadata or {})

            if "new_category" in updates and updates["new_category"]:
                new_category = self._strip_control(updates["new_category"])[:64]

            if "new_layer" in updates and updates["new_layer"] is not None:
                new_layer = updates["new_layer"]

            if "new_importance" in updates and updates["new_importance"] is not None:
                new_imp_val = updates["new_importance"]
                # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入
                coerced = self._downgrade_enum(new_imp_val, Importance, None)
                if coerced is not None:
                    new_importance = coerced
                else:
                    # 如果是数字，尝试映射到最近的级别
                    try:
                        level = int(float(new_imp_val))
                        if level <= 0:
                            new_importance = Importance.LOW
                        elif level == 1:
                            new_importance = Importance.MEDIUM
                        elif level == 2:
                            new_importance = Importance.HIGH
                        else:
                            new_importance = Importance.CRITICAL
                    except (ValueError, TypeError):
                        pass  # 保持 entry.importance 不变

            if "new_privacy" in updates and updates["new_privacy"] is not None:
                new_privacy = updates["new_privacy"]

            if "add_tags" in updates and updates["add_tags"]:
                # v5.5.6 fix: 大小写不敏感去重，与 add_tags_to_ids / batch_add_tags 一致
                existing_lower = {t.lower() for t in new_entry_tags if isinstance(t, str)}
                for t in updates["add_tags"]:
                    t_clean = self._strip_control(t)[:64]
                    if t_clean and t_clean.lower() not in existing_lower:
                        new_entry_tags.append(t_clean)
                        existing_lower.add(t_clean.lower())

            if "remove_tags" in updates and updates["remove_tags"]:
                for t in updates["remove_tags"]:
                    if t in new_entry_tags:
                        new_entry_tags.remove(t)

            if "starred" in updates and updates["starred"] is not None:
                new_starred = bool(updates["starred"])

            if "pinned" in updates and updates["pinned"] is not None:
                new_pinned = bool(updates["pinned"])

            # 执行更新
            # v5.5.5 fix: 使用 _downgrade_enum 兼容双重导入枚举类不一致
            layer_val = self._downgrade_enum(new_layer, MemoryLayer, MemoryLayer.SHORT_TERM).value
            privacy_val = self._downgrade_enum(new_privacy, PrivacyLevel, PrivacyLevel.INTERNAL).value
            imp_val = self._downgrade_enum(new_importance, Importance, Importance.MEDIUM).value
            new_tags_json = json.dumps(new_entry_tags, ensure_ascii=False)

            # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
            # 判断是否有 FTS 相关字段变更（category 或 tags）
            fts_dirty = (not self.encrypted and (
                ("new_category" in updates and updates["new_category"] and new_category != entry.category) or
                ("add_tags" in updates and updates["add_tags"]) or
                ("remove_tags" in updates and updates["remove_tags"])
            ))
            old_fts_row = None
            if fts_dirty:
                old_fts_row = conn.execute(
                    "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
                    (entry.id,)
                ).fetchone()
                if old_fts_row:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (old_fts_row[0], old_fts_row[1] or "", old_fts_row[2] or "", old_fts_row[3] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)

            conn.execute(
                """UPDATE memories SET
                       category = ?, layer = ?, importance = ?, privacy = ?,
                       tags = ?, starred = ?, pinned = ?, metadata = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    new_category,
                    layer_val,
                    imp_val,
                    privacy_val,
                    new_tags_json,
                    1 if new_starred else 0,
                    1 if new_pinned else 0,
                    json.dumps(new_metadata, ensure_ascii=False),
                    now,
                    entry.id,
                )
            )

            if old_fts_row is not None:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                        (old_fts_row[0], old_fts_row[1] or "", new_category or "", new_tags_json)
                    )
                except Exception:
                    logger.warning("FTS operation failed", exc_info=True)

            self._add_audit("update", entry.id, actor, session_id,
                             entry.privacy.value,
                             details={"action": "bulk_update", "changes": list(updates.keys())})
            count += 1

        # v6.5.7：写路径缓存失效
        self._memory_cache.clear()
        conn.commit()
        return count


    def tag_stats(self, limit: int = 20) -> Dict[str, Any]:
        """标签统计信息

        v5.5.4 新增。

        Args:
            limit: Top 标签数量

        Returns:
            统计字典：total_tags, memories_with_tags, memories_without_tags,
            avg_tags_per_memory, top_tags (list of {tag, count, categories})
        """
        conn = self._get_conn()
        limit = max(1, min(limit, 100))

        rows = conn.execute(
            "SELECT tags, category FROM memories WHERE category != 'trash'"
        ).fetchall()

        total_memories = len(rows)
        memories_with_tags = 0
        total_tag_count = 0
        tag_counter: Dict[str, Dict[str, Any]] = {}

        for row in rows:
            if not row["tags"]:
                continue
            try:
                tags = json.loads(row["tags"]) if isinstance(row["tags"], str) else row["tags"]
            except (json.JSONDecodeError, TypeError):
                continue
            if not tags:
                continue
            memories_with_tags += 1
            total_tag_count += len(tags)
            for tag in tags:
                if tag not in tag_counter:
                    tag_counter[tag] = {"count": 0, "categories": set()}
                tag_counter[tag]["count"] += 1
                tag_counter[tag]["categories"].add(row["category"])

        # 排序取 top
        sorted_tags = sorted(tag_counter.items(), key=lambda x: x[1]["count"], reverse=True)[:limit]
        top_tags = [
            {
                "tag": tag,
                "count": info["count"],
                "categories": sorted(list(info["categories"])),
            }
            for tag, info in sorted_tags
        ]

        avg_tags = round(total_tag_count / memories_with_tags, 2) if memories_with_tags > 0 else 0

        return {
            "total_tags": len(tag_counter),
            "memories_with_tags": memories_with_tags,
            "memories_without_tags": total_memories - memories_with_tags,
            "avg_tags_per_memory": avg_tags,
            "top_tags": top_tags,
        }


    def check_index_consistency(self) -> Dict[str, Any]:
        """检查 FTS5 索引与主表的一致性

        v5.5.4 新增。

        检测两类问题（contentless FTS5 无法对比内容）：
        - missing_in_fts: 主表有记录，但 FTS5 索引中缺失
        - stale_in_fts: FTS5 索引中有记录，但主表中已删除或已进入回收站

        Returns:
            检查结果字典
        """
        conn = self._get_conn()
        issues = {
            "missing_in_fts": [],     # 主表有，FTS 没有
            "stale_in_fts": [],       # FTS 有，主表没有或已删除
        }

        try:
            # 获取主表中所有非删除记忆的 rowid
            main_rows = conn.execute(
                "SELECT m.rowid, m.id FROM memories m WHERE m.category != 'trash'"
            ).fetchall()

            # 获取 FTS 表中所有 rowid（contentless FTS5 只能查 rowid）
            fts_rows = conn.execute(
                "SELECT rowid FROM memory_fts"
            ).fetchall()

        except sqlite3.OperationalError:
            # FTS 表可能不存在
            return {
                "status": "error",
                "error": "memory_fts table not found or inaccessible",
                "total_main": 0,
                "total_fts": 0,
                "issues_found": 0,
                "issues": issues,
            }

        main_ids = {row["rowid"]: row["id"] for row in main_rows}
        fts_ids = {row["rowid"] for row in fts_rows}

        # 检查缺失（主表有，FTS 没有）
        for rowid, memory_id in main_ids.items():
            if rowid not in fts_ids:
                issues["missing_in_fts"].append({
                    "rowid": rowid,
                    "memory_id": memory_id,
                })

        # 检查陈旧（FTS 有，主表没有或已删除）
        for rowid in fts_ids:
            if rowid not in main_ids:
                issues["stale_in_fts"].append({
                    "rowid": rowid,
                })

        total_issues = len(issues["missing_in_fts"]) + len(issues["stale_in_fts"])

        return {
            "status": "ok" if total_issues == 0 else "issues_found",
            "total_main": len(main_ids),
            "total_fts": len(fts_ids),
            "issues_found": total_issues,
            "issues": issues,
        }


    def repair_orphaned_data(self, dry_run: bool = True) -> Dict[str, Any]:
        """检测并修复孤儿数据（v6.1.3 新增，doctor --fix 数据修复核心）

        背景：v6.1.2 修复了 4 处级联删除 bug（kg_edges 表名错误、
        passport 裸删、agent_purge FTS 空值删除等），但历史版本累积的
        脏数据不会自愈——本方法提供一次性修复：

        1. graph_relations.memory_ids 中指向已删除记忆的失效引用被移除；
           支撑记忆全部失效的关系被整体删除（原本就为空数组的关系
           不受影响——只修复「可证明发生过引用失效」的行）。
        2. 子表孤儿行清理：memory_versions / memory_notes /
           memory_embeddings / review_schedules / memory_evolutions /
           memory_links 中引用不存在记忆的行。

        修复嵌入孤儿行同时回收磁盘空间与隐私面：孤儿嵌入仍是
        从已删除内容派生的向量数据。

        Args:
            dry_run: True 仅统计不动数据；False 实际修复。

        Returns:
            {
              "dry_run": bool,
              "graph": {
                "relations_total": int,        # 修复前关系总数
                "stale_refs_removed": int,     # 移除的失效记忆引用数
                "relations_updated": int,      # 数组被更新（仍存活）的关系数
                "relations_deleted": int,      # 支撑全失效被删除的关系数
              },
              "orphans": {table: int},          # 各子表孤儿行数
              "memory_ids_in_graph": int,       # 图谱引用的记忆 ID 总数（去重）
            }
        """
        conn = self._get_conn()
        valid_ids: set = {r[0] for r in conn.execute("SELECT id FROM memories")}

        # ---- 1. graph_relations 修复 ----
        relations_total = 0
        stale_refs_removed = 0
        relations_updated = 0
        relations_deleted = 0
        graph_rows = conn.execute(
            "SELECT id, memory_ids FROM graph_relations"
        ).fetchall()
        relations_total = len(graph_rows)
        to_update: List[tuple] = []   # (new_json, id)
        to_delete: List[str] = []     # id
        all_graph_refs: set = set()
        for rel_id, raw in graph_rows:
            try:
                refs = json.loads(raw) if raw else []
            except (ValueError, TypeError):
                continue  # 脏数据行不在本方法修复范围（避免误删）
            if not isinstance(refs, list):
                continue
            all_graph_refs.update(str(r) for r in refs if r)
            kept = [r for r in refs if str(r) in valid_ids]
            stale = len(refs) - len(kept)
            if stale == 0:
                continue
            stale_refs_removed += stale
            if kept:
                to_update.append(
                    (json.dumps(kept, ensure_ascii=False), rel_id))
                relations_updated += 1
            else:
                to_delete.append(rel_id)
                relations_deleted += 1

        if not dry_run:
            for new_json, rel_id in to_update:
                conn.execute(
                    "UPDATE graph_relations SET memory_ids = ? WHERE id = ?",
                    (new_json, rel_id))
            if to_delete:
                ph = ",".join(["?"] * len(to_delete))
                conn.execute(
                    f"DELETE FROM graph_relations WHERE id IN ({ph})",
                    to_delete)
            # 孤儿实体不删：实体可能被独立创建（add_entity 无记忆关联），
            # 保守起见仅清理关系层。
            conn.commit()

        # ---- 2. 子表孤儿行 ----
        child_specs = [
            ("memory_versions", "memory_id"),
            ("memory_notes", "memory_id"),
            ("memory_embeddings", "memory_id"),
            ("review_schedules", "memory_id"),
            ("memory_evolutions", "memory_id"),
            ("memory_links", "source_id"),
            ("memory_links", "target_id"),
        ]
        orphans: Dict[str, int] = {}
        for table, col in child_specs:
            try:
                cnt = conn.execute(
                    f"SELECT COUNT(*) FROM {table} "
                    f"WHERE {col} NOT IN (SELECT id FROM memories)"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                continue  # 表不存在（旧库升级中）则跳过
            if cnt:
                key = table if col == "memory_id" else f"{table}.{col}"
                orphans[key] = cnt
                if not dry_run:
                    conn.execute(
                        f"DELETE FROM {table} "
                        f"WHERE {col} NOT IN (SELECT id FROM memories)")
        if not dry_run and orphans:
            conn.commit()

        return {
            "dry_run": dry_run,
            "graph": {
                "relations_total": relations_total,
                "stale_refs_removed": stale_refs_removed,
                "relations_updated": relations_updated,
                "relations_deleted": relations_deleted,
            },
            "orphans": orphans,
            "memory_ids_in_graph": len(all_graph_refs),
        }


    def _purge_graph_relations(self, conn: sqlite3.Connection,
                               memory_ids: List[str]) -> int:
        """硬删除记忆后清理 graph_relations 中的引用（v6.1.2 修复）

        历史遗留：此前 4 处级联删除引用了不存在的 kg_edges 表（且 source/target
        列语义为实体 ID 而非记忆 ID），OperationalError 被 except 吞掉，导致
        硬删除后图谱关系从未被清理，孤儿 relation 持续累积并污染图查询。

        正确语义：graph_relations.memory_ids 是 JSON 数组，存放支撑该关系的
        记忆 ID。删除记忆时应从数组中移除该 ID；数组被清空的关系（不再有
        任何记忆支撑）才整体删除，避免误删仍被其他记忆支撑的关系。
        json_valid 守卫跳过空串/NULL 等脏数据行。
        """
        removed = 0
        for mid in memory_ids:
            try:
                # v6.1.2: RETURNING 需 SQLite >= 3.35；旧版本走 except 记警告，不影响删除主流程
                emptied = [
                    r[0] for r in conn.execute(
                        "UPDATE graph_relations "
                        "SET memory_ids = (SELECT json_group_array(value) "
                        "                  FROM json_each(graph_relations.memory_ids) "
                        "                  WHERE value != ?) "
                        "WHERE json_valid(graph_relations.memory_ids) "
                        "  AND EXISTS (SELECT 1 FROM json_each(graph_relations.memory_ids) "
                        "              WHERE value = ?) "
                        "RETURNING id, memory_ids",
                        (mid, mid),
                    ) if r[1] == "[]"
                ]
                if emptied:
                    ph = ",".join(["?"] * len(emptied))
                    cur = conn.execute(
                        f"DELETE FROM graph_relations WHERE id IN ({ph})", emptied
                    )
                    removed += cur.rowcount
            except sqlite3.OperationalError as _graph_err:
                logger.warning("清理图谱关系失败（OperationalError）: %s", _graph_err)
        return removed


    def _delete_memory_cascade(self, conn: sqlite3.Connection, memory_id: str):
        """级联删除记忆及其关联数据（v5.5.2 新增内部辅助方法）

        v5.5.2 修复：补充 review_schedules 清理，并修正 FTS5 删除方式
        （contentless FTS5 表必须用 'delete' 特殊命令，不能用普通 DELETE）。
        v6.1.2 修复：kg_edges 表名错误改为正确的 graph_relations 清理
        （见 _purge_graph_relations）；移除对 memory_templates 不存在的
        memory_id 列的删除（模板表与记忆无外键关联，属死代码）。
        """
        # 先取 rowid 和 FTS 字段用于清理 FTS 索引
        row = conn.execute(
            "SELECT rowid, content, category, tags FROM memories WHERE id = ?",
            (memory_id,)
        ).fetchone()
        # 清理带外键的从表
        conn.execute("DELETE FROM memory_versions WHERE memory_id = ?", (memory_id,))
        conn.execute("DELETE FROM memory_links WHERE source_id = ? OR target_id = ?", (memory_id, memory_id))
        conn.execute("DELETE FROM review_schedules WHERE memory_id = ?", (memory_id,))
        try:
            conn.execute("DELETE FROM memory_notes WHERE memory_id = ?", (memory_id,))
        except sqlite3.OperationalError as _child_op_err:
            logger.warning("级联删除子表记录失败（OperationalError）: %s",
                           _child_op_err)
        self._purge_graph_relations(conn, [memory_id])
        conn.execute("DELETE FROM memory_embeddings WHERE memory_id = ?", (memory_id,))
        if row:
            try:
                # contentless FTS5 必须用 'delete' 特殊命令
                conn.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                    "VALUES('delete', ?, ?, ?, ?)",
                    (row[0], row[1] or "", row[2] or "", row[3] or "[]")
                )
            except sqlite3.OperationalError:
                logger.warning("FTS operation failed", exc_info=True)
        conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))


    @_with_rollback
    def batch_add_tags(self,
                       entry_ids: List[str],
                       tags: List[str],
                       actor: str = "",
                       session_id: str = "") -> int:
        """批量添加标签（v5.2.0 新增）

        Args:
            entry_ids: 记忆 ID 列表
            tags: 要添加的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            受影响的记忆条数
        """
        # v5.5.7 fix: tags 经 _sanitize_tags 消毒
        tags = self._sanitize_tags(tags)
        if not tags:
            return 0
        conn = self._get_conn()
        count = 0
        now = time.time()

        for entry_id in entry_ids:
            row = conn.execute(
                "SELECT rowid, content, category, tags, privacy FROM memories "
                "WHERE id = ? AND category != 'trash'",
                (entry_id,)
            ).fetchone()
            if not row:
                continue

            existing_tags = self._safe_json_loads(row[3], [])
            # v5.5.6 fix: 保序去重（原 list(set()) 会打乱顺序），与 add_tags_to_ids 一致
            new_tags = list(existing_tags)
            seen_lower = {t.lower() for t in new_tags if isinstance(t, str)}
            for t in tags:
                if isinstance(t, str) and t.strip() and t.lower() not in seen_lower:
                    new_tags.append(t)
                    seen_lower.add(t.lower())
            if new_tags != existing_tags:
                new_tags_json = json.dumps(new_tags, ensure_ascii=False)
                # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", row[3] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                conn.execute(
                    "UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                    (new_tags_json, now, entry_id)
                )
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", new_tags_json)
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                self._add_audit(
                    "batch_add_tags", entry_id, actor, session_id,
                    row["privacy"] if row["privacy"] else "",
                    details={"added_tags": tags, "result_tags": new_tags}
                )
                count += 1

        # v6.5.7：写路径缓存失效（此前漏 invalidate，get_memory
        # 回读到进程内旧缓存——「写了没生效」假象）
        for _mid in entry_ids:
            if isinstance(_mid, str) and _mid:
                self._memory_cache.invalidate(_mid)
        conn.commit()
        return count


    @_with_rollback
    def batch_remove_tags(self,
                          entry_ids: List[str],
                          tags: List[str],
                          actor: str = "",
                          session_id: str = "") -> int:
        """批量移除标签（v5.2.0 新增）

        Args:
            entry_ids: 记忆 ID 列表
            tags: 要移除的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            受影响的记忆条数
        """
        conn = self._get_conn()
        count = 0
        now = time.time()

        for entry_id in entry_ids:
            row = conn.execute(
                "SELECT rowid, content, category, tags, privacy FROM memories "
                "WHERE id = ? AND category != 'trash'",
                (entry_id,)
            ).fetchone()
            if not row:
                continue

            existing_tags = self._safe_json_loads(row[3], [])
            new_tags = [t for t in existing_tags if t not in tags]
            if new_tags != existing_tags:
                new_tags_json = json.dumps(new_tags, ensure_ascii=False)
                # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", row[3] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                conn.execute(
                    "UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                    (new_tags_json, now, entry_id)
                )
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                            (row[0], row[1] or "", row[2] or "", new_tags_json)
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                self._add_audit(
                    "batch_remove_tags", entry_id, actor, session_id,
                    row["privacy"] if row["privacy"] else "",
                    details={"removed_tags": tags, "result_tags": new_tags}
                )
                count += 1

        # v6.5.7：写路径缓存失效
        for _mid in entry_ids:
            if isinstance(_mid, str) and _mid:
                self._memory_cache.invalidate(_mid)
        conn.commit()
        return count


    @_with_rollback
    def merge_tags(self,
                   source_tags: List[str],
                   target_tag: str,
                   actor: str = "",
                   session_id: str = "") -> int:
        """合并多个标签为一个标签（v5.2.0 新增）

        Args:
            source_tags: 要合并的源标签列表
            target_tag: 目标标签名
            actor: 操作者
            session_id: 会话 ID

        Returns:
            受影响的记忆条数
        """
        # v5.5.7 fix: source_tags / target_tag 经 _sanitize_tags 消毒
        source_tags = self._sanitize_tags(source_tags)
        target_tag_clean = self._sanitize_tags([target_tag])
        if not source_tags or not target_tag_clean:
            return 0
        target_tag = target_tag_clean[0]
        conn = self._get_conn()
        count = 0
        now = time.time()

        rows = conn.execute(
            "SELECT rowid, id, content, category, tags, privacy FROM memories WHERE category != 'trash'"
        ).fetchall()

        for row in rows:
            tags = self._safe_json_loads(row[4], [])
            has_source = any(t in source_tags for t in tags)
            if not has_source:
                continue

            new_tags = [t for t in tags if t not in source_tags]
            if target_tag not in new_tags:
                new_tags.append(target_tag)

            if new_tags != tags:
                new_tags_json = json.dumps(new_tags, ensure_ascii=False)
                # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                            "VALUES('delete', ?, ?, ?, ?)",
                            (row[0], row[2] or "", row[3] or "", row[4] or "[]")
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                conn.execute(
                    "UPDATE memories SET tags = ?, updated_at = ? WHERE id = ?",
                    (new_tags_json, now, row[1])
                )
                if not self.encrypted:
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                            (row[0], row[2] or "", row[3] or "", new_tags_json)
                        )
                    except Exception:
                        logger.warning("FTS operation failed", exc_info=True)
                self._add_audit(
                    "merge_tags", row[1], actor, session_id,
                    row[5] if row[5] else "",
                    details={"source_tags": source_tags, "target_tag": target_tag}
                )
                count += 1

        # v6.5.7：写路径缓存失效（merge 影响全部含源 tag 的记忆）
        self._memory_cache.clear()
        conn.commit()
        return count


    def add_tags_by_category(self,
                             category: str,
                             tags: List[str],
                             actor: str = "",
                             session_id: str = "") -> int:
        """按分类批量添加标签（v5.2.0 新增）

        Args:
            category: 分类名
            tags: 要添加的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            受影响的记忆条数
        """
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id FROM memories WHERE category = ? AND category != 'trash'",
            (category,)
        ).fetchall()
        entry_ids = [r["id"] for r in rows]
        return self.batch_add_tags(entry_ids, tags, actor, session_id)
