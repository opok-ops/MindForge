"""
MindForge 事件总线与 Webhook 通知
=========================================

提供内存级发布/订阅事件总线，支持：
- 记忆生命周期事件：created / updated / deleted / expired
- 矛盾检测事件：conflict_detected
- 版本回滚事件：version_rolled_back
- 导出事件：export_completed
- Webhook 回调：HTTP POST 到配置的 URL，支持签名验证、重试、超时

配置方式：
  1. 构造参数：MindForge(webhooks=["https://example.com/hook"])
  2. 环境变量：MINDFORGE_WEBHOOK_URLS=https://a.com/hook,https://b.com/hook
  3. 运行时：mf.event_bus.register_webhook(url, events=["memory_created"])

事件 payload 结构：
  {
    "event": "memory_created",
    "timestamp": "2026-08-20T10:00:00Z",
    "source": "mindforge",
    "version": "<当前版本，取自 core/version.py>",
    "data": { ... 事件相关数据 ... }
  }

Webhook 签名（可选）：
  设置 MINDFORGE_WEBHOOK_SECRET 后，每个请求携带 header：
    X-MindForge-Signature: sha256=<hex>
  签名 = HMAC-SHA256(secret, raw_body)
"""

import json
import time
import hmac
import hashlib
import logging
import threading
import contextlib
import socket
import urllib.request
import urllib.error
from typing import Callable, Optional, List, Dict, Any, Set

# v6.9.21（外部安全审计 M-4）：钉住式投递的全局串行锁（见 _pinned_getaddrinfo）
_PINNED_DELIVERY_LOCK = threading.Lock()


