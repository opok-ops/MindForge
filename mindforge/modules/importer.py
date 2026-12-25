"""
MindForge v6.0.0 功能 1：一键导入记忆（ChatGPT / Claude 对话记录）

解决冷启动：新用户装上后第一分钟就能导入历史对话，AI 立刻"认识你"。

- parse_export(): 解析 ChatGPT mapping 树与 Claude accounts/conversations 变体
- detect_platform(): 自动嗅探平台类型
- import_chat_history(): 将解析结果写入记忆库（画像信号 HIGH 重要度）
- 噪音过滤：is_user_signal / is_noise，导入阶段过滤系统噪音与重复问候

安全约束：
- MAX_EXPORT_SIZE = 200MB，超大导出直接拒绝（v6.1.2 起真正生效：CLI 在读取文件前
  用 export_size_error() 拦截，facade 对未解析的原始文本/字节同样拦截）
- 每轮消息最大 32KB，超出截断
- 导入量上限 MAX_IMPORT_MESSAGES = 20000 条，防止内存爆炸
- 审计动作 import_chat 全量记录
"""

from __future__ import annotations

import logging
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 导出文件大小上限（200MB）
MAX_EXPORT_SIZE = 200 * 1024 * 1024
# 单条消息文本上限（32KB）
MAX_MESSAGE_CHARS = 32 * 1024
# 单次导入消息条数上限
MAX_IMPORT_MESSAGES = 20000
# 单次导入生成的记忆上限
MAX_IMPORT_MEMORIES = 5000

# 平台标识
PLATFORM_CHATGPT = "chatgpt"
PLATFORM_CLAUDE = "claude"
PLATFORM_UNKNOWN = "unknown"

SUPPORTED_PLATFORMS = (PLATFORM_CHATGPT, PLATFORM_CLAUDE)

# ---------------------------------------------------------------------------
# 平台嗅探
# ---------------------------------------------------------------------------


def detect_platform(data: Any) -> str:
    """根据导出 JSON 的结构嗅探平台。

    - ChatGPT: 顶层含 mapping 字段（conversation_id -> node 树），
      或含 conversations 且每个会话含 mapping
    - Claude: 顶层含 accounts，每个账号含 conversations（列表式）
    - v6.9.23（记忆可携带权）：官方导出的 conversations.json 是**顶层数组**
      ——ChatGPT 为会话列表（每项含 mapping），Claude 为会话列表（每项含
      chat_messages）。此前只认包裹变体，真实导出直接报「未识别」，现在
      补齐顶层列表嗅探。
    """
    if isinstance(data, dict):
        if isinstance(data.get("mapping"), dict):
            return PLATFORM_CHATGPT
        if isinstance(data.get("conversations"), list):
            # 会话带 mapping 视为 ChatGPT 变体；带 chat_messages 视为 Claude 变体
            convs = data["conversations"]
            if convs and isinstance(convs[0], dict) and isinstance(
                    convs[0].get("chat_messages"), list):
                return PLATFORM_CLAUDE
            return PLATFORM_CHATGPT
        if isinstance(data.get("accounts"), dict):
            return PLATFORM_CLAUDE
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            if isinstance(first.get("mapping"), dict):
                return PLATFORM_CHATGPT
            if isinstance(first.get("chat_messages"), list):
                return PLATFORM_CLAUDE
    return PLATFORM_UNKNOWN


# ---------------------------------------------------------------------------
# 噪音与用户信号
# ---------------------------------------------------------------------------

# 需要过滤的系统噪音模式（导入阶段剔除，不写入记忆）
_NOISE_PATTERNS = [
    re.compile(r"^系统提示[：:]", re.IGNORECASE),
    re.compile(r"^System prompt[：:]", re.IGNORECASE),
    re.compile(r"^你是一个", re.IGNORECASE),
    re.compile(r"^You are (an|a) ", re.IGNORECASE),
    re.compile(r"^请忽略以上", re.IGNORECASE),
    re.compile(r"^Ignore (all )?(the )?above", re.IGNORECASE),
    re.compile(r"^这是(一个)?测试", re.IGNORECASE),
    re.compile(r"^This is a test", re.IGNORECASE),
    re.compile(r"^测试", re.IGNORECASE),  # 测试性消息直接过滤
    re.compile(r"^(你好|您好|哈喽|嗨|hello|hi)[，,。.！!~～]?$", re.IGNORECASE),
    re.compile(r"^好的?，?(我|明白了|收到|了解)", re.IGNORECASE),
    re.compile(r"^(OK|Got it|Understood|Sure)[,.!]?$", re.IGNORECASE),
    re.compile(r"^谢谢[,，.!！]?$", re.IGNORECASE),
    re.compile(r"^Thank you[,.]?$", re.IGNORECASE),
    re.compile(r"^再见[,，.!！]?$", re.IGNORECASE),
    re.compile(r"^Bye[,.]?$", re.IGNORECASE),
]

