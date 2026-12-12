# -*- coding: utf-8 -*-
"""v6.9.10 修复回归测试。

覆盖本版三处变更：

1. CLI forget-run --days 0 误拒：v6.9.2 把 --days 换成 _positive_int（>=1），
   但 0 = 关闭冷却是核心（max(0, min_age_days)）与 MCP 层（lo=0）都支持的
   合法值，CLI 层成了唯一传不进去 0 的入口 —— 改用 _non_negative_int。
2. dashboard_3d_snapshot 连线截断错位：link_limit 此前用 SQL LIMIT 截全表
   前 N 行（rowid 序 ≈ 最早插入），而可见节点是最新 node_limit 条 ——
   两集合错位导致 links 表超过 N 后大量可见连线被静默丢弃。
   改为游标扫描 + 先过滤后限量 + 50k 行扫描护栏。
3. knowledge_graph.find_path 删除脆弱的 `from queue import deque`
   （queue 模块未文档化转手导出 deque），复用顶部 collections.deque。
"""
import time

import pytest

from mindforge.cli.main import main as cli_main
from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig
from mindforge.modules.knowledge_graph import KnowledgeGraph


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "v6910.db")


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "v6910-3d.db"), encrypted=False))
    yield m
    m.close()


class TestForgetRunDaysZero:
    def test_days_zero_accepted(self, db_path):
        """--days 0（关闭冷却）必须被 CLI 接受，与核心/MCP 层语义一致。"""
        with pytest.raises(SystemExit) as exc:
            cli_main(["--db-path", db_path,
                      "forget-run", "--days", "0", "--dry-run"])
        assert exc.value.code == 0

    @pytest.mark.parametrize("days", ["-1", "-3"])
    def test_negative_days_still_rejected(self, db_path, days):
        with pytest.raises(SystemExit) as exc:
            cli_main(["--db-path", db_path,
                      "forget-run", "--days", days, "--dry-run"])
        assert exc.value.code == 2


class TestDashboard3dLinkLimit:
    def test_links_filtered_before_limit(self, mf):
        """可见连线不应被「全表前 link_limit 行」的旧截断挤掉。

        构造：先建 3 条旧记忆并连 1 条边（占据 links 表头部），
        再建 3 条新记忆并连满 3 条边；node_limit=3 → 可见集=新 3 条，
        link_limit=2 → 旧实现取全表前 2 行（1 条旧边 + 1 条新边），
        过滤后只剩 1 条；新实现先过滤后限量，应返回 2 条新边。
        """
        olds = [mf.add(f"old memory {i}") for i in range(3)]
        mf.link_memories(olds[0].id, olds[1].id)
        time.sleep(0.02)
        news = [mf.add(f"new memory {i}") for i in range(3)]
        mf.link_memories(news[0].id, news[1].id)
        mf.link_memories(news[1].id, news[2].id)
        mf.link_memories(news[0].id, news[2].id)

        snap = mf.dashboard_3d_snapshot(node_limit=3, link_limit=2)
        visible = {n["id"] for n in snap["nodes"]}
        assert visible == {m.id for m in news}
        # 可见连线共 3 条，link_limit=2 应取其中 2 条（而非被旧边挤占后剩 1 条）
        assert len(snap["links"]) == 2
        for lk in snap["links"]:
            assert lk["s"] in visible and lk["t"] in visible

    def test_all_visible_links_returned_within_limit(self, mf):
        """连线总量低于 link_limit 时，可见集内的边一条不丢。"""
        a = mf.add("alpha")
        time.sleep(0.01)
        b = mf.add("beta")
        time.sleep(0.01)
        c = mf.add("gamma")
        mf.link_memories(a.id, b.id)
        time.sleep(0.01)
        mf.link_memories(b.id, c.id)
        mf.link_memories(a.id, c.id)
        snap = mf.dashboard_3d_snapshot(node_limit=10, link_limit=500)
        assert len(snap["links"]) == 3


class TestKnowledgeGraphFindPath:
    def test_find_path_after_deque_cleanup(self):
        """删除 `from queue import deque` 后 find_path 仍应找得到路径。"""
        kg = KnowledgeGraph()
        kg.add_entity("Alice", "person")
        kg.add_entity("Bob", "person")
        kg.add_entity("Carol", "person")
        kg.add_relation("Alice", "Bob", "knows")
        kg.add_relation("Bob", "Carol", "knows")
        path = kg.find_path("Alice", "Carol")
        assert path is not None
        assert path.entities[0] == "Alice" and path.entities[-1] == "Carol"

    def test_related_entities_still_work(self):
        kg = KnowledgeGraph()
        kg.add_entity("Alice", "person")
        kg.add_entity("Bob", "person")
        kg.add_relation("Alice", "Bob", "knows")
        related = kg.get_related_entities("Alice", depth=1)
        assert ("Bob", "knows", 1.0) in [(n, t, w) for n, t, w in related]
