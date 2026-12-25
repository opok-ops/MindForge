"""
MindForge 存储引擎
支持四层记忆架构：感官记忆 → 短期记忆 → 长期记忆 → 永久记忆
"""

import sqlite3
import json
import math
import uuid
import os
import re  # v6.7.6 F-fix-1：迁移脚本 ADD COLUMN 幂等探测
import time
import logging
import threading
import tempfile
import hashlib
import hmac
import base64  # v6.7.6 F5：派生数据 v2 blob 的 float32 base64 封装
from pathlib import Path
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any, Tuple
from datetime import datetime, timezone

# v5.5.5: psutil 为可选依赖，不可用时降级到 ctypes / 手工检测
try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    psutil = None
    _HAS_PSUTIL = False

logger = logging.getLogger(__name__)
# v5.7.1：向量维度不匹配只警告一次
_vector_dim_mismatch_warned = False

from .types import (
    PrivacyLevel, Importance, MemoryType, MemoryLayer,
    DramaGenre, DramaStatus, DramaSeries, DramaScene,
    DramaCharacter, DramaLine, coerce_memory_id,
)
from .encryption import EncryptionEngine, EncryptedBlob, SecurityError

# v5.5.8 修复：export_agent_memories() 曾引用未定义的 __version__（NameError）
# v5.6.2 收敛：版本号唯一真值迁移到 core/version.py，此处不再保留硬编码兜底
from .version import __version__


# v5.5.7: 检测数据库路径是否位于网络文件系统
# SQLite 官方不支持网络 FS 上的 WAL 模式，可能导致 SIGBUS 崩溃
def _is_network_fs(path: Path) -> bool:
    """检测给定路径是否位于网络文件系统"""
    try:
        resolved = path.resolve()
        path_str = str(resolved)

        if os.name == 'nt':
            # Windows: 检测 UNC 路径和网络驱动器
            if path_str.startswith('\\\\') or path_str.startswith('//'):
                return True
            import ctypes
            drive = resolved.drive or (path_str[:2] if len(path_str) >= 2 else '')
            if drive:
                drive_root = drive + '\\'
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive_root)
                # DRIVE_REMOTE = 4
                return drive_type == 4
        else:
            # Unix: 检查 /proc/mounts 中的文件系统类型
            import subprocess
            result = subprocess.run(
                ['stat', '-f', '-c', '%T', path_str],
                capture_output=True, text=True, timeout=2
            )
            fs_type = result.stdout.strip().lower()
            network_types = {'nfs', 'nfs4', 'cifs', 'smb', 'smb2', 'smb3',
                             'fuse.sshfs', 'fuse.gvfs-fuse-daemon', '9p',
                             'fuseblk'}
            # v5.5.7 fix: any FUSE mount is unreliable for SQLite WAL
            # (Coze Drive etc. report 'fuseblk' or 'fuse.<type>')
            if fs_type in network_types or fs_type.startswith('fuse.'):
                return True
    except Exception:
        pass
    return False


# ===== 路径安全校验（v5.2.9 新增：存储层统一防护）=====

# v5.3.5 安全加固：检测 Windows 短文件名（8.3）绕过尝试
def _is_dangerous_component(comp: str) -> bool:
    """v6.5.8：结构性危险组件（.. / 分隔符 / NUL / Windows 冒号）

    必须在**原始未 resolve** 的路径上检查——resolve 会把 `..` 归一化
    掉，归一化后的组件列表里遍历痕迹消失（v6.5.7 曾因此引入回归，
    test_path_traversal_rejected 抓住）。
    """
    if not comp or len(comp) == 0:
        return False
    # v5.4.5 修复 #11：豁免 Unix 根路径 '/'
    if comp == '/':
        return False
    # v5.3.7 修复（v6.5.8 回归补）：豁免 Windows 盘符根（C:\ / C:）——
    # 冒号在危险列表里，但盘符根是每个 Windows 绝对路径的第一个
    # 组件，不豁免则全部导出功能炸（CI Windows 首跑抓到）
    import re as _re
    if len(comp) <= 3 and _re.match(r'^[A-Za-z]:\\?$', comp):
        return False
    import sys as _sys
    _dangerous = ('..', '/', '\\', '\x00', ':') if _sys.platform == 'win32' else ('..', '/', '\\', '\x00')
    if any(s in comp for s in _dangerous):
        return True
    return False


