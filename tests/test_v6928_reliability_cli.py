# -*- coding: utf-8 -*-
"""v6.9.28 Wave 1 Rex 测试：key-recovery CLI（mock 底层冻结 API）与 Y5 备份轮转。

注意：本文件测试的是 CLI 参数解析、路径推导、确认门禁、env/prompt 输入与输出脱敏契约，
Cody 的 create_key_escrow / reset_password_with_recovery_key 用 monkeypatch 替身验证调用契约。
真实 API + 真实加密 SQLite 的端到端测试在 tests/test_v6928_key_recovery_e2e.py。
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

from mindforge.core import encryption
from mindforge.core.backup_retention import rotate_backups

_REPO = Path(__file__).resolve().parents[1]

_FAKE_RK = "MFREC1-FAKE-TEST-RECOVERY-KEY-0123456789ABCDEF"
_CUR_PWD = "CurrentPass-778899"
_NEW_PWD = "BrandNewPass-998877"


@pytest.fixture(autouse=True)
def _clean_password_env(monkeypatch):
    for k in (
        "MINDFORGE_PASSWORD", "MINDFORGE_OLD_PASSWORD", "MINDFORGE_NEW_PASSWORD",
        "MINDFORGE_RECOVERY_KEY", "MINDFORGE_BACKUP_KEEP",
    ):
        monkeypatch.delenv(k, raising=False)


def _ns(**kw) -> argparse.Namespace:
    base = dict(
        action="create",
        db_path=None,
        key_file=None,
        escrow_path=None,
        password=None,
        recovery_key=None,
        yes=False,
    )
    base.update(kw)
    return argparse.Namespace(**base)


def _real_key_file(tmp_path: Path, password: str = _CUR_PWD, name: str = ".key") -> Path:
    from mindforge.core.encryption import init_engine

    kf = tmp_path / name
    init_engine(password, key_file=str(kf))
    return kf


def _non_tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)


def _no_block(monkeypatch):
    _non_tty(monkeypatch)
    monkeypatch.setattr(
        "builtins.input",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("非 TTY 严禁 input()")),
    )
    monkeypatch.setattr(
        getpass, "getpass",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("非 TTY 严禁 getpass()")),
    )


# ---------------------------------------------------------------------------
# key-recovery create（mock create_key_escrow）
# ---------------------------------------------------------------------------

class TestKeyRecoveryCreate:
    def test_default_key_and_escrow_paths_prints_key_once(self, tmp_path, monkeypatch, capsys, caplog):
        from mindforge.cli import main as cli_main

        kf = _real_key_file(tmp_path)
        monkeypatch.chdir(tmp_path)
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)

        seen = {}

        def fake_create_key_escrow(engine, key_file, escrow_path, recovery_key=None):
            seen.update(
                engine=engine, key_file=key_file,
                escrow_path=escrow_path, recovery_key=recovery_key,
            )
            Path(escrow_path).write_text('{"escrow": 1}', encoding="utf-8")
            return _FAKE_RK

        monkeypatch.setattr(encryption, "create_key_escrow", fake_create_key_escrow, raising=False)

        rc = cli_main.cmd_key_recovery(_ns(action="create", db_path=str(tmp_path / "enc.db")))
        out_err = capsys.readouterr()
        assert rc == 0
        assert seen["key_file"] == str(kf)
        assert seen["escrow_path"] == f"{kf}.recovery.json"
        assert seen["engine"] is not None and seen["recovery_key"] is None
        assert out_err.out.count(_FAKE_RK) == 1, "恢复密钥必须只在 stdout 出现一次"
        assert "仅此一次" in out_err.out and str(seen["escrow_path"]) in out_err.out
        assert _FAKE_RK not in out_err.err and _CUR_PWD not in (out_err.out + out_err.err)
        assert _FAKE_RK not in caplog.text and _CUR_PWD not in caplog.text

    def test_missing_key_file_clear_error_no_pathtype_none(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        monkeypatch.chdir(tmp_path)
        _no_block(monkeypatch)
        called = []
        monkeypatch.setattr(
            encryption, "create_key_escrow",
            lambda **kw: called.append(kw) or _FAKE_RK, raising=False,
        )
        rc = cli_main.cmd_key_recovery(_ns(action="create", db_path=str(tmp_path / "plain.db")))
        captured = capsys.readouterr()
        assert rc != 0 and called == []
        assert "密钥文件不存在" in captured.err
        assert "Traceback" not in (captured.out + captured.err)
        assert "TypeError" not in (captured.out + captured.err)

    def test_non_tty_without_password_rejects_without_prompt(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        called = []
        monkeypatch.setattr(
            encryption, "create_key_escrow",
            lambda **kw: called.append(kw) or _FAKE_RK, raising=False,
        )
        rc = cli_main.cmd_key_recovery(_ns(action="create", db_path=str(tmp_path / "m.db")))
        captured = capsys.readouterr()
        assert rc != 0 and called == []
        assert "口令" in captured.err

    def test_wrong_password_real_init_engine_rejected(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path, password=_CUR_PWD)
        _no_block(monkeypatch)
        called = []
        monkeypatch.setattr(
            encryption, "create_key_escrow",
            lambda **kw: called.append(kw) or _FAKE_RK, raising=False,
        )
        rc = cli_main.cmd_key_recovery(_ns(
            action="create", db_path=str(tmp_path / "m.db"), password="WrongPass-12345"))
        captured = capsys.readouterr()
        assert rc != 0 and called == []
        assert "WrongPass-12345" not in (captured.out + captured.err)
        assert "口令验证失败" in captured.err

    def test_api_exception_redacts_password_and_custom_recovery_key(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        custom_rk = "MFREC1-CUSTOM-INPUT-SUPER-SECRET-VALUE"
        monkeypatch.setenv("MINDFORGE_PASSWORD", _CUR_PWD)

        def boom(**kw):
            raise ValueError(f"bad input pwd={_CUR_PWD} rk={custom_rk} {kw['recovery_key']}")

        monkeypatch.setattr(encryption, "create_key_escrow", boom, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(
            action="create", db_path=str(tmp_path / "m.db"), recovery_key=custom_rk))
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert rc != 0
        assert _CUR_PWD not in combined and custom_rk not in combined
        assert "***" in captured.err

    def test_env_mindforge_old_password_fallback(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_OLD_PASSWORD", _CUR_PWD)  # rekey 旧口令 env 兼容
        monkeypatch.setattr(
            encryption, "create_key_escrow", lambda **kw: _FAKE_RK, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(action="create", db_path=str(tmp_path / "m.db")))
        assert rc == 0
        assert capsys.readouterr().out.count(_FAKE_RK) == 1


# ---------------------------------------------------------------------------
# key-recovery reset-password（mock reset_password_with_recovery_key）
# ---------------------------------------------------------------------------

class TestKeyRecoveryResetPassword:
    def test_non_tty_env_yes_happy_path_no_secret_leak(self, tmp_path, monkeypatch, capsys, caplog):
        from mindforge.cli import main as cli_main

        kf = _real_key_file(tmp_path)
        escrow = Path(f"{kf}.recovery.json")
        escrow.write_text('{"v": 1}', encoding="utf-8")
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_RECOVERY_KEY", _FAKE_RK)
        monkeypatch.setenv("MINDFORGE_NEW_PASSWORD", _NEW_PWD)

        got = {}

        def fake_reset(db_path, key_file, escrow_path, recovery_key, new_password):
            got.update(
                db_path=db_path, key_file=key_file, escrow_path=escrow_path,
                recovery_key=recovery_key, new_password=new_password,
            )
            return {
                "success": True, "rekeyed_count": 5, "key_file": key_file,
                "escrow_path": escrow_path, "escrow_updated": True,
            }

        monkeypatch.setattr(
            encryption, "reset_password_with_recovery_key", fake_reset, raising=False)
        db_path = str(tmp_path / "enc.db")
        rc = cli_main.cmd_key_recovery(_ns(
            action="reset-password", db_path=db_path, yes=True))
        captured = capsys.readouterr()
        assert rc == 0
        assert got == {
            "db_path": db_path, "key_file": str(kf), "escrow_path": str(escrow),
            "recovery_key": _FAKE_RK, "new_password": _NEW_PWD,
        }
        assert "5" in captured.out and ".bak" in captured.out and "已同步" in captured.out
        combined = captured.out + captured.err
        assert _FAKE_RK not in combined and _NEW_PWD not in combined
        assert _FAKE_RK not in caplog.text and _NEW_PWD not in caplog.text

    def test_non_tty_without_yes_rejected_even_with_env(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_RECOVERY_KEY", _FAKE_RK)
        monkeypatch.setenv("MINDFORGE_NEW_PASSWORD", _NEW_PWD)
        called = []
        monkeypatch.setattr(
            encryption, "reset_password_with_recovery_key",
            lambda **kw: called.append(kw) or {"success": True}, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(
            action="reset-password", db_path=str(tmp_path / "m.db"), yes=False))
        err = capsys.readouterr().err
        assert rc != 0 and called == [] and "--yes" in err

    @pytest.mark.parametrize("missing_env", ["MINDFORGE_RECOVERY_KEY", "MINDFORGE_NEW_PASSWORD"])
    def test_non_tty_missing_env_rejects_without_blocking(self, tmp_path, monkeypatch, missing_env, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_RECOVERY_KEY", _FAKE_RK)
        monkeypatch.setenv("MINDFORGE_NEW_PASSWORD", _NEW_PWD)
        monkeypatch.delenv(missing_env)
        called = []
        monkeypatch.setattr(
            encryption, "reset_password_with_recovery_key",
            lambda **kw: called.append(kw) or {"success": True}, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(
            action="reset-password", db_path=str(tmp_path / "m.db"), yes=True))
        assert rc != 0 and called == []
        assert "MINDFORGE_" in capsys.readouterr().err

    def test_api_failure_and_false_success_redact_secrets(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        _no_block(monkeypatch)
        monkeypatch.setenv("MINDFORGE_RECOVERY_KEY", _FAKE_RK)
        monkeypatch.setenv("MINDFORGE_NEW_PASSWORD", _NEW_PWD)

        def boom(**kw):
            raise ValueError(f"failure rk={kw['recovery_key']} pw={kw['new_password']}")

        monkeypatch.setattr(encryption, "reset_password_with_recovery_key", boom, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(action="reset-password", yes=True))
        combined = capsys.readouterr()
        text = combined.out + combined.err
        assert rc != 0 and _FAKE_RK not in text and _NEW_PWD not in text

        monkeypatch.setattr(
            encryption, "reset_password_with_recovery_key",
            lambda **kw: {"success": False}, raising=False)
        rc2 = cli_main.cmd_key_recovery(_ns(action="reset-password", yes=True))
        assert rc2 != 0

    def test_tty_prompts_and_confirm_flow(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(
            getpass, "getpass", mock.Mock(side_effect=[_FAKE_RK, _NEW_PWD, _NEW_PWD]))
        monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
        got = {}

        def fake_reset(**kw):
            got.update(kw)
            return {"success": True, "rekeyed_count": 2, "escrow_updated": True,
                    "key_file": kw["key_file"], "escrow_path": kw["escrow_path"]}

        monkeypatch.setattr(encryption, "reset_password_with_recovery_key", fake_reset, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(action="reset-password", db_path=str(tmp_path / "m.db")))
        text = "".join(capsys.readouterr())
        assert rc == 0 and got["recovery_key"] == _FAKE_RK and got["new_password"] == _NEW_PWD
        assert _FAKE_RK not in text and _NEW_PWD not in text

    def test_tty_password_mismatch_aborts(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        _real_key_file(tmp_path)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(getpass, "getpass", mock.Mock(side_effect=[_FAKE_RK, "p1", "p2"]))
        called = []
        monkeypatch.setattr(
            encryption, "reset_password_with_recovery_key",
            lambda **kw: called.append(kw) or {"success": True}, raising=False)
        rc = cli_main.cmd_key_recovery(_ns(action="reset-password", db_path=str(tmp_path / "m.db")))
        assert rc != 0 and called == []

    def test_parser_dispatch_and_global_flags_preserved(self, tmp_path, monkeypatch):
        from mindforge.cli import main as cli_main

        db1 = str(tmp_path / "db1.db")
        db2 = str(tmp_path / "db2.db")
        k1 = str(tmp_path / "k1.key")
        captured = []

        def fake_cmd(args):
            captured.append(vars(args).copy())
            return 0

        monkeypatch.setattr(cli_main, "cmd_key_recovery", fake_cmd)

        with pytest.raises(SystemExit) as e1:
            cli_main.main(["--db-path", db1, "--key-file", k1, "key-recovery", "create"])
        assert e1.value.code == 0
        assert captured[-1]["command"] == "key-recovery"
        assert captured[-1]["action"] == "create"
        assert captured[-1]["db_path"] == db1, "子 parser 不得用 SUPPRESS 之外的默认值覆盖全局 --db-path"
        assert captured[-1]["key_file"] == k1

        with pytest.raises(SystemExit) as e2:
            cli_main.main(["--db-path", db1, "key-recovery", "reset-password", "--db-path", db2, "--yes"])
        assert e2.value.code == 0 and captured[-1]["db_path"] == db2 and captured[-1]["yes"] is True

    def test_help_includes_key_recovery(self):
        import subprocess

        r = subprocess.run(
            [sys.executable, "-m", "mindforge.cli.main", "--help"],
            capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(_REPO)}, cwd=str(_REPO), timeout=60,
        )
        assert r.returncode == 0 and "key-recovery" in r.stdout

        r2 = subprocess.run(
            [sys.executable, "-m", "mindforge.cli.main", "key-recovery", "--help"],
            capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(_REPO)}, cwd=str(_REPO), timeout=60,
        )
        assert r2.returncode == 0 and "reset-password" in r2.stdout and "MINDFORGE_RECOVERY_KEY" in r2.stdout


# ---------------------------------------------------------------------------
# Y5 备份轮转（纯函数 + CLI）
# ---------------------------------------------------------------------------

def _touch_backup(path: Path, ts: float) -> Path:
    path.write_bytes(b"fake-backup-data")
    os.utime(str(path), (ts, ts))
    return path


def _seed_db_backups(directory: Path, n: int, base_ts: float = 1_700_000_000.0) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for i in range(n):
        p = directory / f"memory_backup_20260101_0000{i:02d}.db"
        files.append(_touch_backup(p, base_ts + i * 100))
    return files


class TestBackupRetention:
    def test_keeps_newest_n_and_protects_unrelated_symlink_subdir_cold(self, tmp_path):
        bdir = tmp_path / "backups"
        files = _seed_db_backups(bdir, 8)

        # 无关文件（绝不能删）
        unrelated = [
            _touch_backup(bdir / "notes.txt", 1_000.0),
            _touch_backup(bdir / "user_data.db", 1_000.0),
            _touch_backup(bdir / "important_config.json", 1_000.0),
        ]
        # 冷备份文件（名字同时匹配 *.db 前缀且含 pre-restore-cold）
        cold_file = _touch_backup(bdir / "memory_backup_.pre-restore-cold.db", 1_000.0)
        # 冷备份子目录（含内部文件）
        cold_dir = bdir / ".memory.db.pre-restore-cold-xyz"
        cold_dir.mkdir()
        cold_inner = _touch_backup(cold_dir / "memory.db", 1_000.0)

        # 普通子目录
        sub_dir = bdir / "subdir_keep"
        sub_dir.mkdir()
        sub_inner = _touch_backup(sub_dir / "memory_backup_20200101_000000.db", 1_000.0)

        # 符号链接（名字也匹配白名单；无权限创建 symlink 的平台跳过该项断言）
        link_path = bdir / "memory_backup_symlink.db"
        has_symlink = True
        try:
            link_path.symlink_to(files[-1])  # 指向会被保留的最新备份，便于断言链接本身也未被动
        except OSError:
            has_symlink = False

        rep = rotate_backups(bdir, pattern="memory_backup_*.db", keep=3)
        assert rep["success"] is True and rep["dry_run"] is False
        assert len(rep["deleted"]) == 5 and rep["kept_count"] == 3
        # 最新 3 份保留，最旧 5 份删除
        for p in files[-3:]:
            assert p.exists(), p
        for p in files[:5]:
            assert not p.exists(), p
        for p in unrelated + [cold_file, cold_inner, sub_inner]:
            assert p.exists(), p
        assert cold_dir.is_dir() and sub_dir.is_dir()
        if has_symlink:
            assert link_path.is_symlink() and link_path.exists(), "符号链接本身及其目标均不得被删"

    def test_symlink_matching_pattern_never_deleted_or_counted(self, tmp_path):
        bdir = tmp_path / "b"
        _seed_db_backups(bdir, 3)
        target = tmp_path / "outside_target.db"
        target.write_bytes(b"outside")
        link = bdir / "memory_backup_20990101_999999.db"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("当前平台/权限不支持创建符号链接")
        rep = rotate_backups(bdir, pattern="memory_backup_*.db", keep=1)
        assert rep["kept_count"] == 1 and len(rep["deleted"]) == 2
        assert link.is_symlink() and target.exists()

    @pytest.mark.parametrize("bad_keep", [0, -1, -100, True])
    def test_keep_below_one_rejected(self, tmp_path, bad_keep):
        files = _seed_db_backups(tmp_path, 3)
        with pytest.raises(ValueError):
            rotate_backups(tmp_path, keep=bad_keep)
        assert all(p.exists() for p in files)

    def test_broad_or_traversal_pattern_rejected(self, tmp_path):
        for bad in ("*", "*.*", "../*.db", "sub/*.db"):
            with pytest.raises(ValueError):
                rotate_backups(tmp_path, pattern=bad)

    def test_dry_run_deletes_nothing(self, tmp_path):
        files = _seed_db_backups(tmp_path, 6)
        rep = rotate_backups(tmp_path, pattern="memory_backup_*.db", keep=2, dry_run=True)
        assert rep["dry_run"] is True and rep["kept_count"] == 2
        assert len(rep["deleted"]) == 4
        assert all(p.exists() for p in files), "dry_run 不得删除任何文件"

    def test_older_than_days_combines_with_keep(self, tmp_path):
        now = 2_000_000_000.0
        # 2 个新备份（永远受 keep=2 保护）+ 3 个超出 keep 的新备份 + 4 个超龄旧备份
        recent = [
            _touch_backup(tmp_path / f"memory_backup_20990101_00000{i}.db", now + i * 10)
            for i in range(5)
        ]
        old = [
            _touch_backup(tmp_path / f"memory_backup_20200101_00000{i}.db", now - 10 * 86400)
            for i in range(4)
        ]
        # older_than_days 用真实当前时间不好控 now，改用 time.time() 附近时间戳重设：
        import time as _t

        real_now = _t.time()
        for i, p in enumerate(recent):
            os.utime(str(p), (real_now - i * 10, real_now - i * 10))
        for p in old:
            os.utime(str(p), (real_now - 10 * 86400, real_now - 10 * 86400))

        rep = rotate_backups(tmp_path, pattern="memory_backup_*.db", keep=2, older_than_days=7)
        assert rep["success"] is True
        assert set(Path(p).name for p in map(Path, rep["deleted"])) == {p.name for p in old}
        assert all(p.exists() for p in recent)
        assert rep["kept_count"] == 5

    def test_cli_backup_keep_and_env_modes(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig

        db = tmp_path / "b.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        mf.close()

        out_dir = tmp_path / "zips"
        out_dir.mkdir()
        # 显式 --keep 2：预置 4 个旧备份 zip + 新备份 zip → 只保留最新 2 份
        olds = [
            _touch_backup(out_dir / f"mindforge_backup_20260101_00000{i}.zip", 1_600_000_000.0 + i * 100)
            for i in range(4)
        ]
        unrelated = _touch_backup(out_dir / "keep_me_forever.zip", 1_000.0)
        rc = cli_main.cmd_backup(argparse.Namespace(
            db_path=str(db), key_file=None, output=str(out_dir / "mindforge_backup_20990101_000000.zip"),
            keep=2,
        ))
        capsys.readouterr()
        assert rc == 0
        remaining = sorted(out_dir.glob("mindforge_backup_*.zip"))
        assert len(remaining) == 2 and all(olds[i].exists() is False for i in range(3))
        assert unrelated.exists()

        # 环境变量 MINDFORGE_BACKUP_KEEP=2 同样生效：在 out_dir 再添加 2 份更旧的 zip 以 env=2 清理
        for j, ts in enumerate((1_500_000_000.0, 1_500_000_100.0)):
            _touch_backup(out_dir / f"mindforge_backup_20250101_0000{j}.zip", ts)
        monkeypatch.setenv("MINDFORGE_BACKUP_KEEP", "2")
        rc_env = cli_main.cmd_backup(argparse.Namespace(
            db_path=str(db), key_file=None, output=str(out_dir / "mindforge_backup_20990101_000001.zip"),
            keep=None,
        ))
        capsys.readouterr()
        assert rc_env == 0
        assert len(list(out_dir.glob("mindforge_backup_*.zip"))) == 2

        # keep=0 显式参数：返回 2，stderr 报错，不删除任何已有备份
        before = set(out_dir.glob("*.zip"))
        rc_zero = cli_main.cmd_backup(argparse.Namespace(
            db_path=str(db), key_file=None, output=str(out_dir / "mindforge_backup_20990101_000002.zip"),
            keep=0,
        ))
        captured_zero = capsys.readouterr()
        assert rc_zero == 2 and "--keep" in captured_zero.err
        after = set(out_dir.glob("*.zip"))
        assert before.issubset(after), "非法 keep=0 绝不能删任何已有备份"

        # 非法 env 值（非数字 / 负数）：stderr 警告、不删除任何已有备份、rc 保持 0
        for bad_env in ("abc", "-3"):
            monkeypatch.setenv("MINDFORGE_BACKUP_KEEP", bad_env)
            snapshot = set(out_dir.glob("*.zip"))
            rc_bad = cli_main.cmd_backup(argparse.Namespace(
                db_path=str(db), key_file=None, output=str(out_dir / f"mindforge_backup_2099010{len(bad_env)}_000003.zip"),
                keep=None,
            ))
            cap_bad = capsys.readouterr()
            assert rc_bad == 0 and "MINDFORGE_BACKUP_KEEP" in cap_bad.err
            assert snapshot.issubset(set(out_dir.glob("*.zip")))

        # 未设 env 且 keep=None（默认）：不自动删
        monkeypatch.delenv("MINDFORGE_BACKUP_KEEP", raising=False)
        snapshot = set(out_dir.glob("*.zip"))
        rc_def = cli_main.cmd_backup(argparse.Namespace(
            db_path=str(db), key_file=None, output=str(out_dir / "mindforge_backup_20990109_000099.zip"),
        ))  # Namespace 故意无 keep 属性，验证 getattr 兼容
        capsys.readouterr()
        assert rc_def == 0 and snapshot.issubset(set(out_dir.glob("*.zip")))

    def test_cli_rotation_failure_keeps_new_backup_and_returns_nonzero(self, tmp_path, monkeypatch, capsys):
        from mindforge.cli import main as cli_main

        db = tmp_path / "r.db"
        out_dir = tmp_path / "rz"
        out_dir.mkdir()
        new_zip = out_dir / "mindforge_backup_20991231_235959.zip"

        class _FakeCM:
            def backup(self, output_path=None):
                new_zip.write_bytes(b"valid-zip-backup")
                return {
                    "path": str(new_zip), "size_bytes": 16, "size_mb": 0.0,
                    "memory_count": 0, "encrypted": False, "version": "6.9.27",
                }

            def close(self):
                pass

        monkeypatch.setattr(cli_main, "_get_memory", lambda args: _FakeCM())
        monkeypatch.setattr(
            "mindforge.core.backup_retention.rotate_backups",
            lambda *a, **k: {"success": False, "errors": [{"error": "locked"}], "deleted": [], "kept_count": 1},
        )
        rc = cli_main.cmd_backup(argparse.Namespace(
            db_path=str(db), key_file=None, output=str(new_zip), keep=3))
        captured = capsys.readouterr()
        assert rc == 2 and "轮转" in captured.err
        assert new_zip.exists(), "轮转失败不得损坏或删除本次已成功的新备份"
