# -*- coding: utf-8 -*-
"""v6.8.1 修复契约：类别映射修正 + harness 口径对齐全量管道。

背景：
- LOCOMO_CATEGORY_MAP 1↔2 此前写反（v6.8.1 修正，证据：cat1 的
  95% 金标证据跨 ≥2 session、cat2 的 82% 为时间问句）。
- MindForge-bench 通用 harness 此前不带坐标 tags、不透传
  expand_context/time_anchor，无法复现 58.4% 全量口径（v6.8.1
  修复：datasets 透传 turn_metas，backends 打 tag，runner 算锚点）。
"""
import os
import unittest

from mindforge.bench.backends import MindForgeBackend, ContextWindowBackend
from mindforge.bench.datasets import LOCOMO_CATEGORY_MAP, load_dataset
from mindforge.bench.runner import run_benchmark
from mindforge.bench.judges import DeterministicJudge
from mindforge.bench.answerers import ExtractiveAnswerer

LOCOMO_DATA = os.environ.get("LOCOMO_DATA") or "/tmp/locomo10.json"


class TestCategoryMapFix(unittest.TestCase):

    def test_map_swap_fixed(self):
        # 1↔2 此前写反；真实映射以证据跨 session / 问句形态为据
        self.assertEqual(LOCOMO_CATEGORY_MAP[1], "multihop")
        self.assertEqual(LOCOMO_CATEGORY_MAP[2], "temporal")
        self.assertEqual(LOCOMO_CATEGORY_MAP[3], "open_domain")
        self.assertEqual(LOCOMO_CATEGORY_MAP[4], "singlehop")
        self.assertEqual(LOCOMO_CATEGORY_MAP[5], "adversarial")


class TestHarnessCalibration(unittest.TestCase):
    """MindForge-bench 复现 58.4% 口径的契约。"""

    def setUp(self):
        self.backend = MindForgeBackend()

    def tearDown(self):
        self.backend.close()

    def test_add_with_metas_writes_coord_tags(self):
        metas = [{"dia": "D1:3", "day": "session_1", "date": "2023-05-07 10:00"},
                 {"dia": "D2:1", "day": "session_2", "date": ""}]
        self.backend.add(["alice: 我周三搬家", "bob: 好的"],
                         category="bench_session", metas=metas)
        for mem in self.backend._mf._storage.list_memories(limit=100):
            tags = set(mem.tags or [])
            if "bob: 好的" in (mem.content or ""):
                self.assertIn("day:session_2", tags)
                self.assertIn("dia:D2:1", tags)
                self.assertIn("ctxgrp:bench-session_2", tags)
                self.assertIn("ctxseq:1", tags)
                # date 为空则不打 ctxdate
                self.assertNotIn("ctxdate:", "|".join(tags))
            else:
                self.assertIn("day:session_1", tags)
                # v6.9.0：ctxdate 统一存 ISO 日期（原样 "2023-05-07 10:00"
                # 会让 _parse_query_window/_normalize_temporal 失效）
                self.assertIn("ctxdate:2023-05-07", tags)

    def test_search_without_metas_unchanged(self):
        # 无 metas（smoke 链路）：不抛异常，正常返回
        self.backend.add(["alice: 我对花生过敏"], category="bench_session")
        hits = self.backend.search("过敏", 3)
        self.assertTrue(hits)

    def test_search_passthrough_kwargs(self):
        self.backend.add(
            ["alice: 周一开会", "alice: 周二验收", "alice: 周三复盘"],
            category="bench_session",
            metas=[{"dia": f"D1:{i}", "day": "session_1", "date": "2024-01-01"}
                   for i in range(3)])
        chunks = self.backend.search("开会", 1, expand_context=1,
                                     time_anchor="2024-01-01")
        self.assertTrue(chunks)
        # 命中轮 ±1 的邻居轮应并入 content（与全量管道同源）
        joined = "\n".join(c["content"] for c in chunks)
        self.assertIn("周二验收", joined)

    def test_context_window_backend_ignores_kwargs(self):
        b = ContextWindowBackend()
        b.add(["x"], category="c", metas=[{"dia": "d", "day": "s", "date": "d"}])
        self.assertEqual(len(b.search("q", 5, expand_context=2,
                                      time_anchor="2024-01-01")), 1)

    def test_runner_legacy_backend_typeerror_fallback(self):
        # 只实现旧协议的后端在 metas/旗标下仍可用（TypeError 降级）
        calls = {"add": [], "search": []}

        class LegacyBackend:
            name = "legacy"

            def add(self, texts, category):
                calls["add"].append((texts, category))
                return len(texts)

            def search(self, query, k):
                calls["search"].append((query, k))
                return [{"content": "alice: 周一开会", "category": "c",
                         "score": 1.0}]

            def reset(self):
                pass

            def close(self):
                pass

        items = [{
            "qid": "q1", "question": "什么时候开会", "gold_answer": "周一",
            "must_have": ["周一"], "category": "temporal",
            "source_turns": ["alice: 周一开会"],
            "meta": {"conv_id": "c0", "turn_metas": [
                {"dia": "D1:0", "day": "session_1", "date": "2024-01-01"}]},
        }]
        rep = run_benchmark(items, LegacyBackend(), ExtractiveAnswerer(),
                            DeterministicJudge(), k=1, dataset_id="t",
                            expand_context=2)
        self.assertEqual(rep["aggregate"]["count"], 1)
        self.assertEqual(rep["aggregate"]["acc"], 100.0)

    def test_runner_computes_group_anchor(self):
        seen = {}

        class SpyBackend(MindForgeBackend):
            def search(self, query, k, expand_context=0, time_anchor=None):
                seen["anchor"] = time_anchor
                seen["expand"] = expand_context
                return super().search(query, k, expand_context, time_anchor)

        items = [{
            "qid": "q1", "question": "何时", "gold_answer": "x",
            "must_have": ["x"], "category": "temporal",
            "source_turns": ["a: x"],
            "meta": {"conv_id": "c0", "turn_metas": [
                {"dia": "D1:0", "day": "session_1", "date": "2024-01-02"}]},
        }]
        b = SpyBackend()
        try:
            run_benchmark(items, b, ExtractiveAnswerer(), DeterministicJudge(),
                          k=1, dataset_id="t", expand_context=2)
            self.assertEqual(seen["anchor"], "2024-01-02")
            self.assertEqual(seen["expand"], 2)
        finally:
            b.close()


@unittest.skipUnless(os.path.isfile(LOCOMO_DATA),
                     "本地无 LoCoMo 数据（设 LOCOMO_DATA 启用）")
class TestLocomoTurnMetas(unittest.TestCase):

    def test_turn_metas_align_with_turns(self):
        items = load_dataset("locomo", data_path=LOCOMO_DATA, convs=1)
        it = items[0]
        metas = it["meta"]["turn_metas"]
        self.assertEqual(len(metas), len(it["source_turns"]))
        self.assertTrue(all("dia" in m and "day" in m and "date" in m
                            for m in metas))
        # conv-26 实测 199 问，首问类别按真实映射应落 multihop/temporal
        self.assertEqual(len(items), 199)
        cats = {i["category"] for i in items}
        self.assertTrue(cats <= {"singlehop", "multihop", "temporal",
                                 "adversarial", "open_domain"})


if __name__ == "__main__":
    unittest.main()
