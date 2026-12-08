# -*- coding: utf-8 -*-
"""v6.9.2 输入校验与错误出口的契约测试。

覆盖本版修复的缺陷（全部为「静默错误结果」或「抛栈」两类）：

1. 主 CLI：SQLite 把负数 LIMIT 当成“不限”、负数 OFFSET 当成 0，
   `--limit/--top/--count/--days` 曾静默返回全部行或 0 行，
   `search --limit -3` 直接抛 ValueError 栈；`--port 99999` 打印非法地址。
2. bench CLI：`--k 0` 静默产出 0% 报告、`--k -5` 抛栈、缺 `--data` 抛栈；
   `export`/`report` 对缺失/损坏输入抛栈，对缺 records 的报告静默写 0 条。
3. bench.export：报告非对象 / 缺 records / questions 文件损坏时静默写出空提交。
4. core.import_json：非对象、缺 memories、memories 非数组、JSON 损坏。
5. REST / MCP：limit、depth 等数值参数改走 _safe_int 夹取。
6. LLM 判官/生成器与嵌入后端：端点必须是 http(s)。
"""
import inspect
import json

import pytest

from mindforge.bench import cli as bench_cli
from mindforge.bench.export import export_locomo_refined
from mindforge.cli.main import main as cli_main
from mindforge.core.embedding import _require_http_url as embedding_http_url
from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "v692.db")


def _run_cli(argv):
    """主 CLI：argparse 校验失败时抛 SystemExit(2)。"""
    with pytest.raises(SystemExit) as exc:
        cli_main(argv)
    return exc.value.code


class TestMainCliNumericBounds:
    @pytest.mark.parametrize("argv", [
        ["search", "apple", "--limit", "-3"],
        ["search", "apple", "--limit", "0"],
        ["search", "apple", "--limit", "abc"],
        ["list", "--limit", "-5"],
        ["list", "--limit", "0"],
        ["list", "--offset", "-2"],
        ["recent", "--limit", "-1"],
        ["trash", "--limit", "-5"],
        ["tags", "--top", "-5"],
        ["cats", "--top", "-5"],
        ["top", "--count", "-3"],
        ["random", "--count", "-1"],
        ["timeline", "--days", "-5"],
        ["serve", "--port", "99999"],
        ["serve", "--port", "0"],
    ])
    def test_rejected(self, db_path, argv):
        assert _run_cli(["--db-path", db_path] + argv) == 2

    def test_offset_zero_still_allowed(self, db_path):
        # main() 成功路径 sys.exit(0)；关键是 --offset 0 不再被拒（失败码 2）
        with pytest.raises(SystemExit) as exc:
            cli_main(["--db-path", db_path, "list", "--offset", "0"])
        assert exc.value.code == 0

    def test_no_negative_limit_left_in_parser(self):
        """回归护栏：解析器里不再有裸 type=int 的分页参数。"""
        from mindforge.cli import main as cli_mod

        source = inspect.getsource(cli_mod)
        assert 'add_argument("--limit", type=int' not in source
        assert 'add_argument("--offset", type=int' not in source
        assert 'add_argument("--top", type=int' not in source


class TestBenchCliValidation:
    @pytest.mark.parametrize("argv", [
        ["run", "--k", "0"],
        ["run", "--k", "-5"],
        ["run", "--convs", "0"],
        ["run", "--expand-context", "-1"],
        ["run", "--assembly-budget-multiplier", "0"],
        ["run", "--assembly-max-budget", "0"],
    ])
    def test_run_rejects_bad_numbers(self, argv):
        with pytest.raises(SystemExit) as exc:
            bench_cli.main(argv)
        assert exc.value.code == 2

    def test_locomo_without_data_is_clean_error(self, capsys):
        assert bench_cli.main(["run", "--dataset", "locomo"]) == 2
        assert "--data" in capsys.readouterr().err

    def test_llm_judge_without_key_is_clean_error(self, monkeypatch, capsys):
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        assert bench_cli.main(["run", "--judge", "llm"]) == 2
        assert "--judge-api-key" in capsys.readouterr().err

    def test_export_missing_report(self, capsys):
        assert bench_cli.main(["export", "does-not-exist.json"]) == 2
        assert "导出失败" in capsys.readouterr().err

    def test_export_malformed_report(self, tmp_path, capsys):
        bad = tmp_path / "bad.json"
        bad.write_text("{oops", encoding="utf-8")
        assert bench_cli.main(["export", str(bad)]) == 2
        assert "导出失败" in capsys.readouterr().err

    def test_export_zero_written_is_failure(self, tmp_path, capsys):
        report = tmp_path / "r.json"
        report.write_text(json.dumps({"records": [{"qid": "conv-26:0",
                                                   "pred": ""}]}),
                          encoding="utf-8")
        rc = bench_cli.main(["export", str(report),
                             "--out", str(tmp_path / "p.jsonl")])
        assert rc == 2
        assert "0 条" in capsys.readouterr().err

    def test_report_missing_file(self, capsys):
        assert bench_cli.main(["report", "nope.json"]) == 2
        assert "读取失败" in capsys.readouterr().err