@contextlib.contextmanager
def _pinned_getaddrinfo(hostname: str, entries: list):
    """在上下文期间把 hostname 的 getaddrinfo 结果钉到已校验条目上。

    v6.9.21（M-4）：SSRF 校验与实际建连之间存在 DNS rebinding TOCTOU——
    校验阶段解析到公网 IP、连接阶段二次解析到内网 IP 可绕过拦截。此补丁
    让连接层复用校验阶段的同一解析结果，关闭该窗口；其他主机名的查询
    原样委托给真实 getaddrinfo。全局补丁期间用模块级锁串行化，避免并发
    投递的补丁还原竞态（安全不变式不依赖该锁：任何并发场景下返回的都是
    通过校验的 IP 集合）。
    """
    orig = socket.getaddrinfo

    def _pinned(host, port, *args, **kwargs):
        if host == hostname:
            # entries 来自对字面量 IP 的 getaddrinfo（端口为 0）；
            # 以调用方传入的真实端口重建 sockaddr
            return [(family, type_, proto, "",
                     (sa[0], port) + sa[2:])
                    for family, type_, proto, _c, sa in entries]
        return orig(host, port, *args, **kwargs)

    with _PINNED_DELIVERY_LOCK:
        socket.getaddrinfo = _pinned
        try:
            yield
        finally:
            socket.getaddrinfo = orig


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """SSRF 防护（N3）：拒绝一切 3xx 跳转。

    urllib 默认会跟随跳转，攻击者可注册一个公网 URL，再让它 302 到
    169.254.169.254（云元数据）或 127.0.0.1，从而绕过注册阶段的地址校验。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code,
            f"redirect blocked by SSRF guard: {newurl}",
            headers, fp,
        )
from dataclasses import dataclass, field
from datetime import datetime, timezone

# v5.6.8 修复：payload 与 User-Agent 中的版本号此前硬编码为 5.4.9（早已过期，
# 与 core/version.py 真值漂移），改为引用唯一真值。
from mindforge.core.version import __version__ as _MF_VERSION

logger = logging.getLogger(__name__)

# v6.7.6 F18：requests 是可选依赖；降级到 urllib 时只告警一次，避免批量 Webhook
# 投递刷屏，同时消除“功能静默降级”。
_WEBHOOK_REQUESTS_MISSING_WARNED = False

# 标准事件类型常量
EVENT_MEMORY_CREATED = "memory_created"
EVENT_MEMORY_UPDATED = "memory_updated"
EVENT_MEMORY_DELETED = "memory_deleted"
EVENT_MEMORY_EXPIRED = "memory_expired"
EVENT_CONFLICT_DETECTED = "conflict_detected"
EVENT_VERSION_ROLLED_BACK = "version_rolled_back"
EVENT_EXPORT_COMPLETED = "export_completed"
EVENT_IMPORT_COMPLETED = "import_completed"

ALL_EVENTS = frozenset({
    EVENT_MEMORY_CREATED,
    EVENT_MEMORY_UPDATED,
    EVENT_MEMORY_DELETED,
    EVENT_MEMORY_EXPIRED,
    EVENT_CONFLICT_DETECTED,
    EVENT_VERSION_ROLLED_BACK,
    EVENT_EXPORT_COMPLETED,
    EVENT_IMPORT_COMPLETED,
})


@dataclass
class WebhookConfig:
    """单个 Webhook 配置"""
    url: str
    events: Set[str] = field(default_factory=lambda: set(ALL_EVENTS))
    secret: str = ""
    timeout: float = 10.0
    max_retries: int = 3
    retry_delay: float = 2.0
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "events": sorted(self.events),
            "has_secret": bool(self.secret),
            "timeout": self.timeout,
            "max_retries": self.max_retries,
            "enabled": self.enabled,
        }


class EventBus:
    """MindForge 事件总线（v5.4.9 新增）

    支持同步订阅者（Python 回调）和异步 Webhook（HTTP POST）。
    Webhook 投递在后台线程执行，不阻塞主流程。
    """

    def __init__(self):
        self._subscribers: Dict[str, List[Callable]] = {}
        self._webhooks: List[WebhookConfig] = []
        self._lock = threading.Lock()
        self._enabled = True
        self._event_count = 0
        self._delivery_history: List[Dict[str, Any]] = []
        self._max_history = 100

    # ===== 订阅/取消订阅 =====

    @staticmethod
    def _resolve_host_ips(hostname: str) -> List[str]:
        """解析主机名到全部 IP（IPv4 + IPv6）"""
        import socket as _socket
        try:
            infos = _socket.getaddrinfo(hostname, None,
                                        proto=_socket.IPPROTO_TCP)
        except (_socket.gaierror, OSError, UnicodeError):
            return []
        ips: List[str] = []
        for info in infos:
            addr = info[4][0] if len(info) > 4 else ""
            if addr and addr not in ips:
                ips.append(addr)
        return ips

    @staticmethod
    def _is_blocked_ip(ip_str: str) -> bool:
        """判断 IP 是否落在受限网段（无法解析按不安全处理，fail-closed）"""
        import ipaddress
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return True
        # IPv6-mapped（::ffff:127.0.0.1）先还原成 IPv4 再判断
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        return bool(not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_multicast or ip.is_unspecified or ip.is_reserved)

    @classmethod
    def _validate_no_ssrf(cls, url: str) -> None:
        """SSRF 防护：拒绝指向内网/回环/链路本地的 Webhook URL

        阻止探测云元数据服务（169.254.169.254）、本地服务等。

        N3 修复：原实现只校验「字面量 IP」，遇到域名直接 return，且注释承诺的
        「投递前再做 DNS 解析检查」在投递路径中并不存在。以下绕过因此全部成立：
          - http://internal.corp/            内网域名
          - http://127.1/                    非规范 IPv4 写法
          - http://2130706433/               十进制 IPv4
          - http://0x7f000001/               十六进制 IPv4
          - http://169.254.169.254.nip.io/   域名解析到内网
          - 公网 URL 302 → 169.254.169.254（urlopen/requests 默认跟随跳转）
        现在统一为：规范化 IP 写法 + DNS 全量解析 + 任一结果受限即拒绝。
        """
        from urllib.parse import urlparse
        import ipaddress

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Webhook URL 仅支持 http/https: {parsed.scheme!r}")

        hostname = (parsed.hostname or "").strip()
        if not hostname:
            raise ValueError("Webhook URL 缺少主机名")

        # 常见内网主机名直接拒绝
        if hostname.lower() in ("localhost", "loopback", "metadata",
                                "metadata.google.internal"):
            raise ValueError(f"Webhook URL 禁止指向本地/内网主机: {hostname}")

        # 先按字面量 IP 判断（并兼容 127.1 / 0x7f000001 等非规范写法）
        literal = None
        try:
            literal = ipaddress.ip_address(hostname)
        except ValueError:
            import socket as _socket
            try:
                literal = ipaddress.ip_address(_socket.inet_aton(hostname))
            except (OSError, ValueError, UnicodeError):
                literal = None
        if literal is not None:
            if cls._is_blocked_ip(str(literal)):
                raise ValueError(f"Webhook URL 禁止指向内网 IP: {hostname}")
            return

        # 域名：必须成功解析，且所有解析结果都不得落在受限网段
        ips = cls._resolve_host_ips(hostname)
        if not ips:
            raise ValueError(f"Webhook URL 主机名无法解析: {hostname}")
        for ip_str in ips:
            if cls._is_blocked_ip(ip_str):
                raise ValueError(
                    f"Webhook URL 解析到受限地址 {ip_str}（host={hostname}）"
                )

    @classmethod
    def _validated_addrinfo(cls, hostname: str) -> list:
        """v6.9.21（M-4）：解析域名、校验全部 IP，返回可复用的 addrinfo 条目。

        与 _validate_no_ssrf 的域名分支同一拦截标准；解析结果固化为
        getaddrinfo 条目，供 _ssrf_pinned_delivery 在投递期间钉住。
        """
        ips = cls._resolve_host_ips(hostname)
        if not ips:
            raise ValueError(f"Webhook URL 主机名无法解析: {hostname}")
        for ip_str in ips:
            if cls._is_blocked_ip(ip_str):
                raise ValueError(
                    f"Webhook URL 解析到受限地址 {ip_str}（host={hostname}）"
                )
        entries = []
        for ip in ips:
            # 字面量 IP 的 getaddrinfo 不发起 DNS 查询
            entries.extend(socket.getaddrinfo(ip, None))
        return entries

    @classmethod
    def _ssrf_pinned_delivery(cls, url: str):
        """v6.9.21（M-4）：返回投递用的上下文管理器（防 DNS rebinding TOCTOU）。

        域名 URL：解析并校验后，在上下文期间让 socket.getaddrinfo 对该主机名
        只返回已校验 IP——连接层复用同一解析结果。字面量 IP URL（含
        127.1 / 0x7f000001 等非规范写法）不经过 DNS，无 rebinding 面，
        返回空上下文。残余约束：Webhook 仅应配置可信地址（文档已注明）。
        """
        from urllib.parse import urlparse
        import ipaddress
        hostname = (urlparse(url).hostname or "")
        if not hostname:
            return contextlib.nullcontext()
        literal = None
        try:
            literal = ipaddress.ip_address(hostname)
        except ValueError:
            try:
                literal = ipaddress.ip_address(socket.inet_aton(hostname))
            except (OSError, ValueError, UnicodeError):
                literal = None
        if literal is not None:
            return contextlib.nullcontext()
        entries = cls._validated_addrinfo(hostname)
        return _pinned_getaddrinfo(hostname, entries)

    def subscribe(self, event: str, callback: Callable[[Dict[str, Any]], None]) -> None:
        """订阅指定事件

        Args:
            event: 事件类型（使用 EVENT_* 常量），或 "*" 订阅所有事件
            callback: 回调函数，接收 event payload dict
        """
        with self._lock:
            if event not in self._subscribers:
                self._subscribers[event] = []
            self._subscribers[event].append(callback)

    def unsubscribe(self, event: str, callback: Callable) -> bool:
        """取消订阅"""
        with self._lock:
            if event in self._subscribers:
                try:
                    self._subscribers[event].remove(callback)
                    return True
                except ValueError:
                    pass
        return False

    # ===== Webhook 管理 =====

    def register_webhook(self, url: str,
                         events: Optional[List[str]] = None,
                         secret: str = "",
                         timeout: float = 10.0,
                         max_retries: int = 3) -> WebhookConfig:
        """注册 Webhook 回调

        Args:
            url: 回调 URL
            events: 监听的事件类型列表，None 表示所有事件
            secret: 用于签名的密钥（可选）
            timeout: 请求超时秒数
            max_retries: 最大重试次数

        Returns:
            WebhookConfig 实例

        Raises:
            ValueError: URL 为空或格式无效
        """
        if not url or not isinstance(url, str):
            raise ValueError("Webhook URL 不能为空")
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Webhook URL 必须以 http:// 或 https:// 开头: {url!r}")

        # P1 安全修复：SSRF 防护 — 拒绝内网/回环/链路本地地址
        self._validate_no_ssrf(url)

        config = WebhookConfig(
            url=url,
            events=set(events) if events else set(ALL_EVENTS),
            secret=secret,
            timeout=timeout,
            max_retries=max_retries,
        )
        with self._lock:
            # 避免重复 URL
            self._webhooks = [w for w in self._webhooks if w.url != url]
            self._webhooks.append(config)
        logger.info("Webhook 已注册: %s (events=%s)", url, sorted(config.events))
        return config

    def unregister_webhook(self, url: str) -> bool:
        """注销 Webhook"""
        with self._lock:
            before = len(self._webhooks)
            self._webhooks = [w for w in self._webhooks if w.url != url]
            return len(self._webhooks) < before

    def list_webhooks(self) -> List[Dict[str, Any]]:
        """列出所有 Webhook 配置"""
        with self._lock:
            return [w.to_dict() for w in self._webhooks]

    # ===== 发布事件 =====

    def publish(self, event: str, data: Optional[Dict[str, Any]] = None,
                sync: bool = False) -> Dict[str, Any]:
        """发布事件

        Args:
            event: 事件类型
            data: 事件数据
            sync: True=同步投递（等待所有 webhook 完成），False=异步（默认）

        Returns:
            {"event": ..., "timestamp": ..., "subscribers_notified": int, "webhooks_dispatched": int}
        """
        if not self._enabled:
            return {"event": event, "skipped": True, "reason": "event_bus_disabled"}

        payload = {
            "event": event,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": "mindforge",
            "version": _MF_VERSION,
            "data": data or {},
        }

        # 同步订阅者
        notified = 0
        with self._lock:
            callbacks = list(self._subscribers.get(event, []))
            callbacks.extend(self._subscribers.get("*", []))
            webhooks = [w for w in self._webhooks
                        if w.enabled and event in w.events]

        for cb in callbacks:
            try:
                cb(payload)
                notified += 1
            except Exception as e:
                logger.warning("事件订阅者回调失败 [%s]: %s", event, e)

        # Webhook 投递
        dispatched = len(webhooks)
        if webhooks:
            if sync:
                for wh in webhooks:
                    self._deliver_webhook(wh, payload)
            else:
                t = threading.Thread(
                    target=self._deliver_webhooks_async,
                    args=(webhooks, payload),
                    daemon=True,
                )
                t.start()

        self._event_count += 1
        result = {
            "event": event,
            "timestamp": payload["timestamp"],
            "subscribers_notified": notified,
            "webhooks_dispatched": dispatched,
        }
        return result

    def _deliver_webhooks_async(self, webhooks: List[WebhookConfig],
                                payload: Dict[str, Any]) -> None:
        """后台线程投递多个 Webhook"""
        for wh in webhooks:
            self._deliver_webhook(wh, payload)

    def _deliver_webhook(self, config: WebhookConfig,
                         payload: Dict[str, Any]) -> bool:
        """投递单个 Webhook（带重试）

        P1 修复：签名与发送体必须一致 — 统一序列化一次 body，
        签名计算用同一个字节串，发送用 data=body 而非 json=payload。
        P3-2 修复：尊重 config.timeout，4xx 不重试。
        """
        # 统一序列化：签名和发送共用同一个 body 字节串
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"MindForge/{_MF_VERSION}",
            "X-MindForge-Event": payload["event"],
        }
        if config.secret:
            sig = hmac.new(
                config.secret.encode("utf-8"),
                body,
                hashlib.sha256
            ).hexdigest()
            headers["X-MindForge-Signature"] = f"sha256={sig}"

        # P3-2: 尊重用户配置的 timeout，requests 需要 (connect, read) 元组
        # v5.5.7 fix: connect 超时也受 config.timeout 控制（之前硬编码 3s）
        if isinstance(config.timeout, (tuple, list)):
            timeout = tuple(config.timeout)
        else:
            timeout = (config.timeout, config.timeout)

        last_error = ""
        actual_attempts = 0
        for attempt in range(config.max_retries + 1):
            actual_attempts = attempt + 1
            try:
                # N3 修复：投递前重新做一次 SSRF 校验（防 DNS rebinding：注册时
                # 解析到公网、投递时解析到内网），并禁止跟随 3xx 跳转
                # （否则公网 URL 可 302 到 169.254.169.254）。
                self._validate_no_ssrf(config.url)
                import requests
                # v6.9.21（M-4）：投递期间把域名解析钉在已校验 IP 上
                with self._ssrf_pinned_delivery(config.url):
                    response = requests.post(
                        config.url,
                        data=body,
                        headers=headers,
                        timeout=timeout,
                        allow_redirects=False,
                    )
                status = response.status_code
                success = 200 <= status < 300
                self._record_delivery(config.url, payload["event"],
                                      status, success, attempt)
                if success:
                    logger.debug("Webhook 投递成功 [%s] -> %s (status=%d)",
                                 payload["event"], config.url, status)
                    return True
                last_error = f"HTTP {status}"
                # P3-2: 4xx 客户端错误不重试
                if 400 <= status < 500:
                    break
            except ImportError:
                global _WEBHOOK_REQUESTS_MISSING_WARNED
                if not _WEBHOOK_REQUESTS_MISSING_WARNED:
                    logger.warning(
                        "requests 未安装，Webhook 降级到 urllib；建议安装 "
                        "mindforge-memory[webhook] 以使用 requests 后端")
                    _WEBHOOK_REQUESTS_MISSING_WARNED = True
                # requests 库不可用时降级到 urllib（重试/退避与 requests 路径一致：4xx 不重试）
                last_error = self._deliver_webhook_urllib(config, body, headers)
                if last_error is True:
                    return True
                break
            except Exception as e:
                last_error = str(e)
                self._record_delivery(config.url, payload["event"],
                                      0, False, attempt)

            if attempt < config.max_retries:
                time.sleep(config.retry_delay * (attempt + 1))

        # v5.5.7 fix: 日志写实际尝试次数（4xx break 时只请求了 1 次）
        logger.warning("Webhook 投递失败 [%s] -> %s: %s (after %d attempts)",
                       payload["event"], config.url, last_error,
                       actual_attempts)
        return False

    def _deliver_webhook_urllib(self, config: WebhookConfig,
                                body: bytes,
                                headers: Dict[str, str]) -> str:
        """使用 urllib 的降级方案（requests 不可用时）

        v5.6.9：补齐与 requests 路径一致的重试与指数退避（原先仅单次尝试、无退避）。
        P1 修复：body 已在调用方序列化好，签名也基于同一字节串，不再重复序列化。
        """
        # urllib 的 timeout 仅接受标量，遇 (connect, read) 元组时取连接超时部分
        timeout = config.timeout
        if isinstance(timeout, (tuple, list)):
            timeout = timeout[0] if timeout else 10.0
        last_error = ""
        for attempt in range(config.max_retries + 1):
            try:
                # N3 修复：与 requests 路径一致 —— 投递前复检 + 禁止跟随跳转
                self._validate_no_ssrf(config.url)
                req = urllib.request.Request(
                    config.url, data=body, headers=headers, method="POST")
                opener = urllib.request.build_opener(_NoRedirectHandler)
                # v6.9.21（M-4）：投递期间把域名解析钉在已校验 IP 上
                with self._ssrf_pinned_delivery(config.url):
                    with opener.open(req, timeout=timeout) as resp:
                        status = resp.getcode()
                        success = 200 <= status < 300
                        self._record_delivery(config.url, headers.get("X-MindForge-Event", "unknown"),
                                              status, success, attempt)
                        if success:
                            logger.debug("Webhook 投递成功 -> %s (status=%d)",
                                         config.url, status)
                            return True
                        last_error = f"HTTP {status}"
                        if 400 <= status < 500:
                            break
            except urllib.error.HTTPError as e:
                self._record_delivery(config.url, headers.get("X-MindForge-Event", "unknown"),
                                      e.code, False, attempt)
                last_error = f"HTTP {e.code}"
                # 与 requests 路径一致：4xx 客户端错误不重试，5xx/网络异常才按策略重试
                if 400 <= e.code < 500:
                    break
            except Exception as e:
                self._record_delivery(config.url, headers.get("X-MindForge-Event", "unknown"),
                                      0, False, attempt)
                last_error = str(e)
            # v5.6.9：与 requests 路径一致的指数退避
            if attempt < config.max_retries:
                time.sleep(config.retry_delay * (attempt + 1))
        return last_error

    def _record_delivery(self, url: str, event: str,
                         status: int, success: bool, attempt: int) -> None:
        """记录投递历史（用于调试和监控）"""
        record = {
            "url": url,
            "event": event,
            "status": status,
            "success": success,
            "attempt": attempt,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        with self._lock:
            self._delivery_history.append(record)
            if len(self._delivery_history) > self._max_history:
                self._delivery_history = self._delivery_history[-self._max_history:]

    # ===== 状态查询 =====

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    @property
    def event_count(self) -> int:
        return self._event_count

    def delivery_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        """获取最近的投递记录"""
        with self._lock:
            return list(self._delivery_history[-limit:])

    def stats(self) -> Dict[str, Any]:
        """事件总线统计"""
        with self._lock:
            subscriber_count = sum(len(v) for v in self._subscribers.values())
            return {
                "enabled": self._enabled,
                "total_events_published": self._event_count,
                "subscribers": subscriber_count,
                "webhooks": len(self._webhooks),
                "delivery_history_size": len(self._delivery_history),
            }


def create_event_bus_from_config(config: Optional[Dict[str, Any]] = None) -> EventBus:
    """从配置字典创建事件总线（v5.4.9）

    支持的配置键：
      webhooks: [{"url": ..., "events": [...], "secret": ...}]
      webhook_urls: ["https://..."]  （简写）
      webhook_secret: "..."
      enabled: true/false
    """
    import os
    bus = EventBus()

    # 从环境变量加载
    env_urls = os.environ.get("MINDFORGE_WEBHOOK_URLS", "")
    env_secret = os.environ.get("MINDFORGE_WEBHOOK_SECRET", "")
    if env_urls:
        for url in [u.strip() for u in env_urls.split(",") if u.strip()]:
            bus.register_webhook(url, secret=env_secret)

    # 从配置字典加载
    if config:
        if config.get("enabled") is False:
            bus.enabled = False
        for wh in config.get("webhooks", []) or []:
            if isinstance(wh, str):
                bus.register_webhook(wh, secret=config.get("webhook_secret", ""))
            elif isinstance(wh, dict):
                bus.register_webhook(
                    url=wh.get("url", ""),
                    events=wh.get("events"),
                    secret=wh.get("secret", config.get("webhook_secret", "")),
                    timeout=wh.get("timeout", 10.0),
                    max_retries=wh.get("max_retries", 3),
                )
        for url in config.get("webhook_urls", []) or []:
            bus.register_webhook(url, secret=config.get("webhook_secret", ""))

    return bus
