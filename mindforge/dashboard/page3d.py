# -*- coding: utf-8 -*-
"""MindForge 三维可视化预览（v6.9.3 新增）

``/dashboard/3d`` —— 记忆库的 3D 实时预览：记忆是星点、关联是连线、
审计事件是脉冲。安全模型与 ``/dashboard`` 控制台完全一致：

- **数据与壳分离**：HTML 壳不含任何记忆数据；所有数据经
  ``/api/dashboard3d``（认证后）拉取，页面 2s 轮询 ``since`` 增量事件。
- **XSS 防护双保险**：动态数据一律 ``textContent`` 构建（tooltip、
  事件流、图例），永不进 ``innerHTML``；CSP ``default-src 'none'``。
- **零依赖 3D**：不引 three.js / WebGL 外链——Canvas 2D + 手写透视
  投影（约 60 行），旋转/缩放/拾取全部本地计算，符合仓库零依赖约定。
- **只读**：壳与数据端点均只实现 GET。

三维布局（确定性，无随机）：
- 半径环 = 记忆层级（sensory 内环 → permanent 外环）；
- 角度 = category 扇区 + id 哈希抖动（向日葵分布）；
- 高度 = 重要性（LOW 贴地 → CRITICAL 最高）；
- 点大小 = log(access_count) + 常数；星标记忆加亮描边。

"工作时"实时感：审计事件（add / search / get / delete / evolve …）
触发对应记忆节点的涟漪脉冲；search 事件在顶部横幅显示查询词。
"""
from __future__ import annotations

from mindforge.dashboard.page import DASHBOARD_CSP  # re-export 供 server 使用

__all__ = ["render_dashboard3d_page", "DASHBOARD_CSP"]


def _html() -> str:
    return r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>MindForge 3D Preview</title>
<style>
:root{
  --bg:#090d13; --panel:#11161f; --line:#243040; --fg:#e6edf3; --dim:#7d8896;
  --accent:#58a6ff; --green:#3fb950; --amber:#d29922; --red:#f85149;
  --purple:#bc8cff; --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--fg);font:14px/1.5 var(--mono);overflow:hidden}
#stage{position:fixed;inset:0;cursor:grab}
#stage.drag{cursor:grabbing}
#hud{position:fixed;top:12px;left:12px;background:rgba(17,22,31,.92);border:1px solid var(--line);
     border-radius:8px;padding:10px 14px;min-width:250px}
#hud h1{font-size:13px;font-weight:600;letter-spacing:.4px}
#hud .sub{color:var(--dim);font-size:11px;margin-top:2px}
#legend{position:fixed;bottom:12px;left:12px;background:rgba(17,22,31,.92);border:1px solid var(--line);
        border-radius:8px;padding:8px 12px;font-size:11px}
#legend .row{display:flex;align-items:center;gap:6px;margin:3px 0}
#legend .dot{width:9px;height:9px;border-radius:50%;display:inline-block}
#feed{position:fixed;top:12px;right:12px;width:270px;max-height:40vh;overflow:auto;
      background:rgba(17,22,31,.92);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:11px}
#feed .ev{margin:3px 0;color:var(--dim)}
#feed .ev b{color:var(--fg);font-weight:600}
#banner{position:fixed;top:12px;left:50%;transform:translateX(-50%);background:rgba(88,166,255,.15);
        border:1px solid var(--accent);border-radius:8px;padding:6px 16px;font-size:12px;display:none;max-width:60vw}
#tip{position:fixed;display:none;background:var(--panel);border:1px solid var(--line);border-radius:6px;
     padding:8px 10px;font-size:11px;max-width:320px;pointer-events:none;z-index:5}
#tip .cat{color:var(--accent)} #tip .meta{color:var(--dim)}
.badge{display:inline-block;border:1px solid var(--line);border-radius:4px;padding:0 6px;
       font-size:10px;color:var(--dim);margin-left:6px}
