# -*- coding: utf-8 -*-
"""v6.8.0 安全契约：导出文件权限收紧（0644 → 0600，POSIX 生效）。

钉死：
1. Agent 导出（JSON，可含审计日志）——0600；
2. Facade CSV 导出——0600；
3. Markdown 导出——0600；
4. Excel 导出（xlsx/csv 双分支）——0600；
5. CLI JSON 导出（含全部明文）——0600；
6. Obsidian vault 笔记——逐文件 0600。

Windows 下 chmod 仅映射只读位，断言仅在 POSIX 生效。
"""
import os
import sys
import tempfile

import pytest

_POSIX = sys.platform != "win32" and hasattr(os, "getuid")


def _mode(path) -> int:
    return os.stat(str(path)).st_mode & 0o777


@pytest.fixture()
def mf_plain():
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_perm_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    mf.add("export me: user prefers quiet hours",
           category="preferences", source_agent="alice")
    yield mf, tmp


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_agent_permissions_owner_only(mf_plain):
    mf, tmp = mf_plain
    out = os.path.join(tmp, "agent.json")
    result = mf.export_agent("alice", out, include_audit=True)
    assert result.get("total", 0) >= 1
    assert _mode(out) == 0o600, "Agent 导出（含审计日志）必须 owner-only"


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_csv_permissions_owner_only(mf_plain):
    mf, tmp = mf_plain
    out = os.path.join(tmp, "export.csv")
    n = mf.export_csv(out)
    assert n >= 1
    assert _mode(out) == 0o600, "CSV 导出含记忆明文，必须 owner-only"


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_markdown_permissions_owner_only(mf_plain):
    mf, tmp = mf_plain
    out = os.path.join(tmp, "export.md")
    path = mf.export_as_markdown(out)
    assert _mode(path) == 0o600, "Markdown 导出含记忆明文，必须 owner-only"


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_excel_permissions_owner_only(mf_plain):
    pytest.importorskip("openpyxl")
    mf, tmp = mf_plain
    out = os.path.join(tmp, "export.xlsx")
    mf.export_excel(out)
    assert _mode(out) == 0o600, "Excel 导出含记忆明文，必须 owner-only"


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_cli_export_json_permissions_owner_only(mf_plain, monkeypatch):
    """CLI export JSON 是独立的明文写出路径（不经 facade export_json）。

    CLI 的导出路径守卫以模块级 _ALLOWED_BASE_DIRS 为白名单，测试临时
    指向 fixture 目录（不改库语义，只放宽测试进程内白名单）。
    """
    from mindforge.cli import main as cli_main
    from mindforge.cli.main import cmd_export_json

    mf, tmp = mf_plain
    monkeypatch.setattr(
        cli_main, "_ALLOWED_BASE_DIRS",
        [type(cli_main._ALLOWED_BASE_DIRS[0])(tmp)],
    )
    out = os.path.join(tmp, "cli_export.json")
    args = type("A", (), {})()
    args.output = out
    args.pretty = False
    args.db_path = os.path.join(tmp, "m.db")
    args.key_file = None
    try:
        cmd_export_json(args)
        assert _mode(out) == 0o600, "CLI JSON 导出含全部明文，必须 owner-only"
    finally:
        mf.close()


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_obsidian_notes_owner_only(mf_plain):
    mf, tmp = mf_plain
    vault = os.path.join(tmp, "vault")
    result = mf.export_obsidian(vault)
    assert result.get("exported", 0) >= 1
    notes = []
    for root, _dirs, files in os.walk(vault):
        for name in files:
            notes.append(os.path.join(root, name))
    assert notes, "vault 中应存在导出的笔记"
    for note in notes:
        assert _mode(note) == 0o600, "Obsidian 笔记含记忆明文，必须 owner-only"


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_permissions_survive_reexport_overwrite(mf_plain):
    """覆盖重导出时权限保持 0600（write_text 不重置既有文件权限位，
    但从不存在到存在的每次新建都必须收紧）。"""
    mf, tmp = mf_plain
    out = os.path.join(tmp, "agent2.json")
    mf.export_agent("alice", out)
    assert _mode(out) == 0o600
    os.chmod(out, 0o644)  # 人为放宽
    mf.export_agent("alice", out)  # 覆盖重导出
    assert _mode(out) == 0o600, "覆盖重导出后必须重新收紧为 0600"
