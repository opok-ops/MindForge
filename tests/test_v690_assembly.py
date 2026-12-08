# -*- coding: utf-8 -*-
"""v6.9.0 装配层契约（Assembly Layer）。

覆盖 2026-12-08 版本新增的四块：
1. ``mindforge.bench.dates`` —— LoCoMo 日期字符串 → ISO（含
   "1:56 pm on 8 May, 2023" 这类此前被 ``[:10]`` 截断的形态）；
2. ``mindforge.bench.assembly`` —— 类别路由 / 多跳零 LLM 拆解 /
   安全底座合并；
3. 门面能力透传 —— ``search_multi`` / ``search_chain`` /
   ``search_temporal`` 接收 ``time_anchor`` 与 ``expand_context``；
4. 评测接线 —— ``AssemblyMindForgeBackend`` 弱桶预算、
   runner 的 category 逐级降级、``export --format locomo-refined``。
"""
import inspect
import json
import os
import shutil
import tempfile
import types
from unittest import mock

import pytest

from mindforge.bench.assembly import (
    assemble_search, classify_question, decompose_multihop, _merge_ranked)
from mindforge.bench.backends import (AssemblyMindForgeBackend,
                                      MindForgeBackend)
from mindforge.bench.dates import to_iso_date
from mindforge.bench.datasets import load_dataset
from mindforge.bench.export import export_locomo_refined, qid_to_qa_id
from mindforge.bench.runner import run_benchmark
from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig


@pytest.fixture
def mf():
    tmp = tempfile.mkdtemp(prefix="mf_v690_")
    inst = MindForge(config=MemoryConfig(
        db_path=f"{tmp}/mf.db", key_file=None, encrypted=False))
    yield inst
    inst.close()
    shutil.rmtree(tmp, ignore_errors=True)


def _chunk(mid, score):
    return types.SimpleNamespace(memory_id=mid, relevance_score=score)


# ---------- 1. 日期解析 ----------

class TestToIsoDate:
    def test_locomo_clock_prefix(self):
        # v6.8.8 及以前的 [:10] 截断 bug 的原始形态
        assert to_iso_date("1:56 pm on 8 May, 2023") == "2023-05-08"
        assert to_iso_date("11:30 am on 22 June, 2023") == "2023-06-22"

    def test_dmy_and_mdy(self):
        assert to_iso_date("8 May, 2023") == "2023-05-08"
        assert to_iso_date("May 8, 2023") == "2023-05-08"
        assert to_iso_date("28 December 2022") == "2022-12-28"

    def test_strict_iso(self):
        assert to_iso_date("2023-05-08") == "2023-05-08"
        assert to_iso_date("2023-05-08T13:56:00") == "2023-05-08"
        assert to_iso_date("2023-5-8") is None

    def test_invalid_returns_none(self):
        for bad in ("", None, "not a date", "1:56 pm on", "someday"):
            assert to_iso_date(bad) is None


# ---------- 2. 分类 / 拆解 / 合并 ----------

