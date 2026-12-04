# -*- coding: utf-8 -*-
"""MindForge 本地 Web 控制台（v6.8.0 新增）

只读、零依赖、自包含单页应用（HTML+CSS+JS 全部内联，无 CDN/外链资源）。
通过 REST API 服务（``MindForge serve --api`` 或 ``MindForge dashboard``），
浏览器访问 ``/dashboard`` 即可查看与检索本机记忆库。

安全设计（对照 SECURITY.md 逐条）：

- **数据与壳分离**：HTML 壳不含任何记忆数据（未授权可读性等同根路径
  ``/``——仅暴露项目名与版本号）；所有数据经 ``/api/dashboard`` 与
  ``/api/search`` 拉取，这两个端点始终位于 ``_check_auth`` 之后。
- **XSS 防护双保险**：
  1. 页面 JS 一律 ``textContent`` 构建节点，动态数据永不进 ``innerHTML``；
     记忆内容可含攻击者可控文本（如 URL 连接器抓取的网页），必须在
     数据面上隔离；
  2. 响应下发严格 CSP（``default-src 'none'``，仅放开内联样式/脚本与
     self 连接），即使未来有人改回 innerHTML 也拦住外链脚本注入。
- **只读**：壳与数据端点均只实现 GET；REST 写端点不受影响。
  ``MINDFORGE_READONLY=1`` 时页面顶部显示只读徽标（数据来自
  ``/api/dashboard`` 的 readonly 字段，页面自身无写操作）。
- **认证**：配置 ``MINDFORGE_API_KEY`` 时，页面在收到 401 后弹出密钥
  输入框，密钥存 sessionStorage（关标签页即失效，不落 localStorage），
  后续请求带 Bearer 头；``MINDFORGE_ALLOW_NOAUTH=1`` 的本地单用户场景
  免输入。

页面语言：中文为主（与 CLI 文案一致），版本号由服务端注入。
"""
from __future__ import annotations

import html as _html_mod

# 与 _send_html 一致的下发头（server.py 侧引用同一常量）
DASHBOARD_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)


def _html() -> str:
    """返回静态 HTML 骨架（不含任何运行期数据；版本号占位符替换后下发）。"""
    return r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>MindForge Dashboard</title>
