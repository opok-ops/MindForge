"""MindForge 常驻守护进程（daemon）——毫秒级调用路径。

背景（2026-11-08 延迟实测）：引擎直连 2-3ms，但 CLI 子进程路径 698ms——
差距全部来自 Python 解释器启动与导入开销。daemon 把引擎实例常驻在
一个长生命周期进程里，宿主（dsh 插件等）通过 stdin/stdout 行式 JSON
协议调用，消除每次调用的进程启动税。

协议（v6.4.0）：
    请求（stdin，每行一个 JSON）:
        {"id": <int|str>, "cmd": "<command>", "args": {<kwargs>}}
    响应（stdout，每行一个 JSON，立即可 flush）:
        {"id": ..., "ok": true, "data": {...}}        成功
        {"id": ..., "ok": false, "error": "<msg>"}    失败（进程不退出）
    生命周期:
        "ping"     → {"pong": true, "pid": ..., "uptime_ms": ...}
        "shutdown" → 优雅退出（退出码 0）
        EOF / SIGTERM / SIGINT → 优雅退出（统一 checkpoint + close）
    stderr: 启动横幅与日志（stdout 保持纯 JSON 行，严禁污染）

命令集（v1，输出契约对齐 CLI --json）:
    add / search / memory-recall / memory-context / stats / memory-report
    （兼容别名 memory_report） / compress / compress-list / decompress /
    adaptive-search

加密库解锁（v6.9.27 O3/O6）：
    支持通过 ``MINDFORGE_PASSWORD`` 环境变量（或 TTY 下 getpass 交互输入）
    调用 ``init_with_password`` 解锁；无密码或密码错误时 fail-closed 返回 1，
    绝不以 encrypted=False 静默打开加密库。

设计原则:
    - 单线程顺序处理：v1 目标是正确与低延迟，agent 场景以顺序调用为主
    - 每请求独立 try/except：单条请求异常不杀进程
    - 协议护栏：单行长度上限 MAX_LINE_BYTES、args 必须为 dict、数值参数夹紧
    - 引擎实例只建一次（daemon 生命周期 = 引擎生命周期），退出统一在 finally 回收
"""
from __future__ import annotations

import json
import math
import os
import signal
import sys
import time

from mindforge.core.types import (
    Importance,
    MemoryLayer,
    MemoryType,
    PrivacyLevel,
)

__all__ = ["run_daemon", "MAX_LINE_BYTES"]

# 单行请求最大字符/字节护栏（16 MiB），超出丢弃该行并回 JSON 错误，不杀进程
MAX_LINE_BYTES = 16 * 1024 * 1024


class _DaemonExit(BaseException):
    """信号触发的进程级退出信号。

    继承 BaseException 而非 Exception：防止主循环内 per-request 的
    `except Exception` 把信号退出当作普通业务错误吞掉。
    """


def _clamp_int(value, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, n))


