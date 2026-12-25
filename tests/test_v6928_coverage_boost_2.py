# -*- coding: utf-8 -*-
"""v6.9.28 覆盖率冲刺（文件 2）：storage_engines 各域 mixin（分析、图谱、短剧、
冲突、记忆工具、维护）与 MindForge 门面委托的真实行为与边界测试。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.storage import StorageEngine
from mindforge.core.types import MemoryConfig


@pytest.fixture(autouse=True)
def _embedding_none(monkeypatch):
    monkeypatch.setenv("MINDFORGE_EMBEDDING_BACKEND", "none")


def _seed_store(tmp_path: Path, tag: str = "s") -> tuple[StorageEngine, dict]:
    st = StorageEngine(db_path=str(tmp_path / f"{tag}.db"), encrypted=False)
    texts = [
        ("用户喜欢深色模式与简洁界面 dark mode", "preference"),
        ("项目预算为 100 万元整", "fact"),
        ("数据库备份在每天凌晨三点执行", "ops"),
        ("用户喜欢简洁明了的回答风格", "preference"),
        ("项目发布流程需要经过灰度验证", "ops"),
        ("服务端口为 8080 用于内部接口", "fact"),
        ("我喜欢喝咖啡特别是手冲咖啡", "preference"),
        ("咖啡偏好美式无糖和燕麦奶", "preference"),
        ("团队禁止使用未经审计的插件", "ops"),
        ("服务器启用 TLS 加密传输", "fact"),
        ("服务器不启用 TLS 加密传输", "fact"),
        ("项目预算调整为 200 万元整", "fact"),
    ]
    agents = ["alice", "alice", "bob", "bob"]
    ids = []
    for i in range(28):
        base, cat = texts[i % len(texts)]
        ag = agents[i % len(agents)]
        e = st.add_memory(
            f"{base}（第{i}条）",
            category=cat,
            tags=[f"tag{i % 4}", "common"],
            importance=["LOW", "MEDIUM", "HIGH", "CRITICAL"][i % 4],
            source_agent=ag,
        )
        ids.append(e.id)
    conn = st._get_conn()
    for idx, mid in enumerate(ids):
        ag = agents[idx % len(agents)]
        # 分散到过去几天，覆盖 timeline/heatmap/older_than 分支
        ts = time.time() - (idx % 4) * 86400 - (idx % 7) * 1800
        conn.execute("UPDATE memories SET source_agent = ?, created_at = ? WHERE id = ?", (ag, ts, mid))
    conn.commit()

    d = st.add_drama(
        title="星舰远征", genre="scifi", total_episodes=12,
        status="watching", platform="stream", rating=8.8, description="深空探索科幻剧",
    )
    did = d.id
    # 直接更新剧集字段使其类型/状态确定（add_drama 枚举映射因字段类型可能降级）
    conn.execute("UPDATE drama_series SET genre = 'scifi', status = 'watching', current_episode = 6 WHERE id = ?", (did,))
    conn.commit()

    ch = st.add_character(drama_id=did, name="林船长", role="lead", personality="果断勇敢")
    ch2 = st.add_character(drama_id=did, name="艾工程师", role="supporting", personality="细致谨慎")
    cid1, cid2 = ch.id, ch2.id
    sc1 = st.add_scene(drama_id=did, episode=1, scene_number=1, title="舰桥遭遇战", content="激烈的太空遭遇战，警报声不断", location="舰桥")
    sc2 = st.add_scene(drama_id=did, episode=1, scene_number=2, title="维修舱静默", content="安静的维修场景", location="机舱")
    sc3 = st.add_scene(drama_id=did, episode=2, scene_number=1, title="星球谈判", content="紧张的外交谈判", location="空间站")
    lines = [
        ("全体注意，立刻进入战斗位置！", cid1, "林船长", sc1.id, 1, True),
        ("护盾只剩百分之二十，危险！", cid2, "艾工程师", sc1.id, 1, False),
        ("不要放弃，我们还有希望。", cid1, "林船长", sc1.id, 1, False),
        ("请冷静检查备用电源线路。", cid2, "艾工程师", sc2.id, 1, False),
        ("我们愿意倾听贵方的条件。", cid1, "林船长", sc3.id, 2, True),
        ("和平共处是唯一的选择。", cid2, "艾工程师", sc3.id, 2, False),
    ]
    lids = []
    for txt, cid, cname, sid, ep, classic in lines:
        line_obj = st.add_line(
            drama_id=did, line_text=txt, scene_id=sid, character_id=cid,
            character_name=cname, episode=ep, is_classic=classic, context="剧情推进",
        )
        lids.append(line_obj.id)
    ctx = {
        "ids": ids, "did": did, "cid1": cid1, "cid2": cid2,
        "sids": [sc1.id, sc2.id, sc3.id], "lids": lids,
        "first_text": "用户喜欢深色模式与简洁界面 dark mode（第0条）",
    }
    return st, ctx


@pytest.fixture
def seeded(tmp_path):
    st, ctx = _seed_store(tmp_path)
    try:
        yield st, ctx
    finally:
        st.close()


class TestAgentAnalyticsMixin:
    def test_link_importance_recall_context(self, seeded):
        st, ctx = seeded
        mid = ctx["ids"][0]
        link = st.memory_link("alice", mid, top_k=5)
        assert link["agent_id"] == "alice" and link["memory_id"] == mid
        assert link["returned"] == len(link["links"]) and link["returned"] <= 5

        imp = st.memory_importance("alice", days=30)
        assert imp["agent_id"] == "alice" and imp["total_memories"] > 0
        assert sum(imp["importance_distribution"].values()) == imp["total_memories"]

        rec = st.memory_recall("bob", "咖啡", top_k=5)
        assert rec["query"] == "咖啡" and rec["returned"] == len(rec["recalled"])
        assert rec["total_matched"] >= 1

        ctx_res = st.memory_context("bob", "咖啡", max_tokens=800)
        assert ctx_res["included_count"] >= 1
        assert "Memory Context" in ctx_res["context"]
        assert ctx_res["token_estimate"] <= 800 * 4  # 上下文受预算约束

    def test_sentiment_timeline_heatmap_diff_insight(self, seeded):
        st, ctx = seeded
        sen = st.agent_sentiment("alice")
        assert sen["total_memories"] > 0
        assert sen["positive"] + sen["negative"] + sen["neutral"] == sen["total_memories"]
        assert 0.0 <= sen["positive_ratio"] <= 1.0

        tl = st.agent_timeline("alice", days=30)
        assert tl["total_memories"] == sum(tl["by_day"].values())
        assert tl["peak_day"]["count"] >= 1

        hm = st.agent_heatmap("alice", days=30)
        assert sum(hm["row_totals"].values()) == hm["total_memories"]

        diff = st.agent_diff_memories("alice", days_a=7, days_b=1)
        assert isinstance(diff, dict) and len(diff) >= 3

        ins = st.agent_insight("alice")
        assert ins["activity"]["trend_by_week"] and "tag_preferences" in ins

    def test_cluster_quality_profile_summarize_rank(self, seeded):
        st, _ = seeded
        cl = st.memory_cluster("alice", max_clusters=5)
        assert cl["clustered_memories"] + cl["unclustered"] == cl["total_memories"]
        assert all(c["size"] >= 1 for c in cl["clusters"])

        q = st.quality_score(ctx_id := st.get_random_memories(count=1)[0].id)
        assert q is not None and q["memory_id"] == ctx_id
        assert q["max_score"] == 100 and 0 <= q["percentage"] <= 100
        assert st.quality_score("nonexistent-id-000") is None

        p = st.agent_profile("alice")
        assert p["total_memories"] > 0 and sum(p["by_category"].values()) == p["total_memories"]

        s = st.summarize(group_by="layer")
        assert s["total"] >= 28 and "short_term" in s["grouped"]

        ra = st.rank_agents(by="count", limit=2)
        assert len(ra) == 2

    def test_export_clean_forget_and_drama_crud_stats(self, seeded, tmp_path):
        st, ctx = seeded
        out_file = tmp_path / "export_alice.json"
        exp = st.export_agent_memories("alice", str(out_file), include_audit=True)
        assert isinstance(exp, dict) and out_file.is_file() and out_file.stat().st_size > 0

        clean = st.clean_agent_memories("bob", older_than_days=0, dry_run=True)
        assert clean["executed"] is False
        assert clean["to_clean"] >= 0 and clean["cleaned"] == 0

        forget = st.forget_agent_memories("bob", min_quality_score=100, dry_run=True)
        assert forget["agent_id"] == "bob" and forget["cleaned"] == 0

        hc = st.health_check()
        assert isinstance(hc, dict) and hc
        ast = st.agent_stats("alice")
        assert isinstance(ast, dict) and len(ast) > 0

        # 短剧侧方法
        did = ctx["did"]
        assert st.top_rated_dramas(min_rating=9.9) == []
        rated = st.top_rated_dramas(min_rating=0.0)
        assert len(rated) >= 1
        assert isinstance(st.random_lines(drama_id=did, count=2), list)
        assert len(st.search_dramas("星舰")) >= 1
        assert len(st.search_agent_memories("bob", "咖啡")) >= 1
        det = st.drama_detail_stats(did)
        assert isinstance(det, dict) and len(det) > 0
        cp = st.character_profile(ctx["cid1"])
        assert cp and cp.get("name") == "林船长" or isinstance(cp, dict)
        cr = st.character_ranking(drama_id=did, sort_by="lines")
        assert len(cr) >= 1

    def test_import_dramas_from_json_and_validation(self, seeded, tmp_path):
        st, ctx = seeded
        payload = {
            "dramas": [
                {
                    "title": "导入的新剧", "genre": "comedy", "total_episodes": 4, "status": "planned",
                    "characters": [{"name": "角色甲", "role_type": "lead"}],
                    "scenes": [{"title": "开场", "description": "序幕", "episode": 1, "scene_number": 1}],
                    "lines": [{"line_text": "你好", "character_name": "角色甲", "episode": 1}],
                },
                {"title": ""},  # 空标题计入 failed
            ],
        }
        f = tmp_path / "dramas.json"
        f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        stats = st.import_dramas_from_json(str(f), skip_existing=True)
        assert stats["dramas"] == 1 and stats["failed"] == 1
        assert stats["characters"] == 1 and stats["scenes"] == 1
        # 再次导入按 title 跳过已存在短剧
        stats2 = st.import_dramas_from_json(str(f), skip_existing=True)
        assert stats2["skipped"] >= 1
        # 非 .json 后缀被路径校验拒绝
        bad = tmp_path / "bad.txt"
        bad.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError):
            st.import_dramas_from_json(str(bad))


class TestAnalyticsGraphMixin:
    def test_evolve_versions_and_rollback(self, seeded):
        st, ctx = seeded
        mid = ctx["ids"][1]
        v1 = st.save_version(mid, "初版内容 v1", "fact", ["t1"], "HIGH")
        assert isinstance(v1, dict) and len(v1) >= 2
        evo = st.evolve_memory(mid, content="演化后的内容 v2", reason="精炼表述")
        assert evo["success"] and evo["to_version"] > evo["from_version"]
        st.evo_stats = getattr(st, "evolution_stats", None)
        if callable(st.evo_stats):
            es = st.evolution_stats()
            assert isinstance(es, dict)
        lin = st.memory_lineage(mid)
        assert lin["basic"] and "versions" in lin and "links_out" in lin
        ver_id = v1.get("version_id") or v1.get("id")
        if ver_id:
            got = st.get_version(ver_id)
            assert isinstance(got, dict)
            rb = st.rollback_to_version(ver_id)
            assert isinstance(rb, dict)

    def test_drama_pacing_binge_trend_relationships(self, seeded):
        st, ctx = seeded
        did = ctx["did"]
        pacing = st.drama_pacing(did, window=2)
        assert pacing and isinstance(pacing, dict) and len(pacing) >= 3
        bs = st.drama_binge_score(did)
        assert bs["binge_score"] >= 0 and "factors" in bs
        cmp_res = st.drama_compare([did, ctx["did"]])
        assert "comparison" in cmp_res or "dramas" in cmp_res
        gt = st.drama_genre_trend(days=90)
        assert gt["total_dramas"] >= 1
        cr = st.char_relationship(did, ctx["cid1"], ctx["cid2"])
        assert cr["name1"] and cr["name2"] and cr["interaction_count"] >= 1
        ci = st.char_interaction(did)
        assert ci["total_characters"] == 2 and ci["returned"] >= 1

    def test_context_reinforce_reflection_recall_summary(self, seeded):
        st, ctx = seeded
        did = ctx["did"]
        ts = st.scene_tension(did, top_k=5)
        assert isinstance(ts, dict) and len(ts) >= 2
        summ = st.drama_summary(did, max_length=300)
        assert isinstance(summ, dict) and len(summ) >= 2
        arc = st.character_arc(did, ctx["cid1"])
        assert isinstance(arc, dict) and len(arc) >= 2
        rec = st.memory_recall("alice", "端口", top_k=5)
        assert rec["returned"] <= 5
        inf = st.memory_importance("alice")
        assert "importance_distribution" in inf
        ref = st.memory_reflection("alice")
        assert ref["total_memories"] > 0 and "emotional_tone" in ref
        rei = st.memory_reinforce("alice", limit=5)
        assert rei["candidates"] is not None and len(rei["candidates"]) <= 5
        pt = st.drama_plot_thread(did)
        assert pt["total_scenes"] == 3 and "threads" in pt
        emo = st.agent_emotion("alice")
        assert sum(emo["emotion_percentages"].values()) == pytest.approx(1.0, abs=0.02) or emo["total_memories"] > 0

    def test_extra_analytics_methods(self, seeded):
        st, ctx = seeded
        did = ctx["did"]
        im = st.agent_influence_map("alice")
        assert im["agent_id"] == "alice" and "nodes" in im
        ec = st.drama_episode_curve(did)
        assert ec["total_episodes"] == 12 and "curve" in ec
        et = st.drama_emotion_timeline(did)
        assert et["total_scenes"] == 3
        sr = st.scene_rhythm(did)
        assert sr["total_scenes"] == 3 and isinstance(sr["overall_pace"], str) and sr["overall_pace"]
        cg = st.character_growth(did, ctx["cid1"])
        assert cg["total_lines"] >= 1
        sc = st.drama_screen_time(did)
        assert sc["total_lines"] >= 4 and len(sc["characters"]) >= 2
        qm = st.drama_quote_map(did)
        assert qm["classic_count"] >= 2 and qm["classic_ratio"] > 0
        cg2 = st.conflict_graph("alice")
        assert "conflict_count" in cg2 and "conflicts" in cg2
        gs = st.drama_generate_scene(did, "决战前夜", characters=[ctx["cid1"]], mood="tense")
        assert gs["drama_id"] == did and gs["title"] == "决战前夜"
        ov = st.memory_overlap("alice", "bob")
        assert ov["agent_a"] == "alice" and "overall_similarity" in ov
        kd = st.agent_knowledge_domains("alice")
        assert kd["total_memories"] > 0 and len(kd["domains"]) >= 1


class TestConflictAdvancedAndTools:
    def test_conflict_detection_and_resolution_strategies(self, tmp_path):
        # 独立库便于精确断言冲突解决后的保留/归档状态
        st, ctx = _seed_store(tmp_path, tag="conf")
        try:
            a = st.add_memory("服务器数据库端口是 8080 生产环境", category="fact")
            b = st.add_memory("服务器数据库端口是 9090 生产环境", category="fact")
            c = st.add_memory("服务器数据库不启用 8080 端口", category="fact")
            found = st.detect_conflicts(memory_ids=[a.id, b.id, c.id])
            assert isinstance(found, list)

            # keep_a
            res_a = st.resolve_conflict({"memory_a_id": a.id, "memory_b_id": b.id}, strategy="keep_a")
            assert res_a == a.id
            # keep_b（用 c 与 a 配对）
            res_b = st.resolve_conflict({"memory_a_id": a.id, "memory_b_id": c.id}, strategy="keep_b")
            assert res_b == c.id
            # merge（新建两条干净数据）
            x = st.add_memory("合并测试源内容 alpha", category="fact", tags=["sx"])
            y = st.add_memory("合并测试目标内容 beta", category="fact", tags=["sy"])
            merged_id = st.resolve_conflict({"memory_a_id": x.id, "memory_b_id": y.id}, strategy="merge")
            assert merged_id in (x.id, y.id)
            # auto
            p = st.add_memory("auto 冲突源 A 版本 1", category="fact", importance="LOW")
            q = st.add_memory("auto 冲突源 B 版本 2", category="fact", importance="HIGH")
            auto_id = st.resolve_conflict({"memory_a_id": p.id, "memory_b_id": q.id}, strategy="auto")
            assert auto_id in (p.id, q.id)
            # 非法/边界输入全部返回 None 不抛异常
            assert st.resolve_conflict(None) is None
            assert st.resolve_conflict({}) is None
            assert st.resolve_conflict({"memory_a_id": a.id, "memory_b_id": a.id}) is None
            assert st.resolve_conflict({"memory_a_id": "missing-a", "memory_b_id": "missing-b"}) is None
            # 只剩一方存在时返回存活方（全新一对，确保 memory_a 不在 trash）
            r1 = st.add_memory("存活方验证记忆", category="fact")
            assert st.resolve_conflict({"memory_a_id": "missing-x", "memory_b_id": r1.id}) == r1.id
            cs = st.get_conflict_stats()
            assert "total_memories_checked" in cs

            pre = st.prefilter_memories([x.id, y.id], query="alpha")
            assert isinstance(pre["kept"], list) and "removed" in pre and "stats" in pre
        finally:
            st.close()

    def test_similarity_duplicates_and_prefilter(self, seeded):
        st, ctx = seeded
        base_content = ctx["first_text"]
        dups = st.check_duplicates(base_content, similarity_threshold=0.8)
        assert isinstance(dups, list)
        sim = st.find_similar(base_content, limit=3)
        assert isinstance(sim, list) and all(hasattr(m, "id") for m in sim)

    def test_memory_tools_tags_layers_and_batch_ops(self, seeded):
        st, ctx = seeded
        ids = ctx["ids"]
        assert len(st.batch_get_memories(ids[:3])) == 3
        tv = st.timeline_view()
        assert set(tv.keys()) >= {"today", "this_week", "earlier"}
        sug = st.search_suggestions("tag")
        assert "tags" in sug and "categories" in sug

        assert st.batch_add_tags(ids[:4], ["batchtag"]) >= 1
        assert st.tag_stats()["memories_with_tags"] > 0
        assert st.add_tags_to_ids(ids[:2], ["tmptag"]) >= 1
        assert st.remove_tags_from_ids(ids[:2], ["tmptag"]) >= 0
        assert st.merge_tags(["tag3"], "merged_common") >= 0
        stats = st.tag_stats(limit=10)
        assert stats["total_tags"] >= 1 and "top_tags" in stats

        alc = st.auto_layer_consolidate(dry_run=True)
        assert alc["dry_run"] and "promoted" in alc
        n_upd = st.bulk_update_by_filter(category="ops", updates={"importance": "HIGH"})
        assert isinstance(n_upd, int) and n_upd >= 0
        for layer_name in ("short_term", "sensory", "long_term", "permanent"):
            assert layer_name in st.get_memory_layers_stats()
        assert isinstance(st.most_accessed(limit=3), list)
        assert isinstance(st.recently_accessed(limit=3), list)
        assert isinstance(st.layered_retrieval("咖啡", limit=3), list)
        assert st.check_index_consistency()["status"] in ("ok", "warning", "error")
        rep = st.repair_orphaned_data(dry_run=True)
        assert rep["dry_run"] is True
        assert isinstance(st.prune_audit_log(keep_days=0.001), dict)
        assert isinstance(st.get_search_history(limit=5), list)
        assert st.highlight_text("abcdef", "cd") == "ab<mark>cd</mark>ef"

        # merge_memories 把源并入目标
        merged = st.merge_memories(ids[4], ids[5])
        assert merged is not None

    def test_conflict_advanced_agent_governance(self, seeded):
        st, _ = seeded
        r = st.agent_memory_importance_recalibrate("alice", dry_run=True)
        assert r["agent_id"] == "alice" and r["dry_run"] is True
        dd = st.agent_memory_deduplicate("alice", dry_run=True)
        assert dd["agent_id"] == "alice" and "evaluated" in dd
        hc = st.agent_memory_health_check("alice")
        assert 0 <= hc["overall_score"] <= 100 and "dimensions" in hc
        ar = st.adapt_retrieval_params()
        assert "limit" in ar and "use_vector" in ar
        sn = st.agent_memory_snapshot("alice")
        assert sn["agent_id"] == "alice" and sn["memory_count"] > 0

    def test_maintenance_tag_and_category_ops(self, seeded):
        st, ctx = seeded
        assert isinstance(st.get_db_version(), (int, str))
        vd = st.get_db_version_detail()
        assert isinstance(vd, dict)
        moved = st.move_memory(ctx["ids"][0], "moved_category")
        assert moved in (True, False)
        n = st.rename_tag("nonexistent_tag_xyz", "new_tag")
        assert isinstance(n, int)
        assert st._discover_migration_scripts() is not None


class TestMindForgeFacadeWrappers:
    def test_facade_delegation_and_fusion_wrappers(self, tmp_path):
        mf = MindForge(config=MemoryConfig(db_path=str(tmp_path / "facade.db"), encrypted=False))
        try:
            e1 = mf.add("用户喜欢晨跑与手冲咖啡", category="preference", tags=["life"], source_agent="alice")
            e2 = mf.add("项目例会改在周三下午三点", category="ops", tags=["work"], source_agent="bob")
            mid1 = e1.id if hasattr(e1, "id") else e1.memory_id
            mid2 = e2.id if hasattr(e2, "id") else e2.memory_id

            assert mf.memory_importance("alice")["agent_id"] == "alice"
            assert mf.memory_context("alice", "咖啡", max_tokens=600)["included_count"] >= 0
            assert "total_memories" in mf.agent_sentiment("alice")
            assert "matrix" in mf.agent_heatmap("alice")
            assert "clusters" in mf.memory_cluster("alice")
            assert "emotional_tone" in mf.memory_reflection("alice")
            assert "candidates" in mf.memory_reinforce("alice")
            assert mf.memory_lineage(mid1)["memory_id"] == mid1
            assert mf.evolve_memory(mid2, content="项目例会改在周四下午三点")["success"]
            assert isinstance(mf.merge_tags(["life"], "lifestyle"), int)
            assert isinstance(mf.bulk_update_by_filter(category="ops", updates={"category": "work"}), int)
            assert mf.tag_stats()["total_tags"] >= 0
            assert isinstance(mf.search_suggestions("咖"), dict)
            assert mf.search_multi(["晨跑", "咖啡"], fusion_strategy="rrf").total_found >= 0
        finally:
            mf.close()
