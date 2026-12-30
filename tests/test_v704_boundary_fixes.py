"""7.0.4 PATCH 边界修复契约：CLI 时间筛选与 REST 非有限浮点/400 校验。"""
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from types import SimpleNamespace

import pytest

from mindforge.api.server import _validate_float_ts
from mindforge.cli import main as cli_main


def test_parse_cli_datetime_z_and_error():
    expected = datetime.fromisoformat("2026-12-01T00:00:00+00:00").timestamp()
    assert cli_main._parse_cli_datetime("2026-12-01T00:00:00Z", "--after") == expected
    assert cli_main._parse_cli_datetime("2026-12-01t00:00:00z", "--after") == expected
    assert cli_main._parse_cli_datetime("2026-12-01", "--before") > 0
    with pytest.raises(ValueError, match="--after 无法解析为时间"):
        cli_main._parse_cli_datetime("not-a-date", "--after")


def test_cli_invalid_date_returns_1_without_opening_db(monkeypatch, capsys):
    def forbidden(args):
        raise AssertionError("invalid date must be rejected before opening MindForge")

    monkeypatch.setattr(cli_main, "_get_memory", forbidden)
    ns = SimpleNamespace(after="bad-date", before=None)
    assert cli_main.cmd_list(ns) == 1
    assert cli_main.cmd_batch_delete(ns) == 1
    assert "--after" in capsys.readouterr().out


def test_cmd_batch_delete_preview_closes_cm(monkeypatch):
    calls = {}

    class FakeCM:
        closed = False

        def list(self, **kw):
            calls.update(kw)
            return []

        def close(self):
            self.closed = True

    cm = FakeCM()
    monkeypatch.setattr(cli_main, "_get_memory", lambda args: cm)
    ns = SimpleNamespace(
        after="2026-12-01T00:00:00Z", before=None, category=None, layer=None,
        starred=False, unstarred=False, force=False, hard=False,
    )
    assert cli_main.cmd_batch_delete(ns) == 1
    assert cm.closed is True
    assert calls["created_after"] == datetime.fromisoformat(
        "2026-12-01T00:00:00+00:00").timestamp()


def test_validate_float_ts_rejects_non_finite():
    for bad in (float("nan"), float("inf"), float("-inf"), "nan", "inf", "-Infinity"):
        with pytest.raises(ValueError):
            _validate_float_ts(bad)
    assert _validate_float_ts("0") == 0.0
    assert _validate_float_ts(123.5) == 123.5


def _http(base, method, path, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{base}{path}", data=data,
        headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_rest_non_finite_and_due_at_400(tmp_path, monkeypatch):
    from mindforge import MindForge
    from mindforge.api.server import start_api_server

    monkeypatch.setenv("MINDFORGE_ALLOW_NOAUTH", "1")
    mf = MindForge(db_path=str(tmp_path / "rest.db"), encrypted=False)
    try:
        entry = mf.add("follow me", category="fact")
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
        while True:
            try:
                code, _ = _http(base, "GET", "/api/health")
                if code == 200:
                    break
            except OSError:
                pass
            if time.time() > deadline:
                raise AssertionError("REST test server did not start")
            time.sleep(0.2)

        assert _http(base, "POST", "/api/memories", {
            "content": "x", "valid_from": "nan"})[0] == 400
        assert _http(base, "POST", "/api/memories", {
            "content": "x", "valid_to": float("inf")})[0] == 400
        assert _http(base, "GET", "/api/valid-at?ts=nan")[0] == 400
        assert _http(base, "GET", "/api/valid-at?ts=inf")[0] == 400
        assert _http(base, "POST", "/api/follow-ups", {
            "memory_id": entry.id, "due_at": "not-a-number"})[0] == 400
        assert _http(base, "POST", "/api/follow-ups", {
            "memory_id": entry.id, "due_at": "nan"})[0] == 400
        ok, body = _http(base, "POST", "/api/follow-ups", {
            "memory_id": entry.id, "due_at": 2000000000})
        assert ok == 200 and body.get("success") is True, (ok, body)
    finally:
        mf.close()
