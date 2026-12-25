"""MindForge MCP Server — Model Context Protocol (stdio transport).

Implements MCP 2024-11-05 over stdio JSON-RPC.

Launch options:
  python -m MindForge.mcp.server --db-path ./memory.db
  MindForge-mcp --db-path ./memory.db
  MindForge-mcp --db-path ./enc.db --password <pwd>   # or MINDFORGE_PASSWORD

Tool governance (v6.9.27):
  - MINDFORGE_READONLY=1: only read-only whitelisted tools are allowed.
  - MINDFORGE_MCP_DISABLED_TOOLS=name1,name2: block specific tools by name
    (independent of MINDFORGE_READONLY; TOOL_SCHEMAS / HANDLERS stay at 90).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time as _time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

# Allow running without editable install: add parent of mcp/ to sys.path
_PKG_ROOT = Path(__file__).resolve().parent.parent
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

# v5.6.2 收敛：版本号唯一真值在 mindforge/core/version.py，此处仅做再导出，
# 避免发版时出现版本漂移（v5.8.13 起统一 mindforge.* 命名空间，不再需要回退）。
from mindforge.core.version import __version__


# ---------------------------------------------------------------------------
# MCP transport — Content-Length framed JSON-RPC over stdio
# ---------------------------------------------------------------------------

def _log(msg: str) -> None:
    """Debug output goes to stderr; never write to stdout."""
    sys.stderr.write(f"[mcp-mindforge] {msg}\n")
    sys.stderr.flush()


# P3-07：错误详情里可能夹带绝对路径，回给客户端前做脱敏。
_PATH_RE = re.compile(r"(?:[A-Za-z]:\\[^\s\"']+|/(?:[^\s/\"']+/)+[^\s\"']*)")


def _safe_error_msg(exc: Exception) -> str:
    """把异常转成可安全返回给 MCP 客户端的短消息：抹掉路径、截断超长文本。"""
    msg = _PATH_RE.sub("<path>", str(exc))
    return msg[:200]


def _read_message() -> Dict[str, Any]:
    headers: Dict[str, str] = {}
    # v5.6.2 安全修复：消息体大小上限（与 REST API 一致，10MB）
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            # P2 #17 补强：stdin 关闭（EOF）直接退出，而不是落入
            # "无 Content-Length → ValueError → 重试" 的 100% CPU 空转。
            # 此前把 EOF 与"空头部行"同样当作 break，随后 length<=0 抛
            # ValueError，serve_forever 会无限重读同一 EOF。
            raise EOFError("stdin closed")
        if line in (b"\r\n", b"\n"):
            break
        try:
            decoded = line.decode("ascii", errors="replace").strip()
        except Exception:
            continue
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        length = 0
    # v5.6.2 安全修复：拒绝超大消息体，防止内存耗尽 DoS
    if length > MAX_CONTENT_LENGTH:
        raise ValueError(f"Content-Length {length} exceeds maximum {MAX_CONTENT_LENGTH}")
    # P2 #17 修复：Content-Length 缺失或 ≤ 0 时直接拒绝，不再用 readline() 试探
    # （MCP 协议必须有 Content-Length 头，readline 可能读到无限长数据）
    if length <= 0:
        raise ValueError("Missing or invalid Content-Length header")
    raw = sys.stdin.buffer.read(length)
    if not raw:
        raise EOFError("stdin closed")
    # P2 #23 修复：外部输入用安全 JSON 解析（深度限制）
    try:
        from mindforge.core.storage import _safe_json_loads
        return _safe_json_loads(raw.decode("utf-8"))
    except ImportError:
        return json.loads(raw.decode("utf-8"))


def _write_message(payload: Dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()


def _respond(request: Dict[str, Any], result: Any) -> None:
    _write_message({"jsonrpc": "2.0", "id": request.get("id"), "result": result})


def _respond_error(request: Dict[str, Any], code: int, message: str, data: Any = None) -> None:
    body: Dict[str, Any] = {"jsonrpc": "2.0", "id": request.get("id"),
                            "error": {"code": code, "message": message}}
    if data is not None:
        body["error"]["data"] = data
    _write_message(body)


def _notify(method: str, params: Optional[Dict[str, Any]] = None) -> None:
    msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    _write_message(msg)


# ---------------------------------------------------------------------------
# Tool schemas — matches MCP tools/list
# ---------------------------------------------------------------------------

TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "name": "memory_add",
        "description": "Add a new memory entry to MindForge lifelong memory system.",
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "content": {"type": "string", "description": "记忆正文内容"},
                "category": {"type": "string", "description": "分类，默认 general"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "标签列表"},
                "importance": {"type": "string", "enum": ["critical", "high", "medium", "low"],
                              "description": "重要性级别，默认 medium"},
                "layer": {"type": "string", "enum": ["sensory", "short_term", "long_term", "permanent"],
                         "description": "记忆层级，默认 short_term"},
                "agent_id": {"type": "string", "description": "关联 Agent ID（可选）"},
                "valid_from": {"type": "number", "description": "事实有效起始时间（Unix 秒，v5.7.6；0=无边界）"},
                "valid_to": {"type": "number", "description": "事实有效截止时间（Unix 秒，v5.7.6；0=仍有效）"},
            },
        },
    },
    {
        "name": "memory_supersede",
        "description": "Bi-temporal 事实取代（v5.7.6）：关闭旧事实有效窗口并创建新事实，旧版本保留在历史中。",
        "inputSchema": {
            "type": "object",
            "required": ["id", "content"],
            "properties": {
                "id": {"type": "string", "description": "要取代的旧记忆 ID"},
                "content": {"type": "string", "description": "新事实内容"},
                "category": {"type": "string", "description": "新分类（默认继承旧事实）"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "新标签（默认继承旧事实）"},
                "importance": {"type": "string", "enum": ["critical", "high", "medium", "low"],
                              "description": "新重要性（默认继承旧事实）"},
                "layer": {"type": "string", "enum": ["sensory", "short_term", "long_term", "permanent"],
                         "description": "新层级（默认继承旧事实）"},
                "valid_from": {"type": "number", "description": "新事实有效起始时间（Unix 秒，默认=当前时间）"},
                "agent_id": {"type": "string", "description": "调用者 Agent ID（写入审计）"},
            },
        },
    },
    {
        "name": "memory_valid_at",
        "description": "按事实有效时间查询（Bi-temporal as-of，v5.7.6）：返回 timestamp 时处于有效窗口的记忆。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ts": {"type": "number", "description": "Unix 时间戳（默认=当前时间）"},
                "category": {"type": "string", "description": "按分类过滤"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
                "actor": {"type": "string", "description": "调用者身份（Agent ID），启用隐私过滤"},
                "session_id": {"type": "string", "description": "调用者会话 ID"},
            },
        },
    },
    {
        "name": "memory_agent_pin",
        "description": "Agent 自主标记关键记忆（v5.7.7）：置顶冻结衰减 + 重置遗忘分，可提升重要度。",
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "description": "记忆 ID"},
                "importance": {"type": "string", "enum": ["low", "medium", "high", "critical"],
                              "description": "提升重要度（可选）"},
                "agent_id": {"type": "string", "description": "调用者 Agent ID"},
            },
        },
    },
    {
        "name": "memory_agent_forget",
        "description": "Agent 自主遗忘（v5.7.7）：软删除移入回收站（可 restore 恢复），记录原因。",
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "description": "记忆 ID"},
                "reason": {"type": "string", "description": "遗忘原因（写入审计）"},
                "agent_id": {"type": "string", "description": "调用者 Agent ID"},
            },
        },
    },
    {
        "name": "memory_agent_decay_boost",
        "description": "Agent 标记「这条不再重要」（v5.7.7）：提升 forgetting_score 加速遗忘（封顶 10）。",
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "description": "记忆 ID"},
                "amount": {"type": "number", "minimum": 0.1, "maximum": 10.0,
                          "description": "遗忘分增量（默认 1.0）"},
                "agent_id": {"type": "string", "description": "调用者 Agent ID"},
            },
        },
    },
    {
        "name": "memory_connector_ingest",
        "description": "通过连接器导入数据（v5.7.7）：json / csv / markdown / file / url。",
        "inputSchema": {
            "type": "object",
            "required": ["connector", "source"],
            "properties": {
                "connector": {"type": "string",
                             "description": "连接器名称（json/csv/markdown/file/url）"},
                "source": {"type": "string", "description": "数据源（文件路径或 URL）"},
                "category": {"type": "string", "description": "导入分类"},
                "source_agent": {"type": "string", "description": "来源 Agent 标记"},
            },
        },
    },
    {
        "name": "conflict_reconcile",
        "description": "冲突自动调和（Bi-temporal，v5.7.7）：keep_newer / keep_higher_importance 自动失效旧事实，其余待人工。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "auto": {"type": "boolean", "default": True,
                        "description": "false 时仅报告不执行"},
                "memory_ids": {"type": "array", "items": {"type": "string"},
                              "description": "限定记忆 ID 列表（可选）"},
            },
        },
    },
    {
        "name": "memory_search",
        "description": "Hybrid search: vector recall + TF-IDF + FTS5 + fuzzy (v5.4.5). Set use_embedding=false to disable vector search. Set explain=true for a per-result score breakdown (v6.3.2).",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "description": "搜索查询"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
                "min_relevance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.0},
                "category": {"type": "string", "description": "按分类过滤（可选）"},
                "agent_id": {"type": "string", "description": "按 Agent ID 过滤（可选）"},
                "use_embedding": {"type": "boolean", "default": True, "description": "启用向量召回（v5.4.5，默认 true）"},
                "explain": {"type": "boolean", "default": False, "description": "返回每条结果的得分分解：四路召回各自原始分、胜出路径、文本+向量融合明细（v6.3.2，默认 false 零开销）"},
            },
        },
    },
    {
        "name": "memory_list",
        "description": "分页列出记忆条目，支持按分类/层级/重要性过滤和排序。"
                       "必须传入 actor（或由服务端 MINDFORGE_AGENT_ID 绑定），"
                       "仅返回该调用者有权访问的记忆。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "layer": {"type": "string", "enum": ["sensory", "short_term", "long_term", "permanent"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "sort_by": {"type": "string", "enum": ["created_at", "updated_at", "importance"],
                           "default": "created_at"},
                "actor": {"type": "string",
                          "description": "必填调用者身份（Agent ID），用于隐私过滤。"},
                "session_id": {"type": "string", "description": "调用者会话 ID（配合 actor 使用）"},
            },
        },
    },
    {
        "name": "memory_stats",
        "description": "记忆库统计：总数、分类、层级、重要性、标签数量等。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "memory_importance",
        "description": "Agent 记忆重要度分析：分布、漂移、低估/高估与重评估建议。",
        "inputSchema": {
            "type": "object",
            "required": ["agent_id"],
            "properties": {"agent_id": {"type": "string"}},
        },
    },
    {
        "name": "memory_context",
        "description": "为 LLM Prompt 格式化上下文注入（Token 预算感知）。",
        "inputSchema": {
            "type": "object",
            "required": ["agent_id", "query"],
            "properties": {
                "agent_id": {"type": "string"},
                "query": {"type": "string"},
                "token_budget": {"type": "integer", "minimum": 256, "maximum": 128000, "default": 4000},
            },
        },
    },
    {
        "name": "agent_emotion",
        "description": "Agent 情感追踪：每日情感、转换序列、波动性评分。",
        "inputSchema": {
            "type": "object",
            "required": ["agent_id"],
            "properties": {
                "agent_id": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
            },
        },
    },
    {
        "name": "char_relationship",
        "description": "短剧角色关系分析：六型分类（ally/rival/romance/family/mentor/stranger）+ 情感弧线 + 强度。需同时提供 char1_id 和 char2_id。",
        "inputSchema": {
            "type": "object",
            "required": ["drama_id"],
            "properties": {
                "drama_id": {"type": "string"},
                "char1_id": {"type": "string", "description": "角色 1 ID（可选，用于特定角色关系分析）"},
                "char2_id": {"type": "string", "description": "角色 2 ID（可选，用于特定角色关系分析）"},
            },
        },
    },
    {
        "name": "drama_genre_trend",
        "description": "短剧类型趋势：rising / declining / stable + 平均评分。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "drama_binge_score",
        "description": "短剧追剧粘性评分（节奏/张力/互动/经典/完成率）。",
        "inputSchema": {
            "type": "object",
            "required": ["drama_id"],
            "properties": {"drama_id": {"type": "string"}},
        },
    },
    # ===== v5.4.1 新增六大能力 =====
    {
        "name": "memory_reflection",
        "description": "记忆反思（元认知）：主题分布、情感基调、关键经验、焦点漂移与结构化反思报告。",
        "inputSchema": {
            "type": "object",
            "required": ["agent_id"],
            "properties": {
                "agent_id": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
            },
        },
    },
    {
        "name": "memory_lineage",
        "description": "记忆血缘溯源：单条记忆的版本历史、关联链接、审计事件与生命周期时间线。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {"memory_id": {"type": "string"}},
        },
    },
    {
        "name": "memory_reinforce",
        "description": "记忆强化候选：识别高价值但正在衰减的记忆，给出强化排序与推荐动作。",
        "inputSchema": {
            "type": "object",
            "required": ["agent_id"],
            "properties": {
                "agent_id": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 90},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
        },
    },
    {
        "name": "drama_plot_thread",
        "description": "剧情伏笔线索追踪：识别伏笔埋设与回收，输出线索列表、未回收线索与回收率。",
        "inputSchema": {
            "type": "object",
            "required": ["drama_id"],
            "properties": {"drama_id": {"type": "string"}},
        },
    },
    {
        "name": "drama_episode_curve",
        "description": "分集张力曲线：按集聚合张力指标，输出全剧曲线、高潮集、波动率与形态分类。",
        "inputSchema": {
            "type": "object",
            "required": ["drama_id"],
            "properties": {"drama_id": {"type": "string"}},
        },
    },
    {
        "name": "drama_screen_time",
        "description": "角色戏份平衡：角色台词量/字数/出场占比 + 基尼系数 + 独角戏/双核/群像结构判定。",
        "inputSchema": {
            "type": "object",
            "required": ["drama_id"],
            "properties": {"drama_id": {"type": "string"}},
        },
    },
    # ===== v5.4.2 新增两大能力 =====
    {
        "name": "fed_acl_add",
        "description": "联邦记忆细粒度 ACL：添加规则（主体×资源×操作×allow/deny，支持优先级/信任阈值/过期）。",
        "inputSchema": {
            "type": "object",
            "required": ["principal", "resource"],
            "properties": {
                "principal": {"type": "string", "description": "peer ID 或 * 表示任意节点"},
                "resource": {"type": "string", "description": "all / memory:<id> / category:<名> / tag:<名>"},
                "operations": {"type": "string", "default": "read", "description": "read/write/reshare/*，逗号分隔"},
                "effect": {"type": "string", "enum": ["allow", "deny"], "default": "allow"},
                "priority": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 100},
                "trust_min": {"type": "number", "minimum": 0, "maximum": 1, "default": 0},
                "expires_hours": {"type": "number", "description": "规则有效时长（小时），缺省永久"},
                "note": {"type": "string"},
            },
        },
    },
    {
        "name": "fed_acl_remove",
        "description": "联邦记忆细粒度 ACL：删除规则。",
        "inputSchema": {
            "type": "object",
            "required": ["rule_id"],
            "properties": {"rule_id": {"type": "string"}},
        },
    },
    {
        "name": "fed_acl_list",
        "description": "联邦记忆细粒度 ACL：规则列表（可按主体/效果过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "principal": {"type": "string"},
                "effect": {"type": "string", "enum": ["allow", "deny"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 200},
            },
        },
    },
    {
        "name": "fed_acl_check",
        "description": "联邦记忆细粒度 ACL：访问评估（默认拒绝；返回 allowed/effect/reason/matched_rule）。",
        "inputSchema": {
            "type": "object",
            "required": ["peer_id", "memory_id"],
            "properties": {
                "peer_id": {"type": "string"},
                "memory_id": {"type": "string"},
                "operation": {"type": "string", "enum": ["read", "write", "reshare"], "default": "read"},
                # 信任度与记忆分类/标签由服务端从注册 peer 和存储真值推导，
                # 不接受客户端自报值（v6.7.5 ACL 上下文防伪造）。
            },
        },
    },
    {
        "name": "fed_acl_stats",
        "description": "联邦记忆细粒度 ACL：规则分布与拒绝审计统计。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "share_conflict_list",
        "description": "共享记忆冲突：冲突记录列表（可按状态过滤 open/resolved/dismissed）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "resolved", "dismissed"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
                "actor": {"type": "string"},
                "agent_id": {"type": "string"},
                "session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "share_conflict_resolve",
        "description": "共享记忆冲突：按策略解决 open 冲突（lww=版本+时间戳决胜覆盖；keep_both=另存分支并关联）。",
        "inputSchema": {
            "type": "object",
            "required": ["conflict_id", "strategy"],
            "properties": {
                "conflict_id": {"type": "string"},
                "strategy": {"type": "string", "enum": ["lww", "keep_both"]},
                "actor": {"type": "string"},
                "agent_id": {"type": "string"},
                "session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "share_conflict_dismiss",
        "description": "共享记忆冲突：人工关闭 open 冲突（判定无需处理）。",
        "inputSchema": {
            "type": "object",
            "required": ["conflict_id"],
            "properties": {
                "conflict_id": {"type": "string"},
                "actor": {"type": "string"},
                "agent_id": {"type": "string"},
                "session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "share_conflict_stats",
        "description": "共享记忆冲突：冲突态势统计（按状态/类型/解决方式）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    # ===== v5.3.9 新增五大能力 =====
    {
        "name": "intent_router",
        "description": "意图分类路由（规则正则→关键词加权→LLM 兜底）。返回 intent / label / confidence / routing_target。",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "要分类的文本"},
                "force": {"type": "string", "description": "强制指定意图 ID（debug 用）"},
            },
        },
    },
    {
        "name": "conflict_scan",
        "description": "记忆矛盾扫描：反义词对 / 属性值不一致 / 时间线冲突，并可自动衰减（降重要性 + 打标签）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "只扫描指定分类"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 500},
                "apply_decay": {"type": "boolean", "default": False,
                                "description": "若 true，直接写入衰减动作"},
            },
        },
    },
    {
        "name": "skill_extract",
        "description": "从记忆中抽取可复用的技能模板（聚类→槽位→步骤→触发词）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 2000},
                "min_cluster_size": {"type": "integer", "minimum": 1, "default": 2},
            },
        },
    },
    {
        "name": "rerank_search",
        "description": "混合检索增强：同义词/上位词查询扩展 + 三路召回 + Cross-Encoder 风格重排。",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "expand": {"type": "boolean", "default": True},
                "rerank": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "session_focus",
        "description": "会话焦点分析：主题聚类、焦点词、漂移检测、可生成增强查询。",
        "inputSchema": {
            "type": "object",
            "required": ["messages"],
            "properties": {
                "messages": {
                    "type": "array",
                    "description": '每条为 {"id","role","content","timestamp?"} 或 {"role":"user","content":"..."}',
                    "items": {"type": "object"},
                },
                "window_size": {"type": "integer", "minimum": 5, "maximum": 400, "default": 40},
                "augment_query": {"type": "string", "description": "若提供，生成带焦点的增强查询"},
            },
        },
    },
    # v5.4.5 新增向量检索工具
    {
        "name": "rebuild_embeddings",
        "description": "重建所有记忆的嵌入向量（需安装 sentence-transformers）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "batch_size": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
            },
        },
    },
    {
        "name": "embedding_status",
        "description": "查看嵌入向量引擎状态：是否可用、模型名、维度、向量数量。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "memory_diff",
        "description": "对比两个记忆版本的差异（v5.5.8 新增）。返回内容、分类、标签和重要度的结构化差异报告。",
        "inputSchema": {
            "type": "object",
            "required": ["version_a", "version_b"],
            "properties": {
                "version_a": {"type": "string", "description": "版本 A 的 ID"},
                "version_b": {"type": "string", "description": "版本 B 的 ID"},
            },
        },
    },
    {
        "name": "memory_graph_stats",
        "description": "知识图谱统计（v5.7.9）：实体/关系总数与类型分布。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "memory_graph_related",
        "description": "查询与指定实体相关的实体（BFS，v5.7.9）。",
        "inputSchema": {
            "type": "object",
            "required": ["entity"],
            "properties": {
                "entity": {"type": "string", "description": "实体名称"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2, "description": "BFS 深度"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20, "description": "返回上限"},
            },
        },
    },
    {
        "name": "memory_graph_extract",
        "description": "触发知识图谱抽取（v5.7.9）：指定记忆 ID 或全库增量（同进程防抖，STRICT 隐私跳过）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "指定记忆 ID（缺省=全库增量）"},
            },
        },
    },
    {
        "name": "memory_experience_record",
        "description": "记录一次任务经验（v5.8.0）：Agent 把成功任务存为 Case，供后续蒸馏为可复用技能。",
        "inputSchema": {
            "type": "object",
            "required": ["task"],
            "properties": {
                "task": {"type": "string", "description": "任务描述"},
                "content": {"type": "string", "description": "过程/步骤内容"},
                "result": {"type": "string", "description": "结果"},
                "outcome": {"type": "string", "enum": ["success", "partial", "failure"], "default": "success"},
                "duration_seconds": {"type": "number", "description": "耗时秒"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "标签"},
                "source_memory_ids": {"type": "array", "items": {"type": "string"}, "description": "来源记忆 ID"},
                "agent_id": {"type": "string", "description": "Agent ID（写入审计）"},
            },
        },
    },
    {
        "name": "memory_skill_distill",
        "description": "从成功案例蒸馏技能模板并持久化（v5.8.0）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "min_cluster_size": {"type": "integer", "minimum": 1, "maximum": 20, "default": 2},
                "max_skills": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
            },
        },
    },
    {
        "name": "memory_skill_match",
        "description": "按新任务匹配已存技能（v5.8.0，触发词/标签/bigram 三重评分）。",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "description": "任务描述/查询"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
            },
        },
    },
    {
        "name": "memory_skill_render",
        "description": "用参数渲染技能为可执行流程（v5.8.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string", "description": "技能名"},
                "params": {"type": "object", "description": "槽位参数 key=value 映射"},
            },
        },
    },
    {
        "name": "memory_skill_stats",
        "description": "经验统计（v5.8.0）：案例数/技能数/结果分布。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "fed_peer_register",
        "description": "注册联邦对等节点（v5.8.6）。Ed25519 签名+防重放。",
        "inputSchema": {
            "type": "object",
            "required": ["peer_id", "name"],
            "properties": {
                "peer_id": {"type": "string"},
                "name": {"type": "string"},
                "trust_level": {"type": "number"},
                "shared_categories": {"type": "array", "items": {"type": "string"}}
            }
        },
    },
    {
        "name": "fed_peer_remove",
        "description": "移除联邦对等节点（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": ["peer_id"],
            "properties": {
                "peer_id": {"type": "string"}
            }
        },
    },
    {
        "name": "fed_peer_list",
        "description": "列出联邦对等节点及状态（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {}
        },
    },
    {
        "name": "fed_memory_share",
        "description": "把记忆共享给一组对等节点（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id", "peer_ids"],
            "properties": {
                "memory_id": {"type": "string"},
                "peer_ids": {"type": "array", "items": {"type": "string"}},
                "access_policy": {"type": "string"},
                "expires_hours": {"type": "number"}
            }
        },
    },
    {
        "name": "fed_memory_revoke",
        "description": "撤销记忆的联邦共享（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {
                "memory_id": {"type": "string"},
                "peer_ids": {"type": "array", "items": {"type": "string"}}
            }
        },
    },
    {
        "name": "fed_memory_list_shared",
        "description": "列出已共享的记忆（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {
                "peer_id": {"type": "string"}
            }
        },
    },
    {
        "name": "fed_search",
        "description": "跨联邦节点检索记忆（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "peer_ids": {"type": "array", "items": {"type": "string"}},
                "max_per_peer": {"type": "integer"}
            }
        },
    },
    {
        "name": "fed_stats",
        "description": "联邦共享统计（v5.8.6）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {}
        },
    },
    # ---- v6.0.0 功能 1-8 ----
    {
        "name": "chat_import",
        "description": "功能 1：一键导入记忆（ChatGPT/Claude 对话导出，v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["data"],
            "properties": {
                "data": {"type": "object", "description": "ChatGPT/Claude 导出 JSON"},
                "dry_run": {"type": "boolean"}
            }
        },
    },
    {
        "name": "timeline_viz",
        "description": "功能 2：记忆时间线可视化（聚合统计，不含明文，v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {
                "category": {"type": "string"},
                "days": {"type": "integer"}
            }
        },
    },
    {
        "name": "gdpr_report",
        "description": "GDPR 合规报告：数据地图与各表行数统计（v6.5.6 对齐 CLI/REST）。",
        "inputSchema": {"type": "object", "required": [], "properties": {}},
    },
    {
        "name": "gdpr_erase",
        "description": "行使被遗忘权：永久删除全部个人数据（含知识图谱实体/快照/剧作内容，不可逆）。必须显式传 confirm=true。",
        "inputSchema": {
            "type": "object",
            "required": ["confirm"],
            "properties": {
                "confirm": {"type": "boolean",
                            "description": "必须为 true 才执行（不可逆删除）"},
                "backup": {"type": "boolean", "description": "删除前自动备份，默认 true"}
            }
        },
    },
    {
        "name": "memory_compress",
        "description": "记忆压缩：聚类相似记忆生成摘要（v6.5.6 起支持加密库，明文仅驻内存）。dry_run 只报告不写入。",
        "inputSchema": {
            "type": "object", "required": [],
            "properties": {
                "threshold": {"type": "number", "description": "相似度阈值 0-1，默认 0.75"},
                "dry_run": {"type": "boolean", "description": "只报告将压缩的簇"},
                "categories": {"type": "array", "items": {"type": "string"}},
                "min_cluster_size": {"type": "integer", "description": "最小簇大小，默认 3"},
                "actor": {"type": "string", "description": "调用者身份（Agent ID），压缩与摘要所有权过滤必填"},
                "session_id": {"type": "string", "description": "调用者会话 ID"}
            }
        },
    },
    {
        "name": "skill_pack_export",
        "description": "功能 3：导出可分享技能包（v6.0.0）。",
        "inputSchema": {"type": "object", "required": [], "properties": {}},
    },
    {
        "name": "skill_pack_import",
        "description": "功能 3：导入技能包（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["pack"],
            "properties": {
                "pack": {"type": "object"},
                "mode": {"type": "string", "enum": ["merge", "replace"]}
            }
        },
    },
    {
        "name": "memory_evolve",
        "description": "功能 4：记忆演变（保留旧版本 + 记录原因，v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {
                "memory_id": {"type": "string"},
                "content": {"type": "string"},
                "category": {"type": "string"},
                "reason": {"type": "string"}
            }
        },
    },
    {
        "name": "memory_evolution_history",
        "description": "功能 4：记忆演变历史（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {"memory_id": {"type": "string"}, "limit": {"type": "integer"}}
        },
    },
    {
        "name": "memory_learn_outcome",
        "description": "功能 5：按结果学习的记忆（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {
                "memory_id": {"type": "string"},
                "outcome": {"type": "string", "enum": ["success", "partial", "failure"]},
                "note": {"type": "string"}
            }
        },
    },
    {
        "name": "passport_export",
        "description": "功能 6：导出记忆护照（跨模型迁移，v6.0.0）。",
        "inputSchema": {"type": "object", "required": [], "properties": {}},
    },
    {
        "name": "passport_import",
        "description": "功能 6：导入记忆护照（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["passport"],
            "properties": {
                "passport": {"type": "object"},
                "mode": {"type": "string", "enum": ["merge", "replace"]}
            }
        },
    },
    {
        "name": "passport_revoke",
        "description": "功能 6：撤销记忆护照导入（可逆，v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["passport_id"],
            "properties": {"passport_id": {"type": "string"}}
        },
    },
    {
        "name": "forget_explain",
        "description": "功能 7：解释记忆的遗忘原因（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {"memory_id": {"type": "string"}}
        },
    },
    {
        "name": "forget_run",
        "description": ("功能 7：执行有原则遗忘 GC（v6.0.0）。"
                        "v6.1.2：days 为冷却窗口，创建不足 days 天的记忆不归档，"
                        "0 表示关闭冷却。"),
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {
                "dry_run": {"type": "boolean"},
                "days": {"type": "integer",
                         "description": "冷却天数（默认 30，0 = 不过滤新记忆）"}
            }
        },
    },
    {
        "name": "follow_up_create",
        "description": "功能 8：登记跟进事项（主动收尾，v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {
                "memory_id": {"type": "string"},
                "note": {"type": "string"},
                "due_at": {"type": "number"}
            }
        },
    },
    {
        "name": "follow_up_due",
        "description": "功能 8：查询到期未办结跟进（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {"limit": {"type": "integer"}}
        },
    },
    {
        "name": "follow_up_resolve",
        "description": "功能 8：办结跟进事项（v6.0.0）。",
        "inputSchema": {
            "type": "object",
            "required": ["follow_up_id"],
            "properties": {"follow_up_id": {"type": "string"}}
        },
    },
    {
        "name": "follow_up_nag",
        "description": "功能 8：主动催办到期未办结跟进并生成回执（v6.1.1）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {
                "interval_hours": {"type": "number"},
                "max_nags": {"type": "integer"}
            }
        },
    },
    # ---- v6.0.0 正式版：v6 端口总览 ----
    {
        "name": "v6_status",
        "description": "v6.0.0 正式版：查看 v6 端口总览（多 Agent 协作 + 6G AI 记忆预览）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {}
        },
    },
    # ---- v6.0.0 正式版：多 Agent 记忆空间 ----
    {
        "name": "space_create",
        "description": "v6.0.0 正式版：创建多 Agent 共享记忆空间（owner 自动加入）。",
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string"},
                "description": {"type": "string"},
                "policy": {"type": "string", "enum": ["shared", "broadcast"], "default": "shared"}
            }
        },
    },
    {
        "name": "space_list",
        "description": "v6.0.0 正式版：列出多 Agent 记忆空间（可只看我加入的）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {}
        },
    },
    {
        "name": "space_join",
        "description": "v6.0.0 正式版：以 reader 身份加入多 Agent 记忆空间。",
        "inputSchema": {
            "type": "object",
            "required": ["space"],
            "properties": {
                "space": {"type": "string"}
            }
        },
    },
    {
        "name": "space_add_member",
        "description": "v6.0.0 正式版：向空间添加成员并分配角色（仅 owner，editor/reader）。",
        "inputSchema": {
            "type": "object",
            "required": ["space", "member_agent"],
            "properties": {
                "space": {"type": "string"},
                "member_agent": {"type": "string"},
                "role": {"type": "string", "enum": ["editor", "reader"], "default": "reader"}
            }
        },
    },
    {
        "name": "space_share",
        "description": "v6.0.0 正式版：把记忆共享进多 Agent 空间（PRIVATE/STRICT 禁止）。",
        "inputSchema": {
            "type": "object",
            "required": ["space", "memory_id"],
            "properties": {
                "space": {"type": "string"},
                "memory_id": {"type": "string"}
            }
        },
    },
    {
        "name": "space_memories",
        "description": "v6.0.0 正式版：列出空间中的共享记忆。",
        "inputSchema": {
            "type": "object",
            "required": ["space"],
            "properties": {
                "space": {"type": "string"},
                "limit": {"type": "integer", "default": 50}
            }
        },
    },
    {
        "name": "space_stats",
        "description": "v6.0.0 正式版：多 Agent 记忆空间统计（单空间或全局）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {"space": {"type": "string"}}
        },
    },
    # ---- v6.0.0 正式版：6G AI 记忆预览 ----
    {
        "name": "preview_open",
        "description": "6G：开启预览通道（与稳定版并行、互不污染，独立 SQLite 预览库）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {"config": {"type": "object"}}
        },
    },
    {
        "name": "preview_close",
        "description": ("6G：关闭并清理预览通道。"
                        "v6.1.2：purge=false 时只标记关闭、保留独立预览库文件。"),
        "inputSchema": {
            "type": "object",
            "required": ["channel_id"],
            "properties": {
                "channel_id": {"type": "string"},
                "purge": {"type": "boolean",
                          "description": "是否删除独立库文件（默认 true）"}
            }
        },
    },
    {
        "name": "preview_channels",
        "description": "6G：列出预览通道。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {"include_closed": {"type": "boolean", "default": False}}
        },
    },
    {
        "name": "preview_snapshot",
        "description": "6G：把主库记忆快照进预览通道（不修改主库）。",
        "inputSchema": {
            "type": "object",
            "required": ["channel_id", "memory_id"],
            "properties": {
                "channel_id": {"type": "string"},
                "memory_id": {"type": "string"}
            }
        },
    },
    {
        "name": "preview_distill",
        "description": "6G：上下文蒸馏（分层摘要 HIGH 保留全文 + Token 压缩）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_ids"],
            "properties": {
                "memory_ids": {"type": "array", "items": {"type": "string"}},
                "max_tokens": {"type": "integer", "default": 2000}
            }
        },
    },
    {
        "name": "preview_index",
        "description": "6G：增量索引统计（写入即索引的近实时召回指标）。",
        "inputSchema": {
            "type": "object",
            "required": [],
            "properties": {}
        },
    },
    {
        "name": "preview_timeline",
        "description": "6G：单记忆时间线（版本历史 + 演变记录 + 审计足迹）。",
        "inputSchema": {
            "type": "object",
            "required": ["memory_id"],
            "properties": {"memory_id": {"type": "string"}}
        },
    },
]


# ---------------------------------------------------------------------------
# Enum helpers
# ---------------------------------------------------------------------------

def _to_importance(s: Optional[str], default):
    from mindforge import Importance
    if not s:
        return default
    return Importance.from_string(s)


def _to_layer(s: Optional[str], default):
    from mindforge import MemoryLayer
    if not s:
        return default
    return MemoryLayer.from_string(s)


def _to_list_str(v) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [t.strip() for t in v.split(",") if t.strip()]
    return [str(x) for x in v]


# v5.5.8: 必需参数校验装饰器
def _require_args(args: Dict[str, Any], *required: str) -> Optional[Dict[str, Any]]:
    """检查必需参数是否存在，返回 error dict 或 None（校验通过）"""
    missing = [k for k in required if k not in args or args[k] is None or args[k] == ""]
    if missing:
        return {"ok": False, "error": f"Missing required parameter(s): {', '.join(missing)}"}
    return None


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _safe_int(v: Any, default: int = 0, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    """Safely coerce arbitrary input to int, with optional range clamping.

    Returns *default* for None / empty / non-numeric strings instead of raising.
    """
    if v is None or v == "":
        return default
    try:
        iv = int(v)
    except (ValueError, TypeError):
        return default
    if lo is not None and iv < lo:
        iv = lo
    if hi is not None and iv > hi:
        iv = hi
    return iv


def _safe_float(v: Any, default: float = 0.0, lo: Optional[float] = None, hi: Optional[float] = None) -> float:
    """Safely coerce arbitrary input to float, with optional range clamping.

    v5.6.2 安全修复：拒绝 inf/nan 等非法值，防止异常输入直达底层。
    """
    if v is None or v == "":
        return default
    try:
        fv = float(v)
    except (ValueError, TypeError):
        return default
    import math
    if math.isnan(fv) or math.isinf(fv):
        return default
    if lo is not None and fv < lo:
        fv = lo
    if hi is not None and fv > hi:
        fv = hi
    return fv


def _clean(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_clean(x) for x in v]
    if hasattr(v, "isoformat"):
        try:
            return v.isoformat()
        except Exception:
            return str(v)
    if hasattr(v, "value"):
        return str(v.value)
    return v


def _entry_to_dict(m) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "id": str(m.id),
        "content": str(m.content),
        "category": str(m.category),
        "tags": list(m.tags) if m.tags else [],
        "importance": _clean(m.importance),
        "layer": _clean(m.layer),
        "agent_id": str(getattr(m, "source_agent", "") or ""),
        "created_at": None,
        "updated_at": None,
        "starred": bool(getattr(m, "starred", False)),
        "pinned": bool(getattr(m, "pinned", False)),
    }
    ca = getattr(m, "created_at", None)
    ua = getattr(m, "updated_at", None)
    if ca is not None:
        try:
            d["created_at"] = ca.isoformat()
        except Exception:
            d["created_at"] = str(ca)
    if ua is not None:
        try:
            d["updated_at"] = ua.isoformat()
        except Exception:
            d["updated_at"] = str(ua)
    return d


# ---------------------------------------------------------------------------
# Tool handlers
# ---------------------------------------------------------------------------

def h_memory_add(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    from mindforge import Importance, MemoryLayer, PrivacyLevel
    err = _require_args(args, "content")
    if err:
        return err
    try:
        entry = mf.add(
            content=str(args["content"]),
            category=args.get("category") or "general",
            tags=_to_list_str(args.get("tags")),
            importance=_to_importance(args.get("importance"), Importance.MEDIUM),
            layer=_to_layer(args.get("layer"), MemoryLayer.SHORT_TERM),
            privacy=PrivacyLevel.INTERNAL,
            source_agent=args.get("agent_id") or "",
            valid_from=_safe_float(args.get("valid_from"), 0.0, 0.0),
            valid_to=_safe_float(args.get("valid_to"), 0.0, 0.0),
        )
        return {"ok": True, "memory": _entry_to_dict(entry)}
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_memory_search(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "query")
    if err:
        return err
    actor = str(args.get("actor") or args.get("agent_id") or "")
    if not actor:
        return {"ok": False, "error": "memory_search requires a non-empty actor"}
    categories = [args["category"]] if args.get("category") else None
    use_emb = args.get("use_embedding", True)
    if not isinstance(use_emb, bool):
        use_emb = True
    # v6.3.2: explain 透传（默认 False 零开销；True 时每条结果携带得分分解）
    explain = args.get("explain", False)
    if not isinstance(explain, bool):
        explain = False
    res = mf.search(
        query=str(args["query"]),
        max_results=_safe_int(args.get("max_results", 5), 5, 1, 100),
        min_relevance=_safe_float(args.get("min_relevance", 0.0), 0.0, 0.0, 1.0),
        categories=categories,
        agent_id=actor,
        session_id=str(args.get("session_id") or ""),
        use_embedding=use_emb,
        explain=explain,
    )
    items = []
    for c in res.chunks:
        item = {
            "relevance_score": float(c.relevance_score),
            "memory_id": str(c.memory_id),
            "content": str(c.content),
            "category": str(c.category),
            "tags": list(getattr(c, "tags", None) or []),
            "layer": _clean(getattr(c, "layer", None)),
        }
        # v6.3.2: 仅 explain=true 时携带（不请求则响应形状与旧版完全一致）
        if explain:
            item["score_breakdown"] = getattr(c, "score_breakdown", None)
        items.append(item)
    return {"count": len(items), "results": items}


def h_memory_list(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = str(args.get("actor") or "")
    if not actor:
        return {"ok": False, "error": "memory_list requires a non-empty actor"}
    entries = mf.list(
        category=args.get("category") or None,
        layer=_to_layer(args.get("layer"), None),
        limit=_safe_int(args.get("limit", 20), 20, 1, 10000),
        offset=_safe_int(args.get("offset", 0), 0, 0),
        sort_by=str(args.get("sort_by", "created_at")),
        actor=actor,
        session_id=str(args.get("session_id") or ""),
    )
    return {"count": len(entries), "results": [_entry_to_dict(e) for e in entries]}


def h_memory_stats(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    stats = _clean(mf.stats(
        actor=_caller(args), session_id=str(args.get("session_id") or "")))
    # v6.9.27（O15）：附加 memory_report 关键健康摘要（仅聚合统计，
    # 不含明文/tags；不新增工具、不改动原 stats 返回字段）。
    if isinstance(stats, dict):
        try:
            rep = mf.memory_report()
            fts = rep.get("fts") or {}
            dbinfo = rep.get("database") or {}
            stats["memory_report"] = {
                "total_memories": int(rep.get("total_memories", 0) or 0),
                "trash_count": int(rep.get("trash_count", 0) or 0),
                "expired_ttl_count": int(rep.get("expired_ttl_count", 0) or 0),
                "fts_consistent": bool(fts.get("consistent", False))
                if isinstance(fts, dict) else False,
                "encrypted_at_rest": bool(rep.get("encrypted_at_rest", False)),
                "journal_mode": str(dbinfo.get("journal_mode", "unknown"))
                if isinstance(dbinfo, dict) else "unknown",
            }
        except Exception as e:  # 摘要不可用时降级省略，不影响原 stats
            _log(f"memory_report summary unavailable: {type(e).__name__}")
    return stats


def _caller(args: Dict[str, Any]) -> str:
    return str(args.get("actor") or args.get("agent_id") or "")


def h_memory_importance(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "memory_importance requires a non-empty actor"}
    return {"agent_id": actor, "result": _clean(
        mf.memory_importance(actor, actor=actor,
                             session_id=str(args.get("session_id") or "")))}


def h_memory_context(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "agent_id", "query")
    if err:
        return err
    agent_id = str(args["agent_id"])
    actor = _caller(args)
    if not actor or actor != agent_id:
        return {"ok": False, "error": "memory_context actor must match agent_id"}
    query = str(args["query"])
    token_budget = _safe_int(args.get("token_budget", 4000), 4000, 256, 128000)
    return {
        "agent_id": agent_id,
        "query": query,
        "token_budget": token_budget,
        "result": _clean(mf.memory_context(
            agent_id, query, max_tokens=token_budget, actor=actor,
            session_id=str(args.get("session_id") or ""))),
    }


def h_agent_emotion(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "agent_id")
    if err:
        return err
    agent_id = str(args["agent_id"])
    days = _safe_int(args.get("days", 30), 30, 1, 365)
    return {"agent_id": agent_id, "days": days,
            "result": _clean(mf.agent_emotion(
                agent_id, days=days, actor=_caller(args),
                session_id=str(args.get("session_id") or "")))}


def h_char_relationship(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "drama_id")
    if err:
        return err
    drama_id = str(args["drama_id"])
    char1_id = str(args.get("char1_id") or "")
    char2_id = str(args.get("char2_id") or "")
    if not char1_id or not char2_id:
        return {
            "drama_id": drama_id,
            "error": "char_relationship 需要同时提供 char1_id 和 char2_id",
            "hint": "传 char1_id + char2_id 可分析特定角色关系；仅传 drama_id 不足以完成分析",
        }
    result = mf.storage.char_relationship(drama_id, char1_id, char2_id)
    return {"drama_id": drama_id, "char1_id": char1_id, "char2_id": char2_id,
            "result": _clean(result)}


def h_drama_genre_trend(mf, _args: Dict[str, Any]) -> Dict[str, Any]:
    return {"result": _clean(mf.storage.drama_genre_trend())}


def h_drama_binge_score(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "drama_id")
    if err:
        return err
    drama_id = str(args["drama_id"])
    return {"drama_id": drama_id, "result": _clean(mf.storage.drama_binge_score(drama_id))}


# ===== v5.4.1 六大能力 MCP handlers =====

def h_memory_reflection(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "memory_reflection requires a non-empty actor"}
    days = _safe_int(args.get("days", 30), 30, 1, 365)
    return {"agent_id": actor, "days": days,
            "result": _clean(mf.memory_reflection(
                actor, days, actor=actor,
                session_id=str(args.get("session_id") or "")))}


def h_memory_lineage(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "memory_id")
    if err:
        return err
    memory_id = str(args["memory_id"])
    actor = _caller(args)
    session_id = str(args.get("session_id") or "")
    if not actor:
        return {"ok": False, "error": "memory not found or not accessible"}
    lineage = mf.memory_lineage(memory_id, actor=actor, session_id=session_id)
    if lineage.get("error"):
        return {"ok": False, "error": "memory not found or not accessible"}
    return {"memory_id": memory_id, "result": _clean(lineage)}


def h_memory_reinforce(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "memory_reinforce requires a non-empty actor"}
    days = _safe_int(args.get("days", 90), 90, 1, 365)
    limit = _safe_int(args.get("limit", 10), 10, 1, 50)
    return {"agent_id": actor, "days": days, "limit": limit,
            "result": _clean(mf.memory_reinforce(
                actor, days, limit, actor=actor,
                session_id=str(args.get("session_id") or "")))}


def h_drama_plot_thread(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "drama_id")
    if err:
        return err
    drama_id = str(args["drama_id"])
    return {"drama_id": drama_id, "result": _clean(mf.storage.drama_plot_thread(drama_id))}


def h_drama_episode_curve(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "drama_id")
    if err:
        return err
    drama_id = str(args["drama_id"])
    return {"drama_id": drama_id, "result": _clean(mf.storage.drama_episode_curve(drama_id))}


def h_drama_screen_time(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "drama_id")
    if err:
        return err
    drama_id = str(args["drama_id"])
    return {"drama_id": drama_id, "result": _clean(mf.storage.drama_screen_time(drama_id))}


# ===== v5.4.2 两大能力 MCP handlers =====

def _fed_admin_error(args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """全局联邦/ACL 管理仅保留无 actor 的受信 CLI 语义。"""
    if _caller(args):
        return {"ok": False, "error": "federated administration requires a trusted local CLI (no actor)"}
    return None


def _fed_actor(args: Dict[str, Any]) -> str:
    return _caller(args)


def h_fed_acl_add(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    denied = _fed_admin_error(args)
    if denied:
        return denied
    err = _require_args(args, "principal", "resource")
    if err:
        return err
    expires_hours = args.get("expires_hours")
    try:
        expires_hours = float(expires_hours) if expires_hours is not None else None
    except (TypeError, ValueError):
        expires_hours = None
    result = mf.federated_acl.add_rule(
        principal=str(args["principal"]),
        resource=str(args["resource"]),
        operations=str(args.get("operations", "read")),
        effect=str(args.get("effect", "allow")),
        priority=_safe_int(args.get("priority", 100), 100, 0, 10000),
        trust_min=_safe_float(args.get("trust_min", 0.0), 0.0, 0.0, 1.0),
        expires_hours=expires_hours,
        note=str(args.get("note", "")),
        created_by=_fed_actor(args))
    return _clean(result)


def h_fed_acl_remove(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    denied = _fed_admin_error(args)
    if denied:
        return denied
    err = _require_args(args, "rule_id")
    if err:
        return err
    return _clean(mf.federated_acl.remove_rule(
        str(args["rule_id"]), actor=_fed_actor(args)))


def h_fed_acl_list(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    denied = _fed_admin_error(args)
    if denied:
        return denied
    rules = mf.federated_acl.list_rules(
        principal=args.get("principal"),
        effect=args.get("effect"),
        limit=_safe_int(args.get("limit", 200), 200, 1, 1000))
    return {"count": len(rules), "rules": _clean(rules)}


def h_fed_acl_check(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "peer_id", "memory_id")
    if err:
        return err
    actor = _fed_actor(args)
    session_id = str(args.get("session_id") or "")
    peer_id = str(args["peer_id"])
    memory_id = str(args["memory_id"])
    peer = mf.federated.peers.get(peer_id)
    if peer is None or (actor and peer not in mf.federated._visible_peers(actor)):
        return _clean({"allowed": False, "effect": "deny",
                       "reason": "节点未注册或不可见", "matched_rule": None})
    entry = mf.federated._authorized_entry(memory_id, actor, session_id)
    if entry is None or (actor and not mf.federated._owns_memory(entry, actor)):
        return _clean({"allowed": False, "effect": "deny",
                       "reason": "记忆不存在或调用方不可管理", "matched_rule": None})
    # 信任度、分类、标签一律取服务端注册/存储真值，忽略客户端伪造上下文。
    result = mf.federated_acl.check_access(
        peer_id=peer_id,
        memory_id=memory_id,
        operation=str(args.get("operation", "read")),
        peer_trust=peer.trust_level,
        memory_category=entry.category,
        memory_tags=list(entry.tags or []))
    return _clean(result)


def h_fed_acl_stats(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    denied = _fed_admin_error(args)
    if denied:
        return denied
    return _clean(mf.federated_acl.acl_stats())


def h_share_conflict_list(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    limit = _safe_int(args.get("limit", 50), 50, 1, 500)
    actor = _fed_actor(args)
    session_id = str(args.get("session_id") or "")
    conflicts = mf.share_conflict.list_conflicts(
        status=args.get("status"), limit=limit,
        actor=actor, session_id=session_id)
    return {"count": len(conflicts), "conflicts": _clean(conflicts)}


def h_share_conflict_resolve(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "conflict_id", "strategy")
    if err:
        return err
    return _clean(mf.share_conflict.resolve(
        str(args["conflict_id"]), str(args["strategy"]),
        actor=_fed_actor(args),
        session_id=str(args.get("session_id") or ""),
    ))


def h_share_conflict_dismiss(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "conflict_id")
    if err:
        return err
    return _clean(mf.share_conflict.dismiss(
        str(args["conflict_id"]),
        actor=_fed_actor(args),
        session_id=str(args.get("session_id") or ""),
    ))


def h_share_conflict_stats(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    denied = _fed_admin_error(args)
    if denied:
        return denied
    return _clean(mf.share_conflict.stats())


# ===== v5.3.9 五大能力 MCP handlers =====

def h_intent_router(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "text")
    if err:
        return err
    result = mf.classify_intent(str(args["text"]), force=args.get("force"))
    return _clean(result)


def h_conflict_scan(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = _caller(args)
    return _clean(mf.scan_conflicts(
        category=args.get("category"),
        limit=_safe_int(args.get("limit", 500), 500, 1, 5000),
        apply_decay=bool(args.get("apply_decay", False)),
        actor=actor, session_id=str(args.get("session_id") or ""),
    ))


def h_skill_extract(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = _caller(args)
    return _clean(mf.extract_skills(
        category=args.get("category"),
        limit=_safe_int(args.get("limit", 2000), 2000, 1, 50000),
        min_cluster_size=max(1, _safe_int(args.get("min_cluster_size", 2), 2, 1, 100)),
        actor=actor, session_id=str(args.get("session_id") or ""),
    ))


def h_rerank_search(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "query")
    if err:
        return err
    actor = _caller(args)
    return _clean(mf.search_enhanced(
        query=str(args["query"]),
        max_results=min(50, max(1, _safe_int(args.get("max_results", 10), 10, 1, 50))),
        expand=bool(args.get("expand", True)),
        rerank=bool(args.get("rerank", True)),
        actor=actor, session_id=str(args.get("session_id") or ""),
    ))


def h_session_focus(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    raw_msgs = args.get("messages") or []
    msgs: List[Dict[str, Any]] = []
    for i, m in enumerate(raw_msgs, 1):
        if not isinstance(m, dict):
            continue
        msgs.append({
            "id": str(m.get("id") or f"m{i}"),
            "role": str(m.get("role") or "user").lower(),
            "content": str(m.get("content") or ""),
            "timestamp": float(m.get("timestamp") or i),
        })
    return _clean(mf.session_focus(
        msgs,
        window_size=max(5, _safe_int(args.get("window_size", 40), 40, 5, 500)),
        augment_query=args.get("augment_query"),
    ))


def h_rebuild_embeddings(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    batch_size = _safe_int(args.get("batch_size", 100), 100, 1, 1000)
    return _clean(mf.rebuild_embeddings(batch_size=batch_size))


def h_embedding_status(mf, _args: Dict[str, Any]) -> Dict[str, Any]:
    return _clean(mf.get_embedding_status())


def h_memory_diff(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "version_a", "version_b")
    if err:
        return err
    actor = _caller(args)
    return _clean(mf.memory_diff(
        str(args["version_a"]),
        str(args["version_b"]),
        actor=actor, session_id=str(args.get("session_id") or ""),
    ))


def h_memory_supersede(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    err = _require_args(args, "id", "content")
    if err:
        return err
    try:
        new_id = mf.supersede(
            entry_id=str(args["id"]),
            content=str(args["content"]),
            category=args.get("category"),
            tags=_to_list_str(args["tags"]) if args.get("tags") else None,
            importance=_to_importance(args["importance"], None) if args.get("importance") else None,
            layer=_to_layer(args["layer"], None) if args.get("layer") else None,
            actor=args.get("agent_id") or "",
            valid_from=_safe_float(args.get("valid_from"), 0.0, 0.0) or None,
        )
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    if not new_id:
        return {"ok": False, "error": "memory not found or not accessible"}
    return {"ok": True, "new_id": new_id}


def h_memory_valid_at(mf, args: Dict[str, Any]) -> Dict[str, Any]:
    actor = str(args.get("actor") or "")
    if not actor:
        return {"ok": False, "error": "memory_valid_at requires a non-empty actor"}
    ts_raw = args.get("ts")
    ts_v = None if ts_raw is None else _safe_float(ts_raw, 0.0, 0.0)
    entries = mf.valid_at(
        timestamp=ts_v,
        category=args.get("category"),
        limit=_safe_int(args.get("limit", 50), 50, 1, 500),
        actor=actor,
        session_id=args.get("session_id") or "",
    )
    return {
        "as_of": ts_v,
        "total": len(entries),
        "memories": [_entry_to_dict(e) for e in entries],
    }


def h_memory_agent_pin(mf, args):
    err = _require_args(args, "id")
    if err:
        return err
    try:
        ok = mf.agent_pin(str(args["id"]), importance=args.get("importance"),
                          actor=args.get("agent_id") or "")
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    return {"ok": ok}


def h_memory_agent_forget(mf, args):
    err = _require_args(args, "id")
    if err:
        return err
    try:
        ok = mf.agent_forget(str(args["id"]), reason=args.get("reason") or "",
                             actor=args.get("agent_id") or "")
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    return {"ok": ok}


def h_memory_agent_decay_boost(mf, args):
    err = _require_args(args, "id")
    if err:
        return err
    try:
        ok = mf.agent_decay_boost(
            str(args["id"]),
            amount=_safe_float(args.get("amount", 1.0), 1.0, 0.1, 10.0),
            actor=args.get("agent_id") or "")
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    return {"ok": ok}


def h_memory_connector_ingest(mf, args):
    err = _require_args(args, "connector", "source")
    if err:
        return err
    try:
        stats = mf.connector_ingest(
            str(args["connector"]), str(args["source"]),
            category=args.get("category"),
            source_agent=_caller(args) or "connector")
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    return {"ok": True, "stats": stats}


def h_experience_record(mf, args):
    err = _require_args(args, "task")
    if err:
        return err
    try:
        case = mf.record_experience(
            task=str(args["task"]), content=args.get("content", ""),
            result=args.get("result", ""),
            outcome=str(args.get("outcome", "success") or "success"),
            duration_seconds=float(args.get("duration_seconds", 0.0) or 0.0),
            tags=args.get("tags"), source_memory_ids=args.get("source_memory_ids"),
            agent_id=_caller(args) or str(args.get("agent_id", "") or ""))
        return {"ok": True, "case": case}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_chat_import(mf, args):
    data = args.get("data")
    if not isinstance(data, dict):
        return {"ok": False, "error": "Field 'data' must be an object"}
    try:
        return {"ok": True, **mf.import_chat_history(
            data, dry_run=bool(args.get("dry_run", False)))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_timeline_viz(mf, args):
    try:
        days = int(args.get("days", 365))
    except (TypeError, ValueError):
        return {"ok": False, "error": "days must be an integer between 1 and 3650"}
    if not 1 <= days <= 3650:
        return {"ok": False, "error": "days must be between 1 and 3650"}
    try:
        return {"ok": True, **mf.timeline_visual(
            category=args.get("category") or None, days=days,
            actor=_caller(args), session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_gdpr_report(mf, args):
    if _caller(args):
        return {"ok": False, "error": "Global GDPR report requires a trusted local administrator"}
    try:
        return {"ok": True, **mf.gdpr_report()}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_gdpr_erase(mf, args):
    if _caller(args):
        return {"ok": False, "error": "Global erase requires a trusted local administrator"}
    if args.get("confirm") is not True:
        return {"ok": False,
                "error": "被遗忘权操作不可逆：必须显式传 confirm=true"}
    try:
        res = mf.gdpr_erase_all(
            backup=bool(args.get("backup", True)),
            actor="mcp_gdpr_erase")
        return {"ok": True, "status": "erased", **res}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_memory_compress(mf, args):
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "memory_compress requires a non-empty actor"}
    try:
        kwargs = {}
        if "threshold" in args:
            kwargs["threshold"] = float(args["threshold"])
        if "dry_run" in args:
            kwargs["dry_run"] = bool(args["dry_run"])
        if "categories" in args:
            kwargs["categories"] = args["categories"]
        if "min_cluster_size" in args:
            kwargs["min_cluster_size"] = int(args["min_cluster_size"])
        kwargs["actor"] = actor
        kwargs["session_id"] = str(args.get("session_id") or "")
        return {"ok": True, **mf.compress_memories(**kwargs)}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_pack_export(mf, args):
    try:
        return {"ok": True, **mf.skill_pack_export(actor=_caller(args))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_pack_import(mf, args):
    pack = args.get("pack")
    if not isinstance(pack, dict):
        return {"ok": False, "error": "Field 'pack' must be an object"}
    try:
        v = mf.skill_pack_validate(pack)
        if not v.get("valid"):
            return {"ok": False, "error": "Invalid skill pack",
                    "details": v.get("errors")}
        return {"ok": True, **mf.skill_pack_import(
            pack, mode=args.get("mode", "merge"), actor=_caller(args))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_memory_evolve(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.evolve_memory(
            args["memory_id"], content=args.get("content"),
            category=args.get("category"), reason=args.get("reason", ""),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_memory_evolution_history(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        return {"ok": True, "memory_id": args["memory_id"],
                "evolutions": mf.list_evolutions(
                    args["memory_id"],
                    limit=_safe_int(args.get("limit", 50) or 50, 50, 1, 500),
                    actor=_caller(args),
                    session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_memory_learn_outcome(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.learn_from_outcome(
            args["memory_id"], outcome=args.get("outcome", "success"),
            note=args.get("note", ""), actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_passport_export(mf, args):
    try:
        actor = _caller(args)
        return {"ok": True, **mf.passport_export(
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_passport_import(mf, args):
    pp = args.get("passport")
    if not isinstance(pp, dict):
        return {"ok": False, "error": "Field 'passport' must be an object"}
    try:
        actor = _caller(args)
        return {"ok": True, **mf.passport_import(
            pp, mode=args.get("mode", "merge"), actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_passport_revoke(mf, args):
    err = _require_args(args, "passport_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.passport_revoke(
            args["passport_id"], actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_forget_explain(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.forget_explain(
            args["memory_id"], actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_forget_run(mf, args):
    try:
        # v6.1.2：接通 days 冷却窗口（此前 core 有参数但三层都传不进去）
        actor = _caller(args)
        return {"ok": True, **mf.forget_run(
            dry_run=bool(args.get("dry_run", False)),
            days=_safe_int(args.get("days", 30), default=30, lo=0, hi=3650),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_follow_up_create(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.follow_up_create(
            args["memory_id"], note=args.get("note", ""),
            due_at=float(args.get("due_at", 0) or 0), actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_follow_up_due(mf, args):
    try:
        actor = _caller(args)
        return {"ok": True, "due": mf.follow_up_due(
            limit=_safe_int(args.get("limit", 20), 20, 1, 500),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_follow_up_resolve(mf, args):
    err = _require_args(args, "follow_up_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.follow_up_resolve(
            args["follow_up_id"], actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_follow_up_nag(mf, args):
    try:
        actor = _caller(args)
        return {"ok": True, **mf.follow_up_nag(
            interval_hours=float(args.get("interval_hours", 24.0) or 24.0),
            max_nags=_safe_int(args.get("max_nags", 3), 3, 1, 100),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


# ---------------------------------------------------------------------------
# v6.0.0 正式版：v6 端口总览 + 多 Agent 空间 + 6G AI 记忆预览 handlers
# ---------------------------------------------------------------------------

def h_v6_status(mf, _args):
    try:
        return {"ok": True, **mf.v6_status()}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_create(mf, args):
    err = _require_args(args, "name")
    if err:
        return err
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "space_create requires a non-empty actor"}
    try:
        return {"ok": True, **mf.multi_agent.create_space(
            name=args["name"], owner_agent=actor,
            description=args.get("description", ""),
            policy=args.get("policy", "shared"))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_list(mf, args):
    try:
        return {"ok": True, "spaces": mf.multi_agent.list_spaces(
            agent_id=_caller(args))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_join(mf, args):
    err = _require_args(args, "space")
    if err:
        return err
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "space_join requires a non-empty actor"}
    try:
        return {"ok": True, **mf.multi_agent.add_member(
            space_ref=args["space"], agent_id=actor,
            role="reader", actor=actor)}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_add_member(mf, args):
    err = _require_args(args, "space", "member_agent")
    if err:
        return err
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "space_add_member requires a non-empty actor"}
    try:
        return {"ok": True, **mf.multi_agent.add_member(
            space_ref=args["space"], agent_id=args["member_agent"],
            role=args.get("role", "reader"), actor=actor)}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_share(mf, args):
    err = _require_args(args, "space", "memory_id")
    if err:
        return err
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "space_share requires a non-empty actor"}
    try:
        return {"ok": True, **mf.multi_agent.share_memory(
            space_ref=args["space"], memory_id=args["memory_id"],
            actor=actor)}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_memories(mf, args):
    err = _require_args(args, "space")
    if err:
        return err
    actor = _caller(args)
    if not actor:
        return {"ok": False, "error": "space_memories requires a non-empty actor"}
    try:
        return {"ok": True, **mf.multi_agent.list_space_memories(
            space_ref=args["space"], actor=actor,
            limit=_safe_int(args.get("limit", 50) or 50, 50, 1, 500))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_space_stats(mf, args):
    actor = _caller(args)
    space_ref = args.get("space", "")
    if actor and not space_ref:
        return {"ok": False, "error": "space_stats requires a space for scoped callers"}
    if actor:
        space = mf.multi_agent._resolve_space(space_ref)
        if space is None or not mf.multi_agent.check_permission(
                space.space_id, actor):
            return {"ok": False, "error": "space not found or not accessible"}
    try:
        return {"ok": True, **mf.multi_agent.space_stats(space_ref=space_ref)}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_open(mf, args):
    try:
        cfg = args.get("config")
        if cfg is not None and not isinstance(cfg, dict):
            return {"ok": False, "error": "Field 'config' must be an object"}
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.open_preview_channel(
            cfg, actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_close(mf, args):
    err = _require_args(args, "channel_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.close_preview_channel(
            args["channel_id"], purge=bool(args.get("purge", True)),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_channels(mf, args):
    try:
        actor = _caller(args)
        return {"ok": True, "channels": mf.memory_preview.list_preview_channels(
            include_closed=bool(args.get("include_closed", False)),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_snapshot(mf, args):
    err = _require_args(args, "channel_id", "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.snapshot_memory(
            args["channel_id"], args["memory_id"], actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_distill(mf, args):
    mids = args.get("memory_ids")
    if not isinstance(mids, list) or not mids:
        return {"ok": False, "error": "Missing 'memory_ids' array field"}
    try:
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.distill_context(
            mids, max_tokens=_safe_int(args.get("max_tokens", 2000), 2000, 1, 128000),
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_index(mf, args):
    try:
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.incremental_index_stats(
            actor=actor, session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_preview_timeline(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    try:
        actor = _caller(args)
        return {"ok": True, **mf.memory_preview.timeline(
            args["memory_id"], actor=actor,
            session_id=str(args.get("session_id") or ""))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_distill(mf, args):
    try:
        stats = mf.distill_skills(
            min_cluster_size=int(args.get("min_cluster_size", 2) or 2),
            max_skills=int(args.get("max_skills", 50) or 50),
            actor=_caller(args), session_id=str(args.get("session_id") or ""))
        return {"ok": True, **stats}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_match(mf, args):
    err = _require_args(args, "query")
    if err:
        return err
    try:
        return {"ok": True, "query": args["query"],
                "skills": mf.skill_match(str(args["query"]),
                                          limit=_safe_int(
                                              args.get("limit", 5) or 5, 5, 1, 50),
                                          actor=_caller(args))}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_render(mf, args):
    err = _require_args(args, "name")
    if err:
        return err
    try:
        params = args.get("params") or {}
        out = mf.skill_render(str(args["name"]), actor=_caller(args), **params)
        if out is None:
            return {"ok": False, "error": f"skill not found: {args['name']}"}
        return {"ok": True, "rendered": out}
    except (ValueError, TypeError) as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_skill_stats(mf, args):
    try:
        return {"ok": True, "stats": mf.skill_stats(actor=_caller(args))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_graph_stats(mf, args):
    try:
        return {"ok": True, "stats": mf.graph_stats(
            actor=_caller(args), session_id=str(args.get("session_id") or ""))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_graph_related(mf, args):
    err = _require_args(args, "entity")
    if err:
        return err
    try:
        return {"ok": True, "entity": args["entity"],
                "related": mf.graph_related(
                    str(args["entity"]), depth=int(args.get("depth", 2)),
                    max_results=int(args.get("max_results", 20) or 20),
                    actor=_caller(args),
                    session_id=str(args.get("session_id") or ""))}
    except Exception as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_graph_extract(mf, args):
    try:
        mid = args.get("memory_id", "") or ""
        actor = _caller(args)
        session_id = str(args.get("session_id") or "")
        stats = (mf.extract_graph(memory_id=mid, actor=actor, session_id=session_id)
                 if mid else mf.extract_graph(actor=actor, session_id=session_id))
        return {"ok": True, **stats}
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}


def h_conflict_reconcile(mf, args):
    actor = _caller(args)
    if not actor:
        return {"ok": False,
                "error": "conflict_reconcile requires a non-empty actor"}
    try:
        auto = args.get("auto", True)
        if not isinstance(auto, bool):
            raise ValueError("Field 'auto' must be a boolean")
        result = mf.reconcile_conflicts(
            memory_ids=args.get("memory_ids"), auto=auto,
            actor=actor, session_id=str(args.get("session_id") or ""))
    except ValueError as e:
        return {"ok": False, "error": _safe_error_msg(e)}
    return {"ok": True, **result}



# ---------------------------------------------------------------------------
# v5.8.6 新增：联邦共享 MCP 工具（对等节点管理 + 跨节点共享/检索）
# ---------------------------------------------------------------------------
def h_fed_peer_register(mf, args):
    denied = _fed_admin_error(args)
    if denied:
        return denied
    err = _require_args(args, "peer_id", "name")
    if err:
        return err
    return _clean(mf.federated.register_peer(
        str(args["peer_id"]), str(args["name"]),
        trust_level=_safe_float(args.get('trust_level', 0.5), 0.5, 0.0, 1.0),
        shared_categories=args.get('shared_categories')))


def h_fed_peer_remove(mf, args):
    denied = _fed_admin_error(args)
    if denied:
        return denied
    err = _require_args(args, "peer_id")
    if err:
        return err
    return _clean(mf.federated.remove_peer(str(args["peer_id"])))


def h_fed_peer_list(mf, args):
    return _clean([p.to_dict() for p in mf.federated.get_peers(actor=_fed_actor(args))])


def h_fed_memory_share(mf, args):
    err = _require_args(args, "memory_id", "peer_ids")
    if err:
        return err
    peer_ids = args["peer_ids"]
    if not isinstance(peer_ids, list):
        return {"ok": False, "error": "peer_ids must be an array"}
    return _clean(mf.federated.share_memory(
        str(args["memory_id"]), [str(pid) for pid in peer_ids],
        access_policy=str(args.get('access_policy', 'read_only')),
        expires_hours=args.get('expires_hours'),
        actor=_fed_actor(args), session_id=str(args.get("session_id") or "")))


def h_fed_memory_revoke(mf, args):
    err = _require_args(args, "memory_id")
    if err:
        return err
    peer_ids = args.get("peer_ids")
    if peer_ids is not None and not isinstance(peer_ids, list):
        return {"ok": False, "error": "peer_ids must be an array"}
    return _clean(mf.federated.revoke_share(
        str(args["memory_id"]),
        [str(pid) for pid in peer_ids] if peer_ids is not None else None,
        actor=_fed_actor(args), session_id=str(args.get("session_id") or "")))


def h_fed_memory_list_shared(mf, args):
    records = mf.federated.get_shared_memories(
        peer_id=str(args["peer_id"]) if args.get("peer_id") else None,
        actor=_fed_actor(args), session_id=str(args.get("session_id") or ""))
    return _clean([{
        "memory_id": s.memory_id,
        "original_peer": s.original_peer,
        "shared_with": list(s.shared_with),
        "access_count": dict(s.access_count),
        "shared_at": s.shared_at,
        "expires_at": s.expires_at,
        "access_policy": s.access_policy,
    } for s in records])


def h_fed_search(mf, args):
    err = _require_args(args, "query")
    if err:
        return err
    peer_ids = args.get("peer_ids")
    if peer_ids is not None and not isinstance(peer_ids, list):
        return {"ok": False, "error": "peer_ids must be an array"}
    return _clean(mf.federated.federated_search(
        str(args["query"]),
        peer_ids=[str(pid) for pid in peer_ids] if peer_ids is not None else None,
        max_per_peer=_safe_int(args.get('max_per_peer', 5), 5, 1, 50),
        actor=_fed_actor(args), session_id=str(args.get("session_id") or "")))


def h_fed_stats(mf, args):
    return _clean(mf.federated.compute_federated_stats(
        actor=_fed_actor(args), session_id=str(args.get("session_id") or "")))

HANDLERS: Dict[str, Any] = {
    "memory_add": h_memory_add,
    "memory_search": h_memory_search,
    "memory_list": h_memory_list,
    "memory_stats": h_memory_stats,
    "memory_importance": h_memory_importance,
    "memory_context": h_memory_context,
    "agent_emotion": h_agent_emotion,
    "char_relationship": h_char_relationship,
    "drama_genre_trend": h_drama_genre_trend,
    "drama_binge_score": h_drama_binge_score,
    # v5.4.1 新增
    "memory_reflection": h_memory_reflection,
    "memory_lineage": h_memory_lineage,
    "memory_reinforce": h_memory_reinforce,
    "drama_plot_thread": h_drama_plot_thread,
    "drama_episode_curve": h_drama_episode_curve,
    "drama_screen_time": h_drama_screen_time,
    # v5.4.2 新增
    "fed_acl_add": h_fed_acl_add,
    "fed_acl_remove": h_fed_acl_remove,
    "fed_acl_list": h_fed_acl_list,
    "fed_acl_check": h_fed_acl_check,
    "fed_acl_stats": h_fed_acl_stats,
    "share_conflict_list": h_share_conflict_list,
    "share_conflict_resolve": h_share_conflict_resolve,
    "share_conflict_dismiss": h_share_conflict_dismiss,
    "share_conflict_stats": h_share_conflict_stats,
    # v5.3.9 新增
    "intent_router": h_intent_router,
    "conflict_scan": h_conflict_scan,
    "skill_extract": h_skill_extract,
    "rerank_search": h_rerank_search,
    "session_focus": h_session_focus,
    # v5.4.5 新增向量检索
    "rebuild_embeddings": h_rebuild_embeddings,
    "embedding_status": h_embedding_status,
    # v5.5.8 新增
    "memory_diff": h_memory_diff,
    # v5.7.6 新增：Bi-temporal 事实时序
    "memory_supersede": h_memory_supersede,
    "memory_valid_at": h_memory_valid_at,
    # v5.7.7 新增：Agent 记忆治理 + 连接器 + 冲突调和
    "memory_agent_pin": h_memory_agent_pin,
    "memory_agent_forget": h_memory_agent_forget,
    "memory_agent_decay_boost": h_memory_agent_decay_boost,
    "memory_connector_ingest": h_memory_connector_ingest,
    "conflict_reconcile": h_conflict_reconcile,
    # v5.7.9 新增：知识图谱
    "memory_graph_stats": h_graph_stats,
    "memory_graph_related": h_graph_related,
    "memory_graph_extract": h_graph_extract,
    # v5.8.0 新增：程序性记忆 / 经验蒸馏
    "memory_experience_record": h_experience_record,
    "memory_skill_distill": h_skill_distill,
    "memory_skill_match": h_skill_match,
    "memory_skill_render": h_skill_render,
    "memory_skill_stats": h_skill_stats,
    # v5.8.6 新增：联邦共享 MCP
    "fed_peer_register": h_fed_peer_register,
    "fed_peer_remove": h_fed_peer_remove,
    "fed_peer_list": h_fed_peer_list,
    "fed_memory_share": h_fed_memory_share,
    "fed_memory_revoke": h_fed_memory_revoke,
    "fed_memory_list_shared": h_fed_memory_list_shared,
    "fed_search": h_fed_search,
    "fed_stats": h_fed_stats,
    # v6.0.0 功能 1-8
    "chat_import": h_chat_import,
    "timeline_viz": h_timeline_viz,
    "gdpr_report": h_gdpr_report,
    "gdpr_erase": h_gdpr_erase,
    "memory_compress": h_memory_compress,
    "skill_pack_export": h_skill_pack_export,
    "skill_pack_import": h_skill_pack_import,
    "memory_evolve": h_memory_evolve,
    "memory_evolution_history": h_memory_evolution_history,
    "memory_learn_outcome": h_memory_learn_outcome,
    "passport_export": h_passport_export,
    "passport_import": h_passport_import,
    "passport_revoke": h_passport_revoke,
    "forget_explain": h_forget_explain,
    "forget_run": h_forget_run,
    "follow_up_create": h_follow_up_create,
    "follow_up_due": h_follow_up_due,
    "follow_up_resolve": h_follow_up_resolve,
    "follow_up_nag": h_follow_up_nag,
    # v6.0.0 正式版：v6 端口总览 + 多 Agent 空间 + 6G AI 记忆预览
    "v6_status": h_v6_status,
    "space_create": h_space_create,
    "space_list": h_space_list,
    "space_join": h_space_join,
    "space_add_member": h_space_add_member,
    "space_share": h_space_share,
    "space_memories": h_space_memories,
    "space_stats": h_space_stats,
    "preview_open": h_preview_open,
    "preview_close": h_preview_close,
    "preview_channels": h_preview_channels,
    "preview_snapshot": h_preview_snapshot,
    "preview_distill": h_preview_distill,
    "preview_index": h_preview_index,
    "preview_timeline": h_preview_timeline,
}


# ---------------------------------------------------------------------------
# MCP request dispatcher
# ---------------------------------------------------------------------------

def _handle_initialize(request: Dict[str, Any]) -> Dict[str, Any]:
    # v6.6.2（F6）修复：不再向客户端回发 notifications/initialized——按 MCP
    # 协议该通知是客户端→服务端的方向确认，服务端回发属于方向错误的多余帧，
    # 严格客户端会把 initialize 响应错位到第二帧并报「意外通知」。
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}, "logging": {}},
        "serverInfo": {"name": "mindforge", "version": __version__},
    }


def _handle_tools_list(_request: Dict[str, Any]) -> Dict[str, Any]:
    return {"tools": list(TOOL_SCHEMAS)}


def _is_tool_error(result: Any) -> bool:
    """判断 handler 返回值是否表示「工具执行失败」。

    v6.1.2 修复：本项目的 handler 有两种失败写法——`{"ok": False, "error": ...}`
    （参数校验、_require_args）与 `{"success": False, "error": ...}`（core 门面
    直接透传）。此前 `_handle_tools_call` 无论成败都返回同一个成功信封，MCP 客户端
    只能解析文本才知道失败，把报错当结果用（例如自动化流程会以为写入成功）。

    只认显式的 False：`ok`/`success` 缺失或为真值都按成功处理，避免把
    「返回体恰好带 success 字段」的正常结果误判为失败。
    """
    if not isinstance(result, dict):
        return False
    return result.get("ok") is False or result.get("success") is False


class _JsonRpcError(ValueError):
    """携带 JSON-RPC 错误码的协议级异常（v6.6.2 F4 新增）。

    serve_forever 捕获后按 code/message 回错误帧，而不是折叠进
    -32000 Internal server error——客户端需要区分「参数/调用名错了」
    （-32602 Invalid params）与「服务端内部故障」（-32000）。
    继承 ValueError：v6.6.2 前本路径 raise ValueError（v6.6.2 前的契约，
    test_v558 断言仍成立），外部 except ValueError 的兼容面不破坏。
    """

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_FEDERATED_TOOL_NAMES = {
    name for name in HANDLERS
    if name.startswith("fed_") or name.startswith("share_conflict_")
}


# v6.7.11 最小权限：只读模式下仅放行明确无副作用的查询类工具（fail-closed：
# 未列入白名单的一律拒绝）。默认 MINDFORGE_READONLY=0 时本表不生效，存量不变。
_READONLY_TOOLS = frozenset({
    "memory_search", "memory_list", "memory_stats", "memory_importance",
    "memory_context", "memory_reflection", "memory_lineage", "memory_diff",
    "memory_valid_at", "memory_evolution_history", "memory_reinforce",
    "memory_graph_stats", "memory_graph_related",
    "memory_skill_match", "memory_skill_render", "memory_skill_stats",
    "agent_emotion", "char_relationship", "drama_genre_trend",
    "drama_binge_score", "drama_plot_thread", "drama_episode_curve",
    "drama_screen_time", "fed_acl_list", "fed_acl_check", "fed_acl_stats",
    "share_conflict_list", "share_conflict_stats", "intent_router",
    "conflict_scan", "rerank_search", "embedding_status", "fed_peer_list",
    "fed_memory_list_shared", "fed_search", "fed_stats", "timeline_viz",
    "gdpr_report", "forget_explain", "follow_up_due", "v6_status",
    "space_list", "space_memories", "space_stats", "preview_channels",
    "preview_snapshot", "preview_timeline", "capabilities",
})


def _readonly_enabled() -> bool:
    """MINDFORGE_READONLY=1 时仅允许 _READONLY_TOOLS 白名单工具。

    叠加 MINDFORGE_MCP_DISABLED_TOOLS（逗号分隔工具名）：无论只读开关如何，
    列名工具一律拒绝（权限策略，优先级高于白名单；不改变 TOOL_SCHEMAS 90 个）。
    """
    return os.environ.get("MINDFORGE_READONLY", "0").strip().lower() in (
        "1", "true", "yes", "on")


def _disabled_tools() -> frozenset:
    raw = os.environ.get("MINDFORGE_MCP_DISABLED_TOOLS", "") or ""
    return frozenset(n.strip() for n in raw.split(",") if n.strip())


def _handle_tools_call(mf, request: Dict[str, Any], actor: str = "") -> Dict[str, Any]:
    params = request.get("params") or {}
    # v6.6.2（F4）修复：params 非对象与未知工具名按 JSON-RPC 2.0 规范回
    # -32602 Invalid params；此前 raise ValueError 被 serve_forever 顶层
    # except 统一折叠成 -32000，客户端无法区分调用错误与服务端故障。
    if not isinstance(params, dict):
        raise _JsonRpcError(-32602, "Invalid params: expected object")
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        arguments = {}
    if name not in HANDLERS:
        raise _JsonRpcError(-32602, f"Unknown tool: {name}")
    if name in _disabled_tools():
        # v6.9.27（Y14）：细粒度工具禁用，写 stderr 审计日志（不记录参数明文）
        _log(f"audit: tool '{name}' blocked by MINDFORGE_MCP_DISABLED_TOOLS "
             f"(actor={actor or '-'})")
        raise _JsonRpcError(
            -32601,
            f"Method not found / disabled: tool '{name}' disabled by server policy",
        )
    if _readonly_enabled() and name not in _READONLY_TOOLS:
        # 只读实例：非白名单工具按工具层失败返回（isError），不执行副作用
        return {
            "content": [{"type": "text", "text": json.dumps({
                "ok": False,
                "error": f"Read-only mode (MINDFORGE_READONLY=1): tool '{name}' disabled",
            }, ensure_ascii=False)}],
            "isError": True,
        }
    if name in _FEDERATED_TOOL_NAMES:
        # 联邦工具的身份只能由服务端注入；无服务端 actor 时表示受信
        # 本机 CLI，必须清除客户端伪造的 actor/agent_id，而不是回落采信。
        arguments = {k: v for k, v in arguments.items()
                     if k not in ("actor", "agent_id")}
    if actor:
        if name == "agent_emotion" and arguments.get("agent_id"):
            arguments = {**arguments, "actor": actor}
        else:
            arguments = {**arguments, "actor": actor, "agent_id": actor}
    result = HANDLERS[name](mf, arguments)
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    envelope: Dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    # MCP spec：工具层失败用 isError 标记（JSON-RPC 本身仍是成功响应，
    # 失败信息随 content 返回，客户端据此区分「查询无结果」与「调用出错」）。
    if _is_tool_error(result):
        envelope["isError"] = True
    return envelope


def _parse_args(argv: List[str]) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "db_path": None, "key_file": None, "auth_secret": None, "password": None,
    }
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--db-path" and i + 1 < len(argv):
            cfg["db_path"] = argv[i + 1]
            i += 2
        elif a.startswith("--db-path="):
            cfg["db_path"] = a.split("=", 1)[1]
            i += 1
        elif a == "--key-file" and i + 1 < len(argv):
            cfg["key_file"] = argv[i + 1]
            i += 2
        elif a.startswith("--key-file="):
            cfg["key_file"] = a.split("=", 1)[1]
            i += 1
        elif a == "--auth-secret" and i + 1 < len(argv):
            cfg["auth_secret"] = argv[i + 1]
            i += 2
        elif a.startswith("--auth-secret="):
            cfg["auth_secret"] = a.split("=", 1)[1]
            i += 1
        elif a == "--password" and i + 1 < len(argv):
            cfg["password"] = argv[i + 1]
            i += 2
        elif a.startswith("--password="):
            cfg["password"] = a.split("=", 1)[1]
            i += 1
        else:
            i += 1
    return cfg


def _auth_error_code(msg: Dict[str, Any], expected_secret: str):
    """返回 None（认证通过）或 (code, message)。畸形参数 -32602，认证失败 -32001。"""
    params = msg.get("params")
    if params is not None and not isinstance(params, dict):
        return (-32602, "Invalid params: expected object")
    if isinstance(params, dict) and params.get("_meta") is not None \
            and not isinstance(params["_meta"], dict):
        return (-32602, "Invalid params: _meta must be object")
    if isinstance(params, dict) and isinstance(params.get("_meta"), dict) \
            and params["_meta"].get("authSecret") is not None \
            and not isinstance(params["_meta"]["authSecret"], str):
        return (-32602, "Invalid params: authSecret must be string")
    if _check_auth(msg, expected_secret):
        return None
    return (-32001, "Authentication failed")


def _check_auth(msg: Dict[str, Any], expected_secret: str) -> bool:
    """认证检查：initialize 请求须携带 _meta.authSecret，与 shared-secret 比对。

    v6.9.27（O6）：params / _meta / authSecret 类型畸形时返回 False（绝不抛
    AttributeError），由调用方回 -32001 认证失败，连接保持存活。
    """
    if not expected_secret:
        return True
    if not isinstance(msg, dict):
        return False
    params = msg.get("params")
    if not isinstance(params, dict):
        return False
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return False
    client_secret = meta.get("authSecret", "")
    if not isinstance(client_secret, str):
        return False
    import hmac as _hmac
    return _hmac.compare_digest(client_secret, expected_secret)


# v5.6.5 P2 #17：认证态改为下方加锁的 _AuthState 持有者（不再用裸全局 bool）
_AUTH_IDLE_TIMEOUT = 30 * 60  # 30 分钟无活动自动登出（P2 #16 修复）


class _AuthState:
    """线程安全的认证状态（v5.6.5 P2 #17）。

    此前认证态是裸全局 bool，多线程下读改写无原子保护；空闲时间戳改用
    time.monotonic（P3 #23），不受系统墙上时钟回拨影响。
    """

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self.authed = False
        self.last_activity = 0.0

    def reset(self) -> None:
        with self._lock:
            self.authed = False
            self.last_activity = 0.0

    def login(self, now: float) -> None:
        with self._lock:
            self.authed = True
            self.last_activity = now

    def is_authed(self) -> bool:
        with self._lock:
            return self.authed

    def authorize(self, now: float, timeout: float):
        """已认证则刷新活跃时间返回 True；过期登出返回 'expired'；未认证 False。"""
        with self._lock:
            if not self.authed:
                return False
            if now - self.last_activity > timeout:
                self.authed = False
                self.last_activity = 0.0
                return "expired"
            self.last_activity = now
            return True


def serve_forever(db_path: Optional[str] = None, key_file: Optional[str] = None,
                  auth_secret: Optional[str] = None,
                  password: Optional[str] = None) -> int:
    from mindforge import MindForge
    if not db_path:
        # v5.6.5 P2 #18：与 CLI 统一默认数据库路径（core.paths 单点真值）
        from mindforge.core.paths import get_default_db_path
        db_path = get_default_db_path()
    _log(f"db: {db_path}")
    from mindforge.core.paths import encryption_config
    resolved_key, encrypted = encryption_config(db_path, key_file)
    mf = None
    if encrypted:
        # v6.9.27（O3）：支持加密库经标准 init_with_password 解锁启动。
        # 口令优先级与 CLI 一致：MINDFORGE_PASSWORD > --password 参数；
        # 无口令或口令错误一律 fail-closed（退出码 2），绝不按明文库打开。
        pwd = os.environ.get("MINDFORGE_PASSWORD", "") or password or ""
        if not pwd:
            _log("ERROR: encrypted database requires password unlocking. "
                 "Set MINDFORGE_PASSWORD or pass --password. Refusing to start.")
            return 2
        try:
            mf = MindForge(db_path=db_path, key_file=resolved_key, encrypted=True)
            mf.init_with_password(pwd)
            if getattr(mf, "_pending_encryption", False):
                raise RuntimeError("encryption engine not ready after unlock")
        except Exception as exc:
            _log(f"ERROR: failed to unlock encrypted database ({type(exc).__name__}). "
                 "Check password / key file. Refusing to start.")
            if mf is not None:
                try:
                    mf.close()
                except Exception:
                    pass
            return 2
        pwd = ""
        _log("encrypted database unlocked via init_with_password")
    else:
        mf = MindForge(db_path=db_path, key_file=resolved_key, encrypted=False)

    # v5.6.5 P2 #17：认证状态收敛到加锁的 _AuthState 持有者
    _auth = _AuthState()
    expected_secret = auth_secret or os.environ.get("MINDFORGE_MCP_SECRET", "")
    actor = os.environ.get("MINDFORGE_AGENT_ID", "").strip()[:128]
    if expected_secret and not actor:
        actor = "anonymous"

    # v5.6.3 安全增强：未设置认证密钥时，MCP 服务对所有能连上的客户端开放。
    # 信任模型：MCP 走 stdin/stdout，传输层本身不认证对端——能拉起本进程或向
    # stdin 写数据的即被视为受信本地宿主。若把它桥接到网络/多用户环境，则属于
    # 暴露面，需要 shared-secret 认证（客户端在 initialize 携带 _meta.authSecret）。
    if not expected_secret:
        # P2-09 加固：受管/CI 环境可设 MINDFORGE_MCP_REQUIRE_AUTH 强制 fail-closed，
        # 避免误以无认证方式启动。
        require_auth = os.environ.get("MINDFORGE_MCP_REQUIRE_AUTH", "").strip().lower()
        if require_auth in ("1", "true", "yes", "on"):
            _log(
                "ERROR: MINDFORGE_MCP_REQUIRE_AUTH is set but MINDFORGE_MCP_SECRET "
                "(or --auth-secret) is empty. Refusing to start an unauthenticated "
                "MCP server."
            )
            # v6.6.2（F12）：此处引擎已创建，退出前同样关闭
            try:
                mf.close()
            except Exception:
                pass
            return 2
        _log(
            "WARNING: MINDFORGE_MCP_SECRET not set — MCP server accepts all clients. "
            "This is only safe for a local stdio host you trust. If this server is "
            "reachable over a network, set MINDFORGE_MCP_SECRET to enable shared-secret "
            "authentication (client sends _meta.authSecret on initialize), or set "
            "MINDFORGE_MCP_REQUIRE_AUTH=1 to refuse startup without a secret."
        )

    try:
        # v6.6.2（F12）修复：所有退出路径（EOF / shutdown / exit / 异常逃逸）
        # 统一在此 finally 关闭引擎——此前各 return 路径都不调用 mf.close()，
        # StorageEngine 的访问计数挂账（_access_pending）只在 flush/close 时
        # 落库，MCP 进程退出即丢挂账。close 自身异常吞掉，不改变退出码。
        while True:
            try:
                msg = _read_message()
            except EOFError:
                _log("stdin closed")
                return 0
            except Exception as e:
                # v6.6.2（F5）修复：坏 JSON body / 非法帧头不再静默吞掉——
                # 按 JSON-RPC 2.0 回 -32700 Parse error 帧（id 未知，置 None），
                # 协议同步的客户端不再无限等待，随后继续读下一帧。
                _log(f"read error: {e}")
                _write_message({
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32700,
                        "message": f"Parse error: {_safe_error_msg(e)}",
                    },
                })
                continue

            # v6.6.2（F1）修复：非对象 JSON 消息（如数组/标量）此前在
            # msg.get 处抛 AttributeError 逃出 serve_forever 杀死整个进程；
            # 现按 JSON-RPC 2.0 回 -32600 Invalid Request 后继续服务。
            rid = msg.get("id") if isinstance(msg, dict) else None
            if not isinstance(msg, dict):
                _log(f"non-object JSON-RPC message rejected: {type(msg).__name__}")
                _write_message({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32600, "message": "Invalid Request"},
                })
                continue

            method = msg.get("method", "")
            try:
                if method == "initialize":
                    # v6.9.27（O6）：非对象 params / _meta / 非字符串 authSecret
                    # 明确回 -32602（不抛 AttributeError、不崩溃连接）；
                    # 缺失凭证或口令字符串不匹配回 -32001。
                    auth_err = _auth_error_code(msg, expected_secret)
                    if auth_err is not None:
                        _auth.reset()
                        if rid is not None:
                            code, message = auth_err
                            _respond_error(msg, code=code, message=message)
                    else:
                        _auth.login(_time.monotonic())
                        _respond(msg, _handle_initialize(msg))
                elif method == "notifications/initialized":
                    pass
                elif expected_secret and not _auth.is_authed():
                    if rid is not None:
                        _respond_error(msg, code=-32001, message="Not authenticated")
                elif expected_secret and _auth.is_authed():
                    # P2 #16 修复：认证过期检查（30 分钟无活动自动登出）。
                    # v5.6.5：状态读改写在 _AuthState 锁内原子完成，计时用 monotonic。
                    _authz = _auth.authorize(_time.monotonic(), _AUTH_IDLE_TIMEOUT)
                    if _authz == "expired":
                        if rid is not None:
                            _respond_error(msg, code=-32001, message="Session expired")
                        continue
                    if method == "tools/list":
                        _respond(msg, _handle_tools_list(msg))
                    elif method == "tools/call":
                        _respond(msg, _handle_tools_call(mf, msg, actor=actor))
                    elif method == "ping":
                        _respond(msg, {})
                    elif method in ("shutdown", "exit"):
                        if rid is not None:
                            _respond(msg, {})
                        return 0
                    else:
                        if rid is None:
                            _log(f"ignored notification: {method}")
                        else:
                            _respond_error(msg, code=-32601, message=f"Method not found: {method}")
                elif method == "tools/list":
                    _respond(msg, _handle_tools_list(msg))
                elif method == "tools/call":
                    _respond(msg, _handle_tools_call(mf, msg, actor=actor))
                elif method == "ping":
                    _respond(msg, {})
                elif method in ("shutdown", "exit"):
                    if rid is not None:
                        _respond(msg, {})
                    return 0
                else:
                    if rid is None:
                        _log(f"ignored notification: {method}")
                    else:
                        _respond_error(msg, code=-32601, message=f"Method not found: {method}")
            except _JsonRpcError as e:
                # v6.6.2（F4）：协议级错误按异常自带的码回帧（-32602 等）
                _log(f"handler error {method}: {e}")
                if rid is not None:
                    _respond_error(msg, code=e.code, message=e.message)
            except Exception as e:
                tb = traceback.format_exc(limit=6)
                _log(f"handler error {method}: {e}\n{tb}")
                if rid is not None:
                    _respond_error(msg, code=-32000, message="Internal server error")
    finally:
        try:
            mf.close()
        except Exception:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = _parse_args(argv)
    return serve_forever(db_path=cfg.get("db_path"), key_file=cfg.get("key_file"),
                         auth_secret=cfg.get("auth_secret"),
                         password=cfg.get("password"))


if __name__ == "__main__":
    sys.exit(main())