.badge.enc{border-color:var(--green);color:var(--green)}
.badge.ro{border-color:var(--amber);color:var(--amber)}
</style>
</head>
<body>
<canvas id="stage"></canvas>
<div id="hud"><h1>MindForge 3D</h1><div class="sub" id="stats">加载中…</div></div>
<div id="banner"></div>
<div id="legend"></div>
<div id="feed"><div style="color:var(--dim)">事件流（审计日志）</div><div id="evlist"></div></div>
<div id="tip"></div>
<script>
"use strict";
var VERSION = "__VERSION__";
var LAYER_COLORS = {
  "sensory":    "#8b949e",
  "short_term": "#58a6ff",
  "long_term":  "#3fb950",
  "permanent":  "#bc8cff"
};
var LAYER_ORDER = ["sensory", "short_term", "long_term", "permanent"];
var LAYER_RADIUS = {"sensory": 130, "short_term": 260, "long_term": 400, "permanent": 540};
var ACTION_COLORS = {
  "add": "#3fb950", "search": "#58a6ff", "get": "#58a6ff",
  "update": "#d29922", "delete": "#f85149", "evolve": "#bc8cff"
};
var nodes = [], links = [], nodeById = {};
var lastEventTs = 0, pulses = [], feedMax = 24;
var yaw = 0.6, pitch = 0.35, dist = 1500, autoSpin = true;
var dragging = false, lastX = 0, lastY = 0;
var canvas = document.getElementById("stage");
var ctx = canvas.getContext("2d");
var tip = document.getElementById("tip");