<style>
:root{
  --bg:#0d1117; --panel:#161b22; --panel2:#1c2330; --line:#2d333b;
  --fg:#e6edf3; --dim:#8b949e; --accent:#58a6ff; --green:#3fb950;
  --amber:#d29922; --red:#f85149; --purple:#bc8cff; --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--accent);text-decoration:none}
.wrap{max-width:1080px;margin:0 auto;padding:24px 16px 48px}
header{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-bottom:16px;border-bottom:1px solid var(--line)}
h1{font-size:18px;margin:0;letter-spacing:.3px}
h1 .logo{color:var(--accent)}
.chip{font-family:var(--mono);font-size:12px;padding:2px 8px;border:1px solid var(--line);border-radius:999px;color:var(--dim)}
.chip.ro{color:var(--amber);border-color:var(--amber)}
.chip.actor{color:var(--purple);border-color:var(--purple)}
.chip.enc{color:var(--green);border-color:var(--green)}
.spacer{flex:1}
button{background:var(--panel2);border:1px solid var(--line);color:var(--fg);padding:6px 14px;border-radius:6px;cursor:pointer;font-size:13px}
button:hover{border-color:var(--accent);color:var(--accent)}
input{background:var(--panel);border:1px solid var(--line);color:var(--fg);padding:8px 12px;border-radius:6px;font-size:14px;outline:none}
input:focus{border-color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px 16px}
.card .k{font-size:12px;color:var(--dim);margin-bottom:6px}
.card .v{font-family:var(--mono);font-size:22px;font-weight:600}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:16px;margin:16px 0}
section h2{font-size:14px;margin:0 0 12px;color:var(--dim);font-weight:600;letter-spacing:.5px}
.bar-row{display:flex;align-items:center;gap:10px;margin:6px 0}
.bar-label{width:120px;color:var(--dim);font-size:12px;text-align:right;flex-shrink:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-track{flex:1;height:10px;background:var(--panel2);border-radius:5px;overflow:hidden}
.bar-fill{height:100%;background:var(--accent);border-radius:5px}
.bar-num{width:56px;font-family:var(--mono);font-size:12px;color:var(--dim);flex-shrink:0}
.tags{display:flex;flex-wrap:wrap;gap:8px}
.tag{font-family:var(--mono);font-size:12px;padding:3px 10px;background:var(--panel2);border:1px solid var(--line);border-radius:999px;color:var(--fg)}
.searchbar{display:flex;gap:10px;margin-bottom:12px}
.searchbar input{flex:1}
.mem{border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:10px 0;background:var(--panel2)}
.mem-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
.mem-content{white-space:pre-wrap;word-break:break-word;font-size:13px}
.meta{font-family:var(--mono);font-size:11px;color:var(--dim);padding:1px 7px;border:1px solid var(--line);border-radius:999px}
.meta.cat{color:var(--accent)}
.meta.layer{color:var(--purple)}
.meta.imp{color:var(--amber)}
.meta.pub{color:var(--green)}
.meta.strict{color:var(--red)}
.meta.score{color:var(--green)}
.star{color:var(--amber)}
.err{color:var(--red);font-family:var(--mono);font-size:12px;padding:8px 0}
.empty{color:var(--dim);padding:8px 0;font-size:13px}
#keybox{background:var(--panel);border:1px solid var(--amber);border-radius:8px;padding:16px;margin:16px 0;display:none}
#keybox p{margin:0 0 10px;color:var(--amber);font-size:13px}
.grow{display:flex;gap:10px}
footer{color:var(--dim);font-size:12px;margin-top:28px;text-align:center}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1><span class="logo">&#9678;</span> MindForge Dashboard</h1>
    <span class="chip" id="ver"></span>
    <span class="chip ro" id="ro" hidden>READ-ONLY</span>
    <span class="chip enc" id="enc" hidden>ENCRYPTED</span>
    <span class="chip actor" id="actor"></span>
    <span class="spacer"></span>
    <button id="refresh">&#8635; 刷新</button>
  </header>

  <div id="keybox">
    <p>此库要求认证（MINDFORGE_API_KEY）。输入密钥以加载数据（仅存本标签页 sessionStorage，关闭即失效）。</p>
    <div class="grow">
      <input type="password" id="keyinput" placeholder="API Key" autocomplete="off">
      <button id="keysave">解锁</button>
    </div>
    <p class="err" id="keyerr" hidden></p>
  </div>

  <div id="content" hidden>
    <div class="grid" id="cards"></div>
    <section>
      <h2>层级分布 · LAYER</h2>
      <div id="layers"></div>
    </section>
    <section>
      <h2>隐私分布 · PRIVACY</h2>
      <div id="privacy"></div>
    </section>
    <section>
      <h2>Top 分类 · CATEGORIES</h2>
      <div id="cats"></div>
    </section>
    <section>
      <h2>Top 标签 · TAGS</h2>
      <div class="tags" id="tags"></div>
    </section>
    <section>
      <h2>检索 · SEARCH</h2>
      <div class="searchbar">
        <input id="q" placeholder="搜索记忆后回车…">
        <button id="qbtn">搜索</button>
      </div>
      <div id="results"></div>
    </section>
    <section>
      <h2>最近记忆 · RECENT</h2>
      <div id="recent"></div>
    </section>
  </div>

  <footer>
    <span id="foot"></span>
  </footer>
</div>
<script>
"use strict";
var state = { key: sessionStorage.getItem("mf_key") || "" };

function el(tag, text, cls) {
  var n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}
function $(id) { return document.getElementById(id); }

function fmtBytes(n) {
  if (!n) return "0 B";
  var units = ["B", "KB", "MB", "GB"], i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v : v.toFixed(1)) + " " + units[i];
}
function fmtTime(ts) {
  if (!ts) return "";
  try { return new Date(ts * 1000).toLocaleString(); } catch (e) { return String(ts); }
}

