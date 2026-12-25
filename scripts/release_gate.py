#!/usr/bin/env python3
"""Release CI gate: wait for same-SHA CI runs instead of rejecting queued runs.

背景（v6.9.27 线上故障）：同一 commit 同时推 master 与 tag 时，master CI、tag CI
与 Release workflow 几乎同时触发。旧 release.yml 只过滤已完成（conclusion != null）
的 run，过滤后为空立刻拒绝发布。本脚本改为可单测的轮询门禁：

  a) 任一已完成 run 结论为 success（排除 cancelled/skipped/failure）→ 立即放行；
  b) 尚无 success 但仍有未完成的 run（queued/in_progress/...）→ 继续轮询至 timeout；
  c) run 非空、全部已完成且没有任何 success → 立即拒绝（即使 --force 也不放行红 CI）；
  d) 一个 run 都没有 → empty_grace_seconds 宽限期内继续等，超宽限期按超时处理；
     --force 只豁免「无 run / 超时未出结论」，已完成 failure 始终阻断。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable

FetchFn = Callable[[str, str], "list[dict[str, Any]]"]


def _latest_conclusion(completed: "list[dict[str, Any]]") -> str:
    """从已完成 run 中取最新一条的 conclusion（gh 默认按创建时间倒序返回）。"""
    def _key(item: "dict[str, Any]") -> int:
        try:
            return int(item.get("databaseId") or 0)
        except (TypeError, ValueError):
            return 0

    ordered = sorted(completed, key=_key, reverse=True) if any(
        isinstance(r.get("databaseId"), (int, float)) or str(r.get("databaseId", "")).isdigit()
        for r in completed
    ) else completed
    return str(ordered[0].get("conclusion") or "unknown")


def decide_gate(
    runs: "list[dict[str, Any]]",
    now: float,
    start: float,
    timeout: float,
    empty_grace: float,
    force: bool,
) -> "tuple[str, str]":
    """纯函数判定门禁：返回 ("pass" | "fail" | "wait", reason)。"""
    elapsed = max(0.0, now - start)
    completed = [r for r in runs if r.get("status") == "completed"]
    successes = [r for r in completed if r.get("conclusion") == "success"]
    incomplete = [r for r in runs if r.get("status") != "completed"]

    # (a) 已有成功结论：立即放行，不受同 SHA 其他 tag/PR run 仍在跑的影响。
    if successes:
        return "pass", "success"

    # (b) 还有未完成 run：继续等待，直到超时（--force 只在此豁免超时）。
    if incomplete:
        if elapsed >= timeout:
            if force:
                return (
                    "pass",
                    f"force: timeout after {int(elapsed)}s with "
                    f"{len(incomplete)} CI run(s) still not completed",
                )
            return (
                "fail",
                f"timeout after {int(elapsed)}s: {len(incomplete)} CI run(s) "
                f"still not completed (statuses="
                f"{sorted({str(r.get('status')) for r in incomplete})})",
            )
        return (
            "wait",
            f"{len(incomplete)} CI run(s) not completed yet "
            f"(statuses={sorted({str(r.get('status')) for r in incomplete})})",
        )

    # (c) 全部已完成且无 success：立即拒绝，--force 也不豁免红 CI。
    if completed:
        return "fail", _latest_conclusion(completed)

    # (d) 空列表：宽限期内等待，超宽限期按超时处理（或 force 放行）。
    if elapsed < empty_grace and elapsed < timeout:
        return "wait", f"no CI run found yet (grace {int(empty_grace)}s)"
    if force:
        return (
            "pass",
            f"force: no CI run found after {int(elapsed)}s "
            f"(grace {int(empty_grace)}s)",
        )
    return (
        "fail",
        f"timeout: no CI run found after {int(elapsed)}s "
        f"(empty grace {int(empty_grace)}s)",
    )


def fetch_runs(sha: str, workflow: str = "ci.yml") -> "list[dict[str, Any]]":
    """调用 gh CLI 查询指定 commit 的 workflow runs；失败抛异常交由上层重试。"""
    cmd = [
        "gh", "run", "list",
        f"--workflow={workflow}",
        "--commit", sha,
        "--limit", "50",
        "--json", "conclusion,status,databaseId,headBranch,event",
    ]
    # 继承 os.environ（含 GH_TOKEN / GITHUB_TOKEN），与 release.yml 的 env 兼容。
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"gh run list rc={proc.returncode}: {proc.stderr.strip()[:300]}"
        )
    data = json.loads(proc.stdout.strip() or "[]")
    if not isinstance(data, list):
        raise ValueError(f"gh run list JSON is not a list: {type(data).__name__}")
    return [item for item in data if isinstance(item, dict)]


def run_gate(
    sha: str,
    workflow: str = "ci.yml",
    timeout_seconds: float = 2700.0,
    poll_interval_seconds: float = 30.0,
    empty_grace_seconds: float = 120.0,
    force: bool = False,
    *,
    fetch_fn: FetchFn | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_fetch_errors: int = 5,
) -> int:
    """轮询主流程：返回进程退出码（0 放行 / 1 阻断或持续查询失败）。"""
    fetch = fetch_fn if fetch_fn is not None else fetch_runs
    start = clock()
    fetch_errors = 0
    while True:
        try:
            runs = fetch(sha, workflow)
            fetch_errors = 0
        except Exception as exc:  # gh 网络/鉴权瞬时错误需重试
            fetch_errors += 1
            elapsed = clock() - start
            print(
                f"::warning::查询 CI run 失败（第 {fetch_errors}/{max_fetch_errors} 次）："
                f"{type(exc).__name__}: {str(exc)[:200]}",
                file=sys.stderr,
            )
            if fetch_errors >= max_fetch_errors or elapsed >= timeout_seconds:
                print(f"::error::无法查询同 SHA 的 CI run（{sha}），拒绝发布", file=sys.stderr)
                return 1
            remaining = max(0.0, timeout_seconds - elapsed)
            sleep_fn(min(poll_interval_seconds, remaining))
            continue

        now = clock()
        action, reason = decide_gate(
            runs, now, start, timeout_seconds, empty_grace_seconds, force,
        )
        if action == "pass":
            if reason == "success":
                print(f"CI conclusion for {sha} = success")
            else:
                print(f"::warning::{reason}；按 force_ci_gate=true 放行")
            return 0
        if action == "fail":
            print(f"CI conclusion for {sha} = {reason}")
            print(f"::error::同 SHA 的 CI 门禁未通过（{reason}），拒绝发布", file=sys.stderr)
            return 1

        elapsed = now - start
        remaining = max(0.0, timeout_seconds - elapsed)
        print(f"[release_gate] waiting: {reason} (elapsed={int(elapsed)}s)", flush=True)
        sleep_fn(min(poll_interval_seconds, remaining))


def _parse_args(argv: "list[str] | None" = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gate a release on same-SHA ci.yml runs (polls in-progress runs).",
    )
    parser.add_argument("--sha", required=True, help="commit SHA to check")
    parser.add_argument("--workflow", default="ci.yml", help="workflow file name")
    parser.add_argument("--timeout-seconds", type=float, default=2700.0)
    parser.add_argument("--poll-interval-seconds", type=float, default=30.0)
    parser.add_argument("--empty-grace-seconds", type=float, default=120.0)
    parser.add_argument(
        "--force",
        action="store_true",
        help="only bypass missing runs / poll timeout, never an explicit CI failure",
    )
    return parser.parse_args(argv)


def main(argv: "list[str] | None" = None) -> int:
    args = _parse_args(argv)
    force = bool(args.force) or os.environ.get("FORCE_CI_GATE", "").strip().lower() == "true"
    return run_gate(
        sha=args.sha,
        workflow=args.workflow,
        timeout_seconds=args.timeout_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
        empty_grace_seconds=args.empty_grace_seconds,
        force=force,
    )


if __name__ == "__main__":
    sys.exit(main())
