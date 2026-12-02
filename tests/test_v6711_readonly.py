"""v6.7.11 契约：MINDFORGE_READONLY 最小权限只读模式。

钉死：
1. 只读开启时 REST 写方法（POST/PUT/DELETE）一律 403，GET 检索保留；
2. 只读关闭（默认）时写方法正常，存量行为不变；
3. 只读开启时 MCP 非白名单工具返回 isError 且不执行副作用，白名单查询可用；
4. MCP 只读白名单 fail-closed（破坏性工具如 gdpr_erase 被拒）。
"""
import json
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request

import pytest


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture()
def api_server():
    from mindforge.api.server import start_api_server
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_ro_test_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    os.environ["MINDFORGE_ALLOW_NOAUTH"] = "1"
    port = _free_port()
    t = threading.Thread(
        target=start_api_server,
        kwargs={"mindforge_instance": mf, "host": "127.0.0.1", "port": port},
        daemon=True,
    )
    t.start()
    time.sleep(1.0)
    yield "http://127.0.0.1:%d" % port, mf
    os.environ.pop("MINDFORGE_ALLOW_NOAUTH", None)
    os.environ.pop("MINDFORGE_READONLY", None)


def _req(base, path, method, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base + path, data=data,
                               headers={"Content-Type": "application/json"},
                               method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def test_readonly_blocks_writes_keeps_reads(api_server):
    base, mf = api_server
    os.environ["MINDFORGE_READONLY"] = "1"
    assert _req(base, "/api/memories", "POST", {"content": "x"}) == 403
    assert _req(base, "/api/memories/whatever", "PUT", {"content": "y"}) == 403
    assert _req(base, "/api/memories/whatever", "DELETE") == 403
    assert _req(base, "/api/search?q=x", "GET") == 200


def test_default_allows_writes(api_server):
    base, mf = api_server
    os.environ.pop("MINDFORGE_READONLY", None)
    assert _req(base, "/api/memories", "POST", {"content": "hello"}) == 201


def test_mcp_readonly_blocks_mutating_allows_reads():
    from mindforge.mcp.server import _handle_tools_call
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_ro_mcp_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    os.environ["MINDFORGE_READONLY"] = "1"
    try:
        add = _handle_tools_call(mf, {"params": {
            "name": "memory_add", "arguments": {"content": "x"}}})
        assert add.get("isError") is True
        search = _handle_tools_call(mf, {"params": {
            "name": "memory_search", "arguments": {"query": "x"}}}, actor="tester")
        assert not search.get("isError")
    finally:
        os.environ.pop("MINDFORGE_READONLY", None)


def test_mcp_readonly_fail_closed_destructive():
    from mindforge.mcp.server import _handle_tools_call
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_ro_mcp2_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    os.environ["MINDFORGE_READONLY"] = "1"
    try:
        erase = _handle_tools_call(mf, {"params": {
            "name": "gdpr_erase", "arguments": {"actor": "a"}}})
        assert erase.get("isError") is True
    finally:
        os.environ.pop("MINDFORGE_READONLY", None)


def test_mcp_default_allows_mutating():
    from mindforge.mcp.server import _handle_tools_call
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_ro_mcp3_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    os.environ.pop("MINDFORGE_READONLY", None)
    add = _handle_tools_call(mf, {"params": {
        "name": "memory_add", "arguments": {"content": "hello"}}})
    assert not add.get("isError")