class TestClassification:
    def test_category_first(self):
        assert classify_question("When did X happen?", "1") == "multihop"
        assert classify_question("What recipes?", "2") == "temporal"
        assert classify_question("anything", "3") == "open_domain"
        assert classify_question("anything", "4") == "singlehop"
        assert classify_question("anything", "5") == "adversarial"
        assert classify_question("anything", "open-domain") == "open_domain"

    def test_shape_fallback(self):
        assert classify_question("When did Caroline paint the sunrise?") == "temporal"
        assert classify_question("How long did they stay in Kyoto?") == "temporal"
        assert classify_question("What recipes has Joanna made?") == "multihop"
        assert classify_question("What would be a likely personality trait?") \
            == "open_domain"

    def test_unknown_category_uses_shape(self):
        assert classify_question("When did it happen?", "unknown") == "temporal"

    def test_decompose_multihop(self):
        parts = decompose_multihop("What recipes has Joanna made?")
        assert parts[0] == "What recipes has Joanna made?"
        assert any("Joanna" in p and "recipes" in p for p in parts[1:])
        assert "recipes made" in parts
        assert len(parts) == len(set(parts))

    def test_decompose_empty_and_single(self):
        assert decompose_multihop("") == []
        assert decompose_multihop("   ") == []
        assert decompose_multihop("why?") == ["why?"]

    def test_merge_ranked_dedup_and_tie_order(self):
        primary = [_chunk("a", 0.9), _chunk("b", 0.5)]
        extra = [_chunk("b", 0.8), _chunk("c", 0.5)]
        out = _merge_ranked(primary, extra, 10)
        assert [c.memory_id for c in out] == ["a", "b", "c"]
        # 重复 memory_id 保留先到者（primary 的 b/0.5），不因 extra 抬分
        assert out[1].relevance_score == 0.5

    def test_merge_ranked_base_order_kept(self):
        # 底座安全线：extra 分数再高也只能排在底座之后
        out = _merge_ranked([_chunk("base", 0.1)],
                            [_chunk("extra", 0.9)], 5)
        assert [c.memory_id for c in out] == ["base", "extra"]

    def test_merge_ranked_limit(self):
        out = _merge_ranked([_chunk("a", 1.0), _chunk("b", 0.9)],
                            [_chunk("c", 0.8)], 2)
        assert [c.memory_id for c in out] == ["a", "b"]


class TestAssembleRouting:
    def _seed(self, mf):
        mf.add("Joanna made a lasagna recipe for the potluck",
               tags=["ctxdate:2023-05-01"])
        mf.add("Caroline painted a sunrise in 2022",
               tags=["ctxdate:2022-11-01"])
        mf.add("Melanie went to a LGBTQ support group last night",
               tags=["ctxdate:2023-05-07"])

    def test_multihop_routes_chain(self, mf):
        self._seed(mf)
        res = assemble_search(mf, "What recipes has Joanna made?",
                              max_results=10, category="1")
        assert res.strategy_used == "assemble:chain+base"

    def test_temporal_routes_temporal(self, mf):
        self._seed(mf)
        res = assemble_search(mf, "When did Caroline paint the sunrise?",
                              max_results=10, category="2",
                              time_anchor="2023-05-08")
        assert res.strategy_used == "assemble:temporal+base"

    def test_open_domain_routes_broad(self, mf):
        self._seed(mf)
        res = assemble_search(
            mf, "What kind of personality might Joanna have?",
            max_results=10, category="3")
        assert res.strategy_used == "assemble:broad+base"

    def test_singlehop_uses_base_only(self, mf):
        self._seed(mf)
        res = assemble_search(mf, "What did Caroline paint?",
                              max_results=10, category="4")
        assert res.strategy_used == "assemble:singlehop:base"
        base = mf.search("What did Caroline paint?", max_results=10)
        assert set(c.memory_id for c in base.chunks) == \
            set(c.memory_id for c in res.chunks)

    def test_base_candidates_never_displaced(self, mf):
        self._seed(mf)
        for cat, q in (("1", "What recipes has Joanna made?"),
                       ("2", "When did Caroline paint the sunrise?"),
                       ("3", "What kind of personality might Joanna have?")):
            base = mf.search(q, max_results=20)
            asm = assemble_search(mf, q, max_results=20, category=cat,
                                  time_anchor="2023-05-08")
            base_ids = {c.memory_id for c in base.chunks}
            asm_ids = {c.memory_id for c in asm.chunks}
            assert base_ids <= asm_ids, cat


# ---------- 3. 门面能力透传 ----------

