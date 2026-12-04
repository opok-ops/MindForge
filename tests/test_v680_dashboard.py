# -*- coding: utf-8 -*-
"""v6.8.0 契约：本地 Web 控制台（/dashboard + /api/dashboard）。

钉死：
1. 控制台壳（GET /dashboard）可访问、自包含、不含任何记忆数据；
2. 数据端点 /api/dashboard 需认证（无 Key 且未显式 ALLOW_NOAUTH 时 401）；
3. 聚合数据按 actor 隐私过滤（actor 看不到别人的 PRIVATE 记忆）；
4. 加密库聚合可用且 encrypted 标记为真；
5. readonly 开关反映到数据端点；
6. XSS 双保险：页面骨架无 innerHTML 动态渲染痕迹 + 严格 CSP 下发；
7. 壳的未授权暴露面与根路径 / 对齐（仅版本级元信息，无记忆数据）。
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

    tmp = tempfile.mkdtemp(prefix="mf_dash_test_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    mf.add("User prefers type-hinted Python code",
           category="preferences", tags=["python"])
    mf.add("Meeting with Bob at 3pm", category="work", tags=["meeting"])
    os.environ["MINDFORGE_ALLOW_NOAUTH"] = "1"
    os.environ.pop("MINDFORGE_READONLY", None)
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


def _get(base, path, headers=None):
    r = urllib.request.Request(base + path, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8"), dict(e.headers)


def test_dashboard_shell_served_without_data(api_server):
    base, _mf = api_server
    status, html, headers = _get(base, "/dashboard")
    assert status == 200
    # 自包含骨架特征
    assert "MindForge Dashboard" in html
    assert "window.MINDFORGE_VERSION" in html
    assert "/api/dashboard" in html
    # 壳不含记忆数据（内容只存在于数据端点）
    assert "type-hinted Python" not in html
    assert "Meeting with Bob" not in html


def test_dashboard_shell_csp_headers(api_server):
    base, _mf = api_server
    status, _html, headers = _get(base, "/dashboard")
    assert status == 200
    csp = headers.get("Content-Security-Policy", "")
    assert "default-src 'none'" in csp
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Cache-Control") == "no-store"


def test_dashboard_data_endpoint_requires_auth():
    from mindforge.api.server import start_api_server
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_dash_auth_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    mf.add("alice secret memory", category="diary", privacy="PRIVATE",
           source_agent="alice")
    os.environ.pop("MINDFORGE_ALLOW_NOAUTH", None)
    os.environ["MINDFORGE_API_KEY"] = "k" * 32
    os.environ["MINDFORGE_AGENT_ID"] = "alice"
    port = _free_port()
    t = threading.Thread(
        target=start_api_server,
        kwargs={"mindforge_instance": mf, "host": "127.0.0.1", "port": port},
        daemon=True,
    )
    t.start()
    time.sleep(1.0)
    base = "http://127.0.0.1:%d" % port
    try:
        # 无凭证：数据端点 401，壳可达且不含数据
        code, _body, _h = _get(base, "/api/dashboard")
        assert code == 401
        code, body, _h = _get(base, "/dashboard")
        assert code == 200 and "alice secret memory" not in body
        # 带凭证：服务端回落身份 MINDFORGE_AGENT_ID=alice，
        # PRIVATE 记忆对 owner（source_agent=alice）可见
        code, body, _h = _get(
            base, "/api/dashboard", {"Authorization": "Bearer " + "k" * 32})
        assert code == 200
        data = json.loads(body)
        assert data["total"] == 1
        assert "alice secret memory" in data["recent"][0]["content"]
        assert data["actor"] == "alice"
    finally:
        os.environ.pop("MINDFORGE_API_KEY", None)
        os.environ.pop("MINDFORGE_AGENT_ID", None)
        os.environ["MINDFORGE_ALLOW_NOAUTH"] = "1"


def test_dashboard_summary_shape(api_server):
    base, _mf = api_server
    code, body, _h = _get(base, "/api/dashboard")
    assert code == 200
    data = json.loads(body)
    for key in ("total", "by_layer", "by_privacy", "by_importance",
                "top_categories", "top_tags", "starred_count", "pinned_count",
                "db_size_bytes", "encrypted", "readonly", "recent", "version"):
        assert key in data
    assert data["total"] == 2
    assert data["top_categories"].get("preferences") == 1
    assert data["top_tags"].get("python") == 1
    assert data["encrypted"] is False
    contents = [m["content"] for m in data["recent"]]
    assert any("type-hinted" in c for c in contents)


def test_dashboard_actor_privacy_filter():
    from mindforge.api.server import start_api_server
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_dash_priv_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    mf.add("alice public note", category="shared", privacy="PUBLIC",
           source_agent="alice")
    mf.add("alice private note", category="diary", privacy="PRIVATE",
           source_agent="alice")
    mf.add("bob private note", category="diary", privacy="PRIVATE",
           source_agent="bob")
    # 可信身份透传部署：网关已认证且显式信任 agent 头/参数
    os.environ["MINDFORGE_API_KEY"] = "k" * 32
    os.environ["MINDFORGE_TRUST_AGENT_HEADER"] = "1"
    port = _free_port()
    t = threading.Thread(
        target=start_api_server,
        kwargs={"mindforge_instance": mf, "host": "127.0.0.1", "port": port},
        daemon=True,
    )
    t.start()
    time.sleep(1.0)
    base = "http://127.0.0.1:%d" % port
    auth = {"Authorization": "Bearer " + "k" * 32}
    try:
        # alice 视角：PUBLIC 可见、自己的 PRIVATE 可见、bob 的 PRIVATE 不可见
        code, body, _h = _get(base, "/api/dashboard?agent=alice", auth)
        assert code == 200
        data = json.loads(body)
        assert data["actor"] == "alice"
        assert data["total"] == 2
        blob = json.dumps(data, ensure_ascii=False)
        assert "alice public note" in blob
        assert "alice private note" in blob
        assert "bob private note" not in blob
        # bob 视角：只能看到自己的（+PUBLIC）
        code, body, _h = _get(base, "/api/dashboard?agent=bob", auth)
        data = json.loads(body)
        blob = json.dumps(body, ensure_ascii=False)
        assert data["total"] == 2
        assert "bob private note" in blob
        assert "alice private note" not in blob
    finally:
        os.environ.pop("MINDFORGE_API_KEY", None)
        os.environ.pop("MINDFORGE_TRUST_AGENT_HEADER", None)


def test_dashboard_readonly_flag(api_server):
    base, _mf = api_server
    os.environ["MINDFORGE_READONLY"] = "1"
    code, body, _h = _get(base, "/api/dashboard")
    assert code == 200
    assert json.loads(body)["readonly"] is True


def test_encrypted_store_dashboard_summarizes():
    from mindforge.api.server import start_api_server
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_dash_enc_")
    os.environ["MINDFORGE_PASSWORD"] = "test-encryption-password-123"
    try:
        mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=True)
        mf.init_with_password(os.environ["MINDFORGE_PASSWORD"])
        mf.add("encrypted diary entry", category="diary")
        os.environ["MINDFORGE_ALLOW_NOAUTH"] = "1"
        port = _free_port()
        t = threading.Thread(
            target=start_api_server,
            kwargs={"mindforge_instance": mf, "host": "127.0.0.1",
                    "port": port},
            daemon=True,
        )
        t.start()
        time.sleep(1.0)
        base = "http://127.0.0.1:%d" % port
        code, body, _h = _get(base, "/api/dashboard")
        assert code == 200
        data = json.loads(body)
        assert data["encrypted"] is True
        assert data["total"] == 1
        assert "encrypted diary entry" in data["recent"][0]["content"]
    finally:
        os.environ.pop("MINDFORGE_PASSWORD", None)
        os.environ.pop("MINDFORGE_ALLOW_NOAUTH", None)


def test_dashboard_page_no_innerhtml_rendering():
    """页面骨架不出现「把动态数据喂给 innerHTML」的渲染路径。

    XSS 防线第一层：所有动态内容必须经 textContent。骨架内允许存在
    静态布局，但不得出现 innerHTML 赋值。
    """
    from mindforge.dashboard.page import render_dashboard_page

    html = render_dashboard_page("6.8.0")
    assert "innerHTML" not in html
    assert "document.write" not in html
    assert "eval(" not in html


def test_dashboard_version_escaped():
    from mindforge.dashboard.page import render_dashboard_page

    html = render_dashboard_page('6.8.0"; alert(1); "')
    # 版本号按不可信数据转义，引号无法逃出 bootstrap 字符串
    assert '"; alert(1); "' not in html.replace("&quot;", "").replace(
        "&#x27;", "").replace("&#27;", "")
    assert "alert(1)" in html  # 转义后实体存在，但不可执行
    assert "window.MINDFORGE_VERSION = \"" in html


def test_facade_dashboard_summary_limits():
    from mindforge import MindForge

    tmp = tempfile.mkdtemp(prefix="mf_dash_lim_")
    mf = MindForge(db_path=os.path.join(tmp, "m.db"), encrypted=False)
    for i in range(15):
        mf.add("entry-%02d-with-a-noticeably-long-body" % i, category="bulk")
    s = mf.dashboard_summary(recent_limit=5, preview_chars=10)
    assert len(s["recent"]) == 5
    assert len(s["recent"][0]["content"]) == 10  # 截断生效
    assert s["recent"][0]["content"] == s["recent"][0]["content"][:10]
    # 参数越界钳制
    s2 = mf.dashboard_summary(recent_limit=999, preview_chars=99999)
    assert len(s2["recent"]) <= 50
    mf.close()
