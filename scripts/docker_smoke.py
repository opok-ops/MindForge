#!/usr/bin/env python3
"""Real Docker smoke checks for the MindForge image (stdlib only, Python 3.10+).

在 GitHub Actions `ubuntu-latest`（自带 Docker）上验证：
  A. 镜像元数据：非 root USER、有效 HEALTHCHECK（非 NONE）；
  B. 非 root 运行与 /data 可写（默认无挂载 + 独立 named volume 各测一次）及
     `MindForge-mcp --help` 可执行；
  C. 真实 MCP stdio 握手（Content-Length 帧）：initialize → initialized → tools/list，
     断言 90 个工具且无 JSON-RPC error；用 --name + finally `docker rm -f` 兜底清理。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable

EXPECTED_TOOLS = 90
PROBE_CODE = (
    "import os; "
    "assert os.getuid() != 0, 'must run as non-root'; "
    "open('/data/.probe', 'w').write('1'); "
    "os.remove('/data/.probe'); "
    "print('DOCKER_NONROOT_OK')"
)


class SmokeError(RuntimeError):
    """冒烟检查失败。"""


class DockerRunner:
    """子进程调用层（单测可注入 fake runner 替换 run / run_stdio）。"""

    def run(self, args: "list[str]", timeout: float = 60.0) -> "tuple[int, str, str]":
        proc = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def run_stdio(
        self, args: "list[str]", payload: bytes, timeout: float = 60.0,
    ) -> "tuple[int, bytes, bytes, bool]":
        proc = subprocess.Popen(
            ["docker", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            out, err = proc.communicate(input=payload, timeout=timeout)
            rc = proc.returncode if proc.returncode is not None else -1
            return rc, out or b"", err or b"", False
        except subprocess.TimeoutExpired:
            # MCP server 若未随 EOF 退出，杀掉客户端进程（容器由 finally docker rm -f 清理）。
            proc.kill()
            out, err = proc.communicate()
            rc = proc.returncode if proc.returncode is not None else -9
            return rc, out or b"", err or b"", True


def _frame_message(payload: "dict[str, Any]") -> bytes:
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def build_handshake_payload() -> bytes:
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "docker-smoke", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    return b"".join(_frame_message(m) for m in messages)


def parse_mcp_output(raw: bytes) -> "list[dict[str, Any]]":
    """解析 Content-Length 帧（兼容夹杂纯 JSON 行的输出），返回消息列表。"""
    messages: "list[dict[str, Any]]" = []
    pos, n = 0, len(raw)
    while pos < n:
        while pos < n and raw[pos] in (0x20, 0x09, 0x0A, 0x0D):
            pos += 1
        if pos >= n:
            break
        if raw[pos:pos + 15].lower() == b"content-length:":
            crlf_end = raw.find(b"\r\n\r\n", pos)
            lf_end = raw.find(b"\n\n", pos)
            if crlf_end != -1 and (lf_end == -1 or crlf_end <= lf_end):
                end, sep_len = crlf_end, 4
            elif lf_end != -1:
                end, sep_len = lf_end, 2
            else:
                break
            header = raw[pos:end].decode("ascii", errors="replace")
            length = -1
            for line in header.splitlines():
                if ":" in line:
                    key, val = line.split(":", 1)
                    if key.strip().lower() == "content-length":
                        try:
                            length = int(val.strip())
                        except ValueError:
                            length = -1
            body_start = end + sep_len
            if length < 0:
                pos = body_start
                continue
            body = raw[body_start:body_start + length]
            pos = body_start + length
            if len(body) == length:
                try:
                    obj = json.loads(body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict):
                    messages.append(obj)
        else:
            nl = raw.find(b"\n", pos)
            line = raw[pos:] if nl == -1 else raw[pos:nl]
            pos = n if nl == -1 else nl + 1
            stripped = line.strip()
            if stripped.startswith(b"{"):
                try:
                    obj = json.loads(stripped.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict):
                    messages.append(obj)
    return messages


def check_image_metadata(image: str, runner: DockerRunner) -> None:
    rc, out, err = runner.run(["image", "inspect", image], timeout=30.0)
    if rc != 0:
        raise SmokeError(f"docker image inspect failed rc={rc}: {err.strip()[:300]}")
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise SmokeError(f"docker image inspect returned invalid JSON: {exc}") from exc
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise SmokeError("docker image inspect returned empty/unexpected JSON")
    cfg = data[0].get("Config") or {}
    user = str(cfg.get("User") or "").strip()
    user_name = user.split(":", 1)[0]
    if not user or user_name in ("0", "root"):
        raise SmokeError(f"image Config.User must be non-root, got {user!r}")
    hc = cfg.get("Healthcheck")
    test = hc.get("Test") if isinstance(hc, dict) else None
    if not isinstance(test, list) or not test or test[0] == "NONE":
        raise SmokeError(f"image Config.Healthcheck missing or disabled: {hc!r}")
    print(f"DOCKER_META_OK user={user} healthcheck={test[0]}")


def _check_probe(image: str, mount_args: "list[str]", label: str, runner: DockerRunner) -> None:
    # Dockerfile 的 ENTRYPOINT 是 MindForge-mcp，必须 --entrypoint python 覆盖入口，
    # 否则 `python -c ...` 会被当成 MindForge-mcp 的命令行参数。
    args = ["run", "--rm", "--entrypoint", "python", *mount_args, image, "-c", PROBE_CODE]
    rc, out, err = runner.run(args, timeout=60.0)
    if rc != 0 or "DOCKER_NONROOT_OK" not in out:
        raise SmokeError(
            f"non-root /data write probe failed ({label}) rc={rc}: "
            f"{err.strip()[-300:]} {out.strip()[-200:]}"
        )
    print(f"DOCKER_NONROOT_OK ({label})")


def check_nonroot_and_data(image: str, runner: DockerRunner, tag: str) -> None:
    _check_probe(image, [], "default-no-mount", runner)
    vol = f"mf-smoke-{tag}"
    try:
        _check_probe(image, ["-v", f"{vol}:/data"], f"volume:{vol}", runner)
    finally:
        try:
            vrc, _, verr = runner.run(["volume", "rm", "-f", vol], timeout=30.0)
            if vrc != 0:
                print(f"::warning::volume cleanup failed for {vol}: {verr[:200]}", file=sys.stderr)
        except Exception as exc:  # 清理失败不掩盖主异常，但需告警
            print(f"::warning::volume cleanup exception for {vol}: {exc}", file=sys.stderr)
    rc, _, err = runner.run(
        ["run", "--rm", "--entrypoint", "MindForge-mcp", image, "--help"], timeout=30.0,
    )
    if rc != 0:
        raise SmokeError(f"MindForge-mcp --help failed rc={rc}: {err.strip()[-300:]}")
    print("DOCKER_ENTRYPOINT_OK MindForge-mcp --help rc=0")


def check_mcp_stdio(image: str, runner: DockerRunner, name: str) -> None:
    args = [
        "run", "-i", "--rm", "--name", name,
        "-e", "MINDFORGE_EMBEDDING_BACKEND=none",
        image,
    ]
    try:
        _rc, out, err, timed_out = runner.run_stdio(
            args, build_handshake_payload(), timeout=60.0,
        )
    finally:
        # 无论握手成功、失败还是超时，都按唯一容器名兜底清理，避免僵尸容器。
        try:
            runner.run(["rm", "-f", name], timeout=30.0)
        except Exception as exc:
            print(f"::warning::container cleanup exception for {name}: {exc}", file=sys.stderr)

    messages = parse_mcp_output(out)
    errs = [m.get("error") for m in messages if m.get("error") is not None]
    if errs:
        raise SmokeError(f"MCP stdio returned JSON-RPC error: {errs!r}")
    init = next((m for m in messages if m.get("id") == 1), None)
    init_res = init.get("result") if isinstance(init, dict) else None
    if not isinstance(init_res, dict) or not init_res:
        raise SmokeError(f"missing initialize result (id=1); got {len(messages)} frames")
    tl = next((m for m in messages if m.get("id") == 2), None)
    tl_res = tl.get("result") if isinstance(tl, dict) else None
    tools = tl_res.get("tools") if isinstance(tl_res, dict) else None
    if not isinstance(tools, list) or len(tools) != EXPECTED_TOOLS:
        got = len(tools) if isinstance(tools, list) else type(tools).__name__
        raise SmokeError(f"tools/list expected {EXPECTED_TOOLS} tools, got {got}")
    if timed_out:
        print(f"::warning::MCP container did not exit on stdin EOF within 60s; terminated and cleaned ({err[-120:]!r})")
    print(f"DOCKER_MCP_HANDSHAKE_OK initialize OK, tools={len(tools)}")


def run_smoke(
    image: str,
    runner: DockerRunner | None = None,
    total_timeout: float = 300.0,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    r = runner if runner is not None else DockerRunner()
    start = clock()
    suffix = f"{os.getpid()}-{time.time_ns() % 1_000_000_000}"

    def guard(label: str) -> None:
        if clock() - start >= total_timeout:
            raise SmokeError(f"docker smoke exceeded total timeout ({total_timeout}s) before {label}")

    guard("image metadata")
    check_image_metadata(image, r)
    guard("non-root probes")
    check_nonroot_and_data(image, r, suffix)
    guard("MCP stdio handshake")
    check_mcp_stdio(image, r, f"mf-smoke-mcp-{suffix}")


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", nargs="?", default="mindforge:ci", help="image tag (default: mindforge:ci)")
    parser.add_argument("--total-timeout", type=float, default=300.0, help="total smoke budget in seconds")
    args = parser.parse_args(argv)
    try:
        run_smoke(args.image, total_timeout=args.total_timeout)
    except SmokeError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as exc:
        print(f"::error::docker command timed out: {exc}", file=sys.stderr)
        return 1
    print("DOCKER_SMOKE_ALL_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