def _is_suspicious_windows_path(comp: str) -> bool:
    """检测 Windows 短文件名绕过模式（如 PROGRA~1、FILE~1.TXT）

    v6.5.8：只负责短名模式匹配。调用方应在 **resolve(strict=False)
    之后** 的组件上调用——Windows API 会展开**已存在**的短名
    （RUNNER~1 → runneradmin，文件系统现实非攻击），展开后组件不再
    匹配短名模式即放行；**不存在**的短名 resolve 保留原样 → 匹配 →
    拒绝（攻击性短名）。Linux 上 resolve 不展开 8.3（无此概念），
    恶意短名照拒。
    """
    if not comp or len(comp) == 0:
        return False
    if comp == '/':
        return False
    import re as _re
    # v5.3.7 修复：豁免 Windows 盘符根（如 C:\、D:），之前误报导致所有导出功能失效
    if len(comp) <= 3 and _re.match(r'^[A-Za-z]:\\?$', comp):
        return False
    # 匹配 短名模式：基础名 + ~N + 可选扩展名
    if _re.match(r'^[^~]{1,6}~\d(\..{1,3})?$', comp, _re.IGNORECASE):
        return True
    return False


def _safe_path(path_str, must_exist=False, allow_symlinks=False,
               max_size=None, allowed_exts=None, max_len=4096):
    """校验文件路径安全性，防止路径遍历攻击"""
    if not path_str or not isinstance(path_str, str):
        raise ValueError("路径不能为空")
    if len(path_str) > max_len:
        raise ValueError(f"路径过长（上限 {max_len} 字符）")
    # v5.3.5 安全：过滤 Unicode 双向和控制字符
    import unicodedata
    for ch in path_str:
        cat = unicodedata.category(ch)
        # 过滤双向控制字符（RLO/LRO 等）和 NUL，防止显示欺骗
        if cat in ('Cf', 'Cc') and ch not in '\n\r\t':
            raise ValueError("路径中包含非法控制字符")
    # v5.3.5 安全：逐组件检测路径遍历/危险字符（原始路径，resolve 前）
    target = Path(path_str)
    if not target.is_absolute():
        target = Path.cwd() / target
    for comp in target.parts:
        if comp and _is_dangerous_component(comp):
            raise ValueError(f"路径组件不安全: {comp}")
    # v6.5.7/v6.5.8：短名检测在 resolve 之后——Windows API 展开
    # 已存在前缀的 8.3 短名（C:\Users\RUNNER~1 是 runner 目录的
    # 文件系统现实，展开后不再匹配短名模式）；不存在的短名
    # （攻击性）resolve 后原样保留 → 仍匹配 → 拒绝。
    try:
        check_target = target.resolve(strict=False)
    except (OSError, RuntimeError):
        check_target = target
    for comp in check_target.parts:
        if comp and _is_suspicious_windows_path(comp):
            raise ValueError(f"路径组件不安全: {comp}")

    try:
        resolved = target.resolve()
    except (OSError, RuntimeError) as e:
        raise ValueError(f"路径解析失败: {e}") from e

    if not allow_symlinks:
        import os as _os
        check_path = target
        while check_path != check_path.parent:
            try:
                if _os.path.islink(str(check_path)):
                    raise ValueError(f"不允许操作符号链接: {check_path}")
            except OSError:
                pass
            check_path = check_path.parent

    if allowed_exts is not None:
        ext = resolved.suffix.lower()
        if ext not in allowed_exts:
            raise ValueError(
                f"不支持的文件类型: {ext}（允许: {', '.join(sorted(allowed_exts))}）"
            )

    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"文件不存在: {resolved}")

    if max_size is not None and resolved.exists() and resolved.is_file():
        size = resolved.stat().st_size
        if size > max_size:
            raise ValueError(f"文件过大: {size} 字节（上限 {max_size}）")

    return resolved


# v5.3.5 安全加固：JSON 反序列化深度限制，防止深度攻击
_SENTINEL_UNSET = object()


def _safe_json_loads(data: str, max_depth: int = 32, max_size: int = 10_000_000,
                     default=_SENTINEL_UNSET):
    """安全加载 JSON，限制嵌套深度和总大小

    P2 #22 修复：新增 ``default`` 参数，与 ``StorageEngine._safe_json_loads``
    的行为对齐，消除两个同名实现语义不一致的问题。
    - 不传 ``default``：异常时抛 ``ValueError``（保持原有 fail-fast 语义，向后兼容）
    - 传 ``default``：异常时返回 default，不中断调用方
    """
    def _fail(msg: str):
        if default is _SENTINEL_UNSET:
            raise ValueError(msg)
        return default

    if not isinstance(data, str):
        return _fail("JSON 数据类型错误")
    if len(data) > max_size:
        return _fail(f"JSON 数据过大（{len(data)} > {max_size} 字节）")


    def _check_depth(s: str) -> int:
        """用括号匹配粗检查深度（在 json.loads 之前快速失败）"""
        cur = 0
        mx = 0
        in_str = False
        esc = False
        for ch in s:
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in ('{', '['):
                cur += 1
                if cur > mx:
                    mx = cur
                    if mx > max_depth:
                        return mx
            elif ch in ('}', ']'):
                cur = max(0, cur - 1)
        return mx

    if _check_depth(data) > max_depth:
        return _fail(f"JSON 嵌套过深（上限 {max_depth} 层）")
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        return _fail("JSON 解析失败")