def _clamp_float(value, default: float, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(f):
        return default
    return max(low, min(high, f))


def _emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _make_serializer():
    """引擎对象 → CLI --json 兼容 dict 的转换集合（对齐 cli/main.py 契约）。"""

    def add(entry):
        return {
            "status": "ok",
            "id": entry.id,
            "content": entry.content,
            "category": entry.category,
            "tags": entry.tags,
            "layer": entry.layer.value,
            "importance": entry.importance.value
            if getattr(entry.importance, "value", None)
            else str(entry.importance),
        }

    def search(result):
        return {
            "chunks": [
                {
                    "memory_id": c.memory_id,
                    "content": c.content,
                    "category": c.category,
                    "layer": c.layer.value,
                    "relevance_score": c.relevance_score,
                    "tags": c.tags,
                    "score_breakdown": c.score_breakdown,
                }
                for c in result.chunks
            ],
            "total_found": result.total_found,
            "query_time_ms": result.query_time_ms,
            "strategy_used": result.strategy_used,
            "token_estimate": result.token_estimate,
            "layers_used": result.layers_used,
            "approximate": getattr(result, "approximate", False),
        }

    return add, search


def run_daemon(
    db_path: str,
    key_file: str | None = None,
    encrypted: bool = False,
    password: str | None = None,
) -> int:
    """启动常驻守护进程主循环。返回退出码。

    参数与既有调用保持向后兼容：``run_daemon(db_path)``、
    ``run_daemon(db_path, key_file, encrypted)`` 均可直接调用。
    """
    import getpass

    from mindforge.core.paths import encryption_config
    from mindforge.core.types import MemoryConfig
    from mindforge.core.mindforge import MindForge

    # JSONL 管道固定为 UTF-8，避免 Windows 本地编码破坏请求和非 ASCII 响应。
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

    t_start = time.time()

    # 解析密钥文件与真实加密状态（即便 key_file 丢失也能从库内密文列识别）
    try:
        resolved_key, auto_enc = encryption_config(db_path, key_file)
    except ValueError:
        from pathlib import Path as _P

        resolved_key = str(key_file) if key_file else str(
            _P(db_path).expanduser().parent / ".key")
        auto_enc = _P(resolved_key).is_file()
    key_file = resolved_key
    encrypted = bool(encrypted or auto_enc)

    cm = MindForge(
        config=MemoryConfig(db_path=db_path, key_file=key_file, encrypted=encrypted)
    )

    def _fail_startup(msg: str) -> int:
        print(f"❌ {msg}", file=sys.stderr, flush=True)
        _emit({"id": None, "ok": False, "error": msg})
        try:
            cm.close()
        except Exception:
            pass
        return 1

    if encrypted:
        pwd = password or os.environ.get("MINDFORGE_PASSWORD", "")
        if not pwd and sys.stdin.isatty():
            try:
                pwd = getpass.getpass("请输入加密密码：")
            except (EOFError, OSError):
                pwd = ""
        if not pwd:
            return _fail_startup(
                "检测到加密数据库，未提供解锁密码；daemon 拒绝以明文模式启动。"
                "请设置环境变量 MINDFORGE_PASSWORD 或在交互终端输入密码"
            )
        try:
            cm.init_with_password(pwd)
        except Exception as e:
            return _fail_startup(f"加密数据库解锁失败（密码错误或密钥不匹配）: {e}")
        finally:
            pwd = ""

    add_ser, search_ser = _make_serializer()
    taxonomy = None  # lazy：add 缺省分类时才建

    # 信号优雅退出：handler 抛 _DaemonExit（BaseException）打断阻塞 readline，
    # 由最外层统一捕获并在 finally 中做 checkpoint + cm.close()。
    old_signal_handlers = {}

    def _on_signal(_signum, _frame):
        raise _DaemonExit()

    for _sig_name in ("SIGTERM", "SIGINT"):
        _sig = getattr(signal, _sig_name, None)
        if _sig is not None:
            try:
                old_signal_handlers[_sig] = signal.signal(_sig, _on_signal)
            except (ValueError, OSError):
                pass

    print(
        json.dumps(
            {
                "event": "ready",
                "pid": os.getpid(),
                "db_path": db_path,
                "startup_ms": int((time.time() - t_start) * 1000),
            },
            ensure_ascii=False,
        ),
        file=sys.stderr,
        flush=True,
    )

    def cmd_add(args):
        nonlocal taxonomy
        content = args.get("content")
        category = args.get("category")
        tags = args.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise ValueError("tags 必须是数组")
        if not category or not tags:
            if taxonomy is None:
                from mindforge.modules.categorizer import TaxonomyManager

                taxonomy = TaxonomyManager()
            if not category:
                category = taxonomy.suggest_category(content)
            if not tags:
                tags = taxonomy.suggest_tags(content)
        entry = cm.add(
            content=content,
            category=category,
            tags=tags,
            privacy=PrivacyLevel.from_string(args.get("privacy", "INTERNAL")),
            importance=Importance.from_string(args.get("importance", "MEDIUM")),
            memory_type=MemoryType.from_string(args.get("type", "text")),
            layer=MemoryLayer.from_string(args.get("layer", "short_term")),
            source_session=args.get("session", ""),
            source_agent=args.get("agent", ""),
        )
        return add_ser(entry)

    def cmd_search(args):
        query = args.get("query")
        if not isinstance(query, str):
            raise ValueError("query 必须是字符串")
        result = cm.search(
            query=query,
            max_results=_clamp_int(args.get("limit", 10), 10, 1, 1000),
            min_relevance=0.2,
            agent_id=args.get("agent", ""),
            session_id=args.get("session", ""),
            use_embedding=bool(args.get("use_embedding", True)),
            explain=bool(args.get("explain", False)),
        )
        return search_ser(result)

    def cmd_memory_recall(args):
        return cm.memory_recall(
            args.get("agent", ""), args.get("query", ""),
            _clamp_int(args.get("top_k", 10), 10, 1, 1000),
            _clamp_int(args.get("days", 30), 30, 1, 3650),
        )

    def cmd_memory_context(args):
        return cm.memory_context(
            args.get("agent", ""), args.get("query", ""),
            _clamp_int(args.get("max_tokens", 4000), 4000, 64, 100000),
        )

    def cmd_stats(args):
        return cm.detailed_stats()

    def cmd_memory_report(args):
        return cm.memory_report()

    def cmd_compress(args):
        return cm.compress_memories(
            threshold=_clamp_float(args.get("threshold", 0.5), 0.5, 0.0, 1.0),
            dry_run=bool(args.get("dry_run", False)),
            categories=[args["category"]] if args.get("category") else None,
            min_cluster_size=_clamp_int(args.get("min_cluster_size", 2), 2, 2, 1000),
        )

    def cmd_compress_list(args):
        items = cm.list_compressions()
        return {"total": len(items), "clusters": items}

    def cmd_decompress(args):
        return cm.decompress_cluster(args["cluster_id"])

    def cmd_adaptive_search(args):
        query = args.get("query")
        if not isinstance(query, str):
            raise ValueError("query 必须是字符串")
        return cm.adaptive_search(
            query=query,
            session_id=args.get("session", "cli"),
            max_results=_clamp_int(args.get("limit", 10), 10, 1, 1000),
        )

    handlers = {
        "add": cmd_add,
        "search": cmd_search,
        "memory-recall": cmd_memory_recall,
        "memory-context": cmd_memory_context,
        "stats": cmd_stats,
        "memory-report": cmd_memory_report,
        "memory_report": cmd_memory_report,  # 下划线别名，兼容宿主命名习惯
        "compress": cmd_compress,
        "compress-list": cmd_compress_list,
        "decompress": cmd_decompress,
        "adaptive-search": cmd_adaptive_search,
    }

    exit_code = 0
    try:
        while True:
            line = sys.stdin.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_LINE_BYTES:
                # 丢弃超长行剩余部分（直到换行或 EOF），避免半行污染后续 JSON 解析
                while not line.endswith("\n"):
                    chunk = sys.stdin.readline(1024 * 1024)
                    if not chunk:
                        break
                    line = chunk[-1:]  # 仅保留末尾字符用于换行判断，不累积内存
                _emit({
                    "id": None,
                    "ok": False,
                    "error": f"request line too long (limit {MAX_LINE_BYTES} chars)",
                })
                continue

            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("request line must be a JSON object")
                rid = req.get("id")
                cmd = req.get("cmd", "")
                if not isinstance(cmd, str):
                    raise ValueError("cmd must be a string")
                args = req.get("args", {}) or {}
                if not isinstance(args, dict):
                    raise ValueError("args must be a JSON object")
            except (json.JSONDecodeError, RecursionError) as e:
                _emit({"id": None, "ok": False, "error": f"bad json: {e}"})
                continue
            except Exception as e:
                _emit({
                    "id": None,
                    "ok": False,
                    "error": f"{type(e).__name__}: {e}",
                })
                continue

            if cmd == "ping":
                _emit({
                    "id": rid,
                    "ok": True,
                    "data": {
                        "pong": True,
                        "pid": os.getpid(),
                        "uptime_ms": int((time.time() - t_start) * 1000),
                    },
                })
                continue
            if cmd == "shutdown":
                _emit({"id": rid, "ok": True, "data": {"bye": True}})
                break

            handler = handlers.get(cmd)
            if handler is None:
                _emit({
                    "id": rid,
                    "ok": False,
                    "error": f"unknown cmd: {cmd}（支持: {sorted(handlers) + ['ping', 'shutdown']}）",
                })
                continue

            try:
                data = handler(args)
                if isinstance(data, dict) and "ok" not in data and data.get("error"):
                    _emit({"id": rid, "ok": False, "error": str(data.get("error"))})
                else:
                    _emit({"id": rid, "ok": True, "data": data})
            except Exception as e:  # 单请求失败不杀进程
                _emit({
                    "id": rid,
                    "ok": False,
                    "error": f"{type(e).__name__}: {e}",
                })
    except (_DaemonExit, KeyboardInterrupt):
        exit_code = 0
    finally:
        for _sig, _old in old_signal_handlers.items():
            try:
                signal.signal(_sig, _old)
            except (ValueError, OSError):
                pass
        # WAL checkpoint 尽力而为（失败不阻断 close）
        try:
            storage = getattr(cm, "storage", None) or getattr(cm, "_storage", None)
            if storage is not None and hasattr(storage, "checkpoint"):
                storage.checkpoint()
        except Exception:
            pass
        try:
            cm.close()
        except Exception:
            pass
    return exit_code
