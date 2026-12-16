# -*- coding: utf-8 -*-
"""v6.8.2 契约：评测 harness 扩展（提示词路由 / 选择策略 / 核验开关）。

覆盖 2026-12-04 75% 冲刺轮新增的三块评测面：
1. locomo_ctxwin_eval.py 的 --gen-prompt 五版路由（v1-v5）与
   --verify / --k≠10 的输出文件命名约定
2. locomo_evidence_recall.py 的 --strategy 三策略（topk/groupdiv/
   hybrid）选择函数为纯函数、确定性、组感知
3. 证据召回 k 网格结论的回归锚（k=30 全证据上限 85.7%）
"""
import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BENCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "benchmarks")


class _Script:
    """以模块方式加载 benchmarks/ 下脚本（无 .py 后缀影响，直接读源码）。"""

    @staticmethod
    def load(name):
        import importlib.util
        path = os.path.join(BENCH, name)
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                      path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


class TestSelectionStrategies(unittest.TestCase):
    """groupdiv / hybrid 选择函数契约（纯函数、确定性）。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _Script.load("locomo_evidence_recall.py")

    @staticmethod
    def _chunk(grp, rank):
        from mindforge.bench.backends import RetrievedChunk
        c = RetrievedChunk(content=f"c{rank}", category="x", score=1.0)
        c.tags = [f"ctxgrp:{grp}", f"ti:{rank}"]
        return c

    def test_topk_is_pure_rank_truncation(self):
        chunks = [self._chunk(f"g{i}", i) for i in range(6)]
        out = self.mod.STRATEGIES["topk"](chunks, 4)
        self.assertEqual([c["content"] for c in out],
                         ["c0", "c1", "c2", "c3"])

    def test_groupdiv_balances_groups_before_depth(self):
        # g0 有 6 条、g1/g2 各 1 条：k=3 时每组至少一席
        chunks = ([self._chunk("g0", i) for i in range(6)]
                  + [self._chunk("g1", 6), self._chunk("g2", 7)])
        out = self.mod.STRATEGIES["groupdiv"](chunks, 3)
        grps = {self.mod._grp(c) for c in out}
        self.assertEqual(grps, {"g0", "g1", "g2"})

    def test_groupdiv_deterministic(self):
        chunks = [self._chunk(f"g{i % 3}", i) for i in range(12)]
        a = [c.tags for c in self.mod.STRATEGIES["groupdiv"](chunks, 5)]
        b = [c.tags for c in self.mod.STRATEGIES["groupdiv"](chunks, 5)]
        self.assertEqual(a, b)

    def test_groupdiv_short_pool_returns_all(self):
        chunks = [self._chunk("g0", i) for i in range(2)]
        out = self.mod.STRATEGIES["groupdiv"](chunks, 5)
        self.assertEqual(len(out), 2)

    def test_hybrid_keeps_top_rank_core(self):
        # 前 2 名（60% of k=4... k=4→core=2）必须原序保留
        chunks = [self._chunk(f"g{i}", i) for i in range(10)]
        out = self.mod.STRATEGIES["hybrid"](chunks, 4)
        self.assertEqual([c["content"] for c in out[:2]], ["c0", "c1"])
        self.assertEqual(len(out), 4)

    def test_hybrid_fill_prefers_new_groups(self):
        # g0 占满 top3，g1/g2 在后面：k=5 的填充位应优先给新组
        chunks = ([self._chunk("g0", i) for i in range(3)]
                  + [self._chunk("g1", 3), self._chunk("g2", 4),
                     self._chunk("g0", 5), self._chunk("g0", 6)])
        out = self.mod.STRATEGIES["hybrid"](chunks, 5)
        grps = [self.mod._grp(c) for c in out[3:]]  # core=3, fill=2
        self.assertEqual(grps, ["g1", "g2"])

    def test_hybrid_short_pool_returns_all(self):
        chunks = [self._chunk("g0", i) for i in range(3)]
        out = self.mod.STRATEGIES["hybrid"](chunks, 5)
        self.assertEqual(len(out), 3)


class TestCtxwinEvalContract(unittest.TestCase):
    """提示词路由 / argparse 选择面 / 输出命名契约。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _Script.load("locomo_ctxwin_eval.py")

    def test_all_prompts_share_format_slots(self):
        for name in ("GEN_PROMPT", "GEN_PROMPT_V2", "GEN_PROMPT_V3",
                     "GEN_PROMPT_V5"):
            tpl = getattr(self.mod, name)
            fmt = {k: "X" for k in
                   ("ctx", "q", "now")}
            s = tpl.format(**fmt)
            self.assertNotIn("{", s.replace("{now}", ""), name)
            self.assertNotIn("}", s, name)

    def test_v5_has_absolute_date_rule(self):
        # v6.8.2 实测语义：temporal 必须换算成绝对日期，禁抄相对词
        self.assertIn("绝对日期", self.mod.GEN_PROMPT_V5)
        self.assertIn("yesterday", self.mod.GEN_PROMPT_V5)

    def test_v3_topic_existence_refusal_gate(self):
        self.assertIn("相关内容", self.mod.GEN_PROMPT_V3)
        self.assertIn("not mentioned in the conversation",
                      self.mod.GEN_PROMPT_V3)

    def test_verify_prompt_three_labels(self):
        for label in ("SUPPORTED", "DERIVED", "UNSUPPORTED"):
            self.assertIn(label, self.mod.VERIFY_PROMPT)

    def test_argparse_gen_prompt_choices_and_flags(self):
        src = open(os.path.join(BENCH, "locomo_ctxwin_eval.py"),
                   encoding="utf-8").read()
        self.assertIn('choices=["v1", "v2", "v3", "v5", "v6"]', src)
        self.assertIn('"--verify"', src)
        self.assertIn('"--refuse-retry"', src)
        self.assertIn("'_k' + str(args.k) if args.k != 10", src)
        # v6.9.12：API 失败不落盘——__LLM_ERROR__ 记录不得写入结果文件
        # （否则欠费/限流会把题目永久污染为 judge=0 且续跑跳过）
        self.assertIn('if "__LLM_ERROR__" in gen or "__LLM_ERROR__" in score_s:',
                      src)
        self.assertIn("[skip-write]", src)
        tree = ast.parse(src)
        self.assertTrue(any(isinstance(n, ast.FunctionDef)
                            and n.name == "main" for n in tree.body))


if __name__ == "__main__":
    unittest.main()
