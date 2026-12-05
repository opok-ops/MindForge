# -*- coding: utf-8 -*-
"""v6.8.3 契约：refine 问题形态门控（--refine-gate）。

v6.8.2 实测：ungated refine 在 judge-v2 口径下 temporal -8.1pt、
multihop +9.4pt——伤害区与受益区都真实存在，唯一可行的组合是
按问题形态放行。契约锁定：
1. 门控函数为纯文本判定（运行期无类别标签）
2. 时间形问题一律不放行（伤害区归零）
3. 枚举形问题放行（受益区覆盖）
4. argparse / 输出命名接线存在
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BENCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "benchmarks")


class TestRefineGate(unittest.TestCase):
    """问题形态门控：时间形排除 + 枚举形放行 + 确定性。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(BENCH, "locomo_ctxwin_eval.py")
        spec = importlib.util.spec_from_file_location("locomo_ctxwin_eval",
                                                      path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_gate_is_pure_function_of_question_text(self):
        gate = self.mod.refine_gate
        # 同输入同输出（无状态/无随机）
        for q in ("What are the names of John's pets?",
                  "When did Mary move to Chicago?",
                  "How many times did they meet?"):
            self.assertEqual(gate(q), gate(q))

    def test_temporal_questions_never_pass(self):
        # 伤害区（refine 实测 temporal -8.1pt）：一切时间形一律不放行，
        # 即使同时是枚举形
        for q in ("When did John start working at Google?",
                  "How long did their trip last?",
                  "How many months passed between the two meetings?",
                  "What year did Mary graduate?",
                  "Which month was the concert held in?",
                  "What did they do on 26 September?",
                  "Where was she living in 2023?",
                  "As of last week, what projects were ongoing?"):
            self.assertFalse(self.mod.refine_gate(q), q)

    def test_enumeration_questions_pass(self):
        # 受益区（refine 实测 multihop +9.4pt）：枚举/清单形放行
        for q in ("What are the names of John's pets?",
                  "What were the two hobbies Mary mentioned?",
                  "Which cities did they both visit?",
                  "List all the books they discussed.",
                  "What has Sam done to improve his health?",
                  "Who have volunteered at the shelter?",
                  "How many times did they go hiking together?",
                  "What kinds of food did they prepare?"):
            self.assertTrue(self.mod.refine_gate(q), q)

    def test_non_enum_non_temporal_questions_do_not_pass(self):
        # 非枚举形的是非/细节问不触发 refine（避免无效开销）
        for q in ("Did John enjoy the concert?",
                  "Is Sam allergic to anything?",
                  "Where is the family heirloom kept?"):
            self.assertFalse(self.mod.refine_gate(q), q)

    def test_gate_patterns_exposed_as_module_constants(self):
        self.assertIsNotNone(self.mod.REFINE_GATE_TEMPORAL.search("in 2023"))
        self.assertIsNotNone(self.mod.REFINE_GATE_TEMPORAL.search("how long"))
        self.assertIsNotNone(self.mod.REFINE_GATE_ENUM.search("what were"))


class TestJudgeV3CalendarEquivalence(unittest.TestCase):
    """v6.8.4 日历等价判官：契约与接线。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(BENCH, "locomo_ctxwin_eval.py")
        spec = importlib.util.spec_from_file_location("locomo_ctxwin_eval",
                                                      path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_v3_extends_v2_with_calendar_rule(self):
        v2 = self.mod.JUDGE_PROMPT_V2
        v3 = self.mod.JUDGE_PROMPT_V3
        # v3 是 v2 的超集：语义等价判据保留，追加日历等价段
        for line in ("评分标准（1-10 整数）：", "只输出一个整数分数。"):
            self.assertIn(line, v2)
            self.assertIn(line, v3)
        self.assertIn("日历等价", v3)
        # 关键语义：算术正确的换算不扣分，算错照样扣
        self.assertIn("换算正确的具体日期", v3)
        self.assertIn("换算错误", v3)
        self.assertIn("日历等价救不了算错", v3)

    def test_judge_v3_route_and_naming(self):
        src = open(os.path.join(BENCH, "locomo_ctxwin_eval.py"),
                   encoding="utf-8").read()
        self.assertIn('choices=["v1", "v2", "v3"]', src)
        self.assertIn("'_j3' if args.judge_prompt == 'v3' else ''", src)
        self.assertIn("JUDGE_PROMPT_V3", src)


class TestRefineGateWiring(unittest.TestCase):
    """argparse / 输出命名 / 生成回路接线契约。"""

    @classmethod
    def setUpClass(cls):
        cls.src = open(os.path.join(BENCH, "locomo_ctxwin_eval.py"),
                       encoding="utf-8").read()

    def test_refine_gate_flag_exists(self):
        self.assertIn('"--refine-gate"', self.src)
        self.assertIn("dest=\"refine_gate\"", self.src)

    def test_out_path_gets_rgate_suffix(self):
        self.assertIn("'_rgate' if args.refine_gate else ''", self.src)

    def test_generation_loop_gates_refine_call(self):
        # ungated refine 与 gated refine 都走同一条 REFINE_PROMPT 回路
        self.assertIn("args.refine_gate", self.src)
        self.assertIn('refine_gate(qa["question"])', self.src)


class TestDateTable(unittest.TestCase):
    """v6.8.4 结构化会话日期表：组装层契约。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(BENCH, "locomo_ctxwin_eval.py")
        spec = importlib.util.spec_from_file_location("locomo_ctxwin_eval",
                                                      path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_table_lists_dates_with_weekdays(self):
        t = self.mod.build_date_table(
            {"session_1": "2023-07-15 10:00", "session_2": "2023-08-23 18:30"})
        self.assertIn("session_1：2023-07-15（Saturday）", t)
        self.assertIn("session_2：2023-08-23（Wednesday）", t)

    def test_table_skips_undated_sessions(self):
        t = self.mod.build_date_table(
            {"session_1": "2023-07-15 10:00", "session_2": ""})
        self.assertIn("session_1", t)
        self.assertNotIn("session_2", t)

    def test_empty_dates_returns_empty_string(self):
        self.assertEqual(self.mod.build_date_table({"session_1": ""}), "")
        self.assertEqual(self.mod.build_date_table({}), "")

    def test_bad_date_falls_back_to_question_mark(self):
        t = self.mod.build_date_table({"session_1": "not-a-date"})
        self.assertIn("（?）", t)

    def test_flag_and_wiring_exist(self):
        src = open(os.path.join(BENCH, "locomo_ctxwin_eval.py"),
                   encoding="utf-8").read()
        self.assertIn('"--date-table"', src)
        self.assertIn("'_dtable' if args.date_table else ''", src)
        self.assertIn("build_date_table(sess_dates)", src)


if __name__ == "__main__":
    unittest.main()
