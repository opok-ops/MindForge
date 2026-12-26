"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    List,
    Optional,
    Tuple,
    _filter_unicode_ctrl,
    _limited_fetch,
    _with_rollback,
    json,
    logger,
    time,
    uuid,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class AnalyticsExtraMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def drama_episode_curve(self, drama_id: str) -> Dict[str, Any]:
        """分集张力曲线（v5.4.1 新增）

        按集聚合台词量、冲突词与强度词，生成全剧张力曲线，
        识别高潮集、波动率，并对曲线形态分类（上升/下降/
        中段高峰/平稳），辅助节奏诊断。
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) and drama_id else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drow = conn.execute(
            "SELECT id, title, total_episodes FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drow:
            return {"error": "短剧不存在"}
        title = drow[1] or "未命名"
        declared_eps = drow[2] if isinstance(drow[2], int) and drow[2] > 0 else 0

        conflict_words = {
            "不", "别", "错", "滚", "闭嘴", "打", "杀", "死",
            "no", "not", "stop", "hate", "fight", "kill",
            "冲突", "争吵", "背叛", "欺骗", "威胁", "逼迫",
        }
        intensity_words = {
            "必须", "马上", "立刻", "快", "紧急", "危险",
            "终于", "竟然", "居然", "到底", "不可能",
        }

        # 场景按集聚合
        srows = conn.execute(
            "SELECT episode, id FROM drama_scenes WHERE drama_id = ?",
            (did,)
        )
        ep_scenes: Dict[int, int] = {}
        scene_ids: List[str] = []
        for s in _limited_fetch(srows, limit=5000):
            ep = s[0] if isinstance(s[0], int) and s[0] > 0 else 0
            ep_scenes[ep] = ep_scenes.get(ep, 0) + 1
            scene_ids.append(s[1])

        # 台词按集聚合
        ep_lines: Dict[int, int] = {}
        ep_conflict: Dict[int, int] = {}
        ep_intensity: Dict[int, int] = {}
        ep_chars: Dict[int, set] = {}
        lrows = conn.execute(
            "SELECT episode, line_text, character_id FROM drama_lines WHERE drama_id = ?",
            (did,)
        )
        for ln in _limited_fetch(lrows, limit=10000):
            ep = ln[0] if isinstance(ln[0], int) and ln[0] > 0 else 0
            text = (ln[1] or "").lower()
            ep_lines[ep] = ep_lines.get(ep, 0) + 1
            ep_conflict[ep] = ep_conflict.get(ep, 0) + sum(1 for w in conflict_words if w in text)
            ep_intensity[ep] = ep_intensity.get(ep, 0) + sum(1 for w in intensity_words if w in text)
            if ln[2]:
                ep_chars.setdefault(ep, set()).add(ln[2])

        all_eps = sorted(set(ep_scenes.keys()) | set(ep_lines.keys()))
        if not all_eps:
            return {
                "drama_id": did,
                "title": title,
                "total_episodes": declared_eps,
                "curve": [],
                "climax_episode": None,
                "avg_tension": 0.0,
                "volatility": 0.0,
                "shape": "no_data",
                "suggestions": ["暂无场景/台词数据，无法生成张力曲线。"],
            }

        raw_scores: Dict[int, float] = {}
        for ep in all_eps:
            lc = ep_lines.get(ep, 0)
            cc = len(ep_chars.get(ep, set()))
            raw = (lc * 2 + ep_conflict.get(ep, 0) * 10
                   + ep_intensity.get(ep, 0) * 8 + cc * 3)
            raw_scores[ep] = float(raw)

        max_raw = max(raw_scores.values()) if raw_scores else 0.0
        curve: List[Dict[str, Any]] = []
        for ep in all_eps:
            tension = round(raw_scores[ep] / max_raw * 100.0, 1) if max_raw > 0 else 0.0
            curve.append({
                "episode": ep,
                "tension": tension,
                "scenes": ep_scenes.get(ep, 0),
                "lines": ep_lines.get(ep, 0),
            })

        climax = max(curve, key=lambda x: x["tension"])
        tensions = [p["tension"] for p in curve]
        avg_tension = round(sum(tensions) / len(tensions), 1)

        # 波动率：标准差 / 均值
        if avg_tension > 0:
            mean = sum(tensions) / len(tensions)
            var = sum((t - mean) ** 2 for t in tensions) / len(tensions)
            volatility = round((var ** 0.5) / mean, 3)
        else:
            volatility = 0.0

        # 形态分类：按顺序三段比较
        shape = "steady"
        if len(tensions) >= 3:
            third = max(1, len(tensions) // 3)
            def seg(part):
                return sum(part) / len(part) if part else 0.0
            s1 = seg(tensions[:third])
            s2 = seg(tensions[third:2 * third])
            s3 = seg(tensions[2 * third:])
            if s3 > s1 * 1.2 and s3 >= s2:
                shape = "rising"
            elif s1 > s3 * 1.2 and s1 >= s2:
                shape = "falling"
            elif s2 > s1 and s2 > s3:
                shape = "mid_peak"
            else:
                shape = "steady"

        suggestions: List[str] = []
        total_eps = declared_eps if declared_eps else len(all_eps)
        if climax["episode"] > 0 and total_eps > 0:
            pos = climax["episode"] / max(1, total_eps)
            if pos < 0.3:
                suggestions.append(f"高潮出现在第 {climax['episode']} 集（前段），后段可能缺乏张力，建议增设二次高潮")
            elif pos > 0.9:
                suggestions.append(f"高潮贴近结局（第 {climax['episode']} 集），整体铺垫充分")
        if volatility < 0.15 and len(tensions) >= 3:
            suggestions.append("各集张力差异较小，节奏偏平，建议制造更明显的起伏")
        if shape == "falling":
            suggestions.append("曲线整体走低，建议在中后段加强冲突或悬念")
        if not suggestions:
            suggestions.append("张力曲线健康，节奏把控良好")

        return {
            "drama_id": did,
            "title": title,
            "total_episodes": total_eps,
            "curve": curve,
            "climax_episode": climax["episode"],
            "climax_tension": climax["tension"],
            "avg_tension": avg_tension,
            "volatility": volatility,
            "shape": shape,
            "suggestions": suggestions,
        }


    def drama_screen_time(self, drama_id: str) -> Dict[str, Any]:
        """角色戏份平衡分析（v5.4.1 新增）

        统计每个角色的台词量、字数、出场场景与集数占比，
        计算群像平衡度（Top 占比 + 基尼系数），识别
        独角戏/双核/群像结构并给出建议。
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

        crows = conn.execute(
            "SELECT id, name, role FROM drama_characters WHERE drama_id = ?",
            (did,)
        )
        chars = _limited_fetch(crows, limit=1000)
        if not chars:
            return {
                "drama_id": did,
                "title": title,
                "total_lines": 0,
                "characters": [],
                "balance": {},
                "suggestions": ["暂无角色数据。"],
            }

        total_row = conn.execute(
            "SELECT COUNT(*) FROM drama_lines WHERE drama_id = ?",
            (did,)
        ).fetchone()
        total_lines = total_row[0] if total_row else 0

        char_stats: List[Dict[str, Any]] = []
        for c in chars:
            cid, cname, crole = c[0], c[1] or "未命名角色", c[2] or "supporting"
            lrow = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT scene_id), COUNT(DISTINCT episode) "
                "FROM drama_lines WHERE drama_id = ? AND character_id = ?",
                (did, cid)
            ).fetchone()
            line_count = lrow[0] or 0
            scene_count = lrow[1] or 0
            episode_count = lrow[2] or 0

            wrow = conn.execute(
                "SELECT COALESCE(SUM(LENGTH(line_text)), 0) "
                "FROM drama_lines WHERE drama_id = ? AND character_id = ?",
                (did, cid)
            ).fetchone()
            word_count = wrow[0] or 0

            share_pct = round(line_count / total_lines * 100, 2) if total_lines > 0 else 0.0
            char_stats.append({
                "char_id": cid,
                "name": cname,
                "role": crole,
                "line_count": line_count,
                "word_count": word_count,
                "scene_count": scene_count,
                "episode_count": episode_count,
                "share_pct": share_pct,
            })

        char_stats.sort(key=lambda x: -x["line_count"])
        for rank, cs in enumerate(char_stats, start=1):
            cs["rank"] = rank

        # 基尼系数（基于台词量）
        values = sorted([cs["line_count"] for cs in char_stats])
        n = len(values)
        total_val = sum(values)
        if n > 0 and total_val > 0:
            # v6.7.3 清理：cumulative 死变量——基尼系数已改用
            # weighted_sum 等价闭式，不再需要逐步累加
            weighted_sum = 0.0
            for i, v in enumerate(values, start=1):
                weighted_sum += i * v
            gini = round((2.0 * weighted_sum) / (n * total_val) - (n + 1.0) / n, 3)
            gini = max(0.0, min(1.0, gini))
        else:
            gini = 0.0

        top_share = char_stats[0]["share_pct"] if char_stats else 0.0
        top2_share = round(sum(cs["share_pct"] for cs in char_stats[:2]), 2) if len(char_stats) >= 2 else top_share
        if top_share >= 50.0:
            structure = "one_lead"
            structure_label = "独角戏结构"
        elif top2_share >= 70.0:
            structure = "dual_lead"
            structure_label = "双核结构"
        else:
            structure = "ensemble"
            structure_label = "群像结构"

        suggestions: List[str] = []
        zero_chars = [cs["name"] for cs in char_stats if cs["line_count"] == 0]
        if zero_chars:
            suggestions.append(f"角色 {('、'.join(zero_chars[:5]))} 没有台词，考虑删减或增加戏份")
        if structure == "one_lead" and n >= 4:
            suggestions.append("主角戏份占比过高，配角空间不足，可能影响群像丰满度")
        if structure == "ensemble" and gini < 0.15 and n >= 4:
            suggestions.append("群像戏份非常均衡，注意保持主线焦点，避免观众注意力分散")
        if not suggestions:
            suggestions.append("角色戏份分布合理")

        return {
            "drama_id": did,
            "title": title,
            "total_lines": total_lines,
            "characters": char_stats,
            "balance": {
                "top_character": char_stats[0]["name"] if char_stats else None,
                "top_share_pct": top_share,
                "top2_share_pct": top2_share,
                "gini_coefficient": gini,
                "structure": structure,
                "structure_label": structure_label,
            },
            "suggestions": suggestions,
        }


    def agent_influence_map(self,
                            agent_id: str,
                            days: int = 30) -> Dict[str, Any]:
        """Agent 记忆影响力图谱（v5.4.3 新增）

        分析指定 Agent 的记忆如何被其他 Agent 引用/关联，以及该 Agent
        引用了哪些其他 Agent 的记忆，构建双向影响力网络。

        影响力来源：
        - memory_links 表中的跨 Agent 关联
        - memories.metadata 中记录的 referenced_agents 字段
        - 共享标签/分类的间接关联

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            影响力图谱：节点列表、边列表、入度/出度排行、核心影响力 Agent
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        # v5.4.3 安全：参数化 SQL + 行数限制
        cur = conn.execute(
            "SELECT ml.source_id, ml.target_id, ml.link_type, "
            "m_src.source_agent AS src_agent, m_tgt.source_agent AS tgt_agent "
            "FROM memory_links ml "
            "JOIN memories m_src ON ml.source_id = m_src.id "
            "JOIN memories m_tgt ON ml.target_id = m_tgt.id "
            "WHERE (m_src.source_agent = ? OR m_tgt.source_agent = ?) "
            "AND m_src.created_at >= ? AND m_tgt.created_at >= ?",
            (aid, aid, since, since)
        )
        link_rows = _limited_fetch(cur, limit=5000)

        cur2 = conn.execute(
            "SELECT id, source_agent, metadata, category, tags, created_at "
            "FROM memories "
            "WHERE category != 'trash' AND created_at >= ? "
            "AND source_agent != ?",
            (since, aid)
        )
        meta_rows = _limited_fetch(cur2, limit=5000)

        nodes: Dict[str, Dict[str, Any]] = {}
        edges: List[Dict[str, Any]] = []

        def _ensure_node(nid: str):
            if nid and nid not in nodes:
                nodes[nid] = {
                    "agent_id": nid,
                    "influence_in": 0,
                    "influence_out": 0,
                    "shared_tags": 0,
                }

        _ensure_node(aid)

        for lr in link_rows:
            src_agent = lr[3] or ""
            tgt_agent = lr[4] or ""
            if not src_agent or not tgt_agent or src_agent == tgt_agent:
                continue
            _ensure_node(src_agent)
            _ensure_node(tgt_agent)

            if src_agent == aid:
                nodes[aid]["influence_in"] += 1
                nodes[tgt_agent]["influence_out"] += 1
                edges.append({
                    "from": tgt_agent,
                    "to": aid,
                    "type": lr[2] or "related",
                    "direction": "influences",
                })
            elif tgt_agent == aid:
                nodes[aid]["influence_out"] += 1
                nodes[tgt_agent]["influence_in"] += 1
                edges.append({
                    "from": aid,
                    "to": tgt_agent,
                    "type": lr[2] or "related",
                    "direction": "influences",
                })

        for mr in meta_rows:
            other_agent = mr[1] or ""
            if not other_agent:
                continue
            try:
                meta = json.loads(mr[2]) if mr[2] else {}
            except (json.JSONDecodeError, TypeError):
                meta = {}
            ref_agents = meta.get("referenced_agents", [])
            if not isinstance(ref_agents, list):
                continue
            if aid in ref_agents:
                _ensure_node(other_agent)
                nodes[aid]["influence_out"] += 1
                nodes[other_agent]["influence_in"] += 1
                edges.append({
                    "from": aid,
                    "to": other_agent,
                    "type": "metadata_ref",
                    "direction": "influences",
                })

        # 共享标签的间接关联
        aid_tags_cur = conn.execute(
            "SELECT tags FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
            (aid, since)
        )
        aid_tag_rows = _limited_fetch(aid_tags_cur, limit=2000)
        aid_tags: set = set()
        for tr in aid_tag_rows:
            try:
                tags = json.loads(tr[0]) if tr[0] else []
            except (json.JSONDecodeError, TypeError):
                tags = []
            if isinstance(tags, list):
                aid_tags.update(t[:64] for t in tags if isinstance(t, str) and t)

        if aid_tags:
            for mr in meta_rows:
                other_agent = mr[1] or ""
                if not other_agent or other_agent == aid:
                    continue
                try:
                    tags = json.loads(mr[3]) if mr[3] else []
                except (json.JSONDecodeError, TypeError):
                    tags = []
                if not isinstance(tags, list):
                    continue
                other_tags = set(t[:64] for t in tags if isinstance(t, str) and t)
                shared = aid_tags & other_tags
                if shared:
                    _ensure_node(other_agent)
                    nodes[other_agent]["shared_tags"] = len(shared)

        node_list = sorted(nodes.values(),
                           key=lambda x: x["influence_in"] + x["influence_out"],
                           reverse=True)
        top_influencers = [n for n in node_list if n["agent_id"] != aid][:10]

        total_edges = len(edges)
        return {
            "agent_id": aid,
            "days": days,
            "total_nodes": len(nodes),
            "total_edges": total_edges,
            "nodes": node_list[:50],
            "edges": edges[:200],
            "top_influencers": top_influencers,
            "self_influence_in": nodes[aid]["influence_in"],
            "self_influence_out": nodes[aid]["influence_out"],
            "influence_score": round(
                (nodes[aid]["influence_out"] * 2 + nodes[aid]["influence_in"]) /
                max(1, total_edges), 4
            ) if total_edges else 0.0,
        }


    def memory_overlap(self,
                       agent_id_a: str,
                       agent_id_b: str,
                       days: int = 30) -> Dict[str, Any]:
        """记忆重叠分析（v5.4.3 新增）

        分析两个 Agent 的记忆在标签、分类、关键词层面的重叠度，
        识别共同知识领域和各自独有的知识领域。

        Args:
            agent_id_a: Agent A ID
            agent_id_b: Agent B ID
            days: 回溯天数（1-365）

        Returns:
            重叠分析：标签重叠率、分类重叠率、共享标签、独有标签、
            共享分类、Jaccard 相似度
        """
        conn = self._get_conn()
        aid_a = _filter_unicode_ctrl(agent_id_a[:128]) if isinstance(agent_id_a, str) else ""
        aid_b = _filter_unicode_ctrl(agent_id_b[:128]) if isinstance(agent_id_b, str) else ""
        if not aid_a or not aid_b:
            return {"error": "两个 Agent ID 都不能为空"}
        if aid_a == aid_b:
            return {"error": "两个 Agent ID 不能相同"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        def _get_agent_tags_cats(aid: str) -> Tuple[set, set, List[str]]:
            cur = conn.execute(
                "SELECT tags, category, content FROM memories "
                "WHERE source_agent = ? AND category != 'trash' AND created_at >= ?",
                (aid, since)
            )
            rows = _limited_fetch(cur, limit=5000)
            tags_set: set = set()
            cats_set: set = set()
            contents: List[str] = []
            for r in rows:
                try:
                    tags = json.loads(r[0]) if r[0] else []
                except (json.JSONDecodeError, TypeError):
                    tags = []
                if isinstance(tags, list):
                    for t in tags:
                        if isinstance(t, str) and t:
                            tags_set.add(t[:64])
                if r[1]:
                    cats_set.add(r[1][:64])
                if r[2]:
                    contents.append(r[2][:200])
            return tags_set, cats_set, contents

        tags_a, cats_a, contents_a = _get_agent_tags_cats(aid_a)
        tags_b, cats_b, contents_b = _get_agent_tags_cats(aid_b)

        shared_tags = tags_a & tags_b
        unique_tags_a = tags_a - tags_b
        unique_tags_b = tags_b - tags_a
        tag_union = tags_a | tags_b
        tag_jaccard = round(len(shared_tags) / len(tag_union), 4) if tag_union else 0.0
        tag_overlap_pct = round(len(shared_tags) / len(tags_a) * 100, 2) if tags_a else 0.0

        shared_cats = cats_a & cats_b
        unique_cats_a = cats_a - cats_b
        unique_cats_b = cats_b - cats_a
        cat_union = cats_a | cats_b
        cat_jaccard = round(len(shared_cats) / len(cat_union), 4) if cat_union else 0.0

        stop_words = {
            "的", "了", "和", "是", "就", "都", "而", "及", "与", "在",
            "the", "a", "an", "and", "or", "is", "are", "was", "were",
            "to", "of", "in", "for", "on", "at", "by", "it", "as",
        }

        def _extract_keywords(texts: List[str], top_n: int = 50) -> set:
            kw: Dict[str, int] = {}
            for text in texts:
                words = text.lower().split()
                for w in words:
                    w = w.strip(".,!?;:\"'()[]{}").strip()
                    if len(w) >= 2 and w not in stop_words:
                        kw[w] = kw.get(w, 0) + 1
                clean = "".join(c for c in text if c.isalpha())
                for i in range(len(clean) - 1):
                    gram = clean[i:i + 2]
                    if gram not in stop_words:
                        kw[gram] = kw.get(gram, 0) + 1
            return set(sorted(kw, key=kw.get, reverse=True)[:top_n])

        kw_a = _extract_keywords(contents_a)
        kw_b = _extract_keywords(contents_b)
        shared_kw = kw_a & kw_b
        kw_jaccard = round(len(shared_kw) / len(kw_a | kw_b), 4) if (kw_a | kw_b) else 0.0

        overall_sim = round(
            tag_jaccard * 0.4 + cat_jaccard * 0.3 + kw_jaccard * 0.3, 4
        )

        return {
            "agent_a": aid_a,
            "agent_b": aid_b,
            "days": days,
            "tags": {
                "shared": sorted(shared_tags),
                "unique_a": sorted(unique_tags_a),
                "unique_b": sorted(unique_tags_b),
                "overlap_pct": tag_overlap_pct,
                "jaccard": tag_jaccard,
            },
            "categories": {
                "shared": sorted(shared_cats),
                "unique_a": sorted(unique_cats_a),
                "unique_b": sorted(unique_cats_b),
                "jaccard": cat_jaccard,
            },
            "keywords": {
                "shared_count": len(shared_kw),
                "shared": sorted(shared_kw)[:20],
                "jaccard": kw_jaccard,
            },
            "overall_similarity": overall_sim,
            "similarity_level": (
                "high" if overall_sim >= 0.5 else
                "medium" if overall_sim >= 0.2 else
                "low"
            ),
        }


    def conflict_graph(self,
                       agent_id: str,
                       days: int = 30) -> Dict[str, Any]:
        """记忆冲突检测图（v5.4.3 新增）

        检测同一 Agent 记忆中潜在的知识冲突：相同标签/分类下
        重要性差异显著的记忆对，或内容关键词高度重叠但重要性
        矛盾的记忆对。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            冲突图：冲突节点对、冲突类型、严重度分布、冲突密度
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        days = max(1, min(365, int(days)))
        now = time.time()
        since = now - days * 86400

        cur = conn.execute(
            "SELECT id, content, category, tags, importance, created_at "
            "FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND created_at >= ? "
            "ORDER BY created_at DESC",
            (aid, since)
        )
        rows = _limited_fetch(cur, limit=3000)

        if len(rows) < 2:
            return {
                "agent_id": aid,
                "days": days,
                "total_memories": len(rows),
                "conflicts": [],
                "conflict_count": 0,
                "severity_distribution": {"high": 0, "medium": 0, "low": 0},
                "conflict_density": 0.0,
            }

        memories: List[Dict[str, Any]] = []
        for r in rows:
            try:
                tags = json.loads(r[3]) if r[3] else []
            except (json.JSONDecodeError, TypeError):
                tags = []
            if not isinstance(tags, list):
                tags = []
            memories.append({
                "id": r[0],
                "content": (r[1] or "")[:200],
                "category": r[2] or "general",
                "tags": set(t[:64] for t in tags if isinstance(t, str) and t),
                "importance": (r[4] or "MEDIUM").upper(),
                "created_at": r[5] or now,
            })

        imp_order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

        conflicts: List[Dict[str, Any]] = []
        severity_dist = {"high": 0, "medium": 0, "low": 0}

        n = len(memories)
        max_pairs = min(n * (n - 1) // 2, 50000)

        checked = 0
        for i in range(n):
            if checked >= max_pairs:
                break
            for j in range(i + 1, n):
                if checked >= max_pairs:
                    break
                checked += 1

                mi = memories[i]
                mj = memories[j]

                same_cat = mi["category"] == mj["category"]
                tag_overlap = mi["tags"] & mj["tags"]
                tag_shared = len(tag_overlap) > 0

                if not (same_cat or tag_shared):
                    continue

                imp_diff = abs(
                    imp_order.get(mi["importance"], 1) -
                    imp_order.get(mj["importance"], 1)
                )

                words_i = set(mi["content"].lower().split())
                words_j = set(mj["content"].lower().split())
                content_overlap = words_i & words_j
                content_overlap_count = len(content_overlap)

                if content_overlap_count < 2 and not tag_shared:
                    continue

                if imp_diff >= 2 and content_overlap_count >= 3:
                    severity = "high"
                elif imp_diff >= 1 and content_overlap_count >= 2:
                    severity = "medium"
                else:
                    severity = "low"

                severity_dist[severity] += 1

                conflicts.append({
                    "memory_a": {
                        "id": mi["id"],
                        "content_preview": mi["content"][:80],
                        "importance": mi["importance"],
                        "category": mi["category"],
                    },
                    "memory_b": {
                        "id": mj["id"],
                        "content_preview": mj["content"][:80],
                        "importance": mj["importance"],
                        "category": mj["category"],
                    },
                    "shared_tags": sorted(tag_overlap)[:10],
                    "content_overlap_words": sorted(content_overlap)[:10],
                    "importance_diff": imp_diff,
                    "severity": severity,
                    "conflict_type": (
                        "importance_contradiction" if imp_diff >= 2 else
                        "tag_content_overlap" if tag_shared else
                        "content_similarity"
                    ),
                })

        severity_order = {"high": 0, "medium": 1, "low": 2}
        conflicts.sort(key=lambda x: severity_order.get(x["severity"], 3))

        total_pairs = n * (n - 1) // 2
        conflict_density = round(len(conflicts) / max(1, total_pairs), 4)

        return {
            "agent_id": aid,
            "days": days,
            "total_memories": n,
            "conflicts": conflicts[:100],
            "conflict_count": len(conflicts),
            "severity_distribution": severity_dist,
            "conflict_density": conflict_density,
            "top_conflict_tags": sorted(
                set(t for c in conflicts[:50] for t in c["shared_tags"])
            )[:20],
        }


    def drama_quote_map(self,
                        drama_id: str) -> Dict[str, Any]:
        """经典台词地图（v5.4.3 新增）

        将短剧中的经典台词映射到集/场景/角色维度，分析经典台词的
        分布密度、角色贡献度和集数集中度。

        Args:
            drama_id: 短剧 ID

        Returns:
            台词地图：按集分布、按角色分布、按场景分布、台词时间线、
            经典密度评级
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama_row = conn.execute(
            "SELECT title, total_episodes FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drama_row:
            return {"error": "短剧不存在"}
        title = drama_row[0] or "未命名"
        total_eps = drama_row[1] or 0

        cur = conn.execute(
            "SELECT id, scene_id, character_id, character_name, line_text, "
            "episode, is_classic, created_at "
            "FROM drama_lines WHERE drama_id = ? "
            "ORDER BY episode ASC, created_at ASC",
            (did,)
        )
        rows = _limited_fetch(cur, limit=10000)

        if not rows:
            return {
                "drama_id": did,
                "title": title,
                "total_lines": 0,
                "classic_count": 0,
                "by_episode": {},
                "by_character": {},
                "by_scene": {},
                "timeline": [],
                "density_rating": "no_data",
            }

        total_lines = len(rows)
        classic_lines = [r for r in rows if r[6]]
        classic_count = len(classic_lines)

        by_episode: Dict[int, Dict[str, Any]] = {}
        by_character: Dict[str, Dict[str, Any]] = {}
        by_scene: Dict[str, Dict[str, Any]] = {}
        timeline: List[Dict[str, Any]] = []

        for r in rows:
            ep = r[5] or 0
            char_id = r[2] or ""
            char_name = r[3] or "未知角色"
            scene_id = r[1] or ""
            is_classic = bool(r[6])
            line_text = (r[4] or "")[:100]

            if ep not in by_episode:
                by_episode[ep] = {"total": 0, "classic": 0, "classic_lines": []}
            by_episode[ep]["total"] += 1
            if is_classic:
                by_episode[ep]["classic"] += 1
                if len(by_episode[ep]["classic_lines"]) < 5:
                    by_episode[ep]["classic_lines"].append({
                        "text": line_text,
                        "character": char_name,
                    })

            char_key = char_id or char_name
            if char_key not in by_character:
                by_character[char_key] = {
                    "name": char_name,
                    "total": 0,
                    "classic": 0,
                    "classic_lines": [],
                }
            by_character[char_key]["total"] += 1
            if is_classic:
                by_character[char_key]["classic"] += 1
                if len(by_character[char_key]["classic_lines"]) < 3:
                    by_character[char_key]["classic_lines"].append(line_text)

            if scene_id:
                if scene_id not in by_scene:
                    by_scene[scene_id] = {"total": 0, "classic": 0}
                by_scene[scene_id]["total"] += 1
                if is_classic:
                    by_scene[scene_id]["classic"] += 1

            if is_classic:
                timeline.append({
                    "episode": ep,
                    "scene_id": scene_id,
                    "character": char_name,
                    "text": line_text,
                })

        classic_ratio = classic_count / total_lines if total_lines else 0
        if classic_ratio >= 0.15:
            density_rating = "rich"
        elif classic_ratio >= 0.08:
            density_rating = "moderate"
        elif classic_ratio >= 0.03:
            density_rating = "sparse"
        else:
            density_rating = "minimal"

        char_ranking = sorted(
            by_character.values(),
            key=lambda x: x["classic"],
            reverse=True
        )[:10]

        ep_classic_counts = [(ep, d["classic"]) for ep, d in by_episode.items()]
        ep_classic_counts.sort(key=lambda x: x[1], reverse=True)
        top_episodes = ep_classic_counts[:5]

        return {
            "drama_id": did,
            "title": title,
            "total_episodes": total_eps,
            "total_lines": total_lines,
            "classic_count": classic_count,
            "classic_ratio": round(classic_ratio, 4),
            "density_rating": density_rating,
            "by_episode": {str(k): v for k, v in sorted(by_episode.items())},
            "by_character": char_ranking,
            "by_scene": {k: v for k, v in sorted(by_scene.items())[:20]},
            "timeline": timeline[:50],
            "top_episodes": [{"episode": e, "classic_count": c} for e, c in top_episodes],
        }


    def character_growth(self,
                         drama_id: str,
                         character_id: str) -> Dict[str, Any]:
        """角色成长深度分析（v5.4.3 新增）

        在 character_arc 基础上深化分析：情感成长轨迹（台词情感变化）、
        对话复杂度演变（台词长度/词汇丰富度）、角色活跃度阶段划分。

        Args:
            drama_id: 短剧 ID
            character_id: 角色 ID

        Returns:
            成长分析：情感弧线、复杂度曲线、活跃度阶段、成长评分、
            成长总结
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        cid = character_id[:64] if isinstance(character_id, str) else ""
        if not did or not cid:
            return {"error": "短剧 ID 和角色 ID 不能为空"}

        char_row = conn.execute(
            "SELECT name, role, description FROM drama_characters WHERE id = ? AND drama_id = ?",
            (cid, did)
        ).fetchone()
        if not char_row:
            return {"error": "角色不存在"}
        char_name = char_row[0] or "未知"
        char_role = char_row[1] or "supporting"

        cur = conn.execute(
            "SELECT id, line_text, episode, scene_id, created_at "
            "FROM drama_lines WHERE drama_id = ? AND character_id = ? "
            "ORDER BY episode ASC, created_at ASC",
            (did, cid)
        )
        rows = _limited_fetch(cur, limit=5000)

        if not rows:
            return {
                "drama_id": did,
                "character_id": cid,
                "character_name": char_name,
                "total_lines": 0,
                "emotion_arc": [],
                "complexity_curve": [],
                "activity_stages": [],
                "growth_score": 0,
                "growth_summary": "无台词数据",
            }

        positive_words = {"好", "爱", "开心", "高兴", "希望", "幸福", "感谢",
                          "美", "喜欢", "成功", "赢", "胜利", "笑", "温暖",
                          "good", "love", "happy", "hope", "great", "win"}
        negative_words = {"坏", "恨", "伤心", "难过", "绝望", "愤怒", "怕",
                          "失败", "输", "哭", "痛", "苦", "死", "离开",
                          "bad", "hate", "sad", "angry", "fear", "lose", "fail"}

        total_lines = len(rows)

        ep_data: Dict[int, List[Dict[str, Any]]] = {}
        for r in rows:
            ep = r[2] or 0
            if ep not in ep_data:
                ep_data[ep] = []
            ep_data[ep].append({
                "id": r[0],
                "text": r[1] or "",
                "scene_id": r[3] or "",
            })

        emotion_arc: List[Dict[str, Any]] = []
        complexity_curve: List[Dict[str, Any]] = []

        for ep in sorted(ep_data.keys()):
            lines = ep_data[ep]
            texts = [ln["text"] for ln in lines]

            all_text = " ".join(texts).lower()
            pos_hits = sum(1 for w in positive_words if w in all_text)
            neg_hits = sum(1 for w in negative_words if w in all_text)
            if pos_hits > neg_hits:
                emotion = "positive"
            elif neg_hits > pos_hits:
                emotion = "negative"
            else:
                emotion = "neutral"
            emotion_score = round((pos_hits - neg_hits) / max(1, len(lines)), 4)

            emotion_arc.append({
                "episode": ep,
                "line_count": len(lines),
                "emotion": emotion,
                "emotion_score": emotion_score,
            })

            avg_len = round(sum(len(t) for t in texts) / len(texts), 1) if texts else 0
            words = set()
            for t in texts:
                words.update(t.lower().split())
                words.update(c for c in t if c.isalpha())
            vocab_size = len(words)
            complexity = round(vocab_size / max(1, len(texts)), 2)

            complexity_curve.append({
                "episode": ep,
                "avg_line_length": avg_len,
                "vocabulary_size": vocab_size,
                "complexity_score": complexity,
            })

        episodes = sorted(ep_data.keys())
        total_eps_count = len(episodes)
        if total_eps_count >= 3:
            third = max(1, total_eps_count // 3)
            early_eps = episodes[:third]
            mid_eps = episodes[third:third * 2]
            late_eps = episodes[third * 2:]

            early_lines = sum(len(ep_data[e]) for e in early_eps)
            mid_lines = sum(len(ep_data[e]) for e in mid_eps)
            late_lines = sum(len(ep_data[e]) for e in late_eps)

            activity_stages = [
                {"stage": "early", "episodes": early_eps, "line_count": early_lines},
                {"stage": "middle", "episodes": mid_eps, "line_count": mid_lines},
                {"stage": "late", "episodes": late_eps, "line_count": late_lines},
            ]

            if late_lines > early_lines * 1.3:
                activity_trend = "rising"
            elif early_lines > late_lines * 1.3:
                activity_trend = "declining"
            elif mid_lines > early_lines * 1.2 and mid_lines > late_lines * 1.2:
                activity_trend = "peak_middle"
            else:
                activity_trend = "stable"
        else:
            activity_stages = [{"stage": "all", "episodes": episodes,
                                "line_count": total_lines}]
            activity_trend = "insufficient_data"

        if len(emotion_arc) >= 2:
            first_emotion = emotion_arc[0]["emotion_score"]
            last_emotion = emotion_arc[-1]["emotion_score"]
            emotion_delta = last_emotion - first_emotion

            first_complexity = complexity_curve[0]["complexity_score"]
            last_complexity = complexity_curve[-1]["complexity_score"]
            complexity_delta = last_complexity - first_complexity

            growth_score = min(100, max(0, round(
                (emotion_delta * 30 + complexity_delta * 20 +
                 (1 if activity_trend == "rising" else 0) * 25 +
                 min(100, total_lines * 2) / 100 * 25)
            )))
        else:
            emotion_delta = 0
            complexity_delta = 0
            growth_score = min(100, round(total_lines * 2))

        if growth_score >= 70:
            growth_summary = f"角色「{char_name}」展现出显著的成长轨迹，" \
                             f"情感{'正向转变' if emotion_delta > 0 else '深度增加'}，" \
                             f"对话复杂度提升，活跃度{activity_trend}"
        elif growth_score >= 40:
            growth_summary = f"角色「{char_name}」有一定成长，" \
                             f"活跃度{activity_trend}，" \
                             f"情感和复杂度有所变化"
        else:
            growth_summary = f"角色「{char_name}」成长幅度有限，" \
                             f"活跃度{activity_trend}，" \
                             f"建议增加戏份或情感冲突"

        return {
            "drama_id": did,
            "character_id": cid,
            "character_name": char_name,
            "character_role": char_role,
            "total_lines": total_lines,
            "total_episodes_active": total_eps_count,
            "emotion_arc": emotion_arc,
            "complexity_curve": complexity_curve,
            "activity_stages": activity_stages,
            "activity_trend": activity_trend,
            "emotion_delta": round(emotion_delta, 4),
            "complexity_delta": round(complexity_delta, 4),
            "growth_score": growth_score,
            "growth_summary": growth_summary,
        }


    def scene_rhythm(self,
                     drama_id: str) -> Dict[str, Any]:
        """场景节奏分析（v5.4.3 新增）

        分析短剧各场景的台词密度、对话节奏和场景长度分布，
        识别快节奏/慢节奏场景，评估整体节奏健康度。

        Args:
            drama_id: 短剧 ID

        Returns:
            节奏分析：各场景节奏数据、节奏曲线、节奏分类、
            整体节奏评估、节奏建议
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama_row = conn.execute(
            "SELECT title FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drama_row:
            return {"error": "短剧不存在"}
        title = drama_row[0] or "未命名"

        cur_scenes = conn.execute(
            "SELECT id, episode, scene_number, title, content "
            "FROM drama_scenes WHERE drama_id = ? "
            "ORDER BY episode ASC, scene_number ASC",
            (did,)
        )
        scene_rows = _limited_fetch(cur_scenes, limit=2000)

        if not scene_rows:
            return {
                "drama_id": did,
                "title": title,
                "total_scenes": 0,
                "scene_rhythms": [],
                "rhythm_curve": [],
                "overall_pace": "no_data",
                "suggestions": [],
            }

        scene_data: Dict[str, Dict[str, Any]] = {}
        for sr in scene_rows:
            scene_data[sr[0]] = {
                "scene_id": sr[0],
                "episode": sr[1] or 0,
                "scene_number": sr[2] or 0,
                "title": sr[3] or "",
                "content_length": len(sr[4] or ""),
                "line_count": 0,
                "total_chars": 0,
                "speaker_count": 0,
                "speakers": set(),
            }

        cur_lines = conn.execute(
            "SELECT scene_id, character_id, line_text "
            "FROM drama_lines WHERE drama_id = ? AND scene_id != ''",
            (did,)
        )
        line_rows = _limited_fetch(cur_lines, limit=10000)

        for lr in line_rows:
            sid = lr[0] or ""
            if sid not in scene_data:
                continue
            scene_data[sid]["line_count"] += 1
            scene_data[sid]["total_chars"] += len(lr[2] or "")
            if lr[1]:
                scene_data[sid]["speakers"].add(lr[1])

        scene_rhythms: List[Dict[str, Any]] = []
        for sd in scene_data.values():
            sd["speaker_count"] = len(sd["speakers"])
            del sd["speakers"]

            line_count = sd["line_count"]
            total_chars = sd["total_chars"]
            avg_line_len = round(total_chars / line_count, 1) if line_count else 0

            content_len = max(1, sd["content_length"])
            density = round(line_count / content_len * 100, 2)

            if line_count == 0:
                pace = "silent"
            elif density >= 5.0 or line_count >= 20:
                pace = "fast"
            elif density >= 2.0 or line_count >= 8:
                pace = "moderate"
            else:
                pace = "slow"

            sd["avg_line_length"] = avg_line_len
            sd["density"] = density
            sd["pace"] = pace
            scene_rhythms.append(sd)

        scene_rhythms.sort(key=lambda x: (x["episode"], x["scene_number"]))

        rhythm_curve = [
            {
                "scene_id": sr["scene_id"],
                "episode": sr["episode"],
                "pace": sr["pace"],
                "line_count": sr["line_count"],
                "density": sr["density"],
            }
            for sr in scene_rhythms
        ]

        total_scenes = len(scene_rhythms)
        pace_counts = {"fast": 0, "moderate": 0, "slow": 0, "silent": 0}
        for sr in scene_rhythms:
            pace_counts[sr["pace"]] += 1

        active_scenes = total_scenes - pace_counts["silent"]
        if active_scenes == 0:
            overall_pace = "no_data"
        elif pace_counts["fast"] >= active_scenes * 0.5:
            overall_pace = "fast_paced"
        elif pace_counts["slow"] >= active_scenes * 0.5:
            overall_pace = "slow_paced"
        else:
            overall_pace = "balanced"

        pace_transitions = 0
        prev_pace = None
        for rc in rhythm_curve:
            if rc["pace"] in ("silent",):
                continue
            if prev_pace and prev_pace != rc["pace"]:
                pace_transitions += 1
            prev_pace = rc["pace"]

        rhythm_variability = round(
            pace_transitions / max(1, active_scenes), 4
        ) if active_scenes else 0

        suggestions: List[str] = []
        if pace_counts["silent"] > total_scenes * 0.3:
            suggestions.append(f"{pace_counts['silent']} 个场景无台词，考虑增加对话或删减空场景")
        if overall_pace == "fast_paced":
            suggestions.append("整体节奏偏快，建议穿插慢节奏场景以提供情感沉淀空间")
        if overall_pace == "slow_paced":
            suggestions.append("整体节奏偏慢，建议增加快节奏场景以提升观众注意力")
        if rhythm_variability < 0.1 and active_scenes >= 5:
            suggestions.append("节奏变化度低，建议增加快慢交替以增强观感层次")
        if not suggestions:
            suggestions.append("场景节奏分布合理，快慢搭配得当")

        return {
            "drama_id": did,
            "title": title,
            "total_scenes": total_scenes,
            "scene_rhythms": scene_rhythms[:100],
            "rhythm_curve": rhythm_curve[:200],
            "pace_distribution": pace_counts,
            "overall_pace": overall_pace,
            "rhythm_variability": rhythm_variability,
            "suggestions": suggestions,
        }


    def agent_memory_reinforce(self,
                               agent_id: str,
                               min_access_count: int = 3,
                               boost_importance: bool = True,
                               dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆强化（v5.4.8 新增）

        基于访问频率自动提升高频记忆的重要性等级。
        频繁被检索的记忆说明价值更高，应自动强化。

        Args:
            agent_id: Agent ID
            min_access_count: 最低访问次数阈值
            boost_importance: 是否自动提升重要性
            dry_run: 仅预览不执行

        Returns:
            {evaluated, reinforced, details}
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        # 查找高频记忆
        # v5.5.5 fix: 添加 privacy 用于审计日志
        # v5.6.3: min_access_count 筛选前刷挂账，避免漏掉窗口内访问
        self._flush_all_access()
        rows = conn.execute(
            "SELECT id, content, importance, access_count, privacy FROM memories "
            "WHERE source_agent = ? AND category != 'trash' AND access_count >= ?",
            (aid, min_access_count)
        ).fetchall()

        if not rows:
            return {
                "agent_id": aid,
                "evaluated": 0,
                "reinforced": 0,
                "details": [],
            }

        # 重要性升级路径
        imp_upgrade = {"LOW": "MEDIUM", "MEDIUM": "HIGH"}
        reinforced = 0
        details = []

        for r in rows:
            mem_id, content, cur_imp, access_cnt, privacy = r[0], r[1], (r[2] or "MEDIUM").upper(), r[3], r[4]
            new_imp = imp_upgrade.get(cur_imp)

            if new_imp and boost_importance:
                if not dry_run:
                    conn.execute(
                        "UPDATE memories SET importance = ?, updated_at = ? WHERE id = ?",
                        (new_imp, time.time(), mem_id)
                    )
                    # v5.5.5 fix: 审计日志记录真实隐私级别
                    self._add_audit("reinforce", mem_id, agent_id, "",
                                     privacy if privacy else "",
                                     details={"from": cur_imp, "to": new_imp})
                reinforced += 1
                details.append({
                    "id": mem_id,
                    "content": (content or "")[:80],
                    "access_count": access_cnt,
                    "from": cur_imp,
                    "to": new_imp,
                })

        if not dry_run and reinforced > 0:
            # v6.5.7：写路径缓存失效
            self._memory_cache.clear()
            conn.commit()

        return {
            "agent_id": aid,
            "evaluated": len(rows),
            "reinforced": reinforced,
            "dry_run": dry_run,
            "details": details[:50],
        }


    @_with_rollback
    def agent_shared_memories(self,
                              from_agent: str,
                              to_agent: str,
                              categories: Optional[List[str]] = None,
                              max_count: int = 50,
                              dry_run: bool = False) -> Dict[str, Any]:
        """跨 Agent 记忆共享（v5.4.8 新增）

        将一个 Agent 的记忆共享给另一个 Agent（复制，非移动）。
        共享后目标 Agent 可以检索到源 Agent 的知识。

        Args:
            from_agent: 源 Agent ID
            to_agent: 目标 Agent ID
            categories: 只共享指定分类（None/空列表表示全部；最多取前 10 个分类）
            max_count: 最大共享数量
            dry_run: 仅预览

        Returns:
            {shared_count, details}
        """
        conn = self._get_conn()
        from_aid = _filter_unicode_ctrl(from_agent[:128]) if isinstance(from_agent, str) else ""
        to_aid = _filter_unicode_ctrl(to_agent[:128]) if isinstance(to_agent, str) else ""

        if not from_aid or not to_aid:
            return {"error": "Agent ID 不能为空"}
        if from_aid == to_aid:
            return {"error": "不能共享给自身"}

        # v6.9.29：加密库下源记忆 content 为空串、明文存于密文列，必须按
        # _row_to_entry + _plaintext_for_index 解密正文做去重比对；共享新行
        # 重新加密落库（encrypted=1，content=''，绝不写明文 FTS），并在同一
        # 事务内同步盲索引（若 ready），保持 enc_cnt == total 加密库不变量，
        # 不污染后续 reset/rekey 预检。明文库保持原有行为契约完全不变。
        use_crypto = bool(self.encrypted and self.encryption)
        if use_crypto:
            query = "SELECT * FROM memories WHERE source_agent = ? AND category != 'trash'"
        else:
            query = "SELECT id, content, category, tags, importance, privacy, layer FROM memories WHERE source_agent = ? AND category != 'trash'"
        params: list = [from_aid]

        if categories:
            # v6.9.30：先截断到最多 10 个分类，再按截断后长度生成占位符与参数，
            # 修复传入 >10 个分类时 placeholders 与绑定参数数量不符（ProgrammingError）。
            categories = categories[:10]
            placeholders = ",".join(["?"] * len(categories))
            query += f" AND category IN ({placeholders})"
            params.extend(categories)

        query += " LIMIT ?"
        params.append(max(1, min(1000, max_count)))

        rows = conn.execute(query, params).fetchall()

        if not rows:
            return {"from_agent": from_aid, "to_agent": to_aid, "shared_count": 0, "details": []}

        # 批量去重：一次性获取目标 Agent 已有内容（加密库解密建明文集合，避免 N+1 查询）
        if use_crypto:
            existing_contents = set()
            for _er in conn.execute(
                "SELECT * FROM memories WHERE source_agent = ?", (to_aid,)
            ).fetchall():
                _plain = self._plaintext_for_index(self._row_to_entry(_er))
                if _plain:
                    existing_contents.add(_plain)
        else:
            existing_contents = set(
                r[0] for r in conn.execute(
                    "SELECT content FROM memories WHERE source_agent = ?", (to_aid,)
                ).fetchall()
            )

        shared = 0
        details = []
        now = time.time()
        blind_items: List[Tuple[str, str]] = []

        for r in rows:
            if use_crypto:
                mem_id = r["id"]
                content = self._plaintext_for_index(self._row_to_entry(r))
                if not content:
                    continue  # 密文损坏/解密失败不共享，避免产出空正文共享行
                category, tags = r["category"], r["tags"]
                importance, privacy, layer = r["importance"], r["privacy"], r["layer"]
            else:
                mem_id, content, category, tags, importance, privacy, layer = r
            # 检查目标 Agent 是否已有相同内容（O(1) 查找）
            if content in existing_contents:
                continue

            if not dry_run:
                new_id = str(uuid.uuid4())
                if use_crypto:
                    _blob = self.encryption.encrypt(content)
                    _cols = [
                        "id", "content", "ciphertext", "nonce", "salt",
                        "category", "tags", "importance", "privacy",
                        "memory_type", "layer", "source_agent",
                        "created_at", "updated_at", "last_accessed_at",
                        "access_count", "consolidation_count",
                        "forgetting_score", "strength", "starred", "pinned",
                        "metadata", "encrypted",
                    ]
                    _vals = [
                        new_id, "", _blob.ciphertext, _blob.nonce, _blob.salt,
                        category or "general", tags or "[]",
                        importance or "MEDIUM", privacy or "INTERNAL", "text",
                        layer or "short_term", to_aid, now, now, now,
                        0, 0, 0, 1.0, 0, 0, "{}", 1,
                    ]
                    conn.execute(
                        f"INSERT INTO memories ({', '.join(_cols)}) "
                        f"VALUES ({', '.join(['?'] * len(_cols))})",
                        _vals,
                    )
                    blind_items.append((new_id, content))
                    # 加密库与 add_memory 一致：不写明文 FTS，靠盲索引检索
                else:
                    conn.execute("""
                        INSERT INTO memories (
                            id, content, category, tags, importance, privacy, memory_type, layer,
                            source_agent, created_at, updated_at, last_accessed_at,
                            access_count, consolidation_count, forgetting_score, strength,
                            starred, pinned, metadata, encrypted
                        ) VALUES (?, ?, ?, ?, ?, ?, 'text', ?, ?, ?, ?, ?, 0, 0, 0, 1.0, 0, 0, '{}', 0)
                    """, (
                        new_id, content, category or "general", tags or "[]",
                        importance or "MEDIUM", privacy or "INTERNAL", layer or "short_term",
                        to_aid, now, now, now
                    ))
                    # 同步 FTS（失败时记录日志）
                    try:
                        conn.execute(
                            "INSERT INTO memory_fts (rowid, content, category, tags) "
                            "VALUES ((SELECT rowid FROM memories WHERE id = ?), ?, ?, ?)",
                            (new_id, content, category or "general", tags or "[]")
                        )
                    except Exception as e:
                        logger.warning("FTS sync failed for shared memory %s: %s", new_id, e)
                # 审计记录（并入本方法末尾统一 commit 的事务）
                # v5.5.5 fix: 审计日志记录真实隐私级别
                self._add_audit("share", new_id, to_aid, "",
                                 privacy if privacy else "", commit=False)

            shared += 1
            existing_contents.add(content)  # 更新去重集合
            details.append({
                "source_id": mem_id,
                "content_preview": (content or "")[:60],
                "category": category,
            })

        if not dry_run and shared > 0:
            if blind_items:
                self._blind_index_sync_tx(conn, blind_items)
            conn.commit()

        return {
            "from_agent": from_aid,
            "to_agent": to_aid,
            "shared_count": shared,
            "dry_run": dry_run,
            "details": details[:50],
        }


    def agent_knowledge_domains(self,
                                agent_id: str,
                                top_n: int = 10) -> Dict[str, Any]:
        """Agent 知识领域分析（v5.4.8 新增）

        基于记忆分类和标签分析 Agent 的知识分布。

        Args:
            agent_id: Agent ID
            top_n: 返回前 N 个领域

        Returns:
            {domains: [{name, count, tags}], total_memories}
        """
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        # 按分类统计
        cat_rows = conn.execute(
            "SELECT category, COUNT(*) as cnt FROM memories "
            "WHERE source_agent = ? AND category != 'trash' "
            "GROUP BY category ORDER BY cnt DESC LIMIT ?",
            (aid, top_n)
        ).fetchall()

        domains = []
        for cat, cnt in cat_rows:
            # 获取该分类下最常见的标签
            tag_rows = conn.execute(
                "SELECT tags FROM memories WHERE source_agent = ? AND category = ? LIMIT 100",
                (aid, cat)
            ).fetchall()

            tag_counts: Dict[str, int] = {}
            for tr in tag_rows:
                try:
                    tags = json.loads(tr[0]) if tr[0] and tr[0].strip().startswith('[') else []
                    for t in tags:
                        if isinstance(t, str) and t:
                            tag_counts[t] = tag_counts.get(t, 0) + 1
                except (json.JSONDecodeError, TypeError):
                    pass

            top_tags = sorted(tag_counts.items(), key=lambda x: -x[1])[:5]

            domains.append({
                "name": cat or "general",
                "count": cnt,
                "top_tags": [t[0] for t in top_tags],
            })

        total = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE source_agent = ? AND category != 'trash'",
            (aid,)
        ).fetchone()[0]

        return {
            "agent_id": aid,
            "total_memories": total,
            "domains": domains,
        }


    def drama_generate_scene(self,
                             drama_id: str,
                             scene_title: str,
                             characters: Optional[List[str]] = None,
                             mood: str = "neutral",
                             setting: str = "") -> Dict[str, Any]:
        """AI 短剧场景生成（v5.4.8 新增）

        基于剧本上下文生成新场景的框架结构。
        生成内容包括：场景描述、角色对话提示、情感基调建议。

        Args:
            drama_id: 短剧 ID
            scene_title: 场景标题
            characters: 参与角色列表
            mood: 情感基调 (neutral/happy/sad/tense/romantic)
            setting: 场景设置描述

        Returns:
            {scene_id, title, structure, suggestions}
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:128]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        # 获取短剧信息
        drama = conn.execute(
            "SELECT id, title, genre FROM drama_series WHERE id = ?", (did,)
        ).fetchone()

        if not drama:
            return {"error": "短剧不存在"}

        drama_title = drama[1] or "未知短剧"
        genre = drama[2] or "general"

        # 获取已有场景数量
        scene_count = conn.execute(
            "SELECT COUNT(*) FROM drama_scenes WHERE drama_id = ?", (did,)
        ).fetchone()[0]

        # 获取角色信息
        char_list = []
        if characters:
            for cname in characters[:10]:
                char = conn.execute(
                    "SELECT id, name, role FROM drama_characters WHERE drama_id = ? AND name = ?",
                    (did, cname[:128])
                ).fetchone()
                if char:
                    char_list.append({"id": char[0], "name": char[1], "role": char[2]})

        # 生成场景结构
        scene_id = str(uuid.uuid4())
        now = time.time()

        # 情感基调映射
        mood_templates = {
            "happy": "轻松愉快的氛围，角色之间互动积极正面",
            "sad": "悲伤沉重的氛围，可能有离别或失落的情节",
            "tense": "紧张悬疑的氛围，冲突即将爆发或正在进行",
            "romantic": "温馨浪漫的氛围，角色之间情感升温",
            "neutral": "平稳叙事的氛围，推进剧情发展",
        }
        mood_desc = mood_templates.get(mood, mood_templates["neutral"])

        # 生成场景建议
        suggestions = []
        if genre == "romance":
            suggestions.append("可以加入角色之间的微妙互动或误会")
            suggestions.append("考虑设置一个促进感情发展的契机")
        elif genre == "suspense":
            suggestions.append("埋下一个伏笔或线索供后续揭示")
            suggestions.append("制造一个出乎意料的转折")
        elif genre == "comedy":
            suggestions.append("加入一个幽默的误会或巧合")
            suggestions.append("角色可以有夸张但可爱的反应")
        else:
            suggestions.append("确保场景推进了主线剧情")
            suggestions.append("考虑角色在这个场景中的成长或变化")

        if scene_count == 0:
            suggestions.insert(0, "这是开场场景，需要建立世界观和主要角色")
        suggestions.append(f"情感基调：{mood_desc}")

        # 存储场景
        scene_data = {
            "title": scene_title[:256],
            "description": f"{setting or scene_title}\n\n[{mood_desc}]",
            "mood": mood,
            "characters": [c["name"] for c in char_list],
            "generated": True,
            "suggestions": suggestions,
        }

        conn.execute("""
            INSERT INTO drama_scenes (
                id, drama_id, episode, scene_number, title, content,
                tags, metadata, created_at
            ) VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?)
        """, (
            scene_id, did, scene_count + 1, scene_title[:256],
            scene_data["description"],
            json.dumps([mood], ensure_ascii=False),
            json.dumps(scene_data, ensure_ascii=False), now
        ))
        conn.commit()

        return {
            "scene_id": scene_id,
            "drama_id": did,
            "drama_title": drama_title,
            "title": scene_title,
            "scene_order": scene_count + 1,
            "mood": mood,
            "mood_description": mood_desc,
            "characters": char_list,
            "suggestions": suggestions,
        }


    def drama_emotion_timeline(self,
                               drama_id: str) -> Dict[str, Any]:
        """短剧情感时间线（v5.4.8 新增）

        分析短剧各场景的情感走向，生成情感曲线。

        Args:
            drama_id: 短剧 ID

        Returns:
            {drama_id, title, emotion_points, trend, summary}
        """
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:128]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama = conn.execute(
            "SELECT id, title FROM drama_series WHERE id = ?", (did,)
        ).fetchone()

        if not drama:
            return {"error": "短剧不存在"}

        title = drama[1] or "未知短剧"

        # 获取所有场景（按集数和场景号排序）
        scenes = conn.execute(
            "SELECT id, title, content, scene_number FROM drama_scenes "
            "WHERE drama_id = ? ORDER BY episode, scene_number",
            (did,)
        ).fetchall()

        if not scenes:
            return {
                "drama_id": did,
                "title": title,
                "emotion_points": [],
                "trend": "no_data",
                "summary": "暂无场景数据",
            }

        # 情感关键词
        emotion_lexicon = {
            "positive": {"好", "开心", "成功", "爱", "喜", "乐", "幸福", "happy", "love", "joy", "success"},
            "negative": {"坏", "悲伤", "失败", "恨", "悲", "痛", "绝望", "sad", "hate", "pain", "fail"},
            "tense": {"紧张", "危险", "冲突", "对抗", "危机", "tense", "danger", "conflict", "crisis"},
            "calm": {"平静", "安宁", "日常", "悠闲", "calm", "peace", "quiet", "daily"},
        }

        emotion_points = []
        emotion_values = []

        for scene in scenes:
            scene_id, scene_title, description, order = scene
            text = ((scene_title or "") + " " + (description or "")).lower()

            # 计算各情感得分
            scores = {}
            for emotion, keywords in emotion_lexicon.items():
                score = sum(1 for kw in keywords if kw in text)
                scores[emotion] = score

            # 主导情感
            dominant = max(scores, key=scores.get) if any(scores.values()) else "neutral"
            intensity = sum(scores.values())

            # 情感值 (-2 到 +2)
            value = 0
            if scores["positive"] > scores["negative"]:
                value = min(2, scores["positive"] - scores["negative"])
            elif scores["negative"] > scores["positive"]:
                value = max(-2, -(scores["negative"] - scores["positive"]))

            if scores["tense"] > 2:
                # 紧张场景增加波动
                value = value * 0.5 if value > 0 else value * 1.5

            emotion_values.append(value)
            emotion_points.append({
                "scene_id": scene_id,
                "scene_order": order,
                "title": (scene_title or "")[:50],
                "dominant_emotion": dominant,
                "intensity": intensity,
                "emotion_value": round(value, 2),
            })

        # 分析趋势
        if len(emotion_values) < 2:
            trend = "insufficient_data"
        else:
            # 简单线性趋势
            n = len(emotion_values)
            x_mean = (n - 1) / 2
            y_mean = sum(emotion_values) / n
            numerator = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(emotion_values))
            denominator = sum((i - x_mean) ** 2 for i in range(n))

            slope = numerator / denominator if denominator > 0 else 0

            if slope > 0.3:
                trend = "ascending"  # 情感走向积极
            elif slope < -0.3:
                trend = "descending"  # 情感走向消极
            elif abs(slope) <= 0.1:
                trend = "stable"  # 情感平稳
            else:
                # 检查波动
                diffs = [abs(emotion_values[i] - emotion_values[i-1]) for i in range(1, n)]
                avg_diff = sum(diffs) / len(diffs)
                if avg_diff > 1.0:
                    trend = "volatile"  # 情感波动大
                else:
                    trend = "moderate"  # 适度变化

        # 生成摘要
        summary_parts = []
        if trend == "ascending":
            summary_parts.append("剧情情感走向逐渐积极，可能是从困境走向圆满")
        elif trend == "descending":
            summary_parts.append("剧情情感走向逐渐消极，可能是悲剧或困境加深")
        elif trend == "volatile":
            summary_parts.append("剧情情感波动较大，充满戏剧性转折")
        elif trend == "stable":
            summary_parts.append("剧情情感较为平稳，叙事节奏均匀")
        else:
            summary_parts.append("剧情情感变化适度，节奏把控良好")

        pos_count = sum(1 for p in emotion_points if p["dominant_emotion"] == "positive")
        neg_count = sum(1 for p in emotion_points if p["dominant_emotion"] == "negative")
        tense_count = sum(1 for p in emotion_points if p["dominant_emotion"] == "tense")

        if pos_count > len(emotion_points) * 0.4:
            summary_parts.append("整体基调偏积极")
        elif neg_count > len(emotion_points) * 0.4:
            summary_parts.append("整体基调偏沉重")
        if tense_count > 0:
            summary_parts.append(f"有 {tense_count} 个紧张场景")

        return {
            "drama_id": did,
            "title": title,
            "total_scenes": len(emotion_points),
            "emotion_points": emotion_points,
            "trend": trend,
            "summary": "。".join(summary_parts),
        }
