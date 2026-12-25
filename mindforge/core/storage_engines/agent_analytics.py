"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    AuditRecord,
    Dict,
    List,
    Optional,
    Path,
    Tuple,
    _escape_like,
    _filter_unicode_ctrl,
    _limited_fetch,
    _rate_limiter,
    _safe_json_loads,
    _safe_path,
    datetime,
    json,
    logger,
    os,
    sqlite3,
    time,
    timezone,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class AgentAnalyticsMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def agent_diff_memories(self,
                            agent_id: str,
                            days_a: int = 7,
                            days_b: int = 1) -> Dict[str, Any]:
        """对比同一 Agent 在不同时间段的记忆差异（v5.3.2 新增）

        Args:
            agent_id: Agent ID
            days_a: 时间段 A 回溯天数（较早，如 7 天前至今）
            days_b: 时间段 B 回溯天数（较近，如 1 天前至今）

        Returns:
            差异报告字典
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days_a = max(1, min(3650, int(days_a)))
        days_b = max(1, min(3650, int(days_b)))
        if days_b > days_a:
            days_a, days_b = days_b, days_a

        now = __import__("time").time()
        ts_a = now - days_a * 86400
        ts_b = now - days_b * 86400

        # v5.3.2 安全加固：参数化 SQL
        # A 时间段（从 ts_a 到 ts_b 的增量）
        period_a_rows = conn.execute(
            "SELECT id, content, category, importance, created_at FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? AND created_at < ?",
            (aid, ts_a, ts_b)
        ).fetchall()

        # B 时间段（从 ts_b 到现在）
        period_b_rows = conn.execute(
            "SELECT id, content, category, importance, created_at FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, ts_b)
        ).fetchall()

        # 分类聚合
        def _agg(rows):
            cats = {}
            imp_sum = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}
            for r in rows:
                cat = r[2] or "general"
                cats[cat] = cats.get(cat, 0) + 1
                imp = r[3] or "MEDIUM"
                imp_sum[imp] = imp_sum.get(imp, 0) + 1
            return {"count": len(rows), "by_category": cats, "by_importance": imp_sum}

        period_a = _agg(period_a_rows)
        period_b = _agg(period_b_rows)

        # 分类差集
        cats_a = set(period_a["by_category"].keys())
        cats_b = set(period_b["by_category"].keys())
        new_cats = sorted(cats_b - cats_a)
        dropped_cats = sorted(cats_a - cats_b)

        return {
            "agent_id": aid,
            "period_a": {"days": days_a, **period_a, "time_range": f"[{days_a}天前 ~ {days_b}天前)"},
            "period_b": {"days": days_b, **period_b, "time_range": f"[{days_b}天前 ~ 现在]"},
            "new_categories": new_cats,
            "dropped_categories": dropped_cats,
            "total_diff": period_b["count"] - period_a["count"],
        }


    def agent_purge(self,
                    agent_id: str,
                    actor: str = "system",
                    session_id: str = "",
                    dry_run: bool = True) -> Dict[str, Any]:
        """清空指定 Agent 的全部记忆（v5.3.2 新增，高危操作）

        v5.3.3 安全加固：添加频率限制，防止暴力清空攻击。

        Args:
            agent_id: 目标 Agent ID
            actor: 操作者（审计日志）
            session_id: 会话 ID
            dry_run: True=仅预览，False=实际执行

        Returns:
            清理结果字典
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        # v5.3.3 安全加固：频率限制，实际执行时每分钟最多 3 次
        if not dry_run:
            rate_key = f"purge:{aid}"
            if not _rate_limiter.check(rate_key, max_calls=3, window_seconds=60):
                return {"error": "操作过于频繁，请 60 秒后重试（频率限制）"}

        # 找出所有目标记忆（含软删除也一并清，因为是 purge）
        # v6.1.2 修复：补充 content/category/tags，FTS contentless 删除
        # 必须提供与原索引一致的值——空值会留下孤儿词条，rowid 被新记忆
        # 复用后搜索旧词会错误命中新记忆（搜索串台）
        rows = conn.execute(
            "SELECT id, rowid, content, category, tags FROM memories WHERE source_agent = ?",
            (aid,)
        ).fetchall()

        total = len(rows)
        if total == 0:
            return {"agent_id": aid, "total_found": 0, "purged": 0, "dry_run": dry_run}

        if dry_run:
            # 预览各分类数量
            cat_stats = {}
            for r in conn.execute(
                "SELECT category, COUNT(*) FROM memories WHERE source_agent = ? GROUP BY category",
                (aid,)
            ).fetchall():
                cat_stats[r[0] or "general"] = r[1]
            return {
                "agent_id": aid,
                "total_found": total,
                "by_category": cat_stats,
                "purged": 0,
                "dry_run": True,
                "note": "加 --force 参数执行实际删除",
            }

        # 实际删除（v5.3.2 安全：批量 id 列表参数化）
        ids = [r[0] for r in rows]
        placeholders = ",".join(["?"] * len(ids))

        # 清理关联表：memory_versions、memory_links、memory_notes（以记忆 id 为外键）
        # v6.1.2 修复：补充 review_schedules、memory_embeddings 级联清理
        for table, col in [("memory_versions", "memory_id"),
                           ("review_schedules", "memory_id"),
                           ("memory_links", "source_id"),
                           ("memory_links", "target_id"),
                           ("memory_notes", "memory_id"),
                           ("memory_embeddings", "memory_id")]:
            try:
                conn.execute(
                    f"DELETE FROM {table} WHERE {col} IN ({placeholders})", ids
                )
            except Exception as _child_err:
                logger.warning("清理 Agent 记忆关联表 %s 失败: %s",
                               table, _child_err)
        # v6.1.2 修复：补充图谱关系清理
        self._purge_graph_relations(conn, ids)

        # 清理 FTS（contentless FTS5 特殊语法）
        # v6.1.2 修复：必须用与原索引一致的真实值，不能用空值
        for row in rows:
            try:
                conn.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, content, category, tags) "
                    "VALUES('delete', ?, ?, ?, ?)",
                    (row[1], row[2] or "", row[3] or "", row[4] or "[]")
                )
            except Exception:
                logger.warning("FTS operation failed", exc_info=True)

        conn.execute(f"DELETE FROM memories WHERE id IN ({placeholders})", ids)

        # v5.4.2 修复：改走 _add_audit，享受 fail-closed 保护（审计失败时拒绝操作）
        self._add_audit(
            action="agent_purge",
            memory_id=aid,
            actor=actor,
            session_id=session_id,
            privacy_level="INTERNAL",
            details={"agent_id": aid, "count": total},
        )

        conn.commit()
        return {"agent_id": aid, "total_found": total, "purged": total, "dry_run": False}


    def drama_update_progress(self,
                               drama_id: str,
                               current_episode: int,
                               status: Optional[str] = None,
                               user_rating: Optional[float] = None,
                               actor: str = "system") -> Dict[str, Any]:
        """更新短剧观看进度（v5.3.2 新增）

        利用 drama_series 表的 metadata 字段存储用户个性化进度，
        无需新增数据库列即可实现该功能。

        Args:
            drama_id: 短剧 ID
            current_episode: 当前看到第几集（≥1）
            status: 观看状态 WATCHING/COMPLETED/DROPPED/PLANNING（可选）
            user_rating: 用户评分 0-10（可选）
            actor: 操作者

        Returns:
            更新结果字典
        """
        conn = self._get_conn()
        did = drama_id[:64] if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        current_episode = max(1, min(10000, int(current_episode)))

        # v5.3.2 安全：status 枚举白名单
        valid_status = {"WATCHING", "COMPLETED", "DROPPED", "PLANNING"}
        if status:
            status = status.upper()
            if status not in valid_status:
                status = None

        if user_rating is not None:
            user_rating = max(0.0, min(10.0, float(user_rating)))

        # 检查短剧是否存在
        row = conn.execute(
            "SELECT id, metadata FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not row:
            return {"error": f"短剧不存在: {did}"}

        # 解析现有 metadata（v5.3.2 安全：统一 safe json 加载）
        import json as _json
        try:
            metadata = _json.loads(row[1]) if (row[1] and row[1].strip()) else {}
        except Exception:
            metadata = {}

        # 写入进度字段（前缀 user_progress 避免与官方字段冲突）
        prog = metadata.get("user_progress", {})
        prog["current_episode"] = current_episode
        prog["updated_at"] = __import__("time").time()
        if status:
            prog["status"] = status
        if user_rating is not None:
            prog["user_rating"] = user_rating
        metadata["user_progress"] = prog

        try:
            meta_json = _json.dumps(metadata, ensure_ascii=False)[:10000]
        except Exception:
            meta_json = "{}"

        conn.execute(
            "UPDATE drama_series SET metadata = ?, updated_at = ? WHERE id = ?",
            (meta_json, __import__("time").time(), did)
        )
        conn.commit()

        # 返回完整当前进度
        return {
            "drama_id": did,
            "current_episode": current_episode,
            "status": prog.get("status"),
            "user_rating": prog.get("user_rating"),
            "updated_at": prog.get("updated_at"),
        }


    def drama_recommend_v2(self,
                            genre: Optional[str] = None,
                            min_rating: float = 0.0,
                            mode: str = "unwatched",
                            limit: int = 20) -> List[Dict[str, Any]]:
        """短剧智能推荐 v2（v5.3.2 新增）

        支持按观看状态过滤：优先推荐未观看 / 正在追 / 已弃剧。

        Args:
            genre: 类型过滤（枚举白名单）
            min_rating: 最低评分
            mode: 推荐模式 unwatched/watching/dropped/all
            limit: 返回数量上限

        Returns:
            推荐短剧列表
        """
        conn = self._get_conn()
        import json as _json

        limit = max(1, min(200, int(limit)))
        min_rating = max(0.0, min(10.0, float(min_rating)))

        # v5.3.2 安全：白名单
        valid_genres = {"ROMANCE", "ACTION", "COMEDY", "THRILLER", "SCIFI",
                        "HISTORICAL", "URBAN", "FANTASY", "MYSTERY", "DRAMA"}
        if genre:
            genre = genre.upper()
            if genre not in valid_genres:
                genre = None

        valid_modes = {"unwatched", "watching", "dropped", "all"}
        if mode not in valid_modes:
            mode = "unwatched"

        rows = conn.execute("SELECT * FROM drama_series ORDER BY rating DESC").fetchall()

        candidates = []
        for r in rows:
            d = self._row_to_drama(r)
            if genre and (getattr(d, "genre", "") or "").upper() != genre:
                continue
            rating_val = getattr(d, "rating", 0) or 0
            if rating_val < min_rating:
                continue

            # 从 metadata 解析进度
            status = ""
            cur_ep = 0
            try:
                md = getattr(d, "metadata", {}) or {}
                if isinstance(md, str):
                    md = _json.loads(md) if md.strip() else {}
                prog = md.get("user_progress", {})
                status = prog.get("status", "") or ""
                cur_ep = prog.get("current_episode", 0) or 0
            except Exception:
                pass

            # 模式过滤
            total_eps = getattr(d, "total_episodes", 0) or 0
            if mode == "unwatched":
                if status == "COMPLETED" or (cur_ep > 0 and cur_ep >= total_eps and total_eps > 0):
                    continue
                if status == "WATCHING":  # 追剧中不算未观看
                    continue
                if cur_ep > 0:
                    continue
            elif mode == "watching":
                if status != "WATCHING" and not (0 < cur_ep < (total_eps or 9999)):
                    continue
            elif mode == "dropped":
                if status != "DROPPED":
                    continue

            meta_safe = getattr(d, "metadata", {})
            if isinstance(meta_safe, str):
                try:
                    meta_safe = _json.loads(meta_safe) if meta_safe.strip() else {}
                except Exception:
                    meta_safe = {}
            prog = (meta_safe or {}).get("user_progress", {})
            candidates.append({
                "drama_id": getattr(d, "id", ""),
                "title": getattr(d, "title", ""),
                "genre": getattr(d, "genre", ""),
                "rating": rating_val,
                "status": getattr(d, "status", ""),
                "total_episodes": total_eps,
                "watch_status": prog.get("status", ""),
                "current_episode": prog.get("current_episode", 0),
                "user_rating": prog.get("user_rating"),
            })

        # 按综合分排序：官方评分 * 0.7 + （未看加权 1.3）
        def _score(c):
            s = c["rating"] * 0.7
            if not c["current_episode"]:
                s *= 1.3
            if c["watch_status"] != "DROPPED":
                s += 0.5
            return s

        candidates.sort(key=_score, reverse=True)
        return candidates[:limit]


    def agent_timeline(self,
                       agent_id: str,
                       days: int = 30) -> Dict[str, Any]:
        """Agent 记忆时间线分析（v5.3.3 新增）

        按天/小时统计记忆创建趋势，识别 Agent 活跃时段。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            时间线分析结果：按天计数、按小时分布、活跃峰、趋势
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.3 安全加固：参数化 SQL
        rows = conn.execute(
            "SELECT created_at FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        ).fetchall()

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "by_day": {},
                "by_hour": {},
                "peak_day": None,
                "peak_hour": None,
                "trend": "no_data",
            }

        from datetime import datetime as _dt

        by_day: Dict[str, int] = {}
        by_hour: Dict[int, int] = {h: 0 for h in range(24)}

        for r in rows:
            ts = r[0] or 0
            if ts <= 0:
                continue
            dt = _dt.fromtimestamp(ts)
            day_key = dt.strftime("%Y-%m-%d")
            by_day[day_key] = by_day.get(day_key, 0) + 1
            by_hour[dt.hour] = by_hour.get(dt.hour, 0) + 1

        # 找活跃峰
        peak_day = max(by_day, key=by_day.get) if by_day else None
        peak_hour = max(by_hour, key=by_hour.get) if by_hour else None

        # 趋势分析：后半段 vs 前半段
        sorted_days = sorted(by_day.keys())
        mid = len(sorted_days) // 2
        if mid > 0:
            first_half = sum(by_day[d] for d in sorted_days[:mid])
            second_half = sum(by_day[d] for d in sorted_days[mid:])
            if second_half > first_half * 1.1:
                trend = "rising"
            elif first_half > second_half * 1.1:
                trend = "declining"
            else:
                trend = "stable"
        else:
            trend = "insufficient_data"

        # 活跃时段标签
        active_hours = sorted(by_hour.items(), key=lambda x: x[1], reverse=True)
        top_hours = [h for h, c in active_hours[:3] if c > 0]

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": len(rows),
            "by_day": by_day,
            "by_hour": {str(h): by_hour[h] for h in range(24) if by_hour[h] > 0},
            "peak_day": {"date": peak_day, "count": by_day[peak_day]} if peak_day else None,
            "peak_hour": {"hour": peak_hour, "count": by_hour[peak_hour]} if peak_hour is not None else None,
            "top_active_hours": top_hours,
            "trend": trend,
            "avg_per_day": round(len(rows) / days, 2) if days > 0 else 0,
        }


    def agent_heatmap(self,
                      agent_id: str,
                      days: int = 30) -> Dict[str, Any]:
        """Agent 记忆热力图矩阵（v5.3.3 新增）

        生成 分类 × 重要度 的记忆密度矩阵，可视化 Agent 记忆分布。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            热力图矩阵：分类行 × 重要度列的计数矩阵
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.3 安全加固：参数化 SQL
        rows = conn.execute(
            "SELECT category, importance FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        ).fetchall()

        importance_levels = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
        matrix: Dict[str, Dict[str, int]] = {}

        for r in rows:
            cat = (r[0] or "general")[:128]
            imp = (r[1] or "MEDIUM").upper()
            if imp not in importance_levels:
                imp = "MEDIUM"
            if cat not in matrix:
                matrix[cat] = {lv: 0 for lv in importance_levels}
            matrix[cat][imp] += 1

        # 计算行/列总计和密度
        row_totals = {cat: sum(vals.values()) for cat, vals in matrix.items()}
        col_totals = {lv: sum(matrix[cat][lv] for cat in matrix) for lv in importance_levels}
        grand_total = sum(row_totals.values())

        # 找密度最高的单元格
        max_cell = None
        max_count = 0
        for cat, vals in matrix.items():
            for imp, cnt in vals.items():
                if cnt > max_count:
                    max_count = cnt
                    max_cell = {"category": cat, "importance": imp, "count": cnt}

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": grand_total,
            "matrix": matrix,
            "row_totals": row_totals,
            "col_totals": col_totals,
            "importance_levels": importance_levels,
            "categories": sorted(matrix.keys()),
            "max_density_cell": max_cell,
        }


    def drama_binge_stats(self,
                          drama_id: Optional[str] = None) -> Dict[str, Any]:
        """追剧统计（v5.3.3 新增）

        统计观看进度记录，包括连续观看天数、最长追剧周期、平均完成时长。

        Args:
            drama_id: 指定短剧（可选，None=全部）

        Returns:
            追剧统计结果
        """
        conn = self._get_conn()
        import json as _json

        # v5.3.3 安全加固：参数化 SQL + ID 长度限制
        if drama_id:
            did = drama_id[:64] if isinstance(drama_id, str) else ""
            rows = conn.execute(
                "SELECT id, title, total_episodes, current_episode, status, "
                "updated_at, last_watched_at, metadata, rating "
                "FROM drama_series WHERE id = ?",
                (did,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, total_episodes, current_episode, status, "
                "updated_at, last_watched_at, metadata, rating "
                "FROM drama_series"
            ).fetchall()

        if not rows:
            return {
                "total_dramas": 0,
                "watching": 0,
                "completed": 0,
                "dropped": 0,
                "planned": 0,
                "binge_stats": {},
            }

        total = len(rows)
        watching = 0
        completed = 0
        dropped = 0
        planned = 0
        total_episodes_watched = 0
        total_episodes_planned = 0
        watch_records = []

        for r in rows:
            status = r[4] or "planned"
            cur_ep = r[3] or 0
            total_ep = r[2] or 0
            rating = r[8] or 0.0
            last_watched = r[6] or 0
            updated = r[5] or 0

            if status == "watching":
                watching += 1
            elif status == "completed":
                completed += 1
            elif status == "dropped":
                dropped += 1
            else:
                planned += 1

            total_episodes_watched += cur_ep
            total_episodes_planned += total_ep

            # 从 metadata 解析进度历史
            watch_history = []
            try:
                md_raw = r[7]
                if isinstance(md_raw, str) and md_raw.strip():
                    md = _json.loads(md_raw)
                elif isinstance(md_raw, dict):
                    md = md_raw
                else:
                    md = {}
                watch_history = md.get("user_progress", {}).get("history", [])
            except Exception:
                pass

            watch_records.append({
                "drama_id": r[0],
                "title": r[1],
                "status": status,
                "current_episode": cur_ep,
                "total_episodes": total_ep,
                "rating": rating,
                "last_watched_at": last_watched,
                "updated_at": updated,
                "watch_history_count": len(watch_history),
            })

        # 完成率
        completion_rate = round(
            (total_episodes_watched / total_episodes_planned * 100)
            if total_episodes_planned > 0 else 0.0, 2
        )

        # 最近观看的短剧 Top-5
        recent_watched = sorted(
            [w for w in watch_records if w["last_watched_at"] > 0],
            key=lambda x: x["last_watched_at"], reverse=True
        )[:5]

        # 评分分布
        rated = [w for w in watch_records if w["rating"] > 0]
        avg_rating = round(sum(w["rating"] for w in rated) / len(rated), 2) if rated else 0.0

        return {
            "total_dramas": total,
            "watching": watching,
            "completed": completed,
            "dropped": dropped,
            "planned": planned,
            "total_episodes_watched": total_episodes_watched,
            "total_episodes_planned": total_episodes_planned,
            "completion_rate": completion_rate,
            "average_rating": avg_rating,
            "rated_count": len(rated),
            "recent_watched": recent_watched,
        }


    def character_network(self,
                          drama_id: str) -> Dict[str, Any]:
        """角色关系网络分析（v5.3.3 新增）

        分析短剧中角色间的共同出场频率，构建角色关系网络数据。

        Args:
            drama_id: 短剧 ID

        Returns:
            角色关系网络：节点列表 + 边列表（含共同出场次数）
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        # 获取所有角色
        char_rows = conn.execute(
            "SELECT id, name, role FROM drama_characters WHERE drama_id = ?",
            (did,)
        ).fetchall()

        if not char_rows:
            return {
                "drama_id": did,
                "nodes": [],
                "edges": [],
                "total_characters": 0,
            }

        characters = {r[0]: {"id": r[0], "name": r[1], "role": r[2]} for r in char_rows}

        # 获取所有场次的台词，按场次统计角色出场
        scene_chars: Dict[str, set] = {}
        line_rows = conn.execute(
            "SELECT scene_id, character_id FROM drama_lines "
            "WHERE drama_id = ? AND character_id != ''",
            (did,)
        ).fetchall()

        for r in line_rows:
            scene_id = r[0] or ""
            char_id = r[1] or ""
            if scene_id and char_id and char_id in characters:
                if scene_id not in scene_chars:
                    scene_chars[scene_id] = set()
                scene_chars[scene_id].add(char_id)

        # 构建共现矩阵
        co_occurrence: Dict[str, Dict[str, int]] = {}
        for _scene_id, char_set in scene_chars.items():
            char_list = list(char_set)
            for i in range(len(char_list)):
                for j in range(i + 1, len(char_list)):
                    first_char, second_char = char_list[i], char_list[j]
                    if first_char not in co_occurrence:
                        co_occurrence[first_char] = {}
                    if second_char not in co_occurrence[first_char]:
                        co_occurrence[first_char][second_char] = 0
                    co_occurrence[first_char][second_char] += 1

        # 构建边列表
        edges = []
        seen_pairs = set()
        for primary_char, partners in co_occurrence.items():
            for partner_char, count in partners.items():
                pair_key = tuple(sorted([primary_char, partner_char]))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                edges.append({
                    "source": primary_char,
                    "source_name": characters.get(primary_char, {}).get("name", primary_char),
                    "target": partner_char,
                    "target_name": characters.get(partner_char, {}).get("name", partner_char),
                    "weight": count,
                })

        edges.sort(key=lambda e: e["weight"], reverse=True)

        # 节点：附加出场次数和关联数
        nodes = []
        for char_id, info in characters.items():
            scene_count = sum(1 for s in scene_chars.values() if char_id in s)
            connections = sum(1 for e in edges if e["source"] == char_id or e["target"] == char_id)
            nodes.append({
                "id": char_id,
                "name": info["name"],
                "role": info["role"],
                "scene_count": scene_count,
                "connections": connections,
            })

        nodes.sort(key=lambda n: n["connections"], reverse=True)

        return {
            "drama_id": did,
            "nodes": nodes,
            "edges": edges,
            "total_characters": len(nodes),
            "total_edges": len(edges),
            "total_scenes_analyzed": len(scene_chars),
        }


    def agent_sentiment(self,
                        agent_id: str,
                        days: int = 30) -> Dict[str, Any]:
        """Agent 记忆情感分析（v5.3.4 新增）

        基于关键词匹配分析 Agent 记忆的整体情感倾向。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            情感分析结果：正面/负面/中性计数、情感分布、主导情感
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.4 安全：参数化 SQL
        rows = conn.execute(
            "SELECT content, importance FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        ).fetchall()

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "positive": 0,
                "negative": 0,
                "neutral": 0,
                "dominant_sentiment": "no_data",
            }

        # 情感关键词词典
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

        positive_count = 0
        negative_count = 0
        neutral_count = 0
        sentiment_by_imp: Dict[str, Dict[str, int]] = {}

        for r in rows:
            content = (r[0] or "").lower()
            imp = (r[1] or "MEDIUM").upper()

            pos_hits = sum(1 for w in positive_words if w in content)
            neg_hits = sum(1 for w in negative_words if w in content)

            if pos_hits > neg_hits:
                sentiment = "positive"
                positive_count += 1
            elif neg_hits > pos_hits:
                sentiment = "negative"
                negative_count += 1
            else:
                sentiment = "neutral"
                neutral_count += 1

            if imp not in sentiment_by_imp:
                sentiment_by_imp[imp] = {"positive": 0, "negative": 0, "neutral": 0}
            sentiment_by_imp[imp][sentiment] += 1

        total = len(rows)
        if positive_count > negative_count and positive_count > neutral_count:
            dominant = "positive"
        elif negative_count > positive_count and negative_count > neutral_count:
            dominant = "negative"
        else:
            dominant = "neutral"

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": total,
            "positive": positive_count,
            "negative": negative_count,
            "neutral": neutral_count,
            "positive_ratio": round(positive_count / total, 4) if total else 0,
            "negative_ratio": round(negative_count / total, 4) if total else 0,
            "neutral_ratio": round(neutral_count / total, 4) if total else 0,
            "dominant_sentiment": dominant,
            "by_importance": sentiment_by_imp,
        }


    def memory_decay(self,
                     agent_id: str,
                     days: int = 30) -> Dict[str, Any]:
        """记忆衰减评分（v5.3.4 新增）

        基于艾宾浩斯遗忘曲线模型，评估 Agent 记忆的衰减状态。
        衰减评分 = 重要性权重 × recency_factor × retention_rate

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            衰减分析结果：平均衰减率、高危记忆数、各衰减级别分布
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.4 安全：参数化 SQL
        # v5.6.3: 衰减评分读取 access_count 前刷挂账
        self._flush_all_access()
        rows = conn.execute(
            "SELECT id, content, importance, created_at, access_count "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        ).fetchall()

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "avg_retention": 0,
                "critical_decay": 0,
                "decay_distribution": {},
            }

        # 重要性权重
        imp_weights = {"LOW": 0.5, "MEDIUM": 0.7, "HIGH": 0.85, "CRITICAL": 1.0}

        total_retention = 0.0
        decay_levels = {"strong": 0, "stable": 0, "fading": 0, "critical": 0}
        critical_memories = []

        for r in rows:
            mid = r[0]
            content = (r[1] or "")[:80]
            imp = (r[2] or "MEDIUM").upper()
            created = r[3] or now
            access_count = r[4] or 0

            imp_weight = imp_weights.get(imp, 0.7)

            # 艾宾浩斯遗忘曲线：retention = e^(-t/S)
            # S = 稳定性，受重要性和访问次数影响
            days_elapsed = max(0.01, (now - created) / 86400)
            stability = imp_weight * (1 + min(access_count, 10) * 0.1) * 7  # 基础7天
            retention = __import__("math").exp(-days_elapsed / stability)

            total_retention += retention

            if retention >= 0.7:
                decay_levels["strong"] += 1
            elif retention >= 0.4:
                decay_levels["stable"] += 1
            elif retention >= 0.15:
                decay_levels["fading"] += 1
            else:
                decay_levels["critical"] += 1
                if len(critical_memories) < 20:
                    critical_memories.append({
                        "id": mid,
                        "content_preview": content,
                        "importance": imp,
                        "retention": round(retention, 4),
                        "days_elapsed": round(days_elapsed, 1),
                        "access_count": access_count,
                    })

        total = len(rows)
        avg_retention = round(total_retention / total, 4) if total else 0

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": total,
            "avg_retention": avg_retention,
            "critical_decay": decay_levels["critical"],
            "decay_distribution": decay_levels,
            "critical_memories": critical_memories,
        }


    def drama_compare(self,
                      drama_ids: List[str]) -> Dict[str, Any]:
        """短剧对比分析（v5.3.4 新增）

        对比多部短剧的评分、集数、角色数、经典台词数等维度。

        Args:
            drama_ids: 短剧 ID 列表（最多 5 部）

        Returns:
            对比分析结果
        """
        conn = self._get_conn()
        # v5.3.4 安全：数量限制 + ID 长度截断
        if not drama_ids or not isinstance(drama_ids, list):
            return {"error": "短剧 ID 列表不能为空"}
        ids = [d[:64] for d in drama_ids if isinstance(d, str) and d][:5]
        if not ids:
            return {"error": "无有效短剧 ID"}

        dramas = []
        for did in ids:
            row = conn.execute(
                "SELECT id, title, genre, total_episodes, current_episode, "
                "status, rating, metadata "
                "FROM drama_series WHERE id = ?",
                (did,)
            ).fetchone()
            if not row:
                dramas.append({"id": did, "error": "未找到"})
                continue

            # 统计角色数
            char_count = conn.execute(
                "SELECT COUNT(*) FROM drama_characters WHERE drama_id = ?",
                (did,)
            ).fetchone()[0]

            # 统计台词数和经典台词数
            line_stats = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN is_classic = 1 THEN 1 ELSE 0 END) "
                "FROM drama_lines WHERE drama_id = ?",
                (did,)
            ).fetchone()

            dramas.append({
                "id": row[0],
                "title": row[1] or "未命名",
                "genre": row[2] or "未知",
                "total_episodes": row[3] or 0,
                "current_episode": row[4] or 0,
                "status": row[5] or "planned",
                "rating": row[6] or 0.0,
                "character_count": char_count,
                "total_lines": line_stats[0] or 0,
                "classic_lines": line_stats[1] or 0,
            })

        # 计算对比维度
        valid = [d for d in dramas if "error" not in d]
        if len(valid) >= 2:
            best_rating = max(valid, key=lambda x: x["rating"])
            most_episodes = max(valid, key=lambda x: x["total_episodes"])
            most_characters = max(valid, key=lambda x: x["character_count"])
            most_classic = max(valid, key=lambda x: x["classic_lines"])
        else:
            best_rating = most_episodes = most_characters = most_classic = None

        return {
            "dramas": dramas,
            "comparison": {
                "best_rated": best_rating["title"] if best_rating else None,
                "most_episodes": most_episodes["title"] if most_episodes else None,
                "most_characters": most_characters["title"] if most_characters else None,
                "most_classic_lines": most_classic["title"] if most_classic else None,
            },
            "total_compared": len(valid),
        }


    def character_arc(self,
                      drama_id: str,
                      character_id: str) -> Dict[str, Any]:
        """角色成长弧线分析（v5.3.4 新增）

        分析角色在不同场景中的台词量变化，识别角色的成长轨迹。

        Args:
            drama_id: 短剧 ID
            character_id: 角色 ID

        Returns:
            角色成长弧线数据：按场景的台词量变化、活跃峰值、成长阶段
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        cid = character_id[:64] if isinstance(character_id, str) and character_id else ""
        if not did or not cid:
            return {"error": "短剧 ID 和角色 ID 不能为空"}

        # 获取角色信息
        char_row = conn.execute(
            "SELECT id, name, role FROM drama_characters WHERE id = ? AND drama_id = ?",
            (cid, did)
        ).fetchone()
        if not char_row:
            return {"error": "角色不存在"}

        # 获取该角色在各个场景中的台词数
        scene_rows = conn.execute(
            "SELECT scene_id, COUNT(*) as line_count "
            "FROM drama_lines WHERE drama_id = ? AND character_id = ? "
            "GROUP BY scene_id ORDER BY scene_id",
            (did, cid)
        ).fetchall()

        if not scene_rows:
            return {
                "drama_id": did,
                "character_id": cid,
                "character_name": char_row[1],
                "total_scenes": 0,
                "total_lines": 0,
                "arc_points": [],
                "peak_scene": None,
                "growth_stage": "no_data",
            }

        arc_points = []
        for sr in scene_rows:
            arc_points.append({
                "scene_id": sr[0],
                "line_count": sr[1],
            })

        total_lines = sum(p["line_count"] for p in arc_points)
        total_scenes = len(arc_points)

        # 找活跃峰值场景
        peak = max(arc_points, key=lambda x: x["line_count"])

        # 成长阶段分析：将场景分为前中后三段
        third = max(1, total_scenes // 3)
        early = sum(p["line_count"] for p in arc_points[:third])
        mid = sum(p["line_count"] for p in arc_points[third:third * 2])
        late = sum(p["line_count"] for p in arc_points[third * 2:])

        if late > early * 1.2:
            growth_stage = "rising"  # 后期崛起
        elif early > late * 1.2:
            growth_stage = "falling"  # 前期活跃，后期淡出
        elif mid > early * 1.1 and mid > late * 1.1:
            growth_stage = "peak_middle"  # 中期高峰
        else:
            growth_stage = "stable"  # 稳定出场

        return {
            "drama_id": did,
            "character_id": cid,
            "character_name": char_row[1],
            "character_role": char_row[2],
            "total_scenes": total_scenes,
            "total_lines": total_lines,
            "arc_points": arc_points,
            "peak_scene": {"scene_id": peak["scene_id"], "line_count": peak["line_count"]},
            "growth_stage": growth_stage,
            "stage_distribution": {"early": early, "mid": mid, "late": late},
        }


    def memory_cluster(self,
                       agent_id: str,
                       days: int = 30,
                       max_clusters: int = 10) -> Dict[str, Any]:
        """记忆主题聚类（v5.3.5 新增）

        基于关键词和标签相似度，将 Agent 记忆聚合成主题组，
        识别核心话题和知识结构。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）
            max_clusters: 最大聚类数（1-50）

        Returns:
            主题聚类结果：各主题簇列表、核心词、主题标签
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        max_clusters = max(1, min(50, int(max_clusters)))
        now = time.time()
        since = now - days * 86400

        # v5.3.5 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT id, content, tags, category, importance, created_at "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY importance DESC, created_at DESC",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=5000)

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "clusters": [],
                "unclustered": 0,
            }

        # 解析标签 + 抽取关键词（停用词过滤）
        stop_words = {
            "的", "了", "和", "是", "就", "都", "而", "及", "与", "着",
            "或", "一个", "没有", "我们", "你们", "他们", "这个", "那个",
            "the", "a", "an", "and", "or", "is", "are", "was", "were",
            "to", "of", "in", "for", "on", "with", "at", "by",
        }

        mem_vectors: List[Tuple[str, set, float]] = []
        for r in rows:
            mid = r[0]
            content = (r[1] or "").lower()
            tags = []
            try:
                if r[2]:
                    tags = json.loads(r[2]) if isinstance(r[2], str) else list(r[2])
            except Exception:
                tags = []
            imp = (r[3] or "MEDIUM").upper()
            imp_w = {"LOW": 0.5, "MEDIUM": 1.0, "HIGH": 1.5, "CRITICAL": 2.0}.get(imp, 1.0)
            # 分词关键词：取 >=2 字的非停用词 tokens
            words = set()
            # 英文单词
            import re as _re
            for w in _re.findall(r'[a-zA-Z]{2,}', content):
                if w not in stop_words:
                    words.add(w)
            # 中文字符：2-4 字片段（简单滑动窗口）
            for w in _re.findall(r'[\u4e00-\u9fff]{2,4}', content):
                if w not in stop_words:
                    words.add(w)
            # 叠加标签
            for t in tags:
                tl = str(t).lower()
                if tl and tl not in stop_words:
                    words.add(tl)
            if words:
                mem_vectors.append((mid, words, imp_w))

        # 贪心聚类：Jaccard 相似度阈值
        clusters: List[Dict[str, Any]] = []
        clustered = set()
        SIM_THRESHOLD = 0.2

        for (mid, words, w) in mem_vectors:
            if mid in clustered:
                continue
            # 寻找最匹配的既有簇
            best_idx = -1
            best_sim = 0.0
            for i, cl in enumerate(clusters):
                if len(cl["members"]) == 0:
                    continue
                # 与簇核心词的 Jaccard
                core = cl["core_words"]
                inter = len(words & core)
                union = len(words | core)
                sim = (inter / union) if union > 0 else 0.0
                if sim > best_sim:
                    best_sim = sim
                    best_idx = i
            if best_idx >= 0 and best_sim >= SIM_THRESHOLD:
                # 加入簇
                cl = clusters[best_idx]
                cl["members"].append({"id": mid, "weight": w})
                cl["core_words"] |= words
                cl["total_weight"] += w
            else:
                # 新簇
                if len(clusters) >= max_clusters:
                    continue
                clusters.append({
                    "cluster_id": len(clusters) + 1,
                    "members": [{"id": mid, "weight": w}],
                    "core_words": set(words),
                    "total_weight": w,
                })
            clustered.add(mid)

        # 计算簇标签（高频核心词 Top-5）
        result_clusters = []
        for cl in clusters:
            word_scores: Dict[str, float] = {}
            # 成员中的词频（加权）
            for (mid, words, w) in mem_vectors:
                if mid in {m["id"] for m in cl["members"]}:
                    for wd in words:
                        word_scores[wd] = word_scores.get(wd, 0.0) + w
            # 也加一次 core_words 的贡献
            for wd in cl["core_words"]:
                word_scores[wd] = word_scores.get(wd, 0.0) + 0.1
            top_words = sorted(word_scores.items(), key=lambda x: -x[1])[:8]
            label = " / ".join(w for w, _ in top_words[:5]) or "(通用)"
            result_clusters.append({
                "cluster_id": cl["cluster_id"],
                "label": label,
                "size": len(cl["members"]),
                "total_weight": round(cl["total_weight"], 2),
                "top_words": [w for w, _ in top_words],
                "sample_members": [m["id"] for m in cl["members"][:10]],
            })

        result_clusters.sort(key=lambda c: -c["size"])
        for i, cl in enumerate(result_clusters):
            cl["cluster_id"] = i + 1

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": len(rows),
            "clustered_memories": len(clustered),
            "clusters": result_clusters,
            "unclustered": max(0, len(rows) - len(clustered)),
        }


    def agent_insight(self,
                      agent_id: str,
                      days: int = 30) -> Dict[str, Any]:
        """Agent 行为洞察（v5.3.5 新增）

        综合分析 Agent 记忆的活跃度趋势、标签偏好、
        记忆层分布变化、访问频率等行为模式。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            行为洞察报告
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.3.5 安全：参数化 SQL
        cur = conn.execute(
            "SELECT id, content, tags, category, importance, layer, "
            "created_at, access_count, privacy "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=10000)

        if not rows:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": 0,
                "activity_trend": {},
                "tag_preferences": [],
                "layer_distribution": {},
                "insights": [],
            }

        total = len(rows)
        layers: Dict[str, int] = {}
        importances: Dict[str, int] = {}
        categories: Dict[str, int] = {}
        privacies: Dict[str, int] = {}
        tag_counts: Dict[str, int] = {}
        # 每周活跃度（按周切片）
        week_buckets: Dict[str, int] = {}
        W = 7 * 86400
        total_access = 0
        creation_timestamps: List[float] = []

        # v6.5.7：删除第一版列索引错误的死循环（r[7] 实为 access_count，
        # .upper() 直接崩；统计结果本就被下方修正段完全覆盖）

        # 重新整理统计，修正列索引
        layers.clear()
        importances.clear()
        categories.clear()
        privacies.clear()
        tag_counts.clear()
        week_buckets.clear()
        total_access = 0
        creation_timestamps = []
        avg_len = 0.0

        for r in rows:
            # v6.7.3 清理：mid 死赋值——解包首列 id 从未消费，移出解包
            content, tags, category, importance, layer, created_at, access_count, privacy = r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]
            layer = (layer or "SHORT_TERM").upper()
            imp = (importance or "MEDIUM").upper()
            cat = (category or "general").lower()
            priv = (privacy or "INTERNAL").upper()
            layers[layer] = layers.get(layer, 0) + 1
            importances[imp] = importances.get(imp, 0) + 1
            categories[cat] = categories.get(cat, 0) + 1
            privacies[priv] = privacies.get(priv, 0) + 1
            ac = access_count if isinstance(access_count, int) else 0
            total_access += ac
            created = created_at if isinstance(created_at, (int, float)) else now
            creation_timestamps.append(created)
            bucket_idx = int((now - created) / W) if created < now else 0
            bucket_label = f"W-{bucket_idx}" if bucket_idx > 0 else "本周"
            week_buckets[bucket_label] = week_buckets.get(bucket_label, 0) + 1
            # 标签统计
            try:
                tag_list = json.loads(tags) if isinstance(tags, str) else (tags or [])
                for t in tag_list:
                    ts = str(t).strip()
                    if ts:
                        tag_counts[ts] = tag_counts.get(ts, 0) + 1
            except Exception:
                pass
            # 内容长度
            avg_len += len(content or "") / max(1, total)

        # 活跃度趋势：比较最近一半 vs 前一半
        sorted_ts = sorted(creation_timestamps)
        half = len(sorted_ts) // 2
        insights: List[str] = []
        if half > 0:
            first_half_count = half
            second_half_count = total - half
            if second_half_count > first_half_count * 1.2:
                insights.append("近期活跃度上升 📈（后段记忆多于前段）")
            elif first_half_count > second_half_count * 1.2:
                insights.append("近期活跃度下降 📉（前段记忆多于后段）")
            else:
                insights.append("活跃度保持平稳 ➡️")

        # 记忆层洞察
        def pct(n):
            return (n / total * 100) if total > 0 else 0.0
        long_pct = pct(layers.get("LONG_TERM", 0) + layers.get("PERMANENT", 0))
        if long_pct >= 60:
            insights.append(f"长期记忆占比偏高（{long_pct:.0f}%），知识沉淀良好")
        elif long_pct <= 15:
            insights.append(f"长期记忆占比偏低（{long_pct:.0f}%），建议强化记忆持久化")

        # 重要度洞察
        high_pct = pct(importances.get("HIGH", 0) + importances.get("CRITICAL", 0))
        if high_pct >= 40:
            insights.append(f"重要记忆占比较高（{high_pct:.0f}%），记忆质量优")
        elif high_pct <= 5:
            insights.append(f"重要记忆稀少（{high_pct:.0f}%），可考虑标注重要记忆")

        # 隐私洞察
        secret_pct = pct(privacies.get("SECRET", 0) + privacies.get("CONFIDENTIAL", 0))
        if secret_pct >= 30:
            insights.append(f"敏感记忆占比 {secret_pct:.0f}%，注意加密备份")

        # 平均访问频次
        avg_access = round(total_access / total, 2) if total > 0 else 0
        if avg_access >= 3.0:
            insights.append(f"记忆复用率高（平均访问 {avg_access} 次），价值密度好")

        # Top 标签偏好
        top_tags = sorted(tag_counts.items(), key=lambda x: -x[1])[:10]
        tag_preferences = [
            {"tag": t, "count": c, "ratio": round(c / total, 4)}
            for t, c in top_tags
        ]

        # v5.5.6 fix(P3): 统一输出小写 value 格式（与 memory_recall 等接口一致）
        def _enum_key_lower(d: Dict[str, int]) -> Dict[str, int]:
            return {k.lower(): v for k, v in d.items()}

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": total,
            "activity": {
                "trend_by_week": week_buckets,
                "total_accesses": total_access,
                "avg_access_per_memory": avg_access,
                "avg_content_length": round(avg_len, 1),
            },
            "layer_distribution": _enum_key_lower(layers),
            "importance_distribution": _enum_key_lower(importances),
            "category_distribution": categories,
            "privacy_distribution": _enum_key_lower(privacies),
            "tag_preferences": tag_preferences,
            "insights": insights,
        }


    def drama_summary(self,
                      drama_id: str,
                      max_length: int = 500) -> Dict[str, Any]:
        """短剧剧情摘要（v5.3.5 新增）

        基于场景描述和经典台词，生成短剧核心剧情摘要。

        Args:
            drama_id: 短剧 ID
            max_length: 摘要最大字符数（100-2000）

        Returns:
            剧情摘要、核心角色、关键场景索引
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}
        max_length = max(100, min(2000, int(max_length)))

        # 获取短剧元数据
        drow = conn.execute(
            "SELECT id, title, genre, total_episodes, current_episode, "
            "status, rating, description, metadata "
            "FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}

        title = drow[1] or "未命名"
        genre = drow[2] or "未知"
        stored_summary = (drow[7] or "").strip()

        # 获取场景列表（按场景顺序）
        scene_rows = conn.execute(
            "SELECT id, episode, scene_number, title, content, metadata "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        ).fetchall()

        # 获取经典台词
        classic_lines = conn.execute(
            "SELECT dl.line_text, dc.name, ds.episode "
            "FROM drama_lines dl "
            "LEFT JOIN drama_characters dc ON dl.character_id = dc.id "
            "LEFT JOIN drama_scenes ds ON dl.scene_id = ds.id "
            "WHERE dl.drama_id = ? AND dl.is_classic = 1 "
            "ORDER BY COALESCE(ds.episode, 0) ASC, COALESCE(ds.scene_number, 0) ASC, dl.created_at ASC",
            (did,)
        ).fetchall()

        # 获取主要角色（按台词量排序 Top-5）
        top_chars = conn.execute(
            "SELECT dc.name, COUNT(dl.id) as line_count "
            "FROM drama_characters dc "
            "LEFT JOIN drama_lines dl ON dc.id = dl.character_id "
            "WHERE dc.drama_id = ? "
            "GROUP BY dc.id ORDER BY line_count DESC LIMIT 5",
            (did,)
        ).fetchall()

        scenes = []
        key_scene_ids = []
        for sr in scene_rows:
            # v5.3.5: is_key_scene 存储在 metadata JSON 中
            meta_raw = sr[5] or "{}"
            try:
                meta = _safe_json_loads(meta_raw)
                is_key = bool(meta.get("is_key_scene", False))
            except Exception:
                is_key = False
            sc = {
                "id": sr[0],
                "episode": sr[1],
                "order": sr[2],
                "title": sr[3] or "",
                "description": (sr[4] or "")[:200],
                "is_key": is_key,
            }
            scenes.append(sc)
            if is_key:
                key_scene_ids.append(sc["id"])

        # 生成摘要（优先级：已有 summary > 关键场景描述拼接 > 普通场景拼接）
        parts = []
        if stored_summary:
            parts.append(stored_summary)
        else:
            # 优先关键场景
            key_scenes = [s for s in scenes if s["is_key"] and s["description"]]
            # 若关键场景太少，取首尾 + 中间分布
            if len(key_scenes) < 3:
                key_scenes = (
                    scenes[:1]
                    + scenes[len(scenes) // 3 : len(scenes) // 3 + 1]
                    + scenes[2 * len(scenes) // 3 : 2 * len(scenes) // 3 + 1]
                    + scenes[-1:]
                )
                key_scenes = [s for s in key_scenes if s.get("description")]
            for s in key_scenes:
                ep = f"第{s['episode']}集" if s.get("episode") else ""
                st = s.get("title") or f"场景{s.get('order') or ''}"
                desc = s["description"].strip().rstrip(".。")
                if desc:
                    parts.append(f"{ep}{st}：{desc}")

        # 添加经典台词（最多3句）
        quotes = []
        for cl in classic_lines[:3]:
            content, cname, ep = cl
            content = (content or "").strip()
            if len(content) > 80:
                content = content[:80] + "…"
            if content:
                who = cname or "角色"
                tag = f"（第{ep}集）" if ep else ""
                quotes.append(f"{who}{tag}：“{content}”")

        # 组装摘要，限制长度
        summary_text = "。".join(p for p in parts if p)
        if not summary_text:
            summary_text = f"{title}：暂无剧情描述数据"
        # 截断到 max_length（中文按字符截断更友好）
        if len(summary_text) > max_length:
            summary_text = summary_text[:max_length].rstrip() + "…"

        # 角色列表
        characters = [{"name": c[0], "lines": c[1] or 0} for c in top_chars if c[0]]

        return {
            "drama_id": did,
            "title": title,
            "genre": genre,
            "episodes": drow[3] or 0,
            "current_episode": drow[4] or 0,
            "status": drow[5] or "planned",
            "rating": drow[6] or 0.0,
            "summary": summary_text,
            "summary_source": "stored" if stored_summary else "derived",
            "characters": characters,
            "classic_quotes": quotes,
            "total_scenes": len(scenes),
            "key_scene_count": len(key_scene_ids),
        }


    def scene_tension(self,
                      drama_id: str,
                      top_k: int = 10) -> Dict[str, Any]:
        """场景张力分析（v5.3.5 新增）

        基于台词量、冲突词、角色数量等，识别高张力场景（冲突/高潮）。
        张力评分 = 台词量分 + 冲突关键词分 + 角色互动分 + 关键场景加成

        Args:
            drama_id: 短剧 ID
            top_k: 返回 Top-K 高张力场景（1-50）

        Returns:
            张力排行、各场景张力曲线、高潮场景索引
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}
        top_k = max(1, min(50, int(top_k)))

        # 获取短剧信息
        drow = conn.execute(
            "SELECT id, title, total_episodes FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"

        # 获取所有场景及其基础信息
        scene_rows = conn.execute(
            "SELECT id, episode, scene_number, title, content, metadata "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        ).fetchall()

        if not scene_rows:
            return {
                "drama_id": did,
                "title": title,
                "total_scenes": 0,
                "tension_curve": [],
                "top_tension_scenes": [],
            }

        # 冲突关键词词典
        conflict_words = {
            "不", "别", "没", "错", "反对", "拒绝", "但是", "可是", "然而", "偏偏",
            "竟然", "居然", "为什么", "凭什么", "滚", "闭嘴", "打", "杀", "死",
            "no", "not", "never", "but", "however", "yet", "stop", "hate",
            "fight", "kill", "die", "attack", "angry", "rage", "damn",
            "冲突", "争吵", "吵架", "矛盾", "对抗", "崩溃", "爆炸", "危险",
            "陷阱", "阴谋", "背叛", "欺骗", "威胁", "警告", "逼迫", "绝境",
        }

        # 情感激烈词（提升张力）
        intensity_words = {
            "最", "非常", "极", "绝对", "立刻", "马上", "必须", "一定",
            "恨", "爱", "绝望", "希望", "真相", "秘密", "永远", "最后",
            "very", "most", "absolutely", "always", "forever", "final",
            "truth", "secret", "last", "never", "love", "hate",
            "惊喜", "震惊", "震撼", "奇迹", "命运", "抉择", "牺牲",
        }

        tension_curve = []
        scene_stats = []
        max_lines = 1

        # 对每个场景，统计台词、冲突词、角色数
        for sr in scene_rows:
            sid = sr[0]
            # 台词量
            line_data = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT character_id) "
                "FROM drama_lines WHERE scene_id = ?",
                (sid,)
            ).fetchone()
            line_count = line_data[0] or 0
            char_count = line_data[1] or 0
            if line_count > max_lines:
                max_lines = line_count

            # 获取场景内台词文本 + 描述 合并做冲突检测
            texts = [sr[3] or "", sr[4] or ""]
            cur_l = conn.execute(
                "SELECT line_text FROM drama_lines WHERE scene_id = ? ORDER BY created_at ASC",
                (sid,)
            )
            for lr in _limited_fetch(cur_l, limit=500):
                texts.append(lr[0] or "")
            blob = " ".join(texts).lower()

            conflict_hits = sum(1 for w in conflict_words if w in blob)
            intensity_hits = sum(1 for w in intensity_words if w in blob)

            # 读取 is_key_scene 从 metadata
            meta_raw = sr[5] or "{}"
            try:
                meta_s = _safe_json_loads(meta_raw)
                is_key = 1 if meta_s.get("is_key_scene") else 0
            except Exception:
                is_key = 0

            # 张力分
            line_score = (line_count / max_lines) * 40.0
            char_score = min(char_count, 8) / 8.0 * 20.0
            conflict_score = min(conflict_hits, 10) / 10.0 * 25.0
            intensity_score = min(intensity_hits, 10) / 10.0 * 15.0
            key_bonus = 5.0 if is_key else 0.0

            tension = round(line_score + char_score + conflict_score + intensity_score + key_bonus, 2)
            entry = {
                "scene_id": sid,
                "episode": sr[1],
                "order": sr[2],
                "scene_title": sr[3] or f"场景{sr[2] or ''}",
                "is_key_scene": is_key,
                "line_count": line_count,
                "character_count": char_count,
                "conflict_hits": conflict_hits,
                "intensity_hits": intensity_hits,
                "tension": tension,
            }
            scene_stats.append(entry)
            tension_curve.append({
                "scene_id": sid,
                "episode": sr[1],
                "order": sr[2],
                "tension": tension,
            })

        # Top-K 高张力场景
        top_scenes = sorted(scene_stats, key=lambda s: -s["tension"])[:top_k]

        # 找高潮区间：连续 >=60 分的场景段
        threshold = 60.0 if len(scene_stats) >= 5 else 40.0
        climax_ranges = []
        cur_start = None
        for i, s in enumerate(scene_stats):
            if s["tension"] >= threshold:
                if cur_start is None:
                    cur_start = i
            else:
                if cur_start is not None:
                    climax_ranges.append((cur_start, i - 1))
                    cur_start = None
        if cur_start is not None:
            climax_ranges.append((cur_start, len(scene_stats) - 1))
        # 合并成摘要
        climax_summary = []
        for a, b in climax_ranges:
            ep_start = scene_stats[a].get("episode")
            ep_end = scene_stats[b].get("episode")
            scenes_str = f"{scene_stats[a]['scene_title']} → {scene_stats[b]['scene_title']}"
            climax_summary.append({
                "from_index": a,
                "to_index": b,
                "episodes": f"{ep_start}-{ep_end}" if ep_start != ep_end else str(ep_start),
                "description": scenes_str,
                "peak_tension": max(scene_stats[i]["tension"] for i in range(a, b + 1)),
            })
        # 取最长/峰值最高的一段为主高潮
        main_climax = None
        if climax_summary:
            main_climax = max(climax_summary, key=lambda c: c["peak_tension"])

        return {
            "drama_id": did,
            "title": title,
            "total_scenes": len(scene_stats),
            "avg_tension": round(sum(s["tension"] for s in scene_stats) / max(1, len(scene_stats)), 2),
            "tension_curve": tension_curve,
            "top_tension_scenes": top_scenes,
            "climax_segments": climax_summary,
            "main_climax": main_climax,
        }


    def analyze_similarity(self,
                           memory_id: str,
                           limit: int = 10,
                           min_similarity: float = 0.3) -> List[Dict[str, Any]]:
        """相似度分析（v5.2.2 新增）

        分析指定记忆与其他记忆的相似度。

        Args:
            memory_id: 目标记忆 ID
            limit: 返回数量
            min_similarity: 最低相似度阈值

        Returns:
            相似记忆列表，包含相似度分数
        """
        entry = self.get_memory(memory_id)
        if not entry:
            return []

        conn = self._get_conn()

        # 使用 FTS5 全文搜索找相似内容
        # v5.5.4 fix: 排除软删除记忆，防止回收站内容泄露
        # v6.6.1 修复（缺陷 #8）：原始 content 直接作 MATCH 参数，含
        # " ( : 等 FTS5 特殊字符必抛 OperationalError 静默降级 LIKE，
        # 相似度分析对这类记忆系统性降质。复用 IndexEngine 的
        # _escape_fts5_query 转义为短语查询（失败仍走 LIKE 兜底）。
        fts_query = entry.content[:200]
        try:
            from mindforge.core.indexer import IndexEngine
            fts_query = IndexEngine._escape_fts5_query(fts_query)
        except Exception:
            fts_query = entry.content[:200]
        try:
            rows = conn.execute(
                "SELECT m.id, m.content, m.category, m.layer, m.importance, m.starred, "
                "bm25(memory_fts) as relevance "
                "FROM memory_fts "
                "JOIN memories m ON memory_fts.rowid = m.rowid "
                "WHERE memory_fts MATCH ? AND m.id != ? AND m.category != 'trash' "
                "ORDER BY relevance "
                "LIMIT ?",
                (fts_query, memory_id, limit * 2)
            ).fetchall()
        except sqlite3.OperationalError:
            # FTS 搜索失败，回退到 LIKE 搜索
            keywords = entry.content.split()[:5]
            if not keywords:
                return []

            query = "SELECT id, content, category, layer, importance, starred FROM memories WHERE id != ? AND category != 'trash' AND ("
            params = [memory_id]
            conditions = []
            for kw in keywords[:3]:
                # v5.3.3 安全加固：LIKE 通配符转义
                conditions.append("content LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like(kw)}%")
            query += " OR ".join(conditions) + ") LIMIT ?"
            params.append(limit * 2)

            rows = conn.execute(query, params).fetchall()

        results = []
        for row in rows:
            other_id = row[0]
            other_content = row[1]

            # 计算相似度（基于内容重叠）
            similarity = self._calculate_similarity(entry.content, other_content)

            if similarity >= min_similarity:
                results.append({
                    "memory_id": other_id,
                    "similarity": round(similarity, 3),
                    "content_preview": other_content[:100] + "..." if len(other_content) > 100 else other_content,
                    "category": row[2],
                    "layer": row[3],
                    "importance": row[4],
                    "starred": bool(row[5]),
                })

        # 按相似度排序
        results.sort(key=lambda x: x["similarity"], reverse=True)
        return results[:limit]


    def _calculate_similarity(self, text1: str, text2: str) -> float:
        """计算文本相似度（简化版 Jaccard 相似度）"""
        if not text1 or not text2:
            return 0.0

        # 简单的词集合相似度
        words1 = set(text1.lower().split())
        words2 = set(text2.lower().split())

        if not words1 or not words2:
            return 0.0

        intersection = len(words1 & words2)
        union = len(words1 | words2)

        if union == 0:
            return 0.0

        return intersection / union


    def batch_quality_score(self,
                            category: Optional[str] = None,
                            limit: int = 100) -> Dict[str, Any]:
        """批量质量评分（v5.2.2 新增）

        对指定范围内的记忆进行批量质量评分。

        Args:
            category: 分类过滤
            limit: 数量限制

        Returns:
            批量评分结果，包含统计信息
        """
        entries = self.list_memories(category=category, limit=limit)
        scores = []
        grades = {"优秀": 0, "良好": 0, "中等": 0, "及格": 0, "需改进": 0}

        for entry in entries:
            score_data = self.quality_score(entry.id)
            if score_data:
                scores.append(score_data)
                grades[score_data["grade"]] = grades.get(score_data["grade"], 0) + 1

        if not scores:
            return {"total": 0, "average_score": 0, "grades": grades, "scores": []}

        avg_score = sum(s["total_score"] for s in scores) / len(scores)

        return {
            "total": len(scores),
            "average_score": round(avg_score, 1),
            "grades": grades,
            "top_scores": sorted(scores, key=lambda x: x["total_score"], reverse=True)[:10],
            "low_scores": sorted(scores, key=lambda x: x["total_score"])[:10],
        }


    def get_audit_log(self,
                      memory_id: Optional[str] = None,
                      actor: Optional[str] = None,
                      limit: int = 100) -> List[AuditRecord]:
        """获取审计日志"""
        conn = self._get_conn()
        query = "SELECT * FROM audit_log WHERE 1=1"
        params = []

        if memory_id:
            query += " AND memory_id = ?"
            params.append(memory_id)
        if actor:
            query += " AND actor = ?"
            params.append(actor)

        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        rows = conn.execute(query, params).fetchall()
        return [AuditRecord(
            id=row["id"],
            action=row["action"],
            memory_id=row["memory_id"],
            actor=row["actor"],
            session_id=row["session_id"],
            privacy_level=row["privacy_level"],
            timestamp=row["timestamp"],
            details=self._safe_json_loads(row["details"], {}),
        ) for row in rows]


    def _online_backup_to(self, dest_path: Path) -> Path:
        """SQLite 官方在线备份 API 热拷贝（v5.9.5 数据完整性修复）。

        背景：本库默认 WAL 模式运行（见 __init__ PRAGMA journal_mode=WAL）。
        此前 backup()/create_backup() 直接 shutil.copy2 主库文件，会丢失
        尚未 checkpoint 到主库的 -wal 事务，造成备份比线上旧、恢复后数据回退。

        正确做法：用 source_conn.backup(dest_conn)——SQLite 官方在线备份 API，
        它在读取一致性快照的前提下把主库 + WAL 内容完整拷贝到目标库，
        即使拷贝期间有并发写也能得到一致状态。写完 .tmp 后 os.replace 原子
        改名，避免半截文件被 restore 读到。

        Returns:
            写入完成的目标 Path（与入参一致）
        """
        # v6.7.4 清理：hashlib 死 import（pyflakes F401）——拷贝路径不做哈希
        dest_path = Path(dest_path)
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".tmp")
        if tmp_path.exists():
            tmp_path.unlink()

        src = self._get_conn()
        dst = sqlite3.connect(str(tmp_path))
        try:
            # pages=-1 / sleep=0：单拍拷贝，WAL 下也能拿到一致快照
            src.backup(dst, pages=-1, sleep=0.0)
        finally:
            dst.close()

        # 备份后立即对目标做完整性校验，损坏的备份不允许落盘
        chk = sqlite3.connect(str(tmp_path))
        try:
            row = chk.execute("PRAGMA integrity_check").fetchone()
        finally:
            chk.close()
        if row is None or str(row[0]).lower() != "ok":
            tmp_path.unlink(missing_ok=True)
            raise sqlite3.DatabaseError(
                f"备份完整性校验失败: {row[0] if row else '无结果'}")

        os.replace(str(tmp_path), str(dest_path))
        return dest_path


    def backup(self, backup_dir: str) -> Path:
        """备份数据库

        v5.6.1 安全修复：写入路径经 _safe_path 校验，防止路径遍历写敏感目录。
        """
        # v5.6.1 安全加固：写入路径校验（与 restore_backup 对齐）
        safe_dir = _safe_path(backup_dir, must_exist=False, allow_symlinks=False)
        backup_path = Path(safe_dir)
        backup_path.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dest = backup_path / f"memory_backup_{timestamp}.db"

        # 最终文件路径也做一次校验
        _safe_path(str(dest), must_exist=False, allow_symlinks=False)

        # v5.9.5：用 SQLite 在线备份 API 替代裸 copy2，WAL 模式下不丢未 checkpoint 事务
        self._online_backup_to(dest)
        # v5.6.5 P2 #14：与 create_backup 对齐，备份后自动轮转（保留最新 10 份）
        try:
            self.delete_old_backups(str(backup_path), keep_count=10)
        except Exception as _re:
            logger.error("backup rotation failed: %s", _re)
        return dest
