# -*- coding: utf-8 -*-
"""v6.9.35 契约：P0 修复 + 事实落地 refine + 组装层去重。

覆盖：
1. --refine-ground 事实落地 refine 的四重门控（构造性安全：cat5/
   时间形/推断形/拒答草稿全部排除）
2. assemble_ctx 块级确定性去重（窗口扩展重叠块零信息损失剔除，
   独立证据保留）
3. --verify 收紧到 cat5 的接线（AST 层断言：verify 分支必须带
   类别条件，防止误杀回退到全类目）
"""
import ast
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BENCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "benchmarks")


class _Script:
    @staticmethod
    def load(name):
        import importlib.util
        path = os.path.join(BENCH, name)
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                      path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


class TestRefineGroundGate(unittest.TestCase):
    """事实落地 refine 门控契约：只动可核账的非时间事实题。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _Script.load("locomo_ctxwin_eval.py")

    def _gate(self, cat, q, gen="a normal answer"):
        return self.mod.refine_ground_gate(cat, q, gen)

    def test_adversarial_excluded(self):
        self.assertFalse(self._gate("5", "Where did Caroline go?"))

    def test_temporal_excluded(self):
        self.assertFalse(self._gate(
            "2", "When did Caroline go to the support group?"))

    def test_temporal_how_long_excluded(self):
        self.assertFalse(self._gate("2", "How long has Caroline lived there?"))

    def test_infer_excluded(self):
        self.assertFalse(self._gate(
            "3", "Would Caroline move back to her hometown?"))

    def test_refusal_excluded(self):
        self.assertFalse(self._gate(
            "4", "What pet does Caroline have?",
            "not mentioned in the conversation"))

    def test_plain_fact_question_passes(self):
        self.assertTrue(self._gate(
            "4", "What pet does Caroline have?", "a golden retriever"))

    def test_enum_fact_question_passes(self):
        self.assertTrue(self._gate(
            "1", "What hobbies does Caroline have?", "pottery, camping"))


class TestAssembleCtxDedup(unittest.TestCase):
    """组装层块级去重：精确重复块剔除，独立证据保留。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _Script.load("locomo_ctxwin_eval.py")

    @staticmethod
    def _hit(day, lines, content=None):
        h = SimpleNamespace()
        h.tags = [f"day:{day}", f"conv:c1", "ti:0", "dia:d1"]
        h.context_expansion = [(i, t) for i, t in enumerate(lines)]
        h.content = content or (lines[-1] if lines else "")
        return h

    def _assemble(self, hits, k=10, sess_dates=None):
        sess_dates = sess_dates or {"session_1": "2023-05-01"}
        class H:  # 模拟 mf.search 返回的 hits 容器
            def __init__(self, chunks):
                self.chunks = chunks
        return self.mod.assemble_ctx(H(hits), k, sess_dates)

    def test_identical_expansion_blocks_deduped(self):
        lines = ["hi", "how are you", "fine"]
        h1 = self._hit("session_1", lines)
        h2 = self._hit("session_1", lines)   # 完全相同的窗口扩展
        ctx = self._assemble([h1, h2])
        self.assertEqual(ctx.count("how are you"), 1)
        self.assertEqual(ctx.count("fine"), 1)

    def test_distinct_blocks_kept(self):
        h1 = self._hit("session_1", ["I like coffee"])
        h2 = self._hit("session_1", ["I have a dog"])
        ctx = self._assemble([h1, h2])
        self.assertIn("coffee", ctx)
        self.assertIn("dog", ctx)

    def test_plain_chunk_duplicate_skipped(self):
        h1 = self._hit("session_1", [], content="plain chunk text")
        h2 = self._hit("session_1", [], content="plain chunk text")
        ctx = self._assemble([h1, h2])
        self.assertEqual(ctx.count("plain chunk text"), 1)

    def test_plain_chunk_without_date_still_deduped(self):
        h1 = self._hit("session_9", [], content="no date here")
        h2 = self._hit("session_9", [], content="no date here")
        ctx = self._assemble([h1, h2], sess_dates={})
        self.assertEqual(ctx.count("no date here"), 1)


class TestVerifyCat5Scoping(unittest.TestCase):
    """--verify 必须带 cat5 条件（AST 层回归锚）。"""

    def test_verify_branch_requires_category_5(self):
        path = os.path.join(BENCH, "locomo_ctxwin_eval.py")
        src = open(path, encoding="utf-8").read()
        tree = ast.parse(src)
        found = None
        for node in ast.walk(tree):
            if (isinstance(node, ast.If)
                    and isinstance(node.test, ast.BoolOp)):
                seg = ast.get_source_segment(src, node.test) or ""
                if "args.verify" in seg:
                    found = seg
        self.assertIsNotNone(found, "verify 分支不存在")
        self.assertIn('"5"', found, "verify 分支缺少 cat5 类别排除条件")


if __name__ == "__main__":
    unittest.main()
