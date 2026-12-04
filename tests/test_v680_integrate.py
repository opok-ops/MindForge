# -*- coding: utf-8 -*-
"""v6.8.0 契约：MindForge integrate 集成片段生成器。

钉死：
1. 每个 target 输出非空片段且包含正确的模块名 / 命令名；
2. 片段引用的适配器类名与真实代码一致（防文档漂移）；
3. db_path 经 JSON 转义（含引号/反斜杠路径不破坏片段结构）；
4. --db-path 透传进片段；
5. 非法 target 被 argparse choices 拒绝（退出码非 0）。
"""
import sys

import pytest

from mindforge.cli.main import cmd_integrate


class _Args:
    def __init__(self, target="python", db_path=""):
        self.target = target
        self.db_path = db_path


@pytest.mark.parametrize("target", [
    "python", "mcp", "langchain", "crewai", "rest", "cli", "langgraph",
])
def test_integrate_all_targets_produce_snippets(target, capsys):
    assert cmd_integrate(_Args(target=target)) == 0
    out = capsys.readouterr().out
    assert out.strip(), "片段不应为空"


def test_integrate_python_snippet_real_api(capsys):
    assert cmd_integrate(_Args(target="python")) == 0
    out = capsys.readouterr().out
    assert "from mindforge import MindForge" in out
    assert 'db_path="./data/memory.db"' in out
    assert 'm.search("coding preferences")' in out


def test_integrate_mcp_snippet_entry_point(capsys):
    """入口名与 pyproject [project.scripts] 真值一致。"""
    if sys.version_info < (3, 11):
        pytest.skip("tomllib 进入标准库是 3.11；3.10 跳过 pyproject 解析比对")
    import tomllib

    with open("pyproject.toml", "rb") as f:
        scripts = tomllib.load(f)["project"]["scripts"]
    assert cmd_integrate(_Args(target="mcp")) == 0
    out = capsys.readouterr().out
    assert "MindForge-mcp" in out
    assert scripts["MindForge-mcp"] == "mindforge.mcp.server:main"
    assert '"mcpServers"' in out


def test_integrate_adapter_class_names_exist(capsys):
    """片段里的适配器类必须是可导入的真实类（防文档漂移）。"""
    import importlib

    checks = {
        "langchain": ("mindforge.adapters.langgraph_store", "MindForgeStore"),
        "crewai": ("mindforge.adapters.crewai_memory", "CrewAIMemory"),
    }
    for target, (mod, cls) in checks.items():
        assert cmd_integrate(_Args(target=target)) == 0
        out = capsys.readouterr().out
        assert ("from %s import %s" % (mod, cls)) in out
        module = importlib.import_module(mod)
        assert hasattr(module, cls)


def test_integrate_db_path_escaping(capsys):
    """含引号/反斜杠的路径经 JSON 转义后仍是合法 JSON 字符串字面量。"""
    import json as _json

    weird = r'weird"path\with\quotes'
    assert cmd_integrate(_Args(target="python", db_path=weird)) == 0
    out = capsys.readouterr().out
    # JSON 转义形态出现在片段里
    assert _json.dumps(weird) in out
    # 原始未转义形态不会破坏字符串字面量
    assert 'db_path="%s"' % weird not in out


def test_integrate_mentions_dashboard_for_rest_and_cli(capsys):
    assert cmd_integrate(_Args(target="rest")) == 0
    rest_out = capsys.readouterr().out
    assert "/dashboard" in rest_out
    assert cmd_integrate(_Args(target="cli")) == 0
    cli_out = capsys.readouterr().out
    assert "dashboard" in cli_out


def test_integrate_invalid_target_rejected():
    """argparse choices 是第一道校验（main 层解析拒绝，退出码 2）。"""
    import io
    import contextlib

    from mindforge.cli.main import main

    parser_error = io.StringIO()
    with contextlib.redirect_stderr(parser_error):
        with pytest.raises(SystemExit) as exc:
            main(["integrate", "--target", "not-a-target"])
    assert exc.value.code == 2
    assert "invalid choice" in parser_error.getvalue()
