"""v6.9.29 Rex 线 CLI / REST API / Webhook 运维加固测试。

覆盖：
- cmd_db_backup 单次轮转与 --keep / MINDFORGE_BACKUP_KEEP / 默认不静默删除语义
- key-recovery create --force / --yes 防误覆盖、自定义 RK 安全提示、env 读取即清除
- _key_recovery_redact 忽略 <6 字符短秘密、help 文案如实描述 shell history
- cmd_export 死分支清理后任何写文件分支均走 _safe_export_path
- BoundedThreadingHTTPServer backlog/request_timeout、setup 超时、413 drain 恢复超时、
  body 读取超时返回 408 且不二次发包、慢连接断开后服务保持健康
- /api/audit 只读可见性过滤（不调 mf.get、不解密、不改 access_count）与 since NaN/inf、_safe_float
- webhook urllib 降级路径 4xx 不重试、5xx 重试，requests 路径不受影响
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import socket
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from mindforge.cli import main as cli_main
from mindforge.api import server as api_server
from mindforge.modules import event_bus as eb_mod


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in (
        "MINDFORGE_PASSWORD", "MINDFORGE_OLD_PASSWORD", "MINDFORGE_NEW_PASSWORD",
        "MINDFORGE_RECOVERY_KEY", "MINDFORGE_BACKUP_KEEP", "MINDFORGE_HTTP_READ_TIMEOUT",
        "MINDFORGE_API_KEY", "MINDFORGE_AGENT_ID", "MINDFORGE_TRUST_AGENT_HEADER",
        "MINDFORGE_READ_ONLY",
    ):
        monkeypatch.delenv(key, raising=False)


def _no_tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)


# ---------------------------------------------------------------------------
# 1. cmd_db_backup：单次轮转与 --keep 契约
# ---------------------------------------------------------------------------

def _main_rc(argv) -> int:
    try:
        rc = cli_main.main(argv)
        return int(rc or 0)
    except SystemExit as e:
        return int(e.code or 0)


def _allow_tmp_validate_path(p, allowed_exts=None, **kwargs):
    sp = Path(p)
    if allowed_exts and sp.suffix.lower() not in {e.lower() for e in allowed_exts}:
        raise ValueError(f"不允许的文件扩展名: {sp.suffix}")
    return sp


def _seed_db_files(bdir: Path, count: int, base_ts: float) -> list[Path]:
    bdir.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        p = bdir / f"memory_backup_20260101_{i:06d}.db"
        p.write_bytes(b"seed-backup")
        os.utime(str(p), (base_ts + i * 60, base_ts + i * 60))
        out.append(p)
    return out


class TestDbBackupSingleRotation:
    def test_keep_20_keep_1_and_default_no_silent_prune(self, tmp_path, monkeypatch):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "m.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        mf.add("备份轮转测试记忆")
        mf.close()

        bdir = tmp_path / "db_backups"
        seeded = _seed_db_files(bdir, 14, base_ts=1_700_000_000.0)

        # 包装外层轮转函数计数，确认每次 db-backup 只调一次轮转
        from mindforge.core import backup_retention as br
        real_rotate = br.rotate_backups
        rotate_calls = []

        def counting_rotate(*args, **kwargs):
            rotate_calls.append((args, kwargs))
            return real_rotate(*args, **kwargs)

        monkeypatch.setattr(br, "rotate_backups", counting_rotate)
        monkeypatch.setattr(cli_main, "_validate_path", _allow_tmp_validate_path)
        monkeypatch.chdir(tmp_path)

        # --keep 20：14 份预置 + 1 份新备份 = 15 份（<20），一份都不应被内层 auto_rotate 砍到 10
        rc = _main_rc(["--db-path", str(db), "db-backup", "--dir", str(bdir), "--keep", "20"])
        assert rc == 0
        assert len(rotate_calls) == 1, "每次 db-backup 只应执行一次外层轮转"
        assert all(p.exists() for p in seeded), "--keep 20 不得被内层默认轮转 10 预删"
        assert len(list(bdir.glob("memory_backup_*.db"))) == 15

        # --keep 1：只保留 1 份
        rc_one = _main_rc(["--db-path", str(db), "db-backup", "--dir", str(bdir), "--keep", "1"])
        assert rc_one == 0
        assert len(rotate_calls) == 2
        assert len(list(bdir.glob("memory_backup_*.db"))) == 1

        # 默认（无 --keep 且无 env）：再补 5 份旧备份，默认不轮转绝不静默删除
        extra_old = []
        for j in range(5):
            p = bdir / f"memory_backup_20250101_00000{j}.db"
            p.write_bytes(b"extra-old")
            os.utime(str(p), (1_650_000_000.0 + j, 1_650_000_000.0 + j))
            extra_old.append(p)
        before = set(bdir.glob("memory_backup_*.db"))
        assert len(before) >= 6 and all(p.exists() for p in extra_old)
        rc_def = _main_rc(["--db-path", str(db), "db-backup", "--dir", str(bdir)])
        assert rc_def == 0
        after = set(bdir.glob("memory_backup_*.db"))
        assert before.issubset(after), "未传 --keep 且未设 env 时 db-backup 默认不得静默删旧备份"
        assert len(rotate_calls) == 2, "未触发轮转时内部应直接返回不调 rotate_backups"

        # MINDFORGE_BACKUP_KEEP=3：环境变量保留 3 份
        monkeypatch.setenv("MINDFORGE_BACKUP_KEEP", "3")
        rc_env = _main_rc(["--db-path", str(db), "db-backup", "--dir", str(bdir)])
        assert rc_env == 0
        assert len(list(bdir.glob("memory_backup_*.db"))) == 3

    def test_cmd_db_backup_passes_auto_rotate_false_once(self, tmp_path, monkeypatch):
        calls = []

        class FakeCM:
            def create_backup(self, backup_dir, auto_rotate=True, keep_count=10):
                calls.append({"backup_dir": backup_dir, "auto_rotate": auto_rotate})
                bdir = Path(backup_dir)
                bdir.mkdir(parents=True, exist_ok=True)
                f = bdir / "memory_backup_20990101_000000.db"
                f.write_bytes(b"new")
                return {
                    "success": True, "path": str(f), "filename": f.name,
                    "size_mb": 0.01, "timestamp": "20990101_000000",
                }

            def close(self):
                pass

        monkeypatch.setattr(cli_main, "_get_memory", lambda args: FakeCM())
        monkeypatch.setattr(cli_main, "_validate_path", _allow_tmp_validate_path)
        ns = argparse.Namespace(
            db_path=str(tmp_path / "x.db"), key_file=None, dir=str(tmp_path / "bk"), keep=20)
        rc = cli_main.cmd_db_backup(ns)
        assert rc == 0
        assert calls == [{"backup_dir": str(tmp_path / "bk"), "auto_rotate": False}]

    def test_facade_cm_without_auto_rotate_kwarg_uses_storage_once(self, tmp_path, monkeypatch):
        """门面 create_backup(backup_dir) 不支持 auto_rotate 时走底层 storage，且只备份一次。"""
        storage_calls = []
        facade_calls = []

        class FakeStorage:
            def create_backup(self, backup_dir="./data/backups", auto_rotate=True, keep_count=10):
                storage_calls.append(auto_rotate)
                bdir = Path(backup_dir)
                bdir.mkdir(parents=True, exist_ok=True)
                f = bdir / "memory_backup_20990101_000001.db"
                f.write_bytes(b"db")
                return {
                    "success": True, "path": str(f), "filename": f.name,
                    "size_mb": 0.01, "timestamp": "t",
                }

        class FacadeLike:
            def __init__(self):
                self.storage = FakeStorage()

            def create_backup(self, backup_dir="./data/backups"):
                facade_calls.append(backup_dir)
                return {"success": True}

            def close(self):
                pass

        monkeypatch.setattr(cli_main, "_get_memory", lambda args: FacadeLike())
        monkeypatch.setattr(cli_main, "_validate_path", _allow_tmp_validate_path)
        ns = argparse.Namespace(db_path=None, key_file=None, dir=str(tmp_path / "bk2"), keep=5)
        assert cli_main.cmd_db_backup(ns) == 0
        assert facade_calls == []
        assert storage_calls == [False]


# ---------------------------------------------------------------------------
# 2-5. key-recovery：防误覆盖、env 即读即清、redact 短秘密、help 文案
# ---------------------------------------------------------------------------

_CUR_PWD = "CurPass-99221133"


def _extract_rk(stdout: str) -> str:
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith("MFREC1-"):
            return s
    raise AssertionError(f"stdout 未找到恢复密钥: {stdout!r}")


class TestKeyRecoveryHardening:
    def test_create_refuses_overwrite_without_force_and_force_rotates_rk(
            self, tmp_path, monkeypatch, capsys):
        from mindforge.core import encryption as enc
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "enc.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        mf.close()

        kf = tmp_path / ".key"
        enc.init_engine(_CUR_PWD, key_file=str(kf))
        _no_tty(monkeypatch)
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        escrow = Path(f"{kf}.recovery.json")

        # 首次 create 成功
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        assert cli_main.cmd_key_recovery(argparse.Namespace(
            action="create", db_path=str(db), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=None, yes=False, force=False)) == 0
        out1 = capsys.readouterr().out
        rk1 = _extract_rk(out1)
        dek1 = enc.recover_key_from_escrow(str(escrow), rk1)
        bytes1 = escrow.read_bytes()

        # 第二次无 --force/--yes：拒绝、rc 非 0、原文件字节不变、旧 RK 仍可用
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        rc_refuse = cli_main.cmd_key_recovery(argparse.Namespace(
            action="create", db_path=str(db), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=None, yes=False, force=False))
        cap_refuse = capsys.readouterr()
        assert rc_refuse != 0
        assert f"托管文件已存在：{escrow}" in cap_refuse.err
        assert "加 --force" in cap_refuse.err
        assert rk1 not in (cap_refuse.out + cap_refuse.err)
        assert escrow.read_bytes() == bytes1
        assert enc.recover_key_from_escrow(str(escrow), rk1) == dek1

        # 有 --force：覆盖成功，生成新 RK，旧 RK 立即失效，新 RK 可恢复同一 DEK
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        rc_force = cli_main.cmd_key_recovery(argparse.Namespace(
            action="create", db_path=str(db), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=None, yes=False, force=True))
        out_force = capsys.readouterr().out
        assert rc_force == 0
        rk2 = _extract_rk(out_force)
        assert rk2 != rk1
        assert escrow.read_bytes() != bytes1
        assert enc.recover_key_from_escrow(str(escrow), rk2) == dek1
        with pytest.raises(enc.SecurityError):
            enc.recover_key_from_escrow(str(escrow), rk1)

    def test_create_yes_also_allows_overwrite_and_old_ns_without_force(self, tmp_path, monkeypatch, capsys):
        from mindforge.core import encryption as enc

        kf = tmp_path / ".key"
        enc.init_engine(_CUR_PWD, key_file=str(kf))
        escrow = Path(f"{kf}.recovery.json")
        escrow.write_bytes(b'{"old": true}')
        _no_tty(monkeypatch)
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        monkeypatch.setattr(enc, "create_key_escrow", lambda **kw: "MFREC1-FAKE-NEW-RK-123456", raising=False)

        # Namespace 完全不含 force 字段（模拟旧测试 _ns）：无 --yes 拒绝，有 --yes 放行
        base = dict(action="create", db_path=str(tmp_path / "a.db"), key_file=str(kf),
                    escrow_path=None, password=None, recovery_key=None, yes=False)
        assert cli_main.cmd_key_recovery(argparse.Namespace(**base)) == 1
        assert escrow.read_bytes() == b'{"old": true}'
        capsys.readouterr()
        base["yes"] = True
        assert cli_main.cmd_key_recovery(argparse.Namespace(**base)) == 0

    def test_custom_recovery_key_warns_on_stderr_without_echoing_key(self, tmp_path, monkeypatch, capsys):
        from mindforge.core import encryption as enc

        kf = tmp_path / ".key"
        enc.init_engine(_CUR_PWD, key_file=str(kf))
        _no_tty(monkeypatch)
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        custom_rk = "MFREC1-CUSTOM-HIGH-ENTROPY-abc123XYZ789"
        monkeypatch.setattr(enc, "create_key_escrow", lambda **kw: kw["recovery_key"] or "X" * 20,
                            raising=False)
        rc = cli_main.cmd_key_recovery(argparse.Namespace(
            action="create", db_path=str(tmp_path / "a.db"), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=custom_rk, yes=False, force=False))
        cap = capsys.readouterr()
        assert rc == 0
        assert "高熵随机串" in cap.err and "shell history" in cap.err
        assert custom_rk not in cap.err

    def test_secret_env_popped_immediately_before_downstream_calls(self, tmp_path, monkeypatch, capsys):
        from mindforge.core import encryption as enc

        kf = tmp_path / ".key"
        enc.init_engine(_CUR_PWD, key_file=str(kf))
        _no_tty(monkeypatch)

        seen_in_create = {}

        def fake_create(**kw):
            seen_in_create["pwd_env"] = os.environ.get("MINDFORGE_PASSWORD")
            seen_in_create["old_pwd_env"] = os.environ.get("MINDFORGE_OLD_PASSWORD")
            return "MFREC1-ENV-CHECK-RK-1234567890"

        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)
        monkeypatch.setenv("MINDFORGE_OLD_PASSWORD", "OldPass-55667788")
        monkeypatch.setattr(enc, "create_key_escrow", fake_create, raising=False)
        assert cli_main.cmd_key_recovery(argparse.Namespace(
            action="create", db_path=str(tmp_path / "a.db"), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=None, yes=False, force=False)) == 0
        assert seen_in_create == {"pwd_env": None, "old_pwd_env": None}
        assert "MINDFORGE_PASSWORD" not in os.environ
        assert "MINDFORGE_OLD_PASSWORD" not in os.environ
        capsys.readouterr()

        # reset-password：三个秘密变量在底层 API 被调用时均已从 os.environ 移除
        rk = "MFREC1-REAL-RK-FOR-ENV-CHECK-123456"
        new_pw = "NewSecret-Pass-445566"
        seen_in_reset = {}

        def fake_reset(**kw):
            for name in ("MINDFORGE_RECOVERY_KEY", "MINDFORGE_NEW_PASSWORD", "MINDFORGE_PASSWORD"):
                seen_in_reset[name] = os.environ.get(name)
            return {"success": True, "rekeyed_count": 0, "key_file": kf, "escrow_path": "e"}

        monkeypatch.setenv("MINDFORGE_RECOVERY_KEY", rk)
        monkeypatch.setenv("MINDFORGE_NEW_PASSWORD", new_pw)
        monkeypatch.setenv("MINDFORGE_PASSWORD", "Stale-Old-Pass-112233")
        monkeypatch.setattr(enc, "reset_password_with_recovery_key", fake_reset, raising=False)
        rc_reset = cli_main.cmd_key_recovery(argparse.Namespace(
            action="reset-password", db_path=str(tmp_path / "a.db"), key_file=str(kf), escrow_path=None,
            password=None, recovery_key=None, yes=True, force=False))
        assert rc_reset == 0
        assert all(v is None for v in seen_in_reset.values()), seen_in_reset
        combined = capsys.readouterr().out + capsys.readouterr().err
        assert rk not in combined and new_pw not in combined

    def test_redact_skips_short_secrets(self):
        text = "password=a and code=ab and long=abcdef end a"
        out = cli_main._key_recovery_redact(text, "a", "ab", "abcdef", None, "")
        assert out == "password=a and code=ab and long=*** end a"
        # 单字符口令出现在异常文本中也不应把所有字母 a 全部替换为 ***
        assert cli_main._key_recovery_redact("bad value a in arg", "a") == "bad value a in arg"

    def test_key_recovery_help_is_honest_about_shell_history(self, capsys):
        with pytest.raises(SystemExit) as ei:
            cli_main.main(["key-recovery", "--help"])
        assert ei.value.code == 0
        out = capsys.readouterr().out
        assert "read -s" in out
        assert "shell history" in out
        assert "getpass" in out or "TTY" in out
        assert "--force" in out
        assert "MINDFORGE_RECOVERY_KEY" in out and "reset-password" in out
        assert "避免留在 shell history" not in out


# ---------------------------------------------------------------------------
# 6. cmd_export：死分支清理后所有写文件分支都经 _safe_export_path
# ---------------------------------------------------------------------------

class TestExportPathSafety:
    def test_json_csv_still_work_and_unknown_format_rejected(self, tmp_path, monkeypatch, capsys):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "exp.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        mf.add("导出路径测试内容 coffee")
        mf.close()
        monkeypatch.setattr(cli_main, "_validate_path", _allow_tmp_validate_path)

        jout = tmp_path / "out.json"
        cout = tmp_path / "out.csv"
        rc_j = cli_main.cmd_export(argparse.Namespace(
            db_path=str(db), key_file=None, layer=None, format="json", output=str(jout),
            category=None, include_private=False))
        rc_c = cli_main.cmd_export(argparse.Namespace(
            db_path=str(db), key_file=None, layer=None, format="csv", output=str(cout),
            category=None, include_private=False))
        assert rc_j == 0 and jout.exists()
        assert rc_c == 0 and cout.exists()

        # 未知格式走死分支位置的新显式拒绝：返回 1 且不写任何文件
        bad_out = tmp_path / "evil.bin"
        rc_bad = cli_main.cmd_export(argparse.Namespace(
            db_path=str(db), key_file=None, layer=None, format="exe", output=str(bad_out),
            category=None, include_private=False))
        capsys.readouterr()
        assert rc_bad == 1 and not bad_out.exists()

        # json 但扩展名不合法：被 _safe_export_path 拦截返回 1
        rc_ext = cli_main.cmd_export(argparse.Namespace(
            db_path=str(db), key_file=None, layer=None, format="json",
            output=str(tmp_path / "out.txt"), category=None, include_private=False))
        capsys.readouterr()
        assert rc_ext == 1 and not (tmp_path / "out.txt").exists()


# ---------------------------------------------------------------------------
# 7. REST 慢连接：backlog / request_timeout / setup / drain / 408 / 慢连接实测
# ---------------------------------------------------------------------------

class TestHTTPTimeoutsAndBacklog:
    @pytest.mark.parametrize("raw,expected", [
        ("0.5", 0.5), ("2", 2.0), ("", 15.0), ("0", 15.0), ("-3", 15.0),
        ("abc", 15.0), ("nan", 15.0), ("inf", 15.0), ("-inf", 15.0),
    ])
    def test_request_timeout_env_resolution(self, monkeypatch, raw, expected):
        monkeypatch.setenv("MINDFORGE_HTTP_READ_TIMEOUT", raw)
        srv = api_server.BoundedThreadingHTTPServer(("127.0.0.1", 0), api_server.MindForgeAPIHandler)
        try:
            assert api_server.BoundedThreadingHTTPServer.request_queue_size == 128
            assert srv.request_queue_size == 128
            assert srv.request_timeout == pytest.approx(expected)
        finally:
            srv.server_close()

    def test_handler_setup_sets_socket_timeout_with_fake_server_fallback(self):
        class FakeConn:
            def __init__(self):
                self.timeouts = []

            def settimeout(self, t):
                self.timeouts.append(t)

            def gettimeout(self):
                return self.timeouts[-1] if self.timeouts else None

            def makefile(self, mode, bufsize=-1):
                return io.BytesIO()

            def sendall(self, data):
                pass

            def close(self):
                pass

        h = object.__new__(api_server.MindForgeAPIHandler)
        h.request = FakeConn()
        h.connection = h.request
        h.server = types.SimpleNamespace()  # 假 server 无 request_timeout → 回退 15.0
        h.rbufsize = -1
        h.wbufsize = 0
        h.setup()
        assert h.connection.gettimeout() == pytest.approx(15.0)

        h2 = object.__new__(api_server.MindForgeAPIHandler)
        h2.request = FakeConn()
        h2.connection = h2.request
        h2.server = types.SimpleNamespace(request_timeout=2.5)
        h2.rbufsize = -1
        h2.wbufsize = 0
        h2.setup()
        assert h2.connection.gettimeout() == pytest.approx(2.5)

    def test_413_drain_restores_previous_timeout_not_none(self, monkeypatch):
        monkeypatch.setattr(api_server, "MAX_BODY_SIZE", 1024)

        class FakeConn:
            def __init__(self, initial):
                self.cur = initial
                self.history = [initial]

            def settimeout(self, t):
                self.cur = t
                self.history.append(t)

            def gettimeout(self):
                return self.cur

        class TimeoutRFile:
            def read(self, n):
                raise socket.timeout("timed out during drain")

        h = object.__new__(api_server.MindForgeAPIHandler)
        h.connection = FakeConn(3.25)
        h.rfile = TimeoutRFile()
        h.server = types.SimpleNamespace(request_timeout=3.25)
        h.headers = {"Content-Length": str(1024 * 20)}
        sent = []
        h._send_json = lambda data, status=200: sent.append((status, data))

        ret = h._read_body()
        assert ret is h._BODY_RESPONSE_SENT
        assert sent and sent[0][0] == 413
        assert h.connection.history[-1] == pytest.approx(3.25), "413 drain 后必须恢复 drain 前超时而非 None"
        assert None not in h.connection.history[1:]

        # 原连接无超时记录时回退 server.request_timeout（绝不为 None）
        h2 = object.__new__(api_server.MindForgeAPIHandler)
        h2.connection = FakeConn(None)
        h2.rfile = TimeoutRFile()
        h2.server = types.SimpleNamespace(request_timeout=4.5)
        h2.headers = {"Content-Length": str(1024 * 20)}
        h2._send_json = lambda data, status=200: None
        h2._read_body()
        assert h2.connection.history[-1] == pytest.approx(4.5)

    def test_read_body_timeout_sends_single_408_and_closes(self, monkeypatch):
        class TimeoutRFile:
            def read(self, n):
                raise socket.timeout("slow body")

        h = object.__new__(api_server.MindForgeAPIHandler)
        h.connection = types.SimpleNamespace()
        h.rfile = TimeoutRFile()
        h.server = types.SimpleNamespace(request_timeout=1.0)
        h.headers = {"Content-Length": "5000"}
        h.close_connection = False
        sent = []
        h._send_json = lambda data, status=200: sent.append((status, data))

        ret = h._read_body()
        assert ret is h._BODY_RESPONSE_SENT
        assert sent == [(408, {"error": "Request body read timed out"})]
        assert h.close_connection is True

    def test_real_slow_body_socket_gets_408_and_server_stays_healthy(self, tmp_path, monkeypatch):
        from mindforge.core.mindforge import MindForge

        monkeypatch.setenv("MINDFORGE_API_KEY", "test-api-key-slow-body")
        monkeypatch.setenv("MINDFORGE_HTTP_READ_TIMEOUT", "0.4")
        mf = MindForge(db_path=str(tmp_path / "http.db"), encrypted=False)

        prev_mf = api_server.MindForgeAPIHandler.mindforge
        api_server.MindForgeAPIHandler.mindforge = mf
        srv = api_server.BoundedThreadingHTTPServer(("127.0.0.1", 0), api_server.MindForgeAPIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1) 慢 body：声明 10000 字节只发 5 字节 → 连接超时内收到 408
            with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
                sock.settimeout(3.0)
                req = (
                    f"POST /api/memories HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    f"Authorization: Bearer test-api-key-slow-body\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: 10000\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii") + b'{"x":'
                sock.sendall(req)
                chunks = []
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        break
                    if not data:
                        break
                    chunks.append(data)
                raw_resp = b"".join(chunks)
                assert b"408" in raw_resp.split(b"\r\n", 1)[0], raw_resp[:200]

            # 2) 慢 header：发半个请求头后挂起 → 超时关闭连接（不挂死槽位）
            with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock2:
                sock2.settimeout(3.0)
                sock2.sendall(b"GET /api/audit HTTP/1.1\r\nHost: 127.0.0.1\r\n")
                t0 = time.monotonic()
                leftover = sock2.recv(1024)
                assert leftover == b"" or leftover.startswith(b"HTTP/1.1 4")
                assert time.monotonic() - t0 < 2.5

            # 3) 服务保持健康：正常认证 GET /api/audit 返回 200 合法 JSON
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/audit?limit=5",
                headers={"Authorization": "Bearer test-api-key-slow-body"},
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                assert resp.status == 200
                assert "entries" in json.loads(resp.read().decode("utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()
            api_server.MindForgeAPIHandler.mindforge = prev_mf
            mf.close()


# ---------------------------------------------------------------------------
# 8. /api/audit 无副作用可见性过滤 + since/_safe_float 非有限值
# ---------------------------------------------------------------------------

class TestAuditReadOnlyFilterAndFiniteParams:
    def test_safe_float_non_finite_falls_back_to_default(self):
        assert api_server._safe_float("nan", default=0.42) == pytest.approx(0.42)
        assert api_server._safe_float("inf", default=0.42) == pytest.approx(0.42)
        assert api_server._safe_float("-inf", default=0.42) == pytest.approx(0.42)
        assert api_server._safe_float("0.7") == pytest.approx(0.7)
        assert api_server._safe_float("9.9", min_val=0.0, max_val=1.0) == pytest.approx(1.0)
        assert api_server._safe_float("bad", default=0.25) == pytest.approx(0.25)

    def test_audit_endpoint_never_calls_get_or_decrypt_or_mutates_counts(
            self, tmp_path, monkeypatch):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import PrivacyLevel

        api_key = "audit-secret-api-key-998877"
        monkeypatch.setenv("MINDFORGE_API_KEY", api_key)
        monkeypatch.setenv("MINDFORGE_TRUST_AGENT_HEADER", "1")

        mf = MindForge(db_path=str(tmp_path / "aud.db"), encrypted=False)
        alice_pub = mf.add("alice public note", privacy=PrivacyLevel.PUBLIC, source_agent="alice")
        alice_int = mf.add("alice internal note", privacy=PrivacyLevel.INTERNAL, source_agent="alice")
        bob_priv = mf.add("bob private note", privacy=PrivacyLevel.PRIVATE, source_agent="bob")
        expired = mf.add("expired note", privacy=PrivacyLevel.PUBLIC, source_agent="alice",
                         expires_at=time.time() - 60)

        # 直接写审计行，不经过 mf.get 以免预先污染 access_count
        st = mf.storage
        for idx, mid in enumerate([alice_pub.id, alice_int.id, bob_priv.id, expired.id, "missing-mem-id"]):
            st._add_audit("read", mid, "alice", "", "public", details={"seq": idx})

        conn = st._get_conn()
        before_rows = conn.execute(
            "SELECT id, access_count, last_accessed_at FROM memories ORDER BY id").fetchall()
        before_counts = [tuple(r) for r in before_rows]
        trash_before = [tuple(r) for r in conn.execute(
            "SELECT id, category FROM memories WHERE id = ?", (expired.id,)).fetchall()]

        prev_mf = api_server.MindForgeAPIHandler.mindforge
        api_server.MindForgeAPIHandler.mindforge = mf
        srv = api_server.BoundedThreadingHTTPServer(("127.0.0.1", 0), api_server.MindForgeAPIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        orig_get = mf.get
        orig_decrypt = st.decrypt_content
        orig_export = mf.export_audit
        seen_since = []

        def forbidden_get(*a, **kw):
            raise AssertionError("/api/audit 不得调用 mf.get")

        def forbidden_decrypt(*a, **kw):
            raise AssertionError("/api/audit 不得解密正文")

        def spy_export(*a, **kw):
            seen_since.append(kw.get("since", a[1] if len(a) > 1 else 0.0))
            return orig_export(*a, **kw)

        monkeypatch.setattr(mf, "get", forbidden_get)
        monkeypatch.setattr(st, "decrypt_content", forbidden_decrypt)
        monkeypatch.setattr(mf, "export_audit", spy_export)

        try:
            for raw_q, expected_since in (
                ("since=nan", 0.0), ("since=inf", 0.0), ("since=-inf", 0.0), ("since=-5", 0.0),
                ("since=abc", 0.0), ("since=123.5", 123.5),
            ):
                url = f"http://127.0.0.1:{port}/api/audit?limit=100&{raw_q}"
                req = urllib.request.Request(url, headers={
                    "Authorization": f"Bearer {api_key}", "X-Agent-Id": "alice"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    assert resp.status == 200
                    body = json.loads(resp.read().decode("utf-8"))
                assert body["count"] == len(body["entries"])
                assert seen_since and seen_since[-1] == pytest.approx(expected_since)
                if raw_q == "since=123.5":
                    assert body["entries"] == [] or all(
                        e["timestamp"] >= 123.5 for e in body["entries"])
                seen_since.clear()

                # 单独验证无 since 时过滤结果
            url_plain = f"http://127.0.0.1:{port}/api/audit?limit=100"
            req_plain = urllib.request.Request(url_plain, headers={
                "Authorization": f"Bearer {api_key}", "X-Agent-Id": "alice"})
            with urllib.request.urlopen(req_plain, timeout=10) as resp:
                body_plain = json.loads(resp.read().decode("utf-8"))

            returned_mids = {e["memory_id"] for e in body_plain["entries"]}
            assert alice_pub.id in returned_mids and alice_int.id in returned_mids
            assert bob_priv.id not in returned_mids, "他人 PRIVATE 记忆不得在审计可见性过滤中泄露"
            assert expired.id not in returned_mids, "已过期记忆应不可见"
            assert "missing-mem-id" not in returned_mids
            # 顺序保持 export_audit 原始倒序
            ts_list = [e["timestamp"] for e in body_plain["entries"]]
            assert ts_list == sorted(ts_list, reverse=True)

            after_rows = conn.execute(
                "SELECT id, access_count, last_accessed_at FROM memories ORDER BY id").fetchall()
            after_counts = [tuple(r) for r in after_rows]
            assert after_counts == before_counts, "查询 /api/audit 前后 access_count/last_accessed_at 必须完全不变"
            trash_after = [tuple(r) for r in conn.execute(
                "SELECT id, category FROM memories WHERE id = ?", (expired.id,)).fetchall()]
            assert trash_after == trash_before, "只读过滤不得把过期条目移入 trash 或产生写副作用"

            # 恢复 mf.get 后验证可见性语义与 mf.get 判定一致（对非过期条目）
            monkeypatch.setattr(mf, "get", orig_get)
            monkeypatch.setattr(st, "decrypt_content", orig_decrypt)
            for mid in (alice_pub.id, alice_int.id, bob_priv.id):
                assert (orig_get(mid, actor="alice", session_id="") is not None) == (
                    mid in returned_mids)
            assert seen_since == [0.0]  # 最后一次 url_plain 请求默认 since=0.0
        finally:
            monkeypatch.setattr(mf, "get", orig_get)
            monkeypatch.setattr(st, "decrypt_content", orig_decrypt)
            monkeypatch.setattr(mf, "export_audit", orig_export)
            srv.shutdown()
            srv.server_close()
            api_server.MindForgeAPIHandler.mindforge = prev_mf
            mf.close()

    def test_audit_since_non_finite_passes_finite_zero_to_export_audit(
            self, tmp_path, monkeypatch):
        """直接单测 handler 分支传入 export_audit 的 since 参数，严格钉住非有限值回退。"""
        import http.client

        api_key = "audit-key-since-check"
        monkeypatch.setenv("MINDFORGE_API_KEY", api_key)

        class FakeMF:
            def __init__(self):
                self.seen = []

            def export_audit(self, limit=100, since=0.0, actor=""):
                self.seen.append(since)
                return []

        fake = FakeMF()
        prev_mf = api_server.MindForgeAPIHandler.mindforge
        api_server.MindForgeAPIHandler.mindforge = fake
        srv = api_server.BoundedThreadingHTTPServer(("127.0.0.1", 0), api_server.MindForgeAPIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            for q in ("nan", "inf", "-inf", "-1", "abc"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", f"/api/audit?since={q}", headers={"Authorization": f"Bearer {api_key}"})
                resp = conn.getresponse()
                assert resp.status == 200
                resp.read()
                conn.close()
                assert fake.seen[-1] == 0.0
        finally:
            srv.shutdown()
            srv.server_close()
            api_server.MindForgeAPIHandler.mindforge = prev_mf


# ---------------------------------------------------------------------------
# 9. Webhook：urllib 降级 4xx 不重试、5xx 重试；requests 路径不变
# ---------------------------------------------------------------------------

class TestWebhookRetryConsistency:
    def _make_bus(self, monkeypatch):
        bus = eb_mod.EventBus()
        monkeypatch.setattr(bus, "_validate_no_ssrf", lambda url: None, raising=False)
        monkeypatch.setattr(
            bus, "_ssrf_pinned_delivery", lambda url: contextlib.nullcontext(), raising=False)
        return bus

    def test_urllib_4xx_no_retry_5xx_retries_and_200_success(self, monkeypatch):
        bus = self._make_bus(monkeypatch)
        cfg = eb_mod.WebhookConfig(url="https://example.com/hook", max_retries=3, retry_delay=0)
        monkeypatch.setitem(sys.modules, "requests", None)  # import requests 触发 ImportError

        def _make_fail_opener(calls_list, status_code):
            class FakeOpener:
                def open(self, req, timeout=None):
                    calls_list.append(1)
                    raise urllib.error.HTTPError(
                        cfg.url, status_code, "err", hdrs=None, fp=io.BytesIO(b"fail"))
            return FakeOpener()

        for status, expected_calls, expected_ret in (
            (400, 1, False), (401, 1, False), (404, 1, False),
            (500, 4, False), (503, 4, False),
        ):
            calls = []
            monkeypatch.setattr(
                eb_mod.urllib.request, "build_opener",
                lambda *a, _calls=calls, _st=status, **k: _make_fail_opener(_calls, _st))
            ret = bus._deliver_webhook(cfg, {"event": "memory.test"})
            assert ret is expected_ret
            assert len(calls) == expected_calls, f"status={status} 尝试次数 {len(calls)} != {expected_calls}"

        # 200 成功只尝试一次
        ok_calls = []

        class OkResp:
            def getcode(self):
                return 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class OkOpener:
            def open(self, req, timeout=None):
                ok_calls.append(1)
                return OkResp()

        monkeypatch.setattr(eb_mod.urllib.request, "build_opener", lambda *a, **k: OkOpener())
        assert bus._deliver_webhook(cfg, {"event": "memory.test"}) is True
        assert len(ok_calls) == 1

    def test_requests_path_4xx_and_5xx_unchanged(self, monkeypatch):
        bus = self._make_bus(monkeypatch)
        cfg = eb_mod.WebhookConfig(url="https://example.com/hook", max_retries=3, retry_delay=0)

        def _make_fake_requests(calls_list, status_code):
            def fake_post(url, data=None, headers=None, timeout=None, allow_redirects=True):
                calls_list.append(1)
                return types.SimpleNamespace(status_code=status_code)
            return types.SimpleNamespace(post=fake_post)

        for status, expected_calls in ((401, 1), (400, 1), (500, 4)):
            calls = []
            monkeypatch.setitem(
                sys.modules, "requests", _make_fake_requests(calls, status))
            assert bus._deliver_webhook(cfg, {"event": "memory.test"}) is False
            assert len(calls) == expected_calls