class TestFacadePassThrough:
    def test_search_multi_accepts_time_anchor(self):
        sig = inspect.signature(MindForge.search_multi)
        assert "time_anchor" in sig.parameters
        assert "expand_context" in sig.parameters

    def test_search_chain_accepts_context_and_anchor(self):
        sig = inspect.signature(MindForge.search_chain)
        for name in ("expand_context", "time_anchor"):
            assert name in sig.parameters

    def test_search_temporal_safe_degrade(self, mf):
        mf.add("Caroline moved to Berlin in 2021")
        one = mf.search_temporal("Where did Caroline move?",
                                 max_results=5, iterations=1,
                                 time_anchor="2023-05-08")
        plain = mf.search("Where did Caroline move?", max_results=5,
                          time_anchor="2023-05-08")
        assert [c.memory_id for c in one.chunks] == \
            [c.memory_id for c in plain.chunks]

    def test_search_temporal_filters_expired_facts(self, mf):
        mf.add("Caroline current city is Berlin", valid_from=0,
               valid_to=1_000.0)
        mf.add("Caroline current city is Munich", valid_from=0)
        for it in (1, 2):
            res = mf.search_temporal("Caroline current city",
                                     max_results=5, iterations=it,
                                     time_anchor="2023-05-08")
            text = "\n".join(c.content for c in res.chunks)
            assert "Munich" in text
            assert "Berlin" not in text


# ---------- 4. 评测接线 ----------

class TestAssemblyBackendBudget:
    @staticmethod
    def _backend(mult=2, cap=60):
        be = object.__new__(AssemblyMindForgeBackend)
        be._budget_multiplier = mult
        be._max_budget = cap
        be.last_strategy = ""
        be._mf = None
        return be

    def _run(self, cat, k, mult=2, cap=60):
        seen = {}

        def fake_assemble(mf, query, max_results, **kwargs):
            seen["budget"] = max_results
            seen["base_results"] = kwargs.get("base_results")
            chunk = types.SimpleNamespace(
                content="hit", context_expansion=[], tags=[],
                category="", score=0.5)
            return types.SimpleNamespace(chunks=[chunk],
                                         strategy_used="assemble:test")

        be = self._backend(mult, cap)
        with mock.patch("mindforge.bench.assembly.assemble_search",
                        fake_assemble):
            be.search("q", k, category=cat)
        assert be.last_strategy == "assemble:test"
        # 底座名额 = 原始 k，装配预算另算
        assert seen["base_results"] == k
        return seen["budget"]

    def test_weak_buckets_get_multiplier(self):
        for cat in ("multihop", "temporal", "open_domain", "1", "2", "3"):
            assert self._run(cat, 10) == 20

    def test_strong_buckets_keep_k(self):
        for cat in ("singlehop", "adversarial", "4", "5"):
            assert self._run(cat, 10) == 10

    def test_budget_cap(self):
        assert self._run("1", 30, mult=2, cap=60) == 60
        assert self._run("1", 30, mult=5, cap=60) == 60
        assert self._run("1", 10, mult=2, cap=15) == 15

    def test_budget_multiplier_floor(self):
        assert self._run("1", 10, mult=0, cap=60) == 10


class TestRunnerCategoryFallback:
    class _OldBackend:
        name = "old"

        def __init__(self):
            self.calls = []
            self.added = 0

        def reset(self):
            pass

        def add(self, texts, category, metas=None):
            self.added = len(texts)
            return len(texts)

        def search(self, query, k, expand_context=0, time_anchor=None):
            self.calls.append((query, k, expand_context, time_anchor))
            return [{"content": "x", "category": "c", "score": 1.0}]

        def close(self):
            pass

    def test_old_signature_gets_anchor_and_context(self):
        be = self._OldBackend()
        items = [{
            "qid": "x:0", "question": "When?", "gold_answer": "",
            "must_have": [], "category": "temporal",
            "source_turns": ["a: b"],
            "meta": {"conv_id": "c", "turn_metas": [
                {"dia": "D1:1", "day": "session_1",
                 "date": "1:56 pm on 8 May, 2023"}]},
        }]
        from mindforge.bench.answerers import ExtractiveAnswerer
        from mindforge.bench.judges import DeterministicJudge
        report = run_benchmark(items, be, ExtractiveAnswerer(),
                               DeterministicJudge(), k=5,
                               expand_context=2)
        assert report["records"][0]["qid"] == "x:0"
        assert be.calls and be.calls[0][2] == 2
        # v6.9.0 日期修复：anchor 不再是 "1:56 pm on"
        assert be.calls[0][3] == "2023-05-08"