class TestExportGuards:
    def test_report_without_records(self, tmp_path):
        report = tmp_path / "r.json"
        report.write_text(json.dumps({"foo": 1}), encoding="utf-8")
        with pytest.raises(ValueError):
            export_locomo_refined(str(report), str(tmp_path / "o.jsonl"))

    def test_report_not_object(self, tmp_path):
        report = tmp_path / "r.json"
        report.write_text(json.dumps([1, 2]), encoding="utf-8")
        with pytest.raises(ValueError):
            export_locomo_refined(str(report), str(tmp_path / "o.jsonl"))

    def test_records_not_list(self, tmp_path):
        report = tmp_path / "r.json"
        report.write_text(json.dumps({"records": {"a": 1}}), encoding="utf-8")
        with pytest.raises(ValueError):
            export_locomo_refined(str(report), str(tmp_path / "o.jsonl"))

    def test_malformed_questions_line(self, tmp_path):
        report = tmp_path / "r.json"
        report.write_text(json.dumps({"records": [{"qid": "a:0",
                                                   "pred": "x"}]}),
                          encoding="utf-8")
        q = tmp_path / "q.jsonl"
        q.write_text('{"qa_id": "a#q0000"}\n{oops\n', encoding="utf-8")
        with pytest.raises(ValueError):
            export_locomo_refined(str(report), str(tmp_path / "o.jsonl"),
                                  questions_path=str(q))

    def test_questions_without_qa_id(self, tmp_path):
        report = tmp_path / "r.json"
        report.write_text(json.dumps({"records": [{"qid": "a:0",
                                                   "pred": "x"}]}),
                          encoding="utf-8")
        q = tmp_path / "q.jsonl"
        q.write_text('{"nope": 1}\n', encoding="utf-8")
        with pytest.raises(ValueError):
            export_locomo_refined(str(report), str(tmp_path / "o.jsonl"),
                                  questions_path=str(q))


class TestImportJsonStructure:
    @staticmethod
    def _mf(tmp_path):
        return MindForge(config=MemoryConfig(
            db_path=str(tmp_path / "imp.db"), encrypted=False))

    def test_malformed_json(self, tmp_path):
        p = tmp_path / "bad.json"
        p.write_text("{oops", encoding="utf-8")
        mf = self._mf(tmp_path)
        try:
            with pytest.raises(ValueError):
                mf.import_json(str(p))
        finally:
            mf.close()

    def test_top_level_not_object(self, tmp_path):
        p = tmp_path / "list.json"
        p.write_text("[1, 2, 3]", encoding="utf-8")
        mf = self._mf(tmp_path)
        try:
            with pytest.raises(ValueError):
                mf.import_json(str(p))
        finally:
            mf.close()

    def test_missing_memories_key(self, tmp_path):
        p = tmp_path / "obj.json"
        p.write_text('{"foo": 1}', encoding="utf-8")
        mf = self._mf(tmp_path)
        try:
            with pytest.raises(ValueError):
                mf.import_json(str(p))
        finally:
            mf.close()

    def test_memories_not_list(self, tmp_path):
        p = tmp_path / "obj.json"
        p.write_text('{"memories": {"a": 1}}', encoding="utf-8")
        mf = self._mf(tmp_path)
        try:
            with pytest.raises(ValueError):
                mf.import_json(str(p))
        finally:
            mf.close()

    def test_valid_payload_still_imports(self, tmp_path):
        p = tmp_path / "ok.json"
        p.write_text(json.dumps({"memories": [{"content": "apple"}]}),
                     encoding="utf-8")
        mf = self._mf(tmp_path)
        try:
            stats = mf.import_json(str(p))
            assert stats["imported"] == 1
        finally:
            mf.close()


class TestBoundaryClamping:
    def test_rest_no_raw_limit_parse(self):
        import re

        from mindforge.api.server import MindForgeAPIHandler

        source = inspect.getsource(MindForgeAPIHandler.do_GET)
        # 注意：_safe_int(qs.get("limit"...) 含子串 int(qs.get(...，需词边界
        assert not re.search(r'(?<![\w_])int\(qs\.get\("limit"', source)
        assert not re.search(r'(?<![\w_])int\(qs\.get\("depth"', source)

    def test_rest_safe_int_clamps(self):
        from mindforge.api.server import _safe_int

        assert _safe_int("-5", default=5) == 1
        assert _safe_int("abc", default=5) == 5
        assert _safe_int("99999999999999999999", default=5) == 10000

    def test_mcp_no_raw_limit_parse(self):
        import re

        from mindforge.mcp import server as mcp_server

        source = inspect.getsource(mcp_server)
        assert not re.search(r'(?<![\w_])int\(args\.get\("limit"', source)

    def test_judge_and_answerer_require_http(self):
        from mindforge.bench.answerers import build_answerer
        from mindforge.bench.judges import build_judge

        with pytest.raises(ValueError):
            build_judge("llm", api_key="k", judge_base_url="file:///etc/passwd")
        with pytest.raises(ValueError):
            build_answerer("llm", api_key="k", base_url="ftp://example.com")
        assert build_judge("llm", api_key="k")._url.startswith("https://")

    def test_embedding_endpoint_requires_http(self):
        assert embedding_http_url("http://localhost:11434") == \
            "http://localhost:11434"
        with pytest.raises(ValueError):
            embedding_http_url("file:///etc/passwd")
