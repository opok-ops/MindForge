"""评测题数守恒契约（v7.0）：杜绝静默丢题而不显式失败。"""
import ast
import pathlib

import pytest

from mindforge.bench.eval_integrity import check_conservation


class TestConservationInvariant:
    def test_full_completion_passes(self):
        out = check_conservation({"q1", "q2"}, {"q1", "q2"}, set())
        assert out == {"target": 2, "written": 2, "unwritten": 0}

    def test_explicit_pending_unwritten_passes(self):
        # 断点续跑中途 API 失败未写盘：pending 如实记录则守恒成立
        out = check_conservation({"q1", "q2", "q3"}, {"q1"}, {"q2", "q3"})
        assert out["unwritten"] == 2

    def test_silent_drop_without_pending_fails(self):
        # 复刻 v6.9.36 事故模型：题没写进文件，又没留在 pending（静默丢失）
        with pytest.raises(ValueError):
            check_conservation({"q1", "q2", "q3"}, {"q1"}, {"q2"})

    def test_phantom_pending_fails(self):
        with pytest.raises(ValueError):
            check_conservation({"q1"}, {"q1"}, {"q9"})

    def test_eval_script_collects_target_and_calls_guard(self):
        src = pathlib.Path("benchmarks/locomo_ctxwin_eval.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        assert isinstance(tree, ast.Module)
        assert "target_qids.add(qid)" in src
        assert "check_conservation(scope_qids, done," in src
        # 守恒检查必须出现在最终 `if pending: raise SystemExit` 之前
        assert src.index("check_conservation(") < src.index("if pending:\n        raise SystemExit")