# v5.3.5 安全加固：限制 SQL 查询返回行数，防止大数据量 DoS
def _limited_fetch(cursor, limit: int = 10000):
    """带行数上限的 fetch 辅助函数，防止数据量过大"""
    rows = cursor.fetchmany(limit + 1)
    if len(rows) > limit:
        raise ValueError(f"查询结果超过行数上限 {limit}")
    return rows


# v5.3.7 安全加固：Unicode 控制字符过滤，防止双向字符（RLO/LRO）显示欺骗
def _filter_unicode_ctrl(s: str) -> str:
    """过滤 Unicode Cf/Cc 类控制字符（保留 \\n\\r\\t），防止路径/ID 显示欺骗"""
    if not isinstance(s, str) or not s:
        return s
    import unicodedata
    return ''.join(
        ch for ch in s
        if unicodedata.category(ch) not in ('Cf', 'Cc') or ch in '\n\r\t'
    )


# v5.6.2 P1 修复：统一内容长度上限为 1MB（与 mindforge.py add() 一致）。
# 此前 storage 限 50K 但 MindForge.add() 限 1MB，不一致导致
# 超长内容在 MindForge 层通过但 storage 层拒绝（或静默截断）。
MAX_CONTENT_LEN = 1_000_000  # 1MB 字符上限


def _validate_content_len(content: Optional[str]) -> None:
    """v5.4.1 安全加固：统一内容长度校验，超限直接拒绝（不做静默截断）"""
    if content and isinstance(content, str) and len(content) > MAX_CONTENT_LEN:
        raise ValueError(f"content exceeds {MAX_CONTENT_LEN} chars (got {len(content)})")


# v5.5.7 安全加固：写操作事务回滚装饰器
# 异常时自动 rollback 线程级连接，防止脏事务影响同线程后续操作
import functools as _functools

def _with_rollback(method):
    """写方法事务保护装饰器：异常时自动 rollback 线程级连接后重新抛出。

    适用于所有调用 conn.commit() 的写方法。SQLite 默认隔离级别下，
    DML 异常会留下未完成事务在线程级连接上，导致同线程后续操作失败。
    """
    @_functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            conn = getattr(self._conn_local, 'conn', None)
            if conn is not None:
                try:
                    conn.rollback()
                except Exception as _rb_err:
                    logger.warning("数据库回滚失败: %s", _rb_err)
            raise
    return wrapper


def _with_write_gate(method):
    """v6.6.2：加密写路径写闸装饰器（C3/P1 rekey 写冻结）。

    rekey_memories 全程持 _write_gate 重加密全库并完成引擎切换；
    加密写路径（add_memory/update_memory/batch_add）经此装饰器在
    闸门上串行——rekey 期间到达的写入被冻结到重加密 commit 且
    storage.encryption 切换完成后才执行，不会用旧引擎加密落库
    （旧密文行在切钥后不可解，属不可恢复数据丢失）。RLock 可重入，
    同线程嵌套调用（如 compressor 经 add_memory 落摘要）无死锁。
    """
    @_functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._write_gate:
            return method(self, *args, **kwargs)
    return wrapper


# v5.3.3 安全加固：LIKE 通配符转义，防止 % 和 _ 被解释为 SQL LIKE 通配符
def _escape_like(value: str) -> str:
    """转义 LIKE 模式中的通配符 % 和 _，防止通配符注入"""
    if not isinstance(value, str):
        return ""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# v5.3.3 安全加固 + v5.4.7 M-5 修复 + v5.6.1 修复：增强 HTML/XSS 消毒
