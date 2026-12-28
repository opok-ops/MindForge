"""v7.0.1 PATCH 契约：cli/main.py 纯内部拆出 parser 构造，公开 CLI 签名与行为不变。"""
import argparse
import inspect
import subprocess
import sys

from mindforge.cli import main as cli_main
from mindforge.cli.parser import build_parser
from mindforge.core.version import __version__


class TestCliParserInternalSplit:
    def test_public_main_signature_and_dispatch_unchanged(self):
        assert str(inspect.signature(cli_main.main)) == "(argv=None)"
        assert callable(cli_main._main_dispatch)
        # 所有 cmd_* 命令函数仍定义在 mindforge.cli.main 模块内（公开导入路径不变）
        cmd_defs = [
            v for k, v in vars(cli_main).items()
            if k.startswith("cmd_") and callable(v)
        ]
        assert len(cmd_defs) > 200
        assert all(fn.__module__ == "mindforge.cli.main" for fn in cmd_defs)

    def test_build_parser_subcommands_and_kw_defaults(self):
        p = build_parser()
        assert isinstance(p, argparse.ArgumentParser)
        assert p.prog == "mindforge"
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        assert len(subs) == 1
        assert len(subs[0].choices) == 257
        args = p.parse_args(["add", "hello", "--json"])
        assert args.command == "add" and args.content == "hello"
        assert args.json_output is True and args.privacy == "INTERNAL"
        args2 = p.parse_args(["search", "hello"])
        assert args2.command == "search" and args2.json_output is False

    def test_main_module_reexports_build_parser_hook(self):
        assert cli_main._build_cli_parser is build_parser

    def test_cli_version_entrypoint_reports_truth(self):
        out = subprocess.run(
            [sys.executable, "-m", "mindforge.cli.main", "--version"],
            capture_output=True, text=True, timeout=30, check=True,
        )
        assert __version__ in out.stdout
