"""7.0.5 PATCH 边界修复契约：REST 非有限浮点与越界阈值收口。

覆盖：
1. POST /api/experience 拒绝 duration_seconds 的 NaN/±Inf（不再写入库并输出非法 JSON Infinity），
   合法 duration_seconds（含 0、正数）保持 201 且响应可被严格 JSON（allow_nan=False）解析。
2. POST /api/follow-ups/nag 拒绝 interval_hours 的 NaN/±Inf（返回 400），
   保留既有非数字回落 24.0 与有限值（含 0、负值）行为不变。
3. POST /api/compress 拒绝 threshold 的 NaN/±Inf 及 [0,1] 之外的越界值（返回 400），
   合法边界 0.0 与 1.0 保持 200。
"""
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest


def _http(base, method, path, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data,
        headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw, parse_constant=_reject_constant)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        return e.code, json.loads(raw, parse_constant=_reject_constant)


def _reject_constant(value):
    raise ValueError(f"non-finite JSON constant in response: {value}")


@pytest.fixture(scope="module")
def rest_server(tmp_path_factory):
    from mindforge import MindForge
    from mindforge.api.server import start_api_server

    mp = pytest.MonkeyPatch()
    mp.setenv("MINDFORGE_ALLOW_NOAUTH", "1")
    mf = MindForge(db_path=str(tmp_path_factory.mktemp("mf705") / "rest.db"), encrypted=False)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    t = threading.Thread(
        target=start_api_server,
        kwargs={"mindforge_instance": mf, "host": "127.0.0.1", "port": port},
        daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if _http(base, "GET", "/api/health")[0] == 200:
                break
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    else:
        mf.close()
        mp.undo()
        raise AssertionError("REST test server did not start")
    try:
        yield base, mf
    finally:
        mf.close()
        mp.undo()


def test_experience_duration_non_finite_rejected(rest_server):
    base, mf = rest_server
    _, before = _http(base, "GET", "/api/experience/cases")
    n_before = len(before.get("cases", before if isinstance(before, list) else []))
    for bad in ("nan", "inf", "-inf", float("nan"), float("inf")):
        status, body = _http(base, "POST", "/api/experience", {
            "task": "t", "content": "c", "result": "r",
            "duration_seconds": bad})
        assert status == 400, (bad, status, body)
        assert "finite" in body["error"]
    _, after = _http(base, "GET", "/api/experience/cases")
    n_after = len(after.get("cases", after if isinstance(after, list) else []))
    assert n_after == n_before


def test_experience_duration_finite_still_201_strict_json(rest_server):
    base, _ = rest_server
    for val in (0, 1.5):
        status, body = _http(base, "POST", "/api/experience", {
            "task": "valid-task", "content": "c", "result": "r",
            "duration_seconds": val})
        assert status == 201, (status, body)
        assert body["duration_seconds"] == val
        json.dumps(body, allow_nan=False)


def test_nag_interval_non_finite_400_finite_unchanged(rest_server):
    base, _ = rest_server
    for bad in ("nan", "inf", "-inf"):
        status, body = _http(base, "POST", "/api/follow-ups/nag", {"interval_hours": bad})
        assert status == 400, (bad, status, body)
    # 既有非数字回落 24.0 与有限值 0/-5 保持可用（核心测试与调用方已依赖）
    for ok in ("abc", 0, -5, 24.0):
        status, body = _http(base, "POST", "/api/follow-ups/nag", {"interval_hours": ok})
        assert status == 200, (ok, status, body)


def test_compress_threshold_bounds(rest_server):
    base, _ = rest_server
    for bad in ("nan", "inf", float("nan"), float("inf"), -0.1, 1.1, 5.0):
        status, body = _http(base, "POST", "/api/compress", {"threshold": bad, "dry_run": True})
        assert status == 400, (bad, status, body)
    for ok in (0.0, 1.0, 0.75):
        status, body = _http(base, "POST", "/api/compress", {"threshold": ok, "dry_run": True})
        assert status == 200, (ok, status, body)
