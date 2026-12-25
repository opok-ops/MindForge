# -*- coding: utf-8 -*-
"""v6.9.28 恢复密钥真实端到端测试（真实 API + 真实加密 SQLite + 真实 CLI 子进程）。

【重要说明】
Cody 的 `create_key_escrow` / `reset_password_with_recovery_key` 与 Rex 并行开发，
在本 worktree（基于 v6.9.27 730be90）上这两个函数尚不存在。本文件【不使用任何假实现】，
真实调用上述 API；若在 API 未合并的环境运行，会显式整体 skip（待合并后由主理人执行）。
合并 Cody 分支后请运行：
    pytest -p no:cacheprovider tests/test_v6928_key_recovery_e2e.py -v
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from mindforge.core import encryption as _enc
from mindforge.core.encryption import SecurityError

_REPO = Path(__file__).resolve().parents[1]
_HAS_REAL_API = callable(getattr(_enc, "create_key_escrow", None)) and callable(
    getattr(_enc, "reset_password_with_recovery_key", None)
)

pytestmark = pytest.mark.skipif(
    not _HAS_REAL_API,
    reason="待 Cody 的 R8 create_key_escrow / reset_password_with_recovery_key 合并后运行真实 E2E",
)

_OLD_PW = "OldPassword-ForgetMe-123!"
_NEW_PW = "NewPassword-AfterReset-456!"
_THIRD_PW = "ThirdPassword-SecondReset-789!"


def _run_cli(args: list[str], env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = {
        k: v for k, v in os.environ.items()
        if k not in (
            "MINDFORGE_PASSWORD", "MINDFORGE_OLD_PASSWORD", "MINDFORGE_NEW_PASSWORD",
            "MINDFORGE_RECOVERY_KEY",
        )
    }
    env["PYTHONPATH"] = str(_REPO)
    env["PYTHONUTF8"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "mindforge.cli.main", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        input="",
        cwd=str(_REPO),
        env=env,
        timeout=180,
    )


def _create_encrypted_db(db_path: Path, key_path: Path, password: str, secret_text: str):
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    key_path.parent.mkdir(parents=True, exist_ok=True)
    mf = MindForge(config=MemoryConfig(
        db_path=str(db_path), key_file=str(key_path), encrypted=True))
    mf.init_with_password(password)
    mf.add(secret_text, category="preference", tags=["recovery-e2e"])
    mf.add("备份容灾演练标记 dragonfruit-7284", category="ops", tags=["recovery-e2e"])
    mf.close()


def _open_and_verify(db_path: Path, key_path: Path, password: str, expected_text: str) -> None:
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    mf = MindForge(config=MemoryConfig(
        db_path=str(db_path), key_file=str(key_path), encrypted=True))
    mf.init_with_password(password)
    res = mf.search(expected_text, max_results=5)
    found = [c.content for c in res.chunks]
    mf.close()
    assert any(expected_text in c for c in found) or any("dragonfruit-7284" in c for c in found), (
        f"重置后未检索到原加密记忆：expected={expected_text!r}, got={found[:3]}"
    )


def _open_expect_fail(db_path: Path, key_path: Path, password: str) -> None:
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    mf = MindForge(config=MemoryConfig(
        db_path=str(db_path), key_file=str(key_path), encrypted=True))
    try:
        with pytest.raises(SecurityError):
            mf.init_with_password(password)
    finally:
        try:
            mf.close()
        except Exception:
            pass


def _extract_recovery_key(stdout: str) -> str:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith("MFREC1-")]
    assert len(lines) == 1, f"stdout 应恰好有一行 MFREC1- 恢复密钥，实际 {len(lines)}:\n{stdout}"
    rk = lines[0]
    assert stdout.count(rk) == 1, "恢复密钥在 stdout 中只允许出现一次"
    return rk


def test_real_escrow_create_forget_old_pw_reset_and_second_reset(tmp_path):
    """主流程 E2E：create → 遗忘旧口令 → reset-password 新口令 → 旧密失效 → 同密钥二次 reset。"""
    db = tmp_path / "enc.db"
    key_file = tmp_path / ".key"  # 默认 .key，create/reset 均不传 --key-file
    secret_text = "用户最喜欢的秘密水果代号 starfruit-9917"
    _create_encrypted_db(db, key_file, _OLD_PW, secret_text)

    # 1) create（默认 .key 推导，MINDFORGE_PASSWORD env 提供当前口令）
    rc_create = _run_cli(
        ["--db-path", str(db), "key-recovery", "create"],
        env_extra={"MINDFORGE_PASSWORD": _OLD_PW},
    )
    assert rc_create.returncode == 0, f"create 失败:\n{rc_create.stdout}\n{rc_create.stderr}"
    rk = _extract_recovery_key(rc_create.stdout)
    assert _OLD_PW not in (rc_create.stdout + rc_create.stderr)

    escrow_default = Path(f"{key_file}.recovery.json")
    assert escrow_default.is_file(), "默认 escrow 路径应为 <resolved_key>.recovery.json"
    if os.name == "posix":
        mode = stat.S_IMODE(os.stat(escrow_default).st_mode)
        assert mode == 0o600, f"escrow 权限应为 0600，实际 {oct(mode)}"

    # 2) 遗忘旧口令（不再向环境提供任何旧口令），凭恢复密钥重置
    rc_reset = _run_cli(
        ["--db-path", str(db), "key-recovery", "reset-password", "--yes"],
        env_extra={"MINDFORGE_RECOVERY_KEY": rk, "MINDFORGE_NEW_PASSWORD": _NEW_PW},
    )
    assert rc_reset.returncode == 0, f"reset-password 失败:\n{rc_reset.stdout}\n{rc_reset.stderr}"
    assert rk not in (rc_reset.stdout + rc_reset.stderr)
    assert _NEW_PW not in (rc_reset.stdout + rc_reset.stderr)

    # 新口令可打开库且原数据完整，旧口令失效
    _open_and_verify(db, key_file, _NEW_PW, secret_text)
    _open_expect_fail(db, key_file, _OLD_PW)

    # 3) 同一恢复密钥第二次 reset-password（escrow 已在第一次重置中同步更新）
    rc_reset2 = _run_cli(
        ["--db-path", str(db), "key-recovery", "reset-password", "--yes"],
        env_extra={"MINDFORGE_RECOVERY_KEY": rk, "MINDFORGE_NEW_PASSWORD": _THIRD_PW},
    )
    assert rc_reset2.returncode == 0, f"二次 reset-password 失败:\n{rc_reset2.stdout}\n{rc_reset2.stderr}"
    _open_and_verify(db, key_file, _THIRD_PW, secret_text)
    _open_expect_fail(db, key_file, _NEW_PW)


def test_real_custom_paths_wrong_recovery_key_safe_failure_then_success(tmp_path):
    """自定义 --key-file / --escrow-path：错误恢复密钥安全失败（数据仍可被旧口令读），正确密钥成功。"""
    sub = tmp_path / "custom_dir"
    db = sub / "vault.db"
    key_file = sub / "custom.name.key"
    escrow = tmp_path / "escrow_offline" / "vault.recovery.json"
    secret_text = "离线保险库专用口令恢复验证 secret-olive-5566"
    _create_encrypted_db(db, key_file, _OLD_PW, secret_text)

    rc_create = _run_cli(
        ["key-recovery", "create", "--db-path", str(db), "--key-file", str(key_file),
         "--escrow-path", str(escrow)],
        env_extra={"MINDFORGE_PASSWORD": _OLD_PW},
    )
    assert rc_create.returncode == 0, f"{rc_create.stdout}\n{rc_create.stderr}"
    rk = _extract_recovery_key(rc_create.stdout)
    assert escrow.is_file()

    wrong_rk = "MFREC1-WRONG-RECOVERY-KEY-0000000000000000"
    rc_wrong = _run_cli(
        ["--db-path", str(db), "key-recovery", "reset-password", "--yes",
         "--key-file", str(key_file), "--escrow-path", str(escrow)],
        env_extra={"MINDFORGE_RECOVERY_KEY": wrong_rk, "MINDFORGE_NEW_PASSWORD": _NEW_PW},
    )
    assert rc_wrong.returncode != 0, "错误恢复密钥必须返回非 0"
    combined = rc_wrong.stdout + rc_wrong.stderr
    assert wrong_rk not in combined and rk not in combined and _NEW_PW not in combined
    # 失败不破坏原库：旧口令仍能正常打开并读到数据
    _open_and_verify(db, key_file, _OLD_PW, secret_text)

    # 正确恢复密钥重置成功
    rc_ok = _run_cli(
        ["--db-path", str(db), "key-recovery", "reset-password", "--yes",
         "--key-file", str(key_file), "--escrow-path", str(escrow)],
        env_extra={"MINDFORGE_RECOVERY_KEY": rk, "MINDFORGE_NEW_PASSWORD": _NEW_PW},
    )
    assert rc_ok.returncode == 0, f"{rc_ok.stdout}\n{rc_ok.stderr}"
    _open_and_verify(db, key_file, _NEW_PW, secret_text)
    _open_expect_fail(db, key_file, _OLD_PW)
