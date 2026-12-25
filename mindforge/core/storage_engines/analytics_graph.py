"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    List,
    MemoryEntry,
    Optional,
    Tuple,
    _filter_unicode_ctrl,
    _limited_fetch,
    coerce_memory_id,
    json,
    logger,
    time,
    uuid,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class AnalyticsGraphMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def save_version(self, memory_id: str, content: str, category: str,
                     tags, importance, actor: str = "") -> Dict[str, Any]:
        """保存记忆的历史版本（v5.2.7 新增）"""
        # 输入校验
        # v6.1.2：先归一再校验——直接 len() 会让「把 mf.add() 返回值原样传回」
        # 的调用抛 TypeError（MemoryEntry 没有 __len__）。
        memory_id = coerce_memory_id(memory_id)
        if not memory_id:
            return {"success": False, "error": "记忆 ID 无效"}
        if not content or len(content) > 100000:
            return {"success": False, "error": "内容无效或过长"}

        conn = self._get_conn()
        try:
            # 检查记忆是否存在
            row = conn.execute("SELECT id FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if not row:
                return {"success": False, "error": "记忆不存在"}

            # 获取当前版本号
            row = conn.execute(
                "SELECT MAX(version_number) FROM memory_versions WHERE memory_id = ?",
                (memory_id,)
            ).fetchone()
            next_version = (row[0] or 0) + 1

            version_id = f"ver_{uuid.uuid4().hex[:12]}"
            now = time.time()
            tags_str = json.dumps(tags, ensure_ascii=False) if isinstance(tags, list) else str(tags or "")

            conn.execute(
                """INSERT INTO memory_versions
                   (id, memory_id, version_number, content, category, tags, importance, actor, changed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (version_id, memory_id, next_version, content, category or "",
                 tags_str, str(importance or ""), actor or "", now)
            )
            conn.commit()
            return {
                "success": True,
                "version_id": version_id,
                "version_number": next_version,
                "memory_id": memory_id,
            }
        except Exception as e:
            conn.rollback()
            return {"success": False, "error": str(e)}


    def save_evolution(self, memory_id: str, from_version: int = 0,
                       to_version: int = 0, from_preview: str = "",
                       to_preview: str = "", reason: str = "",
                       category: str = "", actor: str = "") -> Dict[str, Any]:
        """记录一次记忆演变（v6.0.0）"""
        # v6.1.2：先归一再校验——直接 len() 会让「把 mf.add() 返回值原样传回」
        # 的调用抛 TypeError（MemoryEntry 没有 __len__）。
        memory_id = coerce_memory_id(memory_id)
        if not memory_id:
            return {"success": False, "error": "记忆 ID 无效"}
        evo_id = f"evo_{uuid.uuid4().hex[:12]}"
        now = time.time()

        # v6.1.2：预览列（from_preview/to_preview）只是展示用的摘要，不是权威内容。
        # 原来直接 `(to_preview or "")[:200]`，一旦调用方把 dict/list 当摘要传进来
        # 就抛 TypeError（不可下标切片），并以内部异常字符串作为对外 error。
        def _preview(value: Any, max_len: int = 200) -> str:
            if value is None:
                return ""
            if not isinstance(value, str):
                try:
                    value = json.dumps(value, ensure_ascii=False)
                except (TypeError, ValueError):
                    value = str(value)
            return value[:max_len]

        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT INTO memory_evolutions (id, memory_id, from_version, to_version, "
                " from_preview, to_preview, reason, category, actor, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (evo_id, memory_id, int(from_version or 0), int(to_version or 0),
                 self._encrypt_text_field(_preview(from_preview)),
                 self._encrypt_text_field(_preview(to_preview)),
                 self._encrypt_text_field(_preview(reason, 500)),
                 _preview(category, 100),
                 _preview(actor, 100), now))
            conn.commit()
            return {"success": True, "evolution_id": evo_id, "memory_id": memory_id,
                    "from_version": int(from_version or 0), "to_version": int(to_version or 0)}
        except Exception as e:
            conn.rollback()
            return {"success": False, "error": str(e)}


    def evolve_memory(self, memory_id: str, content: str = None,
                      category: str = None, tags=None, importance=None,
                      layer=None, reason: str = "",
                      actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """记忆演变：保留旧版本、写入新内容、记录演变原因（v6.0.0）。

        复用 v5.2.7 update_memory 的自动版本存档（内容变更时自动 save_version），
        避免重复保存旧版本；仅记录一次 evolution 条目。
        """
        # v6.1.2：先归一再校验——直接 len() 会让「把 mf.add() 返回值原样传回」
        # 的调用抛 TypeError（MemoryEntry 没有 __len__）。
        memory_id = coerce_memory_id(memory_id)
        if not memory_id:
            return {"success": False, "error": "记忆 ID 无效"}
        # v6.1.2 修复：非字符串 content 会被下游 `_strip_control()` 静默 `str()`
        # 强转，于是 Python repr（形如 "{'a': 1}"）被当作记忆正文**写进库**；接着
        # save_evolution 里 `to_preview[:200]` 对原始 dict 求切片抛 TypeError，
        # 该异常又被当成 error 文案返回。结果是一条内容已被改写、却又报失败的
        # 「半途失败」，且错误文案是不可读的内部异常串。改为在校验阶段直接拒绝。
        # v6.7.4 清理：循环变量 field 改名 fname——此前 shadow 顶层
        # `from dataclasses import field`（dataclass 定义在 434/453/503
        # 行真实使用 field()），pyflakes shadowing 告警。
        for fname, value in (("content", content), ("reason", reason),
                             ("category", category)):
            if value is not None and not isinstance(value, str):
                return {"success": False,
                        "error": "%s 必须是字符串，收到 %s"
                                 % (fname, type(value).__name__)}
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT id, content, category, tags, importance, layer FROM memories WHERE id = ?",
                (memory_id,)).fetchone()
        except Exception:
            row = None
        if not row:
            return {"success": False, "error": "记忆不存在"}
        old_content = row[1] or ""
        if self.encrypted and not old_content:
            # 加密库 content 列为空：从密文解密出真实旧内容作为演变前预览
            try:
                _e = self.get_memory(memory_id)
                if _e is not None:
                    old_content = self.decrypt_content(_e) or ""
            except Exception:
                pass
        old_category = row[2] or ""
        # v6.7.3 清理：old_importance/old_tags 死变量——演变快照
        # （memory_evolutions）只记录 content/category 维度，
        # importance/tags 变更由 update_memory 的版本快照承载。

        # 演变前版本号
        try:
            vrow = conn.execute(
                "SELECT MAX(version_number) FROM memory_versions WHERE memory_id = ?",
                (memory_id,)).fetchone()
            from_version = vrow[0] or 0
        except Exception:
            from_version = 0

        # 执行更新（update_memory 在 content 变更时自动 save_version）
        try:
            ok = self.update_memory(
                entry_id=memory_id, content=content, category=category,
                tags=tags, importance=importance, layer=layer,
                actor=actor or "", session_id=session_id)
        except Exception as e:
            return {"success": False, "error": str(e)}
        if not ok:
            return {"success": False, "error": "更新失败"}

        # 演变后版本号
        try:
            vrow2 = conn.execute(
                "SELECT MAX(version_number) FROM memory_versions WHERE memory_id = ?",
                (memory_id,)).fetchone()
            to_version = vrow2[0] or from_version
        except Exception:
            to_version = from_version

        new_content = content if content is not None else old_content
        evo = self.save_evolution(
            memory_id, from_version=from_version, to_version=to_version,
            from_preview=old_content, to_preview=new_content,
            reason=reason, category=category or old_category, actor=actor or "")
        if not evo.get("success"):
            return {"success": False, "error": evo.get("error", "记录演变失败")}
        self._add_audit("evolve", memory_id, actor or "", session_id or "",
                        "", {"from": from_version, "to": to_version,
                             "reason": (reason or "")[:200]})
        return {"success": True, "memory_id": memory_id,
                "from_version": from_version, "to_version": to_version,
                "evolution_id": evo["evolution_id"], "reason": reason or ""}


    def list_evolutions(self, memory_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """列出记忆的演变历史（v6.0.0）"""
        # v6.1.2：先归一再校验——直接 len() 会让「把 mf.add() 返回值原样传回」
        # 的调用抛 TypeError（MemoryEntry 没有 __len__）。
        memory_id = coerce_memory_id(memory_id)
        if not memory_id:
            return []
        limit = max(1, min(limit, 500))
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, from_version, to_version, from_preview, to_preview, reason, "
            " category, actor, created_at FROM memory_evolutions "
            "WHERE memory_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (memory_id, limit)).fetchall()
        out = []
        for r in rows:
            out.append({
                "evolution_id": r[0],
                "memory_id": memory_id,
                "from_version": r[1],
                "to_version": r[2],
                "from_preview": self._decrypt_text_field(r[3]),
                "to_preview": self._decrypt_text_field(r[4]),
                "reason": self._decrypt_text_field(r[5]),
                "category": r[6],
                "actor": r[7],
                "created_at": r[8],
            })
        return out


    def evolution_stats(self) -> Dict[str, Any]:
        """记忆演变统计（v6.0.0）"""
        conn = self._get_conn()
        total = 0
        mem_ids = set()
        reasons = {}
        try:
            rows = conn.execute(
                "SELECT memory_id, reason FROM memory_evolutions").fetchall()
            total = len(rows)
            for mid, reason in rows:
                mem_ids.add(mid)
                try:
                    plain_reason = self._decrypt_text_field(reason or "")
                except Exception:
                    plain_reason = "(解密失败)"
                key = (plain_reason or "")[:50] or "(无原因)"
                reasons[key] = reasons.get(key, 0) + 1
        except Exception:
            pass
        return {
            "total_evolutions": total,
            "memories_evolved": len(mem_ids),
            "top_reasons": [{"reason": k, "count": v} for k, v in
                            sorted(reasons.items(), key=lambda kv: -kv[1])[:10]],
        }


    def list_versions(self, memory_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """列出记忆的所有历史版本（v5.2.7 新增）"""
        # v6.1.2：先归一再校验——直接 len() 会让「把 mf.add() 返回值原样传回」
        # 的调用抛 TypeError（MemoryEntry 没有 __len__）。
        memory_id = coerce_memory_id(memory_id)
        if not memory_id:
            return []
        # 限制 limit 范围
        limit = max(1, min(limit, 500))

        conn = self._get_conn()
        rows = conn.execute(
            """SELECT id, version_number, content, category, tags, importance, actor, changed_at
               FROM memory_versions WHERE memory_id = ?
               ORDER BY version_number DESC LIMIT ?""",
            (memory_id, limit)
        ).fetchall()

        versions = []
        for r in rows:
            versions.append({
                "version_id": r[0],
                "version_number": r[1],
                "content": r[2],
                "content_preview": r[2][:80] + ("..." if len(r[2]) > 80 else ""),
                "category": r[3],
                "tags": json.loads(r[4]) if r[4] and r[4].startswith("[") else r[4],
                "importance": r[5],
                "actor": r[6],
                "changed_at": r[7],
            })
        return versions


    def get_version(self, version_id: str) -> Optional[Dict[str, Any]]:
        """获取指定版本详情（v5.2.7 新增）"""
        if not version_id or len(version_id) > 128:
            return None
        conn = self._get_conn()
        row = conn.execute(
            """SELECT id, memory_id, version_number, content, category, tags, importance, actor, changed_at
               FROM memory_versions WHERE id = ?""",
            (version_id,)
        ).fetchone()
        if not row:
            return None
        return {
            "version_id": row[0],
            "memory_id": row[1],
            "version_number": row[2],
            "content": row[3],
            "category": row[4],
            "tags": json.loads(row[5]) if row[5] and row[5].startswith("[") else row[5],
            "importance": row[6],
            "actor": row[7],
            "changed_at": row[8],
        }


    def rollback_to_version(self, version_id: str, actor: str = "") -> Dict[str, Any]:
        """回滚记忆到指定历史版本（v5.2.7 新增）

        会先保存当前内容为新版本，再回滚到目标版本。
        """
        if not version_id or len(version_id) > 128:
            return {"success": False, "error": "版本 ID 无效"}

        conn = self._get_conn()
        try:
            # 获取目标版本
            target = conn.execute(
                "SELECT memory_id, content, category, tags, importance FROM memory_versions WHERE id = ?",
                (version_id,)
            ).fetchone()
            if not target:
                return {"success": False, "error": "版本不存在"}

            memory_id = target[0]
            content = target[1]
            category = target[2]
            tags_json = target[3]
            importance = target[4]

            # 获取当前记忆内容（保存为新版本 + FTS 旧值）
            current = conn.execute(
                "SELECT rowid, content, category, tags, importance FROM memories WHERE id = ?",
                (memory_id,)
            ).fetchone()
            if not current:
                return {"success": False, "error": "记忆不存在"}

            # 保存当前状态为新版本
            save_result = self.save_version(
                memory_id, current[1], current[2],
                json.loads(current[3]) if current[3] and current[3].startswith("[") else current[3],
                current[4], actor
            )

            # 回滚：更新记忆为目标版本的内容
            # v5.5.6 fix: contentless FTS5 必须先删旧索引再插新索引
            if not self.encrypted:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                        "VALUES('delete', ?, ?, ?, ?)",
                        (current[0], current[1] or "", current[2] or "", current[3] or "[]")
                    )
                except Exception:
                    logger.warning("FTS operation failed", exc_info=True)
            conn.execute(
                """UPDATE memories SET content = ?, category = ?, tags = ?, importance = ?,
                   updated_at = ? WHERE id = ?""",
                (content, category, tags_json, importance, time.time(), memory_id)
            )
            if not self.encrypted:
                try:
                    conn.execute(
                        "INSERT INTO memory_fts (rowid, content, category, tags) VALUES (?, ?, ?, ?)",
                        (current[0], content or "", category or "", tags_json or "[]")
                    )
                except Exception:
                    logger.warning("FTS operation failed", exc_info=True)
            # v6.5.7：写路径缓存失效
            self._memory_cache.invalidate(memory_id)
            conn.commit()

            return {
                "success": True,
                "memory_id": memory_id,
                "rolled_back_to_version": target[1] if len(target) > 1 else None,
                "saved_current_as_version": save_result.get("version_number"),
            }
        except Exception as e:
            conn.rollback()
            return {"success": False, "error": str(e)}


    def pin_memory(self, memory_id: str) -> bool:
        """置顶记忆"""
        return self.update_memory(entry_id=memory_id, pinned=True)


    def unpin_memory(self, memory_id: str) -> bool:
        """取消置顶"""
        return self.update_memory(entry_id=memory_id, pinned=False)


    def list_pinned(self, limit: int = 50) -> List[MemoryEntry]:
        """列出所有置顶记忆"""
        limit = max(1, min(500, int(limit)))
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM memories WHERE pinned = 1 AND category != 'trash' ORDER BY updated_at DESC LIMIT ?",
            (limit,)
        ).fetchall()
        return [self._row_to_entry(row) for row in rows]


    def memory_link(self,
                    agent_id: str,
                    memory_id: str,
                    top_k: int = 10,
                    days: int = 90) -> Dict[str, Any]:
        """记忆关联推理（v5.3.6 新增）

        基于关键词重叠、标签共享、时间邻近度，自动发现指定记忆
        与同 Agent 其他记忆之间的隐式关联，构建记忆关联网络。

        Args:
            agent_id: Agent ID
            memory_id: 目标记忆 ID
            top_k: 返回 Top-K 关联记忆（1-50）
            days: 回溯窗口天数（1-365）

        Returns:
            关联记忆列表（含关联类型与关联强度）、关联图谱摘要
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        mid = _filter_unicode_ctrl(memory_id[:64]) if isinstance(memory_id, str) else ""
        if not aid or not mid:
            return {"error": "Agent ID 和记忆 ID 不能为空"}
        top_k = max(1, min(50, int(top_k)))
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # 获取目标记忆
        target = conn.execute(
            "SELECT id, content, tags, category, importance, created_at "
            "FROM memories WHERE id = ? AND source_agent = ?",
            (mid, aid)
        ).fetchone()
        if not target:
            return {"error": "目标记忆不存在或不属于该 Agent"}

        t_content = (target[1] or "").lower()
        t_tags_raw = target[2]
        try:
            t_tags = set(json.loads(t_tags_raw)) if isinstance(t_tags_raw, str) and t_tags_raw else set()
        except Exception:
            t_tags = set()
        t_created = target[5] if isinstance(target[5], (int, float)) else now

        import re as _re
        # 提取目标关键词
        t_words = set()
        for w in _re.findall(r'[a-zA-Z]{2,}', t_content):
            t_words.add(w)
        for w in _re.findall(r'[\u4e00-\u9fff]{2,4}', t_content):
            t_words.add(w)
        for tg in t_tags:
            t_words.add(str(tg).lower())

        if not t_words:
            return {
                "agent_id": aid,
                "memory_id": mid,
                "links": [],
                "total_candidates": 0,
            }

        # 获取同 Agent 候选记忆（v5.3.6 安全：参数化 + 行数限制）
        cur = conn.execute(
            "SELECT id, content, tags, category, importance, created_at "
            "FROM memories "
            "WHERE source_agent = ? AND id != ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY created_at DESC",
            (aid, mid, since)
        )
        rows = _limited_fetch(cur, limit=5000)

        links: List[Dict[str, Any]] = []
        for r in rows:
            cid = r[0]
            c_content = (r[1] or "").lower()
            c_tags_raw = r[2]
            try:
                c_tags = set(json.loads(c_tags_raw)) if isinstance(c_tags_raw, str) and c_tags_raw else set()
            except Exception:
                c_tags = set()
            c_created = r[5] if isinstance(r[5], (int, float)) else now

            c_words = set()
            for w in _re.findall(r'[a-zA-Z]{2,}', c_content):
                c_words.add(w)
            for w in _re.findall(r'[\u4e00-\u9fff]{2,4}', c_content):
                c_words.add(w)
            for tg in c_tags:
                c_words.add(str(tg).lower())

            # 关键词重叠分（Jaccard）
            inter = len(t_words & c_words)
            union = len(t_words | c_words) or 1
            kw_score = inter / union

            # 标签共享分
            shared_tags = t_tags & c_tags
            tag_score = min(len(shared_tags) / 3.0, 1.0) if t_tags else 0.0

            # 时间邻近度分（7 天内满分，30 天内线性衰减）
            time_diff_days = abs(t_created - c_created) / 86400.0
            if time_diff_days <= 7:
                time_score = 1.0
            elif time_diff_days <= 30:
                time_score = 1.0 - (time_diff_days - 7) / 23.0
            else:
                time_score = 0.0

            # 综合关联强度
            strength = round(kw_score * 0.5 + tag_score * 0.3 + time_score * 0.2, 4)

            if strength < 0.05:
                continue

            # 关联类型判定
            link_types = []
            if kw_score >= 0.25:
                link_types.append("keyword")
            if tag_score >= 0.34:
                link_types.append("tag")
            if time_score >= 0.7:
                link_types.append("temporal")
            if not link_types:
                link_types.append("weak")

            links.append({
                "memory_id": cid,
                "strength": strength,
                "link_types": link_types,
                "shared_keywords": sorted(list(t_words & c_words))[:10],
                "shared_tags": sorted(list(shared_tags))[:8],
                "time_diff_days": round(time_diff_days, 1),
                "content_preview": (r[1] or "")[:80],
            })

        links.sort(key=lambda x: -x["strength"])
        top_links = links[:top_k]

        # 图谱摘要
        type_counts: Dict[str, int] = {}
        for lk in top_links:
            for lt in lk["link_types"]:
                type_counts[lt] = type_counts.get(lt, 0) + 1

        return {
            "agent_id": aid,
            "memory_id": mid,
            "total_candidates": len(rows),
            "total_links": len(links),
            "returned": len(top_links),
            "links": top_links,
            "link_type_distribution": type_counts,
            "strongest_link": top_links[0] if top_links else None,
        }


    def memory_recall(self,
                      agent_id: str,
                      query: str,
                      top_k: int = 10,
                      days: int = 180) -> Dict[str, Any]:
        """智能记忆召回（v5.3.6 新增）

        基于查询关键词的语义召回，按重要度、访问频次、
        时间衰减综合评分返回最相关记忆。

        Args:
            agent_id: Agent ID
            query: 查询文本
            top_k: 返回 Top-K 召回记忆（1-50）
            days: 回溯窗口天数（1-365）

        Returns:
            召回记忆列表（含召回分、匹配关键词）、召回统计
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        q = _filter_unicode_ctrl(query[:500]) if isinstance(query, str) else ""
        if not aid or not q:
            return {"error": "Agent ID 和查询文本不能为空"}
        top_k = max(1, min(50, int(top_k)))
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        import re as _re
        q_lower = q.lower()
        # 提取查询关键词
        q_words = set()
        for w in _re.findall(r'[a-zA-Z]{2,}', q_lower):
            q_words.add(w)
        for w in _re.findall(r'[\u4e00-\u9fff]{2,4}', q_lower):
            q_words.add(w)

        if not q_words:
            return {
                "agent_id": aid,
                "query": q,
                "recalled": [],
                "total_scanned": 0,
            }

        # 获取候选记忆（v5.3.6 安全：参数化 + 行数限制）
        cur = conn.execute(
            "SELECT id, content, tags, category, importance, layer, "
            "created_at, access_count, starred "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)

        recalled: List[Dict[str, Any]] = []
        for r in rows:
            mid, content, tags_raw, category, importance, layer, created_at, access_count, starred = (
                r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]
            )
            c_lower = (content or "").lower()
            # 匹配关键词
            matched = sorted([w for w in q_words if w in c_lower])
            if not matched:
                # 检查标签
                try:
                    c_tags = json.loads(tags_raw) if isinstance(tags_raw, str) and tags_raw else []
                except Exception:
                    c_tags = []
                tag_set = {str(t).lower() for t in c_tags}
                matched = sorted([w for w in q_words if w in tag_set])
                if not matched:
                    continue

            # 召回评分组件
            # 1) 匹配覆盖率（匹配词 / 查询词）
            coverage = len(matched) / len(q_words)
            # 2) 重要度加权
            imp = (importance or "MEDIUM").upper()
            imp_w = {"LOW": 0.6, "MEDIUM": 1.0, "HIGH": 1.4, "CRITICAL": 1.8}.get(imp, 1.0)
            # 3) 访问频次（对数压缩）
            ac = access_count if isinstance(access_count, int) and access_count > 0 else 0
            access_w = 1.0 + min(1.0, (ac / 10.0) * 0.5)
            # 4) 时间衰减（30 天内满分，180 天内线性衰减到 0.2）
            created = created_at if isinstance(created_at, (int, float)) else now
            age_days = max(0.0, (now - created) / 86400.0)
            if age_days <= 30:
                recency = 1.0
            elif age_days <= 180:
                recency = 1.0 - (age_days - 30) / 150.0 * 0.8
            else:
                recency = 0.2
            # 5) 置顶加成
            star_bonus = 1.1 if starred else 1.0

            # 综合召回分
            score = round(coverage * 40.0 + imp_w * 20.0 + access_w * 15.0
                          + recency * 20.0, 2)
            score = round(score * star_bonus, 2)

            recalled.append({
                "memory_id": mid,
                "score": score,
                "coverage": round(coverage, 3),
                "matched_keywords": matched[:12],
                "importance": imp,
                "access_count": ac,
                "starred": bool(starred),
                "age_days": round(age_days, 1),
                "category": category or "general",
                "layer": (layer or "short_term").lower(),
                "content_preview": (content or "")[:100],
            })

        recalled.sort(key=lambda x: -x["score"])
        top_recalled = recalled[:top_k]

        return {
            "agent_id": aid,
            "query": q,
            "query_keywords": sorted(list(q_words)),
            "total_scanned": len(rows),
            "total_matched": len(recalled),
            "returned": len(top_recalled),
            "recalled": top_recalled,
            "avg_score": round(sum(r["score"] for r in top_recalled) / max(1, len(top_recalled)), 2),
        }


    def drama_pacing(self,
                     drama_id: str,
                     window: int = 3) -> Dict[str, Any]:
        """剧集节奏分析（v5.3.6 新增）

        按集/场景分析节奏分布（快/中/慢），识别拖沓段和密集段，
        给出节奏健康度评分。

        Args:
            drama_id: 短剧 ID
            window: 滑动窗口大小（场景数，1-10）

        Returns:
            节奏分布、拖沓/密集段、节奏健康度
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}
        window = max(1, min(10, int(window)))

        drow = conn.execute(
            "SELECT id, title, total_episodes FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"

        scene_rows = conn.execute(
            "SELECT id, episode, scene_number "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        ).fetchall()

        if not scene_rows:
            return {
                "drama_id": did,
                "title": title,
                "total_scenes": 0,
                "pacing_curve": [],
                "pacing_distribution": {"fast": 0, "medium": 0, "slow": 0},
                "health_score": 0.0,
            }

        # 统计每个场景的台词量与角色数
        scene_density: List[Dict[str, Any]] = []
        max_lines = 1
        for sr in scene_rows:
            sid = sr[0]
            ld = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT character_id) "
                "FROM drama_lines WHERE scene_id = ?",
                (sid,)
            ).fetchone()
            lc = ld[0] or 0
            cc = ld[1] or 0
            if lc > max_lines:
                max_lines = lc
            scene_density.append({
                "scene_id": sid,
                "episode": sr[1],
                "order": sr[2],
                "line_count": lc,
                "character_count": cc,
            })

        # 归一化密度 = 台词量占比
        for sd in scene_density:
            sd["density"] = round(sd["line_count"] / max_lines, 3)

        # 滑动窗口平均密度
        n = len(scene_density)
        pacing_curve = []
        for i, sd in enumerate(scene_density):
            lo = max(0, i - window + 1)
            seg = scene_density[lo:i + 1]
            avg_d = sum(s["density"] for s in seg) / len(seg)
            # 节奏分类
            if avg_d >= 0.6:
                pace = "fast"
            elif avg_d >= 0.3:
                pace = "medium"
            else:
                pace = "slow"
            pacing_curve.append({
                "scene_id": sd["scene_id"],
                "episode": sd["episode"],
                "order": sd["order"],
                "density": sd["density"],
                "avg_density": round(avg_d, 3),
                "pace": pace,
            })

        # 节奏分布
        dist = {"fast": 0, "medium": 0, "slow": 0}
        for p in pacing_curve:
            dist[p["pace"]] = dist.get(p["pace"], 0) + 1

        # 识别拖沓段（连续 >=3 个 slow）和密集段（连续 >=3 个 fast）
        slow_segments = []
        fast_segments = []
        cur_pace = None
        seg_start = 0
        for i, p in enumerate(pacing_curve):
            if p["pace"] != cur_pace:
                if cur_pace == "slow" and i - seg_start >= 3:
                    slow_segments.append((seg_start, i - 1))
                elif cur_pace == "fast" and i - seg_start >= 3:
                    fast_segments.append((seg_start, i - 1))
                cur_pace = p["pace"]
                seg_start = i
        # 收尾
        if cur_pace == "slow" and n - seg_start >= 3:
            slow_segments.append((seg_start, n - 1))
        elif cur_pace == "fast" and n - seg_start >= 3:
            fast_segments.append((seg_start, n - 1))

        def _seg_summary(segs):
            out = []
            for a, b in segs:
                ep_s = pacing_curve[a].get("episode")
                ep_e = pacing_curve[b].get("episode")
                out.append({
                    "from_index": a,
                    "to_index": b,
                    "length": b - a + 1,
                    "episodes": f"{ep_s}-{ep_e}" if ep_s != ep_e else str(ep_s),
                    "avg_density": round(sum(pacing_curve[i]["avg_density"] for i in range(a, b + 1)) / (b - a + 1), 3),
                })
            return out

        # 节奏健康度评分：medium 占比越高越健康
        total = n or 1
        medium_ratio = dist["medium"] / total
        fast_ratio = dist["fast"] / total
        slow_ratio = dist["slow"] / total
        # 惩罚拖沓段
        slow_penalty = min(0.3, len(slow_segments) * 0.1)
        health = round(max(0.0, min(100.0, medium_ratio * 100.0 * 1.2 + fast_ratio * 30.0 - slow_penalty * 100.0)), 1)

        # 建议洞察
        insights: List[str] = []
        if slow_ratio > 0.4:
            insights.append(f"拖沓场景占比 {slow_ratio:.0%}，建议精简低密度场景")
        if fast_ratio > 0.5:
            insights.append(f"密集场景占比 {fast_ratio:.0%}，节奏紧凑但可能疲劳")
        if medium_ratio >= 0.5:
            insights.append(f"中等节奏占比 {medium_ratio:.0%}，整体节奏稳定")
        if not insights:
            insights.append("节奏分布均衡")

        return {
            "drama_id": did,
            "title": title,
            "total_scenes": n,
            "window": window,
            "pacing_curve": pacing_curve,
            "pacing_distribution": dist,
            "slow_segments": _seg_summary(slow_segments),
            "fast_segments": _seg_summary(fast_segments),
            "health_score": health,
            "insights": insights,
        }


    def char_interaction(self,
                         drama_id: str,
                         top_k: int = 15) -> Dict[str, Any]:
        """角色互动分析（v5.3.6 新增）

        分析角色两两之间的台词互动频率、冲突度，
        构建角色互动矩阵，识别核心关系。

        Args:
            drama_id: 短剧 ID
            top_k: 返回 Top-K 互动关系（1-50）

        Returns:
            互动矩阵、Top 互动关系、核心角色识别
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}
        top_k = max(1, min(50, int(top_k)))

        drow = conn.execute(
            "SELECT id, title FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"

        # 获取所有场景（按顺序）
        scene_rows = conn.execute(
            "SELECT id, episode, scene_number "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        ).fetchall()

        if not scene_rows:
            return {
                "drama_id": did,
                "title": title,
                "total_characters": 0,
                "interactions": [],
                "matrix": {},
            }

        # 获取角色名称映射
        char_rows = conn.execute(
            "SELECT id, name FROM drama_characters WHERE drama_id = ?",
            (did,)
        ).fetchall()
        char_names = {r[0]: r[1] or "未命名" for r in char_rows}

        # 冲突词
        conflict_words = {
            "不", "别", "错", "滚", "闭嘴", "打", "杀", "死",
            "no", "not", "stop", "hate", "fight", "kill",
            "冲突", "争吵", "背叛", "欺骗", "威胁", "逼迫",
        }

        # 统计每对角色在同一场景的共现 + 台词交替
        pair_stats: Dict[Tuple[str, str], Dict[str, Any]] = {}

        for sr in scene_rows:
            sid = sr[0]
            # 获取该场景内按顺序的角色台词
            cur_l = conn.execute(
                "SELECT character_id, line_text FROM drama_lines "
                "WHERE scene_id = ? ORDER BY created_at ASC",
                (sid,)
            )
            lines = _limited_fetch(cur_l, limit=500)
            if len(lines) < 2:
                continue

            # 场景内出现的角色集合
            chars_in_scene = list(dict.fromkeys(ln[0] for ln in lines if ln[0]))
            # 两两共现计数
            for i in range(len(chars_in_scene)):
                for j in range(i + 1, len(chars_in_scene)):
                    first_char, second_char = chars_in_scene[i], chars_in_scene[j]
                    key = (first_char, second_char) if first_char <= second_char else (second_char, first_char)
                    if key not in pair_stats:
                        pair_stats[key] = {
                            "co_scenes": 0,
                            "alternations": 0,
                            "conflict_hits": 0,
                            "total_lines": 0,
                        }
                    pair_stats[key]["co_scenes"] += 1

            # 台词交替（相邻不同角色）+ 冲突词
            prev_char = None
            for ln in lines:
                cid, text = ln[0], (ln[1] or "").lower()
                if cid and prev_char and cid != prev_char:
                    key = (cid, prev_char) if cid <= prev_char else (prev_char, cid)
                    if key in pair_stats:
                        pair_stats[key]["alternations"] += 1
                # 冲突词命中（归属到该角色在场景内所有 pair）
                if cid:
                    hits = sum(1 for w in conflict_words if w in text)
                    if hits > 0:
                        for other in chars_in_scene:
                            if other == cid:
                                continue
                            key = (cid, other) if cid <= other else (other, cid)
                            if key in pair_stats:
                                pair_stats[key]["conflict_hits"] += hits
                prev_char = cid

        # 修正：重新统计 total_lines（用 pair 内 alternations 近似）
        # 并构建互动关系列表
        interactions: List[Dict[str, Any]] = []
        for (a, b), st in pair_stats.items():
            co = st["co_scenes"]
            alt = st["alternations"]
            conf = st["conflict_hits"]
            if co == 0 and alt == 0:
                continue
            # 互动强度 = 共现场景 * 1.0 + 交替 * 0.5 + 冲突 * 0.3
            strength = round(co * 1.0 + alt * 0.5 + conf * 0.3, 2)
            # 关系类型
            if conf >= 5 and conf / max(1, alt) >= 0.3:
                rel_type = "antagonist"
            elif alt >= 10:
                rel_type = "close"
            elif co >= 3:
                rel_type = "frequent"
            else:
                rel_type = "casual"
            interactions.append({
                "char_a": a,
                "char_b": b,
                "name_a": char_names.get(a, a[:8]),
                "name_b": char_names.get(b, b[:8]),
                "co_scenes": co,
                "alternations": alt,
                "conflict_hits": conf,
                "strength": strength,
                "relation_type": rel_type,
            })

        interactions.sort(key=lambda x: -x["strength"])
        top_inter = interactions[:top_k]

        # 矩阵（角色 ID -> 角色 ID -> 强度）
        matrix: Dict[str, Dict[str, float]] = {}
        for it in interactions:
            a, b, s = it["char_a"], it["char_b"], it["strength"]
            matrix.setdefault(a, {})[b] = s
            matrix.setdefault(b, {})[a] = s

        # 核心角色识别（互动强度总和 Top-3）
        char_total: Dict[str, float] = {}
        for it in interactions:
            char_total[it["char_a"]] = char_total.get(it["char_a"], 0.0) + it["strength"]
            char_total[it["char_b"]] = char_total.get(it["char_b"], 0.0) + it["strength"]
        core_chars = sorted(char_total.items(), key=lambda x: -x[1])[:3]
        core_chars_out = [
            {"character_id": cid, "name": char_names.get(cid, cid[:8]), "total_strength": round(s, 2)}
            for cid, s in core_chars
        ]

        return {
            "drama_id": did,
            "title": title,
            "total_characters": len(char_names),
            "total_pairs": len(interactions),
            "returned": len(top_inter),
            "interactions": top_inter,
            "core_characters": core_chars_out,
            "matrix_size": len(matrix),
        }


    def memory_importance(self,
                          agent_id: str,
                          days: int = 30,
                          allowed_ids: Optional[set] = None) -> Dict[str, Any]:
        """记忆重要度分析（v5.3.7 新增）

        分析 Agent 记忆的重要度分布趋势、重要度漂移、
        低估/高估记忆识别，并给出动态重评估建议。
        参考 Mem0 的动态记忆评分机制。
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.7 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, importance, access_count, created_at, category "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY created_at ASC",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)
        if allowed_ids is not None:
            rows = [row for row in rows if row[0] in allowed_ids]

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "importance_distribution": {},
                "drift_analysis": {},
                "underrated": [],
                "overrated": [],
                "re_evaluation_suggestions": [],
            }

        # 重要度分布
        imp_dist: Dict[str, int] = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}
        # 按时间段分（前半段 vs 后半段）分析漂移
        midpoint = len(rows) // 2
        first_half_imp: Dict[str, int] = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}
        second_half_imp: Dict[str, int] = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}

        underrated: List[Dict[str, Any]] = []
        overrated: List[Dict[str, Any]] = []

        for i, r in enumerate(rows):
            # v6.7.3 清理：created_at/category 解包死赋值——本聚合只用
            # id/content/importance/access_count（类型分布维度）
            mid, content, importance, access_count = r[0], r[1], r[2], r[3]
            imp = (importance or "MEDIUM").upper()
            if imp not in imp_dist:
                imp = "MEDIUM"
            imp_dist[imp] += 1

            # 漂移分析
            half = first_half_imp if i < midpoint else second_half_imp
            half[imp] += 1

            ac = access_count if isinstance(access_count, int) and access_count > 0 else 0

            # 低估记忆：高访问量但低重要度
            if ac >= 5 and imp in ("LOW", "MEDIUM"):
                underrated.append({
                    "memory_id": mid,
                    "importance": imp,
                    "access_count": ac,
                    "suggested_importance": "HIGH" if ac >= 10 else "MEDIUM",
                    "content_preview": (content or "")[:80],
                })

            # 高估记忆：高重要度但低访问量
            if imp in ("HIGH", "CRITICAL") and ac <= 1:
                overrated.append({
                    "memory_id": mid,
                    "importance": imp,
                    "access_count": ac,
                    "suggested_importance": "MEDIUM",
                    "content_preview": (content or "")[:80],
                })

        # 漂移趋势
        total_first = max(1, sum(first_half_imp.values()))
        total_second = max(1, sum(second_half_imp.values()))
        drift: Dict[str, Dict[str, Any]] = {}
        for imp_level in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
            first_ratio = first_half_imp[imp_level] / total_first
            second_ratio = second_half_imp[imp_level] / total_second
            direction = "stable"
            if second_ratio > first_ratio + 0.05:
                direction = "increasing"
            elif second_ratio < first_ratio - 0.05:
                direction = "decreasing"
            drift[imp_level] = {
                "first_half_ratio": round(first_ratio, 4),
                "second_half_ratio": round(second_ratio, 4),
                "direction": direction,
            }

        # 重评估建议
        suggestions: List[str] = []
        if len(underrated) > len(overrated):
            suggestions.append(f"发现 {len(underrated)} 条被低估的记忆（高访问低重要度），建议提升其重要度")
        if len(overrated) > 5:
            suggestions.append(f"发现 {len(overrated)} 条被高估的记忆（高重要度低访问），建议降低其重要度")
        if not suggestions:
            suggestions.append("重要度分配合理，无需大规模调整")

        underrated.sort(key=lambda x: -x["access_count"])
        overrated.sort(key=lambda x: x["access_count"])

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": len(rows),
            "importance_distribution": imp_dist,
            "drift_analysis": drift,
            "underrated": underrated[:20],
            "overrated": overrated[:20],
            "re_evaluation_suggestions": suggestions,
        }


    def memory_context(self,
                       agent_id: str,
                       query: str,
                       max_tokens: int = 4000,
                       allowed_ids: Optional[set] = None) -> Dict[str, Any]:
        """上下文记忆注入（v5.3.7 新增）

        给定查询，选择并格式化最相关的记忆以适配 token 预算。
        参考 Letta 的上下文窗口管理。
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        q = _filter_unicode_ctrl(query[:500]) if isinstance(query, str) else ""
        if not aid or not q:
            return {"error": "Agent ID 和查询文本不能为空"}
        max_tokens = max(500, min(32000, int(max_tokens)))
        now = time.time()
        since = now - 180 * 86400  # 默认回溯 180 天

        import re as _re
        q_lower = q.lower()
        q_words = set()
        for w in _re.findall(r'[a-zA-Z]{2,}', q_lower):
            q_words.add(w)
        for w in _re.findall(r'[\u4e00-\u9fff]{2,4}', q_lower):
            q_words.add(w)

        if not q_words:
            return {
                "agent_id": aid,
                "query": q,
                "context": "",
                "included_count": 0,
                "excluded_count": 0,
                "token_estimate": 0,
            }

        # v5.3.7 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, tags, category, importance, layer, "
            "created_at, access_count, starred "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)
        if allowed_ids is not None:
            rows = [row for row in rows if row[0] in allowed_ids]

        # 复用 memory_recall 评分逻辑
        scored: List[Dict[str, Any]] = []
        for r in rows:
            mid, content, tags_raw, category, importance, layer, created_at, access_count, starred = (
                r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]
            )
            c_lower = (content or "").lower()
            matched = sorted([w for w in q_words if w in c_lower])
            if not matched:
                try:
                    c_tags = json.loads(tags_raw) if isinstance(tags_raw, str) and tags_raw else []
                except Exception:
                    c_tags = []
                tag_set = {str(t).lower() for t in c_tags}
                matched = sorted([w for w in q_words if w in tag_set])
                if not matched:
                    continue

            coverage = len(matched) / len(q_words)
            imp = (importance or "MEDIUM").upper()
            imp_w = {"LOW": 0.6, "MEDIUM": 1.0, "HIGH": 1.4, "CRITICAL": 1.8}.get(imp, 1.0)
            ac = access_count if isinstance(access_count, int) and access_count > 0 else 0
            access_w = 1.0 + min(1.0, (ac / 10.0) * 0.5)
            created = created_at if isinstance(created_at, (int, float)) else now
            age_days = max(0.0, (now - created) / 86400.0)
            if age_days <= 30:
                recency = 1.0
            elif age_days <= 180:
                recency = 1.0 - (age_days - 30) / 150.0 * 0.8
            else:
                recency = 0.2
            star_bonus = 1.1 if starred else 1.0
            score = round(coverage * 40.0 + imp_w * 20.0 + access_w * 15.0
                          + recency * 20.0, 2)
            score = round(score * star_bonus, 2)

            scored.append({
                "memory_id": mid,
                "score": score,
                "content": content or "",
                "importance": imp,
                "category": category or "general",
                "layer": (layer or "short_term").lower(),
                "matched_keywords": matched[:12],
            })

        scored.sort(key=lambda x: -x["score"])

        # token 估算：每 4 字符 ≈ 1 token（粗略）
        chars_per_token = 4
        budget_chars = max_tokens * chars_per_token
        used_chars = 0
        included: List[Dict[str, Any]] = []
        excluded_count = 0

        # 预留 header 和 footer 空间
        header = f"# Agent Memory Context\nQuery: {q}\n\n"
        footer = f"\n---\n{len(scored)} memories scanned."
        budget_chars -= len(header) + len(footer)

        context_parts: List[str] = [header]
        for s in scored:
            entry_text = f"## Memory: {s['memory_id'][:8]}...\n" \
                        f"Importance: {s['importance']} | Category: {s['category']}\n" \
                        f"Content: {s['content']}\n\n"
            entry_len = len(entry_text)
            if used_chars + entry_len > budget_chars:
                excluded_count += 1
                continue
            used_chars += entry_len
            context_parts.append(entry_text)
            included.append(s)

        context_parts.append(footer)
        context_str = "".join(context_parts)
        token_estimate = len(context_str) // chars_per_token

        return {
            "agent_id": aid,
            "query": q,
            "context": context_str,
            "included_count": len(included),
            "excluded_count": excluded_count,
            "token_estimate": token_estimate,
            "max_tokens": max_tokens,
        }


    def agent_emotion(self,
                     agent_id: str,
                     days: int = 30, actor: str = "",
                     session_id: str = "", authorizer=None) -> Dict[str, Any]:
        """Agent 情感追踪（v5.3.7 新增）

        基于记忆情感的时间追踪，构建情感时间线、转换序列、
        主导情感与波动性评分。参考 Zep 的情感记忆功能。
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.7 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, importance, created_at "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY created_at ASC",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)
        if actor:
            if authorizer is None:
                rows = []
            else:
                rows = [row for row in rows
                        if authorizer(row[0], actor, session_id) is not None]

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "emotion_distribution": {},
                "dominant_emotion": "no_data",
                "volatility_score": 0.0,
            }

        # 情感关键词词典（扩展版）
        positive_words = {
            "好", "棒", "优秀", "成功", "完成", "解决", "开心", "满意", "喜欢",
            "good", "great", "excellent", "success", "happy", "love", "perfect",
            "突破", "提升", "优化", "改进", "有效", "正确", "赞同",
        }
        negative_words = {
            "坏", "差", "失败", "错误", "问题", "bug", "崩溃", "讨厌", "不满",
            "bad", "fail", "error", "broken", "crash", "hate", "wrong", "issue",
            "缺失", "丢失", "异常", "警告", "危险", "漏洞", "冲突", "阻塞",
        }
        # 情感分类
        emotion_map = {"positive": "joy", "negative": "frustration", "neutral": "calm"}

        # 按天分组
        day_emotions: Dict[str, Dict[str, int]] = {}
        emotion_dist: Dict[str, int] = {"joy": 0, "frustration": 0, "calm": 0}
        transitions: List[str] = []
        prev_emotion: Optional[str] = None

        for r in rows:
            content = (r[1] or "").lower()
            created_at = r[3] if isinstance(r[3], (int, float)) else now
            day_key = time.strftime("%Y-%m-%d", time.localtime(created_at))

            pos_hits = sum(1 for w in positive_words if w in content)
            neg_hits = sum(1 for w in negative_words if w in content)

            if pos_hits > neg_hits:
                emotion = "joy"
            elif neg_hits > pos_hits:
                emotion = "frustration"
            else:
                emotion = "calm"

            emotion_dist[emotion] += 1

            if day_key not in day_emotions:
                day_emotions[day_key] = {"joy": 0, "frustration": 0, "calm": 0}
            day_emotions[day_key][emotion] += 1

            # 转换追踪
            cur_e = emotion_map.get(emotion, emotion)
            if prev_emotion and prev_emotion != cur_e:
                transitions.append(f"{prev_emotion}→{cur_e}")
            prev_emotion = cur_e

        # 情感时间线（按天）
        timeline: List[Dict[str, Any]] = []
        for day, counts in sorted(day_emotions.items()):
            # v6.7.3 清理：total 死变量——distribution/total 输出的是原始值
            dom = max(counts, key=counts.get)
            timeline.append({
                "date": day,
                "dominant": dom,
                "distribution": counts,
                "total": sum(counts.values()),
            })

        # 主导情感
        total_mems = len(rows)
        dominant = max(emotion_dist, key=emotion_dist.get)
        if emotion_dist[dominant] == 0:
            dominant = "no_data"

        # 情感波动性评分（转换频率 / 总记忆数）
        volatility = round(min(100.0, len(transitions) / max(1, total_mems) * 100.0), 1)

        # 情感分布百分比
        emotion_pct = {
            e: round(c / total_mems, 4) if total_mems else 0
            for e, c in emotion_dist.items()
        }

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": total_mems,
            "emotion_distribution": emotion_dist,
            "emotion_percentages": emotion_pct,
            "dominant_emotion": dominant,
            "timeline": timeline,
            "transitions": transitions[:50],
            "transition_count": len(transitions),
            "volatility_score": volatility,
        }


    def drama_genre_trend(self,
                          days: int = 90) -> Dict[str, Any]:
        """短剧类型趋势分析（v5.3.7 新增）

        分析所有短剧的类型分布与流行度趋势。
        """
        conn = self._get_conn()
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.7 安全：参数化 SQL
        cur = conn.execute(
            "SELECT id, title, genre, rating, total_episodes, created_at "
            "FROM drama_series WHERE created_at >= ? "
            "ORDER BY created_at ASC",
            (since,)
        )
        rows = _limited_fetch(cur, limit=10000)

        if not rows:
            return {
                "days": days,
                "total_dramas": 0,
                "genre_distribution": {},
                "trends": {},
                "top_genre": None,
            }

        # 类型分布
        genre_counts: Dict[str, int] = {}
        genre_ratings: Dict[str, List[float]] = {}
        genre_first_half: Dict[str, int] = {}
        genre_second_half: Dict[str, int] = {}

        midpoint = len(rows) // 2

        for i, r in enumerate(rows):
            # v6.7.3 清理：title 死赋值——本函数只做类型/情感聚合，
            # 输出键为 genre 维度，不携带剧名
            genre = (r[2] or "未分类").strip()
            rating = r[3] if isinstance(r[3], (int, float)) else 0

            genre_counts[genre] = genre_counts.get(genre, 0) + 1
            genre_ratings.setdefault(genre, []).append(rating)

            if i < midpoint:
                genre_first_half[genre] = genre_first_half.get(genre, 0) + 1
            else:
                genre_second_half[genre] = genre_second_half.get(genre, 0) + 1

        # 趋势方向
        total_first = max(1, sum(genre_first_half.values()))
        total_second = max(1, sum(genre_second_half.values()))
        trends: Dict[str, Dict[str, Any]] = {}
        for genre, count in genre_counts.items():
            first_ratio = genre_first_half.get(genre, 0) / total_first
            second_ratio = genre_second_half.get(genre, 0) / total_second
            if second_ratio > first_ratio + 0.05:
                direction = "rising"
            elif second_ratio < first_ratio - 0.05:
                direction = "declining"
            else:
                direction = "stable"
            ratings = genre_ratings.get(genre, [])
            avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else 0
            trends[genre] = {
                "count": count,
                "share": round(count / len(rows), 4),
                "trend": direction,
                "avg_rating": avg_rating,
                "first_half_ratio": round(first_ratio, 4),
                "second_half_ratio": round(second_ratio, 4),
            }

        # 热门类型（按数量）
        top_genre = max(genre_counts, key=genre_counts.get) if genre_counts else None

        return {
            "days": days,
            "total_dramas": len(rows),
            "genre_distribution": genre_counts,
            "trends": trends,
            "top_genre": top_genre,
            "top_genre_count": genre_counts.get(top_genre, 0) if top_genre else 0,
        }


    def drama_binge_score(self,
                          drama_id: str) -> Dict[str, Any]:
        """追剧粘性评分（v5.3.7 新增）

        多因子加权评分：节奏健康度 25% + 平均张力 25% +
        互动密度 20% + 经典台词比 15% + 完成率 15%。
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drow = conn.execute(
            "SELECT id, title, total_episodes, rating "
            "FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"
        # v6.7.3 清理：total_eps 死变量——健康度四因子（节奏/张力/情感/
        # 收视）均不依赖总集数；保留 title 供返回体使用

        # 因子 1: 节奏健康度（复用 drama_pacing 逻辑）
        pacing_result = self.drama_pacing(did, 3)
        pacing_health = pacing_result.get("health_score", 50.0)
        pacing_health = max(0.0, min(100.0, pacing_health))

        # 因子 2: 平均场景张力（复用 scene_tension 逻辑）
        scene_rows = conn.execute(
            "SELECT id FROM drama_scenes WHERE drama_id = ?",
            (did,)
        ).fetchall()
        total_scenes = len(scene_rows)

        tension_scores: List[float] = []
        conflict_words = {
            "不", "别", "错", "滚", "闭嘴", "打", "杀", "死",
            "no", "not", "stop", "hate", "fight", "kill",
            "冲突", "争吵", "背叛", "欺骗", "威胁", "逼迫",
        }
        intensity_words = {
            "必须", "马上", "立刻", "快", "紧急", "危险",
            "终于", "竟然", "居然", "到底", "不可能",
        }

        for sr in scene_rows:
            sid = sr[0]
            lrow = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT character_id) "
                "FROM drama_lines WHERE scene_id = ?",
                (sid,)
            ).fetchone()
            lc = lrow[0] or 0
            cc = lrow[1] or 0

            lines_cur = conn.execute(
                "SELECT line_text FROM drama_lines WHERE scene_id = ?",
                (sid,)
            )
            lines = _limited_fetch(lines_cur, limit=500)

            conflict_hits = 0
            intensity_hits = 0
            for ln in lines:
                text = (ln[0] or "").lower()
                conflict_hits += sum(1 for w in conflict_words if w in text)
                intensity_hits += sum(1 for w in intensity_words if w in text)

            tension = min(100.0, lc * 5 + conflict_hits * 10 + intensity_hits * 8 + cc * 3)
            tension_scores.append(tension)

        tension_avg = round(sum(tension_scores) / len(tension_scores), 1) if tension_scores else 0.0
        tension_avg = max(0.0, min(100.0, tension_avg))

        # 因子 3: 互动密度（复用 char_interaction 逻辑简化版）
        char_rows = conn.execute(
            "SELECT id, name FROM drama_characters WHERE drama_id = ?",
            (did,)
        ).fetchall()
        total_chars = len(char_rows)

        interaction_count = 0
        if total_chars > 0 and total_scenes > 0:
            for sr in scene_rows:
                sid = sr[0]
                lcount = conn.execute(
                    "SELECT COUNT(DISTINCT character_id) FROM drama_lines WHERE scene_id = ?",
                    (sid,)
                ).fetchone()
                cc = lcount[0] if lcount and lcount[0] else 0
                if cc >= 2:
                    interaction_count += cc * (cc - 1) // 2  # C(n,2)
            interaction_density = min(100.0, (interaction_count / max(1, total_scenes)) * 20.0)
        else:
            interaction_density = 0.0

        # 因子 4: 经典台词比
        classic_count_row = conn.execute(
            "SELECT COUNT(*) FROM drama_lines WHERE drama_id = ? AND is_classic = 1",
            (did,)
        ).fetchone()
        classic_count = classic_count_row[0] if classic_count_row else 0

        total_lines_row = conn.execute(
            "SELECT COUNT(*) FROM drama_lines WHERE drama_id = ?",
            (did,)
        ).fetchone()
        total_lines = total_lines_row[0] if total_lines_row else 0

        classic_ratio = round(classic_count / total_lines * 100, 2) if total_lines > 0 else 0.0
        classic_ratio = min(100.0, classic_ratio)

        # 因子 5: 完成率（有台词的场景数 / 总场景数）
        scenes_with_lines = 0
        for sr in scene_rows:
            sid = sr[0]
            lc = conn.execute(
                "SELECT COUNT(*) FROM drama_lines WHERE scene_id = ?",
                (sid,)
            ).fetchone()
            if lc and lc[0] > 0:
                scenes_with_lines += 1
        completion_rate = round(scenes_with_lines / max(1, total_scenes) * 100, 2) if total_scenes > 0 else 0.0

        # 加权总分
        binge_score = round(
            pacing_health * 0.25 +
            tension_avg * 0.25 +
            interaction_density * 0.20 +
            classic_ratio * 0.15 +
            completion_rate * 0.15,
            1
        )
        binge_score = max(0.0, min(100.0, binge_score))

        # 评级
        if binge_score >= 80:
            rating_label = "extreme"
            recommendation = "极度推荐：追剧粘性极高，大概率一口气看完"
        elif binge_score >= 60:
            rating_label = "high"
            recommendation = "高度推荐：节奏紧凑，角色互动丰富，值得追看"
        elif binge_score >= 40:
            rating_label = "medium"
            recommendation = "中等推荐：有一定吸引力，但存在拖沓或互动不足"
        else:
            rating_label = "low"
            recommendation = "低度推荐：追剧粘性较低，可能需要优化节奏和角色互动"

        return {
            "drama_id": did,
            "title": title,
            "binge_score": binge_score,
            "rating": rating_label,
            "recommendation": recommendation,
            "factors": {
                "pacing_health": {"score": round(pacing_health, 1), "weight": 0.25, "contribution": round(pacing_health * 0.25, 1)},
                "tension_avg": {"score": round(tension_avg, 1), "weight": 0.25, "contribution": round(tension_avg * 0.25, 1)},
                "interaction_density": {"score": round(interaction_density, 1), "weight": 0.20, "contribution": round(interaction_density * 0.20, 1)},
                "classic_ratio": {"score": round(classic_ratio, 2), "weight": 0.15, "contribution": round(classic_ratio * 0.15, 2)},
                "completion_rate": {"score": round(completion_rate, 2), "weight": 0.15, "contribution": round(completion_rate * 0.15, 2)},
            },
            "total_scenes": total_scenes,
            "total_characters": total_chars,
            "total_lines": total_lines,
            "classic_lines": classic_count,
        }


    def char_relationship(self,
                           drama_id: str,
                           char1_id: str,
                           char2_id: str) -> Dict[str, Any]:
        """角色关系深度分析（v5.3.7 新增）

        分析两个特定角色之间的关系。
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        c1 = _filter_unicode_ctrl(char1_id[:64]) if isinstance(char1_id, str) and char1_id else ""
        c2 = _filter_unicode_ctrl(char2_id[:64]) if isinstance(char2_id, str) and char2_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}
        if not c1 or not c2:
            return {"error": "角色 ID 不能为空"}
        if c1 == c2:
            return {"error": "两个角色 ID 不能相同"}

        drow = conn.execute(
            "SELECT id, title FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"

        # 获取角色名称
        ch1_row = conn.execute(
            "SELECT name FROM drama_characters WHERE id = ? AND drama_id = ?",
            (c1, did)
        ).fetchone()
        ch2_row = conn.execute(
            "SELECT name FROM drama_characters WHERE id = ? AND drama_id = ?",
            (c2, did)
        ).fetchone()
        name1 = (ch1_row[0] if ch1_row else "角色1") or "角色1"
        name2 = (ch2_row[0] if ch2_row else "角色2") or "角色2"

        # 获取所有场景
        scene_rows = conn.execute(
            "SELECT id, episode, scene_number FROM drama_scenes "
            "WHERE drama_id = ? ORDER BY episode ASC, scene_number ASC",
            (did,)
        ).fetchall()

        if not scene_rows:
            return {
                "drama_id": did,
                "title": title,
                "char1_id": c1,
                "char2_id": c2,
                "name1": name1,
                "name2": name2,
                "relationship_type": "stranger",
                "interaction_count": 0,
                "relationship_strength": 0.0,
            }

        # 冲突词
        conflict_words = {
            "不", "别", "错", "滚", "闭嘴", "打", "杀", "死",
            "no", "not", "stop", "hate", "fight", "kill",
            "冲突", "争吵", "背叛", "欺骗", "威胁", "逼迫",
        }
        # 情感词
        positive_words = {
            "好", "棒", "喜欢", "爱", "开心", "满意", "谢谢", "感谢",
            "good", "love", "happy", "thanks", "great", "perfect",
        }
        negative_words = {
            "坏", "差", "恨", "讨厌", "滚", "走开", "不",
            "bad", "hate", "go away", "wrong", "stupid",
        }

        co_scenes = 0
        total_alternations = 0
        total_conflict = 0
        total_positive = 0
        total_negative = 0
        key_scenes: List[Dict[str, Any]] = []
        emotion_progression: List[Dict[str, Any]] = []

        for sr in scene_rows:
            sid = sr[0]
            episode = sr[1]
            scene_number = sr[2]

            # 获取该场景中两个角色的台词
            cur_l = conn.execute(
                "SELECT character_id, line_text FROM drama_lines "
                "WHERE scene_id = ? ORDER BY created_at ASC",
                (sid,)
            )
            lines = _limited_fetch(cur_l, limit=500)

            # 检查是否两个角色都在该场景中
            char1_lines = [ln for ln in lines if ln[0] == c1]
            char2_lines = [ln for ln in lines if ln[0] == c2]

            if not char1_lines and not char2_lines:
                continue

            co_scenes += 1

            # 统计交替次数
            alternations = 0
            prev_char = None
            for ln in lines:
                cid = ln[0]
                if cid in (c1, c2):
                    if prev_char and prev_char != cid:
                        alternations += 1
                    prev_char = cid
            total_alternations += alternations

            # 统计冲突/情感词
            scene_conflict = 0
            scene_positive = 0
            scene_negative = 0
            for ln in char1_lines + char2_lines:
                text = (ln[1] or "").lower()
                scene_conflict += sum(1 for w in conflict_words if w in text)
                scene_positive += sum(1 for w in positive_words if w in text)
                scene_negative += sum(1 for w in negative_words if w in text)
            total_conflict += scene_conflict
            total_positive += scene_positive
            total_negative += scene_negative

            # 情感方向
            if scene_positive > scene_negative:
                emotion = "positive"
            elif scene_negative > scene_positive:
                emotion = "negative"
            else:
                emotion = "neutral"
            emotion_progression.append({
                "episode": episode,
                "scene": scene_number,
                "emotion": emotion,
                "alternations": alternations,
            })

            # 关键场景（高交替或高冲突）
            if alternations >= 5 or scene_conflict >= 3:
                key_scenes.append({
                    "episode": episode,
                    "scene_number": scene_number,
                    "alternations": alternations,
                    "conflict_hits": scene_conflict,
                    "emotion": emotion,
                })

        # 关系类型判定
        if co_scenes == 0:
            rel_type = "stranger"
            rel_strength = 0.0
        else:
            conflict_ratio = total_conflict / max(1, total_alternations)
            positive_ratio = total_positive / max(1, total_alternations)

            if conflict_ratio >= 0.3:
                rel_type = "rival"
            elif positive_ratio >= 0.25 and total_positive > total_negative:
                rel_type = "romance"
            elif total_alternations >= 10 and conflict_ratio < 0.15:
                rel_type = "ally"
            elif co_scenes >= 3 and total_alternations < 3:
                rel_type = "family"
            elif total_alternations >= 5 and positive_ratio >= 0.1:
                rel_type = "mentor"
            else:
                rel_type = "stranger"

            # 关系强度
            rel_strength = round(
                co_scenes * 1.0 +
                total_alternations * 0.5 +
                total_conflict * 0.3 +
                (total_positive + total_negative) * 0.2,
                2
            )

        # 冲突水平
        if total_conflict == 0:
            conflict_level = "none"
        elif total_conflict < 5:
            conflict_level = "low"
        elif total_conflict < 15:
            conflict_level = "moderate"
        else:
            conflict_level = "high"

        # 情感弧线
        emotion_arc = "stable"
        if len(emotion_progression) >= 2:
            first_emotions = [e["emotion"] for e in emotion_progression[:len(emotion_progression)//2]]
            last_emotions = [e["emotion"] for e in emotion_progression[len(emotion_progression)//2:]]
            first_dom = max(set(first_emotions), key=first_emotions.count) if first_emotions else "neutral"
            last_dom = max(set(last_emotions), key=last_emotions.count) if last_emotions else "neutral"
            if first_dom != last_dom:
                emotion_arc = f"{first_dom}→{last_dom}"
            else:
                emotion_arc = f"stable ({first_dom})"

        return {
            "drama_id": did,
            "title": title,
            "char1_id": c1,
            "char2_id": c2,
            "name1": name1,
            "name2": name2,
            "relationship_type": rel_type,
            "interaction_count": co_scenes,
            "total_alternations": total_alternations,
            "conflict_level": conflict_level,
            "conflict_hits": total_conflict,
            "positive_hits": total_positive,
            "negative_hits": total_negative,
            "emotion_arc": emotion_arc,
            "key_scenes": key_scenes[:20],
            "relationship_strength": rel_strength,
            "emotion_progression": emotion_progression[:30],
        }


    def memory_reflection(self,
                          agent_id: str,
                          days: int = 30,
                          allowed_ids: Optional[set] = None) -> Dict[str, Any]:
        """记忆反思（v5.4.1 新增）

        对时间窗口内的记忆做元认知反思：聚合主题分布、情感基调、
        关键经验教训与注意力焦点漂移，生成结构化反思报告与建议。
        参考 Generative Agents 的 reflection 机制。
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}
        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.4.1 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, category, tags, importance, access_count, "
            "starred, created_at "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY created_at ASC",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)
        if allowed_ids is not None:
            rows = [row for row in rows if row[0] in allowed_ids]

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "top_categories": [],
                "top_tags": [],
                "importance_distribution": {},
                "emotional_tone": {"dominant": "no_data"},
                "key_lessons": [],
                "focus_shift": {"changed": False},
                "recurring_themes": [],
                "reflection_summary": "窗口内无记忆可供反思。",
                "suggestions": [],
            }

        # 分布统计
        cat_counts: Dict[str, int] = {}
        tag_counts: Dict[str, int] = {}
        imp_dist: Dict[str, int] = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}
        first_half_cats: Dict[str, int] = {}
        second_half_cats: Dict[str, int] = {}
        midpoint = len(rows) // 2

        positive_words = {
            "好", "棒", "优秀", "成功", "完成", "解决", "开心", "满意", "喜欢",
            "good", "great", "excellent", "success", "happy", "love", "perfect",
            "突破", "提升", "优化", "改进", "有效", "正确", "赞同",
        }
        negative_words = {
            "坏", "差", "失败", "错误", "问题", "bug", "崩溃", "讨厌", "不满",
            "bad", "fail", "error", "broken", "crash", "hate", "wrong", "issue",
            "缺失", "丢失", "异常", "警告", "危险", "漏洞", "冲突", "阻塞",
        }
        tone_counts = {"positive": 0, "negative": 0, "neutral": 0}

        lessons: List[Dict[str, Any]] = []

        for i, r in enumerate(rows):
            # v6.7.3 清理：created_at 解包死赋值——经验清单按类目/标签/
            # 重要度聚合，时间维度不出现在输出里
            mid, content, category, tags_raw, importance, access_count, starred = (
                r[0], r[1], r[2], r[3], r[4], r[5], r[6]
            )
            cat = (category or "general").strip() or "general"
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            half = first_half_cats if i < midpoint else second_half_cats
            half[cat] = half.get(cat, 0) + 1

            try:
                c_tags = json.loads(tags_raw) if isinstance(tags_raw, str) and tags_raw else []
            except Exception:
                c_tags = []
            for t in c_tags:
                tk = str(t).strip().lower()
                if tk:
                    tag_counts[tk] = tag_counts.get(tk, 0) + 1

            imp = (importance or "MEDIUM").upper()
            if imp not in imp_dist:
                imp = "MEDIUM"
            imp_dist[imp] += 1

            # 情感基调
            c_lower = (content or "").lower()
            pos_hits = sum(1 for w in positive_words if w in c_lower)
            neg_hits = sum(1 for w in negative_words if w in c_lower)
            if pos_hits > neg_hits:
                tone_counts["positive"] += 1
            elif neg_hits > pos_hits:
                tone_counts["negative"] += 1
            else:
                tone_counts["neutral"] += 1

            # 关键经验候选：重要度权重 * 访问活跃度 + 星标加成
            imp_w = {"LOW": 0.5, "MEDIUM": 1.0, "HIGH": 1.6, "CRITICAL": 2.2}.get(imp, 1.0)
            ac = access_count if isinstance(access_count, int) and access_count > 0 else 0
            lesson_score = round(imp_w * 10.0 + min(ac, 10) * 1.5 + (5.0 if starred else 0.0), 2)
            lessons.append({
                "memory_id": mid,
                "score": lesson_score,
                "importance": imp,
                "access_count": ac,
                "content_preview": (content or "")[:100],
            })

        total = len(rows)
        top_categories = [
            {"category": k, "count": v, "share": round(v / total, 4)}
            for k, v in sorted(cat_counts.items(), key=lambda x: -x[1])[:5]
        ]
        top_tags = [
            {"tag": k, "count": v}
            for k, v in sorted(tag_counts.items(), key=lambda x: -x[1])[:10]
        ]
        recurring_themes = [k for k, v in tag_counts.items() if v >= 3][:10]

        dominant_tone = max(tone_counts, key=tone_counts.get)
        if tone_counts[dominant_tone] == 0:
            dominant_tone = "no_data"

        lessons.sort(key=lambda x: -x["score"])
        key_lessons = lessons[:5]

        # 焦点漂移：前半段 vs 后半段的主导分类
        def _dominant(d: Dict[str, int]) -> Optional[str]:
            if not d:
                return None
            return max(d.items(), key=lambda x: x[1])[0]

        first_dom = _dominant(first_half_cats)
        second_dom = _dominant(second_half_cats)
        focus_changed = bool(first_dom and second_dom and first_dom != second_dom)

        # 反思摘要
        cat_brief = "、".join([t["category"] for t in top_categories[:3]]) or "无"
        tag_brief = "、".join(recurring_themes[:3]) or "无明显主题"
        summary_parts = [
            f"过去 {days} 天共沉淀 {total} 条记忆，主要集中在：{cat_brief}。",
            f"反复出现的主题：{tag_brief}。",
            f"整体情感基调为 {dominant_tone}。",
        ]
        if focus_changed:
            summary_parts.append(f"注意力焦点已从「{first_dom}」转移到「{second_dom}」。")
        else:
            summary_parts.append("注意力焦点保持稳定。")
        reflection_summary = " ".join(summary_parts)

        suggestions: List[str] = []
        if focus_changed:
            suggestions.append(f"焦点从「{first_dom}」转向「{second_dom}」，建议回顾旧焦点下是否有未完结事项")
        if tone_counts["negative"] > total * 0.4:
            suggestions.append("负面记忆占比偏高，建议对高频负面对主题做一次根因反思")
        if key_lessons:
            suggestions.append("建议将 Top 关键经验固化为长期记忆或技能模板，避免随时间衰减")
        if not suggestions:
            suggestions.append("记忆结构健康，保持当前节奏即可")

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": total,
            "top_categories": top_categories,
            "top_tags": top_tags,
            "importance_distribution": imp_dist,
            "emotional_tone": {
                **tone_counts,
                "dominant": dominant_tone,
            },
            "key_lessons": key_lessons,
            "focus_shift": {
                "changed": focus_changed,
                "from": first_dom,
                "to": second_dom,
            },
            "recurring_themes": recurring_themes,
            "reflection_summary": reflection_summary,
            "suggestions": suggestions,
        }


    def memory_lineage(self, memory_id: str) -> Dict[str, Any]:
        """记忆血缘/溯源追踪（v5.4.1 新增）

        追踪单条记忆的完整来源脉络：基础快照、版本历史、
        关联链接（出/入）、审计事件与生命周期时间线。
        """
        conn = self._get_conn()
        mid = _filter_unicode_ctrl(memory_id[:64]) if isinstance(memory_id, str) and memory_id else ""
        if not mid:
            return {"error": "记忆 ID 不能为空"}

        row = conn.execute(
            "SELECT id, content, category, importance, layer, created_at, "
            "updated_at, last_accessed_at, access_count, starred, pinned, "
            "source_agent, source_session "
            "FROM memories WHERE id = ?",
            (mid,)
        ).fetchone()
        if not row:
            return {"error": "记忆不存在", "memory_id": mid}

        (rid, content, category, importance, layer, created_at,
         updated_at, last_accessed_at, access_count, starred, pinned,
         source_agent, source_session) = row

        now = time.time()
        created = created_at if isinstance(created_at, (int, float)) else now
        age_days = round(max(0.0, (now - created) / 86400.0), 2)

        # 版本历史
        vrows = conn.execute(
            "SELECT version_number, actor, changed_at, content "
            "FROM memory_versions WHERE memory_id = ? "
            "ORDER BY version_number ASC",
            (mid,)
        )
        versions = [
            {
                "version_number": v[0],
                "actor": v[1] or "",
                "changed_at": v[2],
                "content_preview": (v[3] or "")[:100],
            }
            for v in _limited_fetch(vrows, limit=200)
        ]

        # 关联链接（出/入）
        orows = conn.execute(
            "SELECT id, target_id, link_type, note, created_at "
            "FROM memory_links WHERE source_id = ? ORDER BY created_at ASC",
            (mid,)
        )
        links_out = [
            {"link_id": o[0], "target_id": o[1], "link_type": o[2] or "related",
             "note": o[3] or "", "created_at": o[4]}
            for o in _limited_fetch(orows, limit=200)
        ]
        irows = conn.execute(
            "SELECT id, source_id, link_type, note, created_at "
            "FROM memory_links WHERE target_id = ? ORDER BY created_at ASC",
            (mid,)
        )
        links_in = [
            {"link_id": i[0], "source_id": i[1], "link_type": i[2] or "related",
             "note": i[3] or "", "created_at": i[4]}
            for i in _limited_fetch(irows, limit=200)
        ]

        # 审计事件（最近 50 条）
        arows = conn.execute(
            "SELECT action, actor, timestamp, details "
            "FROM audit_log WHERE memory_id = ? "
            "ORDER BY timestamp DESC LIMIT 50",
            (mid,)
        )
        audit_events = [
            {"action": a[0] or "", "actor": a[1] or "",
             "timestamp": a[2], "details": a[3] or "{}"}
            for a in arows.fetchall()
        ]

        # 生命周期时间线
        timeline: List[Dict[str, Any]] = [
            {"event": "created", "timestamp": created,
             "description": "记忆创建"}
        ]
        for v in versions:
            timeline.append({
                "event": "version",
                "timestamp": v["changed_at"],
                "description": f"更新到 v{v['version_number']}"
                               + (f"（by {v['actor']}）" if v["actor"] else ""),
            })
        if isinstance(last_accessed_at, (int, float)) and last_accessed_at > created:
            timeline.append({
                "event": "last_accessed",
                "timestamp": last_accessed_at,
                "description": "最近一次访问",
            })
        timeline.sort(key=lambda x: x["timestamp"] if isinstance(x["timestamp"], (int, float)) else 0)

        return {
            "memory_id": rid,
            "basic": {
                "content_preview": (content or "")[:120],
                "category": category or "general",
                "importance": importance or "MEDIUM",
                "layer": layer or "short_term",
                "source_agent": source_agent or "",
                "source_session": source_session or "",
                "starred": bool(starred),
                "pinned": bool(pinned),
                "access_count": access_count or 0,
            },
            "stats": {
                "age_days": age_days,
                "version_count": len(versions),
                "link_count_out": len(links_out),
                "link_count_in": len(links_in),
                "audit_event_count": len(audit_events),
            },
            "versions": versions,
            "links_out": links_out,
            "links_in": links_in,
            "audit_events": audit_events,
            "lifecycle_timeline": timeline,
        }


    def memory_reinforce(self,
                         agent_id: str,
                         days: int = 90,
                         limit: int = 10,
                         allowed_ids: Optional[set] = None) -> Dict[str, Any]:
        """记忆强化候选（v5.4.1 新增）

        前瞻性识别「高价值但正在衰减」的记忆：综合重要度、星标、
        访问活跃度、记忆强度与遗忘分数，输出强化候选排序、
        每条候选的原因与推荐动作（复习/提权/合并观察）。
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}
        days = max(1, min(365, int(days)))
        limit = max(1, min(50, int(limit)))
        now = time.time()
        since = now - days * 86400

        # v5.4.1 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, importance, starred, strength, "
            "forgetting_score, last_accessed_at, access_count, category "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)
        if allowed_ids is not None:
            rows = [row for row in rows if row[0] in allowed_ids]

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_scanned": 0,
                "candidates": [],
                "summary": "窗口内无记忆，无需强化。",
            }

        candidates: List[Dict[str, Any]] = []
        for r in rows:
            (mid, content, importance, starred, strength,
             forgetting_score, last_accessed_at, access_count, category) = r

            imp = (importance or "MEDIUM").upper()
            if imp not in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
                imp = "MEDIUM"
            imp_w = {"LOW": 0.5, "MEDIUM": 1.0, "HIGH": 1.6, "CRITICAL": 2.2}[imp]
            ac = access_count if isinstance(access_count, int) and access_count > 0 else 0
            is_starred = bool(starred)

            # 价值分：重要度 + 星标 + 历史活跃度
            value_score = min(100.0, imp_w * 30.0 + (15.0 if is_starred else 0.0)
                              + min(ac, 10) * 2.0)

            # 风险分：闲置时长 + 遗忘分数 + 强度衰减
            last_acc = last_accessed_at if isinstance(last_accessed_at, (int, float)) else now
            days_idle = max(0.0, (now - last_acc) / 86400.0)
            fs = forgetting_score if isinstance(forgetting_score, (int, float)) else 0.0
            fs = max(0.0, min(100.0, float(fs)))
            st = strength if isinstance(strength, (int, float)) else 1.0
            weakness = max(0.0, 1.0 - min(1.0, float(st)))
            risk_score = min(100.0, (days_idle / float(days)) * 50.0
                             + fs * 0.3 + weakness * 20.0)

            reinforce_score = round(value_score * 0.5 + risk_score * 0.5, 1)

            reasons: List[str] = []
            if imp in ("HIGH", "CRITICAL"):
                reasons.append(f"重要度为 {imp}，属于高价值记忆")
            if is_starred:
                reasons.append("已被星标标记")
            if days_idle >= days * 0.5:
                reasons.append(f"已闲置 {round(days_idle, 1)} 天，超过窗口一半")
            if fs >= 40.0:
                reasons.append(f"遗忘分数偏高（{round(fs, 1)}）")
            if weakness > 0.2:
                reasons.append(f"记忆强度衰减至 {round(st, 2)}")
            if ac >= 5:
                reasons.append(f"历史访问活跃（{ac} 次），遗忘损失大")
            if not reasons:
                reasons.append("综合评分进入候选区间")

            # 推荐动作
            if is_starred or imp == "CRITICAL":
                action = "priority_review"
            elif imp in ("LOW", "MEDIUM") and ac >= 5:
                action = "promote_importance"
            elif days_idle >= days * 0.6:
                action = "schedule_review"
            else:
                action = "keep_monitoring"

            candidates.append({
                "memory_id": mid,
                "content_preview": (content or "")[:80],
                "category": category or "general",
                "importance": imp,
                "starred": is_starred,
                "days_idle": round(days_idle, 1),
                "value_score": round(value_score, 1),
                "risk_score": round(risk_score, 1),
                "reinforce_score": reinforce_score,
                "reasons": reasons,
                "recommended_action": action,
            })

        candidates.sort(key=lambda x: -x["reinforce_score"])
        top = candidates[:limit]

        action_counts: Dict[str, int] = {}
        for t in top:
            action_counts[t["recommended_action"]] = action_counts.get(t["recommended_action"], 0) + 1
        summary_parts = [f"扫描 {len(rows)} 条记忆，识别出 {len(top)} 条强化候选。"]
        if action_counts.get("priority_review"):
            summary_parts.append(f"{action_counts['priority_review']} 条建议优先复习。")
        if action_counts.get("schedule_review"):
            summary_parts.append(f"{action_counts['schedule_review']} 条建议创建复习计划。")
        if action_counts.get("promote_importance"):
            summary_parts.append(f"{action_counts['promote_importance']} 条被低估，建议提升重要度。")

        return {
            "agent_id": aid,
            "days": days,
            "total_scanned": len(rows),
            "candidates": top,
            "action_distribution": action_counts,
            "summary": " ".join(summary_parts),
        }


    def drama_plot_thread(self, drama_id: str) -> Dict[str, Any]:
        """剧情线索/伏笔追踪（v5.4.1 新增）

        从场景与台词中识别「埋设伏笔（setup）」与「揭示回收（payoff）」
        标记，按时间顺序贪心匹配，输出全部线索、未回收的开放式
        线索与回收率，辅助编剧检查伏笔闭环。
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drow = conn.execute(
            "SELECT id, title FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"

        srows = conn.execute(
            "SELECT id, episode, scene_number, title, content, tags "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        )
        scenes = _limited_fetch(srows, limit=5000)

        if not scenes:
            return {
                "drama_id": did,
                "title": title,
                "total_scenes": 0,
                "threads": [],
                "open_count": 0,
                "resolved_count": 0,
                "resolution_rate": 0.0,
                "suggestions": ["暂无场景数据，无法进行线索追踪。"],
            }

        setup_words = {
            "伏笔", "暗示", "预言", "约定", "秘密", "谜", "埋下", "线索",
            "信物", "悬念", "setup", "foreshadow", "promise", "secret",
            "clue", "mystery",
        }
        payoff_words = {
            "真相", "揭晓", "实现", "应验", "解开", "发现", "原来", "竟然",
            "终于", "回收", "payoff", "reveal", "truth", "finally",
        }

        # 预取每个场景的台词文本（一次查询，按 scene_id 分组）
        lrows = conn.execute(
            "SELECT scene_id, line_text, tags FROM drama_lines WHERE drama_id = ?",
            (did,)
        )
        scene_lines: Dict[str, List[str]] = {}
        for ln in _limited_fetch(lrows, limit=10000):
            sid = ln[0] or ""
            scene_lines.setdefault(sid, []).append(ln[1] or "")
            if ln[2]:
                scene_lines[sid].append(ln[2])

        def _match_words(text: str, words) -> List[str]:
            t = text.lower()
            return sorted({w for w in words if w in t})

        open_threads: List[Dict[str, Any]] = []
        threads: List[Dict[str, Any]] = []
        thread_seq = 0

        for s in scenes:
            # v6.7.3 清理：scene_number 解包死赋值——剧情线输出以
            # episode 定位，场景序号不进入 threads/open_threads
            sid, episode, s_title, s_content, s_tags = (
                s[0], s[1] or 0, s[3] or "", s[4] or "", s[5] or ""
            )
            text_blob = " ".join(
                [s_title, s_content, s_tags] + scene_lines.get(sid, [])
            )
            setup_hits = _match_words(text_blob, setup_words)
            payoff_hits = _match_words(text_blob, payoff_words)

            # 先回收（payoff 只回收更早埋设的线索）
            if payoff_hits and open_threads:
                th = open_threads.pop(0)
                th["status"] = "resolved"
                th["payoff_episode"] = episode
                th["payoff_scene_id"] = sid
                th["payoff_markers"] = payoff_hits

            # 再埋设
            if setup_hits:
                thread_seq += 1
                thread = {
                    "thread_id": f"T{thread_seq}",
                    "name": s_title or setup_hits[0],
                    "setup_episode": episode,
                    "setup_scene_id": sid,
                    "markers": setup_hits,
                    "status": "open",
                    "payoff_episode": None,
                    "payoff_scene_id": None,
                }
                threads.append(thread)
                open_threads.append(thread)

        resolved_count = sum(1 for t in threads if t["status"] == "resolved")
        open_count = len(threads) - resolved_count
        resolution_rate = round(resolved_count / len(threads) * 100, 2) if threads else 0.0

        suggestions: List[str] = []
        if open_count > 0:
            open_eps = [t["setup_episode"] for t in threads if t["status"] == "open"]
            suggestions.append(
                f"有 {open_count} 条伏笔尚未回收（最早埋设于第 {min(open_eps)} 集），建议尽快安排回收"
            )
        if threads and resolution_rate < 50.0:
            suggestions.append("伏笔回收率低于 50%，观众可能产生'挖坑不填'的负面体验")
        if not threads:
            suggestions.append("未检测到明显伏笔标记，可增加悬念/伏笔以提升追剧粘性")
        elif resolution_rate >= 80.0:
            suggestions.append("伏笔闭环良好，剧情完整度高")

        return {
            "drama_id": did,
            "title": title,
            "total_scenes": len(scenes),
            "threads": threads[:50],
            "open_count": open_count,
            "resolved_count": resolved_count,
            "resolution_rate": resolution_rate,
            "suggestions": suggestions,
        }
