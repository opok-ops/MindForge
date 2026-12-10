# -*- coding: utf-8 -*-
"""v6.9.9 答案质量预演契约：确定性 answerer 强化（零 LLM）。

- ``resolve_relative_time``：相对时间表述 → 绝对日期（ISO + 英文长格式），
  只追加不替换（0 反转是构造性保证），重叠表达式只取最长匹配；
- ``ExtractiveAnswerer(resolve_time/existence_gate)``：默认 resolve 开启、
  gate 关闭；gate 仅对 adversarial 类别生效（安全属性由类别限定保证）；
- runner 类别透传 + 旧签名降级；bench CLI ``--no-resolve-time`` /
  ``--existence-gate``。
"""
import inspect

import pytest

from mindforge.bench.answerers import (
    ExtractiveAnswerer, build_answerer, resolve_relative_time)


class TestResolveRelativeTime:
    @pytest.mark.parametrize("sentence,anchor,want", [
        ("I watched Dune last night", "2023-05-08", "2023-05-07"),
        ("We met yesterday", "2023-05-08", "2023-05-07"),
        ("the day before yesterday", "2023-05-08", "2023-05-06"),
        ("I go there tomorrow", "2023-05-08", "2023-05-09"),
        ("last week I started cello", "2023-05-08", "2023-05-01"),
        ("next week is the trip", "2023-05-08", "2023-05-15"),
        ("We met 3 days ago", "2023-05-08", "2023-05-05"),
        ("She left 2 weeks ago", "2023-05-08", "2023-04-24"),
        ("today is busy", "2023-05-08", "2023-05-08"),
    ])
    def test_conversions(self, sentence, anchor, want):
        assert want in resolve_relative_time(sentence, anchor)

    def test_human_format_included(self):
        out = resolve_relative_time("last night", "2023-05-08")
        assert "7 May 2023" in out

    def test_no_relative_expression(self):
        assert resolve_relative_time("I like sushi", "2023-05-08") == ""

    def test_missing_or_bad_anchor(self):
        assert resolve_relative_time("yesterday", "") == ""
        assert resolve_relative_time("yesterday", "not-a-date") == ""
        assert resolve_relative_time("yesterday", "2023-02-30") == ""
        assert resolve_relative_time("", "2023-05-08") == ""

    def test_overlap_guard_longest_wins(self):
        # "the day before yesterday" 不得再被 "yesterday" 规则重复命中
        out = resolve_relative_time("the day before yesterday", "2023-05-08")
        assert out.count("2023-05-06") == 1
        assert "2023-05-07" not in out

    def test_duplicate_conversions_deduped(self):
        out = resolve_relative_time("yesterday and last night", "2023-05-08")
        assert out.count("2023-05-07") == 1

    def test_multiple_distinct_expressions(self):
        out = resolve_relative_time("3 days ago and last week", "2023-05-08")
        assert "2023-05-05" in out and "2023-05-01" in out


class TestExtractiveAnswerer:
    CHUNKS = [{"content": "[2023-05-08] Joanna: I watched Dune last night"}]

    def test_append_only_keeps_original_sentence(self):
        a = ExtractiveAnswerer()
        out = a.answer("When did Joanna watch Dune?", self.CHUNKS)
        assert out.startswith("[2023-05-08] Joanna: I watched Dune last night")
        assert "2023-05-07" in out

    def test_resolve_off_is_v696_behavior(self):
        a = ExtractiveAnswerer(resolve_time=False)
        assert a.answer("When did Joanna watch Dune?",
                        self.CHUNKS) == "[2023-05-08] Joanna: I watched Dune last night"

    def test_no_date_prefix_no_conversion(self):
        a = ExtractiveAnswerer()
        out = a.answer("When?", [{"content": "Joanna: last night"}])
        assert out == "Joanna: last night"

    def test_gate_off_by_default(self):
        a = ExtractiveAnswerer()
        out = a.answer("What is her salary?",
                       [{"content": "[2023-05-08] Joanna: I like sushi"}],
                       category="adversarial")
        assert "sushi" in out

    def test_gate_only_for_adversarial(self):
        g = ExtractiveAnswerer(existence_gate=True)
        chunks = [{"content": "[2023-05-08] Joanna: I like sushi"}]
        assert g.answer("What is her salary?", chunks,
                        category="adversarial") == "not mentioned"
        assert g.answer("What is her salary?", chunks,
                        category="5") == "not mentioned"
        assert "sushi" in g.answer("What is her salary?", chunks,
                                   category="singlehop")

    def test_gate_keeps_overlapping_answer(self):
        g = ExtractiveAnswerer(existence_gate=True)
        out = g.answer("What does Joanna like?",
                       [{"content": "[2023-05-08] Joanna: I like sushi"}],
                       category="adversarial")
        assert "sushi" in out

    def test_empty_chunks_no_raise(self):
        for a in (ExtractiveAnswerer(), ExtractiveAnswerer(existence_gate=True)):
            assert a.answer("q", [], category="adversarial") in ("", "not mentioned")

    def test_build_answerer_flags(self):
        a = build_answerer("extractive", resolve_time=False, existence_gate=True)
        assert a._resolve_time is False and a._existence_gate is True
        d = build_answerer("extractive")
        assert d._resolve_time is True and d._existence_gate is False


class TestRunnerAndCliWiring:
    def test_runner_passes_category_with_fallback(self):
        from mindforge.bench import runner
        src = inspect.getsource(runner.run_benchmark)
        assert 'category=it.get("category", "")' in src
        assert "except TypeError" in src

    def test_cli_flags_wired(self):
        from mindforge.bench import cli
        src = inspect.getsource(cli.cmd_run)
        assert "--no-resolve-time" in src
        assert "--existence-gate" in src
        assert "resolve_time=args.resolve_time" in src
        assert "existence_gate=args.existence_gate" in src

    def test_old_signature_answerer_still_works(self):
        """runner 的 TypeError 降级：旧签名 answerer 不接收 category。"""

        class Old:
            name = "old"

            def answer(self, question, chunks):
                return "ok"

            def close(self):
                pass

        o = Old()
        try:
            o.answer("q", [], category="1")
            raised = False
        except TypeError:
            raised = True
        assert raised  # runner 依赖这个 TypeError 走降级分支
