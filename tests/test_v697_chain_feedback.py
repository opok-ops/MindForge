# -*- coding: utf-8 -*-
"""v6.9.7 检索上限 II 契约：检索反馈式追加跳 + k/预算帕累托扫描。

- ``assemble_search(chain_feedback=N)``：多跳路由从链式产物再抽实体锚
  追加检索；底座优先合并不变（构造上不回退）；
- ``AssemblyMindForgeBackend(chain_feedback=...)`` 与 bench CLI
  ``--chain-feedback`` 透传；
- 量测脚本 ``--chain-feedback`` / ``--base-results`` 协议开关；
- 边界：feedback 0 = v6.9.6 行为；非多跳类别不受影响；空召回不抛。
"""
import inspect
import shutil
import tempfile

import pytest

from mindforge.bench.assembly import (
    _extract_anchors, assemble_search, classify_question)
from mindforge.bench.backends import AssemblyMindForgeBackend

_TURNS = [
    "Joanna: I work at Acme Robotics in Berlin",
    "Joanna: My colleague Markus leads the vision team at Acme",
    "Joanna: I made a paella recipe last night, it took two hours",
    "Melanie: What movies have you watched recently?",
    "Joanna: I watched the new Dune sequel on Saturday",
    "Joanna: Markus and I went hiking in the Alps last summer",
    "Joanna: I play the cello in a small orchestra",
]


@pytest.fixture
def mf():
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig
    tmp = tempfile.mkdtemp(prefix="mf_v697_")
    inst = MindForge(config=MemoryConfig(
        db_path=f"{tmp}/mf.db", key_file=None, encrypted=False))
    for i, t in enumerate(_TURNS):
        inst.add(t, category="locomo_session",
                 tags=["day:session_1", f"ti:{i}", f"dia:d{i}",
                       "ctxgrp:c0-session_1", f"ctxseq:{i}"])
    yield inst
    inst.close()
    shutil.rmtree(tmp, ignore_errors=True)


class TestExtractAnchors:
    def test_anchors_from_chunks(self, mf):
        res = mf.search("Where does Joanna work?", max_results=3)
        anchors = _extract_anchors(mf, res.chunks)
        assert anchors
        assert all(isinstance(a, str) and a for a in anchors)

    def test_anchors_limit_respected(self, mf):
        res = mf.search("Joanna", max_results=5)
        assert len(_extract_anchors(mf, res.chunks, limit=2)) <= 2

    def test_empty_chunks_no_raise(self, mf):
        assert _extract_anchors(mf, []) == []


class TestFeedbackHop:
    def test_feedback_zero_is_v696_behavior(self, mf):
        a = assemble_search(mf, "What recipes has Joanna made?",
                            max_results=20, category="1")
        b = assemble_search(mf, "What recipes has Joanna made?",
                            max_results=20, category="1",
                            chain_feedback=0)
        assert [c.memory_id for c in a.chunks] == [c.memory_id for c in b.chunks]
        assert a.strategy_used == b.strategy_used

    def test_feedback_adds_candidates_without_dropping_base(self, mf):
        q = "What recipes has Joanna made?"
        base = mf.search(q, max_results=20)
        base_ids = [c.memory_id for c in base.chunks]
        res = assemble_search(mf, q, max_results=20, category="1",
                              base_results=20, chain_feedback=1)
        got = [c.memory_id for c in res.chunks]
        # 底座证据原序全部保留（0 回退是构造性保证）
        assert got[:len(base_ids)] == base_ids

    def test_feedback_respects_budget(self, mf):
        res = assemble_search(mf, "What recipes has Joanna made?",
                              max_results=12, category="1",
                              chain_feedback=2)
        assert len(res.chunks) <= 12

    def test_feedback_strategy_label(self, mf):
        res = assemble_search(mf, "What recipes has Joanna made?",
                              max_results=20, category="1",
                              chain_feedback=1)
        assert res.strategy_used.startswith("assemble:")
        assert "chain" in res.strategy_used

    def test_non_multihop_unaffected(self, mf):
        q = "When did Joanna watch Dune?"
        a = assemble_search(mf, q, max_results=15, category="2")
        b = assemble_search(mf, q, max_results=15, category="2",
                            chain_feedback=2)
        assert [c.memory_id for c in a.chunks] == [c.memory_id for c in b.chunks]

    def test_negative_feedback_treated_as_zero(self, mf):
        a = assemble_search(mf, "What recipes has Joanna made?",
                            max_results=20, category="1", chain_feedback=-3)
        b = assemble_search(mf, "What recipes has Joanna made?",
                            max_results=20, category="1", chain_feedback=0)
        assert [c.memory_id for c in a.chunks] == [c.memory_id for c in b.chunks]

    def test_garbage_query_no_raise(self, mf):
        for q in ["", "   ", "???", "a" * 500]:
            res = assemble_search(mf, q, max_results=10, category="1",
                                  chain_feedback=1)
            assert res.chunks is not None


class TestBackendAndCliWiring:
    def test_backend_forwards_chain_feedback(self):
        d = tempfile.mkdtemp(prefix="mf_v697b_")
        try:
            b = AssemblyMindForgeBackend(workdir=d, chain_feedback=1)
            b.add(_TURNS, category="locomo_session")
            hits = b.search("What recipes has Joanna made?", k=10,
                            category="1")
            assert hits
            assert b.last_strategy.startswith("assemble:")
            b.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_backend_clamps_negative_feedback(self):
        d = tempfile.mkdtemp(prefix="mf_v697c_")
        try:
            b = AssemblyMindForgeBackend(workdir=d, chain_feedback=-5)
            assert b._chain_feedback == 0
            b.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_search_survives_bypassed_init(self):
        """v6.9.7 bug 修复回归：object.__new__ 构造（不跑 __init__）
        的鸭子类型后端不得因缺 _chain_feedback 抛 AttributeError。"""
        from unittest import mock
        import types
        be = object.__new__(AssemblyMindForgeBackend)
        be._budget_multiplier = 2
        be._max_budget = 60
        be.last_strategy = ""
        be._mf = None
        seen = {}

        def fake_assemble(mf, query, max_results, **kwargs):
            seen["chain_feedback"] = kwargs.get("chain_feedback")
            chunk = types.SimpleNamespace(content="hit", context_expansion=[],
                                          tags=[], category="", score=0.5)
            return types.SimpleNamespace(chunks=[chunk],
                                         strategy_used="assemble:test")

        with mock.patch("mindforge.bench.assembly.assemble_search", fake_assemble):
            be.search("q", 10, category="1")
        assert seen["chain_feedback"] == 0

    def test_cli_flag_wired(self):
        from mindforge.bench import cli
        src = inspect.getsource(cli.cmd_run)
        assert "--chain-feedback" in src
        assert "chain_feedback=args.chain_feedback" in src

    def test_script_flags_wired(self):
        import os
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "benchmarks", "locomo_evidence_recall.py")
        src = open(path, encoding="utf-8").read()
        assert "--chain-feedback" in src
        assert "--base-results" in src
        assert "chain_feedback=args.chain_feedback" in src


class TestClassificationStillStable:
    def test_categories_unchanged(self):
        assert classify_question("What recipes has Joanna made?", "1") == "multihop"
        assert classify_question("When did she go?", "2") == "temporal"
        assert classify_question("What would she likely enjoy?", "3") == "open_domain"