# v5.6.1: 匹配未闭合的标签（如 <img onerror=alert(1) 无 >），防止绕过
_XSS_RE = __import__("re").compile(
    r'<[a-zA-Z!/?][^>\s]*[^>]*>?|javascript:|vbscript:|data:text/html|on(?:error|load|click|mouseover|focus|blur|submit|change|input|keydown|keyup|keypress|dblclick|mousedown|mouseup|mousemove|mouseout|mouseenter|mouseleave|contextmenu|wheel|drag|drop|copy|cut|paste|abort|canplay|ended|pause|play|playing|progress|ratechange|seeked|seeking|stalled|suspend|timeupdate|volumechange|waiting|animationstart|animationend|animationiteration|transitionend|toggle|resize|scroll|storage|message|online|offline|popstate|hashchange|beforeunload|pagehide|pageshow|unload)\s*=|<script|</script|<iframe|</iframe|<object|<embed|<svg|<math|<form|<input|<button|<textarea|<select|<option|<applet|<meta|<link|<base',
    __import__("re").IGNORECASE
)

def _sanitize_html(value: str, max_len: int = MAX_CONTENT_LEN) -> str:
    """清洗 HTML 内容，防止存储型 XSS

    移除 HTML 标签和危险的事件处理器属性。
    v5.4.7 M-5 修复：扩展事件处理器列表，增加更多危险标签和协议。
    """
    if not isinstance(value, str):
        return ""
    if len(value) > max_len:
        value = value[:max_len]
    # 移除 HTML 标签和危险内容
    cleaned = _XSS_RE.sub("", value)
    return cleaned


# v5.3.3 安全加固：敏感操作频率限制器
class _RateLimiter:
    """简单的内存频率限制器，防止暴力攻击

    v5.6.2 P0 修复：加 threading.Lock()，多线程并发下防止
    RuntimeError: dictionary changed size during iteration。
    """

    def __init__(self):
        self._windows: Dict[str, List[float]] = {}
        # v5.3.5 安全：记录最后清理时间，防止内存泄漏
        self._last_purge: float = time.monotonic()  # v5.6.5 P3 #23：进程内间隔计时
        self._purge_interval: int = 3600  # 每小时清理一次
        import threading as _threading
        self._lock = _threading.Lock()

    def check(self, key: str, max_calls: int = 10, window_seconds: int = 60) -> bool:
        """检查是否超过频率限制

        Args:
            key: 限制键（如 agent_id + operation）
            max_calls: 窗口内最大调用次数
            window_seconds: 时间窗口（秒）

        Returns:
            True=允许，False=超限
        """
        # v5.6.5 P3 #23：限流仅做进程内间隔比较，用 monotonic 不受时钟回拨影响
        now = time.monotonic()
        with self._lock:
            # v5.3.5 安全：定期清理全部过期条目，防止内存泄漏
            self._maybe_purge(now)

            if key not in self._windows:
                self._windows[key] = []

            # 清理过期记录
            self._windows[key] = [t for t in self._windows[key] if now - t < window_seconds]

            if len(self._windows[key]) >= max_calls:
                return False

            self._windows[key].append(now)
            return True

    def _maybe_purge(self, now: float):
        """定期清理全表过期条目（调用方须持锁）"""
        if now - self._last_purge < self._purge_interval:
            return
        self._last_purge = now
        max_age = max(self._purge_interval * 2, 86400)
        dead_keys = [k for k, ts in self._windows.items()
                     if not ts or now - ts[-1] > max_age]
        for k in dead_keys:
            del self._windows[k]


_rate_limiter = _RateLimiter()


@dataclass
class MemoryEntry:
    """记忆条目"""
    id: str
    content: str = ""
    category: str = "general"
    tags: List[str] = field(default_factory=list)
    privacy: PrivacyLevel = PrivacyLevel.INTERNAL
    importance: Importance = Importance.MEDIUM
    memory_type: MemoryType = MemoryType.TEXT
    layer: MemoryLayer = MemoryLayer.SHORT_TERM
    source_session: str = ""
    source_agent: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    last_accessed_at: float = 0.0
    access_count: int = 0
    consolidation_count: int = 0
    forgetting_score: float = 0.0
    strength: float = 1.0
    starred: bool = False
    pinned: bool = False
    expires_at: float = 0.0  # v5.5.2: TTL expiration timestamp (0 = never expires)
    valid_from: float = 0.0  # v5.7.6: bi-temporal 事实有效起始时间（0 = 无边界）
    valid_to: float = 0.0    # v5.7.6: bi-temporal 事实有效截止时间（0 = 无边界，仍有效）
    metadata: Dict[str, Any] = field(default_factory=dict)
    encrypted: bool = False
    ciphertext: Optional[bytes] = None
    nonce: Optional[bytes] = None
    salt: Optional[bytes] = None

    @property
    def preview(self) -> str:
        if self.encrypted and not self.content:
            return "[已加密]"
        return self.content[:100]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "category": self.category,
            "tags": self.tags,
            "privacy": self.privacy.value,
            "importance": self.importance.value,
            "memory_type": self.memory_type.value,
            "layer": self.layer.value,
            "source_session": self.source_session,
            "source_agent": self.source_agent,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_accessed_at": self.last_accessed_at,
            "access_count": self.access_count,
            "consolidation_count": self.consolidation_count,
            "forgetting_score": self.forgetting_score,
            "strength": self.strength,
            "starred": self.starred,
            "pinned": self.pinned,
            "expires_at": self.expires_at,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "metadata": self.metadata,
        }