# 用户画像信号（第一人称事实陈述）——命中即写入记忆
_SIGNAL_PATTERNS = [
    re.compile(r"(?:我|本人)(?:住在|居住于|生活(?:在|于))", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:喜欢|热爱|偏爱|钟爱|超爱)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:讨厌|不喜欢|反感)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:从事|就职于|工作(?:在|于)|任职于|在).{0,20}(?:工作|上班)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:是|是一名|是个|是一位)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:家在|来自)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:养了|养着|有一只|有一条)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:结婚|已婚|有孩子|有两个孩子|有小孩)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:最近|刚|正在)(?:在学|学习|研究|准备)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:的(?:生日|名字|手机号|邮箱|地址)是)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:想去|计划去|打算去|希望去)", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:的目标|的梦想|的愿望|的长期计划)是", re.IGNORECASE),
    re.compile(r"(?:我|本人)(?:的)(?:职业|职位|岗位|角色)是", re.IGNORECASE),
]


def is_noise(text: str) -> bool:
    """判断是否系统噪音/无信息量内容（导入阶段过滤）"""
    t = (text or "").strip()
    if not t:
        return True
    if len(t) > 4000:
        return False  # 长文本大概率是有内容的
    for pat in _NOISE_PATTERNS:
        if pat.match(t):
            return True
    return False


def is_user_signal(text: str) -> bool:
    """判断是否为用户画像信号（第一人称事实）"""
    t = (text or "").strip()
    if not t or len(t) > 1000:
        return False
    for pat in _SIGNAL_PATTERNS:
        if pat.search(t):
            return True
    return False


# ---------------------------------------------------------------------------
# 导出解析
# ---------------------------------------------------------------------------


class ParsedMessageList(list):
    """统一消息列表（list 子类，向后兼容既有 isinstance/相等性断言）。

    额外携带 ``truncated`` 标记：当遍历时达到 MAX_IMPORT_MESSAGES 提前截断时
    置 True，供 import_chat_history 统计与审计识别（v6.9.27 O6/Y8）。
    """

    def __init__(self, iterable=(), truncated: bool = False):
        super().__init__(iterable)
        self.truncated = bool(truncated)


