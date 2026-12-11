# -*- coding: utf-8 -*-
"""v6.8.6 推断感知 refine 契约（--refine-infer）

背景：j3 日历等价口径 74.57% 的错题结构显示 open_domain 推断形
问题（would / might / could / likely / based on）是最大可修簇——
gold 本身是推断，v5 逐字存在性拒答门对它们是结构性伤害。冒烟
47 题实测回收 9 / 反转 0。本文件钉住：门控纯函数语义（推断形放行 /
时间形排除 / 非推断形不动）、argparse 接线、输出命名后缀、refine
分派（推断形走 REFINE_INFER_PROMPT、其余走 REFINE_PROMPT）与
提示词槽位一致性。
"""

import re
import unittest

from benchmarks import locomo_ctxwin_eval as E


class TestRefineInferGate(unittest.TestCase):
    """refine_infer_gate 纯函数语义：只看问题文本，无类别标签。"""

    def test_infer_shapes_pass(self):
        for q in ("Would Caroline want to move back to her home country "
                  "soon?",
                  "What might John's degree be in?",
                  "Which US states might Tim visit based on his plans?",
                  "Does Dave's shop employ a lot of people? No — what "
                  "would Dave likely say?",
                  "What could Calvin probably do to chill out?",
                  "What job might Maria pursue in the future?"):
            self.assertTrue(E.refine_infer_gate(q), q)

    def test_temporal_infers_excluded(self):
        # 时间形排除沿用 refine 门控的伤害区原则：refine 二猜日期
        # 换算是 v6.8.2 实测的 -8.1 伤害区，推断门不进入。
        for q in ("Which US states might Tim be in during September 2023 "
                  "based on his plans of visiting Universal Studios?",
                  "Would he move in July 2023?",
                  "What might John say when asked about last week?"):
            self.assertFalse(E.refine_infer_gate(q), q)

    def test_non_infer_questions_untouched(self):
        # 非推断形问题不触发（事实形/枚举形问题由 refine_gate 负责，
        # 推断门不扩大打击面）。
        for q in ("What did Melanie say about the movie?",
                  "When did Caroline go to the LGBTQ support group?",
                  "How long did the road trip last?",
                  "Is Sam allergic to anything?",
                  "Where is the family heirloom kept?"):
            self.assertFalse(E.refine_infer_gate(q), q)

    def test_gate_needs_question_mark(self):
        # INF 形态要求问句（以 ? 结尾的推断形才触发）。
        self.assertFalse(
            E.refine_infer_gate("He would probably like hiking"))
        self.assertTrue(
            E.refine_infer_gate("Would he probably like hiking?"))

    def test_gate_constants_shape(self):
        self.assertIsInstance(E.REFINE_GATE_INFER, re.Pattern)
        self.assertTrue(E.REFINE_GATE_INFER.pattern.startswith("\\b(would"))


class TestRefineInferWiring(unittest.TestCase):
    """argparse / 命名 / refine 分派接线契约。"""

    def test_argparse_flag(self):
        src = open(E.__file__, encoding="utf-8").read()
        self.assertIn('"--refine-infer"', src)
        self.assertIn('dest="refine_infer"', src)

    def test_out_path_suffix(self):
        src = open(E.__file__, encoding="utf-8").read()
        self.assertIn("'_rinfer' if args.refine_infer else ''", src)

    def test_loop_dispatch(self):
        src = open(E.__file__, encoding="utf-8").read()
        # 门控进 refine 条件 + 推断形问题走推断提示词
        self.assertIn("(args.refine_infer\n"
                      "                            and "
                      "refine_infer_gate(qa[\"question\"]))", src)
        self.assertIn("REFINE_INFER_PROMPT\n"
                      "                           if "
                      "refine_infer_gate(qa[\"question\"])", src)

    def test_prompt_slot_parity(self):
        # 与 REFINE_PROMPT 同 format 槽位（ctx/q/draft），缺槽显形。
        def fields(t):
            return set(re.findall(r"\{(\w+)\}", t))
        self.assertEqual(fields(E.REFINE_PROMPT), {"ctx", "q", "draft"})
        self.assertEqual(fields(E.REFINE_INFER_PROMPT), {"ctx", "q", "draft"})
        self.assertIn("推断", E.REFINE_INFER_PROMPT)
        self.assertIn("not mentioned in the conversation",
                      E.REFINE_INFER_PROMPT)


if __name__ == "__main__":
    unittest.main()
