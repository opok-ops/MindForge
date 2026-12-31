"""
MindForge REST API Server
================================

标准 REST API，让非 Python 应用（JS、Go、移动端）也能直接调用 MindForge。

基于 Python 内置 http.server，无需额外依赖（FastAPI/Flask 可选）。

路由表（v5.7.0 P2 补充，便于调试；v6.1.2 校正口径）
----------------------------------------------------
手动分发：BaseHTTPRequestHandler.do_GET / do_POST / do_PUT / do_DELETE
中以 if/elif 按 path 匹配（无装饰器路由）。限流（v5.7.0 P2 分级）：
读 100 req/60s/IP、写 30、批量导入 10（_check_rate_limit(write/heavy)）；
认证：除 /api/health 与 / 外均需 _check_auth。例外：/dashboard 控制
台**壳**（v6.8.0）未授权可读——壳不含任何记忆数据（等价根路径 / 的
最小暴露面），数据仍全部位于 _check_auth 之后的 /api/dashboard 与
/api/search。

**本表是摘选，不是权威清单。** 当前实现的分发点共 **67** 个
（按方法：GET 41 / POST 24 / PUT 1 / DELETE 1，v6.9.3 起；口径见
`scripts/check_docs_consistency.py` 第 [8] 组——它直接解析 `do_*` 方法体，
数字漂移会被 CI 拦下）。此前这里写着「路由表」却只列了 24 条，
读代码的人据此估算接口规模，会低估一半以上。v6.5.6 起 65 个
（GDPR 报告/导出/擦除 + 压缩 2 条）；v6.8.0 起 66 个
（+ /api/dashboard 控制台聚合数据；/dashboard 控制台壳不含 /api/
前缀，不计入本口径）；v6.9.3 起 67 个（+ /api/dashboard3d 三维
可视化快照；/dashboard/3d 壳同样不含 /api/ 前缀，不计入）。

  Method  Path                   说明                      分发位置
  ------  ----------------------  ------------------------  --------------
  GET     /                       最小化元信息（未授权可读）  do_GET
  GET     /dashboard              本地控制台壳（v6.8.0，壳无数据，
                                  未授权可读；数据端点仍需认证）do_GET
  GET     /api/dashboard          控制台聚合数据（需认证，
                                  按 actor 隐私过滤）        do_GET
  GET     /api/health             健康状态（未授权可读）      do_GET
  GET     /api/stats              统计信息（需认证）          do_GET
  GET     /api/tags               标签列表（需认证）          do_GET
  GET     /api/search             搜索（?q=&limit=&explain=） do_GET
  GET     /api/memories           列出（?limit=&offset=&…）   do_GET
  GET     /api/memories/{id}      获取单条（需认证）          do_GET
  GET     /api/export             导出 JSON（上限 5000 条）    do_GET
  GET     /api/valid-at           按事实有效时间查询（v5.7.6）  do_GET
  GET     /api/connectors          列出可用数据连接器（v5.7.7）  do_GET
  POST    /api/agent/forget        Agent 自主遗忘（v5.7.7）     do_POST
  POST    /api/conflicts/reconcile 冲突自动调和（v5.7.7）      do_POST
  POST    /api/memories           添加记忆（JSON body）       do_POST
  POST    /api/import             批量导入（≤10000 条）       do_POST
  PUT     /api/memories/{id}      更新记忆（JSON body）       do_PUT
  DELETE  /api/memories/{id}      删除记忆                    do_DELETE

  # ---- v6.0.0 正式版：v6 端口 + 6G AI 记忆预览 ----
  GET     /api/v6/status           v6 端口总览（多 Agent + 6G）  do_GET
  GET     /api/preview/channels    6G 预览通道列表              do_GET
  GET     /api/preview/index       6G 增量索引统计              do_GET
  GET     /api/preview/timeline    6G 单记忆时间线（?memory_id=） do_GET
  GET     /api/forget/stats        遗忘引擎统计                 do_GET
  POST    /api/preview/open        开启 6G 预览通道             do_POST
  POST    /api/preview/close       关闭并清理 6G 预览通道        do_POST
  POST    /api/preview/snapshot    快照记忆进预览通道            do_POST
  POST    /api/preview/distill     6G 上下文蒸馏                do_POST
  POST    /api/forget/run          有原则遗忘 GC（v6.1.2 起支持
                                   body.days 冷却窗口）         do_POST
  # 其余（时间线、技能包、护照、跟进、画像、联邦、审计等）见 do_* 分发。

启动方式：
  MindForge serve --api
  MindForge serve --api --port 9000
  MindForge serve --api --host 0.0.0.0
"""

import json
import logging
import math
import re
import socket
import sys
import os
import time
import hmac
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from collections import defaultdict
from typing import Dict, List, Optional
from mindforge import __version__ as MF_VERSION

try:
    from mindforge.core.encryption import SecurityError
except ImportError:

    class SecurityError(Exception):
        pass


# 确保项目根目录在 path 中
_PROJECT_ROOT = Path(__file__).parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

logger = logging.getLogger(__name__)

# v5.4.8 安全修复：请求体大小限制（10MB）
MAX_BODY_SIZE = 10 * 1024 * 1024