async function api(path) {
  var headers = {};
  if (state.key) headers["Authorization"] = "Bearer " + state.key;
  var r = await fetch(path, { headers: headers });
  if (r.status === 401) {
    $("keybox").style.display = "block";
    $("content").hidden = true;
    throw new Error("需要认证");
  }
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}

function card(k, v) {
  var c = el("div", "", "card");
  c.appendChild(el("div", k, "k"));
  c.appendChild(el("div", v, "v"));
  return c;
}
function barRow(label, num, max, color) {
  var row = el("div", "", "bar-row");
  row.appendChild(el("div", label, "bar-label"));
  var track = el("div", "", "bar-track");
  var fill = el("div", "", "bar-fill");
  var pct = max > 0 ? Math.max(2, Math.round(num * 100 / max)) : 0;
  fill.style.width = pct + "%";
  if (color) fill.style.background = color;
  track.appendChild(fill);
  row.appendChild(track);
  row.appendChild(el("div", String(num), "bar-num"));
  return row;
}
function metaChip(text, cls) { return el("span", text, "meta " + (cls || "")); }

function memCard(m) {
  var d = el("div", "", "mem");
  var head = el("div", "", "mem-head");
  head.appendChild(metaChip(m.category || "general", "cat"));
  if (m.layer) head.appendChild(metaChip(m.layer, "layer"));
  if (m.importance) head.appendChild(metaChip(m.importance, "imp"));
  if (m.privacy) head.appendChild(metaChip(m.privacy, (m.privacy || "").toLowerCase() === "strict" ? "strict" : ((m.privacy || "").toLowerCase() === "public" ? "pub" : "")));
  if (m.starred) head.appendChild(el("span", "★", "star"));
  if (m.created_at) head.appendChild(metaChip(fmtTime(m.created_at)));
  d.appendChild(head);
  d.appendChild(el("div", m.content || "", "mem-content"));
  if (m.tags && m.tags.length) {
    var tags = el("div", "", "tags");
    tags.style.marginTop = "8px";
    m.tags.forEach(function (t) { tags.appendChild(el("span", "#" + t, "tag")); });
    d.appendChild(tags);
  }
  return d;
}

function renderSummary(s) {
  var cards = $("cards");
  cards.textContent = "";
  cards.appendChild(card("记忆总数", s.total));
  cards.appendChild(card("分类数", Object.keys(s.top_categories || {}).length));
  cards.appendChild(card("标签数", Object.keys(s.top_tags || {}).length));
  cards.appendChild(card("星标", s.starred_count));
  cards.appendChild(card("置顶", s.pinned_count));
  cards.appendChild(card("库大小", fmtBytes(s.db_size_bytes)));
  $("enc").hidden = !s.encrypted;

  function fill(id, dict, color) {
    var box = $(id);
    box.textContent = "";
    var entries = Object.keys(dict || {}).map(function (k) { return [k, dict[k]]; });
    if (!entries.length) { box.appendChild(el("div", "（无数据）", "empty")); return; }
    entries.sort(function (a, b) { return b[1] - a[1]; });
    var max = entries[0][1] || 1;
    entries.forEach(function (kv) { box.appendChild(barRow(kv[0], kv[1], max, color)); });
  }
  fill("layers", s.by_layer, "#bc8cff");
  fill("privacy", s.by_privacy, "#3fb950");
  fill("cats", s.top_categories, "#58a6ff");

  var tagbox = $("tags");
  tagbox.textContent = "";
  var tagKeys = Object.keys(s.top_tags || {}).sort(function (a, b) { return s.top_tags[b] - s.top_tags[a]; });
  if (!tagKeys.length) { tagbox.appendChild(el("div", "（无数据）", "empty")); }
  tagKeys.forEach(function (t) { tagbox.appendChild(el("span", "#" + t + " · " + s.top_tags[t], "tag")); });

  var rec = $("recent");
  rec.textContent = "";
  if (!(s.recent || []).length) { rec.appendChild(el("div", "（暂无记忆）", "empty")); }
  (s.recent || []).forEach(function (m) { rec.appendChild(memCard(m)); });
}

