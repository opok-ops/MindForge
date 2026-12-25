"""MindForge 存储引擎领域 mixin（v6.9.28 O11 机械拆分自 storage.py，方法体逐字保留）。"""

from mindforge.core.storage import (
    Any,
    Dict,
    List,
    Optional,
    Tuple,
    _filter_unicode_ctrl,
    json,
    logger,
    sqlite3,
    time,
    uuid,
)

# 运行期由 storage.py 在组合类定义后注入（占位避免导入期循环依赖）
StorageEngine: object = None


class ConflictAdvancedMixin:
    """领域方法集合（O11 机械拆分包）：由 storage.StorageEngine 继承组合。"""

    def _ensure_snapshots_table(self):
        """确保记忆快照表存在（v5.5.0 新增）"""
        conn = self._get_conn()
        conn.execute("""
            CREATE TABLE IF NOT EXISTS memory_snapshots (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                label TEXT DEFAULT '',
                memory_count INTEGER DEFAULT 0,
                snapshot_data TEXT DEFAULT '{}',
                categories TEXT DEFAULT '{}',
                created_at REAL NOT NULL
            )
        """)
        conn.commit()


    def agent_memory_snapshot(self, agent_id: str, label: str = "") -> Dict[str, Any]:
        """Agent 记忆快照（v5.5.0 新增）"""
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        self._ensure_snapshots_table()

        # 获取该 Agent 的所有记忆
        rows = conn.execute(
            "SELECT id, content, category, tags, importance, privacy, layer, "
            "access_count, created_at, updated_at FROM memories "
            "WHERE source_agent = ? AND category != 'trash'",
            (aid,)
        ).fetchall()

        # 按分类统计
        categories: Dict[str, int] = {}
        snapshot_entries = []
        for r in rows:
            cat = r[2] or "general"
            categories[cat] = categories.get(cat, 0) + 1
            snapshot_entries.append({
                "id": r[0],
                "content_preview": (r[1] or "")[:100],
                "category": cat,
                "importance": r[4] or "MEDIUM",
                "layer": r[6] or "short_term",
                "access_count": r[7] or 0,
            })

        snapshot_id = str(uuid.uuid4())
        now = time.time()

        conn.execute(
            "INSERT INTO memory_snapshots (id, agent_id, label, memory_count, snapshot_data, categories, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (snapshot_id, aid, label or "", len(rows),
             json.dumps(snapshot_entries[:500], ensure_ascii=False),
             json.dumps(categories, ensure_ascii=False), now)
        )
        conn.commit()

        return {
            "snapshot_id": snapshot_id,
            "agent_id": aid,
            "label": label or "",
            "memory_count": len(rows),
            "created_at": now,
            "categories": categories,
            "sample_entries": snapshot_entries[:10],
        }


    def agent_memory_deduplicate(self, agent_id: str,
                                   similarity_threshold: float = 0.85,
                                   dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆去重（v5.5.0 新增）"""
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        # v5.6.3: 去重按访问计数排序，先刷挂账
        self._flush_all_access()
        rows = conn.execute(
            "SELECT id, content, category, tags, importance, access_count FROM memories "
            "WHERE source_agent = ? AND category != 'trash' ORDER BY access_count DESC",
            (aid,)
        ).fetchall()

        if len(rows) < 2:
            return {
                "agent_id": aid,
                "evaluated": len(rows),
                "duplicates_found": 0,
                "merged": 0,
                "groups": [],
                "dry_run": dry_run,
            }

        # 基于内容相似度检测重复（使用简单的字符级 Jaccard + 标签匹配）
        def content_similarity(a: str, b: str) -> float:
            if not a or not b:
                return 0.0
            # 简单的字符集合 Jaccard 相似度
            set_a = set(a.lower())
            set_b = set(b.lower())
            if not set_a or not set_b:
                return 0.0
            intersection = len(set_a & set_b)
            union = len(set_a | set_b)
            return intersection / union if union > 0 else 0.0

        merged_ids = set()
        groups = []
        duplicates_found = 0
        merged = 0
        pending_audits = []

        try:
            for i, r1 in enumerate(rows):
                if r1[0] in merged_ids:
                    continue
                group = {"keep": r1[0], "keep_preview": (r1[1] or "")[:60], "duplicates": []}
                for j, r2 in enumerate(rows):
                    if i >= j or r2[0] in merged_ids:
                        continue
                    # 同分类才考虑去重
                    if (r1[2] or "") != (r2[2] or ""):
                        continue
                    sim = content_similarity(r1[1] or "", r2[1] or "")
                    if sim >= similarity_threshold:
                        group["duplicates"].append({
                            "id": r2[0],
                            "preview": (r2[1] or "")[:60],
                            "similarity": round(sim, 3),
                        })
                        duplicates_found += 1
                        if not dry_run:
                            existing_meta = conn.execute(
                                "SELECT metadata FROM memories WHERE id = ?", (r2[0],)
                            ).fetchone()
                            try:
                                meta = json.loads(existing_meta["metadata"]) if existing_meta and existing_meta["metadata"] else {}
                            except (json.JSONDecodeError, TypeError, KeyError):
                                meta = {}
                            meta["merged_into"] = r1[0]
                            meta["dedup_similarity"] = sim
                            meta["_original_category"] = r2[2]
                            conn.execute(
                                "UPDATE memories SET category = 'trash', updated_at = ?, metadata = ? WHERE id = ?",
                                (time.time(), json.dumps(meta, ensure_ascii=False), r2[0])
                            )
                            pending_audits.append(("deduplicate_merge", r2[0], aid, "", "",
                                {"merged_into": r1[0], "dedup_similarity": round(sim, 3)}))
                            merged += 1
                        merged_ids.add(r2[0])
                if group["duplicates"]:
                    groups.append(group)

            if not dry_run and merged > 0:
                # v6.5.7：写路径缓存失效
                self._memory_cache.clear()
                conn.commit()
                for audit_args in pending_audits:
                    self._add_audit(*audit_args)
        except sqlite3.Error as e:
            conn.rollback()
            logger.error("agent_memory_deduplicate failed: %s", e)
            return {"error": f"数据库操作失败: {e}", "agent_id": aid}

        return {
            "agent_id": aid,
            "evaluated": len(rows),
            "duplicates_found": duplicates_found,
            "merged": merged,
            "groups": groups[:20],
            "dry_run": dry_run,
        }


    def agent_memory_health_check(self, agent_id: str) -> Dict[str, Any]:
        """Agent 记忆健康检查（v5.5.0 新增）"""
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        rows = conn.execute(
            "SELECT id, importance, layer, access_count, created_at, updated_at, "
            "last_accessed_at, category, privacy, encrypted FROM memories "
            "WHERE source_agent = ? AND category != 'trash'",
            (aid,)
        ).fetchall()

        total = len(rows)
        if total == 0:
            return {
                "agent_id": aid,
                "overall_score": 0,
                "total_memories": 0,
                "dimensions": {},
                "issues": ["该 Agent 暂无记忆数据"],
                "recommendations": ["建议开始添加记忆以建立知识库"],
            }

        now = time.time()
        issues = []
        recommendations = []

        # 1. 层级分布
        layer_dist: Dict[str, int] = {}
        for r in rows:
            layer = r[2] or "short_term"
            layer_dist[layer] = layer_dist.get(layer, 0) + 1

        short_pct = layer_dist.get("short_term", 0) / total * 100
        if short_pct > 80:
            issues.append(f"短期记忆占比过高（{short_pct:.1f}%），建议执行记忆巩固")
            recommendations.append("运行 consolidate() 将高频短期记忆提升为长期记忆")

        # 2. 重要性分布
        imp_dist: Dict[str, int] = {}
        for r in rows:
            imp = r[1] or "MEDIUM"
            imp_dist[imp] = imp_dist.get(imp, 0) + 1

        # 3. 访问活跃度
        never_accessed = sum(1 for r in rows if (r[3] or 0) == 0)
        never_pct = never_accessed / total * 100
        if never_pct > 50:
            issues.append(f"{never_pct:.1f}% 的记忆从未被访问，可能存在冗余")
            recommendations.append("运行 agent_memory_deduplicate() 清理重复和低价值记忆")

        # 4. 遗忘风险（超过90天未访问的非永久记忆）
        at_risk = 0
        for r in rows:
            last_acc = r[6] or r[5] or 0
            layer = r[2] or "short_term"
            if layer != "permanent" and (now - last_acc) > 90 * 86400:
                at_risk += 1
        at_risk_pct = at_risk / total * 100
        if at_risk_pct > 30:
            issues.append(f"{at_risk_pct:.1f}% 的记忆超过90天未访问，存在遗忘风险")
            recommendations.append("考虑对重要记忆执行记忆强化或提升为永久记忆")

        # 5. 分类均衡度
        cat_dist: Dict[str, int] = {}
        for r in rows:
            cat = r[7] or "general"
            cat_dist[cat] = cat_dist.get(cat, 0) + 1
        dominant_cat = max(cat_dist, key=cat_dist.get)
        dominant_pct = cat_dist[dominant_cat] / total * 100
        if dominant_pct > 70 and len(cat_dist) > 1:
            issues.append(f"分类不均衡：'{dominant_cat}' 占比 {dominant_pct:.1f}%")

        # 6. 加密状态
        unencrypted = sum(1 for r in rows if not r[9])
        if unencrypted > 0:
            issues.append(f"{unencrypted} 条记忆未加密")
            recommendations.append("建议启用加密以保护敏感记忆")

        # 计算综合健康分（0-100）
        score = 100
        score -= min(30, short_pct * 0.2)  # 短期占比扣分
        score -= min(20, never_pct * 0.2)  # 未访问扣分
        score -= min(20, at_risk_pct * 0.15)  # 遗忘风险扣分
        score -= min(10, len(issues) * 3)  # 问题数量扣分
        score = max(0, min(100, round(score)))

        dimensions = {
            "total_memories": total,
            "layer_distribution": layer_dist,
            "importance_distribution": imp_dist,
            "category_distribution": cat_dist,
            "never_accessed": never_accessed,
            "never_accessed_pct": round(never_pct, 1),
            "at_risk_forget": at_risk,
            "at_risk_pct": round(at_risk_pct, 1),
            "unencrypted": unencrypted,
        }

        if not issues:
            issues.append("记忆系统状态良好，未发现明显问题")

        return {
            "agent_id": aid,
            "overall_score": score,
            "total_memories": total,
            "dimensions": dimensions,
            "issues": issues,
            "recommendations": recommendations[:5],
        }


    def agent_memory_importance_recalibrate(self, agent_id: str,
                                              dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆重要度重校准（v5.5.0 新增）"""
        conn = self._get_conn()
        aid = _filter_unicode_ctrl(agent_id[:128]) if isinstance(agent_id, str) else ""
        if not aid:
            return {"error": "Agent ID 不能为空"}

        rows = conn.execute(
            "SELECT id, content, importance, access_count, created_at, updated_at, "
            "last_accessed_at, layer FROM memories "
            "WHERE source_agent = ? AND category != 'trash'",
            (aid,)
        ).fetchall()

        if not rows:
            return {
                "agent_id": aid,
                "evaluated": 0,
                "upgraded": 0,
                "downgraded": 0,
                "unchanged": 0,
                "details": [],
                "dry_run": dry_run,
            }

        now = time.time()
        imp_levels = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
        upgraded = 0
        downgraded = 0
        unchanged = 0
        details = []
        pending_audits = []

        try:
            for r in rows:
                mem_id, content, cur_imp, access_cnt, created, updated, last_acc, layer = r
                cur_imp = (cur_imp or "MEDIUM").upper()
                access_cnt = access_cnt or 0
                last_acc = last_acc or updated or created or now

                # 计算综合使用分（0-100）
                recency_days = (now - last_acc) / 86400
                recency_score = max(0, 100 - recency_days * 2)  # 每天扣2分
                frequency_score = min(100, access_cnt * 10)  # 每次访问10分，上限100
                age_days = (now - (created or now)) / 86400
                age_score = max(0, 100 - age_days * 0.5)  # 越新分越高

                usage_score = (recency_score * 0.4 + frequency_score * 0.4 + age_score * 0.2)

                # 确定目标重要性
                if usage_score >= 80:
                    target_imp = "CRITICAL"
                elif usage_score >= 55:
                    target_imp = "HIGH"
                elif usage_score >= 25:
                    target_imp = "MEDIUM"
                else:
                    target_imp = "LOW"

                cur_idx = imp_levels.index(cur_imp) if cur_imp in imp_levels else 1
                tgt_idx = imp_levels.index(target_imp)

                if tgt_idx > cur_idx:
                    upgraded += 1
                    action = "upgrade"
                elif tgt_idx < cur_idx:
                    downgraded += 1
                    action = "downgrade"
                else:
                    unchanged += 1
                    action = "unchanged"
                    continue  # 不变的不记录详情

                if not dry_run and action != "unchanged":
                    conn.execute(
                        "UPDATE memories SET importance = ?, updated_at = ? WHERE id = ?",
                        (target_imp, now, mem_id)
                    )
                    pending_audits.append(("recalibrate", mem_id, aid, "", "",
                        {"from": cur_imp, "to": target_imp, "usage_score": round(usage_score, 1)}))

                details.append({
                    "id": mem_id,
                    "content_preview": (content or "")[:60],
                    "from": cur_imp,
                    "to": target_imp,
                    "usage_score": round(usage_score, 1),
                    "access_count": access_cnt,
                    "action": action,
                })

            if not dry_run and (upgraded + downgraded) > 0:
                # v6.5.7：写路径缓存失效
                self._memory_cache.clear()
                conn.commit()
                for audit_args in pending_audits:
                    self._add_audit(*audit_args)
        except sqlite3.Error as e:
            conn.rollback()
            logger.error("agent_memory_importance_recalibrate failed: %s", e)
            return {"error": f"数据库操作失败: {e}", "agent_id": aid}

        return {
            "agent_id": aid,
            "evaluated": len(rows),
            "upgraded": upgraded,
            "downgraded": downgraded,
            "unchanged": unchanged,
            "details": details[:50],
            "dry_run": dry_run,
        }


    def drama_generate_episode(self, drama_id: str,
                                episode_number: int,
                                theme: str = "",
                                num_scenes: int = 3,
                                mood: str = "neutral") -> Dict[str, Any]:
        """AI 短剧分集生成（v5.5.0 新增）"""
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama = conn.execute(
            "SELECT id, title, genre, description FROM drama_series WHERE id = ?", (did,)
        ).fetchone()
        if not drama:
            return {"error": "短剧不存在"}

        drama_title = drama[1] or "未知短剧"
        genre = drama[2] or "drama"

        # 获取已有场景数
        existing_scenes = conn.execute(
            "SELECT COUNT(*) FROM drama_scenes WHERE drama_id = ? AND episode = ?",
            (did, episode_number)
        ).fetchone()[0]

        # 获取角色列表
        chars = conn.execute(
            "SELECT id, name, role, personality FROM drama_characters WHERE drama_id = ? LIMIT 10",
            (did,)
        ).fetchall()
        char_names = [c[1] for c in chars]

        # 场景模板（基于类型和集数）
        scene_templates = {
            "opening": ["建立场景", "引入冲突", "角色出场"],
            "development": ["冲突升级", "角色互动", "线索揭示"],
            "climax": ["高潮对峙", "真相揭露", "情感爆发"],
            "resolution": ["冲突解决", "情感收束", "伏笔回收"],
        }

        # 根据集数确定阶段
        if episode_number <= 1:
            phase = "opening"
        elif episode_number <= 3:
            phase = "development"
        elif episode_number <= 5:
            phase = "climax"
        else:
            phase = "resolution"

        base_templates = scene_templates.get(phase, scene_templates["development"])

        # 生成场景
        scenes = []
        now = time.time()
        for i in range(num_scenes):
            scene_idx = existing_scenes + i + 1
            title_base = base_templates[i % len(base_templates)]
            scene_title = f"第{episode_number}集 - {title_base}" if not theme else f"{theme} - {title_base}"

            # 场景内容建议
            content_parts = [f"【{title_base}】"]
            if i == 0:
                content_parts.append(f"本集主题：{theme or '推进剧情发展'}")
                content_parts.append(f"情感基调：{mood}")
            if char_names and i < len(char_names):
                content_parts.append(f"重点角色：{char_names[i % len(char_names)]}")
            content_parts.append("场景目的：推进剧情，展现角色性格变化")

            scene_id = str(uuid.uuid4())
            scene_data = {
                "scene_id": scene_id,
                "episode": episode_number,
                "scene_number": scene_idx,
                "title": scene_title,
                "content": "\n".join(content_parts),
                "mood": mood,
                "phase": phase,
                "generated": True,
            }
            scenes.append(scene_data)

            # 存储场景
            conn.execute("""
                INSERT INTO drama_scenes (
                    id, drama_id, episode, scene_number, title, content,
                    tags, metadata, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                scene_id, did, episode_number, scene_idx, scene_title,
                scene_data["content"], json.dumps([mood, phase], ensure_ascii=False),
                json.dumps(scene_data, ensure_ascii=False), now
            ))

        conn.commit()

        # 生成建议
        suggestions = [
            f"本集属于{phase}阶段，重点是{base_templates[0]}",
            f"建议围绕'{theme or '主线剧情'}'展开，保持{mood}的情感基调",
        ]
        if char_names:
            suggestions.append(f"可重点刻画角色：{', '.join(char_names[:3])}")
        if genre == "romance":
            suggestions.append("加入情感互动和微妙关系变化")
        elif genre == "suspense":
            suggestions.append("埋设线索，保持悬念感")

        return {
            "episode_id": f"ep_{episode_number}",
            "drama_id": did,
            "drama_title": drama_title,
            "episode_number": episode_number,
            "theme": theme or "",
            "phase": phase,
            "mood": mood,
            "scenes": scenes,
            "suggestions": suggestions,
        }


    def drama_character_dialogue(self, drama_id: str,
                                   character_name: str,
                                   context: str = "",
                                   emotion: str = "neutral",
                                   num_lines: int = 3) -> Dict[str, Any]:
        """AI 短剧角色台词生成（v5.5.0 新增）"""
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        # 查找角色
        char = conn.execute(
            "SELECT id, name, role, personality, description FROM drama_characters "
            "WHERE drama_id = ? AND name = ?",
            (did, character_name)
        ).fetchone()
        if not char:
            return {"error": f"角色 '{character_name}' 不存在"}

        char_id, name, role, personality, description = char

        # 获取角色历史台词风格
        past_lines = conn.execute(
            "SELECT line_text, context FROM drama_lines "
            "WHERE drama_id = ? AND character_name = ? ORDER BY created_at DESC LIMIT 20",
            (did, name)
        ).fetchall()

        # 情感模板
        emotion_styles = {
            "happy": ["太好了！", "真让人开心", "我就知道会这样"],
            "sad": ["怎么会这样...", "我很难过", "这太令人失望了"],
            "angry": ["岂有此理！", "我不能接受", "这太过分了"],
            "surprised": ["什么？！", "真的假的？", "这怎么可能！"],
            "tense": ["我们得小心", "情况不太对", "做好准备"],
            "neutral": ["原来如此", "我明白了", "这样啊"],
        }

        style_lines = emotion_styles.get(emotion, emotion_styles["neutral"])

        # 生成台词（基于角色性格和情感）
        generated_lines = []
        personality_traits = (personality or "").split("、") if personality else []

        for i in range(num_lines):
            base = style_lines[i % len(style_lines)]
            line = base
            # 根据角色角色调整
            if role == "protagonist":
                line = f"{line} 我们必须继续前进。"
            elif role == "antagonist":
                line = f"{line} 这还没完。"
            elif role == "mentor":
                line = f"{line} 记住这个教训。"
            # 根据性格调整
            if personality_traits:
                trait = personality_traits[i % len(personality_traits)]
                if "冷静" in trait or "理性" in trait:
                    line = f"（冷静地）{line}"
                elif "热情" in trait or "活泼" in trait:
                    line = f"（热情地）{line}"

            generated_lines.append({
                "line_id": f"gen_{i}_{int(time.time())}",
                "character": name,
                "emotion": emotion,
                "text": line,
                "context_note": context[:100] if context else "",
            })

        # 上下文分析
        context_analysis = {
            "character": name,
            "role": role or "unknown",
            "personality": personality or "",
            "past_lines_count": len(past_lines),
            "requested_emotion": emotion,
            "context": context[:200] if context else "",
        }

        return {
            "character": name,
            "character_id": char_id,
            "drama_id": did,
            "emotion": emotion,
            "lines": generated_lines,
            "context_analysis": context_analysis,
        }


    def drama_plot_twist_suggest(self, drama_id: str,
                                   num_suggestions: int = 3) -> Dict[str, Any]:
        """AI 短剧剧情反转建议（v5.5.0 新增）"""
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama = conn.execute(
            "SELECT id, title, genre, description FROM drama_series WHERE id = ?", (did,)
        ).fetchone()
        if not drama:
            return {"error": "短剧不存在"}

        drama_title = drama[1] or "未知短剧"
        genre = drama[2] or "drama"

        # 获取已有场景和角色
        scenes = conn.execute(
            "SELECT title, content FROM drama_scenes WHERE drama_id = ? ORDER BY episode, scene_number LIMIT 50",
            (did,)
        ).fetchall()
        chars = conn.execute(
            "SELECT name, role, description FROM drama_characters WHERE drama_id = ? LIMIT 10",
            (did,)
        ).fetchall()

        # 当前剧情分析
        all_content = " ".join((s[0] or "") + " " + (s[1] or "") for s in scenes)
        current_analysis = {
            "total_scenes": len(scenes),
            "total_characters": len(chars),
            "genre": genre,
            "key_elements": [],
        }

        # 检测关键元素
        key_words = {"秘密": "秘密", "复仇": "复仇", "爱情": "感情线", "背叛": "背叛",
                     "真相": "真相", "身份": "身份谜团", "死亡": "生死", "失踪": "失踪"}
        for kw, label in key_words.items():
            if kw in all_content:
                current_analysis["key_elements"].append(label)

        # 反转类型库
        twist_templates = [
            {
                "type": "身份反转",
                "description": "某个角色的真实身份与表面完全不同",
                "setup": "在前期场景中暗示角色行为的异常之处",
                "impact": "颠覆观众对角色关系的认知，重新解读之前的剧情",
                "suitable_genres": ["suspense", "scifi", "fantasy", "drama"],
            },
            {
                "type": "背叛反转",
                "description": "最信任的角色原来是幕后黑手",
                "setup": "通过细节暗示该角色与反派有隐秘联系",
                "impact": "制造强烈的情感冲击，推动主角成长",
                "suitable_genres": ["suspense", "action", "drama", "romance"],
            },
            {
                "type": "时间线反转",
                "description": "故事的时间顺序被重新排列，过去与现在交织",
                "setup": "在叙事中留下时间线索的矛盾点",
                "impact": "让观众重新理解整个故事的因果关系",
                "suitable_genres": ["suspense", "scifi", "drama"],
            },
            {
                "type": "死亡反转",
                "description": "看似死亡的角色其实还活着，或以另一种形式存在",
                "setup": "不直接展示死亡过程，留下模糊的结局",
                "impact": "在关键时刻回归，制造高潮",
                "suitable_genres": ["suspense", "fantasy", "scifi", "action"],
            },
            {
                "type": "动机反转",
                "description": "反派的行为动机被揭示为正义或无奈",
                "setup": "展示反派行为的背景和苦衷",
                "impact": "模糊善恶边界，增加故事深度",
                "suitable_genres": ["drama", "suspense", "action"],
            },
            {
                "type": "关系反转",
                "description": "两个角色的真实关系与表面呈现的完全不同",
                "setup": "通过对话和互动留下关系的疑点",
                "impact": "改变角色互动的意义，增加戏剧张力",
                "suitable_genres": ["romance", "drama", "suspense"],
            },
        ]

        # 筛选适合当前类型的反转，不足时用通用反转补充
        suitable_twists = [t for t in twist_templates if genre in t["suitable_genres"]]
        # 补充通用反转（drama 类型适用的），确保数量足够
        if len(suitable_twists) < num_suggestions:
            general_twists = [t for t in twist_templates if t not in suitable_twists]
            suitable_twists.extend(general_twists)
        if not suitable_twists:
            suitable_twists = twist_templates

        # 生成建议
        twists = []
        for i in range(min(num_suggestions, len(suitable_twists))):
            twist = suitable_twists[i]
            # 结合当前角色个性化
            char_suggestion = ""
            if chars:
                char = chars[i % len(chars)]
                char_suggestion = f"可围绕角色'{char[0]}'展开此反转"

            twists.append({
                "twist_id": f"twist_{i}",
                "type": twist["type"],
                "description": twist["description"],
                "setup_method": twist["setup"],
                "story_impact": twist["impact"],
                "character_suggestion": char_suggestion,
                "dramatic_level": min(10, 6 + i),
            })

        recommendations = [
            "建议在剧情中段（约60%进度）设置主要反转",
            "反转前至少铺垫3个以上的伏笔线索",
            "反转后需要给观众足够的信息来重新理解剧情",
        ]

        return {
            "drama_id": did,
            "drama_title": drama_title,
            "current_analysis": current_analysis,
            "twists": twists,
            "recommendations": recommendations,
        }


    def drama_script_export(self, drama_id: str,
                             format: str = "standard") -> Dict[str, Any]:
        """AI 短剧剧本导出（v5.5.0 新增）"""
        conn = self._get_conn()
        did = _filter_unicode_ctrl(drama_id[:64]) if isinstance(drama_id, str) else ""
        if not did:
            return {"error": "短剧 ID 不能为空"}

        drama = conn.execute(
            "SELECT id, title, genre, description, total_episodes FROM drama_series WHERE id = ?",
            (did,)
        ).fetchone()
        if not drama:
            return {"error": "短剧不存在"}

        drama_title = drama[1] or "未知短剧"
        genre = drama[2] or "drama"
        description = drama[3] or ""

        # 获取所有场景（按集数和场景号排序）
        scenes = conn.execute(
            "SELECT id, episode, scene_number, title, content, location, time_of_day "
            "FROM drama_scenes WHERE drama_id = ? ORDER BY episode, scene_number",
            (did,)
        ).fetchall()

        # 获取所有台词
        lines = conn.execute(
            "SELECT scene_id, character_name, line_text, episode, timestamp, is_classic "
            "FROM drama_lines WHERE drama_id = ? ORDER BY episode, id",
            (did,)
        ).fetchall()

        # 按场景分组台词
        lines_by_scene: Dict[str, list] = {}
        for ln in lines:
            sid = ln[0] or ""
            if sid not in lines_by_scene:
                lines_by_scene[sid] = []
            lines_by_scene[sid].append(ln)

        # 生成剧本
        script_parts = []
        script_parts.append("=" * 60)
        script_parts.append(f"《{drama_title}》")
        script_parts.append(f"类型：{genre}")
        if description:
            script_parts.append(f"简介：{description}")
        script_parts.append("=" * 60)
        script_parts.append("")

        current_episode = -1
        total_scenes = len(scenes)
        total_lines = len(lines)

        for sc in scenes:
            sc_id, episode, scene_num, title, content, location, time_of_day = sc

            # 集数标题
            if episode != current_episode:
                current_episode = episode
                script_parts.append("")
                script_parts.append(f"{'─' * 40}")
                script_parts.append(f"第 {episode} 集")
                script_parts.append(f"{'─' * 40}")
                script_parts.append("")

            # 场景标题
            script_parts.append(f"【场景 {scene_num}】{title or ''}")
            if location:
                script_parts.append(f"地点：{location}")
            if time_of_day:
                script_parts.append(f"时间：{time_of_day}")
            script_parts.append("")

            # 场景描述
            if content:
                if format == "detailed":
                    script_parts.append(f"〔场景描述〕{content}")
                elif format == "condensed":
                    script_parts.append(f"〔{content[:100]}〕")
                else:
                    script_parts.append(f"〔{content}〕")
                script_parts.append("")

            # 台词
            scene_lines = lines_by_scene.get(sc_id, [])
            for ln in scene_lines:
                _, char_name, line_text, _, timestamp, is_classic = ln
                classic_mark = " ★" if is_classic else ""
                if format == "detailed" and timestamp:
                    script_parts.append(f"  {char_name or '旁白'}（{timestamp}）{classic_mark}：{line_text}")
                else:
                    script_parts.append(f"  {char_name or '旁白'}{classic_mark}：{line_text}")

            if scene_lines:
                script_parts.append("")

        script_content = "\n".join(script_parts)

        return {
            "drama_id": did,
            "title": drama_title,
            "format": format,
            "script_content": script_content,
            "total_scenes": total_scenes,
            "total_lines": total_lines,
            "total_episodes": len(set(sc[1] for sc in scenes)),
        }


    def get_hardware_profile(self) -> Dict[str, Any]:
        """获取硬件性能画像（v5.5.5 新增）

        返回当前设备的 CPU、内存、磁盘性能检测结果及推荐配置。
        """
        return self._hardware_profile


    def get_cache_stats(self) -> Dict[str, Any]:
        """获取缓存统计（v5.5.5 新增）

        返回记忆缓存的命中率、当前大小、最大容量等统计信息。
        """
        return self._memory_cache.stats()


    def adapt_retrieval_params(self, base_limit: int = 20) -> Dict[str, Any]:
        """根据硬件性能自适应调整检索参数（v5.5.5 新增）

        低配设备自动关闭向量检索，仅使用 FTS + 模糊匹配，
        同时降低返回数量和检索深度，减少资源占用。

        Args:
            base_limit: 基础检索数量上限

        Returns:
            调整后的参数字典：{limit, depth, use_vector, use_fts}
        """
        profile = self._hardware_profile
        level = profile["performance_level"]

        if level == "low":
            # 低配：关闭向量检索，降低数量和深度
            return {
                "limit": min(base_limit, profile["recommended_limit"]),
                "depth": profile["recommended_depth"],
                "use_vector": False,
                "use_fts": True,
            }
        elif level == "medium":
            # 中配：启用 FTS + 向量检索，适度限制
            return {
                "limit": min(base_limit, profile["recommended_limit"]),
                "depth": profile["recommended_depth"],
                "use_vector": True,
                "use_fts": True,
            }
        else:
            # 高配：完整启用，较高上限
            return {
                "limit": max(base_limit, profile["recommended_limit"]),
                "depth": profile["recommended_depth"],
                "use_vector": True,
                "use_fts": True,
            }


    def prefilter_memories(self, memory_ids: List[str],
                           query: str = "") -> Dict[str, Any]:
        """前置过滤：在将记忆送入大模型前，筛掉重复、低关联、过期的记忆。

        v5.5.5 新增。

        过滤规则（按顺序）：
        1. 去重：内容相似度 >= 0.85 的记忆只保留最新的一条（Jaccard 相似度）。
        2. 低关联过滤：如果提供了 query，计算记忆内容与 query 的关键词重叠率，得分 < 0.2 的移除。
        3. 过期过滤：对于有 expires_at 字段且已过期的记忆直接移除。
        4. 低质量过滤：内容长度 < 10 字符或纯空白的移除。

        Args:
            memory_ids: 候选记忆 ID 列表
            query: 可选查询文本，用于相关性计算

        Returns:
            字典结构：
            {
                "kept": [...],          # 保留的记忆 ID
                "removed": [...],       # 被过滤掉的记忆 ID
                "reasons": {id: reason},  # 每条被移除的原因
                "stats": {
                    "total": int,
                    "kept_count": int,
                    "removed_count": int,
                    "dedup": int,
                    "low_relevance": int,
                    "expired": int,
                    "low_quality": int,
                }
            }
        """
        import re as _re

        if not memory_ids:
            return {
                "kept": [],
                "removed": [],
                "reasons": {},
                "stats": {
                    "total": 0, "kept_count": 0, "removed_count": 0,
                    "dedup": 0, "low_relevance": 0, "expired": 0, "low_quality": 0,
                },
            }

        # v5.4.0 安全加固：ID 过滤
        cleaned_ids = []
        for mid in memory_ids:
            if not mid or not isinstance(mid, str):
                continue
            cid = self._strip_control(mid)[:64]
            if cid and cid not in cleaned_ids:
                cleaned_ids.append(cid)

        if not cleaned_ids:
            return {
                "kept": [],
                "removed": [],
                "reasons": {},
                "stats": {
                    "total": 0, "kept_count": 0, "removed_count": 0,
                    "dedup": 0, "low_relevance": 0, "expired": 0, "low_quality": 0,
                },
            }

        conn = self._get_conn()
        total = len(cleaned_ids)
        removed: List[str] = []
        reasons: Dict[str, str] = {}

        # 批量获取记忆
        placeholders = ",".join("?" * len(cleaned_ids))
        rows = conn.execute(
            f"SELECT id, content, created_at, expires_at, tags, importance "
            f"FROM memories WHERE id IN ({placeholders}) AND category != 'trash'",
            cleaned_ids,
        ).fetchall()

        # 构建记忆字典
        mem_map: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            content = row["content"] or ""
            mem_map[row["id"]] = {
                "id": row["id"],
                "content": content,
                "created_at": row["created_at"] or 0.0,
                "expires_at": float(row["expires_at"]) if row["expires_at"] else 0.0,
                "tags": self._safe_json_loads(row["tags"], []),
                "importance": row["importance"] or "MEDIUM",
            }

        # 当前存活的记忆 ID 列表（按顺序处理）
        current_ids = [mid for mid in cleaned_ids if mid in mem_map]

        # ---- 辅助函数：Jaccard 相似度 ----
        def _jaccard_sim(text_a: str, text_b: str) -> float:
            """基于字符级 bigram 的 Jaccard 相似度"""
            if not text_a or not text_b:
                return 0.0
            # 生成字符 bigram 集合
            def _bigrams(t: str) -> set:
                t = t.strip().lower()
                if len(t) < 2:
                    return {t} if t else set()
                return {t[i:i + 2] for i in range(len(t) - 1)}
            set_a = _bigrams(text_a)
            set_b = _bigrams(text_b)
            if not set_a or not set_b:
                return 0.0
            inter = len(set_a & set_b)
            union = len(set_a | set_b)
            return inter / union if union > 0 else 0.0

        # ---- 辅助函数：关键词重叠率 ----
        def _keyword_overlap(text: str, q: str) -> float:
            """基于关键词（中文按字、英文按词）的重叠率"""
            if not text or not q:
                return 0.0
            # 简单分词：中文单字 + 英文单词
            def _tokens(t: str) -> set:
                t = t.lower().strip()
                tokens = set()
                # 提取英文单词
                for m in _re.findall(r'[a-zA-Z]{2,}', t):
                    tokens.add(m)
                # 提取中文字符
                for ch in t:
                    if '\u4e00' <= ch <= '\u9fff':
                        tokens.add(ch)
                # 提取数字
                for m in _re.findall(r'\d+', t):
                    tokens.add(m)
                return tokens
            t_tokens = _tokens(text)
            q_tokens = _tokens(q)
            if not q_tokens:
                return 0.0
            overlap = len(t_tokens & q_tokens)
            return overlap / len(q_tokens) if len(q_tokens) > 0 else 0.0

        # ---- 第 1 步：去重 ----
        dedup_count = 0
        deduped_ids: List[str] = []
        # 按创建时间降序排列（最新在前），遍历时保留第一个，移除后续相似的
        sorted_by_time = sorted(
            current_ids,
            key=lambda mid: mem_map[mid]["created_at"],
            reverse=True,
        )
        seen_contents: List[str] = []
        for mid in sorted_by_time:
            content = mem_map[mid]["content"]
            is_dup = False
            for seen in seen_contents:
                if _jaccard_sim(content, seen) >= 0.85:
                    is_dup = True
                    break
            if is_dup:
                removed.append(mid)
                reasons[mid] = "dedup"
                dedup_count += 1
            else:
                seen_contents.append(content)
                deduped_ids.append(mid)
        # 保持原有顺序
        current_ids = [mid for mid in current_ids if mid in deduped_ids]

        # ---- 第 2 步：低关联过滤 ----
        low_rel_count = 0
        if query:
            query_clean = self._strip_control(query)
            relevant_ids = []
            for mid in current_ids:
                content = mem_map[mid]["content"]
                score = _keyword_overlap(content, query_clean)
                if score < 0.2:
                    removed.append(mid)
                    reasons[mid] = "low_relevance"
                    low_rel_count += 1
                else:
                    relevant_ids.append(mid)
            current_ids = relevant_ids

        # ---- 第 3 步：过期过滤 ----
        expired_count = 0
        now = time.time()
        non_expired = []
        for mid in current_ids:
            exp = mem_map[mid]["expires_at"]
            if exp > 0 and exp <= now:
                removed.append(mid)
                reasons[mid] = "expired"
                expired_count += 1
            else:
                non_expired.append(mid)
        current_ids = non_expired

        # ---- 第 4 步：低质量过滤 ----
        low_quality_count = 0
        high_quality = []
        for mid in current_ids:
            content = mem_map[mid]["content"]
            if len(content.strip()) < 10:
                removed.append(mid)
                reasons[mid] = "low_quality"
                low_quality_count += 1
            else:
                high_quality.append(mid)
        current_ids = high_quality

        kept = current_ids
        removed_count = len(removed)

        return {
            "kept": kept,
            "removed": removed,
            "reasons": reasons,
            "stats": {
                "total": total,
                "kept_count": len(kept),
                "removed_count": removed_count,
                "dedup": dedup_count,
                "low_relevance": low_rel_count,
                "expired": expired_count,
                "low_quality": low_quality_count,
            },
        }


    def detect_conflicts(self, memory_ids: Optional[List[str]] = None
                         ) -> List[Dict[str, Any]]:
        """事实冲突检测：识别内容相互矛盾的记忆对。

        v5.5.5 新增。

        检测策略：
        1. 数值/时间冲突：提取日期、数字，对比是否矛盾。
        2. 时间线冲突：时间表述顺序不一致。
        3. 事实陈述冲突：高度相似内容但一条含否定词。
        4. 标签冲突：相同实体但标签完全相反。

        Args:
            memory_ids: 可选记忆 ID 列表，不传则检测所有非 trash 记忆

        Returns:
            冲突列表，每个元素：
            {
                "conflict_id": str,
                "memory_a_id": str,
                "memory_b_id": str,
                "conflict_type": str,  # factual_contradiction / value_update / timeline_inconsistency
                "confidence": float,   # 0~1
                "description": str,
                "suggested_action": str,  # merge / keep_newer / keep_higher_importance / review_needed
            }
        """
        import re as _re

        conn = self._get_conn()

        # 获取候选记忆
        if memory_ids:
            cleaned_ids = []
            for mid in memory_ids:
                if not mid or not isinstance(mid, str):
                    continue
                cid = self._strip_control(mid)[:64]
                if cid and cid not in cleaned_ids:
                    cleaned_ids.append(cid)
            if not cleaned_ids:
                return []
            placeholders = ",".join("?" * len(cleaned_ids))
            rows = conn.execute(
                f"SELECT id, content, created_at, updated_at, tags, importance, "
                f"access_count FROM memories WHERE id IN ({placeholders}) "
                f"AND category != 'trash' AND encrypted = 0",
                cleaned_ids,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, content, created_at, updated_at, tags, importance, "
                "access_count FROM memories WHERE category != 'trash' AND encrypted = 0 "
                "ORDER BY created_at DESC LIMIT 500"
            ).fetchall()

        if len(rows) < 2:
            return []

        # 构建记忆数据
        memories: List[Dict[str, Any]] = []
        for row in rows:
            content = row["content"] or ""
            if len(content.strip()) < 3:
                continue
            tags_val = self._safe_json_loads(row["tags"], [])
            memories.append({
                "id": row["id"],
                "content": content,
                "created_at": row["created_at"] or 0.0,
                "updated_at": row["updated_at"] or 0.0,
                "tags": list(tags_val) if isinstance(tags_val, (list, tuple)) else [],
                "importance": row["importance"] or "MEDIUM",
                "access_count": row["access_count"] or 0,
            })

        if len(memories) < 2:
            return []

        conflicts: List[Dict[str, Any]] = []
        conflict_id_set = set()

        # ---- 辅助函数 ----
        def _make_cid(a_id: str, b_id: str) -> str:
            """生成稳定的冲突 ID（按字典序排列避免重复）"""
            if a_id < b_id:
                return f"conflict_{a_id}_{b_id}"
            return f"conflict_{b_id}_{a_id}"

        def _add_conflict(a: Dict, b: Dict, ctype: str,
                          confidence: float, desc: str, action: str):
            cid = _make_cid(a["id"], b["id"])
            if cid in conflict_id_set:
                return  # 避免重复
            conflict_id_set.add(cid)
            conflicts.append({
                "conflict_id": cid,
                "memory_a_id": a["id"],
                "memory_b_id": b["id"],
                "conflict_type": ctype,
                "confidence": round(confidence, 2),
                "description": desc,
                "suggested_action": action,
            })

        def _suggest_action(a: Dict, b: Dict) -> str:
            """根据重要度和时间建议处理方式"""
            imp_map = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
            a_imp = imp_map.get(a["importance"], 1)
            b_imp = imp_map.get(b["importance"], 1)
            imp_diff = abs(a_imp - b_imp)
            time_diff = abs(a["created_at"] - b["created_at"])

            if imp_diff >= 2:
                return "keep_higher_importance"
            if time_diff > 86400 * 7:  # 相差超过 7 天
                return "keep_newer"
            if imp_diff >= 1 and time_diff > 86400:
                return "keep_newer"
            return "review_needed"

        def _extract_numbers(text: str) -> List[Tuple[str, float]]:
            """提取文本中的数值及其上下文（前 2~4 个字符的关键词）"""
            results = []
            # 匹配 "关键词是/为/有/= 数字" 模式
            pattern = _re.compile(
                r'([\u4e00-\u9fa5A-Za-z]{1,6})(?:是|为|有|等于|=|：|:)\s*(\d+(?:\.\d+)?)'
            )
            for m in pattern.finditer(text):
                keyword = m.group(1)
                value = float(m.group(2))
                results.append((keyword, value))
            # 匹配 "数字+单位" 模式
            unit_pattern = _re.compile(
                r'(\d+(?:\.\d+)?)\s*(元|块|个|岁|年|月|天|小时|分钟|次|斤|公斤|克|千克|米|厘米|毫米|公里|km|kg|g|m|cm|mm)'
            )
            for m in unit_pattern.finditer(text):
                value = float(m.group(1))
                unit = m.group(2)
                results.append((unit, value))
            return results

        def _has_negation(text: str) -> bool:
            """检测文本中是否包含否定词"""
            neg_words = ["不是", "没有", "不会", "不能", "不可", "并非", "非也",
                         "没", "不", "否", "非", "无", "未", "莫", "勿", "别"]
            # 优先检测长词
            for w in sorted(neg_words, key=len, reverse=True):
                if w in text:
                    return True
            return False

        def _jaccard_sim(text_a: str, text_b: str) -> float:
            """字符 bigram Jaccard 相似度"""
            if not text_a or not text_b:
                return 0.0
            def _bigrams(t: str) -> set:
                t = t.strip().lower()
                if len(t) < 2:
                    return {t} if t else set()
                return {t[i:i + 2] for i in range(len(t) - 1)}
            sa = _bigrams(text_a)
            sb = _bigrams(text_b)
            if not sa or not sb:
                return 0.0
            inter = len(sa & sb)
            union = len(sa | sb)
            return inter / union if union > 0 else 0.0

        def _extract_dates(text: str) -> List[str]:
            """提取文本中的日期表述"""
            dates = []
            # YYYY-MM-DD / YYYY/MM/DD
            for m in _re.finditer(r'\d{4}[-/]\d{1,2}[-/]\d{1,2}', text):
                dates.append(m.group())
            # MM月DD日
            for m in _re.finditer(r'\d{1,2}月\d{1,2}日', text):
                dates.append(m.group())
            # 相对时间
            rel_patterns = ["今天", "昨天", "前天", "上周", "本周", "下周",
                            "上个月", "这个月", "下个月", "去年", "今年", "明年"]
            for rp in rel_patterns:
                if rp in text:
                    dates.append(rp)
            return dates

        # 相反标签对（用于标签冲突检测）
        opposite_tag_pairs = [
            {"happy", "sad"},
            {"good", "bad"},
            {"positive", "negative"},
            {"true", "false"},
            {"success", "failure"},
            {"like", "dislike"},
            {"开心", "难过"},
            {"好", "坏"},
            {"对", "错"},
            {"是", "否"},
            {"真", "假"},
            {"成功", "失败"},
            {"喜欢", "讨厌"},
            {"记得", "忘记"},
        ]

        # ---- 两两比较 ----
        n = len(memories)
        for i in range(n):
            for j in range(i + 1, n):
                mem_a = memories[i]
                mem_b = memories[j]
                content_a = mem_a["content"]
                content_b = mem_b["content"]

                # 跳过完全相同的（已由去重处理）
                if content_a == content_b:
                    continue

                sim = _jaccard_sim(content_a, content_b)

                # ---- 1. 数值/时间冲突检测 ----
                nums_a = _extract_numbers(content_a)
                nums_b = _extract_numbers(content_b)
                value_conflicts = []
                for kw_a, val_a in nums_a:
                    for kw_b, val_b in nums_b:
                        if kw_a == kw_b and val_a != val_b:
                            # 数值差异比例
                            if val_a > 0 and val_b > 0:
                                ratio = min(val_a, val_b) / max(val_a, val_b)
                                if ratio < 0.9:  # 差异超过 10%
                                    value_conflicts.append((kw_a, val_a, val_b))

                if value_conflicts and sim >= 0.3:
                    kw, va, vb = value_conflicts[0]
                    confidence = min(0.95, 0.5 + sim * 0.3 + 0.15 * len(value_conflicts))
                    desc = f"数值冲突：关键词「{kw}」在两条记忆中分别为 {va} 和 {vb}"
                    action = _suggest_action(mem_a, mem_b)
                    _add_conflict(mem_a, mem_b, "value_update", confidence, desc, action)
                    continue  # 已检测到冲突，跳过后续检测避免重复

                # ---- 2. 时间线冲突检测 ----
                dates_a = _extract_dates(content_a)
                dates_b = _extract_dates(content_b)
                if dates_a and dates_b and sim >= 0.25:
                    # 检测是否存在互斥的相对时间表述
                    rel_exclusive_pairs = [
                        ("上周", "本周"), ("上周", "下周"),
                        ("上个月", "这个月"), ("上个月", "下个月"),
                        ("去年", "今年"), ("去年", "明年"),
                        ("昨天", "今天"), ("前天", "昨天"),
                    ]
                    has_timeline_conflict = False
                    for ra, rb in rel_exclusive_pairs:
                        if (ra in content_a and rb in content_b) or \
                           (ra in content_b and rb in content_a):
                            has_timeline_conflict = True
                            break
                    if has_timeline_conflict:
                        confidence = min(0.85, 0.4 + sim * 0.4)
                        desc = "时间线冲突：两条记忆中的时间表述不一致"
                        action = _suggest_action(mem_a, mem_b)
                        _add_conflict(mem_a, mem_b, "timeline_inconsistency",
                                      confidence, desc, action)
                        continue

                # ---- 3. 事实陈述冲突（否定词检测）----
                if sim >= 0.6:
                    neg_a = _has_negation(content_a)
                    neg_b = _has_negation(content_b)
                    if neg_a != neg_b:  # 一条有否定词，一条没有
                        confidence = min(0.9, 0.5 + sim * 0.4)
                        desc = "事实陈述冲突：两条记忆内容高度相似但一条含否定表述"
                        action = _suggest_action(mem_a, mem_b)
                        _add_conflict(mem_a, mem_b, "factual_contradiction",
                                      confidence, desc, action)
                        continue

                # ---- 4. 标签冲突检测 ----
                tags_a = set(t.lower() for t in mem_a["tags"] if isinstance(t, str))
                tags_b = set(t.lower() for t in mem_b["tags"] if isinstance(t, str))
                if tags_a and tags_b:
                    has_tag_conflict = False
                    for pair in opposite_tag_pairs:
                        pair_lower = {p.lower() for p in pair}
                        if pair_lower.issubset(tags_a | tags_b) and \
                           not pair_lower.issubset(tags_a) and \
                           not pair_lower.issubset(tags_b):
                            # 一对相反标签分别在两条记忆中
                            if (pair_lower & tags_a) and (pair_lower & tags_b):
                                has_tag_conflict = True
                                break
                    if has_tag_conflict and sim >= 0.2:
                        confidence = min(0.75, 0.35 + sim * 0.3)
                        desc = "标签冲突：两条记忆包含相反的情感/状态标签"
                        action = _suggest_action(mem_a, mem_b)
                        _add_conflict(mem_a, mem_b, "factual_contradiction",
                                      confidence, desc, action)

        # 按置信度降序排列
        conflicts.sort(key=lambda c: c["confidence"], reverse=True)
        return conflicts


    def resolve_conflict(self, conflict: Dict[str, Any],
                         strategy: str = "auto") -> Optional[str]:
        """冲突解决：根据策略处理冲突。

        v5.5.5 新增。

        strategy 可选：
        - "auto": 自动选择（优先更新的 > 重要度高的 > 访问次数多的）
        - "keep_a": 保留 memory_a，将 memory_b 移入 trash
        - "keep_b": 保留 memory_b，将 memory_a 移入 trash
        - "merge": 合并两条（复用 merge_memories 逻辑，较新的作为 target）

        Args:
            conflict: 冲突字典，需包含 memory_a_id 和 memory_b_id
            strategy: 解决策略

        Returns:
            保留的记忆 ID，失败返回 None
        """
        if not conflict or not isinstance(conflict, dict):
            return None

        a_id = conflict.get("memory_a_id", "")
        b_id = conflict.get("memory_b_id", "")

        if not a_id or not b_id:
            return None

        # v5.4.0 安全加固
        a_id = self._strip_control(a_id)[:64]
        b_id = self._strip_control(b_id)[:64]
        strategy = self._strip_control(strategy)[:32].lower()

        if a_id == b_id:
            return None

        conn = self._get_conn()
        now = time.time()

        # 获取两条记忆
        row_a = conn.execute(
            "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
            (a_id,)
        ).fetchone()
        row_b = conn.execute(
            "SELECT * FROM memories WHERE id = ? AND category != 'trash'",
            (b_id,)
        ).fetchone()

        if not row_a and not row_b:
            return None
        if not row_a:
            return b_id
        if not row_b:
            return a_id

        entry_a = self._row_to_entry(row_a)
        entry_b = self._row_to_entry(row_b)

        if strategy == "keep_a":
            # 保留 A，删除 B
            conn.execute(
                "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                (now, b_id)
            )
            # 审计
            self._add_audit("delete", b_id, "", "", entry_b.privacy.value,
                            details={"reason": "conflict_resolved",
                                     "strategy": "keep_a",
                                     "kept_id": a_id})
            conn.commit()
            return a_id

        elif strategy == "keep_b":
            # 保留 B，删除 A
            conn.execute(
                "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                (now, a_id)
            )
            self._add_audit("delete", a_id, "", "", entry_a.privacy.value,
                            details={"reason": "conflict_resolved",
                                     "strategy": "keep_b",
                                     "kept_id": b_id})
            conn.commit()
            return b_id

        elif strategy == "merge":
            # 合并：较新的作为 target，较旧的作为 source
            if entry_a.created_at >= entry_b.created_at:
                target_id, source_id = a_id, b_id
            else:
                target_id, source_id = b_id, a_id
            result = self.merge_memories(source_id, target_id)
            return target_id if result else None

        elif strategy == "auto":
            # 自动选择：更新的 > 重要度高的 > 访问次数多的
            imp_map = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

            # v6.5.8：updated_at 相等（Windows 15.6ms 计时精度下两条
            # add 落在同一 tick）时用 created_at 决胜——`>=` 恒让先
            # add 的条目赢，与「保留更新者」语义相反
            a_newer = (entry_a.updated_at > entry_b.updated_at
                       or (entry_a.updated_at == entry_b.updated_at
                           and entry_a.created_at > entry_b.created_at))
            a_higher_imp = imp_map.get(str(entry_a.importance), 1) > \
                           imp_map.get(str(entry_b.importance), 1)
            a_more_access = entry_a.access_count >= entry_b.access_count

            # 评分：更新时间权重最高，其次重要度，最后访问次数
            score_a = (3 if a_newer else 0) + (2 if a_higher_imp else 0) + (1 if a_more_access else 0)
            score_b = (3 if not a_newer else 0) + (2 if not a_higher_imp else 0) + (1 if not a_more_access else 0)

            if score_a >= score_b:
                keep_id, remove_id = a_id, b_id
                remove_entry = entry_a
            else:
                keep_id, remove_id = b_id, a_id
                remove_entry = entry_b

            conn.execute(
                "UPDATE memories SET category = 'trash', updated_at = ? WHERE id = ?",
                (now, remove_id)
            )
            self._add_audit("delete", remove_id, "", "", remove_entry.privacy.value,
                            details={"reason": "conflict_resolved",
                                     "strategy": "auto",
                                     "kept_id": keep_id,
                                     "score_kept": max(score_a, score_b),
                                     "score_removed": min(score_a, score_b)})
            # v6.5.7：写路径缓存失效
            self._memory_cache.clear()
            conn.commit()
            return keep_id

        else:
            logger.warning("Unknown conflict resolution strategy: %s", strategy)
            return None


    def get_conflict_stats(self) -> Dict[str, Any]:
        """获取冲突统计：总冲突数、各类型数量、待处理数。

        v5.5.5 新增。

        Returns:
            冲突统计字典：
            {
                "total_conflicts": int,
                "by_type": {
                    "factual_contradiction": int,
                    "value_update": int,
                    "timeline_inconsistency": int,
                },
                "high_confidence": int,    # confidence >= 0.8
                "medium_confidence": int,  # 0.5 <= confidence < 0.8
                "low_confidence": int,     # confidence < 0.5
                "pending_review": int,     # 建议人工审核的数量
                "total_memories_checked": int,
            }
        """
        conn = self._get_conn()

        # 统计记忆总数（非 trash、非加密）
        total_mem = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE category != 'trash' AND encrypted = 0"
        ).fetchone()[0]

        # 检测所有冲突
        conflicts = self.detect_conflicts()

        total = len(conflicts)
        by_type = {
            "factual_contradiction": 0,
            "value_update": 0,
            "timeline_inconsistency": 0,
        }
        high_conf = 0
        medium_conf = 0
        low_conf = 0
        pending_review = 0

        for c in conflicts:
            ctype = c.get("conflict_type", "")
            if ctype in by_type:
                by_type[ctype] += 1
            conf = c.get("confidence", 0.0)
            if conf >= 0.8:
                high_conf += 1
            elif conf >= 0.5:
                medium_conf += 1
            else:
                low_conf += 1
            if c.get("suggested_action") == "review_needed":
                pending_review += 1

        return {
            "total_conflicts": total,
            "by_type": by_type,
            "high_confidence": high_conf,
            "medium_confidence": medium_conf,
            "low_confidence": low_conf,
            "pending_review": pending_review,
            "total_memories_checked": total_mem,
        }
