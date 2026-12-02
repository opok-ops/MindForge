"""v6.7.10 契约：`MindForge demo` 60 秒跨会话记忆验证。

钉死四件事：
1. demo 在临时库跑两个独立进程，教一次→新进程召回，退出码 0；
2. 输出包含召回句与结论条（真实 subprocess，非手拼）；
3. 不污染调用方 cwd（临时目录隔离，cwd 不留下 memory.db）；
4. `--help` 列出 demo 子命令（ discoverability ）。
"""
import os
import subprocess
import sys

CLI = [sys.executable, "-m", "mindforge.cli.main"]
TAUGHT = "User's name is Alex. Prefers concise, type-hinted Python."


def _run(args, cwd):
    return subprocess.run(CLI + args, cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=180)


def test_demo_recalls_across_processes(tmp_path):
    proc = _run(["demo"], cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert TAUGHT in proc.stdout
    assert "Still remembered." in proc.stdout
    assert "two separate processes" in proc.stdout


def test_demo_does_not_pollute_cwd(tmp_path):
    before = set(os.listdir(tmp_path))
    proc = _run(["demo"], cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    after = set(os.listdir(tmp_path))
    # 临时库在 TemporaryDirectory 内，cwd不应新增任何 db 文件
    assert after == before, f"demo leaked files into cwd: {after - before}"


def test_demo_listed_in_help(tmp_path):
    proc = _run(["--help"], cwd=str(tmp_path))
    assert proc.returncode == 0
    assert "demo" in proc.stdout


def test_demo_fast_under_60s(tmp_path):
    import time
    t0 = time.monotonic()
    proc = _run(["demo"], cwd=str(tmp_path))
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0, proc.stderr
    assert elapsed < 60, f"demo took {elapsed:.1f}s, must be a 60-second proof"