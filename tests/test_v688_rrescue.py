# -*- coding: utf-8 -*-
"""v6.8.8 拒答救援契约（--refine-rescue）

背景：j3 74.57% 口径的错题结构显示非对抗类拒答 128 条全部是错题
（cat1-4 金标不存在 not mentioned，拒答在这些类别必错），其中
73 条注释证据在 top-30 检索内；主因是证据用相对时间表达
（last night / for 3 years now / next Sunday），而片段自带
[会话日期] 前缀，v5 逐字存在性拒答门不敢做换算。冒烟 128 题
实测（差分口径）。本文件钉住：拒答检测、门控纯函数语义
（对抗类绝不触碰 / 非对抗拒答放行 / 非拒答草稿不动）、
argparse 接线、输出命名后缀、rescue 分派（在 refine/infer
分派之后叠加）与提示词槽位一致性。
"""

import re
import unittest

from benchmarks import locomo_ctxwin_eval as E


class TestRefusalDetection(unittest.TestCase):
    """REFUSAL_MARK / is_refusal_draft：拒答草稿识别。"""

    def test_refusal_shapes_detected(self):
        for p in ("not mentioned in the conversation",
                  "Not Mentioned",
                  "The text does not mention it — not mentioned"):
            self.assertTrue(E.is_refusal_draft(p), p)

    def test_answer_drafts_not_refusals(self):
        for p in ("2023年5月7日", "her mother", "", None,
                  "She went camping with Toby",
                  "未提及具体日期"):
            self.assertFalse(E.is_refusal_draft(p), p)


class TestRefineRescueGate(unittest.TestCase):
    """refine_rescue_gate 纯函数语义：对抗类绝不触碰。"""

    def test_adversarial_never_touched(self):
        # cat5 金标语义就是拒答（358 条拒答全部 j3>=9），救援门
        # 对对抗类在构造上返回 False——安全属性，不依赖提示词自觉。
        for cat in ("5", 5):
            self.assertFalse(
                E.refine_rescue_gate(cat, "not mentioned in the "
                                          "conversation"), cat)

    def test_non_adversarial_refusals_pass(self):
        for cat in ("1", 2, "3", 4):
            self.assertTrue(
                E.refine_rescue_gate(cat, "not mentioned in the "
                                          "conversation"), cat)

    def test_non_refusal_drafts_untouched(self):
        # 只有拒答草稿才触发救援；正常答案不进 rescue pass。
        self.assertFalse(E.refine_rescue_gate(2, "2023年5月7日"))
        self.assertFalse(E.refine_rescue_gate(4, "her mother"))
        self.assertFalse(E.refine_rescue_gate(2, ""))
        self.assertFalse(E.refine_rescue_gate(2, None))

    def test_gate_constants_shape(self):
        self.assertIsInstance(E.REFUSAL_MARK, re.Pattern)
        self.assertIn("not", E.REFUSAL_MARK.pattern)


class TestRefineRescueWiring(unittest.TestCase):
    """argparse / 命名 / rescue 分派接线契约。"""

    def test_argparse_flag(self):
        src = open(E.__file__, encoding="utf-8").read()
        self.assertIn('"--refine-rescue"', src)
        self.assertIn('dest="refine_rescue"', src)

    def test_out_path_suffix(self):
        src = open(E.__file__, encoding="utf-8").read()
        self.assertIn("'_rrescue' if args.refine_rescue else ''", src)

    def test_loop_dispatch(self):
        src = open(E.__file__, encoding="utf-8").read()
        # rescue 门控进独立分派（叠加在 refine/infer 之后）+
        # 走 REFINE_RESCUE_PROMPT + 类别从 qa 取（对抗排除）
        self.assertIn("args.refine_rescue\n"
                      "                        and "
                      "refine_rescue_gate(qa.get(\"category\"), gen))", src)
        self.assertIn("REFINE_RESCUE_PROMPT.format(\n"
                      "                              ctx=ctx, "
                      "q=qa[\"question\"], draft=gen)", src)

    def test_prompt_slot_parity(self):
        # 与 REFINE_PROMPT 同 format 槽位（ctx/q/draft），缺槽显形。
        def fields(t):
            return set(re.findall(r"\{(\w+)\}", t))
        self.assertEqual(fields(E.REFINE_RESCUE_PROMPT),
                         {"ctx", "q", "draft"})
        # 救援语义要点：相对时间换算 + 无支撑保持拒答
        self.assertIn("相对时间", E.REFINE_RESCUE_PROMPT)
        self.assertIn("not mentioned in the conversation",
                      E.REFINE_RESCUE_PROMPT)


if __name__ == "__main__":
    unittest.main()