@dataclass
class AuditRecord:
    """审计记录"""
    id: str
    action: str
    memory_id: str
    actor: str
    session_id: str
    privacy_level: str
    timestamp: float
    details: Dict[str, Any] = field(default_factory=dict)


class HardwareProfiler:
    """硬件性能分析器（v5.5.5 新增）

    自动检测 CPU、内存、磁盘性能，给出记忆检索的推荐配置。
    """

    @staticmethod
    def detect() -> Dict[str, Any]:
        """检测硬件性能，返回性能画像

        返回：
        {
            "cpu_cores": int,
            "memory_gb": float,
            "disk_type": "ssd" | "hdd" | "unknown",
            "performance_level": "low" | "medium" | "high",
            "recommended_limit": int,  # 推荐检索数量
            "recommended_depth": int,  # 推荐检索深度
            "cache_size_mb": int,  # 推荐缓存大小
        }
        """
        # --- CPU 检测 ---
        cpu_cores = os.cpu_count() or 1

        # --- 内存检测 ---
        memory_gb = HardwareProfiler._detect_memory_gb()

        # --- 磁盘检测 ---
        disk_type = HardwareProfiler._detect_disk_type()

        # --- 性能分级 ---
        performance_level = HardwareProfiler._classify_performance(cpu_cores, memory_gb)

        # --- 推荐配置 ---
        rec = HardwareProfiler._recommend_config(performance_level)

        return {
            "cpu_cores": cpu_cores,
            "memory_gb": memory_gb,
            "disk_type": disk_type,
            "performance_level": performance_level,
            "recommended_limit": rec["limit"],
            "recommended_depth": rec["depth"],
            "cache_size_mb": rec["cache_size_mb"],
        }

    @staticmethod
    def _detect_memory_gb() -> float:
        """检测系统总内存（GB），优先使用 psutil，降级到 ctypes"""
        if _HAS_PSUTIL:
            try:
                mem = psutil.virtual_memory()
                return round(mem.total / (1024 ** 3), 2)
            except Exception:
                pass

        # Fallback: Windows API via ctypes
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            ms = MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                return round(ms.ullTotalPhys / (1024 ** 3), 2)
        except Exception:
            pass

        # 终极 fallback：假设 4GB
        return 4.0

    _cached_disk_type: Optional[str] = None  # P3 #24 缓存：磁盘类型只测一次
    # P2-13 修复：ThreadingHTTPServer 下多个 health_dashboard 线程可能同时 miss
    # 缓存并各自跑一次写速探测，再竞争回写。加类级锁做双检锁定（double-checked
    # locking），保证探测只做一次。
    _disk_type_lock = threading.Lock()

    @staticmethod
    def _detect_disk_type() -> str:
        """检测磁盘类型（SSD/HDD），优先使用 psutil，降级到写入速度测试

        P3 #24 优化：结果缓存到类变量，只测一次。此前每次 health_dashboard 调用
        都写 5MB 临时文件测速，浪费 IO。
        P2-13 修复：双检锁定，避免多线程并发时重复探测与回写竞争。
        """
        cached = HardwareProfiler._cached_disk_type
        if cached is not None:  # 快路径：已缓存则无锁直接返回
            return cached
        with HardwareProfiler._disk_type_lock:
            # 等锁期间可能已被其它线程测好，二次检查避免重复探测
            cached = HardwareProfiler._cached_disk_type
            if cached is not None:
                return cached
            result = HardwareProfiler._measure_disk_type()
            HardwareProfiler._cached_disk_type = result
            return result

    @staticmethod
    def _measure_disk_type() -> str:
        """实际探测磁盘类型（仅在 _detect_disk_type 的临界区内调用一次）。"""
        result = "unknown"
        if _HAS_PSUTIL:
            try:
                # psutil 在部分平台可直接获取磁盘类型
                for disk in psutil.disk_partitions():
                    try:
                        psutil.disk_usage(disk.mountpoint)
                        # 无法直接从 psutil 获取 SSD/HDD，跳过
                    except Exception:
                        continue
                # psutil 不直接提供 SSD/HDD 判断，使用写入速度测试
            except Exception:
                pass

        # Fallback: 通过小文件写入速度粗略判断
        try:
            # P3 #24 修复：探测载荷由 5MB 降到 1MB，避免每次探测都做 5MB 内存
            # 分配 + 全量落盘（结果虽有缓存，但首次调用/缓存失效时开销过大）。
            _probe_bytes = 1024 * 1024  # 1MB
            test_data = os.urandom(_probe_bytes)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".tmp") as f:
                tmp_path = f.name
                start = time.time()
                f.write(test_data)
                f.flush()
                os.fsync(f.fileno())
                elapsed = time.time() - start
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            if elapsed > 0:
                speed_mbps = (_probe_bytes / elapsed) / (1024 * 1024)  # MB/s
                result = "ssd" if speed_mbps > 50 else "hdd"
        except Exception:
            pass

        return result

    @staticmethod
    def _classify_performance(cpu_cores: int, memory_gb: float) -> str:
        """根据 CPU 和内存分级性能

        - LOW: CPU <= 2 核 或 内存 < 4GB
        - MEDIUM: CPU 2-4 核 且 内存 4-8GB
        - HIGH: CPU > 4 核 且 内存 > 8GB
        """
        if cpu_cores <= 2 or memory_gb < 4:
            return "low"
        elif cpu_cores > 4 and memory_gb > 8:
            return "high"
        else:
            return "medium"

    @staticmethod
    def _recommend_config(performance_level: str) -> Dict[str, Any]:
        """根据性能级别给出推荐配置"""
        configs = {
            "low": {"limit": 10, "depth": 1, "cache_size_mb": 16},
            "medium": {"limit": 20, "depth": 2, "cache_size_mb": 64},
            "high": {"limit": 50, "depth": 3, "cache_size_mb": 256},
        }
        return configs.get(performance_level, configs["medium"])