async function refresh() {
  try {
    var s = await api("/api/dashboard");
    $("keybox").style.display = "none";
    $("content").hidden = false;
    $("ro").hidden = !s.readonly;
    $("actor").textContent = s.actor ? "actor: " + s.actor : "actor: local";
    renderSummary(s);
  } catch (e) {
    if (String(e.message) !== "需要认证") {
      var box = $("content");
      box.hidden = false;
      box.textContent = "";
      box.appendChild(el("div", "加载失败：" + e.message, "err"));
    }
  }
}

async function doSearch() {
  var q = $("q").value.trim();
  var box = $("results");
  box.textContent = "";
  if (!q) { box.appendChild(el("div", "输入关键词后回车检索", "empty")); return; }
  try {
    var r = await api("/api/search?q=" + encodeURIComponent(q) + "&limit=20&min_relevance=0.1");
    var chunks = r.results || [];
    if (!chunks.length) { box.appendChild(el("div", "（无匹配结果）", "empty")); return; }
    chunks.forEach(function (c) {
      var m = {
        content: c.content,
        category: c.category,
        tags: c.tags || [],
        created_at: null
      };
      var cardEl = memCard(m);
      var head = cardEl.querySelector(".mem-head");
      head.appendChild(metaChip("score " + (c.relevance_score !== undefined ? Number(c.relevance_score).toFixed(3) : "-"), "score"));
      box.appendChild(cardEl);
    });
  } catch (e) {
    if (String(e.message) !== "需要认证") box.appendChild(el("div", "检索失败：" + e.message, "err"));
  }
}

function saveKey() {
  state.key = $("keyinput").value.trim();
  if (state.key) sessionStorage.setItem("mf_key", state.key);
  else sessionStorage.removeItem("mf_key");
  refresh();
}

document.addEventListener("DOMContentLoaded", function () {
  $("ver").textContent = "v" + window.MINDFORGE_VERSION;
  $("foot").textContent = "MindForge v" + window.MINDFORGE_VERSION +
    " · 本地只读控制台 · 数据经 /api/dashboard 与 /api/search（认证后）";
  $("refresh").addEventListener("click", refresh);
  $("qbtn").addEventListener("click", doSearch);
  $("q").addEventListener("keydown", function (ev) { if (ev.key === "Enter") doSearch(); });
  $("keysave").addEventListener("click", saveKey);
  $("keyinput").addEventListener("keydown", function (ev) { if (ev.key === "Enter") saveKey(); });
  refresh();
});
</script>
</body>
</html>"""


def render_dashboard_page(version: str) -> str:
    """渲染控制台页面：静态骨架 + 服务端注入版本号。

    版本号经 ``html.escape`` 转义后写入 ``window.MINDFORGE_VERSION``——
    版本号由服务端唯一真值生成，仍按不可信数据处理，杜绝任何注入面。

    Args:
        version: 服务端唯一真值版本号（mindforge.core.version.__version__）。

    Returns:
        完整 HTML 字符串。
    """
    safe_version = _html_mod.escape(str(version), quote=True)
    bootstrap = (
        "<script>window.MINDFORGE_VERSION = \"%s\";</script>" % safe_version
    )
    skeleton = _html()
    marker = "<script>\n\"use strict\";"
    if marker not in skeleton:
        raise RuntimeError("dashboard 骨架缺少版本引导标记，页面模板损坏")
    return skeleton.replace(marker, bootstrap + "\n<script>\n\"use strict\";", 1)