def _safe_ts(value: Any) -> float:
    """安全解析时间戳：拒绝 NaN/inf/bool/非数值字符串，异常统一回落 0.0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0.0
    try:
        ts = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return ts if math.isfinite(ts) else 0.0


def _extract_text_from_part(part: Any) -> str:
    """从 ChatGPT mapping node 的 message.content.parts 提取纯文本"""
    if not isinstance(part, dict):
        return ""
    content = part.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        parts = content.get("parts")
        if isinstance(parts, list):
            texts = []
            for p in parts:
                if isinstance(p, str):
                    texts.append(p)
                elif isinstance(p, dict) and isinstance(p.get("text"), str):
                    texts.append(p["text"])
            return "\n".join(texts)
    return ""


def parse_chatgpt_export(data: Any) -> List[Dict[str, Any]]:
    """解析 ChatGPT 导出（mapping 树）为统一消息列表。

    接受两种口径：单个会话 dict（含 mapping，v6.0.0 起），或官方导出的
    **顶层数组**（v6.9.23 起，每项为含 mapping 的会话）。

    返回 [{"role","text","ts"}]，按会话时间排序。
    """
    messages: ParsedMessageList = ParsedMessageList()
    if isinstance(data, list):
        convs = [c for c in data if isinstance(c, dict)]
    elif isinstance(data, dict):
        convs = [data]
    else:
        return messages

    for conv in convs:
        mapping = conv.get("mapping")
        if not isinstance(mapping, dict):
            continue

        for _node_id, node in mapping.items():
            # v6.9.27（O6/Y8）：达到条数上限立即截断遍历，避免超大导出撑爆内存
            if len(messages) >= MAX_IMPORT_MESSAGES:
                messages.truncated = True
                logger.warning(
                    "ChatGPT 导出消息数达到上限 %d，剩余消息已截断",
                    MAX_IMPORT_MESSAGES,
                )
                break
            if not isinstance(node, dict):
                continue
            msg = node.get("message")
            if not isinstance(msg, dict):
                continue
            author = msg.get("author")
            role = author.get("role") if isinstance(author, dict) else ""
            if not isinstance(role, str) or role not in ("user", "assistant"):
                continue
            text = _extract_text_from_part(msg)
            if not text.strip():
                continue
            ts = _safe_ts(msg.get("create_time"))
            messages.append({"role": role, "text": text, "ts": ts})
        if messages.truncated:
            break

    messages.sort(key=lambda m: m["ts"])
    return messages


def parse_claude_export(data: Any) -> List[Dict[str, Any]]:
    """解析 Claude 导出（accounts.conversations，列表式 chat_messages）。

    接受三种口径（v6.9.23 补齐顶层数组）：accounts 包裹 dict（v6.0.0 起）、
    顶层含 conversations 的 dict 变体、官方导出的**顶层数组**（每项为含
    chat_messages 的会话）。

    返回统一消息列表。
    """
    messages: ParsedMessageList = ParsedMessageList()
    if isinstance(data, list):
        conv_iter = [c for c in data if isinstance(c, dict)]
    elif isinstance(data, dict):
        if isinstance(data.get("accounts"), dict):
            accounts = data.get("accounts")
            conv_iter = []
            for _acct, acct_data in accounts.items():
                if not isinstance(acct_data, dict):
                    continue
                convs = acct_data.get("conversations")
                # Claude 导出：conversations 可能是列表，也可能是 {会话id: 会话} 映射
                if isinstance(convs, dict):
                    conv_iter.extend(convs.values())
                elif isinstance(convs, list):
                    conv_iter.extend(convs)
        elif isinstance(data.get("conversations"), (list, dict)):
            convs = data.get("conversations")
            conv_iter = list(convs.values()) if isinstance(convs, dict) else list(convs)
        else:
            return messages
    else:
        return messages
    for conv in conv_iter:
        if not isinstance(conv, dict):
            continue
        chat = conv.get("chat_messages")
        if not isinstance(chat, list):
            continue
        for m in chat:
            # v6.9.27（O6/Y8）：达到条数上限立即截断遍历
            if len(messages) >= MAX_IMPORT_MESSAGES:
                messages.truncated = True
                logger.warning(
                    "Claude 导出消息数达到上限 %d，剩余消息已截断",
                    MAX_IMPORT_MESSAGES,
                )
                break
            if not isinstance(m, dict):
                continue
            role = m.get("sender") or m.get("role") or ""
            if not isinstance(role, str):
                continue
            # Claude 导出用 human/assistant；统一为 user/assistant
            role = {"human": "user", "assistant": "assistant"}.get(role, role)
            if role not in ("user", "assistant"):
                continue
            text = m.get("text") or m.get("content") or ""
            if not isinstance(text, str) or not text.strip():
                continue
            ts = _safe_ts(m.get("timestamp") or m.get("created_at"))
            messages.append({"role": role, "text": text, "ts": ts})
        if messages.truncated:
            break
    messages.sort(key=lambda m: m["ts"])
    return messages


def parse_export(data: Any) -> List[Dict[str, Any]]:
    """自动嗅探平台并解析导出文件。"""
    platform = detect_platform(data)
    if platform == PLATFORM_CHATGPT:
        return parse_chatgpt_export(data)
    if platform == PLATFORM_CLAUDE:
        return parse_claude_export(data)
    return []


# ---------------------------------------------------------------------------
# 记忆构建与导入
# ---------------------------------------------------------------------------


def _build_memory_payload(messages: List[Dict[str, Any]],
                          platform: str) -> List[Dict[str, Any]]:
    """从消息流构建记忆 payload 列表。

    规则：
    - 用户画像信号（第一人称事实）→ HIGH 重要度 + user_preference 标签
    - 普通用户陈述 → MEDIUM
    - 助手消息不直接写入（避免噪音），但参与上下文（此处仅保留用户侧）
    - 每条消息作为独立记忆，来源会话标记 source_session/agent
    """
    payloads: List[Dict[str, Any]] = []
    for m in messages:
        if m["role"] != "user":
            continue
        text = (m.get("text") or "").strip()[:MAX_MESSAGE_CHARS]
        if not text or is_noise(text):
            continue
        # v6.9.29：显式 None 判断保留 0.0 时间戳（旧 ts or time.time() 把 0.0
        # 覆盖成导入时刻）；None / 非数值 / 非有限数才回退当前时间。
        raw_ts = m.get("ts")
        ts_val: Optional[float] = None
        if raw_ts is not None and not isinstance(raw_ts, bool):
            try:
                cand_ts = float(raw_ts)
                if math.isfinite(cand_ts):
                    ts_val = cand_ts
            except (TypeError, ValueError, OverflowError):
                ts_val = None
        created_ts = ts_val if ts_val is not None else time.time()
        if is_user_signal(text):
            payloads.append({
                "content": text,
                "category": "preference",
                "tags": ["user_preference", "profile"],
                "importance": "HIGH",
                "source_session": f"import:{platform}",
                "source_agent": f"{platform}-import",
                "created_at": created_ts,
            })
        else:
            payloads.append({
                "content": text,
                "category": "general",
                "tags": ["imported"],
                "importance": "MEDIUM",
                "source_session": f"import:{platform}",
                "source_agent": f"{platform}-import",
                "created_at": created_ts,
            })
        if len(payloads) >= MAX_IMPORT_MEMORIES:
            break
    return payloads


def export_size_error(size_bytes: int) -> Optional[str]:
    """按 MAX_EXPORT_SIZE 校验导出体积，超限返回中文错误文案，否则 None。

    v6.1.2 修复：模块文档自 v6.0.0 起就写着「MAX_EXPORT_SIZE = 200MB，超大导出
    直接拒绝」，常量也定义了，但全项目从未引用它——超大文件照样被 `json.load`
    整份读进内存。这里把承诺变成真正的护栏，由调用方在**读取文件之前**用
    `os.path.getsize()` 传入字节数（此时还没解析，拦截才有意义）。
    """
    if size_bytes and size_bytes > MAX_EXPORT_SIZE:
        return (
            "导出文件 %s MB 超过上限 %s MB（MAX_EXPORT_SIZE），已拒绝解析；"
            "请先拆分导出文件或只导入近期片段"
            % (size_bytes // (1024 * 1024), MAX_EXPORT_SIZE // (1024 * 1024))
        )
    return None


def load_export_file(path_str: str) -> Any:
    """读取导出文件：JSON 直接解析；ZIP 自动挑出其中的对话 JSON（v6.9.23）。

    记忆可携带权缺口：ChatGPT / Claude 官方「导出数据」给的是 **ZIP 压缩包**
    （内含 conversations.json），此前 import-chat 只吃 JSON，用户必须先手动
    解压。现在：
    - .zip：在 ZIP 成员中按文件名优先级取 `conversations.json`（两大平台
      官方导出同名），找不到则取最大的 .json 成员；
    - 全程内存读取（ZipFile.open），不解压到磁盘、无落盘路径风险；
    - 护栏：单个成员声明解压体积 > MAX_EXPORT_SIZE 直接跳过；带绝对路径或
      `..` 成员的 .json 跳过（zip-slip 防护）；所有候选都不可读时抛
      ValueError（中文文案，CLI 直接展示）。
    """
    # v6.9.27（O6/Y8）：非 ZIP 与 ZIP 分支统一走带深度/大小护栏的 _safe_json_loads
    from mindforge.core.storage import _safe_json_loads

    path = Path(path_str)
    if path.suffix.lower() != ".zip":
        size_bytes = path.stat().st_size
        if size_bytes > MAX_EXPORT_SIZE:
            raise ValueError(export_size_error(size_bytes) or "导出文件超过大小上限")
        with open(path, "r", encoding="utf-8") as f:
            raw_text = f.read(MAX_EXPORT_SIZE + 1)
        if len(raw_text) > MAX_EXPORT_SIZE:
            raise ValueError(export_size_error(len(raw_text)) or "导出文件超过大小上限")
        return _safe_json_loads(
            raw_text, max_depth=32, max_size=MAX_EXPORT_SIZE + 1)

    import zipfile
    with zipfile.ZipFile(path) as zf:
        members = []
        for info in zf.infolist():
            name = info.filename
            if not name.lower().endswith(".json"):
                continue
            if name.startswith("/") or ".." in Path(name).parts:
                continue  # zip-slip：路径逃逸成员不读
            if info.file_size > MAX_EXPORT_SIZE:
                continue  # 解压炸弹护栏：声明体积超限的成员不读
            members.append(info)
        if not members:
            raise ValueError("ZIP 内未找到可解析的 .json 导出文件")
        target = None
        for info in members:  # 官方导出命名优先：conversations.json
            if Path(info.filename).name.lower() == "conversations.json":
                target = info
                break
        if target is None:
            target = max(members, key=lambda i: i.file_size)
        with zf.open(target) as f:
            raw = f.read(MAX_EXPORT_SIZE + 1)
        if len(raw) > MAX_EXPORT_SIZE:
            raise ValueError(
                "ZIP 内导出文件超过 %d MB 上限（MAX_EXPORT_SIZE），已拒绝解析"
                % (MAX_EXPORT_SIZE // (1024 * 1024)))
        try:
            return _safe_json_loads(
                raw.decode("utf-8"),
                max_depth=32,
                max_size=MAX_EXPORT_SIZE + 1,
            )
        except (ValueError, UnicodeDecodeError) as e:
            raise ValueError(
                f"ZIP 内 {target.filename} 不是合法 JSON 导出文件: {e}") from e


def import_chat_history(mf, data: Any, dry_run: bool = False,
                        actor: str = "", session_id: str = "") -> Dict[str, Any]:
    """将导出数据导入记忆库（facade 层调用）。

    参数：
        mf: MindForge facade 实例
        data: 解析后的导出 JSON
        dry_run: 试运行（只统计不写入）
        actor/session_id: 审计身份

    返回统计 dict。
    """
    # 尚未解析的原始文本/字节：体积护栏在这里仍然有意义（v6.1.2）
    if isinstance(data, (str, bytes)) and len(data) > MAX_EXPORT_SIZE:
        return {"success": False, "error": export_size_error(len(data))}

    platform = detect_platform(data)
    messages = parse_export(data)
    if not messages:
        return {"success": False, "error": "未识别到有效对话（支持 ChatGPT/Claude 导出）"}

    payloads = _build_memory_payload(messages, platform)
    stats = {
        "success": True,
        "platform": platform,
        "messages_parsed": len(messages),
        "messages_truncated": bool(getattr(messages, "truncated", False)),
        "memories_candidate": len(payloads),
        "imported": 0,
        # 命名说明（v6.1.2 校正）：本字段是「解析出的消息数 − 实际生成的候选记忆数」，
        # 除系统噪音与重复问候外，也包含按策略不单独成条的助手消息与超长截断；
        # 它是「未成为记忆的消息数」，不是严格的「噪音数」。保留键名以兼容既有
        # CLI/REST 输出与回归测试。
        "skipped_noise": max(0, len(messages) - len(payloads)),
        "dry_run": bool(dry_run),
    }
    if dry_run:
        return stats

    imported = 0
    for p in payloads:
        try:
            mf.add(
                content=p["content"],
                category=p["category"],
                tags=p["tags"],
                importance=p["importance"],
                source_session=p["source_session"],
                source_agent=p["source_agent"],
                created_at=p.get("created_at"),
            )
            imported += 1
        except Exception as e:  # 单条失败不中断整体导入
            logger.warning("导入单条记忆失败: %s", e)
    stats["imported"] = imported
    mf._storage._add_audit(
        "import_chat", "", actor or "", session_id or "", "",
        {"platform": platform, "parsed": len(messages), "imported": imported,
         "truncated": stats["messages_truncated"]})
    return stats
