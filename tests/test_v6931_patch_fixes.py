# -*- coding: utf-8 -*-
"""v6.9.31 审计补丁回归测试。

覆盖：
1. CLI 枚举参数大小写归一：add --importance high / --privacy strict /
   --layer SHORT_TERM 正常解析并落库（修复前 --importance high 报 invalid choice）；
2. update / agent-pin 枚举大小写兼容；
3. serve（Web UI 模式）静态目录缺失时 fail-closed 退出并提示改用 dashboard
   （修复前静默启动一个全路径 404 的服务器）；
4. 加密库密码缺失报错包含数据库/密钥文件路径与共享 .key 误识别提示（F3）。
"""
import json
import types

import pytest

from mindforge.cli import main as cli_main


def _run(argv):
    """执行 CLI main()，成功返回 rc，SystemExit 时返回其 code。"""
    try:
        rc = cli_main.main(list(argv))
        return rc if rc is not None else 0
    except SystemExit as e:
        return e.code or 0


# ---------------------------------------------------------------- 1. 枚举大小写


def test_add_enum_case_normalized(tmp_path, capsys):
    db = str(tmp_path / "case.db")
    rc = _run(["--db-path", db, "add", "大小写归一测试记忆", "--importance", "high",
               "--privacy", "strict", "--layer", "SHORT_TERM", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["importance"] == "HIGH"
    assert data["layer"] == "short_term"
    assert data["id"]


def test_update_enum_case_normalized(tmp_path, capsys):
    db = str(tmp_path / "case2.db")
    rc = _run(["--db-path", db, "add", "旧事实", "--json"])
    assert rc == 0
    mem_id = json.loads(capsys.readouterr().out)["id"]

    rc = _run(["--db-path", db, "update", mem_id, "--content", "新事实",
               "--importance", "critical", "--privacy", "private",
               "--layer", "LONG_TERM"])
    assert rc == 0


def test_agent_pin_importance_lowercase(tmp_path, capsys):
    db = str(tmp_path / "pin.db")
    rc = _run(["--db-path", db, "add", "待钉住记忆", "--json"])
    assert rc == 0
    mem_id = json.loads(capsys.readouterr().out)["id"]

    rc = _run(["--db-path", db, "agent-pin", mem_id, "--importance", "high"])
    assert rc == 0


# ---------------------------------------------------------------- 2. serve fail-closed


def test_serve_webui_missing_dir_fails_closed(tmp_path, monkeypatch, capsys):
    """mindforge/website 与 cwd/website 均不存在时，serve 报错退出且不监听端口。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MINDFORGE_ALLOW_NOAUTH", "1")
    monkeypatch.delenv("MINDFORGE_API_KEY", raising=False)

    args = types.SimpleNamespace(
        api=False, host="127.0.0.1", port=8991,
        db_path=str(tmp_path / "nope.db"), ssl_cert=None, ssl_key=None,
    )
    rc = cli_main.cmd_serve(args)
    assert rc == 1
    out = capsys.readouterr().out
    assert "dashboard" in out


# ---------------------------------------------------------------- 3. 密钥误识别提示


def test_password_error_mentions_keyfile_paths(tmp_path, monkeypatch, capsys):
    """明文库 + 同目录 .key → 报错需包含路径与 --key-file 提示。"""
    db = tmp_path / "plain.db"
    rc = _run(["--db-path", str(db), "add", "明文库记忆", "--json"])
    assert rc == 0
    capsys.readouterr()
    # 手工放置共享密钥文件（模拟同目录其他库初始化加密）
    (tmp_path / ".key").write_text("fake-key-material", encoding="utf-8")

    monkeypatch.delenv("MINDFORGE_PASSWORD", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        cli_main.main(["--db-path", str(db), "stats"])
    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert str(db) in err
    assert ".key" in err
    assert "--key-file" in err