class MemoryCache:
    """记忆缓存（v5.5.5 新增）

    LRU 缓存高频访问的记忆摘要，减少磁盘 IO 和重复计算。

    v5.6.2 P2 #21 修复：加 threading.Lock()，多线程并发下防止
    RuntimeError: OrderedDict mutated during iteration。
    """

    def __init__(self, max_size: int = 1000):
        import threading as _threading
        self.max_size = max_size
        self._cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self._lock = _threading.Lock()

    def get(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """获取缓存，命中时移到末尾（最近使用）"""
        with self._lock:
            if memory_id in self._cache:
                self._cache.move_to_end(memory_id)
                self.hits += 1
                return self._cache[memory_id]
            self.misses += 1
            return None

    def set(self, memory_id: str, data: Dict[str, Any]) -> None:
        """设置缓存，如果满了淘汰最久未使用的"""
        with self._lock:
            if memory_id in self._cache:
                self._cache.move_to_end(memory_id)
                self._cache[memory_id] = data
            else:
                if len(self._cache) >= self.max_size:
                    # 淘汰最久未使用的（队首）
                    self._cache.popitem(last=False)
                self._cache[memory_id] = data

    def invalidate(self, memory_id: str) -> None:
        """使单条缓存失效"""
        with self._lock:
            if memory_id in self._cache:
                del self._cache[memory_id]

    def clear(self) -> None:
        """清空所有缓存"""
        with self._lock:
            self._cache.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> Dict[str, Any]:
        """缓存统计"""
        with self._lock:
            total = self.hits + self.misses
            hit_rate = round(self.hits / total, 4) if total > 0 else 0.0
            return {
                "size": len(self._cache),
                "max_size": self.max_size,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": hit_rate,
            }


# v5.6.3 性能修复：记忆读缓存 TTL（秒）。除写路径主动失效外的兜底，
# v6.4.2 perf: 枚举降级 memo（行反序列化高频路径）。值域天然有界
# （枚举成员数 × 类数）；Enum 单例不可变共享安全；跨模块路径加载的
# 同名类副本身份不同，作为 dict key 天然隔离不串台。
_ENUM_DOWNGRADE_MEMO: Dict[type, Dict[Any, Any]] = {}

# 任何遗漏的写路径最多造成该窗口内的短时脏读，避免长期脏数据。
_ENTRY_CACHE_TTL = 30.0

# v5.6.3 性能修复：访问计数落库节流间隔（秒）。此前每次 get 都执行
# UPDATE+COMMIT，热路径读写放大、闪存磨损、与写事务互斥。
_ACCESS_PERSIST_INTERVAL = 60.0

# v5.6.5 P1 #4：_access_last_flush 过期 ID 的回收检查间隔（秒）。
_ACCESS_STATE_PRUNE_INTERVAL = 3600.0

# v6.7.6 F5：派生数据加密 blob 自描述魔数。
# v1 blob = 裸 float32 小端序；v2 blob = MFv2 + nonce(12B) + salt(16B)
# + AES-GCM(密文)。读路径按魔数判别，关闭开关后旧 blob 仍可读。
_MAGIC_DERIVED_V2 = b"MFv2"

# v6.9.27 O1：加密库中文本列（memory_evolutions 预览/原因、memory_notes 内容）
# 的密文序列化前缀——格式为 "MFENC1:" + EncryptedBlob.to_dict() 的 JSON 字符串。
# 读路径按前缀自判别，无前缀按明文返回以兼容历史数据与非加密库。
_MAGIC_TEXT_V1 = "MFENC1:"


# v6.9.28 O11：物理拆分为 storage_engines 下的 11 个领域 mixin。
# 多 Agent 空间与预览审计白名单动作（实现位于 maintenance mixin 的 _add_audit）：
# "space_create", "space_delete", "space_join", "space_leave", "space_share", "space_unshare",
# "preview_channel_open", "preview_channel_close", "preview_snapshot"
from mindforge.core.storage_engines.core import CoreStorageMixin
from mindforge.core.storage_engines.privacy_gdpr import PrivacyGdprMixin
from mindforge.core.storage_engines.crypto_agent_drama_stats import CryptoAgentDramaStatsMixin
from mindforge.core.storage_engines.agent_analytics import AgentAnalyticsMixin
from mindforge.core.storage_engines.maintenance import MaintenanceLifecycleMixin
from mindforge.core.storage_engines.search_vector import SearchVectorMixin
from mindforge.core.storage_engines.memory_tools import MemoryToolsMixin
from mindforge.core.storage_engines.drama_crud import DramaCrudMixin
from mindforge.core.storage_engines.analytics_graph import AnalyticsGraphMixin
from mindforge.core.storage_engines.analytics_extra import AnalyticsExtraMixin
from mindforge.core.storage_engines.conflict_advanced import ConflictAdvancedMixin

__all__ = [
    "__version__",
    "Any",
    "AuditRecord",
    "Dict",
    "DramaCharacter",
    "DramaGenre",
    "DramaLine",
    "DramaScene",
    "DramaSeries",
    "DramaStatus",
    "EncryptedBlob",
    "EncryptionEngine",
    "HardwareProfiler",
    "Importance",
    "List",
    "MAX_CONTENT_LEN",
    "MemoryCache",
    "MemoryEntry",
    "MemoryLayer",
    "MemoryType",
    "Optional",
    "OrderedDict",
    "Path",
    "PrivacyLevel",
    "SecurityError",
    "StorageEngine",
    "Tuple",
    "_ACCESS_PERSIST_INTERVAL",
    "_ACCESS_STATE_PRUNE_INTERVAL",
    "_ENTRY_CACHE_TTL",
    "_ENUM_DOWNGRADE_MEMO",
    "_HAS_PSUTIL",
    "_MAGIC_DERIVED_V2",
    "_MAGIC_TEXT_V1",
    "_RateLimiter",
    "_SENTINEL_UNSET",
    "_XSS_RE",
    "_escape_like",
    "_filter_unicode_ctrl",
    "_functools",
    "_is_dangerous_component",
    "_is_network_fs",
    "_is_suspicious_windows_path",
    "_limited_fetch",
    "_rate_limiter",
    "_safe_json_loads",
    "_safe_path",
    "_sanitize_html",
    "_validate_content_len",
    "_vector_dim_mismatch_warned",
    "_with_rollback",
    "_with_write_gate",
    "base64",
    "coerce_memory_id",
    "dataclass",
    "datetime",
    "field",
    "hashlib",
    "hmac",
    "json",
    "logger",
    "logging",
    "math",
    "os",
    "psutil",
    "re",
    "sqlite3",
    "tempfile",
    "threading",
    "time",
    "timezone",
    "uuid",
]


class StorageEngine(
    CoreStorageMixin,
    PrivacyGdprMixin,
    CryptoAgentDramaStatsMixin,
    AgentAnalyticsMixin,
    MaintenanceLifecycleMixin,
    SearchVectorMixin,
    MemoryToolsMixin,
    DramaCrudMixin,
    AnalyticsGraphMixin,
    AnalyticsExtraMixin,
    ConflictAdvancedMixin,
):
    """存储引擎"""

    _GDPR_TABLES = frozenset({
        "memories", "memory_versions", "memory_links", "audit_log",
        "archived_memories", "memory_notes", "review_schedules",
        "memory_evolutions", "memory_embeddings", "graph_relations",
        "knowledge_graph", "memory_snapshots", "memory_templates",
        "drama_series", "drama_scenes", "drama_characters", "drama_lines",
    })

    _GDPR_EXPORT_ORDERS = frozenset({
        "created_at", "changed_at", "timestamp", "archived_at",
    })

    _LATEST_DB_VERSION = 2

    _MIGRATIONS_PACKAGE = "mindforge.core.migrations"

    _ADD_COLUMN_RE = re.compile(
        r"^\s*ALTER\s+TABLE\s+archived_memories\s+ADD\s+COLUMN\s+(\w+)",
        re.IGNORECASE)

    _SEARCH_DEDUP_SECONDS = 60.0

    def __init__(self, db_path: str = "./data/memory.db",
                 encryption: Optional[EncryptionEngine] = None,
                 encrypted: bool = True,
                 encrypt_derived: bool = False):
        self.db_path = Path(db_path)
        # v6.7.6 F1/R-A1：必须在 _get_conn() 之前判定新库——
        # sqlite3.connect() 会创建空文件，事后 exists() 恒为 True。
        self._is_new_db = not self.db_path.exists()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # v6.7.6 F12：唯一底层赋值点；外部读写统一走 encryption property →
        # _set_encryption()（写闸串行 + 缓存清空），禁止散落直接赋值。
        self._encryption_engine = encryption
        self.encrypted = encrypted and encryption is not None
        # v6.7.6 F5：派生加密仅对加密库有意义；明文库强制不生效（fail-safe），
        # 避免产生无密钥语义可解释的密文向量。默认 False 保持字节级兼容。
        self.encrypt_derived = bool(
            encrypt_derived and self.encrypted and encryption is not None)
        # v5.4.6 线程安全：SQLite 连接不能跨线程复用。
        # 使用 threading.local 为每个线程维护独立连接（REST API 场景必需）。
        self._conn_local = threading.local()
        # v5.5.5 硬件自适应：检测硬件性能并初始化记忆缓存
        self._hardware_profile = HardwareProfiler.detect()
        cache_size = self._hardware_profile["recommended_limit"] * 50  # 按推荐 limit 估算缓存条目
        self._memory_cache = MemoryCache(max_size=cache_size)
        # v5.6.3: get 访问计数进程内挂账，到间隔或 close 时批量落库
        self._access_pending: Dict[str, int] = {}
        self._access_last_flush: Dict[str, float] = {}
        # v6.5.7：挂账条目最后访问时刻（flush 用各自时刻而非统一 now，
        # 统一时刻会把多次访问压平，破坏 recently_accessed 排序）
        self._access_last_ts: Dict[str, float] = {}
        self._access_last_prune: float = 0.0  # v5.6.5 P1 #4
        # v5.6.4: 挂账与刷盘的并发保护（flush 的 IO 部分在锁外执行）
        self._access_lock = threading.RLock()
        # v6.6.2（C3/P1）：加密写闸——rekey 重加密全程持锁冻结并发写，
        # 写路径（add/update/batch_add 经 _with_write_gate）在加密+落库
        # 期间持锁，消除 rekey commit 与引擎切换之间的旧引擎加密窗口
        self._write_gate = threading.RLock()
        # v6.2.0 增长治理：搜索审计去抖状态（同词 60s 内只落一条）
        self._search_dedup_lock = threading.Lock()
        self._search_dedup: Dict[str, float] = {}
        # v6.4.2 perf: search 审计挂账标记（INSERT 已进事务缓冲未 commit）
        self._search_audit_dirty = False
        # v6.7.6 F19：最近一次索引水化是否截断（>10 万条老记忆未进入内存索引）
        self._hydration_truncated = False
        self._last_fuzzy_meta: Dict[str, Any] = {}
        self._last_rekey_details: Dict[str, Any] = {}
        self._init_db()
        # v6.7.6 F5/Q7：开启态持久化到 meta 表；关闭态不覆盖可能为 1 的
        # 历史值，避免多进程场景下抹掉 rekey 的 fail-closed 依据。
        if self.encrypt_derived:
            self._set_encrypt_derived_meta(True)


# 将组合后的 StorageEngine 注入各 mixin 模块命名空间，供方法体内引用类名时解析
import sys as _sys
for _mixin_cls in (StorageEngine.__mro__[1:-1]):
    if _mixin_cls.__module__.startswith('mindforge.core.storage_engines.'):
        _sys.modules[_mixin_cls.__module__].StorageEngine = StorageEngine
del _mixin_cls