class _JsonLogFormatter(logging.Formatter):
    """可选结构化 JSON 日志格式（v6.9.27）：json.dumps 自动转义换行/控制字符，防日志注入。"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> bool:
    """按环境变量配置 API 模块日志（v6.9.27）。

    默认（MINDFORGE_LOG_LEVEL 与 MINDFORGE_LOG_FILE 均未设置）不挂任何 handler、
    不改级别，避免污染宿主应用日志配置。支持 MINDFORGE_LOG_JSON=1 输出 JSON 行。
    """
    level_name = (os.environ.get("MINDFORGE_LOG_LEVEL", "") or "").strip().upper()
    log_file = (os.environ.get("MINDFORGE_LOG_FILE", "") or "").strip()
    if not level_name and not log_file:
        return False
    level = getattr(logging, level_name, logging.INFO) if level_name else logging.INFO
    if not isinstance(level, int):
        level = logging.INFO
    use_json = (os.environ.get("MINDFORGE_LOG_JSON", "0") or "").strip().lower() in (
        "1", "true", "yes", "on")
    logger.setLevel(level)
    logger.propagate = False

    for h in list(logger.handlers):
        if getattr(h, "_mindforge_api_managed", False):
            logger.removeHandler(h)
            h.close()

    def _make(h):
        h._mindforge_api_managed = True  # type: ignore[attr-defined]
        if use_json:
            h.setFormatter(_JsonLogFormatter())
        else:
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        h.setLevel(level)
        logger.addHandler(h)

    if log_file:
        _make(logging.FileHandler(log_file, encoding="utf-8"))
    else:
        _make(logging.StreamHandler(sys.stderr))
    return True


# v5.4.7 修复 H-7：简单速率限制器
class _RateLimiter:
    """基于 IP 的请求速率限制

    v5.6.3 稳定性修复：
    - 清理过期记录后，若某 IP 的计数已归零则删除该键，避免冷 IP 永久驻留内存；
    - 对跟踪的 IP 总数设上限（默认 10000），超出时丢弃最久未活动的 IP，
      防止长期运行（数月）后字典无界增长导致内存泄漏。
    """

    _MAX_TRACKED_IPS = 10000

    def __init__(self, max_requests=100, window_seconds=60):
        self.max_requests = max_requests
        self.window = window_seconds
        self._requests = defaultdict(list)
        # v6.6.2（F9）：每 IP 最近一次请求时间，逐出按「最久未活跃」排序
        self._last_seen = {}
        self._lock = threading.Lock()

    def check(self, client_ip: str) -> bool:
        """返回 True 表示允许，False 表示限流

        v5.7.1 修复：原实现在 append 后才判断空键（此时 times 必非空，
        清理逻辑是死代码）。改为过滤后立即清理空键——某 IP 的历史请求
        全部过期时删除该键，避免冷 IP 永久驻留字典。
        """
        now = time.time()
        with self._lock:
            self._last_seen[client_ip] = now
            # v6.6.2（F9）：仅当该 IP 此前已被跟踪且历史全部过期时才清
            # last_seen——新访客首次 check 时 times 也为空，不能误删刚写入
            # 的时间戳，否则逐出排序会把新 IP 当成「最久未活动」。
            was_tracked = client_ip in self._requests
            times = [t for t in self._requests[client_ip] if now - t < self.window]
            # 过滤后为空 → 该 IP 历史已过期，删除空键避免常驻
            if not times:
                self._requests.pop(client_ip, None)
                if was_tracked:
                    self._last_seen.pop(client_ip, None)
            else:
                self._requests[client_ip] = times
            if len(times) >= self.max_requests:
                return False
            times.append(now)
            self._requests[client_ip] = times
            # IP 总数上限：丢弃最久未活动的键。
            # v6.6.2（F9）修复：此前按 dict 插入序弹出前 N 个键——更新计数
            # 不会改变已有键的位置，长期活跃的旧 IP 反而先被逐出，且逐出即
            # 计数清零构成 fail-open。现按 last_seen 逐出真正最久未活动者，
            # 两个字典同步删除。
            if len(self._requests) > self._MAX_TRACKED_IPS:
                excess = len(self._requests) - self._MAX_TRACKED_IPS
                stale_ips = sorted(
                    self._requests, key=lambda ip: self._last_seen.get(ip, 0.0)
                )[:excess]
                for stale_ip in stale_ips:
                    self._requests.pop(stale_ip, None)
                    self._last_seen.pop(stale_ip, None)
            return True


_rate_limiter = _RateLimiter(max_requests=100, window_seconds=60)
# v5.7.0 P2：写路径配额更严（30 req/60s/IP）；批量/导入端点再降一档（10 req/60s/IP）
_write_limiter = _RateLimiter(max_requests=30, window_seconds=60)
_import_limiter = _RateLimiter(max_requests=10, window_seconds=60)


def _normalize_ip(ip: str) -> str:
    """将 IP 规范化为限流 key

    P2 #15 修复：IPv6 主机可生成大量临时地址绕过限流。
    对 IPv6 使用 /64 子网前缀作为限流 key（同一子网共享计数）。
    IPv4 直接使用原地址。
    """
    import ipaddress

    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip  # 解析失败直接用原值（fail-open，但仅用于限流 key）
    if isinstance(addr, ipaddress.IPv6Address):
        # 取 /64 前缀
        network = ipaddress.IPv6Network((addr, 64), strict=False)
        return str(network.network_address) + "/64"
    return ip


def _resolve_http_read_timeout() -> float:
    """解析 MINDFORGE_HTTP_READ_TIMEOUT（秒）：默认 15.0，非有限/非正数/非法值回退 15.0。"""
    raw = os.environ.get("MINDFORGE_HTTP_READ_TIMEOUT", "")
    try:
        val = float(raw)
    except (ValueError, TypeError):
        return 15.0
    if not math.isfinite(val) or val <= 0:
        return 15.0
    return val


# P0-003: 限制最大并发线程数的 HTTP 服务器
class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """带最大并发线程数限制的 HTTP 服务器

    防止大量并发请求耗尽服务器资源（线程、内存、文件描述符）。
    超过限制时返回 503 Service Unavailable。
    """

    max_threads = 50
    daemon_threads = True
    request_queue_size = 128
    request_timeout = 15.0

    def __init__(self, *args, **kwargs):
        # 实例化时重读环境变量（类属性亦提供默认值，兼容仅检查类属性的场景）
        self.request_timeout = _resolve_http_read_timeout()
        super().__init__(*args, **kwargs)
        self._active_threads = 0
        self._thread_lock = threading.Lock()
        self._max_threads = self.__class__.max_threads

    def handle_error(self, request, client_address):
        """慢连接超时/断连只记简短日志，不输出含敏感上下文的大堆栈。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError)):
            logger.warning(
                "HTTP 连接异常断开 (%s) client=%s", type(exc).__name__, client_address)
            return
        super().handle_error(request, client_address)

    def process_request(self, request, client_address):
        """覆盖 process_request 以限制并发线程数"""
        with self._thread_lock:
            if self._active_threads >= self._max_threads:
                # 超过并发限制，返回 503
                try:
                    body = b'{"error": "Too many concurrent requests"}'
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                        b"\r\n" + body
                    )
                except Exception:
                    pass
                request.close()
                return
            self._active_threads += 1

        # 在新线程中处理请求
        t = threading.Thread(
            target=self._process_request_thread,
            args=(request, client_address),
            daemon=True,
        )
        # v5.5.8 修复：t.start() 失败（如线程资源耗尽）时计数不会回退，
        # 并发槽位会逐步泄漏直至服务永久返回 503。
        try:
            t.start()
        except RuntimeError:
            with self._thread_lock:
                self._active_threads -= 1
            try:
                body = b'{"error": "Failed to start worker thread"}'
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"\r\n" + body
                )
            except Exception:
                pass
            request.close()

    def _process_request_thread(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            # v5.7.1：请求线程结束时显式关闭本线程的 SQLite 连接，
            # 避免 ThreadingHTTPServer 每请求新建线程导致连接对象堆积。
            try:
                mf = self.RequestHandlerClass.mindforge
                if mf is not None and hasattr(mf, "storage"):
                    mf.storage.close_thread_conn()
            except Exception:
                pass
            with self._thread_lock:
                self._active_threads -= 1


def _safe_int(value, default=10, min_val=1, max_val=10000):
    """v5.4.7 修复 H-1：安全解析整数参数"""
    try:
        v = int(value)
        return max(min_val, min(max_val, v))
    except (ValueError, TypeError):
        return default


def _safe_float(value, default=0.3, min_val=0.0, max_val=1.0):
    """v5.4.7 修复 H-1：安全解析浮点参数；非有限值（NaN/±inf）回退 default。"""
    try:
        v = float(value)
        if not math.isfinite(v):
            return default
        return max(min_val, min(max_val, v))
    except (ValueError, TypeError):
        return default


_TAG_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _sanitize_tag(tag) -> str:
    """P2-04 安全修复：归一化标签字符串后再聚合/返回。

    /api/tags 的两条解析路径（JSON 与逗号分隔 fallback）都可能带回未经校验的
    标签值：非字符串对象、含控制字符或超长二进制串。统一转成 str、去除首尾空白、
    删除 ASCII 控制字符并截断到 64 字符，避免异常标签进入 JSON 响应。
    """
    if not isinstance(tag, str):
        tag = str(tag)
    tag = _TAG_CONTROL_RE.sub("", tag).strip()
    return tag[:64]


def _sanitize_category(value, default=None) -> Optional[str]:
    """v5.7.0 P2：分类参数校验——必须是字符串，剔除控制字符后截断，空值回落默认。"""
    if value is None:
        return default
    if not isinstance(value, str):
        return default
    cat = _TAG_CONTROL_RE.sub("", value).strip()
    if not cat:
        return default
    return cat[:64]


def _validate_tags(value) -> List[str]:
    """v5.7.0 P2：标签参数校验——必须是字符串列表，逐项消毒并限制数量（≤50）。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Field 'tags' must be a list of strings")
    cleaned: List[str] = []
    for t in value:
        if not isinstance(t, str):
            raise ValueError("Field 'tags' must be a list of strings")
        ct = _sanitize_tag(t)
        if ct:
            cleaned.append(ct)
        if len(cleaned) >= 50:
            break
    return cleaned


_IMPORTANCE_VALUES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def _validate_importance(value):
    """v5.7.0 P2：importance 必须是合法枚举值（大小写不敏感），返回规范大写。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Field 'importance' must be one of LOW/MEDIUM/HIGH/CRITICAL")
    up = value.strip().upper()
    if up not in _IMPORTANCE_VALUES:
        raise ValueError("Field 'importance' must be one of LOW/MEDIUM/HIGH/CRITICAL")
    return up


def _validate_starred(value):
    """v5.7.0 P2：starred 必须是布尔（或 0/1）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValueError("Field 'starred' must be a boolean")


def _validate_source_agent(value) -> str:
    """v5.7.0 P2：source_agent 必须是字符串，截断到 128。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Field 'source_agent' must be a string")
    return value[:128]


def _validate_float_ts(value) -> float:
    """v5.7.6：valid_from/valid_to 时间戳校验（None/0 → 0.0，非法抛 ValueError）。"""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise ValueError("Field 'valid_from'/'valid_to' must be a number")
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Field 'valid_from'/'valid_to' must be a number") from exc
    if not math.isfinite(f):
        raise ValueError("Field 'valid_from'/'valid_to' must be a finite number")
    if f < 0:
        raise ValueError("Field 'valid_from'/'valid_to' must be >= 0")
    return f


def _log_unhandled_api_error(exc: Exception) -> None:
    """P3-03：统一记录未捕获异常，避免 traceback 把内部文件路径写进常规日志。

    logger.exception 会把完整回溯（含绝对路径、帧信息）打到 INFO/ERROR 级日志里。
    这里降级：常规级别只记异常类型名，完整回溯仅在 DEBUG 级按需输出。
    HTTP 响应始终是通用的 Internal server error，不含任何异常详情。
    """
    logger.error("API error: %s", type(exc).__name__)
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("API error traceback", exc_info=exc)


class MindForgeAPIHandler(BaseHTTPRequestHandler):
    """REST API 请求处理器"""

    # MindForge 实例由 server 注入
    mindforge = None

    # v5.7.2 安全加固：服务端 TLS 启用时下发 HSTS（由 start_api_server 设置）
    _tls_enabled = False

    # HTTPS 反向代理场景：显式信任代理（MINDFORGE_TRUST_PROXY=1）后，
    # 请求带 X-Forwarded-Proto: https 时同样下发 HSTS（由 start_api_server 设置）。
    # 默认关闭——纯 HTTP 直连绝不因客户端伪造的 X-Forwarded-Proto 下发 HSTS，
    # 避免 HSTS pinning 攻击把浏览器钉死在某个不支持 HTTPS 的主机上。
    _trust_proxy = False

    def setup(self):
        """建立连接后立即设置读超时，防止慢 header/body 客户端无限占用并发槽位。"""
        super().setup()
        timeout = getattr(self.server, "request_timeout", 15.0)
        if timeout is None:
            timeout = 15.0
        try:
            self.connection.settimeout(timeout)
        except Exception:
            pass

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # v5.7.2 安全加固：统一安全响应头
        # - X-Content-Type-Options: nosniff 防止 MIME 嗅探
        # - X-Frame-Options: DENY 防止点击劫持
        # - Referrer-Policy: no-referrer 不泄漏来源 URL
        # - Cache-Control: no-store 敏感记忆数据禁止落入浏览器/中间缓存
        # - Strict-Transport-Security: 仅服务端 TLS 启用时下发（见 start_api_server）
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        # 用 getattr 兜底：响应桩/测试对象可能不是 MindForgeAPIHandler 实例。
        # HSTS 下发条件（二选一）：
        #   1) 服务端自启 TLS（_tls_enabled，由 ssl_certfile 启用）；
        #   2) 显式信任 HTTPS 反代（MINDFORGE_TRUST_PROXY=1）且请求经
        #      X-Forwarded-Proto: https 到达——纯 HTTP 直连绝不因伪造头下发。
        if getattr(self, "_tls_enabled", False):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        elif (
            getattr(self, "_trust_proxy", False)
            and self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        ):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        # v5.4.8 安全修复：CORS 限制为配置的源（默认仅允许同源）
        allowed_origin = os.environ.get("MINDFORGE_CORS_ORIGIN", "")
        if allowed_origin:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            # v5.6.5 P2 #15：Allow-Methods/Headers 仅在显式配置 Allow-Origin
            # （即确实允许跨域）时才下发，避免未开启 CORS 却无条件暴露跨域策略。
            self.send_header(
                "Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS"
            )
            self.send_header(
                "Access-Control-Allow-Headers", "Content-Type, Authorization"
            )
        self.end_headers()
        self.wfile.write(body)

    # v6.6.3（M2）：_read_body 的「已自行发送响应」哨兵——此前 413 分支
    # 与 body 非法分支共用 None 返回值，调用方无法区分，对超限请求连发
    # 413 + 400 两个完整 HTTP 响应；keep-alive 客户端/反向代理会把第二
    # 个响应错配到下一个请求，静默丢请求。
    _BODY_RESPONSE_SENT = object()

    def _send_html(self, html_body: str, csp: str = "", status: int = 200):
        """下发 HTML 响应（v6.8.0：本地控制台壳专用）。

        安全响应头与 _send_json 同款（nosniff / DENY / no-referrer /
        no-store）；csp 非空时追加 Content-Security-Policy。
        """
        body = html_body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        if getattr(self, "_tls_enabled", False):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        elif (
            getattr(self, "_trust_proxy", False)
            and self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        ):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.end_headers()
        self.wfile.write(body)

    def _send_dashboard_shell(self):
        """下发本地控制台壳（v6.8.0）。

        壳 = 静态自包含 HTML + 服务端注入的版本号，不含任何记忆数据；
        未授权可读性与根路径 / 对齐。数据端点 /api/dashboard 与
        /api/search 一律位于 _check_auth 之后。
        """
        from mindforge.dashboard.page import render_dashboard_page, DASHBOARD_CSP
        self._send_html(
            render_dashboard_page(MF_VERSION), csp=DASHBOARD_CSP)


    def _read_body(self):
        # v5.6.2 安全修复：Content-Length 非数值时返回 None，不抛异常
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except (ValueError, TypeError):
            return None
        if content_length == 0:
            # v5.5.3 fix: 返回 None 让调用方统一处理错误响应，避免双重写入
            return None
        # v5.4.8 安全修复：请求体大小限制
        if content_length > MAX_BODY_SIZE:
            # v5.9.0 P3-3：有界 drain 后响应 413——客户端真实在传 body 时
            # 读掉有限量剩余数据（避免 Broken pipe），但声明大 body 却不
            # 发送的客户端（挂起攻击）在短超时后立即得到 413，不阻塞。
            drained = 0
            prev_timeout = None
            try:
                prev_timeout = self.connection.gettimeout()
            except Exception:
                prev_timeout = None
            try:
                self.connection.settimeout(2.0)
                cap = min(content_length, MAX_BODY_SIZE + 1_048_576)
                while drained < cap:
                    chunk = self.rfile.read(min(65536, cap - drained))
                    if not chunk:
                        break
                    drained += len(chunk)
            except Exception:
                pass
            finally:
                # 恢复 drain 前的超时（而非 None 无限阻塞），无记录时回退 server.request_timeout
                restore_timeout = (
                    prev_timeout if prev_timeout is not None
                    else getattr(self.server, "request_timeout", 15.0)
                )
                if restore_timeout is None:
                    restore_timeout = 15.0
                try:
                    self.connection.settimeout(restore_timeout)
                except Exception:
                    pass
            # v6.9.30：drain 在短超时内未读满声明长度（或超出 drain 上限）时，
            # socket 中仍残留未读请求体字节，若复用 keep-alive 会污染下一请求，
            # 与 408 分支一致关闭连接。
            if drained < content_length:
                self.close_connection = True
            self._send_json(
                {
                    "error": f"Request body too large (max {MAX_BODY_SIZE // 1024 // 1024}MB)"
                },
                413,
            )
            # v6.6.3（M2）：已回 413，返回哨兵，调用方不再补发 400。
            return self._BODY_RESPONSE_SENT
        if content_length < 0:
            return None
        try:
            raw = self.rfile.read(content_length)
        except (socket.timeout, TimeoutError) as exc:
            # 慢客户端 body 读取超时：回 408 并关闭连接，复用哨兵防调用方二次发包
            logger.warning("HTTP 请求体读取超时 (%s)，返回 408 并关闭连接", type(exc).__name__)
            self.close_connection = True
            try:
                self._send_json({"error": "Request body read timed out"}, 408)
            except Exception:
                pass
            return self._BODY_RESPONSE_SENT
        try:
            # P2 #23 修复：外部输入用安全 JSON 解析（深度+大小限制）
            from mindforge.core.storage import _safe_json_loads

            return _safe_json_loads(raw.decode("utf-8"))
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def _filter_audit_readable(self, entries, caller: str, session_id: str):
        """只读批量过滤当前调用者可见的记忆审计条目。

        替代原逐条 `mf.get(...)`：绝不调用 `mf.get`、不解密正文、不触发自动过期写库或
        `_update_access`（不改 access_count / last_accessed_at）。可见性判定与 `mf.get`
        等价（排除 trash、排除已过期的 expires_at、`privacy_engine.check_access`、
        压缩摘要源所有权链路检查），并保持审计条目原有倒序顺序。
        fail-closed（v6.9.30）：无 `caller` 或 storage/privacy 缺失、缺少
        `_get_conn`/`_row_to_entry` 方法时返回 `[]`，不兜底放行原始条目。
        """
        # v6.9.30 fail-closed：无调用者身份或存储/隐私引擎缺失/接口不完整时
        # 一律返回空列表，绝不兜底原样放行审计条目。
        if not caller:
            return []
        if not entries:
            return entries
        mf = self.mindforge
        storage = getattr(mf, "storage", None) or getattr(mf, "_storage", None)
        privacy = getattr(mf, "privacy_engine", None)
        if (storage is None or privacy is None
                or not hasattr(storage, "_get_conn")
                or not hasattr(storage, "_row_to_entry")):
            return []

        now = time.time()
        entry_cache = {}  # memory_id -> Optional[MemoryEntry]
        fetch_queue = []

        def _flush_fetch():
            ids = sorted({mid for mid in fetch_queue if mid and mid not in entry_cache})
            fetch_queue.clear()
            if not ids:
                return
            conn = storage._get_conn()
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM memories WHERE category != 'trash' AND id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    entry_cache[row["id"]] = storage._row_to_entry(row)
            for mid in ids:
                entry_cache.setdefault(mid, None)

        fetch_queue.extend(e.get("memory_id") for e in entries if e.get("memory_id"))
        _flush_fetch()

        def _readable(entry, depth=0):
            if entry is None:
                return False
            exp = getattr(entry, "expires_at", 0) or 0
            if exp and exp > 0 and exp <= now:
                return False
            ok, _reason = privacy.check_access(entry, caller, session_id)
            if not ok:
                return False
            meta = getattr(entry, "metadata", None)
            if (isinstance(meta, dict) and meta.get("is_compression_summary")
                    and (caller or session_id)):
                if depth >= 4:
                    return False
                cluster_id = meta.get("cluster_id")
                if not cluster_id:
                    return False
                try:
                    row = storage._get_conn().execute(
                        "SELECT source_ids FROM compressions WHERE cluster_id = ?",
                        (cluster_id,),
                    ).fetchone()
                    source_ids = json.loads(row[0]) if row and row[0] else []
                except Exception:
                    return False
                if not isinstance(source_ids, list) or not source_ids:
                    return False
                missing = [sid for sid in source_ids if sid not in entry_cache]
                if missing:
                    fetch_queue.extend(missing)
                    _flush_fetch()
                return all(_readable(entry_cache.get(sid), depth + 1)
                           for sid in source_ids)
            return True

        return [
            e for e in entries
            if not e.get("memory_id") or _readable(entry_cache.get(e["memory_id"]))
        ]

    def _extract_mem_id(self, path: str, prefix: str = "/api/memories/") -> str:
        """从路径中安全提取记忆 ID（v5.6.2 安全修复：防路径遍历/注入）

        拒绝包含路径分隔符、空字节、超长值等可疑输入。
        """
        if not path.startswith(prefix):
            return ""
        mem_id = path[len(prefix) :]
        # v5.6.2 安全校验：拒绝路径遍历字符、空字节、过长 ID
        if not mem_id or len(mem_id) > 128:
            return ""
        if "\x00" in mem_id or "/" in mem_id or "\\" in mem_id:
            return ""
        if ".." in mem_id:
            return ""
        return mem_id

    def _client_identity_trusted(self) -> bool:
        """v5.6.5 P1 #9：是否信任客户端自报身份（X-Agent-Id / agent）。

        ``X-Agent-Id`` 可被任意客户端伪造，默认**不信任**，防止通过冒充其他
        Agent 身份绕过 list/export 的隐私过滤。仅当运维显式设置
        ``MINDFORGE_TRUST_AGENT_HEADER=1`` 且已配置网关级 Bearer 认证
        （MINDFORGE_API_KEY）时才接受该头——适用于身份由可信网关鉴权后
        透传的部署。完整的端到端 Agent 身份联邦属于 v6.0 方案。
        """
        if not os.environ.get("MINDFORGE_API_KEY", ""):
            return False  # 无网关认证的裸 noauth 模式绝不信任自报身份
        flag = os.environ.get("MINDFORGE_TRUST_AGENT_HEADER", "").strip().lower()
        return flag in ("1", "true", "yes", "on")

    def _extract_actor(self, qs: Dict[str, list]) -> str:
        """提取用于 list/export 隐私过滤的调用者身份（F1，v5.6.5 P1 #9 加固）。

        - 可信部署（见 _client_identity_trusted）：``X-Agent-Id`` 头 > ``agent`` 查询参数；
        - 默认可信度不足：忽略客户端自报身份，回落到服务端固定的
          ``MINDFORGE_AGENT_ID``（未配置则为 ""，即本地单属主不过滤），
          杜绝伪造 Agent 身份跨租户读取。
        """
        if self._client_identity_trusted():
            try:
                header_actor = (self.headers.get("X-Agent-Id") or "").strip()
            except Exception:
                header_actor = ""
            if header_actor:
                return header_actor[:128]
            query_actor = (qs.get("agent", [""])[0] or "").strip()
            return query_actor[:128]
        # 默认：不采信任何客户端自报身份
        server_agent = (os.environ.get("MINDFORGE_AGENT_ID", "") or "").strip()[:128]
        if server_agent:
            return server_agent
        # v5.7.3 安全修复：已配置 API Key 的部署中，未声明的调用者一律按
        # anonymous 处理（fail-closed），仅可访问 PUBLIC 级记忆；杜绝空身份
        # 绕过 _filter_by_privacy 全量读取 PRIVATE/STRICT 记忆。
        if (os.environ.get("MINDFORGE_API_KEY", "") or "").strip():
            return "anonymous"
        # 本地单用户无 API Key 模式：保留空身份（本机全量可见），兼容 CLI 场景
        return ""

    def _global_admin_allowed(self) -> bool:
        return not self._extract_actor({}) and not os.environ.get(
            "MINDFORGE_API_KEY", "").strip()

    def _meta_admin_allowed(self) -> bool:
        """v6.9.27：/meta 全局报表的独立管理员权限（与 _global_admin_allowed 解耦）。

        - 配置 MINDFORGE_ADMIN_KEY：要求 X-Admin-Key 头或 Bearer == 管理密钥
          （hmac.compare_digest 常量时间比较）；普通 MINDFORGE_API_KEY 不能替代。
        - 未配置 MINDFORGE_ADMIN_KEY：仅显式 MINDFORGE_ALLOW_NOAUTH=1 本机模式
          且无 API Key、无受信第三方 actor 时放行；否则 fail-closed。
        """
        admin_key = (os.environ.get("MINDFORGE_ADMIN_KEY", "") or "").strip()
        if admin_key:
            provided = (self.headers.get("X-Admin-Key", "") or "").strip()
            if provided and hmac.compare_digest(provided, admin_key):
                return True
            auth_header = self.headers.get("Authorization", "") or ""
            if auth_header.startswith("Bearer ") and hmac.compare_digest(
                    auth_header[7:], admin_key):
                return True
            return False
        api_key_set = bool((os.environ.get("MINDFORGE_API_KEY", "") or "").strip())
        allow_noauth = (os.environ.get("MINDFORGE_ALLOW_NOAUTH", "0") or "").strip().lower() in (
            "1", "true", "yes", "on")
        return allow_noauth and not api_key_set and not self._extract_actor({})

    def _check_host_and_origin(self) -> bool:
        """Host / Origin 白名单校验（v6.9.27 O2：防 DNS rebinding 与跨站请求）。

        - 真实浏览器/DNS rebinding 请求必带 Host 头；Host 头缺失时视为本地
          非浏览器客户端/单元测试桩放行（HTTP/1.0 直连兼容）。
        - Origin 头存在时必须是同源（与 Host 一致）或等于 MINDFORGE_CORS_ORIGIN。
        """
        headers = getattr(self, "headers", {}) or {}
        host_hdr = (headers.get("Host", "") or "").strip().lower()
        bound_hosts = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}
        srv = getattr(self, "server", None)
        addr = getattr(srv, "server_address", None)
        if isinstance(addr, (tuple, list)) and addr and isinstance(addr[0], str):
            bound_hosts.add(addr[0].lower())
        extra_host = getattr(self, "_bound_host", "") or ""
        if extra_host:
            bound_hosts.add(str(extra_host).lower())

        if host_hdr:
            if host_hdr.startswith("["):
                end = host_hdr.find("]")
                hostname = host_hdr[1:end] if end != -1 else ""
            else:
                hostname = host_hdr.split(":", 1)[0]
            if hostname not in bound_hosts:
                self._send_json({"error": "Invalid Host header"}, 403)
                return False

        origin = (headers.get("Origin", "") or "").strip()
        if origin:
            allowed_cors = (os.environ.get("MINDFORGE_CORS_ORIGIN", "") or "").strip().rstrip("/")
            parsed_o = urlparse(origin)
            origin_ok = False
            if parsed_o.scheme in ("http", "https") and parsed_o.netloc:
                if host_hdr and parsed_o.netloc.lower() == host_hdr:
                    origin_ok = True
                elif allowed_cors and origin.rstrip("/") == allowed_cors:
                    origin_ok = True
            if not origin_ok:
                self._send_json({"error": "Origin not allowed"}, 403)
                return False
        return True

    def _check_csrf_content_type(self) -> bool:
        """写请求 CSRF 简单请求防护（v6.9.27 O2）。

        无有效 Bearer 凭证时（尤其 MINDFORGE_ALLOW_NOAUTH=1 本机开放模式），
        显式非 application/json 的 Content-Type（如 text/plain、表单编码）拒绝 415。
        未带 Content-Type 的请求为兼容既有 http.client 调用方予以放行。
        """
        headers = getattr(self, "headers", {}) or {}
        api_key = (os.environ.get("MINDFORGE_API_KEY", "") or "").strip()
        auth_header = headers.get("Authorization", "") or ""
        if api_key and auth_header.startswith("Bearer ") and hmac.compare_digest(
                auth_header[7:], api_key):
            return True
        ct = (headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
        if ct and ct != "application/json":
            self._send_json(
                {"error": "Content-Type must be application/json for unauthenticated write requests"},
                415,
            )
            return False
        return True

    def _check_auth(self):
        """验证 Bearer Token（通过 MINDFORGE_API_KEY 环境变量配置）

        v5.6.3 安全增强（P1 #12 修复）：
        - MINDFORGE_ALLOW_NOAUTH 默认 "0"（fail-closed），多用户主机安全。
          单用户本地使用需显式设 MINDFORGE_ALLOW_NOAUTH=1 开启无认证模式。
        - 设置 MINDFORGE_API_KEY 后，所有非 /api/health 端点必须携带正确 Bearer Token。
        - 非 localhost 绑定且无 API Key 时，启动阶段直接拒绝（fail-closed）。
        """
        api_key = os.environ.get("MINDFORGE_API_KEY", "")
        if not api_key:
            # P1 修复：默认 fail-closed，显式设置 ALLOW_NOAUTH=1 才开放本地无认证
            allow_noauth = os.environ.get("MINDFORGE_ALLOW_NOAUTH", "0").strip().lower()
            if allow_noauth not in ("1", "true", "yes", "on"):
                self._send_json(
                    {"error": "Unauthorized (MINDFORGE_API_KEY required)"}, 401
                )
                return False
            # 显式开启的无认证模式：记录一次性告警
            if not getattr(self.__class__, "_auth_warned", False):
                logger.warning(
                    "MINDFORGE_API_KEY not set — API is open to all LOCAL requests. "
                    "Set MINDFORGE_API_KEY to require authentication, or set "
                    "MINDFORGE_ALLOW_NOAUTH=0 to force auth on all interfaces. "
                    "Binding to a non-localhost host without MINDFORGE_API_KEY is refused at startup."
                )
                self.__class__._auth_warned = True
            return True
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
            if hmac.compare_digest(token, api_key):
                return True
        self._send_json({"error": "Unauthorized"}, 401)
        return False

    def _check_readonly(self):
        """v6.7.11 最小权限：MINDFORGE_READONLY=1 时拒绝一切写方法。

        只读实例供对外发放最小权限 token（如仅召回/统计的 Agent）：
        GET 检索/统计保留，POST/PUT/DELETE 一律 403。默认关闭，存量行为不变。
        返回 True 表示已拒绝（调用方应直接 return）。
        """
        flag = os.environ.get("MINDFORGE_READONLY", "0").strip().lower()
        if flag in ("1", "true", "yes", "on"):
            self._send_json(
                {"error": "Read-only mode (MINDFORGE_READONLY=1): write operations disabled"},
                403,
            )
            return True
        return False

    def do_OPTIONS(self):
        # v5.6.2 安全修复：OPTIONS 也走限流，防止 CORS Preflight DoS
        if not self._check_host_and_origin():
            return
        if not self._check_rate_limit():
            return
        self._send_json({"status": "ok"})

    def _check_rate_limit(self, write: bool = False, heavy: bool = False) -> bool:
        """v5.6.1 安全修复：统一限流检查（所有 HTTP 方法共用）。
        返回 True 表示允许，False 表示已返回 429。

        v5.7.0 P2 分级限流：
        - 读路径：全局 100 req/60s/IP；
        - 写路径（POST/PUT/DELETE）：额外 30 req/60s/IP；
        - 批量/导入端点：额外 10 req/60s/IP。
        """
        client_ip = self.client_address[0]
        rate_key = _normalize_ip(client_ip)
        if not _rate_limiter.check(rate_key):
            self._send_json({"error": "Rate limit exceeded. Try again later."}, 429)
            return False
        if write and not _write_limiter.check(rate_key):
            self._send_json({"error": "Rate limit exceeded for write operations."}, 429)
            return False
        if heavy and not _import_limiter.check(rate_key):
            self._send_json({"error": "Rate limit exceeded for bulk operations."}, 429)
            return False
        return True

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if not self._check_host_and_origin():
            return

        # v5.4.7 修复 H-7：速率限制
        if not self._check_rate_limit():
            return

        # v6.8.0：/dashboard 控制台壳加入免认证白名单——壳仅含静态
        # HTML/CSS/JS 与版本号，不含记忆数据；数据端点 /api/dashboard
        # 与 /api/search 仍一律 _check_auth（见各自分支前无需再判）。
        if path not in ("/api/health", "/", "/dashboard", "/dashboard/3d") \
                and not self._check_auth():
            return

        try:
            if path == "/dashboard":
                # v6.8.0：本地控制台壳。自包含 HTML（无外链资源），
                # 不含任何记忆数据；数据由页面经 /api/dashboard 与
                # /api/search（均在 _check_auth 之后）拉取。
                self._send_dashboard_shell()
                return

            if path == "/dashboard/3d":
                # v6.9.3：三维可视化预览壳。与 /dashboard 同一安全模型：
                # 静态自包含 HTML（Canvas 2D 手写透视投影，零依赖），
                # 不含任何记忆数据；数据由页面经 /api/dashboard3d
                # （在 _check_auth 之后）拉取。
                from mindforge.dashboard.page3d import (
                    render_dashboard3d_page, DASHBOARD_CSP)
                self._send_html(
                    render_dashboard3d_page(MF_VERSION), csp=DASHBOARD_CSP)
                return

            if path == "/api/health":
                try:
                    result = self.mindforge.health_check()
                except Exception as he:
                    # v5.6.5 P3 #22：存储不可用属服务暂时不可用，返回 503 而非 500
                    logger.error("health_check storage failure: %s", he)
                    self._send_json(
                        {"status": "unhealthy", "error": "storage unavailable"}, 503
                    )
                    return
                # P2-02 安全修复：/api/health 全程无需认证（见 do_GET 的分发条件），
                # 因此无论是否配置 MINDFORGE_API_KEY，都只回最小化状态，绝不外泄
                # total_memories / db_size_bytes / 缺失索引名 / recommendations 等指纹信息。
                # 需要详细健康诊断请使用已认证的 /api/stats 等端点。
                # v6.9.27（O15）：critical 返回 HTTP 503（healthy/warning 保持 200），
                # 便于负载均衡/探针摘流；响应体保留最小状态详情。
                status_val = str(result.get("status", "unknown") or "unknown")
                code = 503 if status_val == "critical" else 200
                self._send_json(
                    {"status": status_val, "healthy": status_val == "healthy"},
                    code,
                )

            elif path == "/api/dashboard":
                # v6.8.0：本地控制台聚合数据（需认证）。
                # 隐私模型与 /api/stats、/api/memories 完全一致：
                # actor 经 _extract_actor 提取后交 facade 过滤，
                # 未授权者只能看到自己可见的记忆切片。
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                recent_limit = _safe_int(
                    qs.get("recent_limit", ["10"])[0], default=10,
                    min_val=1, max_val=50)
                preview_chars = _safe_int(
                    qs.get("preview_chars", ["240"])[0], default=240,
                    min_val=1, max_val=1000)
                summary = self.mindforge.dashboard_summary(
                    actor=actor, session_id=session_id,
                    recent_limit=recent_limit, preview_chars=preview_chars)
                # 版本与 actor 由服务端补充（页面顶栏徽标 / actor 铭牌）
                summary["version"] = MF_VERSION
                summary["actor"] = actor
                self._send_json(summary)

            elif path == "/api/dashboard3d":
                # v6.9.3：三维可视化快照（需认证）。隐私模型与
                # /api/dashboard 完全一致；节点上限默认 800，
                # 事件经 since 增量轮询（页面 2s 一次）。
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                snap = self.mindforge.dashboard_3d_snapshot(
                    actor=actor, session_id=session_id,
                    node_limit=_safe_int(
                        qs.get("node_limit", ["800"])[0], default=800,
                        min_val=1, max_val=5000),
                    link_limit=_safe_int(
                        qs.get("link_limit", ["500"])[0], default=500,
                        min_val=1, max_val=5000),
                    event_limit=_safe_int(
                        qs.get("event_limit", ["40"])[0], default=40,
                        min_val=1, max_val=200),
                    event_since=_safe_float(
                        qs.get("event_since", ["0"])[0], default=0.0,
                        min_val=0.0, max_val=4102444800.0),
                    preview_chars=_safe_int(
                        qs.get("preview_chars", ["60"])[0], default=60,
                        min_val=1, max_val=200))
                snap["version"] = MF_VERSION
                snap["actor"] = actor
                self._send_json(snap)

            elif path == "/api/stats":
                if not self._global_admin_allowed():
                    self._send_json({"error": "Global statistics require a trusted local administrator"}, 403)
                    return
                result = self.mindforge.stats()
                self._send_json(result)

            elif path == "/api/meta/report":
                if not self._meta_admin_allowed():
                    self._send_json({"error": "Global report requires MINDFORGE_ADMIN_KEY (or MINDFORGE_ALLOW_NOAUTH=1 local admin mode)"}, 403)
                    return
                # v5.9.0 记忆健康报告：仅统计与元数据，不含明文，位于鉴权网关之后
                self._send_json(self.mindforge.memory_report())

            elif path == "/api/meta/privacy":
                if not self._meta_admin_allowed():
                    self._send_json({"error": "Global privacy report requires MINDFORGE_ADMIN_KEY (or MINDFORGE_ALLOW_NOAUTH=1 local admin mode)"}, 403)
                    return
                # v5.9.2 隐私健康体检：仅统计与元数据，不含明文，位于鉴权网关之后
                self._send_json(self.mindforge.privacy_report())

            elif path == "/api/meta/graph":
                # v5.9.3 知识图谱导出（不含记忆明文，max_privacy 隐私过滤）
                mp = (qs.get("max_privacy", ["INTERNAL"])[0] or "INTERNAL").upper()
                if mp not in ("PUBLIC", "INTERNAL", "PRIVATE", "STRICT"):
                    mp = "INTERNAL"
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                if actor:
                    mp = "INTERNAL"
                self._send_json(self.mindforge.export_graph(
                    max_privacy=mp, actor=actor, session_id=session_id))

            elif path == "/api/audit":
                # v5.9.0 审计日志导出（GDPR/取证）：limit/since/actor 过滤
                limit = _safe_int(
                    qs.get("limit", ["100"])[0], default=100, min_val=1, max_val=10000
                )
                since = 0.0
                try:
                    parsed_since = float(qs.get("since", ["0"])[0])
                    if math.isfinite(parsed_since) and parsed_since >= 0:
                        since = parsed_since
                except (ValueError, TypeError):
                    since = 0.0
                caller = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                entries = self.mindforge.export_audit(
                    limit=limit, since=since, actor=caller)
                if caller:
                    entries = self._filter_audit_readable(
                        entries, caller, session_id)
                self._send_json({"count": len(entries), "entries": entries})

            elif path == "/api/tags":
                entries = self.mindforge._authorized_memories(
                    limit=10000, actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or "")
                tag_counts = {}
                for entry in entries:
                    tags = entry.tags or []
                    if not isinstance(tags, list):
                        continue
                    for tag in tags:
                        # P2-04：JSON 与逗号分隔两条路径统一消毒后再计数
                        clean = _sanitize_tag(tag)
                        if not clean:
                            continue
                        tag_counts[clean] = tag_counts.get(clean, 0) + 1
                self._send_json(
                    {
                        "tags": sorted(
                            tag_counts.items(), key=lambda x: x[1], reverse=True
                        )
                    }
                )

            elif path == "/api/search":
                q = qs.get("q", [""])[0]
                if not q:
                    self._send_json({"error": "Missing query parameter 'q'"}, 400)
                    return
                # v5.4.7 修复 H-1：安全解析参数
                limit = _safe_int(
                    qs.get("limit", ["10"])[0], default=10, min_val=1, max_val=1000
                )
                min_relevance = _safe_float(
                    qs.get("min_relevance", ["0.3"])[0],
                    default=0.3,
                    min_val=0.0,
                    max_val=1.0,
                )
                categories = qs.get("categories", None)
                # v6.3.2: explain=1/true 时返回每条结果的得分分解
                explain_raw = (qs.get("explain", ["false"])[0] or "false").strip().lower()
                explain = explain_raw in ("1", "true", "yes", "on")
                result = self.mindforge.search(
                    query=q,
                    max_results=limit,
                    min_relevance=min_relevance,
                    categories=categories,
                    # v5.7.3 安全修复：透传调用者身份，search 内部按隐私等级过滤
                    agent_id=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                    explain=explain,
                )
                chunks = []
                if hasattr(result, "chunks"):
                    for chunk in result.chunks:
                        item = {
                            "id": chunk.memory_id,
                            "content": chunk.content,
                            "category": chunk.category,
                            "relevance_score": chunk.relevance_score,
                            "tags": chunk.tags if hasattr(chunk, "tags") else [],
                        }
                        # v6.3.2: 仅 explain=true 时携带（不请求则响应形状与旧版完全一致）
                        if explain:
                            item["score_breakdown"] = getattr(
                                chunk, "score_breakdown", None
                            )
                        chunks.append(item)
                self._send_json(
                    {
                        "query": q,
                        "results": chunks,
                        "total": len(chunks),
                        "approximate": getattr(result, "approximate", False),
                    }
                )

            elif path == "/api/memories":
                # v5.4.7 修复 H-1：安全解析参数
                limit = _safe_int(
                    qs.get("limit", ["50"])[0], default=50, min_val=1, max_val=10000
                )
                offset = _safe_int(
                    qs.get("offset", ["0"])[0], default=0, min_val=0, max_val=1000000
                )
                # v5.7.0 P2：分类参数消毒
                category = _sanitize_category(
                    qs.get("category", [None])[0], default=None
                )
                # F1 修复：列表接口接入隐私过滤（X-Agent-Id 头 / agent 查询参数）
                entries = self.mindforge.list(
                    category=category,
                    limit=limit,
                    offset=offset,
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                memories = []
                for e in entries:
                    memories.append(e.to_dict() if hasattr(e, "to_dict") else vars(e))
                self._send_json(
                    {
                        "memories": memories,
                        "total": len(memories),
                        "limit": limit,
                        "offset": offset,
                    }
                )

            elif path.startswith("/api/memories/"):
                mem_id = self._extract_mem_id(path)
                if not mem_id:
                    self._send_json({"error": "Invalid memory ID"}, 400)
                    return
                entry = self.mindforge.get(
                    mem_id,
                    # v5.7.3 安全修复：透传调用者身份，单条读取同样校验隐私等级
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                if entry:
                    self._send_json(
                        entry.to_dict() if hasattr(entry, "to_dict") else vars(entry)
                    )
                else:
                    self._send_json({"error": "Memory not found"}, 404)

            elif path == "/api/export":
                max_export_limit = 5000  # P1-001: 导出上限 5000 条
                # F1 修复：导出同样是记忆读取入口，必须带上调用者身份做隐私过滤
                entries = self.mindforge.list(
                    limit=max_export_limit,
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                memories = [
                    e.to_dict() if hasattr(e, "to_dict") else vars(e) for e in entries
                ]
                # P3-3: 截断时添加 truncated 标志
                truncated = len(entries) >= max_export_limit
                self._send_json(
                    {
                        "version": MF_VERSION,
                        "total": len(memories),
                        "truncated": truncated,
                        "max_limit": max_export_limit if truncated else None,
                        "memories": memories,
                    }
                )

            elif path == "/api/gdpr/report":
                if not self._global_admin_allowed():
                    self._send_json({"error": "Global GDPR report requires a trusted local administrator"}, 403)
                    return
                # v6.5.6：GDPR 合规报告（数据地图）
                self._send_json(self.mindforge.gdpr_report())
            elif path == "/api/compressions":
                # v6.5.6：压缩簇列表
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json({"clusters": self.mindforge.list_compressions(
                    actor=actor, session_id=session_id)})
            elif path == "/api/valid-at":
                # v5.7.6 新增：Bi-temporal as-of 查询（事实有效时间）
                ts_raw = qs.get("ts", [None])[0]
                ts = None
                if ts_raw is not None:
                    try:
                        ts = float(ts_raw)
                        if not math.isfinite(ts):
                            raise ValueError("non-finite ts")
                    except (TypeError, ValueError):
                        self._send_json({"error": "Invalid 'ts' parameter"}, 400)
                        return
                limit = _safe_int(
                    qs.get("limit", ["50"])[0], default=50, min_val=1, max_val=10000
                )
                category = _sanitize_category(
                    qs.get("category", [None])[0], default=None
                )
                entries = self.mindforge.valid_at(
                    timestamp=ts,
                    category=category,
                    limit=limit,
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                memories = [
                    e.to_dict() if hasattr(e, "to_dict") else vars(e) for e in entries
                ]
                self._send_json(
                    {"as_of": ts, "total": len(memories), "memories": memories}
                )


            elif path == "/api/embedding/status":
                # v5.7.8：嵌入向量状态（后端/模型/维度/已嵌入数）
                try:
                    st = self.mindforge.get_embedding_status()
                    self._send_json(st)
                except Exception as e:
                    _log_unhandled_api_error(e)
                    self._send_json({"error": "Internal server error"}, 500)
            elif path == "/api/skills/stats":
                self._send_json(self.mindforge.skill_stats(
                    actor=self._extract_actor(qs)))
            elif path == "/api/skills/match":
                query = qs.get("query", [""])[0]
                if not query:
                    self._send_json({"error": "Missing 'query' param"}, 400)
                    return
                limit = _safe_int(qs.get("limit", ["5"])[0] or 5, default=5)
                self._send_json({"query": query,
                                 "skills": self.mindforge.skill_match(
                                     query, limit=limit, actor=self._extract_actor(qs))})
            elif path == "/api/skills":
                limit = _safe_int(qs.get("limit", ["50"])[0] or 50, default=50)
                self._send_json({"skills": self.mindforge.skill_list(
                    limit=limit, actor=self._extract_actor(qs))})
            elif path == "/api/skills/render":
                name = qs.get("name", [""])[0]
                if not name:
                    self._send_json({"error": "Missing 'name' param"}, 400)
                    return
                params = {}
                for p in qs.get("param", []):
                    if ":" in p:
                        k, v = p.split(":", 1)
                        params[k] = v
                out = self.mindforge.skill_render(
                    name, actor=self._extract_actor(qs), **params)
                if out is None:
                    self._send_json({"error": f"skill not found: {name}"}, 404)
                    return
                self._send_json({"name": name, "rendered": out})
            elif path == "/api/experience/cases":
                limit = _safe_int(qs.get("limit", ["20"])[0] or 20, default=20)
                self._send_json({"cases": self.mindforge.skill_cases(
                    limit=limit, outcome=qs.get("outcome", [""])[0],
                    actor=self._extract_actor(qs))})
            elif path == "/api/graph/stats":
                self._send_json(self.mindforge.graph_stats(
                    actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or ""))
            elif path == "/api/graph/related":
                entity = qs.get("entity", [""])[0]
                if not entity:
                    self._send_json({"error": "Missing 'entity' param"}, 400)
                    return
                depth = _safe_int(qs.get("depth", ["2"])[0] or 2, default=2,
                                  min_val=1, max_val=10)
                self._send_json({"entity": entity, "depth": depth,
                                 "related": self.mindforge.graph_related(
                                     entity, depth=depth, actor=self._extract_actor(qs),
                                     session_id=qs.get("session", [""])[0] or "")})
            elif path == "/api/graph/path":
                frm = qs.get("from", [""])[0]
                to = qs.get("to", [""])[0]
                if not frm or not to:
                    self._send_json({"error": "Missing 'from'/'to' params"}, 400)
                    return
                self._send_json(self.mindforge.graph_path(
                    frm, to, actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or "") or {"path": None})
            elif path == "/api/connectors":
                from mindforge.modules.connectors import list_connectors
                self._send_json({"connectors": list_connectors()})
            elif path == "/api/timeline":
                # v6.0.0 功能 2：记忆时间线可视化（聚合统计，不含明文）
                days = _safe_int(qs.get("days", ["365"])[0], default=365,
                                 min_val=1, max_val=3650)
                self._send_json(self.mindforge.timeline_visual(
                    category=qs.get("category", [""])[0] or None, days=days,
                    actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or ""))
            elif path == "/api/skill-pack/export":
                # v6.0.0 功能 3：导出技能包
                self._send_json(self.mindforge.skill_pack_export(
                    actor=self._extract_actor(qs)))
            elif path == "/api/passport/export":
                # v6.0.0 功能 6：导出记忆护照
                self._send_json(self.mindforge.passport_export(
                    actor=self._extract_actor(qs)))
            elif path == "/api/passport/status":
                # v6.0.0 功能 6：护照状态
                self._send_json(self.mindforge.passport_status(
                    actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or ""))
            elif path == "/api/evolution/stats":
                # v6.0.0 功能 4：演变统计
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json(self.mindforge.evolution_stats(
                    actor=actor, session_id=session_id))
            elif path == "/api/evolution/history":
                # v6.0.0 功能 4：演变历史
                mid = qs.get("memory_id", [""])[0]
                if not mid:
                    self._send_json({"error": "Missing 'memory_id' param"}, 400)
                    return
                limit = _safe_int(qs.get("limit", ["50"])[0] or 50, default=50)
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json({"memory_id": mid,
                                 "evolutions": self.mindforge.list_evolutions(
                                     mid, limit=limit, actor=actor,
                                     session_id=session_id)})
            elif path == "/api/outcome/stats":
                # v6.0.0 功能 5：结果学习统计
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json(self.mindforge.outcome_stats(
                    actor=actor, session_id=session_id))
            elif path == "/api/forget/stats":
                # v6.0.0 功能 7：遗忘统计
                self._send_json(self.mindforge.forget_stats(
                    actor=self._extract_actor(qs),
                    session_id=qs.get("session", [""])[0] or ""))
            elif path == "/api/forget/explain":
                # v6.0.0 功能 7：解释遗忘
                mid = qs.get("memory_id", [""])[0]
                if not mid:
                    self._send_json({"error": "Missing 'memory_id' param"}, 400)
                    return
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json(self.mindforge.forget_explain(
                    mid, actor=actor, session_id=session_id))
            elif path == "/api/follow-ups/due":
                # v6.0.0 功能 8：到期跟进
                limit = _safe_int(qs.get("limit", ["20"])[0] or 20, default=20)
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json({"due": self.mindforge.follow_up_due(
                    limit=limit, actor=actor, session_id=session_id)})
            elif path == "/api/follow-ups":
                # v6.0.0 功能 8：跟进列表
                limit = _safe_int(qs.get("limit", ["50"])[0] or 50, default=50)
                include_resolved = qs.get("include_resolved", ["false"])[0].lower() == "true"
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json({"follow_ups": self.mindforge.follow_up_list(
                    include_resolved=include_resolved, limit=limit,
                    actor=actor, session_id=session_id)})

            elif path == "/api/v6/status":
                # v6.0.0 正式版：v6 端口总览（多 Agent 协作 + 6G AI 记忆预览）
                self._send_json(self.mindforge.v6_status())
            elif path == "/api/preview/channels":
                # v6.0.0 正式版：6G 预览通道列表
                include_closed = qs.get("include_closed", ["false"])[0].lower() == "true"
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json({
                    "channels": self.mindforge.memory_preview.list_preview_channels(
                        include_closed=include_closed, actor=actor,
                        session_id=session_id),
                })
            elif path == "/api/preview/index":
                # v6.0.0 正式版：6G 增量索引统计
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json(self.mindforge.memory_preview.incremental_index_stats(
                    actor=actor, session_id=session_id))
            elif path == "/api/preview/timeline":
                # v6.0.0 正式版：6G 单记忆时间线
                mid = qs.get("memory_id", [""])[0]
                if not mid:
                    self._send_json({"error": "Missing 'memory_id' param"}, 400)
                    return
                actor = self._extract_actor(qs)
                session_id = qs.get("session", [""])[0] or ""
                self._send_json(self.mindforge.memory_preview.timeline(
                    mid, actor=actor, session_id=session_id))

            elif path == "/":
                # v5.6.5 P2 #16：根路径不再枚举完整 API 端点清单，
                # 避免在信息探测阶段向未授权方暴露攻击面。
                self._send_json(
                    {
                        "name": "MindForge REST API",
                        "version": MF_VERSION,
                        "health": "/api/health",
                    }
                )

            else:
                self._send_json({"error": "Not found"}, 404)

        except Exception as e:
            _log_unhandled_api_error(e)
            self._send_json({"error": "Internal server error"}, 500)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if not self._check_host_and_origin():
            return

        # v5.6.1: 写操作也加限流；v5.7.0 P2：写路径走更严配额
        if not self._check_rate_limit(write=True):
            return

        if self._check_readonly():
            return

        if not self._check_auth():
            return

        if not self._check_csrf_content_type():
            return

        try:
            body = self._read_body()
            # v6.6.3（M2）：超限分支已在 _read_body 内回 413，此处直接返回，
            # 不再对同一连接补发第二个响应。
            if body is self._BODY_RESPONSE_SENT:
                return
            if body is None:
                self._send_json({"error": "Invalid JSON body"}, 400)
                return
            # v5.5.8: 校验 JSON body 必须是 dict（非数组/字符串/数字）
            if not isinstance(body, dict):
                self._send_json({"error": "Request body must be a JSON object"}, 400)
                return

            if path == "/api/memories":
                content = body.get("content", "")
                # v5.6.3 安全修复：content 必须是字符串，否则下游 add() 会抛
                # ValueError 并最终返回 500。在此提前返回 400，给出明确错误。
                if not isinstance(content, str):
                    self._send_json({"error": "Field 'content' must be a string"}, 400)
                    return
                if not content:
                    self._send_json({"error": "Missing 'content' field"}, 400)
                    return
                # v5.7.0 P2：统一参数校验层
                try:
                    category = _sanitize_category(
                        body.get("category", "general"), default="general"
                    )
                    tags = _validate_tags(body.get("tags", []))
                    importance = _validate_importance(body.get("importance"))
                    starred = _validate_starred(body.get("starred"))
                    source_agent = _validate_source_agent(body.get("source_agent", ""))
                    valid_from = _validate_float_ts(body.get("valid_from"))
                    valid_to = _validate_float_ts(body.get("valid_to"))
                except ValueError as ve:
                    self._send_json({"error": str(ve)}, 400)
                    return
                actor = self._extract_actor({})
                source_agent = actor or source_agent
                entry = self.mindforge.add(
                    content=content,
                    category=category,
                    tags=tags,
                    importance=importance,
                    starred=starred,
                    source_agent=source_agent,
                    valid_from=valid_from,
                    valid_to=valid_to,
                )
                self._send_json(
                    entry.to_dict() if hasattr(entry, "to_dict") else vars(entry), 201
                )

            elif path == "/api/gdpr/export":
                if not self._global_admin_allowed():
                    self._send_json({"error": "Global export requires a trusted local administrator"}, 403)
                    return
                # v6.5.6：REST 对齐 CLI 的被遗忘权三件套（报告/导出/擦除）
                data = self.mindforge.gdpr_export_all()
                self._send_json({"count": len(data.get("memories", [])),
                                 "exported_at": data.get("exported_at")})
            elif path == "/api/gdpr/erase":
                if not self._global_admin_allowed():
                    self._send_json({"error": "Global erase requires a trusted local administrator"}, 403)
                    return
                confirm = body.get("confirm", False)
                if confirm is not True:
                    self._send_json(
                        {"error": "irreversible operation: pass confirm=true"},
                        400)
                    return
                res = self.mindforge.gdpr_erase_all(
                    backup=bool(body.get("backup", True)),
                    actor=self._extract_actor({}) or "rest_gdpr_erase")
                self._send_json({"status": "erased", "deleted": res.get("deleted"),
                                 "backup": res.get("backup")})
            elif path == "/api/compress":
                # v6.5.6：REST 对齐记忆压缩入口
                # v6.6.2（F7）修复：threshold/min_cluster_size 类型非法时回
                # 400——此前 ValueError 直接落入 do_POST 顶层 except 回 500，
                # 与同文件其他端点的 400 口径不一致，错误日志也无上下文。
                try:
                    threshold = float(body.get("threshold", 0.75))
                    min_cluster_size = max(1, int(body.get("min_cluster_size", 3)))
                except (TypeError, ValueError):
                    self._send_json(
                        {"error": "'threshold' must be a number and "
                                  "'min_cluster_size' must be an integer"},
                        400)
                    return
                if not math.isfinite(threshold) or not (0.0 <= threshold <= 1.0):
                    self._send_json(
                        {"error": "'threshold' must be a finite number between 0 and 1"},
                        400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                res = self.mindforge.compress_memories(
                    threshold=threshold,
                    dry_run=bool(body.get("dry_run", False)),
                    categories=body.get("categories"),
                    min_cluster_size=min_cluster_size,
                    actor=actor, session_id=session_id)
                self._send_json(res)
            elif path == "/api/agent/forget":
                mid = body.get("id", "")
                if not isinstance(mid, str) or not mid:
                    self._send_json({"error": "Missing 'id' field"}, 400)
                    return
                ok = self.mindforge.agent_forget(
                    mid, reason=body.get("reason", ""),
                    actor=self._extract_actor({}),
                    session_id=body.get("session_id", ""))
                if not ok:
                    self._send_json({"error": "memory not found or not accessible"}, 404)
                    return
                self._send_json({"status": "forgotten", "id": mid})
            elif path == "/api/conflicts/reconcile":
                auto = body.get("auto", True)
                if not isinstance(auto, bool):
                    self._send_json({"error": "Field 'auto' must be a boolean"}, 400)
                    return
                memory_ids = body.get("memory_ids")
                if memory_ids is not None and not isinstance(memory_ids, list):
                    self._send_json({"error": "'memory_ids' must be a list"}, 400)
                    return
                result = self.mindforge.reconcile_conflicts(
                    memory_ids=memory_ids, auto=auto,
                    actor=self._extract_actor({}),
                    session_id=str(body.get("session_id", "") or ""))
                self._send_json({"status": "ok", **result})
            elif path == "/api/experience":
                task = body.get("task", "")
                if not isinstance(task, str) or not task.strip():
                    self._send_json({"error": "Field 'task' must be a non-empty string"}, 400)
                    return
                content = body.get("content", "")
                result = body.get("result", "")
                outcome = body.get("outcome", "success")
                tags = body.get("tags")
                source_ids = body.get("source_memory_ids")
                if tags is not None and not isinstance(tags, list):
                    self._send_json({"error": "'tags' must be a list"}, 400)
                    return
                if source_ids is not None and not isinstance(source_ids, list):
                    self._send_json({"error": "'source_memory_ids' must be a list"}, 400)
                    return
                try:
                    duration_seconds = float(body.get("duration_seconds", 0.0) or 0.0)
                    if not math.isfinite(duration_seconds):
                        raise ValueError("'duration_seconds' must be a finite number")
                    case = self.mindforge.record_experience(
                        task=task, content=content, result=result, outcome=outcome,
                        duration_seconds=duration_seconds,
                        tags=tags, source_memory_ids=source_ids,
                        agent_id=self._extract_actor({}) or str(body.get("agent_id", "") or ""))
                except (ValueError, TypeError) as ve:
                    self._send_json({"error": str(ve)}, 400)
                    return
                self._send_json(case, 201)
            elif path == "/api/skills/distill":
                mc = _safe_int(body.get("min_cluster_size", 2) or 2, default=2)
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json({"status": "ok",
                                 **self.mindforge.distill_skills(
                                     min_cluster_size=mc, actor=actor,
                                     session_id=session_id)})
            elif path == "/api/graph/extract":
                mid = body.get("memory_id", "")
                if mid is not None and not isinstance(mid, str):
                    self._send_json({"error": "'memory_id' must be a string"}, 400)
                    return
                try:
                    actor = self._extract_actor({})
                    session_id = str(body.get("session_id", "") or "")
                    stats = (self.mindforge.extract_graph(
                        memory_id=mid, actor=actor, session_id=session_id) if mid
                        else self.mindforge.extract_graph(
                            actor=actor, session_id=session_id))
                    self._send_json({"status": "ok", **stats})
                except ValueError as ve:
                    self._send_json({"error": str(ve)}, 400)
                    return
            elif path == "/api/import":
                memories = body.get("memories", [])
                # v5.7.0 P2：批量导入端点额外限流（10 req/60s/IP）
                if not self._check_rate_limit(heavy=True):
                    return
                # v5.4.8 安全修复：导入批次大小限制
                MAX_IMPORT_BATCH = 10000
                # v5.7.0 P2：memories 必须是列表，否则 400 而非 500
                if not isinstance(memories, list):
                    self._send_json({"error": "Field 'memories' must be a list"}, 400)
                    return
                if len(memories) > MAX_IMPORT_BATCH:
                    self._send_json(
                        {"error": f"Too many memories (max {MAX_IMPORT_BATCH})"}, 400
                    )
                    return
                actor = self._extract_actor({})
                imported = 0
                failed = 0
                for mem in memories:
                    # v5.7.3 修复：非 dict 条目计入 failed，不再整批抛 AttributeError->500
                    if not isinstance(mem, dict):
                        failed += 1
                        continue
                    # v5.7.0 P2：逐条参数校验，非法条目计入 failed
                    try:
                        content = mem.get("content", "")
                        if not isinstance(content, str) or not content.strip():
                            failed += 1
                            continue
                        category = _sanitize_category(
                            mem.get("category", "general"), default="general"
                        )
                        tags = _validate_tags(mem.get("tags", []))
                        importance = _validate_importance(mem.get("importance"))
                        starred = _validate_starred(mem.get("starred"))
                        source_agent = _validate_source_agent(
                            mem.get("source_agent", "")
                        )
                    except ValueError:
                        failed += 1
                        continue
                    try:
                        self.mindforge.add(
                            content=content,
                            category=category,
                            tags=tags,
                            importance=importance,
                            starred=starred,
                            source_agent=actor or source_agent,
                            source_session=str(body.get("session_id", "") or ""),
                        )
                        imported += 1
                    except Exception:
                        failed += 1
                self._send_json({"imported": imported, "failed": failed})

            elif path == "/api/import-chat":
                # v6.0.0 功能 1：一键导入 ChatGPT/Claude 对话
                data = body.get("data")
                if not isinstance(data, dict):
                    self._send_json({"error": "Field 'data' must be a JSON object"}, 400)
                    return
                if not self._check_rate_limit(heavy=True):
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.import_chat_history(
                    data, dry_run=bool(body.get("dry_run", False)),
                    actor=actor, session_id=session_id))
            elif path == "/api/skill-pack/import":
                # v6.0.0 功能 3：导入技能包
                pack = body.get("pack")
                if not isinstance(pack, dict):
                    self._send_json({"error": "Field 'pack' must be a JSON object"}, 400)
                    return
                mode = body.get("mode", "merge")
                if mode not in ("merge", "replace"):
                    self._send_json({"error": "mode must be 'merge' or 'replace'"}, 400)
                    return
                v = self.mindforge.skill_pack_validate(pack)
                if not v.get("valid"):
                    self._send_json({"error": "Invalid skill pack",
                                     "details": v.get("errors")}, 400)
                    return
                if mode == "replace" and not self._global_admin_allowed():
                    self._send_json({"error": "Global skill replacement requires a trusted local administrator"}, 403)
                    return
                self._send_json(self.mindforge.skill_pack_import(
                    pack, mode=mode, actor=self._extract_actor({})))
            elif path == "/api/passport/import":
                # v6.0.0 功能 6：导入记忆护照
                pp = body.get("passport")
                if not isinstance(pp, dict):
                    self._send_json({"error": "Field 'passport' must be a JSON object"}, 400)
                    return
                mode = body.get("mode", "merge")
                if mode not in ("merge", "replace"):
                    self._send_json({"error": "mode must be 'merge' or 'replace'"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.passport_import(
                    pp, mode=mode, actor=actor, session_id=session_id))
            elif path == "/api/passport/revoke":
                # v6.0.0 功能 6：撤销记忆护照
                pid = body.get("passport_id", "")
                if not isinstance(pid, str) or not pid:
                    self._send_json({"error": "Missing 'passport_id' field"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.passport_revoke(
                    pid, actor=actor, session_id=session_id))
            elif path == "/api/evolve":
                # v6.0.0 功能 4：记忆演变
                mid = body.get("memory_id", "")
                if not isinstance(mid, str) or not mid:
                    self._send_json({"error": "Missing 'memory_id' field"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.evolve_memory(
                    mid, content=body.get("content"), reason=body.get("reason", ""),
                    actor=actor, session_id=session_id))
            elif path == "/api/learn-outcome":
                # v6.0.0 功能 5：按结果学习
                mid = body.get("memory_id", "")
                if not isinstance(mid, str) or not mid:
                    self._send_json({"error": "Missing 'memory_id' field"}, 400)
                    return
                outcome = body.get("outcome", "success")
                if outcome not in ("success", "partial", "failure"):
                    self._send_json({"error": "outcome must be success/partial/failure"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.learn_from_outcome(
                    mid, outcome=outcome, note=body.get("note", ""),
                    actor=actor, session_id=session_id))
            elif path == "/api/forget/run":
                # v6.0.0 功能 7：有原则遗忘 GC
                # v6.1.2：days（冷却窗口）终于被实现真正使用，这里一并接通
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.forget_run(
                    dry_run=bool(body.get("dry_run", False)),
                    days=_safe_int(body.get("days", 30), default=30,
                                   min_val=0, max_val=3650),
                    actor=actor, session_id=session_id))
            elif path == "/api/follow-ups":
                # v6.0.0 功能 8：登记跟进
                mid = body.get("memory_id", "")
                if not isinstance(mid, str) or not mid:
                    self._send_json({"error": "Missing 'memory_id' field"}, 400)
                    return
                try:
                    due_at = float(body.get("due_at", 0.0) or 0.0)
                    if not math.isfinite(due_at):
                        raise ValueError("non-finite due_at")
                except (ValueError, TypeError):
                    self._send_json({"error": "'due_at' must be a finite number"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.follow_up_create(
                    mid, due_at=due_at,
                    note=body.get("note", ""), actor=actor,
                    session_id=session_id))
            elif path == "/api/follow-ups/resolve":
                # v6.0.0 功能 8：办结跟进
                fid = body.get("follow_up_id", "")
                if not isinstance(fid, str) or not fid:
                    self._send_json({"error": "Missing 'follow_up_id' field"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.follow_up_resolve(
                    fid, actor=actor, session_id=session_id))
            elif path == "/api/follow-ups/nag":
                # v6.1.1 功能 8：主动催办到期跟进并生成回执
                try:
                    interval = float(body.get("interval_hours", 24.0) or 24.0)
                except (ValueError, TypeError):
                    interval = 24.0
                if not math.isfinite(interval):
                    self._send_json({"error": "'interval_hours' must be a finite number"}, 400)
                    return
                max_nags = _safe_int(body.get("max_nags", 3) or 3, default=3)
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.follow_up_nag(
                    interval_hours=interval, max_nags=max_nags,
                    actor=actor, session_id=session_id))

            elif path == "/api/preview/open":
                # v6.0.0 正式版：开启 6G 预览通道（与稳定版并行，互不污染）
                cfg = body.get("config")
                if cfg is not None and not isinstance(cfg, dict):
                    self._send_json({"error": "Field 'config' must be an object"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.memory_preview.open_preview_channel(
                    cfg, actor=actor, session_id=session_id))
            elif path == "/api/preview/close":
                # v6.0.0 正式版：关闭并清理 6G 预览通道
                cid = body.get("channel_id", "")
                if not isinstance(cid, str) or not cid:
                    self._send_json({"error": "Missing 'channel_id' field"}, 400)
                    return
                # v6.1.2：purge 参数接通（默认 true = 删除独立库文件；
                # false 只标记关闭、保留文件供查看）
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(
                    self.mindforge.memory_preview.close_preview_channel(
                        cid, purge=bool(body.get("purge", True)),
                        actor=actor, session_id=session_id))
            elif path == "/api/preview/snapshot":
                # v6.0.0 正式版：把主库记忆快照进预览通道（不修改主库）
                cid = body.get("channel_id", "")
                mid = body.get("memory_id", "")
                if not isinstance(cid, str) or not cid:
                    self._send_json({"error": "Missing 'channel_id' field"}, 400)
                    return
                if not isinstance(mid, str) or not mid:
                    self._send_json({"error": "Missing 'memory_id' field"}, 400)
                    return
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.memory_preview.snapshot_memory(
                    cid, mid, actor=actor, session_id=session_id))
            elif path == "/api/preview/distill":
                # v6.0.0 正式版：6G 上下文蒸馏（分层摘要 + Token 压缩）
                mids = body.get("memory_ids", [])
                if not isinstance(mids, list) or not mids:
                    self._send_json({"error": "Missing 'memory_ids' array field"}, 400)
                    return
                max_tokens = _safe_int(body.get("max_tokens", 2000),
                                        default=2000, max_val=1000000)
                actor = self._extract_actor({})
                session_id = str(body.get("session_id", "") or "")
                self._send_json(self.mindforge.memory_preview.distill_context(
                    mids, max_tokens=max_tokens, actor=actor,
                    session_id=session_id))

            else:
                self._send_json({"error": "Not found"}, 404)

        except Exception as e:
            _log_unhandled_api_error(e)
            self._send_json({"error": "Internal server error"}, 500)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if not self._check_host_and_origin():
            return

        # v5.6.1: 写操作也加限流；v5.7.0 P2：写路径走更严配额
        if not self._check_rate_limit(write=True):
            return

        if self._check_readonly():
            return

        if not self._check_auth():
            return

        if not self._check_csrf_content_type():
            return

        try:
            body = self._read_body()
            # v6.6.3（M2）：同 do_POST——413 已在 _read_body 内回过。
            if body is self._BODY_RESPONSE_SENT:
                return
            if body is None:
                self._send_json({"error": "Invalid JSON body"}, 400)
                return
            # v5.5.8: 校验 JSON body 必须是 dict
            if not isinstance(body, dict):
                self._send_json({"error": "Request body must be a JSON object"}, 400)
                return

            if path.startswith("/api/memories/"):
                mem_id = self._extract_mem_id(path)
                if not mem_id:
                    self._send_json({"error": "Invalid memory ID"}, 400)
                    return
                content = body.get("content")
                if content is not None and not isinstance(content, str):
                    self._send_json({"error": "Field 'content' must be a string"}, 400)
                    return
                # v5.7.0 P2：统一参数校验层
                try:
                    category = _sanitize_category(body.get("category"), default=None)
                    tags = (
                        _validate_tags(body.get("tags"))
                        if body.get("tags") is not None
                        else None
                    )
                    importance = _validate_importance(body.get("importance"))
                    starred = _validate_starred(body.get("starred"))
                    valid_from = (
                        _validate_float_ts(body.get("valid_from"))
                        if "valid_from" in body else None
                    )
                    valid_to = (
                        _validate_float_ts(body.get("valid_to"))
                        if "valid_to" in body else None
                    )
                except ValueError as ve:
                    self._send_json({"error": str(ve)}, 400)
                    return
                success = self.mindforge.update(
                    memory_id=mem_id,
                    content=content,
                    category=category,
                    tags=tags,
                    importance=importance,
                    starred=starred,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    # v5.7.3 安全修复：写路径透传调用者身份，
                    # update 内部 check_access 按来源校验，杜绝持 Key 越权改删
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                if success:
                    self._send_json({"status": "updated", "id": mem_id})
                else:
                    self._send_json({"error": "Update failed or memory not found"}, 404)
            else:
                self._send_json({"error": "Not found"}, 404)

        except Exception as e:
            _log_unhandled_api_error(e)
            self._send_json({"error": "Internal server error"}, 500)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if not self._check_host_and_origin():
            return

        # v5.6.1: 写操作也加限流；v5.7.0 P2：写路径走更严配额
        if not self._check_rate_limit(write=True):
            return

        if self._check_readonly():
            return

        if not self._check_auth():
            return

        if not self._check_csrf_content_type():
            return

        try:
            if path.startswith("/api/memories/"):
                mem_id = self._extract_mem_id(path)
                if not mem_id:
                    self._send_json({"error": "Invalid memory ID"}, 400)
                    return
                success = self.mindforge.delete(
                    mem_id,
                    # v5.7.3 安全修复：删除路径透传调用者身份，按来源校验属主，
                    # 杜绝持 Key 越权删除他人 PRIVATE/STRICT 记忆
                    actor=self._extract_actor(qs),
                    session_id=(qs.get("session", [""])[0] or ""),
                )
                if success:
                    self._send_json({"status": "deleted", "id": mem_id})
                else:
                    self._send_json({"error": "Delete failed or memory not found"}, 404)
            else:
                self._send_json({"error": "Not found"}, 404)

        except Exception as e:
            _log_unhandled_api_error(e)
            self._send_json({"error": "Internal server error"}, 500)

    def log_message(self, format, *args):
        # v5.7.3 隐私加固：访问日志剥离 query string 与路径中的记忆 ID，
        # 避免搜索词/记忆 ID 落盘。
        try:
            safe_args = list(args)
            if len(safe_args) >= 2 and isinstance(safe_args[1], str):
                line = safe_args[1]
                # 拆分请求行，仅保留 method + path（query 丢弃）
                parts = line.split()
                if len(parts) >= 2 and parts[1].startswith("/"):
                    path = urlparse(parts[1]).path or "/"
                else:
                    path = urlparse(line).path or "/"
                # 记忆 ID 这类路径参数统一脱敏为占位符
                path = re.sub(r"/api/memories/[^/?#]+", "/api/memories/{id}", path)
                safe_args[1] = f"{parts[0]} {path}" if parts else path
            logger.info("%s - %s", self.address_string(), format % tuple(safe_args))
        except Exception:
            logger.info("%s - %s", self.address_string(), format % args)


def start_api_server(
    mindforge_instance,
    host="127.0.0.1",
    port=8080,
    ssl_certfile: str = "",
    ssl_keyfile: str = "",
):
    """启动 REST API 服务器

    Args:
        mindforge_instance: MindForge 实例
        host: 绑定地址
        port: 端口
        ssl_certfile: TLS 证书文件路径（启用 HTTPS）
        ssl_keyfile: TLS 私钥文件路径（启用 HTTPS）

    v5.6.1 安全修复：新增 TLS 支持，通过 ssl_certfile / ssl_keyfile 启用 HTTPS，
    避免 Bearer Token 和记忆数据明文传输。
    """
    configure_logging()

    # 每个监听器独立持有数据和 TLS 配置，启动失败也不能改变已有服务。
    class ServerHandler(MindForgeAPIHandler):
        mindforge = mindforge_instance

    # v5.6.1 安全修复：非 localhost 绑定且未设置 API Key 时拒绝启动
    api_key = os.environ.get("MINDFORGE_API_KEY", "")
    is_localhost = host in ("127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1")
    # v5.7.2 安全加固：API Key 强度校验（<16 字符给警告）
    if api_key and len(api_key) < 16:
        logger.warning(
            "MINDFORGE_API_KEY 长度仅 %d 字符，建议至少 16 字符（"
            "建议: python -c 'import secrets; print(secrets.token_urlsafe(32))'",
            len(api_key),
        )
    if not is_localhost and not api_key:
        raise SecurityError(
            "拒绝在非 localhost 地址上启动无认证的 API。"
            "请设置 MINDFORGE_API_KEY 环境变量，或仅绑定到 127.0.0.1。"
        )

    # P0-003: 使用带并发限制的多线程服务器
    server = BoundedThreadingHTTPServer((host, port), ServerHandler)

    # v5.6.1: TLS 支持
    use_https = bool(ssl_certfile)
    # v5.7.2 安全加固：TLS 启用时下发 HSTS；纯 HTTP 本地部署不下发（避免误伤）
    ServerHandler._tls_enabled = use_https
    # HTTPS 反向代理场景：MINDFORGE_TRUST_PROXY=1 显式信任代理后，
    # 请求带 X-Forwarded-Proto: https 时同样下发 HSTS（见 _send_json）。
    ServerHandler._trust_proxy = os.environ.get(
        "MINDFORGE_TRUST_PROXY", "0"
    ).strip().lower() in ("1", "true", "yes", "on")
    ServerHandler._bound_host = host
    if use_https:
        import ssl as _ssl

        if not ssl_keyfile:
            ssl_keyfile = ssl_certfile
        ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = _ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=ssl_certfile, keyfile=ssl_keyfile)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        proto = "https"
    else:
        proto = "http"

    print(f"MindForge REST API serving on {proto}://{host}:{port}")
    print(f"  Max concurrent threads: {BoundedThreadingHTTPServer.max_threads}")
    if use_https:
        print(f"  TLS: enabled (cert: {ssl_certfile})")
    print("  Endpoints: /api/memories, /api/search, /api/stats, /api/health, ...")
    print("  Press Ctrl+C to stop")

    # v6.9.27（O15）：SIGTERM/SIGINT 优雅关闭。signal.signal 仅主线程可用，
    # 非主线程启动（测试守护线程）跳过注册；signal handler 抛 KeyboardInterrupt
    # 中断 serve_forever 的 select（避免 handler 内调 shutdown() 自死锁）。
    import signal as _signal
    prev_handlers = {}
    is_main_thread = threading.current_thread() is threading.main_thread()

    def _stop_handler(signum, frame):  # noqa: ARG001
        raise KeyboardInterrupt()

    if is_main_thread:
        for sig_name in ("SIGTERM", "SIGINT"):
            sig = getattr(_signal, sig_name, None)
            if sig is not None:
                try:
                    prev_handlers[sig] = _signal.signal(sig, _stop_handler)
                except (ValueError, OSError, RuntimeError):
                    pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAPI server stopped.")
    finally:
        server.server_close()
        close_fn = getattr(mindforge_instance, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception as exc:
                logger.warning("MindForge close on shutdown failed: %s", type(exc).__name__)
        for sig, prev in prev_handlers.items():
            try:
                _signal.signal(sig, prev)
            except (ValueError, OSError, RuntimeError):
                pass
