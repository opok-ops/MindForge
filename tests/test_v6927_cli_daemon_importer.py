# -*- coding: utf-8 -*-
"""v6.9.27 Wave 1 SRE 修复回归测试（sre-engineer 独占新增文件）。

覆盖 R4 / R6 / O3 / O6 / O13 / Y7 / Y8 / R8 及 O14 静态约束。
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

_REPO = Path(__file__).resolve().parents[1]
_PWD_KEYS = (
    "MINDFORGE_PASSWORD",
    "MINDFORGE_OLD_PASSWORD",
    "MINDFORGE_NEW_PASSWORD",
)


def _clean_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _PWD_KEYS}
    env["PYTHONPATH"] = str(_REPO)
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def _run_cli(args: list[str], env_extra: dict | None = None, timeout: int = 120):
    return subprocess.run(
        [sys.executable, "-m", "mindforge.cli.main", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        input="",
        cwd=str(_REPO),
        env=_clean_env(env_extra),
        timeout=timeout,
    )


def _make_encrypted_db(db_path: Path, password: str, key_path: Path | None = None):
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    key_path = key_path or (db_path.parent / ".key")
    mf = MindForge(config=MemoryConfig(
        db_path=str(db_path), key_file=str(key_path), encrypted=True))
    mf.init_with_password(password)
    mf.add("用户喜欢研究可回收火箭与卫星通信", category="preference", tags=["pref"])
    mf.close()
    return key_path


# ---------------------------------------------------------------------------
# R4：rekey 默认 .key 解析
# ---------------------------------------------------------------------------

class TestRekeyDefaultKeyFile:
    def test_rekey_without_key_file_rotates_password(self, tmp_path):
        db = tmp_path / "enc.db"
        _make_encrypted_db(db, "OldPass-12345")
        assert (tmp_path / ".key").is_file()

        r = _run_cli(
            ["--db-path", str(db), "rekey", "--yes"],
            env_extra={
                "MINDFORGE_OLD_PASSWORD": "OldPass-12345",
                "MINDFORGE_NEW_PASSWORD": "NewPass-67890",
            },
        )
        assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"
        assert "Traceback" not in r.stdout + r.stderr
        assert "恢复提醒" in r.stdout and ".key" in r.stdout

        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        mf = MindForge(config=MemoryConfig(
            db_path=str(db), key_file=str(tmp_path / ".key"), encrypted=True))
        mf.init_with_password("NewPass-67890")
        res = mf.search("火箭", max_results=5)
        assert res.total_found >= 1
        mf.close()

        from mindforge.core.encryption import SecurityError

        mf_old = MindForge(config=MemoryConfig(
            db_path=str(db), key_file=str(tmp_path / ".key"), encrypted=True))
        with pytest.raises(SecurityError):
            mf_old.init_with_password("OldPass-12345")
        try:
            mf_old.close()
        except Exception:
            pass

    def test_rekey_missing_default_key_clear_error_no_typeerror(self, tmp_path):
        db = tmp_path / "plain.db"
        r0 = _run_cli(["--db-path", str(db), "init", "--no-encrypt"])
        assert r0.returncode == 0, r0.stderr
        assert not (tmp_path / ".key").exists()

        r = _run_cli(
            ["--db-path", str(db), "rekey", "--yes"],
            env_extra={"MINDFORGE_OLD_PASSWORD": "x", "MINDFORGE_NEW_PASSWORD": "y"},
        )
        assert r.returncode == 1
        combined = r.stdout + r.stderr
        assert "密钥文件不存在" in combined
        assert "Traceback" not in combined and "TypeError" not in combined


# ---------------------------------------------------------------------------
# R6：doctor --fix 安全护栏
# ---------------------------------------------------------------------------

def _doctor_health(fts_orphans=0, integrity="ok", enc_inconsistent=0):
    return {
        "integrity_check": integrity,
        "fts_orphans": fts_orphans,
        "indexes": {"found": 12, "expected": 12, "missing": []},
        "encrypted_inconsistent": enc_inconsistent,
        "status": "healthy",
    }


class TestDoctorFixGuardrails:
    def _call_doctor(self, cm, args_ns, monkeypatch, capsys, stdin_tty=False):
        from mindforge.cli import main as cli_main

        monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin_tty, raising=False)
        with mock.patch.object(cli_main, "_get_memory", return_value=cm), \
                mock.patch.object(cli_main, "print_banner", lambda: None):
            rc = cli_main.cmd_doctor(args_ns)
        return rc, capsys.readouterr().out

    def test_non_tty_without_yes_never_calls_input_or_fixes(self, tmp_path, monkeypatch, capsys):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "m.db"
        cm = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        with mock.patch.object(cm, "health_check", return_value=_doctor_health(fts_orphans=3)), \
                mock.patch.object(cm, "rebuild_fts") as m_rebuild, \
                mock.patch.object(cm._storage, "create_backup",
                                  return_value={"success": True, "path": str(tmp_path / "bak.db")}) as m_bak, \
                mock.patch("builtins.input", side_effect=AssertionError("非 TTY 严禁 input()")) as m_input:
            args = argparse.Namespace(db_path=str(db), fix=True)  # 无 yes 属性兼容
            rc, out = self._call_doctor(cm, args, monkeypatch, capsys, stdin_tty=False)
        assert m_input.call_count == 0
        m_rebuild.assert_not_called()
        assert m_bak.called
        assert "非交互" in out and "--yes" in out
        assert out.count("[6/7]") == 1 and out.count("[7/7]") == 1
        assert "[6/7] 孤儿数据一致性" in out and "[7/7] 审计日志增长" in out
        assert rc == 1
        # cm 已关闭，主库仍可正常打开
        with sqlite3.connect(str(db)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    def test_backup_failure_refuses_write_fix(self, tmp_path, monkeypatch, capsys):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "m.db"
        cm = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        with mock.patch.object(cm, "health_check", return_value=_doctor_health(fts_orphans=2)), \
                mock.patch.object(cm, "rebuild_fts") as m_rebuild, \
                mock.patch.object(cm._storage, "create_backup",
                                  return_value={"success": False, "error": "no space"}) as m_bak:
            args = argparse.Namespace(db_path=str(db), fix=True, yes=True)
            rc, out = self._call_doctor(cm, args, monkeypatch, capsys)
        m_bak.assert_called_once()
        m_rebuild.assert_not_called()
        assert "备份失败" in out and rc == 1

    @pytest.mark.parametrize("kw", [
        {"integrity": "malformed database"},
        {"enc_inconsistent": 4},
    ])
    def test_corrupt_or_enc_inconsistent_blocks_fix_offline_hint(self, kw, tmp_path, monkeypatch, capsys):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "m.db"
        cm = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        h = _doctor_health(fts_orphans=5, **kw)
        with mock.patch.object(cm, "health_check", return_value=h), \
                mock.patch.object(cm, "rebuild_fts") as m_rebuild, \
                mock.patch.object(cm._storage, "create_backup") as m_bak, \
                mock.patch("builtins.input", side_effect=AssertionError("blocked 状态不应 input")):
            args = argparse.Namespace(db_path=str(db), fix=True, yes=True)
            rc, out = self._call_doctor(cm, args, monkeypatch, capsys)
        m_bak.assert_not_called()
        m_rebuild.assert_not_called()
        assert "拒绝" in out and "离线" in out and rc == 1

    def test_yes_with_backup_runs_rebuild_and_closes_cm(self, tmp_path, monkeypatch, capsys):
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "m.db"
        cm = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        with mock.patch.object(cm, "health_check", return_value=_doctor_health(fts_orphans=1)), \
                mock.patch.object(cm, "rebuild_fts", wraps=cm.rebuild_fts) as m_rebuild, \
                mock.patch.object(cm._storage, "create_backup",
                                  return_value={"success": True, "path": "bak.db"}):
            args = argparse.Namespace(db_path=str(db), fix=True, yes=True)
            rc, out = self._call_doctor(cm, args, monkeypatch, capsys)
        m_rebuild.assert_called_once()
        assert "修复前安全备份已完成" in out and "已重建 FTS 索引" in out and rc == 0
        with sqlite3.connect(str(db)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# ---------------------------------------------------------------------------
# daemon（O3/O6/O13/Y7）
# ---------------------------------------------------------------------------

class _ScriptStdin:
    def __init__(self, text: str, exc=None):
        self._buf = text
        self._exc = exc

    def reconfigure(self, **kw):
        pass

    def isatty(self):
        return False

    def readline(self, n=-1):
        if self._exc is not None:
            exc, self._exc = self._exc, None
            raise exc
        if not self._buf:
            return ""
        n = len(self._buf) if (n is None or n < 0) else n
        nl = self._buf.find("\n")
        end = min(n, nl + 1) if nl != -1 else min(n, len(self._buf))
        out, self._buf = self._buf[:end], self._buf[end:]
        return out


def _run_daemon_script(db_path, text, monkeypatch):
    from mindforge.daemon import server as ds

    fake_in = _ScriptStdin(text)
    fake_out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", fake_in)
    monkeypatch.setattr(sys, "stdout", fake_out)
    rc = ds.run_daemon(str(db_path))
    resp = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
    return rc, resp


class TestDaemonProtocolAndEncryption:
    def test_protocol_guards_oversized_line_and_memory_report(self, tmp_path, monkeypatch):
        from mindforge.daemon.server import MAX_LINE_BYTES

        db = tmp_path / "d.db"
        lines = [
            json.dumps({"id": 1, "cmd": "add", "args": {"content": "第一条测试记忆"}}),
            json.dumps({"id": 2, "cmd": "search", "args": [1, 2]}),  # args 非 dict
            json.dumps({"id": 3, "cmd": [], "args": {}}),  # cmd 不可哈希
            json.dumps({"id": 4, "cmd": "search", "args": {"query": "测试", "limit": 10**12}}),
            json.dumps({"id": 5, "cmd": "memory-report", "args": {}}),
            json.dumps({"id": 6, "cmd": "memory_report", "args": {}}),
            "x" * (MAX_LINE_BYTES + 10) + "\n",  # 超长行
            json.dumps({"id": 8, "cmd": "ping", "args": {}}),
            json.dumps({"id": 9, "cmd": "shutdown", "args": {}}),
        ]
        rc, resp = _run_daemon_script(db, "\n".join(lines) + "\n", monkeypatch)
        assert rc == 0 and len(resp) == 9
        assert resp[0]["ok"] is True
        assert resp[1]["ok"] is False and "args" in resp[1]["error"]
        assert resp[2]["ok"] is False
        assert resp[3]["ok"] is True  # limit 已夹紧，不报错
        assert resp[4]["ok"] is True and resp[4]["data"]["fts"]["consistent"] is True
        assert resp[5]["ok"] is True and resp[5]["data"]["total_memories"] >= 1
        assert resp[6]["ok"] is False and "too long" in resp[6]["error"]
        assert resp[7]["ok"] is True and resp[7]["data"]["pong"] is True
        assert resp[8]["ok"] is True

    def test_signal_exit_closes_engine(self, tmp_path, monkeypatch):
        from mindforge.core.mindforge import MindForge
        from mindforge.daemon import server as ds

        db = tmp_path / "sig.db"
        fake_in = _ScriptStdin("", exc=ds._DaemonExit())
        fake_out = io.StringIO()
        monkeypatch.setattr(sys, "stdin", fake_in)
        monkeypatch.setattr(sys, "stdout", fake_out)
        close_count = []
        orig_close = MindForge.close

        def _spy_close(self):
            close_count.append(1)
            return orig_close(self)

        monkeypatch.setattr(MindForge, "close", _spy_close)
        rc = ds.run_daemon(str(db))
        assert rc == 0 and close_count == [1]

    def test_cli_daemon_encrypted_unlock_and_fail_closed(self, tmp_path):
        db = tmp_path / "enc.db"
        _make_encrypted_db(db, "EncDaemonPass1!")

        # 有密码：可解锁并响应加密数据查询 / memory_report
        p = subprocess.Popen(
            [sys.executable, "-m", "mindforge.cli.main", "--db-path", str(db), "daemon"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", cwd=str(_REPO), bufsize=1,
            env=_clean_env({"MINDFORGE_PASSWORD": "EncDaemonPass1!"}),
        )
        try:
            ready_line = ""
            for _ in range(50):  # 跳过 MindForge 初始化阶段 stderr 日志行
                line = p.stderr.readline()
                if '"ready"' in line:
                    ready_line = line
                    break
            assert '"ready"' in ready_line, ready_line
            p.stdin.write(json.dumps({"id": 1, "cmd": "search", "args": {"query": "火箭"}}) + "\n")
            p.stdin.flush()
            r1 = json.loads(p.stdout.readline())
            assert r1["ok"] is True and r1["data"]["total_found"] >= 1, r1
            p.stdin.write(json.dumps({"id": 2, "cmd": "memory-report", "args": {}}) + "\n")
            p.stdin.flush()
            r2 = json.loads(p.stdout.readline())
            assert r2["ok"] is True and r2["data"]["encrypted_at_rest"] is True
            p.stdin.write(json.dumps({"id": 3, "cmd": "shutdown", "args": {}}) + "\n")
            p.stdin.flush()
            p.stdout.readline()
            assert p.wait(timeout=20) == 0
        finally:
            if p.poll() is None:
                p.kill()

        # 无密码：fail-closed，rc=1，输出含「加密」，无成功响应
        r = _run_cli(["--db-path", str(db), "daemon"])
        assert r.returncode == 1
        assert "加密" in r.stdout
        assert '"ok":true' not in r.stdout.replace(" ", "")

        # 错密码：fail-closed，rc=1，不输出 ready 横幅
        r_wrong = _run_cli(["--db-path", str(db), "daemon"], env_extra={"MINDFORGE_PASSWORD": "wrong-pass"})
        assert r_wrong.returncode == 1
        assert '"ready"' not in r_wrong.stderr


# ---------------------------------------------------------------------------
# importer（O6/Y8）
# ---------------------------------------------------------------------------

class TestImporterGuards:
    def test_chatgpt_truncation_and_malformed(self, monkeypatch):
        from mindforge.modules import importer

        monkeypatch.setattr(importer, "MAX_IMPORT_MESSAGES", 10)
        bad_nodes = [
            {"message": None},
            {"message": {"author": None, "content": {"parts": ["x"]}}},
            {"message": {"author": "user", "content": "text"}},
            {"message": {"author": ["user"], "content": {"parts": [1]}}},
            {"message": {"author": {"role": "user"}, "content": None}},
            {"message": {"author": {"role": "user"}, "content": {"parts": 123}}},
            {"message": {"author": {"role": "user"}, "content": {"parts": [{"text": 42}]}}},
            {"message": {"author": {"role": "user"},
                         "content": {"parts": ["我喜欢在海边散步"]},
                         "create_time": "NaN"}},
        ]
        mapping = {f"n{i}": n for i, n in enumerate(bad_nodes)}
        for i in range(25):
            mapping[f"v{i}"] = {
                "message": {
                    "author": {"role": "user"},
                    "content": {"parts": [f"我喜欢研究第 {i} 个主题"]},
                    "create_time": float("nan") if i % 3 == 0 else ("inf" if i % 3 == 1 else i),
                }
            }
        data = {"conversation_id": "c1", "mapping": mapping}
        msgs = importer.parse_chatgpt_export(data)
        assert isinstance(msgs, list)
        assert len(msgs) == importer.MAX_IMPORT_MESSAGES
        assert getattr(msgs, "truncated", False) is True
        assert all(m["role"] in ("user", "assistant") for m in msgs)
        assert all(isinstance(m["ts"], float) and math.isfinite(m["ts"]) for m in msgs)

        st = importer.import_chat_history(None, data, dry_run=True)
        assert st["success"] is True and st["messages_truncated"] is True

    def test_claude_truncation_and_malformed(self, monkeypatch):
        from mindforge.modules import importer

        monkeypatch.setattr(importer, "MAX_IMPORT_MESSAGES", 8)
        chat = [
            None, 123, "str-item",
            {"sender": ["human"], "text": "bad sender type"},
            {"sender": {"role": "human"}, "text": "bad dict sender"},
            {"sender": "human", "content": None, "text": ""},
            {"sender": "human", "text": "我喜欢爬山", "timestamp": "NaN"},
            {"sender": "human", "text": "我住在成都", "timestamp": float("inf")},
        ]
        for i in range(20):
            chat.append({"sender": "human", "text": f"我从事第 {i} 号岗位工作", "timestamp": i})
        data = {"conversations": [{"chat_messages": chat}]}
        msgs = importer.parse_claude_export(data)
        assert len(msgs) == 8 and getattr(msgs, "truncated", False) is True
        assert all(m["role"] == "user" and math.isfinite(m["ts"]) for m in msgs)

    def test_load_export_file_safe_json_nonzip_and_zip(self, tmp_path, monkeypatch):
        from mindforge.modules import importer

        p_json = tmp_path / "ok.json"
        p_json.write_text('{"a": [1, 2, 3]}', encoding="utf-8")
        assert importer.load_export_file(str(p_json)) == {"a": [1, 2, 3]}

        # 深度超限（默认 max_depth=32）→ ValueError
        p_deep = tmp_path / "deep.json"
        p_deep.write_text("[" * 40 + "]" * 40, encoding="utf-8")
        with pytest.raises(ValueError):
            importer.load_export_file(str(p_deep))

        # ZIP 分支
        zpath = tmp_path / "exp.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("conversations.json", '{"conversations": []}')
        assert importer.load_export_file(str(zpath)) == {"conversations": []}

        # 内置大小上限（调小常量验证非 ZIP 与 ZIP 均生效；p_json 16B > 8B）
        monkeypatch.setattr(importer, "MAX_EXPORT_SIZE", 8)
        with pytest.raises(ValueError):
            importer.load_export_file(str(p_json))
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("conversations.json", "x" * 64)
        with pytest.raises(ValueError):
            importer.load_export_file(str(zpath))


# ---------------------------------------------------------------------------
# R8 / Y7 / O14 CLI 其他与 Dockerfile 静态检查
# ---------------------------------------------------------------------------

class TestCliMiscAndDockerfile:
    def test_import_json_batch_size_and_100mb_reject(self, tmp_path, capsys):
        import tempfile

        from mindforge.cli import main as cli_main
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        # _validate_path 允许根在模块加载时固定为仓库根等目录，临时测试文件建在仓库内自动清理目录
        with tempfile.TemporaryDirectory(dir=str(_REPO), prefix="tmp_v6927_imp_") as td:
            work = Path(td)
            db = work / "imp.db"
            r0 = _run_cli(["--db-path", str(db), "init", "--no-encrypt"])
            assert r0.returncode == 0, r0.stderr

            f_json = work / "batch.json"
            items = [{"content": f"第 {i} 条导入记忆", "category": "general"} for i in range(23)]
            items += ["not-a-dict", None]
            f_json.write_text(json.dumps({"memories": items}, ensure_ascii=False), encoding="utf-8")

            rc = cli_main.cmd_import_json(argparse.Namespace(
                input=str(f_json), db_path=str(db), key_file=None,
                force=True, dedup_threshold=0.0, password=None, batch_size=5,
            ))
            out = capsys.readouterr().out
            assert rc == 0, out

            mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
            assert mf.detailed_stats()["total"] == 23
            mf.close()

            # 101MB 稀疏文件秒建，验证 >100MB 拒绝且未全量读入
            big = work / "big.json"
            with open(big, "wb") as f:
                f.truncate(101 * 1024 * 1024)
            rb = cli_main.cmd_import_json(argparse.Namespace(
                input=str(big), db_path=str(db), key_file=None,
                force=True, dedup_threshold=0.0, password=None, batch_size=1000,
            ))
            outb = capsys.readouterr().out
            assert rb == 1 and "100MB" in outb and "Traceback" not in outb

    def test_deploy_disk_target_and_extra_hint(self, tmp_path, capsys):
        from mindforge.cli import main as cli_main

        target_dir = tmp_path / "custom_db_dir"
        args = SimpleNamespace(check=True, json=True, db_path=str(target_dir / "m.db"))
        cli_main.cmd_deploy(args)
        d = json.loads(capsys.readouterr().out)
        disk = next(c for c in d["checks"] if c["name"] == "disk")
        assert str(target_dir) in disk["detail"]

        real_find_spec = __import__("importlib.util", fromlist=["find_spec"]).find_spec

        def _fake_spec(name, *a, **k):
            if name == "cryptography":
                return None
            return real_find_spec(name, *a, **k)

        with mock.patch("importlib.util.find_spec", side_effect=_fake_spec):
            cli_main.cmd_deploy(args)
        d2 = json.loads(capsys.readouterr().out)
        crypto = next(c for c in d2["checks"] if c["name"] == "crypto")
        assert ".[embedding]" in crypto["hint"] and "[full]" not in crypto["hint"]

    def test_init_kdf_message_and_backup_reminder_and_memory_report(self, tmp_path):
        db = tmp_path / "enc.db"
        key = tmp_path / ".key"
        r = _run_cli(
            ["--db-path", str(db), "--key-file", str(key), "init"],
            env_extra={"MINDFORGE_PASSWORD": "InitScryptPass1!"},
        )
        assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"
        assert "scrypt" in r.stdout and "600000" not in r.stdout

        # memory-report 三种形态
        for mr_args in (
            ["--json", "--db-path", str(db), "memory-report"],
            ["--db-path", str(db), "memory-report", "--json"],
            ["--db-path", str(db), "memory-report"],
        ):
            rm = _run_cli(mr_args, env_extra={"MINDFORGE_PASSWORD": "InitScryptPass1!"})
            assert rm.returncode == 0, f"{rm.stdout}\n{rm.stderr}"
            if "--json" in mr_args:
                assert "layers" in json.loads(rm.stdout)
            else:
                assert "层级分布" in rm.stdout

        # backup 成功输出含离线分地恢复提醒
        out_zip = tmp_path / "snap.zip"
        rb = _run_cli(
            ["--db-path", str(db), "--key-file", str(key), "backup", "-o", str(out_zip)],
            env_extra={"MINDFORGE_PASSWORD": "InitScryptPass1!"},
        )
        assert rb.returncode == 0, f"{rb.stdout}\n{rb.stderr}"
        assert out_zip.is_file()
        assert "恢复提醒" in rb.stdout and "离线" in rb.stdout and ".key" in rb.stdout

    def test_dockerfile_static_contract(self):
        text = (_REPO / "Dockerfile").read_text(encoding="utf-8")
        assert "\nUSER mindforge" in text
        assert 'VOLUME ["/data"]' in text
        assert "\nHEALTHCHECK" in text
        run_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("RUN")]
        assert all("mindforge-memory" not in ln for ln in run_lines)
        assert "pip install --no-cache-dir /tmp/mindforge-src" in text
        assert 'CMD ["--db-path", "/data/memory.db"]' in text
        assert "MINDFORGE_EMBEDDING_BACKEND=none" in text