class TestExportLocomoRefined:
    def test_qid_mapping(self):
        assert qid_to_qa_id("conv-26:0") == "conv-26#q0000"
        assert qid_to_qa_id("conv-26-q12") == "conv-26#q0012"
        assert qid_to_qa_id("conv-26:12") == "conv-26#q0012"
        assert qid_to_qa_id("not-a-qid") is None
        assert qid_to_qa_id("") is None

    @staticmethod
    def _write(tmp_path, name, payload):
        p = tmp_path / name
        p.write_text(json.dumps(payload), encoding="utf-8")
        return str(p)

    def test_export_sort_dedup_and_stats(self, tmp_path):
        report = self._write(tmp_path, "r.json", {"records": [
            {"qid": "conv-26-q12", "pred": "Sunrise"},
            {"qid": "conv-26:12", "pred": "dup-late"},
            {"qid": "conv-26:0", "pred": "7 May 2023"},
            {"qid": "bad-qid", "pred": "x"},
            {"qid": "conv-42:1", "pred": ""},
        ]})
        out = str(tmp_path / "pred.jsonl")
        stats = export_locomo_refined(report, out)
        assert stats["written"] == 2
        assert stats["duplicates"] == 1
        assert stats["skipped_invalid_qid"] == 1
        assert stats["missing_pred"] == 1
        lines = [json.loads(x) for x in open(out, encoding="utf-8")]
        assert lines == [
            {"qa_id": "conv-26#q0000", "predicted_answer": "7 May 2023"},
            {"qa_id": "conv-26#q0012", "predicted_answer": "Sunrise"},
        ]

    def test_questions_filter(self, tmp_path):
        report = self._write(tmp_path, "r.json", {"records": [
            {"qid": "conv-26:0", "pred": "a"},
            {"qid": "conv-26:1", "pred": "b"},
        ]})
        qfile = tmp_path / "questions.jsonl"
        qfile.write_text('{"qa_id": "conv-26#q0000"}\n', encoding="utf-8")
        out = str(tmp_path / "pred.jsonl")
        stats = export_locomo_refined(report, out,
                                      questions_path=str(qfile))
        assert stats["written"] == 1
        assert stats["skipped_not_in_questions"] == 1
        row = json.loads(open(out, encoding="utf-8").read().strip())
        assert row["qa_id"] == "conv-26#q0000"

    def test_preview_gate(self, tmp_path):
        report = self._write(tmp_path, "r.json", {"records": [
            {"qid": "conv-26:0", "pred_preview": "preview only"},
        ]})
        strict = export_locomo_refined(report, str(tmp_path / "a.jsonl"))
        assert strict["written"] == 0 and strict["missing_pred"] == 1
        lax = export_locomo_refined(
            report, str(tmp_path / "b.jsonl"), allow_preview=True)
        assert lax["written"] == 1 and lax["preview_used"] == 1

    def test_aggregate_only_report_rejected(self, tmp_path):
        report = self._write(tmp_path, "agg.json", {"aggregate": {}})
        with pytest.raises(ValueError):
            export_locomo_refined(report, str(tmp_path / "o.jsonl"))

    def test_cli_export_wiring(self, tmp_path, capsys):
        from mindforge.bench.cli import main
        report = self._write(tmp_path, "r.json", {"records": [
            {"qid": "conv-26:0", "pred": "answer"},
        ]})
        out = str(tmp_path / "cli.jsonl")
        assert main(["export", report, "--format", "locomo-refined",
                     "--out", out]) == 0
        assert json.loads(open(out, encoding="utf-8").read()) == {
            "qa_id": "conv-26#q0000", "predicted_answer": "answer"}


class TestSmokeDatasetUntouched:
    """装配层改动不得污染既有 smoke 数据集口径。"""

    def test_smoke_still_12(self):
        assert len(load_dataset("smoke")) == 12
