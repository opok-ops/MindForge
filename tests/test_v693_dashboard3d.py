# -*- coding: utf-8 -*-
"""v6.9.3 三维可视化预览（/dashboard/3d + /api/dashboard3d）契约测试。

覆盖：
1. facade dashboard_3d_snapshot：节点/关联/事件增量、隐私过滤、参数夹取；
2. REST：/dashboard/3d 壳免认证但无数据、/api/dashboard3d 认证后返回；
3. 页面壳安全属性：无记忆数据、textContent-only（无 innerHTML）、无外链。
"""
import json
import re
import threading
import time
import urllib.request

import pytest

from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig
from mindforge.dashboard.page3d import render_dashboard3d_page


@pytest.fixture()
def mf(tmp_path):
    m = MindForge(config=MemoryConfig(
        db_path=str(tmp_path / "d3.db"), encrypted=False))
    yield m
    m.close()


def _seed(mf):
    a = mf.add("apples are fruit", tags=["fruit"], category="food")
    b = mf.add("bananas are yellow", tags=["fruit"], category="food")
    c = mf.add("standup at 3pm", category="work")
    mf.link_memories(a.id, b.id)
    mf.get(a.id)
    mf.search("apples")
    return a, b, c


class TestFacadeSnapshot:
    def test_nodes_links_events(self, mf):
        _seed(mf)
        snap = mf.dashboard_3d_snapshot()
        assert snap["total"] == 3
        assert len(snap["nodes"]) == 3
        assert len(snap["links"]) == 1
        assert {n["layer"] for n in snap["nodes"]} == {"short_term"}
        assert snap["by_layer"] == {"short_term": 3}
        node = next(n for n in snap["nodes"] if n["preview"].startswith("apples"))
        assert node["access_count"] >= 1 and node["importance"] == 2
        actions = {e["action"] for e in snap["events"]}
        # 注意：get 未必写审计（实现允许）；add/search 是确定写审计的动作
        assert {"add", "search"} <= actions

    def test_incremental_events_by_since(self, mf):
        _seed(mf)
        snap = mf.dashboard_3d_snapshot()
        last_ts = max(e["ts"] for e in snap["events"])
        time.sleep(0.02)
        mf.add("fresh memory arrives")
        inc = mf.dashboard_3d_snapshot(event_since=last_ts)
        assert all(e["ts"] > last_ts - 1e-6 for e in inc["events"])
        assert "add" in {e["action"] for e in inc["events"]}

    def test_links_only_between_visible_nodes(self, mf):
        a, b, _ = _seed(mf)
        mf.delete(b.id)
        snap = mf.dashboard_3d_snapshot()
        ids = {n["id"] for n in snap["nodes"]}
        assert b.id not in ids
        for lk in snap["links"]:
            assert lk["s"] in ids and lk["t"] in ids

    def test_param_clamping(self, mf):
        _seed(mf)
        snap = mf.dashboard_3d_snapshot(node_limit=0, link_limit=-5,
                                        event_limit=10**9, preview_chars=10**6)
        # node_limit=0 与 REST _safe_int 同口径夹到 1（下限保护）
        assert snap["total"] == 1
        for n in snap["nodes"]:
            assert len(n["preview"]) <= 200

    def test_actor_privacy_filter(self, mf):
        _seed(mf)
        snap = mf.dashboard_3d_snapshot(actor="nobody")
        assert snap["total"] == 0 and snap["nodes"] == []


class TestRestSurface:
    @pytest.fixture()
    def server(self, mf, monkeypatch):
        from mindforge.api.server import BoundedThreadingHTTPServer, MindForgeAPIHandler
        monkeypatch.setenv("MINDFORGE_ALLOW_NOAUTH", "1")
        monkeypatch.delenv("MINDFORGE_API_KEY", raising=False)
        _seed(mf)

        class Handler(MindForgeAPIHandler):
            mindforge = mf

        with BoundedThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{httpd.server_port}"
            finally:
                httpd.shutdown()
                thread.join()

    def test_shell_served_without_data(self, server):
        with urllib.request.urlopen(server + "/dashboard/3d", timeout=10) as r:
            body = r.read().decode()
        assert r.status == 200
        assert "canvas" in body
        assert "apples" not in body  # 壳不含记忆数据

    def test_snapshot_endpoint(self, server):
        with urllib.request.urlopen(
                server + "/api/dashboard3d?node_limit=2", timeout=10) as r:
            snap = json.loads(r.read())
        assert snap["total"] == 2
        assert snap["version"]

    def test_bad_params_clamped_not_500(self, server):
        with urllib.request.urlopen(
                server + "/api/dashboard3d?node_limit=abc&event_since=-9",
                timeout=10) as r:
            assert r.status == 200


class TestShellSecurity:
    def test_no_outer_links_no_innerhtml(self):
        page = render_dashboard3d_page("6.9.3-test")
        assert not re.search(r'(src|href)\s*=\s*["\']https?://', page)
        assert "innerHTML" not in page
        assert "document.write" not in page

    def test_version_escaped(self):
        page = render_dashboard3d_page('6.9.3"><script>')
        assert "<script>" not in page.split('var VERSION')[1].split(";")[0]

    def test_version_spots_single(self):
        page = render_dashboard3d_page("6.9.3")
        assert page.count('"__VERSION__"') == 0
        assert page.count('var VERSION = "6.9.3"') == 1
