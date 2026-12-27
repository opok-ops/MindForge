# -*- coding: utf-8 -*-
"""v6.9.36 回归锚：核验器标签归一化。

缺陷（v6.9.35 判官端到端重测实测暴露）：``benchmarks/locomo_ctxwin_eval.py``
的 --verify 分支用严格集合匹配 ``raw in {"SUPPORTED", "DERIVED",
"UNSUPPORTED"}`` 校验核验器回包。GLM-4-Flash 会回 ``**SUPPORTED**``（带
markdown 粗体），严格匹配判成无效，命中 ``[skip-write] ... 核验失败`` 后
``continue`` —— 该题不写盘、断点续跑时回包不变，,**永久丢题**（一次全量
丢 5/1986，静默、不报错）。

修复：``mindforge.bench.judges.parse_label`` 做标签归一化（去 markdown/
标点、大写、取首 token），无法识别时不再丢题，只标记 ``verify_unknown``。
"""
import ast
import pathlib
import unittest

from mindforge.bench.judges import VERIFY_LABELS, parse_label

ROOT = pathlib.Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks" / "locomo_ctxwin_eval.py"


class TestParseLabel(unittest.TestCase):
    """标签归一化的行为契约。"""

    def test_markdown_bold_is_normalized(self):
        # 实测原始回包
        self.assertEqual(parse_label("**SUPPORTED**"), "SUPPORTED")
        self.assertEqual(parse_label(" **UNSUPPORTED**\n"), "UNSUPPORTED")

    def test_trailing_punctuation_and_case(self):
        self.assertEqual(parse_label("unsupported."), "UNSUPPORTED")
        self.assertEqual(parse_label("Derived\n"), "DERIVED")
        self.assertEqual(parse_label("\tSUPPORTED。"), "SUPPORTED")

    def test_backtick_and_quotes(self):
        self.assertEqual(parse_label("`DERIVED`"), "DERIVED")
        self.assertEqual(parse_label('"SUPPORTED"'), "SUPPORTED")

    def test_unrecognizable_returns_none(self):
        # 不做全文搜索：避免 "not SUPPORTED" 被误判为 SUPPORTED
        self.assertIsNone(parse_label("I think it is supported"))
        self.assertIsNone(parse_label("not SUPPORTED"))
        self.assertIsNone(parse_label(""))
        self.assertIsNone(parse_label("   "))
        self.assertIsNone(parse_label(None))
        self.assertIsNone(parse_label("__LLM_ERROR__"))

    def test_labels_are_three_way_protocol(self):
        self.assertEqual(set(VERIFY_LABELS),
                         {"SUPPORTED", "DERIVED", "UNSUPPORTED"})


class TestVerifyBranchNoLongerDrops(unittest.TestCase):
    """benchmark 源层断言：核验分支不得再静默丢题。"""

    @classmethod
    def setUpClass(cls):
        cls.src = BENCH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.src)

    def test_uses_parse_label(self):
        self.assertIn("parse_label(ver_raw)", self.src,
                      "verify 分支未走归一化")

    def test_api_error_still_skips_write(self):
        # v6.9.12 语义保留：API 失败不落盘
        self.assertIn("核验 API 失败", self.src)

    def test_no_silent_drop_on_label_mismatch(self):
        self.assertIn("verify-unknown", self.src)
        self.assertNotIn('核验失败")', self.src,
                         "仍存在标签不匹配即丢题的分支")

    def test_unknown_verify_is_recorded(self):
        self.assertIn('rec["verify_unknown"]', self.src)

    def test_import_is_used(self):
        names = [a.name for n in ast.walk(self.tree)
                 if isinstance(n, ast.ImportFrom)
                 for a in n.names]
        self.assertIn("parse_label", names)


if __name__ == "__main__":
    unittest.main()