function textOf(el, t) { el.textContent = t; }
function el(tag, text, cls) {
  var n = document.createElement(tag);
  if (text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}

/* ---- 数据 ---- */
function headers() {
  var h = {};
  var k = sessionStorage.getItem("mf_key");
  if (k) h["Authorization"] = "Bearer " + k;
  return h;
}
async function api(path) {
  var r = await fetch(path, { headers: headers() });
  if (r.status === 401) { askKey(); throw new Error("unauthorized"); }
  if (!r.ok) throw new Error("http " + r.status);
  return r.json();
}
function askKey() {
  var k = prompt("MindForge API Key（MINDFORGE_API_KEY；本地免认证环境留空取消）");
  if (k !== null) { sessionStorage.setItem("mf_key", k); boot(); }
}

function hash(s) {
  var h = 2166136261;
  for (var i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return (h >>> 0) / 4294967295;
}
function importanceHeight(rank) { return (rank - 2.5) * 90; }

function positionAll() {
  var sector = {};
  nodes.forEach(function (n) {
    if (!(n.category in sector)) sector[n.category] = Object.keys(sector).length;
  });
  var sectorCount = Math.max(1, Object.keys(sector).length);
  nodes.forEach(function (n) {
    var ring = LAYER_RADIUS[n.layer] !== undefined ? LAYER_RADIUS[n.layer] : 300;
    var sectorAngle = (sector[n.category] / sectorCount) * Math.PI * 2;
    var jitter = (hash(n.id) - 0.5) * (Math.PI * 2 / sectorCount) * 0.9;
    var jitterR = (hash(n.id + "r") - 0.5) * 70;
    var a = sectorAngle + jitter;
    n.x = Math.cos(a) * (ring + jitterR);
    n.z = Math.sin(a) * (ring + jitterR);
    n.y = importanceHeight(n.importance || 2);
    n.r = 2.2 + Math.log((n.access_count || 0) + 1) * 1.6 + (n.importance || 2) * 0.5;
    nodeById[n.id] = n;
  });
}

function applySnapshot(snap) {
  nodes = snap.nodes || [];
  links = snap.links || [];
  positionAll();
  var stats = document.getElementById("stats");
  var parts = [snap.total + " 条记忆", (snap.links || []).length + " 条关联"];
  if (snap.encrypted) parts.push("已加密");
  if (snap.readonly) parts.push("只读");
  textOf(stats, parts.join(" · ") + " · v" + VERSION);
  renderLegend(snap.by_layer || {});
}

function renderLegend(byLayer) {
  var box = document.getElementById("legend");
  box.textContent = "";
  box.appendChild(el("div", null, null)).style.fontWeight = "600";
  box.firstChild.textContent = "层级图例（内环→外环）";
  LAYER_ORDER.forEach(function (l) {
    var row = el("div", null, "row");
    var dot = el("span", null, "dot");
    dot.style.background = LAYER_COLORS[l];
    row.appendChild(dot);
    row.appendChild(el("span", l + " · " + (byLayer[l] || 0)));
    box.appendChild(row);
  });
}

/* ---- 事件轮询（“工作时”的脉冲） ---- */
async function pollEvents() {
  try {
    var s = await api("/api/dashboard3d?node_limit=1&event_since=" + lastEventTs);
    var evs = (s.events || []).slice().reverse();
    evs.forEach(function (ev) {
      if (ev.ts <= lastEventTs) return;
      lastEventTs = ev.ts;
      handleEvent(ev);
    });
  } catch (e) { /* 静默：下一轮重试 */ }
}
function handleEvent(ev) {
  var feed = document.getElementById("evlist");
  var row = el("div", null, "ev");
  var color = ACTION_COLORS[ev.action] || "#7d8896";
  var t = new Date(ev.ts * 1000).toTimeString().slice(0, 8);
  row.appendChild(el("span", "[" + t + "] "));
  var tag = el("b", ev.action);
  tag.style.color = color;
  row.appendChild(tag);
  if (ev.query) row.appendChild(el("span", " “" + ev.query + "”"));
  else if (ev.memory_id && nodeById[ev.memory_id])
    row.appendChild(el("span", " " + (nodeById[ev.memory_id].preview || "").slice(0, 30)));
  feed.insertBefore(row, feed.firstChild);
  while (feed.childNodes.length > feedMax) feed.removeChild(feed.lastChild);
  if (ev.memory_id && nodeById[ev.memory_id]) pulses.push({ id: ev.memory_id, t0: Date.now() });
  if (ev.action === "search" && ev.query) {
    var b = document.getElementById("banner");
    textOf(b, "🔎 检索 “" + ev.query + "”");
    b.style.display = "block";
    clearTimeout(b._t); b._t = setTimeout(function () { b.style.display = "none"; }, 2500);
  }
}

/* ---- 3D 投影（Canvas 2D 手写透视） ---- */
function resize() {
  canvas.width = window.innerWidth; canvas.height = window.innerHeight;
}
window.addEventListener("resize", resize);

function project(x, y, z) {
  var cy = Math.cos(yaw), sy = Math.sin(yaw);
  var cp = Math.cos(pitch), sp = Math.sin(pitch);
  var x1 = x * cy - z * sy;
  var z1 = x * sy + z * cy;
  var y1 = y * cp - z1 * sp;
  var z2 = y * sp + z1 * cp;
  var d = dist - z2;
  if (d < 60) d = 60;
  var f = dist / d;
  return {
    sx: canvas.width / 2 + x1 * f,
    sy: canvas.height / 2 - y1 * f,
    f: f, depth: z2
  };
}

function draw() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (autoSpin && !dragging) yaw += 0.0022;
  var pts = [];
  nodes.forEach(function (n) {
    var p = project(n.x, n.y, n.z);
    p.node = n;
    pts.push(p);
  });
  pts.sort(function (a, b) { return b.depth - a.depth; });

  /* 地面参考环 */
  ctx.strokeStyle = "rgba(36,48,64,.8)";
  LAYER_ORDER.forEach(function (l) {
    var r = LAYER_RADIUS[l];
    ctx.beginPath();
    for (var a = 0; a <= 64; a++) {
      var p = project(Math.cos(a / 64 * Math.PI * 2) * r, 0, Math.sin(a / 64 * Math.PI * 2) * r);
      if (a === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
    }
    ctx.stroke();
  });

  /* 关联边 */
  ctx.lineWidth = 1;
  links.forEach(function (lk) {
    var a = nodeById[lk.s], b = nodeById[lk.t];
    if (!a || !b) return;
    var pa = project(a.x, a.y, a.z), pb = project(b.x, b.y, b.z);
    ctx.strokeStyle = "rgba(88,166,255,.25)";
    ctx.beginPath(); ctx.moveTo(pa.sx, pa.sy); ctx.lineTo(pb.sx, pb.sy); ctx.stroke();
  });

  /* 节点（远→近绘制） */
  pts.forEach(function (p) {
    var n = p.node;
    var c = LAYER_COLORS[n.layer] || "#8b949e";
    var alpha = Math.max(0.25, Math.min(1, 1.2 - p.depth / 1500));
    ctx.globalAlpha = alpha;
    if (n.starred) {
      ctx.strokeStyle = "#d29922"; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, p.node.r * p.f + 3, 0, 7); ctx.stroke();
    }
    ctx.fillStyle = c;
    ctx.beginPath(); ctx.arc(p.sx, p.sy, Math.max(1, n.r * p.f), 0, 7); ctx.fill();
    ctx.globalAlpha = 1;
  });

  /* 事件脉冲涟漪 */
  var now = Date.now();
  pulses = pulses.filter(function (pu) { return now - pu.t0 < 1400 && nodeById[pu.id]; });
  pulses.forEach(function (pu) {
    var n = nodeById[pu.id];
    var k = (now - pu.t0) / 1400;
    var p = project(n.x, n.y, n.z);
    ctx.globalAlpha = 1 - k;
    ctx.strokeStyle = ACTION_COLORS[lastActionOf(pu)] || "#58a6ff";
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(p.sx, p.sy, (n.r + 3) * p.f + k * 26, 0, 7); ctx.stroke();
    ctx.globalAlpha = 1;
  });

  requestAnimationFrame(draw);
}
var lastActions = {};   /* pulse id → action color */
function lastActionOf(pu) { return lastActions[pu.id]; }

/* ---- 交互 ---- */
canvas.addEventListener("mousedown", function (e) {
  dragging = true; autoSpin = false; lastX = e.clientX; lastY = e.clientY;
  canvas.className = "drag";
});
window.addEventListener("mouseup", function () { dragging = false; canvas.className = ""; });
window.addEventListener("mousemove", function (e) {
  if (dragging) {
    yaw += (e.clientX - lastX) * 0.006;
    pitch = Math.max(-1.3, Math.min(1.3, pitch + (e.clientY - lastY) * 0.006));
    lastX = e.clientX; lastY = e.clientY;
  } else {
    hover(e.clientX, e.clientY);
  }
});
canvas.addEventListener("wheel", function (e) {
  e.preventDefault();
  dist = Math.max(400, Math.min(4000, dist + e.deltaY * 1.2));
}, { passive: false });
canvas.addEventListener("dblclick", function () {
  yaw = 0.6; pitch = 0.35; dist = 1500; autoSpin = true;
});

function hover(mx, my) {
  var best = null, bestD = 12;
  nodes.forEach(function (n) {
    var p = project(n.x, n.y, n.z);
    var d = Math.hypot(p.sx - mx, p.sy - my);
    if (d < bestD + n.r * p.f) { best = { n: n, p: p }; bestD = d; }
  });
  if (best) {
    var n = best.n;
    tip.textContent = "";
    var head = el("div"); head.appendChild(el("span", "#" + n.category, "cat"));
    if (n.starred) head.appendChild(el("span", " ⭐"));
    tip.appendChild(head);
    tip.appendChild(el("div", n.preview || ""));
    tip.appendChild(el("div",
      n.layer + " · " + n.importance + " 级 · 访问 " + n.access_count + " 次 · " +
      (n.tags || []).map(function (t) { return "#" + t; }).join(" "),
      "meta"));
    tip.style.display = "block";
    tip.style.left = Math.min(best.p.sx + 14, window.innerWidth - 340) + "px";
    tip.style.top = (best.p.sy + 14) + "px";
    canvas._hover = n;
  } else {
    tip.style.display = "none"; canvas._hover = null;
  }
}

/* ---- 装配 ---- */
async function boot() {
  resize();
  try {
    var snap = await api("/api/dashboard3d");
    applySnapshot(snap);
    (snap.events || []).slice().reverse().forEach(function (ev) {
      if (ev.ts > lastEventTs) {
        lastEventTs = ev.ts;
        if (nodeById[ev.memory_id]) lastActions[ev.memory_id] = ev.action;
        handleEvent(ev);
      }
    });
  } catch (e) {
    textOf(document.getElementById("stats"), "加载失败：" + e.message + "（认证后自动重试）");
  }
  if (!boot._looped) {
    boot._looped = true;
    requestAnimationFrame(draw);
    setInterval(pollEvents, 2000);
    setInterval(async function () {
      try { applySnapshot(await api("/api/dashboard3d")); }
      catch (e) { /* 保持上一帧 */ }
    }, 10000);
  }
}
document.addEventListener("DOMContentLoaded", boot);
</script>
</body>
</html>"""


def render_dashboard3d_page(version: str) -> str:
    """渲染 3D 预览页面：静态骨架 + 服务端注入版本号（html.escape 转义）。"""
    import html as _html_mod

    safe_version = _html_mod.escape(str(version), quote=True)
    return _html().replace("__VERSION__", safe_version)
