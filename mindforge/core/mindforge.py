"""
MindForge 主入口类
统一的 API 接口，集成所有核心功能
"""

from typing import (TYPE_CHECKING, Optional, List, Dict, Any, Callable,
                    Tuple)

if TYPE_CHECKING:  # v6.9.15：仅类型标注用，运行时懒加载避免环导入
    from mindforge.core.file_workspace import FileWorkspace
from pathlib import Path
from datetime import datetime, timezone
import json
import csv
import logging
import os
import sqlite3
import threading
import weakref

logger = logging.getLogger(__name__)

from .types import (
    PrivacyLevel,
    Importance,
    MemoryType,
    MemoryLayer,
    MemoryConfig,
    DramaGenre,
    DramaStatus,
    # v6.1.2：memory_id 入参归一（三层接口的「传对象即崩溃」类缺陷统一修法）
    coerce_memory_id,
)
from .storage import StorageEngine, MemoryEntry
# v6.7.6 F5：派生数据加密开关的环境变量读取（纯增量）
from .paths import env_encrypt_derived
from .encryption import (
    EncryptionEngine,
    SecurityError,
    init_engine as _init_engine,
    get_key_params,
    # v6.7.4 恢复：PBKDF2_ITERATIONS_CURRENT 在 rekey 相关路径真实使用
    # （legacy 密钥文件验证构造 KDFParams）——pyflakes 原告警是 598 行
    # 局部冗余 redefinition（遮蔽顶层且局部未用），顶层导入本身合法。
    PBKDF2_ITERATIONS_CURRENT,
)
# v6.6.2（C9）：删除死 import rekey_engine——全仓无生产调用点，且
# rekey_engine 仍是「先换密钥文件、后重加密」的危险顺序，仅限测试/内部
# 使用；生产路径走门面 rekey()（先重加密事务、后原子替换密钥文件）
from .indexer import IndexEngine
# v6.7.3 修复：补上 RecallResult 顶部导入。此前 4 处方法签名的字符串
# 注解 -> "RecallResult"（search_multi / search_chain / search_two_hop
# 等）引用了未导入的名字（pyflakes F821）——运行时靠函数内局部导入
# 兜底不崩，但 typing.get_type_hints() 反射与静态类型检查直接失败。
# query 模块本就已在顶部导入（无循环导入风险），一并导入真名。
from .query import QueryEngine, RecallResult
from .embedding import EmbeddingEngine
from .fusion import reciprocal_rank_fusion
from .module_defaults import default_module_factories

# v5.6.2 收敛：版本号唯一真值在 mindforge/core/version.py，
# 此前此处带一份硬编码兜底，发版漏改会导致与顶层包版本漂移
from .version import __version__


# ===== 路径安全校验（v5.2.9 新增：核心层统一防护，防止路径遍历 / 符号链接攻击）=====

# P3 #25 修复：此处原有 `_is_suspicious_windows_path_mf` 与下方的 `_safe_path`
# 副本，现已被 core/storage.py 中的单一实现取代（见下方 `_safe_path` 委托）。
# 重复实现是安全隐患——加固一份、遗漏另一份会造成安全语义漂移，
# 因此整体删除，只保留 storage 层权威实现。


def _safe_path(path_str, must_exist=False, allow_symlinks=False,
               max_size=None, allowed_exts=None, max_len=4096):
    """校验文件路径安全性，防止路径遍历攻击

    Args:
        path_str: 用户输入的路径
        must_exist: 是否要求文件必须存在
        allow_symlinks: 是否允许符号链接
        max_size: 文件大小上限（仅 must_exist=True 时）
        allowed_exts: 允许的文件扩展名集合
        max_len: 路径最大长度

    Returns:
        Path: 校验通过后的绝对路径

    Raises:
        ValueError / OSError: 路径不安全
    """
    # P3 #25 修复：删除与 core.storage._safe_path 重复的实现，统一委托到存储层。
    # 两份实现此前逻辑等价（同样的控制字符过滤、短文件名绕过检测、符号链接检查、
    # 扩展名/存在性/大小校验），但重复维护极易出现安全语义漂移 —— 一份被加固、
    # 另一份被遗漏。此处收敛为单点实现，签名保持完全兼容。
    from .storage import _safe_path as _storage_safe_path
    return _storage_safe_path(
        path_str,
        must_exist=must_exist,
        allow_symlinks=allow_symlinks,
        max_size=max_size,
        allowed_exts=allowed_exts,
        max_len=max_len,
    )


class _ArchivedEntryView:
    """F1：把 ``archived_memories`` 的 dict 行适配成 PrivacyEngine 期望的只读视图

    ``PrivacyEngine.check_access`` 只读取 ``id`` / ``privacy`` /
    ``source_agent`` / ``source_session`` 四个属性，因此无需构造完整
    MemoryEntry（避免归档行缺字段导致解析失败）。
    """

    __slots__ = ("id", "privacy", "source_agent", "source_session")

    def __init__(self, row: Dict[str, Any]):
        from .types import PrivacyLevel
        self.id = str(row.get("original_id") or row.get("id") or "")
        # 未知/缺失的隐私值按最保守的 STRICT 处理（fail-closed）
        raw = row.get("privacy")
        if isinstance(raw, PrivacyLevel):
            self.privacy = raw
        elif raw:
            self.privacy = PrivacyLevel.from_string(str(raw))
        else:
            self.privacy = PrivacyLevel.STRICT
        self.source_agent = str(row.get("source_agent") or "")
        self.source_session = str(row.get("source_session") or "")


def _coerce_time(value, name: str) -> float:
    """v6.9.5 F3：时间参数归一化（epoch 秒）。

    接受 float/int / None（→0）/ datetime / ISO 字符串（含尾缀 Z 与
    常见 ``YYYY-MM-DD`` 形式）；其余类型与不可解析字符串抛可读
    ValueError，不再让 ``float()`` 抛裸栈穿透到调用方。
    """
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是 epoch 秒 / datetime / ISO 字符串")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return 0.0
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s).timestamp()
        except ValueError:
            raise ValueError(
                f"{name} 无法解析为时间：{value!r}（接受 epoch 秒 / "
                "datetime / ISO 字符串，如 '2026-12-09' 或 "
                "'2026-12-09T10:00:00+08:00'）") from None
    raise ValueError(f"{name} 必须是 epoch 秒 / datetime / ISO 字符串，"
                     f"得到 {type(value).__name__}")


class ModuleRegistry:
    """轻量惰性模块装配注册表（v6.9.27 O10 起，v6.9.28 收口全部 modules 导入）。

    把散落在门面各方法里的 ``mindforge.modules.*`` 函数内懒导入收口为
    显式工厂注册 + ``get(name)``：首次访问才执行工厂。工厂若返回类/函数/
    模块符号，缓存的是该符号本身（调用方按需实例化，每次新建语义不变）；
    显式实例工厂则按名称缓存服务实例。不引入第三方 DI 框架依赖。
    """

    def __init__(self):
        self._factories: Dict[str, Callable[[], Any]] = {}
        self._instances: Dict[str, Any] = {}
        self._lock = threading.RLock()

    def register(self, name: str, factory: Callable[[], Any]) -> None:
        with self._lock:
            self._factories[name] = factory

    def get(self, name: str) -> Any:
        with self._lock:
            if name not in self._instances:
                if name not in self._factories:
                    raise KeyError(f"未注册的模块装配键: {name!r}")
                self._instances[name] = self._factories[name]()
            return self._instances[name]

    def reset(self, name: Optional[str] = None) -> None:
        with self._lock:
            if name is None:
                self._instances.clear()
            else:
                self._instances.pop(name, None)


def _is_sensitive_backup_key_path(key_path: Path) -> bool:
    """判断拟打包进 ZIP 的 .key 是否落在明显系统/凭据敏感位置（R5）。

    仅拒绝明显敏感目标（系统目录、``.ssh`` 私钥、shadow 等凭证文件），
    不再强制「必须在项目根内」——临时目录/外置数据目录中的合法 ``.key``
    同样可以备份。
    """
    try:
        rp = key_path.resolve()
    except OSError:
        rp = key_path.absolute()
    parts_lower = {part.lower() for part in rp.parts}
    if ".ssh" in parts_lower:
        return True
    name = rp.name.lower()
    if name in {
        "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "authorized_keys",
        "shadow", "gshadow", "sam", "ntds.dit", "security.hiv", "passwd",
    }:
        return True
    roots = ["/etc", "/boot", "/proc", "/sys", "/dev"]
    win_root = os.environ.get("SystemRoot")
    if win_root:
        roots.append(win_root)
    for root in roots:
        r = str(root).lower().rstrip("/\\")
        s = str(rp).lower()
        if s == r or s.startswith(r + "\\") or s.startswith(r + "/"):
            return True
    return False


class MindForge:
    """MindForge 主类 - AI Agent 终身记忆系统"""

    # v6.9.27 (R7/O13)：进程内存活实例弱引用集（供静态 restore_backup
    # 在覆盖 db 前幂等关闭本进程指向该库的连接，避免文件句柄占用/旧句柄写脏库）
    _live_instances = weakref.WeakSet()

    def __init__(self, config: Optional[MemoryConfig] = None,
                 encrypt_derived: Optional[bool] = None, **kwargs):
        if config is None:
            config = MemoryConfig.from_dict(kwargs)
        # v6.7.6 F5：优先级 = 显式构造参数 > 环境变量 > 配置默认值(False)。
        # 参数默认 None 才不破坏任何既有调用；None 时仍兼容 kwargs 传入。
        derived_explicit = encrypt_derived is not None
        if derived_explicit:
            config.encrypt_derived = bool(encrypt_derived)
        self._encrypt_derived = bool(config.encrypt_derived) or (
            env_encrypt_derived() and not derived_explicit)
        self.config = config
        # v6.9.27 (O12/O13/O10/O22)：关闭幂等锁、密钥代际缓存、模块装配器、
        # 插件加载锁与缓存初始化。
        self._close_lock = threading.Lock()
        self._closed = False
        self._key_generation: Optional[str] = None
        self._plugin_registry = None
        self._plugin_vocab_cache = None
        self._plugin_load_lock = threading.RLock()
        self._module_registry = ModuleRegistry()
        self._register_module_factories()
        MindForge._live_instances.add(self)
        self._encryption: Optional[EncryptionEngine] = None
        self._storage: Optional[StorageEngine] = None
        self._index: Optional[IndexEngine] = None
        self._query: Optional[QueryEngine] = None
        self._multi_agent = None
        self._memory_preview = None  # v6.0.0 6G AI 记忆预览 lazy
        self._intent_router = None  # v5.3.9 lazy
        self._federated = None          # v5.4.2 lazy
        self._federated_acl = None      # v5.4.2 lazy
        self._share_conflict = None     # v5.4.2 lazy
        self._evolution = None          # v5.4.8 lazy (记忆巩固)
        self._event_bus = None          # v5.5.5 lazy (事件总线)
        self._privacy_engine = None     # v5.6.2 lazy (隐私引擎)
        self._kg = None                 # v5.7.9 lazy (知识图谱)
        self._skill_store_obj = None    # v5.8.0 lazy (经验蒸馏)
        # v6.6.3（次要-1）：rekey 实例级互斥——两个线程对同一实例并发
        # rekey 会在密钥文件替换/全库重加密处竞态，失败一方被误报为
        # 「解密失败：数据损坏」。串行化后竞态消除，错误定性恢复真实。
        self._rekey_lock = __import__("threading").Lock()

        if self.config.encrypted:
            self._init_encryption()

        # v5.4.8 P0-001 修复：encrypted=True 但加密引擎未就绪时，
        # 不创建未加密数据库，延迟到 init_with_password() 完成
        self._pending_encryption = (
            self.config.encrypted and self._encryption is None
        )

        if not self._pending_encryption:
            self._init_storage()
            self._init_index()
            self._init_query()
        else:
            self._storage = None
            self._index = None
            self._query = None
            logger.error(
                "encrypted=True but no encryption key available. "
                "Storage initialization deferred. "
                "Call init_with_password(password) to complete setup. "
                "DO NOT use add/search/update until encryption is initialized."
            )
            # v6.6.0 fix（bug #1）：_require_ready() 自 v6.3.5 存在但从未
            # 接线到公开方法——defer 期间 285 个公开 API 全部裸
            # AttributeError('NoneType')。defer 状态下给实例级公开方法
            # 挂 guard：任何未豁免调用 → SecurityError 明示，而非哑谜。
            self._arm_pending_guard()

        # v6.9.27 (O12)：缓存初始密钥代际（未加密/缺表默认 "1"）。
        self._key_generation = self._read_db_key_generation()
        # v6.9.27 (O7/O22)：插件在初始化阶段加载一次并缓存词表，
        # 检索热路径（search_broad / search_enhanced）只读缓存，不再隐式 exec_module。
        if self._plugin_autoload_enabled():
            MindForge.load_plugins(self)

    # ------------------------------------------------------------------
    # v6.6.0 fix（bug #1）：加密 defer 状态的公开 API guard 接线
    # ------------------------------------------------------------------
    _PENDING_GUARD_EXEMPT = frozenset({
        "init_with_password",   # 初始化入口本身
        "rekey",                # 密钥管理（自行处理加密状态）
        "get_encryption_info",  # 状态查询
        "close",                # 资源释放
        "save_config",          # 配置落盘
        "config_summary",       # 配置只读
        "init_status",          # 初始化状态查询
        "v6_status",            # 版本状态查询
        "load_plugins",         # v6.9.27：插件词表加载不依赖存储引擎
    })

    def _arm_pending_guard(self):
        """加密 defer 期间为实例级公开方法挂 _require_ready guard。

        仅在 _pending_encryption=True 时调用——正常构造（encrypted=False
        或已完成 init_with_password）完全不受影响，零额外开销。
        init_with_password 成功后 wrapper 保留但 _require_ready 直接通过，
        代价为几次属性检查，可忽略。
        """
        import functools as _ft
        import inspect as _inspect
        import types as _types

        cls = type(self)
        for name in dir(cls):
            if name.startswith("_") or name in self._PENDING_GUARD_EXEMPT:
                continue
            static_attr = _inspect.getattr_static(cls, name, None)
            # property / 类属性（引擎引用、枚举常量）不拦——属性访问不抛
            # AttributeError 语义由 _require_ready 在方法内兜底
            if not isinstance(static_attr, _types.FunctionType):
                continue
            orig = getattr(self, name, None)
            if not callable(orig):
                continue

            def _guarded(*args, _orig=orig, _self=self, **kwargs):
                _self._require_ready()
                return _orig(*args, **kwargs)

            _ft.update_wrapper(_guarded, orig)
            setattr(self, name, _guarded)

    def _init_encryption(self):
        """初始化加密引擎（v5.2.2 修复：补充缺失的初始化逻辑）

        之前 key_file 存在/不存在两个分支均为 pass，导致加密引擎从未被实际初始化。
        修复后：根据 key_file 是否存在决定新建或加载加密引擎。
        v5.4.7 修复 M-9：当 encrypted=True 但无密码时记录警告日志。
        """

        key_file = Path(self.config.key_file)
        # v6.7.4 兼容探测：key_file 锚定 db 同目录后，v6.7.3 及以前的老
        # 用户 key 可能仍在旧默认位置（cwd 下 ./data/.key）。新路径不存在
        # 而旧路径存在时，自动沿用旧路径（保证升级后老库可解密）并给出
        # 迁移指引——只读沿用，不做静默移动（move 让用户显式决定）。
        if not key_file.exists() and not self.config.key_file_explicit:
            legacy = Path.cwd() / "data" / ".key"
            if legacy.exists() and legacy != key_file:
                logger.warning(
                    "key file not found at %s (new default: alongside the db); "
                    "falling back to legacy location %s. "
                    "To migrate: move it to %s, or pass --key-file explicitly.",
                    key_file, legacy, key_file)
                self.config.key_file = str(legacy)
                key_file = legacy
        key_file.parent.mkdir(parents=True, exist_ok=True)

        if not key_file.exists():
            # 密钥文件不存在时，生成新密钥需要密码
            # 此场景下应通过 init_with_password() 完成初始化
            logger.warning(
                "encrypted=True but no key file found. "
                "Call init_with_password() to enable encryption."
            )
            return

        # 密钥文件存在时，需要密码加载
        # 实际解密需在 init_with_password() 中完成
        logger.warning(
            "encrypted=True but key file exists and no password provided. "
            "Call init_with_password() to enable encryption."
        )
        return

    def _init_storage(self):
        self._storage = StorageEngine(
            db_path=self.config.db_path,
            encryption=self._encryption,
            encrypted=self.config.encrypted and self._encryption is not None,
            # v6.7.6 F5：明文库由 StorageEngine 内部强制不生效
            encrypt_derived=self._encrypt_derived,
        )

    def _init_index(self):
        self._index = IndexEngine(db_path=self.config.db_path)

    def _init_query(self):
        if self._storage and self._index:
            self._query = QueryEngine(self._storage, self._index)

    def _register_module_factories(self) -> None:
        """v6.9.27 (O10) → v6.9.28 闭环：经 ``module_defaults`` 注册全部装配工厂。

        ``module_defaults.default_module_factories()`` 提供返回**类/函数/
        模块对象本身**的工厂（注册表缓存这些轻量符号，不缓存每次新建的对象）；
        原本按实例缓存的引擎服务继续在此注册实例工厂并写回原有 ``self._xxx``
        属性，懒加载时机与实例复用语义均保持不变。
        """
        reg = self._module_registry
        for name, factory in default_module_factories().items():
            reg.register(name, factory)

        def _compressor_factory():
            if getattr(self, "_compressor", None) is None:
                cls = reg.get("memory_compressor_cls")
                self._compressor = cls(
                    self._storage, self._index,
                    authorize=self._authorized_memory)
            return self._compressor

        def _adaptive_factory():
            if getattr(self, "_adaptive_engine", None) is None:
                cls = reg.get("adaptive_context_engine_cls")
                self._adaptive_engine = cls(self._storage, self._index)
            return self._adaptive_engine

        def _kg_factory():
            if self._kg is None:
                cls = reg.get("knowledge_graph_cls")
                self._kg = cls(storage=self._storage, auto_load=True)
            return self._kg

        def _event_bus_factory():
            if self._event_bus is None:
                cls = reg.get("event_bus_cls")
                self._event_bus = cls()
            return self._event_bus

        def _intent_router_factory():
            if self._intent_router is None:
                cls = reg.get("intent_router_cls")
                self._intent_router = cls()
            return self._intent_router

        def _multi_agent_factory():
            if self._multi_agent is None:
                cls = reg.get("multi_agent_manager_cls")
                self._multi_agent = cls(
                    self._storage,
                    authorizer=lambda memory_id, actor: self._authorized_memory(
                        memory_id, actor))
            return self._multi_agent

        reg.register("compressor", _compressor_factory)
        reg.register("adaptive_engine", _adaptive_factory)
        reg.register("knowledge_graph", _kg_factory)
        reg.register("event_bus", _event_bus_factory)
        reg.register("intent_router", _intent_router_factory)
        reg.register("multi_agent", _multi_agent_factory)
        reg.register("conflict_detector",
                     lambda: reg.get("conflict_detector_cls")())

    def _mod(self, name: str) -> Any:
        """经 ``ModuleRegistry`` 获取装配对象（类/函数/模块或缓存实例）。"""
        return self._module_registry.get(name)

    def _resolve_fusion_options(self,
                                fusion_strategy: Optional[str] = None,
                                rrf_k: Optional[float] = None,
                                *,
                                use_config_default: bool = True
                                ) -> Tuple[str, float]:
        """解析门面融合参数：显式参数 > 环境变量 > 入口默认值。

        - ``use_config_default=True``（``search_broad`` / ``search_enhanced``）：
          入口默认取 ``MemoryConfig.fusion_strategy``（默认 ``"rrf"``）。
        - ``use_config_default=False``（多查询入口 ``search_multi``）：
          为保留首查优先序与 ``strategy_used="multi:Nqueries"`` 契约，入口默认
          ``"legacy"``（仍可经参数或 ``MINDFORGE_FUSION_STRATEGY`` 显式切 RRF）。
        - ``rrf_k``: 显式参数 > ``MINDFORGE_RRF_K`` > ``MemoryConfig.rrf_k``
          （默认 60.0），必须为有限正数。
        """
        import math as _math
        raw_strategy: Any = fusion_strategy
        if raw_strategy is None:
            raw_strategy = os.environ.get("MINDFORGE_FUSION_STRATEGY")
        if raw_strategy in (None, ""):
            if use_config_default:
                raw_strategy = getattr(self.config, "fusion_strategy", None) or "rrf"
            else:
                raw_strategy = "legacy"
        strategy = str(raw_strategy).strip().lower()
        if strategy not in ("legacy", "rrf"):
            raise ValueError(
                f"fusion_strategy 仅支持 'legacy' / 'rrf'，收到: {raw_strategy!r}")

        raw_k: Any = rrf_k
        if raw_k is None:
            env_k = os.environ.get("MINDFORGE_RRF_K")
            raw_k = env_k if env_k not in (None, "") else getattr(
                self.config, "rrf_k", 60.0)
        try:
            k_val = float(raw_k)
        except (TypeError, ValueError):
            raise ValueError(f"rrf_k 必须为有限正数，收到: {raw_k!r}") from None
        if not _math.isfinite(k_val) or k_val <= 0:
            raise ValueError(f"rrf_k 必须为有限正数，收到: {raw_k!r}")
        return strategy, k_val

    # ------------------------------------------------------------------
    # v6.9.27 (O12)：多进程密钥代际写保护
    # ------------------------------------------------------------------
    def _read_db_key_generation(self) -> str:
        """从 mindforge_meta 读取 key_generation（缺行/缺表视为 '1'）。"""
        if self._storage is None:
            return "1"
        try:
            row = self._storage._get_conn().execute(
                "SELECT value FROM mindforge_meta WHERE key = 'key_generation'"
            ).fetchone()
        except Exception:
            return "1"
        if not row or row[0] is None:
            return "1"
        s = str(row[0]).strip()
        return s or "1"

    def _check_key_generation(self) -> None:
        """写路径轻量校验：DB key_generation 与实例缓存不一致则 fail-closed。

        不一致意味着另一进程已执行 rekey，本进程仍持有旧密钥——继续写入
        会产生当前/其他进程都难以解开的混合代际密文，必须要求重开引擎。
        """
        if self._storage is None:
            return
        cur = self._read_db_key_generation()
        cached = getattr(self, "_key_generation", None)
        if cached is None:
            self._key_generation = cur
            return
        if cur != cached:
            raise SecurityError(
                f"密钥已被其他进程轮换（DB key_generation={cur}，本实例缓存 "
                f"key_generation={cached}），拒绝继续写入/rekey。请关闭并重新"
                "打开引擎（重新 init_with_password）后再操作。"
            )

    # ------------------------------------------------------------------
    # v6.3.5：记忆压缩与自适应上下文（门面接线，懒加载）
    # ------------------------------------------------------------------
    def _require_ready(self):
        """门面就绪检查（v6.3.5）：存储已初始化且加密初始化不挂起"""
        from mindforge.core.encryption import SecurityError as _SecErr
        if self._pending_encryption:
            raise _SecErr("加密引擎未初始化，请先调用 init_with_password()")
        if self._storage is None or self._query is None:
            raise _SecErr("存储/检索引擎未初始化")

    def _get_compressor(self):
        """懒加载 MemoryCompressor（v6.3.5 接线；v6.9.27 O10 收口 ModuleRegistry）"""
        return self._module_registry.get("compressor")

    def _get_adaptive_engine(self):
        """懒加载 AdaptiveContextEngine（v6.3.5 接线；v6.9.27 O10 收口 ModuleRegistry）"""
        return self._module_registry.get("adaptive_engine")

    def compress_memories(self,
                          threshold: float = 0.75,
                          dry_run: bool = False,
                          categories: Optional[List[str]] = None,
                          min_cluster_size: int = 3, actor: str = "",
                          session_id: str = "") -> dict:
        """自动压缩相似记忆簇（v6.3.5）

        检测 TF-IDF 相似簇 → 生成摘要记忆 → 源标记 compressed_into
        （检索由摘要代表）。STRICT 隐私记忆永不参与。

        Args:
            threshold: 相似度阈值（0-1）
            dry_run: 只报告将压缩的簇，不写入
            categories: 限定类别
            min_cluster_size: 最小簇大小

        Returns:
            {"compressed_count", "clusters", "skipped_strict"}
        """
        self._require_ready()
        if not actor:
            return self._get_compressor().auto_compress(
                threshold=threshold, dry_run=dry_run, categories=categories,
                min_cluster_size=min_cluster_size)
        from mindforge.core.indexer import IndexEngine
        memory_compressor_cls = self._mod("memory_compressor_cls")
        privacy_is_strict = self._mod("privacy_is_strict_func")
        entries = self._authorized_memories(
            limit=10000, actor=actor, session_id=session_id)
        index = IndexEngine(db_path=self.config.db_path)
        for entry in entries:
            if privacy_is_strict(entry) or entry.category == "trash":
                continue
            if (entry.metadata or {}).get("compressed_into"):
                continue
            content = self._storage._plaintext_for_index(entry)
            if content:
                index.index_memory(entry.id, content)
        compressor = memory_compressor_cls(
            self._storage, index, authorize=self._authorized_memory)
        return compressor.auto_compress(
            threshold=threshold, dry_run=dry_run, categories=categories,
            min_cluster_size=min_cluster_size, actor=actor,
            session_id=session_id)

    def list_compressions(self, actor: str = "",
                          session_id: str = "") -> List[dict]:
        """列出全部压缩簇（v6.3.5）"""
        self._require_ready()
        clusters = self._get_compressor().list_compressions(actor, session_id)
        return clusters

    def decompress_cluster(self, cluster_id: str, actor: str = "",
                           session_id: str = "") -> dict:
        """解压指定簇：源恢复独立召回，摘要级联删除（v6.3.5）"""
        self._require_ready()
        if actor:
            cluster = next((item for item in self.list_compressions(actor, session_id)
                            if item["cluster_id"] == cluster_id), None)
            if cluster is None:
                return {"decompressed": False, "restored_count": 0,
                        "error": "压缩簇不存在或无权访问"}
        return self._get_compressor().decompress(
            cluster_id, actor=actor, session_id=session_id)

    def adaptive_search(self,
                        query: str,
                        session_id: str = "default",
                        max_results: int = 10,
                        base_relevance: float = 0.3) -> dict:
        """自适应检索：按会话活跃度动态调整阈值（v6.3.5）

        连续快速查询（探索模式）→ 降低阈值多召回；长时间空闲后
        （聚焦模式）→ 提高阈值精准召回。查询结果计入会话窗口统计。

        Returns:
            {"chunks", "total", "min_relevance_used", "window_pattern_count"}
        """
        self._require_ready()
        engine = self._get_adaptive_engine()
        min_rel = engine.adaptive_min_relevance(
            session_id, base=base_relevance
        )
        # v6.3.6 修复：不把 session_id 传给 self.search 的访问控制。
        # adaptive 的 session 语义是"会话统计/权重调整"（下方
        # record_search），不是"访问身份声明"——门面 search 会把它
        # 透传给 privacy_engine.check_access，INTERNAL 记忆（写入默认
        # 级别）对非空 session 一律精确匹配 source_session，导致
        # adaptive_search 默认配置下恒为空结果。
        result = self.search(
            query=query,
            max_results=max_results,
            min_relevance=min_rel,
        )
        engine.record_search(session_id, query, result.chunks)
        return {
            "chunks": [
                {
                    "id": c.memory_id,
                    "content": c.content,
                    "category": c.category,
                    "relevance_score": c.relevance_score,
                }
                for c in result.chunks
            ],
            "total": result.total_found,
            "min_relevance_used": min_rel,
            "window_pattern_count": len(
                engine.get_or_create_window(session_id).patterns
            ),
        }

    def _rebuild_index_from_storage(self):
        """从存储层重建内存索引（v5.5.5 修复：替代不存在的方法调用）

        遍历所有非软删除记忆，重新构建 IndexEngine。
        """
        if not self._storage or not self._index:
            return
        try:
            offset = 0
            page_size = 500
            while True:
                entries = self._storage.list_memories(
                    limit=page_size, offset=offset,
                    sort_by="created_at", sort_order="asc"
                )
                if not entries:
                    break
                for entry in entries:
                    if entry.category == 'trash':
                        continue
                    try:
                        imp_val = entry.importance.value if hasattr(entry.importance, 'value') else str(entry.importance)
                        self._index.index_memory(
                            entry.id, entry.content,
                            metadata={
                                "category": entry.category,
                                "tags": entry.tags or [],
                                "importance": imp_val,
                                "layer": entry.layer.value if hasattr(entry.layer, 'value') else str(entry.layer),
                            }
                        )
                    except Exception as e:
                        logger.warning("Failed to index memory %s: %s", entry.id, e)
                offset += page_size
                if len(entries) < page_size:
                    break
        except Exception as e:
            logger.error("Index rebuild failed at offset %d: %s", offset, e)

    def _maybe_recover_rekey(self, password: str) -> bool:
        """v6.6.1（缺陷 #1 收尾）：rekey 崩溃窗口残留自动恢复。

        存在 .rekey-tmp 残留（重加密已 commit 但密钥文件尚未原子替换
        时进程崩溃）时，用 tmp 中的 verify_blob 验证密码 + 试探解密库中
        真实密文判断库侧状态：
        - tmp 能解开库中密文 → 库已是新密文：把 tmp 原子替换为正式
          密钥文件，恢复完成，返回 True；
        - tmp 解不开（SecurityError，确定性失败）→ 崩溃发生在 commit
          之前，库仍是旧密文：tmp 是垃圾，删除后按旧密钥正常初始化，
          返回 False；
        - v6.6.2（C2，P1）：密码验证通过后，试探/替换阶段遇到非解密类
          异常（DB 被锁 OperationalError、I/O 故障等环境问题）→ 库侧
          状态不明：此时 tmp 是唯一新密钥副本，绝不能删——保留 tmp
          留待下次 init_with_password 重试，返回 False。
        """
        import os as _os
        import base64 as _b64
        import json as _json
        import sqlite3 as _sqlite3
        from mindforge.core.encryption import (
            EncryptionEngine, KDFParams, EncryptedBlob, _verify_key_password,
        )
        key_path = Path(self.config.key_file)
        tmp_key = Path(str(key_path) + ".rekey-tmp")
        if not tmp_key.exists():
            return False
        try:
            with open(tmp_key, "r", encoding="utf-8") as f:
                key_data = _json.load(f)
            salt = _b64.b64decode(key_data["salt"])
            params = KDFParams.from_dict(key_data.get("kdf_params") or {})
            engine, _ = EncryptionEngine.from_password(
                password, salt, kdf_params=params)
            if not _verify_key_password(engine, key_data):
                return False  # 密码不对，保留 tmp 等下次（可能只是打错密码）
        except Exception as e:
            # 阶段 1（读 tmp/验证密码）失败：tmp 不可用（文件损坏/参数
            # 非法）或密码不对——按旧密钥继续。密码未验证通过，不涉及
            # C2 的「唯一新密钥副本」保护。
            logger.warning("rekey 残留恢复未生效（%s），按旧密钥继续", e)
            try:
                tmp_key.unlink()
            except OSError:
                pass
            return False

        # 阶段 2：试探解密（密码已通过 tmp 的 verify_blob 验证）。
        # v6.6.2（C2，P1）：此处必须区分解密失败与环境故障——
        # 解密失败（SecurityError）= 确定性结论：库中密文不是 tmp 密钥的
        #   密文 = 崩溃发生在 commit 之前，库仍是旧密文，tmp 是垃圾可删；
        # 其余异常（sqlite3.OperationalError/IO 等）= 环境故障，库侧状态
        #   不明：tmp 是唯一新密钥副本，删掉 = 全库永久不可恢复，必须保留。
        try:
            db_file = Path(self.config.db_path)
            if db_file.exists():
                conn = _sqlite3.connect(str(db_file))
                try:
                    row = conn.execute(
                        "SELECT ciphertext, nonce, salt FROM memories "
                        "WHERE ciphertext IS NOT NULL LIMIT 1"
                    ).fetchone()
                finally:
                    conn.close()
                if row is not None:
                    blob = EncryptedBlob(
                        ciphertext=row[0], nonce=row[1], salt=row[2],
                        kdf_params=params or engine.kdf_params)
                    engine.decrypt(blob)  # 失败抛 SecurityError → 走下方 discard
        except SecurityError as e:
            logger.warning(
                "rekey 残留试探解密失败（%s）：库仍是旧密文，删除残留 tmp", e)
            try:
                tmp_key.unlink()
            except OSError:
                pass
            return False
        except Exception as e:
            logger.warning(
                "rekey 残留恢复遇到环境故障（%s），库侧状态不明：保留 %s，"
                "将在下次 init_with_password 时重试", e, tmp_key)
            return False

        # 阶段 3：原子替换密钥文件。替换失败同样是环境故障，不得删 tmp。
        try:
            _os.replace(str(tmp_key), str(key_path))
        except OSError as e:
            logger.warning(
                "rekey 残留密钥文件替换失败（%s）：保留 %s 留待下次重试",
                e, tmp_key)
            return False
        logger.warning(
            "检测到 rekey 中断残留（%s）：库已是新密文，已自动完成"
            "密钥文件恢复", tmp_key)
        return True

    def init_with_password(self, password: str):
        """使用密码初始化加密引擎

        v5.4.8 P0-001 修复：支持延迟初始化场景。
        如果 __init__ 因缺少密钥而延迟了存储引擎创建，
        此处完成完整的初始化链。
        """
        if not self.config.encrypted:
            return

        # 检查是否存在未加密的旧数据库
        db_path = Path(self.config.db_path)
        if self._pending_encryption and db_path.exists():
            logger.warning(
                "Existing database found at %s before encryption was initialized. "
                "This database may contain unencrypted data. "
                "Consider backing up and recreating with encryption.",
                db_path
            )

        # v6.6.1（缺陷 #1 收尾）：rekey 崩溃窗口残留恢复
        from .filelock import exclusive_file_lock
        with exclusive_file_lock(Path(str(self.config.key_file) + ".lock")):
            self._maybe_recover_rekey(password)

        engine = _init_engine(password, self.config.key_file)
        self._encryption = engine
        self._pending_encryption = False

        # 完成延迟的初始化链
        # v6.6.2（C8）：init_with_password 重入时先关闭旧 storage——
        # 此前无条件 _init_storage() 重建，旧 StorageEngine 的线程连接
        # 泄漏（Windows 下还会锁住 db 文件）；与 _init_index/_init_query
        # 的 None 守卫同语义
        if self._storage is not None:
            self._storage.close()
        self._init_storage()
        if self._index is None:
            self._init_index()
        if self._query is None:
            self._init_query()
        else:
            # 更新已有 query engine 的 storage 引用
            self._query.storage = self._storage

        # v6.9.27 (O12/O22)：密码解锁后同步密钥代际缓存；若尚未加载插件且
        # 配置开启自动加载，在此阶段完成一次加载并缓存词表。
        self._key_generation = self._read_db_key_generation()
        if self._plugin_autoload_enabled() and self._plugin_registry is None:
            MindForge.load_plugins(self)

    def rekey(self, old_password: str, new_password: str,
              new_iterations: Optional[int] = None) -> dict:
        """更换加密密钥（密码变更或 KDF 参数升级）

        v6.6.3（次要-1）：并发 rekey 串行化。两个线程对同一实例并发
        rekey 时第二个在此排队；若第一个已换走密钥，第二个的旧密码
        校验在持锁后如实失败（旧密码错误），不再伪装成「数据损坏」。

        安全流程（v6.9.27 O10 修正过时描述，与 _rekey_locked 实现一致）：
        1. 验证旧密码并派生新密钥（不立即写正式密钥文件）
        2. 预写临时密钥文件（.rekey-tmp）
        3. 数据库事务内批量重加密（失败自动回滚并删 tmp）
        4. 原子替换正式密钥文件（备份旧 key）并切换引擎引用；
           若崩溃发生在事务提交与替换之间，重启时由恢复钩子自动恢复；
           多进程环境下先校验 key_generation，本进程切钥成功后同步缓存。

        Args:
            old_password: 旧密码
            new_password: 新密码（可与旧密码相同，仅升级 KDF 参数）
            new_iterations: 新的 PBKDF2 迭代次数，默认使用当前推荐值

        Returns:
            dict with keys:
                - rekeyed_count: 重加密的记忆条数
                - old_iterations: 旧迭代次数
                - new_iterations: 新迭代次数
                - backup_path: 密钥文件备份路径

        Raises:
            SecurityError: 旧密码错误或重加密失败
        """
        if not self.config.encrypted:
            raise SecurityError("加密未启用，无法执行 rekey")

        if self._pending_encryption:
            raise SecurityError("加密引擎未初始化，请先调用 init_with_password()")

        # v6.9.27 (O12)：rekey 入口先校验密钥代际，避免基于过期密钥重加密
        self._check_key_generation()
        from .filelock import exclusive_file_lock
        with self._rekey_lock, exclusive_file_lock(
                Path(str(self.config.key_file) + ".lock")):
            self._check_key_generation()
            return self._rekey_locked(old_password, new_password, new_iterations)

    def _rekey_locked(self, old_password: str, new_password: str,
                      new_iterations: Optional[int] = None) -> dict:
        """rekey 主体（调用方必须已持有 self._rekey_lock）。"""

        # v6.7.6 F5 / Q7 / R-C1：派生数据 fail-closed，且必须在验证旧密码、
        # 触碰密钥文件之前检查。既看当前开关与持久化状态，也看库中实际
        # 残留的 v2 blob——堵住“开→写→关→rekey”产生不可解数据的漏洞。
        if self._storage is not None:
            # 注意：本函数后段有局部 `import SecurityError`，此处必须用别名，
            # 否则 Python 会把名字判为局部变量而触发 UnboundLocalError。
            from mindforge.core.encryption import SecurityError as _DerivedSecErr
            try:
                derived_on = (bool(self._storage.encrypt_derived)
                              or bool(self._storage._get_encrypt_derived_meta()))
                sealed_count = self._storage._count_sealed_embeddings()
            except Exception as exc:
                raise _DerivedSecErr(
                    f"rekey 被拒绝：派生数据状态检查失败（{exc}），"
                    "无法确认切钥后数据仍可解密") from exc
            if derived_on or sealed_count > 0:
                raise _DerivedSecErr(
                    "rekey 被拒绝：库中仍存在加密派生数据（或派生加密开关开启）。"
                    "请先关闭开关并重建派生数据（清除 v2 向量后重新生成），"
                    "再执行 rekey。")

        # 1. 获取旧参数信息（用于返回报告）
        old_params = get_key_params(self.config.key_file)
        old_iterations = old_params.iterations if old_params else 0

        # 2. 验证旧密码 + 创建新引擎（不切换全局，不写 key 文件）
        #    P1 修复：**先重加密数据库，成功后再换密钥文件和引擎**。
        #    原顺序（先换密钥再重加密）有数据丢失风险：若重加密中途崩溃，
        #    数据库事务回滚（旧密文）但密钥文件已是新的 → 重启后全量解密失败。
        from mindforge.core.encryption import SecurityError, EncryptionEngine
        from mindforge.core.encryption import _set_global_engine, _verify_key_password
        from mindforge.core.encryption import KDFParams, KDF_ALGORITHM_LEGACY
        import os as _os

        old_engine = self._encryption  # 当前引擎就是旧引擎

        # 验证旧密码（从 key 文件读取 salt 验证，防止误操作）
        # v6.3.1: 传完整 kdf_params 按算法分派（scrypt / PBKDF2 密钥文件均可验证）
        key_path = Path(self.config.key_file)
        if key_path.exists():
            import json as _json
            import base64 as _b64
            with open(key_path, "r", encoding="utf-8") as f:
                key_data = _json.load(f)
            old_salt = _b64.b64decode(key_data["salt"])
            verify_params = old_params if old_params else KDFParams(
                algorithm=KDF_ALGORITHM_LEGACY,
                iterations=PBKDF2_ITERATIONS_CURRENT,
            )
            verify_engine, _ = EncryptionEngine.from_password(
                old_password, old_salt,
                kdf_params=verify_params,
            )
            # v6.5.6：legacy 文件（无 verify_blob）接 probe 试探解密——
            # 从库中取一条真实密文让旧密码引擎试解；空库无材料时退回放行。
            def _probe(eng):
                try:
                    rows = self._storage._get_conn().execute(
                        "SELECT * FROM memories WHERE encrypted=1 LIMIT 1"
                    ).fetchall()
                    if not rows:
                        return True  # 无验证材料（空库）：不因缺材料拒真
                    from mindforge.core.encryption import EncryptedBlob
                    e = self._storage._row_to_entry(rows[0])
                    blob = EncryptedBlob(
                        ciphertext=e.ciphertext, nonce=e.nonce, salt=e.salt,
                        kdf_params=getattr(e, "kdf_params", None) or eng.kdf_params)
                    eng.decrypt(blob)
                    return True  # 试解成功即密码正确
                except Exception:
                    return False  # 试解失败 = 旧密码错误

            if not _verify_key_password(verify_engine, key_data,
                                        probe_decrypt=_probe):
                raise SecurityError("旧密码错误")

        # v6.3.1: 默认升级到 scrypt（64 MiB 内存墙）；显式传 new_iterations
        # 则维持 PBKDF2 语义（兼容旧调用方与既有测试）
        if new_iterations is None:
            new_kdf_params = KDFParams()
        else:
            new_kdf_params = KDFParams(
                algorithm=KDF_ALGORITHM_LEGACY,
                iterations=new_iterations,
            )

        new_salt = _os.urandom(16)
        new_engine, _ = EncryptionEngine.from_password(
            new_password, new_salt, kdf_params=new_kdf_params
        )

        # v6.6.1 修复（缺陷 #1，P0 数据丢失）：
        #   旧顺序 = 先 commit 全库重加密、后写密钥文件。写密钥文件失败
        #   （磁盘满/崩溃）时新密钥的随机盐随调用栈丢弃，而库里已是新
        #   密文——旧密码解不开、新密钥派生不出，全部数据永久不可恢复
        #   （.zwork_repro5.py 实测）。且原注释声称"切换中途崩溃重启自洽"
        #   与实际顺序相反。
        #   新顺序 = 预写临时密钥文件 → 库内事务重加密（失败自动回滚）→
        #   原子 os.replace 换正式密钥文件。每一步失败都有一致退路：
        #   - 预写失败：库未动，直接报错；
        #   - 重加密失败：事务已回滚，删 tmp，报错；
        #   - replace 失败：用旧引擎把库重加密回旧密文，删 tmp，报错；
        #   - commit 与 replace 之间崩溃：重启 init_with_password 检测
        #     .rekey-tmp 残留并自动恢复（见 _maybe_recover_rekey）。
        from mindforge.core.encryption import _write_key_file
        key_path = Path(self.config.key_file)
        tmp_key = Path(str(key_path) + ".rekey-tmp")
        _write_key_file(tmp_key, new_salt, new_kdf_params, new_engine)

        # 3. 批量重加密所有记忆（数据库事务内，失败自动回滚）
        count = 0
        try:
            if self._storage:
                count = self._storage.rekey_memories(old_engine, new_engine)
                # v6.9.27 (O12)：若底层 rekey_memories 在事务内递增了
                # key_generation，此处同步本进程缓存，避免后续写入自误报
                self._key_generation = self._read_db_key_generation()
        except Exception:
            try:
                tmp_key.unlink()
            except OSError:
                pass
            raise

        # 4. 重加密成功 → 原子切换密钥文件 + 引擎引用
        #    此时数据库已是新密文，切换密钥后两边一致；
        #    若切换中途崩溃，重启时用新 key 文件初始化 → 新密钥解新密文，正确。
        # v6.3.1 修复：改用包内正确导入路径。原 `__import__("core.encryption")`
        # 是 v5.8.13 命名空间迁移前的顶层路径，包安装模式下必然
        # ModuleNotFoundError——门面 rekey 自 v5.8.13 起实际不可用，
        # 本次修复并以回归测试钉死（见 tests/test_v631_scrypt.py）。
        backup_path = key_path.with_suffix(key_path.suffix + ".bak")
        import shutil
        if key_path.exists():
            shutil.copy2(key_path, backup_path)
        try:
            _os.replace(str(tmp_key), str(key_path))
        except OSError as e:
            # 密钥文件没换成 → 把库重加密回旧密钥，与旧 key 文件保持一致
            if self._storage:
                try:
                    self._storage.rekey_memories(new_engine, old_engine)
                    self._key_generation = self._read_db_key_generation()
                except Exception as re_err:
                    logger.error("rekey 回滚重加密失败（库与旧密钥文件不一致，"
                                 "请勿删除备份 %s）: %s", backup_path, re_err)
            try:
                tmp_key.unlink()
            except OSError:
                pass
            raise SecurityError(
                "rekey 失败：密钥文件替换失败（%s），数据库已回滚到旧密钥" % e
            ) from e

        self._encryption = new_engine
        if self._storage:
            # v6.7.6 F12：统一入口（写闸串行化 + 缓存清空），
            # 不再绕过 setter 直接赋值 storage.encryption
            self._storage._set_encryption(new_engine)
        _set_global_engine(new_engine)

        new_iterations_val = new_kdf_params.iterations

        return {
            "rekeyed_count": count,
            "old_iterations": old_iterations,
            "new_iterations": new_iterations_val,
            "new_algorithm": new_kdf_params.algorithm,
            # v6.7.6 F6：返回实际写入的备份路径（此前重算成
            # data/.key.bak，与实际写入的 data/.key.key.bak 不一致）。
            "backup_path": str(backup_path),
        }

    def get_encryption_info(self) -> Optional[dict]:
        """获取当前加密配置信息

        Returns:
            加密状态和 KDF 参数 dict，未加密时返回 None
        """
        if not self.config.encrypted:
            return None

        params = get_key_params(self.config.key_file)
        # v6.3.1: "current" = 默认 KDF（scrypt N=2^16/r=8/p=1）
        from mindforge.core.encryption import KDFParams as _KDFParams
        is_current = (
            params is not None
            and params.to_dict() == _KDFParams().to_dict()
        )
        return {
            "enabled": True,
            "algorithm": params.algorithm if params else None,
            "iterations": params.iterations if params else None,
            "kdf_params": params.to_dict() if params else None,
            "is_current": is_current,
        }

    def add(self,
            content: str,
            category: str = "general",
            tags: Optional[List[str]] = None,
            privacy: PrivacyLevel = None,
            importance: Importance = None,
            memory_type: MemoryType = None,
            layer: MemoryLayer = None,
            source_session: str = "",
            source_agent: str = "",
            starred: bool = False,
            pinned: bool = False,
            expires_at: float = 0.0,
            valid_from: float = 0.0,
            valid_to: float = 0.0,
            metadata: Optional[Dict[str, Any]] = None,
            created_at: Optional[float] = None) -> MemoryEntry:
        """添加一条记忆到存储并建立索引。

        v5.5.2 新增 expires_at 参数（TTL 过期时间戳，0=永不过期）。
        v5.5.6 新增 pinned 参数（置顶标记）。
        v5.7.6 新增 valid_from/valid_to 参数（bi-temporal 事实有效窗口，0=无边界）。
        v6.9.29 新增可选 created_at（保留导入对话原始创建时间戳，支持 0.0）。

        Args:
            content: 记忆内容文本。
            category: 分类标签，默认 "general"。
            tags: 自定义标签列表。
            privacy: 隐私级别，默认使用配置中的 default_privacy。
            importance: 重要程度，默认使用配置中的 default_importance。
            memory_type: 记忆类型，默认 MemoryType.TEXT。
            layer: 记忆层级，默认使用配置中的 default_layer。
            source_session: 来源会话 ID（可选）。
            source_agent: 来源 Agent 标识（可选）。
            starred: 是否星标收藏。
            pinned: 是否置顶（v5.5.6 新增）。
            expires_at: 过期时间戳（Unix epoch 秒），0 表示永不过期。
            metadata: 附加元数据字典。
            created_at: 可选原始创建时间戳（epoch 秒，允许 0.0；None 取当前时间）。

        Returns:
            MemoryEntry: 新创建的记忆条目。包含自动生成的 id、created_at、
            updated_at 等字段，调用方可直接通过 entry.id 获取新记忆的唯一标识。

        Example:
            entry = mf.add("今天开会讨论了 Q3 计划", category="work",
                           tags=["meeting", "planning"])
            print(entry.id)          # 自动生成的 UUID
            print(entry.created_at)  # 创建时间戳
        """
        # v6.9.27 (O12)：写路径密钥代际校验（多进程 rekey 后旧引擎 fail-closed）
        self._check_key_generation()
        # v5.5.8: 修复 falsy 枚举值被默认值覆盖的 bug
        # 之前用 `or` 导致 PrivacyLevel.NONE 等有效 falsy 值被 default 替换
        privacy = privacy if privacy is not None else self.config.default_privacy
        importance = importance if importance is not None else self.config.default_importance
        layer = layer if layer is not None else self.config.default_layer
        memory_type = memory_type if memory_type is not None else MemoryType.TEXT

        # v6.9.5 F3：expires_at / valid_from / valid_to 时间参数归一化。
        # 签名声明 epoch 秒（float），但 Agent 侧高频误传 ISO 字符串或
        # datetime 对象——旧实现直接 float() 抛裸 ValueError 栈。统一
        # 接受 float/int / datetime / ISO 字符串（含尾缀 Z），垃圾输入
        # 报可读 ValueError 而非栈。
        expires_at = _coerce_time(expires_at, "expires_at")
        valid_from = _coerce_time(valid_from, "valid_from")
        valid_to = _coerce_time(valid_to, "valid_to")

        # v5.6.2 安全修复：content 类型与长度校验
        if not isinstance(content, str):
            raise ValueError("content 必须是 str 类型")
        if not content.strip():
            raise ValueError("content 不能为空")
        _MAX_CONTENT_LENGTH = 1_000_000  # 1MB 字符上限
        if len(content) > _MAX_CONTENT_LENGTH:
            raise ValueError(f"content 超过最大长度限制（{_MAX_CONTENT_LENGTH} 字符）")
        # v6.6.3（M3）：清洗 lone surrogate（如 JSON 转义 \ud800）。JSON 规范
        # 允许该转义，json.loads 会产出含 lone surrogate 的 str，下游加密
        # 写路径 encrypt() 的 UTF-8 编码会抛未捕获 UnicodeEncodeError，
        # REST 侧表现为 500。真实内容不可能合法携带 lone surrogate——统一
        # 清洗为 U+FFFD（与 errors="replace" 同语义），全部接口受益。
        try:
            content.encode("utf-8")
        except UnicodeEncodeError:
            content = content.encode("utf-8", "surrogatepass").decode(
                "utf-8", errors="replace"
            )

        # v6.7.1 P3：多语种记忆对齐——add 时自动注入语种元数据
        # （metadata.lang，未显式指定时自动检测 zh/en/mixed）。跨语种
        # 事实可按 lang 归组/过滤；检测零成本（字符统计），失败不阻断。
        try:
            from mindforge.core.lang import detect_language
            if not (metadata and "lang" in metadata):
                if metadata is None:
                    metadata = {}
                else:
                    metadata = dict(metadata)
                metadata["lang"] = detect_language(content)
        except Exception as _lang_err:
            logger.debug("lang 检测失败（不阻断 add）: %s", _lang_err)

        entry = self._storage.add_memory(
            content=content,
            category=category,
            tags=tags,
            privacy=privacy,
            importance=importance,
            memory_type=memory_type,
            layer=layer,
            source_session=source_session,
            source_agent=source_agent,
            starred=starred,
            pinned=pinned,
            expires_at=expires_at,
            valid_from=valid_from,
            valid_to=valid_to,
            metadata=metadata,
            created_at=created_at,
        )

        self._index.index_memory(
            entry.id,
            content,
            metadata={"category": category, "tags": tags or [], "importance": importance.value if hasattr(importance, 'value') else str(importance)},
        )

        # v5.7.9：auto_extract_graph 开启时自动抽取实体/关系入图（失败不阻断主流程）
        if getattr(self.config, "auto_extract_graph", False):
            try:
                self.extract_graph(memory_id=entry.id, content=content)
            except Exception as _kg_auto_err:
                logger.warning("自动图谱抽取失败: %s", _kg_auto_err)

        return entry

    # ------------------------------------------------------------------
    # v5.7.9 知识图谱自动管道
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # v5.7.9 知识图谱自动管道
    # ------------------------------------------------------------------

    @property
    def _knowledge_graph(self):
        """惰性加载知识图谱（持久化 + 自动恢复内存态；v6.9.27 O10 收口装配器）"""
        return self._module_registry.get("knowledge_graph")

    def extract_graph(self, memory_id: str = "", content: str = "",
                      actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """显式触发知识图谱抽取（v5.7.9）。

        - memory_id 指定：从存储读取该记忆内容并抽取入图（STRICT 隐私跳过）；
        - content 非空且 memory_id 为空：对给定文本抽取（memory_id 置空）；
        - 两者均空：对全库记忆增量抽取（同进程防抖，不重复建关系）。
        """
        kg = self._knowledge_graph
        stats: Dict[str, Any] = {"entities_added": 0, "relations_added": 0, "memory_processed": 0}
        if memory_id:
            # v6.5.7：内部管线读取不触发 auto-expire——add 流程的自动
            # 建图会立即 get_memory，若条目带过去 expires_at 会被提前
            # 移入回收站（TTL 语义破坏：list_expired/purge_expired 全空）
            entry = (self._authorized_memory(memory_id, actor, session_id)
                     if actor else self._storage.get_memory(
                         memory_id, _auto_expire=False))
            if entry is None:
                raise ValueError(f"记忆不存在或无权访问: {memory_id}")
            if str(getattr(entry, "privacy", "")) in ("PrivacyLevel.STRICT", "STRICT"):
                return {**stats, "skipped": "strict_privacy", "memory_id": memory_id}
            entities, relations = kg.process_memory(memory_id, entry.content)
            stats["entities_added"] = len(entities)
            stats["relations_added"] = len(relations)
            stats["memory_processed"] = 1
            self._storage._add_audit("graph_extract", memory_id, "", "",
                                     "", {"note": "knowledge graph extract"})
        elif content:
            entities, relations = kg.process_memory("", content)
            stats["entities_added"] = len(entities)
            stats["relations_added"] = len(relations)
            stats["memory_processed"] = 1
        else:
            candidates = (self._authorized_memories(
                limit=10000, actor=actor, session_id=session_id) if actor
                else self._storage.list_memories(limit=10000))
            for m_entry in candidates:
                mid = m_entry.id
                mcontent = m_entry.content or ""
                try:
                    if str(getattr(m_entry, "privacy", "")) in ("PrivacyLevel.STRICT", "STRICT"):
                        continue
                    entities, relations = kg.process_memory(mid, mcontent)
                    stats["entities_added"] += len(entities)
                    stats["relations_added"] += len(relations)
                    stats["memory_processed"] += 1
                    if entities or relations:
                        self._storage._add_audit("graph_extract", mid, actor, session_id,
                                                 "", {"note": "knowledge graph bulk extract"})
                except Exception as _kg_row_err:
                    logger.warning("图谱批量抽取失败 memory=%s: %s", mid, _kg_row_err)
        return stats

    def _visible_graph_relations(self, actor: str = "",
                                 session_id: str = ""):
        if not actor:
            return list(self._knowledge_graph.relations.values())
        return [rel for rel in self._knowledge_graph.relations.values()
                if rel.memory_ids and all(
                    self._authorized_memory(mid, actor, session_id) is not None
                    for mid in rel.memory_ids)]

    def graph_stats(self, actor: str = "",
                    session_id: str = "") -> Dict[str, Any]:
        """知识图谱统计（v5.7.9，含持久化恢复）"""
        if not actor:
            return self._knowledge_graph.get_entity_stats()
        relations = self._visible_graph_relations(actor, session_id)
        entity_ids = {eid for rel in relations
                      for eid in (rel.from_entity, rel.to_entity)}
        by_type: Dict[str, int] = {}
        for rel in relations:
            by_type[rel.relation_type] = by_type.get(rel.relation_type, 0) + 1
        return {"total_entities": len(entity_ids),
                "total_relations": len(relations),
                "relation_types": by_type}

    def graph_related(self, entity: str, depth: int = 2, max_results: int = 20,
                      actor: str = "", session_id: str = "") -> List[Tuple[str, str, float]]:
        """查询与实体相关的实体（仅遍历当前调用者可见的关系）。"""
        from collections import deque
        kg = self._knowledge_graph
        start = next((e for e in kg.entities.values()
                      if e.name.lower() == entity.lower()), None)
        if start is None:
            return []
        relations = self._visible_graph_relations(actor, session_id)
        adjacency: Dict[str, List[Tuple[str, float]]] = {}
        for rel in relations:
            adjacency.setdefault(rel.from_entity, []).append(
                (rel.to_entity, float(rel.weight)))
            adjacency.setdefault(rel.to_entity, []).append(
                (rel.from_entity, float(rel.weight)))
        queue = deque([(start.id, 0, 1.0)])
        visited = {start.id}
        results = []
        while queue and len(results) < max(1, min(100, int(max_results))):
            eid, level, weight = queue.popleft()
            if level >= max(1, min(10, int(depth))):
                continue
            for next_id, rel_weight in adjacency.get(eid, []):
                if next_id in visited:
                    continue
                visited.add(next_id)
                next_entity = kg.entities.get(next_id)
                if next_entity is not None:
                    results.append((next_entity.name, next_entity.entity_type,
                                    weight * rel_weight))
                queue.append((next_id, level + 1, weight * rel_weight))
        return results

    def graph_path(self, from_name: str, to_name: str, max_depth: int = 3,
                   actor: str = "", session_id: str = "") -> Optional[Dict[str, Any]]:
        """查询两实体间路径（仅使用当前调用者可见的关系）。"""
        from collections import deque
        kg = self._knowledge_graph
        start = next((e for e in kg.entities.values()
                      if e.name.lower() == from_name.lower()), None)
        target = next((e for e in kg.entities.values()
                       if e.name.lower() == to_name.lower()), None)
        if start is None or target is None:
            return None
        adjacency: Dict[str, List[Tuple[str, str, float]]] = {}
        for rel in self._visible_graph_relations(actor, session_id):
            adjacency.setdefault(rel.from_entity, []).append(
                (rel.to_entity, rel.id, float(rel.weight)))
            adjacency.setdefault(rel.to_entity, []).append(
                (rel.from_entity, rel.id, float(rel.weight)))
        queue = deque([(start.id, [start.id], [], 1.0)])
        visited = {start.id}
        while queue:
            eid, entities, relations, weight = queue.popleft()
            if eid == target.id:
                return {"entities": [kg.entities[x].name for x in entities],
                        "relations": relations, "total_weight": weight}
            if len(entities) - 1 >= max(1, min(10, int(max_depth))):
                continue
            for next_id, rid, rel_weight in adjacency.get(eid, []):
                if next_id not in visited:
                    visited.add(next_id)
                    queue.append((next_id, entities + [next_id],
                                  relations + [rid], weight * rel_weight))
        return None

    def graph_entities(self, limit: int = 50, actor: str = "",
                       session_id: str = "") -> List[Dict[str, Any]]:
        """列出当前调用者可见的图谱实体。"""
        relations = self._visible_graph_relations(actor, session_id)
        visible_ids = {eid for rel in relations
                       for eid in (rel.from_entity, rel.to_entity)}
        out = []
        for eid, e in self._knowledge_graph.entities.items():
            if eid not in visible_ids:
                continue
            out.append({"id": e.id, "name": e.name, "entity_type": e.entity_type,
                        "created_at": e.created_at})
            if len(out) >= max(1, min(1000, int(limit))):
                break
        return out

    def export_graph(self, max_privacy: str = "INTERNAL", actor: str = "",
                     session_id: str = "") -> Dict[str, Any]:
        """导出知识图谱（v5.9.2 新增；v5.9.3 隐私过滤）

        返回节点（实体）与边（关系）的结构化 JSON，包含实体名/类型、
        关系类型/权重与关联记忆 ID；**不含记忆明文**，可用于外部可视化、
        审计与迁移。格式 schema 为 ``mindforge-knowledge-graph/1.0``。

        v5.9.3 安全加固（fail-closed）：新增 ``max_privacy`` 隐私过滤。
        边的来源隐私取其关联记忆隐私的最高档；超过 ``max_privacy`` 的边
        不导出，孤立节点一并裁剪。默认 ``INTERNAL``——即默认只导出
        PUBLIC/INTERNAL 来源的结构，STRICT/PRIVATE 记忆的实体关系
        结构不会随导出外泄。历史遗留无关联记忆的边（memory_ids 为空）
        无法判断来源，按兼容处理保留；调用方传 ``max_privacy="STRICT"``
        可导出全部。

        Args:
            max_privacy: 允许导出的最高隐私等级
                （PUBLIC/INTERNAL/PRIVATE/STRICT，默认 INTERNAL）。
        """
        kg = self._knowledge_graph
        import time as _t
        level_rank = {"PUBLIC": 0, "INTERNAL": 1, "PRIVATE": 2, "STRICT": 3}
        max_rank = level_rank.get(str(max_privacy).upper(), 1)

        # 收集全部边关联的记忆 ID，一次轻量查询隐私等级
        all_ids: List[str] = []
        for r in kg.relations.values():
            if r.memory_ids:
                all_ids.extend(r.memory_ids)
        priv_map = self._storage.memory_privacy_map(all_ids) if all_ids else {}

        def _edge_allowed(r) -> bool:
            if not r.memory_ids:
                return not actor
            if actor and any(self._authorized_memory(
                    mid, actor, session_id) is None for mid in r.memory_ids):
                return False
            mx = 1
            for mid in r.memory_ids:
                rank = level_rank.get(priv_map.get(mid, "INTERNAL"), 1)
                if rank > mx:
                    mx = rank
            return mx <= max_rank

        # v5.9.3：实体 id -> 名称映射（边输出 source_name/target_name，
        # 节点裁剪按实体 id 匹配——from_entity/to_entity 存的是实体 id）
        id2name = {eid: e.name for eid, e in kg.entities.items()}
        edges = [
            {
                "id": r.id,
                "source": r.from_entity,
                "source_name": id2name.get(r.from_entity, r.from_entity),
                "target": r.to_entity,
                "target_name": id2name.get(r.to_entity, r.to_entity),
                "type": r.relation_type,
                "weight": float(r.weight),
                "memory_ids": list(r.memory_ids),
            }
            for r in kg.relations.values()
            if _edge_allowed(r)
        ]
        # 裁剪孤立节点：仅保留出现在导出边中的实体
        edge_names = set()
        for e in edges:
            edge_names.add(e["source"])
            edge_names.add(e["target"])
        nodes = [
            {
                "id": e.id,
                "name": e.name,
                "type": e.entity_type,
                "description": e.description or "",
            }
            for e in kg.entities.values()
            if e.id in edge_names
        ]
        return {
            "schema": "mindforge-knowledge-graph/1.0",
            "generated_at": _t.time(),
            "max_privacy": str(max_privacy).upper(),
            "total_entities": len(nodes),
            "total_relations": len(edges),
            "nodes": nodes,
            "edges": edges,
        }

    def get(self, memory_id: str, actor: str = "", session_id: str = "") -> Optional[MemoryEntry]:
        """获取记忆"""
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return None
        # v5.6.2 安全修复：隐私访问控制
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok or not self._compression_summary_accessible(
                entry, actor, session_id):
            return None
        # v6.6.1 修复（缺陷 #2）：门面主读取路径不解密——encrypted=True
        # 时 mf.get(id) 返回 content=''（storage._row_to_entry 只回填
        # 密文字段），明文静默丢失且被 _memory_cache 放大；而 search 路径
        # 与 get_random_memories 都会解密，同一数据不同 API 行为不一致。
        # 在门面统一解密回填（decrypt_content 对未加密条目是恒等返回）。
        if getattr(entry, "encrypted", False) and not entry.content:
            entry.content = self._storage.decrypt_content(entry)
        return entry

    def search(self,
               query: str,
               max_results: int = 10,
               min_relevance: float = 0.3,
               categories: Optional[List[str]] = None,
               layers: Optional[List[MemoryLayer]] = None,
               agent_id: str = "",
               session_id: str = "",
               use_embedding: bool = True,
               explain: bool = False,
               expand_context: int = 0,
               time_anchor: Optional[str] = None) -> "RecallResult":
        """搜索记忆

        v5.4.5 新增 use_embedding 参数：
        - True（默认）：启用向量召回 + TF-IDF + Fuzzy 多路融合搜索
        - False：降级为 TF-IDF + Fuzzy 两路搜索（资源受限时使用）

        v6.5.2 新增 expand_context 参数（证据上下文窗口扩展）：
        - N>0：命中条目若带 ctxgrp:/ctxseq: 坐标 tags，按组拉取
          ±N 邻居轮填充 chunk.context_expansion（LoCoMo 评测验证：
          multi-hop 正确率 +27pt 的核心机制产品化）
        - 0（默认）：行为与旧版完全一致

        v6.5.7 新增 time_anchor 参数（六路检索的第 5 路时间锚）：
        - ISO 日期（"2023-05-06"）：query 中的相对时间词（yesterday/
          两周前）以此为锚换算绝对日期窗口，启用 temporal 召回路；
          同时 query 中的绝对日期直接成窗
        - None（默认）：仅 query 携带绝对日期时启用 temporal 路
          （相对词无锚降级，v6.5.5 同款安全语义）

        v6.3.0 新增 explain 参数（检索可解释性）：
        - True：每个返回的 MemoryChunk.score_breakdown 携带各召回路
          （tfidf/fts5/fuzzy/vector）原始分数、融合明细与最终胜出
          路径，用于检索质量调试与 CLI `search --explain`
        """
        # v5.4.8 P1 修复：query 类型检查，防止非字符串输入崩溃
        if query is None:
            query = ""
        elif not isinstance(query, str):
            query = str(query)
        if (isinstance(max_results, bool) or not isinstance(max_results, int)
                or max_results < 0):
            raise ValueError("max_results must be a non-negative integer")

        # 拉取候选后再做权限过滤时，不可见的高分结果不能占用调用方的
        # top-k 名额。逐步扩大候选窗口，直到填满可见结果或候选已耗尽。
        candidate_limit = max_results
        result = None
        entry_map = {}
        while True:
            result = self._query.search(
                query=query,
                max_results=candidate_limit,
                min_relevance=min_relevance,
                categories=categories,
                layers=layers,
                agent_id=agent_id,
                session_id=session_id,
                use_embedding=use_embedding,
                explain=explain,
                expand_context=expand_context,
                time_anchor=time_anchor,
                _update_access=False,
                _record_search=False,
            )
            mem_ids = [c.memory_id for c in result.chunks]
            entries = self._storage.get_memories_by_ids(mem_ids) if mem_ids else []
            entry_map = {e.id: e for e in entries if e is not None}
            visible = []
            for chunk in result.chunks:
                entry = entry_map.get(chunk.memory_id)
                if entry is None:
                    continue
                ok, _ = self.privacy_engine.check_access(entry, agent_id, session_id)
                if ok and self._compression_summary_accessible(
                        entry, agent_id, session_id):
                    visible.append(chunk)

            if (max_results == 0 or len(visible) >= max_results
                    or len(result.chunks) < candidate_limit):
                result.chunks = visible[:max_results]
                break
            candidate_limit *= 2

        # 只对最终返回的可访问条目更新访问统计，避免越权候选产生副作用。
        for chunk in result.chunks:
            entry = entry_map.get(chunk.memory_id)
            if entry is not None:
                self._storage._update_access(entry, agent_id, session_id)
        try:
            self._storage.record_search(query)
        except Exception:
            pass
        result.total_found = len(result.chunks)
        return result

    def search_multi(self, queries: Optional[List[str]],
                     per_query: int = 3,
                     max_results: int = 10,
                     expand_context: int = 0,
                     min_relevance: float = 0.3,
                     categories: Optional[List[str]] = None,
                     layers: Optional[List[str]] = None,
                     agent_id: str = "",
                     session_id: str = "",
                     use_embedding: bool = True,
                     explain: bool = False,
                     time_anchor: Optional[str] = None,
                     fusion_strategy: Optional[str] = None,
                     rrf_k: Optional[float] = None) -> "RecallResult":
        """多查询融合检索（v6.5.4；v6.9.28 支持可切换 RRF）

        各子查询独立检索（保留每条查询的词法锚点），按 memory_id
        去重合并。``fusion_strategy="legacy"``（本多查询入口默认，保持首见
        查询优先序契约）或 ``"rrf"``（标准 RRF ``sum_i w_i/(k+rank_i)`` 合并排序）。
        RRF 下 ``relevance_score``
        写入该 RRF 分值，并在 ``retrieval_meta`` 记录 ``fusion_strategy``、
        ``rrf_k`` 与每条的来源名次/贡献明细。单路 ``search`` 本身不变。

        用途：查询拆解 / 实体扩展 / 多视角召回等应用层策略的检索
        融合基座——拆解策略本身由调用方提供（LLM 或规则），本层只
        负责融合与去重，不引入任何模型调用。

        v6.5.4 实验背景（LoCoMo conv-26 cat2 多跳，199 问中的 37 问）：
        LLM 拆解与实体扩展两条 eval 层路径当日均证伪（高峰期拆解
        质量不可控 / 实体子查询无增益），本 API 作为中性基座保留，
        供后续 AdaptiveContextEngine 的两跳链检索使用。

        副作用契约：每条子查询按普通 search 记审计与访问统计
        （多查询=多次真实检索行为，如实记录）。
        """
        import time as _time
        start = _time.perf_counter()
        strategy, k_val = self._resolve_fusion_options(
            fusion_strategy, rrf_k, use_config_default=False)
        # v6.7.3 清理：empty 死赋值——_query_result_empty 全仓无定义
        # （hasattr 恒 False，空兜底由下方 queries 直判与 0queries
        # 策略标注承担），残留调用删除。
        if not queries:
            from mindforge.core.query import RecallResult as _RR
            return _RR(chunks=[], total_found=0,
                       query_time_ms=0.0,
                       strategy_used="multi:0queries",
                       token_estimate=0,
                       retrieval_meta={"fusion_strategy": strategy,
                                       "rrf_k": k_val})
        if strategy == "rrf":
            import copy as _copy
            named_lists: Dict[str, List[Any]] = {}
            for _i, q in enumerate(queries[:8]):  # 上限 8 条防御
                if not q:
                    continue
                res = self.search(
                    q, max_results=per_query,
                    min_relevance=min_relevance,
                    categories=categories, layers=layers,
                    agent_id=agent_id, session_id=session_id,
                    use_embedding=use_embedding, explain=explain,
                    expand_context=expand_context,
                    time_anchor=time_anchor)
                named_lists[str(len(named_lists))] = [
                    (ch.memory_id, ch) for ch in res.chunks]
            fused_items = reciprocal_rank_fusion(named_lists, k=k_val)
            merged = []
            for item in fused_items[:max_results]:
                if item.payload is None:
                    continue
                ch = _copy.copy(item.payload)
                ch.relevance_score = float(item.score)
                merged.append(ch)
            details = {
                str(item.item_id): {
                    "score": item.score,
                    "ranks": item.ranks,
                    "contributions": item.contributions,
                }
                for item in fused_items[:max_results]
            }
            elapsed = (_time.perf_counter() - start) * 1000
            from mindforge.core.query import RecallResult as _RR
            return _RR(
                chunks=merged,
                total_found=len(merged),
                query_time_ms=round(elapsed, 2),
                strategy_used=f"multi:{len(queries)}queries+rrf",
                token_estimate=sum(len(c.content) for c in merged) // 4,
                retrieval_meta={"fusion_strategy": strategy,
                                "rrf_k": k_val,
                                "fusion_details": details})

        merged = []
        seen = set()
        for _i, q in enumerate(queries[:8]):  # 上限 8 条防御
            if not q:
                continue
            res = self.search(
                q, max_results=per_query,
                min_relevance=min_relevance,
                categories=categories, layers=layers,
                agent_id=agent_id, session_id=session_id,
                use_embedding=use_embedding, explain=explain,
                expand_context=expand_context,
                time_anchor=time_anchor)
            for ch in res.chunks:
                if ch.memory_id not in seen:
                    seen.add(ch.memory_id)
                    merged.append(ch)
        merged = merged[:max_results]
        elapsed = (_time.perf_counter() - start) * 1000
        from mindforge.core.query import RecallResult as _RR
        return _RR(
            chunks=merged,
            total_found=len(merged),
            query_time_ms=round(elapsed, 2),
            strategy_used=f"multi:{len(queries)}queries",
            token_estimate=sum(len(c.content) for c in merged) // 4,
            retrieval_meta={"fusion_strategy": strategy, "rrf_k": k_val})

    # ------------------------------------------------------------------
    # v6.6.3 检索增强：链式两跳检索 / 宽泛问句召回入口
    # ------------------------------------------------------------------

    def search_chain(self, queries: Optional[List[str]],
                     per_hop: int = 3,
                     max_results: int = 10,
                     min_relevance: float = 0.3,
                     categories: Optional[List[str]] = None,
                     layers: Optional[List[str]] = None,
                     agent_id: str = "",
                     session_id: str = "",
                     use_embedding: bool = True,
                     max_injected_entities: int = 5,
                     expand_context: int = 0,
                     time_anchor: Optional[str] = None,
                     ) -> "RecallResult":
        """链式两跳检索（v6.6.3 检索增强）。

        与 search_multi 的本质区别：子查询之间交换产物——
        hop1 子查询先检索，从返回的 top chunks 里抽实体（KG 规则
        抽取，零 LLM），实体注入后续子查询再检索，最后与 hop1
        证据融合去重。这是 multi-hop 桶 25.2% 的结构性修复：
        「用户在哪里工作然后和谁共事」的第二跳需要第一跳结果里的
        实体（公司名）作为检索锚，并行融合给不了。

        降级语义：
        - queries 为空 → 空结果；
        - hop1 无召回或抽不到实体 → 退回 search_multi 并行融合；
        - KG 不可用 → 用 hop1 chunks 原文尾部词作锚（仍有链式效果）。

        v6.9.0：`expand_context` / `time_anchor` 透传到每一跳与融合
        基座——链式检索此前丢上下文窗口与时间锚，接入 LoCoMo 装配层
        后第二跳证据无法带日期前缀，时序题与多跳题在同一管道里口径
        不一致。

        Returns:
            RecallResult，strategy_used 形如 "chain:2hops".
        """
        import time as _time
        start = _time.perf_counter()
        from mindforge.core.query import RecallResult as _RR

        if not queries:
            return _RR(chunks=[], total_found=0, query_time_ms=0.0,
                       strategy_used="chain:0queries", token_estimate=0)
        if len(queries) == 1:
            return self.search_multi(queries, per_query=per_hop,
                                     max_results=max_results,
                                     min_relevance=min_relevance,
                                     categories=categories, layers=layers,
                                     agent_id=agent_id,
                                     session_id=session_id,
                                     use_embedding=use_embedding,
                                     expand_context=expand_context,
                                     time_anchor=time_anchor)

        hop1 = self.search(queries[0], max_results=per_hop,
                           min_relevance=min_relevance,
                           categories=categories, layers=layers,
                           agent_id=agent_id, session_id=session_id,
                           use_embedding=use_embedding,
                           expand_context=expand_context,
                           time_anchor=time_anchor)
        hop1_chunks = hop1.chunks
        if not hop1_chunks:
            return self.search_multi(queries[1:], per_query=per_hop,
                                     max_results=max_results,
                                     min_relevance=min_relevance,
                                     categories=categories, layers=layers,
                                     agent_id=agent_id,
                                     session_id=session_id,
                                     use_embedding=use_embedding,
                                     expand_context=expand_context,
                                     time_anchor=time_anchor)

        # 从 hop1 证据抽实体（KG 规则抽取；失败则用 chunk 尾部词兜底）
        anchors: List[str] = []
        try:
            kg = self._knowledge_graph
            texts = " ".join(c.content for c in hop1_chunks)
            for name, _etype in kg.extract_entities(texts):
                if name and name not in anchors:
                    anchors.append(name)
                if len(anchors) >= max_injected_entities:
                    break
        except Exception:
            anchors = []
        if not anchors:
            for c in hop1_chunks:
                tail = " ".join(c.content.split()[-3:])
                if tail and tail not in anchors:
                    anchors.append(tail)
                if len(anchors) >= max_injected_entities:
                    break

        hop2_queries = [f"{tpl} {a}" for tpl in queries[1:] for a in anchors]
        if not hop2_queries:
            hop2_queries = list(queries[1:])
        fused = self.search_multi(
            [queries[0]] + hop2_queries[:8],
            per_query=per_hop, max_results=max_results,
            min_relevance=min_relevance, categories=categories,
            layers=layers, agent_id=agent_id, session_id=session_id,
            use_embedding=use_embedding,
            expand_context=expand_context, time_anchor=time_anchor)
        # strategy 语义如实标注为链式
        elapsed = (_time.perf_counter() - start) * 1000
        return _RR(
            chunks=fused.chunks,
            total_found=fused.total_found,
            query_time_ms=round(elapsed, 2),
            strategy_used="chain:2hops",
            token_estimate=sum(len(c.content) for c in fused.chunks) // 4)

    def search_two_hop(self, query: str,
                       per_hop: int = 3,
                       max_results: int = 10,
                       min_relevance: float = 0.3,
                       **kwargs) -> "RecallResult":
        """两跳问句一站式入口（v6.6.3 检索增强）。

        内部先做规则拆解（decompose_two_hop，零 LLM）：识别出
        「X 然后 Y」式两跳问句则走 search_chain 链式检索；识别不出
        则原样普通 search（安全降级，行为与 v6.6.2 完全一致）。
        """
        from mindforge.core.query import decompose_two_hop
        parts = decompose_two_hop(query)
        if not parts:
            return self.search(query, max_results=max_results,
                               min_relevance=min_relevance, **kwargs)
        return self.search_chain(parts, per_hop=per_hop,
                                 max_results=max_results,
                                 min_relevance=min_relevance, **kwargs)

    def _plugin_autoload_enabled(self) -> bool:
        """v6.9.27 (O22)：判定初始化阶段是否自动加载插件。

        优先级：``MINDFORGE_PLUGIN_AUTOLOAD`` 环境变量 > 配置项
        ``config.auto_load_plugins``（默认 True）。
        """
        env = os.environ.get("MINDFORGE_PLUGIN_AUTOLOAD", "").strip().lower()
        if env in ("0", "false", "no", "off"):
            return False
        if env in ("1", "true", "yes", "on"):
            return True
        return bool(getattr(self.config, "auto_load_plugins", True))

    def load_plugins(self, force: bool = False,
                     extra_dirs: Optional[List[Path]] = None):
        """显式加载插件并缓存词表（v6.9.27 O7/O22）。

        加载内置官方插件（builtin/）与用户插件目录（``MINDFORGE_PLUGINS_DIR``
        或 ``~/.mindforge/plugins``），把注入的同义词/缩写写入实例缓存。
        默认在引擎初始化阶段自动调用一次；检索热路径只读缓存，不再隐式
        执行 ``exec_module``。单个插件失败由 loader 隔离记录到 ``errors``，
        整体异常也不影响宿主引擎。

        Args:
            force: True 时忽略已有加载结果强制重新加载（如运行期新装插件后）。
            extra_dirs: 可选额外插件目录列表。

        Returns:
            loader.PluginRegistry 实例（含 loaded / errors / expansion_vocab()）。
        """
        with self._plugin_load_lock:
            if (self._plugin_registry is not None and not force
                    and extra_dirs is None):
                if self._plugin_vocab_cache is None:
                    syn, ab = self._plugin_registry.expansion_vocab()
                    self._plugin_vocab_cache = (syn, ab) if (syn or ab) else (None, None)
                return self._plugin_registry
            from mindforge.plugins.loader import PluginRegistry, load_plugins as _lp
            try:
                bus = self._module_registry.get("event_bus")
                reg = _lp(bus=bus, extra_dirs=extra_dirs)
                syn, ab = reg.expansion_vocab()
                vocab = (syn, ab) if (syn or ab) else (None, None)
            except Exception as e:  # noqa: BLE001 —— 插件边界，宿主优先
                logger.warning("load_plugins 整体异常已隔离: %s", e)
                reg = PluginRegistry()
                reg.errors.append(f"load_plugins host error: {type(e).__name__}: {e}")
                vocab = (None, None)
            self._plugin_registry = reg
            self._plugin_vocab_cache = vocab
            return reg

    def _plugin_expansion_vocab(self):
        """v6.9.27 (O22)：检索热路径只读插件词表缓存，绝不触发插件加载/exec。

        插件在 ``__init__``（受 ``auto_load_plugins`` / ``MINDFORGE_PLUGIN_AUTOLOAD``
        控制）或显式 ``mf.load_plugins()`` 阶段加载一次并缓存；本方法只返回
        已缓存的 ``(extra_synonyms, extra_abbr)``（同一缓存元组保持对象 identity），
        任何未加载/无词表情形返回 ``(None, None)``，不影响检索主路径。
        """
        cached = getattr(self, "_plugin_vocab_cache", None)
        if cached is None:
            cached = (None, None)
            self._plugin_vocab_cache = cached
        return cached

    def search_broad(self, query: str,
                     max_results: int = 10,
                     min_relevance: float = 0.3,
                     expand_context: int = 2,
                     fusion_strategy: Optional[str] = None,
                     rrf_k: Optional[float] = None,
                     **kwargs) -> "RecallResult":
        """宽泛问句（open-domain）召回入口（v6.6.3 检索增强）。

        LoCoMo open-domain 桶 acc 仅 10.4%：问句宽泛、无显式实体/时间
        锚，四路词面命中天然吃亏。本入口三件套：
        1. 常规检索先跑（对齐既有行为）；
        2. 召回不足（< max_results/2）时触发查询扩展（QueryExpander
           同义词/上位词泛化，零 LLM）+ search_multi 并行融合；
        3. 融合后仍不足时按 expand_context 拉取候选邻居坐标上下文。

        ``fusion_strategy`` / ``rrf_k``（v6.9.28）：多路扩展子查询合并
        默认 ``"rrf"``（标准 RRF 排名融合），可显式切 ``"legacy"``。内部调用
        ``search_multi`` 时显式传入解析后的策略，不受多查询默认 legacy 影响。
        单路 ``search`` 内部融合不变；``retrieval_meta`` 记录实际使用的
        ``fusion_strategy``、``rrf_k`` 与 ``fusion_applied``。只有真正经
        ``search_multi`` RRF 合并返回的结果标 ``fusion_strategy="rrf"`` 且
        ``fusion_applied=True``；非空单路原结果标 ``fusion_strategy="single"``
        且 ``fusion_applied=False``（空结果集无排序可误导，保留请求策略名
        以兼容既有默认契约，仍标 ``fusion_applied=False``）。
        """
        strategy, k_val = self._resolve_fusion_options(fusion_strategy, rrf_k)
        res = self.search(query, max_results=max_results,
                          min_relevance=min_relevance,
                          expand_context=expand_context, **kwargs)

        def _single_meta() -> Dict[str, Any]:
            meta = dict(res.retrieval_meta or {})
            meta["rrf_k"] = k_val
            meta["fusion_applied"] = False
            meta["fusion_strategy"] = strategy if not res.chunks else "single"
            return meta

        if res.chunks and len(res.chunks) >= max_results // 2:
            res.retrieval_meta = _single_meta()
            return res

        # 召回不足 → 查询扩展 + 并行融合
        rewrites: List[str] = []
        try:
            query_expander_cls = self._mod("query_expander_cls")
            _ps, _pa = self._plugin_expansion_vocab()
            exp = query_expander_cls(
                extra_synonyms=_ps or None, extra_abbr=_pa or None).expand(query)
            rewrites = list(exp.rewrites or [])
            if not rewrites and exp.expanded_terms:
                rewrites = [f"{query} {t}" for t in exp.expanded_terms[:4]]
        except Exception:
            rewrites = []
        if rewrites:
            fused = self.search_multi([query] + rewrites[:5],
                                      per_query=3, max_results=max_results,
                                      min_relevance=min_relevance,
                                      expand_context=expand_context,
                                      fusion_strategy=strategy,
                                      rrf_k=k_val,
                                      **kwargs)
            fused.retrieval_meta = dict(fused.retrieval_meta or {})
            if strategy == "rrf" and fused.chunks and len(fused.chunks) >= len(res.chunks):
                fused.retrieval_meta["fusion_strategy"] = "rrf"
                fused.retrieval_meta["rrf_k"] = k_val
                fused.retrieval_meta["fusion_applied"] = True
                return fused
            if len(fused.chunks) > len(res.chunks):
                fused.retrieval_meta.setdefault("fusion_strategy", strategy)
                fused.retrieval_meta["rrf_k"] = k_val
                fused.retrieval_meta["fusion_applied"] = False
                return fused
        res.retrieval_meta = _single_meta()
        return res

    def search_temporal(self, query: str,
                        max_results: int = 10,
                        min_relevance: float = 0.3,
                        expand_context: int = 2,
                        time_anchor: Optional[str] = None,
                        iterations: int = 2,
                        **kwargs) -> "RecallResult":
        """时序问题迭代检索（v6.9.0 装配层能力）。

        时序桶的真实缺口有两层：检索窗口（相对时间未换算、证据未进
        上下文）与生成侧换算。本入口只解决第一层，做法：

        1. 首轮普通检索（`search` 内部已应用 bi-temporal `_fact_current`
           过滤——已作废 / 尚未生效事实不会进入任何一轮候选）；
        2. 用 `time_anchor` 把 query 里的相对时间词归一化为绝对日期
           （`_normalize_temporal`），有变化则作为第二轮子查询；
        3. 从首轮 top chunks 的 `ctxdate:` 坐标提取候选日期，拼入
           后续子查询（迭代感知：让日期从证据回流到查询）；
        4. 各轮按 memory_id 去重合并，按相关度降序截断。

        `iterations<=1` 时与普通 `search` 完全一致（安全降级）。
        """
        import time as _time
        from mindforge.core.query import (RecallResult as _RR,
                                          _normalize_temporal)
        start = _time.perf_counter()
        first = self.search(query, max_results=max_results,
                            min_relevance=min_relevance,
                            expand_context=expand_context,
                            time_anchor=time_anchor, **kwargs)
        if iterations <= 1:
            return first

        variants: List[str] = []
        if time_anchor:
            normalized = _normalize_temporal(query, time_anchor)
            if normalized and normalized != query:
                variants.append(normalized)

        dates: List[str] = []
        for chunk in first.chunks[:5]:
            for tag in (chunk.tags or []):
                if tag.startswith("ctxdate:"):
                    d = tag[8:].strip()
                    if d and d not in dates:
                        dates.append(d)
        for d in dates[:3]:
            variants.append(f"{query} {d}")

        if not variants:
            return first

        merged = []
        seen = set()
        for q in [query] + variants:
            sub = self.search(q, max_results=max_results,
                              min_relevance=min_relevance,
                              expand_context=expand_context,
                              time_anchor=time_anchor, **kwargs)
            for ch in sub.chunks:
                if ch.memory_id not in seen:
                    seen.add(ch.memory_id)
                    merged.append(ch)
        merged.sort(key=lambda c: -(c.relevance_score or 0.0))
        merged = merged[:max_results]
        elapsed = (_time.perf_counter() - start) * 1000
        return _RR(
            chunks=merged,
            total_found=len(merged),
            query_time_ms=round(elapsed, 2),
            strategy_used=f"temporal:iter{1 + len(variants)}",
            token_estimate=sum(len(c.content) for c in merged) // 4)

    def rebuild_embeddings(self, batch_size: int = 100,
                           incremental: bool = True) -> dict:
        """重建/增量构建嵌入向量（v5.4.5 新增，v5.4.6 增量模式）

        v5.4.6 改进：默认 incremental=True，只处理缺失嵌入的记忆。
        add_memory 时已自动生成嵌入，此方法仅补全缺失项。
        全量重建（模型升级后）设 incremental=False。

        Args:
            batch_size: 批量编码大小
            incremental: True=只处理缺失项（默认），False=全量重建

        Returns:
            {success, total, embedded, skipped, errors, mode}
        """
        return self._storage.rebuild_embeddings(batch_size=batch_size,
                                                  incremental=incremental)

    def get_embedding_status(self) -> dict:
        """获取嵌入向量状态（v5.4.5 新增，v5.4.7 修复）

        v5.4.7 修复：即使 embedding engine 不可用，也查询 DB 返回实际向量数量，
        让用户知道历史向量是否存在。

        Returns:
            {available, model_name, dimension, embedding_count}
        """
        # 无论 engine 是否可用，都查询 DB 中实际向量数量
        conn = self._storage._get_conn()
        row = conn.execute(
            "SELECT COUNT(*) FROM memory_embeddings"
        ).fetchone()
        count = row[0] if row else 0

        engine = self._storage.embedding_engine
        if engine is None or not engine.is_available:
            return {
                "available": False,
                "model_name": "",
                "dimension": 0,
                "embedding_count": count,
            }
        return {
            "available": True,
            "model_name": engine.model_name,
            "dimension": engine.dimension,
            "embedding_count": count,
        }

    def list(self,
             category: Optional[str] = None,
             layer: Optional[MemoryLayer] = None,
             starred: Optional[bool] = None,
             pinned: Optional[bool] = None,
             created_after: Optional[float] = None,
             created_before: Optional[float] = None,
             limit: int = 50,
             offset: int = 0,
             sort_by: str = "created_at",
             sort_order: str = "desc",
             actor: str = "",
             session_id: str = "") -> List[MemoryEntry]:
        """列出记忆

        v5.5.6 新增 pinned 参数（置顶筛选）。

        F1 修复（隐私过滤统一守卫）：新增 ``actor`` / ``session_id``。
        - 传了 ``actor``：逐条走 PrivacyEngine.check_access 过滤，越权条目直接剔除
        - 未传 ``actor``：不过滤，保持内部模块（decay/evolution/integrator）与
          CLI 本地调用的既有语义不变
        对外入口（REST API / MCP / GenericAPIAdapter）必须显式传 actor。
        """
        entries = self._storage.list_memories(
            category=category,
            layer=layer,
            starred=starred,
            pinned=pinned,
            created_after=created_after,
            created_before=created_before,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        return self._filter_by_privacy(entries, actor, session_id)

    def _filter_by_privacy(self, entries: List[Any], actor: str,
                           session_id: str = "") -> List[Any]:
        """F1：按隐私引擎过滤条目

        - ``actor`` 为空 → 原样返回（兼容内部调用）
        - 隐私引擎异常 → fail-closed，剔除该条目（绝不因异常而放行）
        """
        if not actor or not entries:
            return entries
        engine = self.privacy_engine
        allowed: List[Any] = []
        for entry in entries:
            try:
                ok, _reason = engine.check_access(entry, actor, session_id)
            except Exception:
                ok = False  # fail-closed：检查失败即视为无权访问
            if ok and self._compression_summary_accessible(
                    entry, actor, session_id):
                allowed.append(entry)
        return allowed

    def _authorized_memory(self, memory_id: str, actor: str = "",
                           session_id: str = ""):
        """Return a memory only when the caller may access it."""
        return self.get(memory_id, actor=actor, session_id=session_id)

    def _can_change_shared_memory(self, memory_id: str, actor: str = "",
                                  session_id: str = "") -> bool:
        """共享冲突变更权：可读之后，还须所有者或显式写授权。"""
        actor = str(actor or "").strip()
        session_id = str(session_id or "").strip()
        if not actor:
            return False
        entry = self._authorized_memory(memory_id, actor, session_id)
        if entry is None:
            return False

        metadata = getattr(entry, "metadata", None)
        meta_owner = metadata.get("owner", "") if isinstance(metadata, dict) else ""
        owners = {
            str(getattr(entry, "source_agent", "") or "").strip(),
            str(meta_owner or "").strip(),
        }
        owners.discard("")
        if actor in owners:
            return True

        # PRIVATE/STRICT 的显式 write 授权属于共享写权限；read 授权不能
        # 被提升为冲突解决/关闭权限。
        try:
            import time as _time
            row = self._storage._get_conn().execute(
                "SELECT 1 FROM access_grants"
                " WHERE memory_id = ? AND grantee = ?"
                " AND LOWER(access_level) IN ('write', 'read_write', 'admin', '*')"
                " AND (expires_at IS NULL OR expires_at <= 0 OR expires_at > ?)"
                " LIMIT 1",
                (memory_id, actor, _time.time()),
            ).fetchone()
            if row is not None:
                return True
        except Exception as _grant_err:
            logger.debug("共享写授权检查失败: %s", _grant_err)

        # 联邦共享以 ACL write 为准；read-only 共享或默认拒绝均不能变更。
        try:
            peer_trust = None
            federated = getattr(self, "_federated", None)
            peer = (getattr(federated, "peers", None) or {}).get(actor)
            if peer is not None:
                peer_trust = getattr(peer, "trust_level", None)
            decision = self.federated_acl.check_access(
                peer_id=actor,
                memory_id=memory_id,
                operation="write",
                peer_trust=peer_trust,
                memory_category=getattr(entry, "category", None),
                memory_tags=list(getattr(entry, "tags", None) or []),
            )
            return bool(decision and decision.get("allowed"))
        except Exception as _acl_err:
            logger.debug("共享 ACL 写权限检查失败: %s", _acl_err)
            return False

    def _authorized_trashed_memory(self, memory_id: str, actor: str = "",
                                   session_id: str = "") -> bool:
        if not self._storage.is_in_trash(memory_id):
            return False
        if not actor:
            return True
        row = self._storage._get_conn().execute(
            "SELECT * FROM memories WHERE id = ? AND category = 'trash'",
            (memory_id,)).fetchone()
        if row is None:
            return False
        entry = self._storage._row_to_entry(row)
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        return ok

    def _compression_summary_accessible(self, entry, actor: str = "",
                                        session_id: str = "") -> bool:
        """历史压缩摘要按源所有权链路兜底，不信任摘要自身的旧隐私值。

        旧版本把 PRIVATE 源复制到默认 INTERNAL 摘要；同会话跨 actor 仍可
        读到摘要。这里要求显式身份必须能读取全部源，源缺失/映射损坏时
        fail-closed。本机无身份调用保持原有管理语义。
        """
        metadata = getattr(entry, "metadata", None)
        if not isinstance(metadata, dict) or not metadata.get("is_compression_summary"):
            return True
        if not actor and not session_id:
            return True
        cluster_id = metadata.get("cluster_id")
        if not cluster_id:
            return False
        try:
            row = self._storage._get_conn().execute(
                "SELECT source_ids FROM compressions WHERE cluster_id = ?",
                (cluster_id,)).fetchone()
            source_ids = json.loads(row[0]) if row else []
        except Exception:
            return False
        if not isinstance(source_ids, list) or not source_ids:
            return False
        return all(self._authorized_memory(mid, actor, session_id) is not None
                   for mid in source_ids)

    def _authorized_memories(self, category: Optional[str] = None,
                             limit: int = 10000, actor: str = "",
                             session_id: str = "") -> List[Any]:
        """Page through storage before filtering so private rows do not consume the limit."""
        allowed: List[Any] = []
        offset = 0
        target = max(1, int(limit))
        while len(allowed) < target:
            rows = self._storage.list_memories(
                category=category, limit=500, offset=offset,
                sort_by="created_at", sort_order="asc")
            if not rows:
                break
            offset += len(rows)
            allowed.extend(self._filter_by_privacy(rows, actor, session_id))
        return allowed[:target]

    def star(self, memory_id: str, actor: str = "", session_id: str = "") -> bool:
        """收藏记忆（加星标）"""
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return False
        return self._storage.update_memory(
            entry_id=memory_id,
            starred=True,
            actor=actor,
            session_id=session_id,
        )

    def unstar(self, memory_id: str, actor: str = "", session_id: str = "") -> bool:
        """取消收藏（取消星标）"""
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return False
        return self._storage.update_memory(
            entry_id=memory_id,
            starred=False,
            actor=actor,
            session_id=session_id,
        )

    def update(self,
               memory_id: str,
               content: Optional[str] = None,
               category: Optional[str] = None,
               tags: Optional[List[str]] = None,
               privacy: Optional[PrivacyLevel] = None,
               importance: Optional[Importance] = None,
               layer: Optional[MemoryLayer] = None,
               starred: Optional[bool] = None,
               pinned: Optional[bool] = None,
               metadata: Optional[Dict[str, Any]] = None,
               valid_from: Optional[float] = None,
               valid_to: Optional[float] = None,
               actor: str = "",
               session_id: str = "") -> bool:
        """更新记忆

        v5.5.6 新增 pinned 参数。
        v5.7.6 新增 valid_from/valid_to 参数（bi-temporal 事实有效窗口）。
        """
        self._check_key_generation()
        # v6.9.5 F3：时间参数归一化（接受 datetime / ISO 字符串）。
        # None = 不修改该字段，保持原语义；仅对显式传入值做归一化。
        if valid_from is not None:
            valid_from = _coerce_time(valid_from, "valid_from")
        if valid_to is not None:
            valid_to = _coerce_time(valid_to, "valid_to")
        # v5.6.2 安全修复：隐私访问控制
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False

        success = self._storage.update_memory(
            entry_id=memory_id,
            content=content,
            category=category,
            tags=tags,
            privacy=privacy,
            importance=importance,
            layer=layer,
            starred=starred,
            pinned=pinned,
            metadata=metadata,
            valid_from=valid_from,
            valid_to=valid_to,
            actor=actor,
            session_id=session_id,
        )

        if success:
            # v5.5.1 fix: 从存储层获取最新记忆以重建完整索引元数据
            try:
                updated_entry = self._storage.get_memory(memory_id, actor, session_id)
                if updated_entry:
                    idx_content = content or updated_entry.content
                    idx_meta = {
                        "category": updated_entry.category,
                        "tags": updated_entry.tags or [],
                        "importance": updated_entry.importance.value if hasattr(updated_entry.importance, 'value') else str(updated_entry.importance),
                    }
                    self._index.index_memory(memory_id, idx_content, metadata=idx_meta)
                    # v6.6.2（B-3）：UPDATE 改内容不改 rowid，FTS df 剪枝
                    # 缓存以 max(rowid) 为失效标记无法感知，必须显式失活，
                    # 否则 stale df 会把目标词误剪导致 FTS 路丢文档。
                    if hasattr(self._index, "invalidate_fts_vocab_cache"):
                        self._index.invalidate_fts_vocab_cache()
            except Exception as e:
                logger.warning("Failed to re-index memory %s after update: %s", memory_id, e)

        return success

    def supersede(self,
                  entry_id: str,
                  content: str,
                  category: Optional[str] = None,
                  tags: Optional[List[str]] = None,
                  privacy: Optional[PrivacyLevel] = None,
                  importance: Optional[Importance] = None,
                  layer: Optional[MemoryLayer] = None,
                  metadata: Optional[Dict[str, Any]] = None,
                  actor: str = "",
                  session_id: str = "",
                  valid_from: Optional[float] = None) -> Optional[str]:
        """Bi-temporal 事实取代（v5.7.6 新增）

        关闭旧事实的有效窗口并创建新事实（旧版本保留在版本历史中），
        返回新记忆 id；旧记忆不存在或无权限时返回 None。
        """
        # v6.9.5 F3：时间参数归一化（None = 使用存储层默认语义，不改动）
        if valid_from is not None:
            valid_from = _coerce_time(valid_from, "valid_from")
        old = self._storage.get_memory(entry_id, actor, session_id)
        if old is None:
            return None
        ok, _reason = self.privacy_engine.check_access(old, actor, session_id)
        if not ok:
            return None
        new_id = self._storage.supersede(
            entry_id=entry_id,
            content=content,
            category=category,
            tags=tags,
            privacy=privacy,
            importance=importance,
            layer=layer,
            metadata=metadata,
            actor=actor,
            session_id=session_id,
            valid_from=valid_from,
        )
        if new_id:
            try:
                self._index.index_memory(
                    new_id,
                    content,
                    metadata={"category": category or (old.category if old else "general"),
                              "tags": tags or (old.tags if old else []),
                              "importance": (importance.value if hasattr(importance, 'value') else
                                              (old.importance.value if old and hasattr(old.importance, 'value') else "MEDIUM"))},
                )
            except Exception as e:
                logger.warning("supersede 新记忆 %s 建索引失败: %s", new_id, e)
        return new_id

    def valid_at(self,
                 timestamp: Optional[float] = None,
                 category: Optional[str] = None,
                 limit: int = 50,
                 actor: str = "",
                 session_id: str = "") -> List[MemoryEntry]:
        """按事实有效时间查询（Bi-temporal as-of，v5.7.6 新增）

        返回在 timestamp（默认当前时间）处于有效窗口的记忆，并执行隐私过滤。
        """
        entries = self._storage.valid_at(timestamp=timestamp, category=category, limit=limit)
        return self._filter_by_privacy(entries, actor, session_id)

    def gdpr_report(self) -> Dict[str, Any]:
        """GDPR 数据合规报告（v5.7.6 新增）"""
        return self._storage.gdpr_report()

    def gdpr_export_all(self) -> Dict[str, Any]:
        """导出全部个人数据（数据可携权，v5.7.6 新增）"""
        return self._storage.gdpr_export_all()

    def gdpr_erase_all(self, backup: bool = True, actor: str = "gdpr_erase",
                       force: bool = False) -> Dict[str, Any]:
        """删除权（被遗忘权）实现（v5.7.6 新增，不可逆）。

        v6.9.27：新增 force 透传——默认备份/密钥副本失败即中止删除，
        仅显式 force=True 时允许跳过备份失败继续删除。
        """
        key_file = getattr(self.config, "key_file", None) or None
        return self._storage.gdpr_erase_all(backup=backup, actor=actor,
                                            key_file=key_file, force=force)

    # ===== Agent 记忆治理（v5.7.7 新增）=====

    def agent_pin(self, memory_id: str, importance: Optional[str] = None,
                  actor: str = "", session_id: str = "") -> bool:
        """Agent 自主标记关键记忆：置顶冻结衰减 + 重置遗忘分 + 可选提升重要度"""
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False
        return self._storage.agent_pin(memory_id, importance, actor, session_id)

    def agent_forget(self, memory_id: str, reason: str = "",
                     actor: str = "", session_id: str = "") -> bool:
        """Agent 自主遗忘：软删除移入回收站（可恢复），记录原因"""
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False
        success = self._storage.agent_forget(memory_id, reason, actor, session_id)
        if success:
            self._index.remove_memory(memory_id)
        return success

    def agent_decay_boost(self, memory_id: str, amount: float = 1.0,
                          actor: str = "", session_id: str = "") -> bool:
        """Agent 标记「这条不再重要」：加速遗忘（提升 forgetting_score）"""
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False
        return self._storage.boost_forgetting(memory_id, amount, actor, session_id)

    def expire_memory(self, memory_id: str, actor: str = "",
                      session_id: str = "") -> bool:
        """显式关闭事实有效窗口（Bi-temporal 失效，v5.7.7）"""
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False
        return self._storage.expire_memory(memory_id, actor, session_id)

    def reconcile_conflicts(self, memory_ids: Optional[List[str]] = None,
                            auto: bool = True, actor: str = "",
                            session_id: str = "") -> Dict[str, Any]:
        """冲突自动调和（Bi-temporal 版，v5.7.7 新增）

        keep_newer / keep_higher_importance 自动关闭旧事实有效窗口；
        merge / review_needed 归入 needs_review 供人工确认。
        """
        if actor:
            requested = (list(memory_ids) if memory_ids is not None else
                         [entry.id for entry in self._authorized_memories(
                             limit=10000, actor=actor, session_id=session_id)])
            memory_ids = [mid for mid in requested
                          if self._can_change_shared_memory(
                              mid, actor, session_id)]
            if not memory_ids:
                return {"reconciled": [], "needs_review": []}
        return self._storage.reconcile_conflicts(memory_ids, auto)

    def connector_ingest(self, connector: str, source: str, **kwargs) -> Dict[str, Any]:
        """通过连接器框架导入数据（v5.7.7 新增）

        Args:
            connector: 连接器名（json / csv / markdown / file / url）
            source: 数据源（文件路径或 URL）
        """
        conn_mod = self._mod("connectors_module")
        cls = conn_mod.get_connector(connector)
        if cls is None:
            raise ValueError(
                f"未知连接器: {connector}（可用: {', '.join(conn_mod.list_connector_names())}）")
        allow_external = kwargs.pop("allow_external_paths", False)
        token = conn_mod._allow_external_paths.set(bool(allow_external))
        try:
            result = cls().ingest(self, source, **kwargs)
        finally:
            conn_mod._allow_external_paths.reset(token)
        self._storage._add_audit("connector_ingest", "", "connector", "", "",
                                 details={"connector": connector, "source": str(source)[:300],
                                          "stats": result})
        return result

    def delete(self, memory_id: str, actor: str = "",
               session_id: str = "", hard_delete: bool = False) -> bool:
        """删除记忆"""
        self._check_key_generation()
        # v5.6.2 安全修复：隐私访问控制
        entry = self._storage.get_memory(memory_id, actor, session_id)
        if entry is None:
            # 回收站条目仍需通过隐私检查，才能执行物理清除。
            if hard_delete:
                if self._authorized_trashed_memory(memory_id, actor, session_id):
                    success = self._storage.delete_memory(
                        memory_id, actor, session_id, hard_delete=True)
                    if success:
                        self._index.remove_memory(memory_id)
                    return success
            return False
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return False

        success = self._storage.delete_memory(
            memory_id, actor, session_id, hard_delete
        )
        # v5.5.1 fix: soft-delete also removes from index to prevent stale search results
        if success:
            self._index.remove_memory(memory_id)
        return success

    def restore(self, memory_id: str, actor: str = "",
                session_id: str = "") -> bool:
        """从回收站恢复记忆（v5.1.1 新增）
        
        v5.5.1 fix: 恢复后重建索引，使记忆重新可被搜索到
        """
        if not self._authorized_trashed_memory(memory_id, actor, session_id):
            return False
        success = self._storage.restore_memory(memory_id, actor, session_id)
        if success:
            try:
                entry = self._storage.get_memory(memory_id, actor, session_id)
                if entry:
                    self._index.index_memory(
                        memory_id,
                        entry.content,
                        metadata={
                            "category": entry.category,
                            "tags": entry.tags or [],
                            "importance": entry.importance.value if hasattr(entry.importance, 'value') else str(entry.importance),
                        },
                    )
            except Exception as e:
                logger.warning("Failed to re-index restored memory %s: %s", memory_id, e)
        return success

    def batch_delete(self,
                     category: Optional[str] = None,
                     layer: Optional[MemoryLayer] = None,
                     starred: Optional[bool] = None,
                     created_after: Optional[float] = None,
                     created_before: Optional[float] = None,
                     hard_delete: bool = False,
                     actor: str = "",
                     session_id: str = "") -> int:
        """批量删除记忆，返回删除数量
        
        v5.5.1 fix: 删除前获取 ID 列表，删除后清理索引（软删除也需要）
        """
        # v5.5.1: 先查询匹配的记忆 ID，用于后续索引清理
        try:
            matched_entries = self._storage.list_memories(
                category=category,
                layer=layer,
                starred=starred,
                created_after=created_after,
                created_before=created_before,
                limit=100000,
            )
            matched_ids = [e.id for e in matched_entries]
        except Exception:
            matched_ids = []
        
        count = self._storage.batch_delete(
            category=category,
            layer=layer,
            starred=starred,
            created_after=created_after,
            created_before=created_before,
            hard_delete=hard_delete,
            actor=actor,
            session_id=session_id,
        )
        
        # v5.5.1: 清理索引（软删除也要清理，防止搜索返回已删除记忆）
        if count > 0 and matched_ids:
            for mid in matched_ids:
                try:
                    self._index.remove_memory(mid)
                except Exception:
                    # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                    pass
        
        return count

    def search_by_tag(self, tag: str,
                      category: Optional[str] = None,
                      layer: Optional[MemoryLayer] = None,
                      limit: int = 50,
                      offset: int = 0):
        """按标签搜索记忆"""
        return self._storage.search_by_tag(
            tag=tag,
            category=category,
            layer=layer,
            limit=limit,
            offset=offset,
        )

    def deduplicate(self,
                    category: Optional[str] = None,
                    similarity_threshold: float = 0.95,
                    dry_run: bool = True,
                    actor: str = "system",
                    session_id: str = "") -> dict:
        """记忆去重 - 检测并合并高度相似的记忆（v5.0.4 新增）

        Args:
            category: 限定分类，None 表示全部
            similarity_threshold: 相似度阈值（0-1），默认 0.95
            dry_run: True=只报告不删除，False=实际删除
            actor: 操作者（审计日志用）
            session_id: 会话 ID

        Returns:
            dict: {duplicates_found, would_remove, removed, details}
        """
        return self._storage.deduplicate(
            category=category,
            similarity_threshold=similarity_threshold,
            dry_run=dry_run,
            actor=actor,
            session_id=session_id,
        )

    def export_as_markdown(self,
                           output_path: str,
                           category: Optional[str] = None,
                           layer: Optional[MemoryLayer] = None,
                           starred_only: bool = False):
        """导出记忆为 Markdown 格式（v5.0.4 新增）

        Args:
            output_path: 输出 .md 文件路径
            category: 限定分类
            layer: 限定层级
            starred_only: 仅导出收藏的记忆

        Returns:
            Path: 导出文件路径
        """
        # v5.6.2 安全修复：路径校验
        safe_out = _safe_path(output_path, allowed_exts={".md"})
        return self._storage.export_as_markdown(
            output_path=str(safe_out),
            category=category,
            layer=layer,
            starred_only=starred_only,
        )

    def export_obsidian(self, output_dir: str,
                        category: Optional[str] = None,
                        layer: Optional[MemoryLayer] = None,
                        starred_only: bool = False) -> Dict[str, Any]:
        """导出记忆为 Obsidian Vault 格式（v5.4.6 新增）

        每条记忆生成一个 .md 文件，包含：
        - YAML frontmatter（元数据）
        - 正文内容
        - #标签
        - [[双向链接]] 到关联记忆

        Args:
            output_dir: 输出目录（Obsidian vault 根目录）
            category: 限定分类
            layer: 限定层级
            starred_only: 仅导出收藏的记忆

        Returns:
            {exported, output_dir, errors}
        """
        import re as _re

        entries = self._storage.list_memories(
            category=category,
            layer=layer,
            starred=starred_only if starred_only else None,
            limit=100000,
        )

        vault_path = _safe_path(output_dir)
        vault_path.mkdir(parents=True, exist_ok=True)

        # 获取记忆关联（用于双向链接）
        link_map = {}
        try:
            conn = self._storage._get_conn()
            link_rows = conn.execute(
                "SELECT source_id, target_id FROM memory_links"
            ).fetchall()
            for row in link_rows:
                src = row[0] if isinstance(row[0], str) else row["source_id"]
                tgt = row[1] if isinstance(row[1], str) else row["target_id"]
                if src not in link_map:
                    link_map[src] = []
                link_map[src].append(tgt)
        except Exception:
            # 链接图加载失败仅影响图谱增强，基础检索不受影响
            pass

        exported = 0
        errors = 0

        for entry in entries:
            try:
                # 生成文件名：使用 ID 前 8 位 + 内容摘要
                slug = _re.sub(r'[^\w\s-]', '', entry.content[:40]).strip()
                slug = _re.sub(r'[\s_]+', '-', slug).lower()[:40]
                if not slug:
                    slug = "untitled"
                filename = f"{entry.id[:8]}_{slug}.md"

                # YAML frontmatter
                frontmatter_lines = [
                    "---",
                    f"id: {entry.id}",
                    f"category: {entry.category}",
                    f"layer: {entry.layer.value if hasattr(entry.layer, 'value') else entry.layer}",
                    f"importance: {entry.importance.value if hasattr(entry.importance, 'value') else entry.importance}",
                    f"privacy: {entry.privacy.value if hasattr(entry.privacy, 'value') else entry.privacy}",
                    f"created: {datetime.fromtimestamp(entry.created_at, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ') if entry.created_at else ''}",
                    f"updated: {datetime.fromtimestamp(entry.updated_at, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ') if entry.updated_at else ''}",
                    f"starred: {entry.starred}",
                    f"access_count: {entry.access_count}",
                ]
                if entry.tags:
                    frontmatter_lines.append(f"tags: [{', '.join(entry.tags)}]")
                frontmatter_lines.append("---")

                # 正文
                body_lines = [
                    "",
                    f"# {entry.content[:80]}",
                    "",
                    entry.content,
                    "",
                ]

                # 标签
                if entry.tags:
                    body_lines.append("## Tags")
                    body_lines.append(" ".join(f"#{t}" for t in entry.tags))
                    body_lines.append("")

                # 双向链接
                links = link_map.get(entry.id, [])
                if links:
                    body_lines.append("## Links")
                    for link_id in links:
                        body_lines.append(f"- [[{link_id[:8]}_{link_id}]]")
                    body_lines.append("")

                # 写入文件
                file_path = vault_path / filename
                file_path.write_text("\n".join(frontmatter_lines + body_lines), encoding="utf-8")
                # v6.8.0 安全修复：笔记含记忆明文，收紧为 0600（与其他
                # 导出路径的 0600 惯例对齐，杜绝同机其他用户可读）。
                try:
                    import stat
                    import os
                    os.chmod(str(file_path), stat.S_IRUSR | stat.S_IWUSR)
                except (OSError, ImportError):
                    pass
                exported += 1
            except Exception:
                errors += 1

        return {
            "exported": exported,
            "output_dir": str(vault_path),
            "errors": errors,
        }

    def health_check(self) -> dict:
        """数据库健康检查（v5.0.5 新增）

        检查项目：完整性、索引、FTS 同步、孤立审计日志、加密一致性。

        Returns:
            dict: 含 status (healthy/warning/critical) 和 recommendations 列表
        """
        return self._storage.health_check()

    def health_dashboard(self) -> dict:
        """记忆健康仪表盘（v5.4.6 新增）

        生成可视化报告数据：记忆增长曲线、分类分布、衰减预警、
        Top10 高访问低重要度记忆。

        v5.6.2 性能修复：改用分页查询 + SQL 聚合统计，避免全量加载到内存。

        Returns:
            dict: 含 growth_curve, category_distribution, decay_warnings,
                  top_access_low_importance, layer_distribution, importance_distribution
        """
        import time as _time

        conn = self._storage._get_conn()
        now = _time.time()

        # 1. 统计总数（不加载条目）
        total = conn.execute("SELECT COUNT(*) FROM memories WHERE category != 'trash'").fetchone()[0]

        # 2. 分类分布（SQL 聚合，不加载条目）
        cat_rows = conn.execute(
            "SELECT category, COUNT(*) as cnt FROM memories WHERE category != 'trash' "
            "GROUP BY category ORDER BY cnt DESC LIMIT 20"
        ).fetchall()
        category_dist = [{"category": r[0], "count": r[1]} for r in cat_rows]

        # 3. 层级分布（SQL 聚合）
        layer_rows = conn.execute(
            "SELECT layer, COUNT(*) as cnt FROM memories GROUP BY layer ORDER BY cnt DESC"
        ).fetchall()
        layer_dist = [{"layer": r[0], "count": r[1]} for r in layer_rows]

        # 4. 重要度分布（SQL 聚合）
        imp_rows = conn.execute(
            "SELECT importance, COUNT(*) as cnt FROM memories GROUP BY importance ORDER BY cnt DESC"
        ).fetchall()
        importance_dist = [{"importance": r[0], "count": r[1]} for r in imp_rows]

        # 5. 记忆增长曲线（SQL 按天聚合最近 30 天）
        thirty_days_ago = now - 30 * 86400
        growth_rows = conn.execute(
            "SELECT created_at FROM memories WHERE created_at >= ? AND category != 'trash'",
            (thirty_days_ago,)
        ).fetchall()
        growth = {}
        for row in growth_rows:
            day = _time.strftime("%Y-%m-%d", _time.gmtime(row[0]))
            growth[day] = growth.get(day, 0) + 1
        sorted_days = sorted(growth.keys())
        cumulative = 0
        growth_curve = []
        for day in sorted_days:
            cumulative += growth[day]
            growth_curve.append({"date": day, "daily": growth[day], "cumulative": cumulative})

        # 6. 衰减预警（SQL 筛选，只加载符合条件的条目）
        decay_rows = conn.execute(
            "SELECT id, content, category, forgetting_score, access_count, strength "
            "FROM memories WHERE category != 'trash' AND forgetting_score >= 0.5 "
            "ORDER BY forgetting_score DESC LIMIT 20"
        ).fetchall()
        decay_warnings = []
        for r in decay_rows:
            decay_warnings.append({
                "id": r[0],
                "content": (r[1] or "")[:100],
                "category": r[2],
                "forgetting_score": round(r[3] or 0, 3),
                "access_count": r[4],
                "strength": round(r[5] or 0, 3),
            })

        # 7. Top10 高访问低重要度记忆（SQL 筛选）
        access_rows = conn.execute(
            "SELECT id, content, category, access_count, importance "
            "FROM memories WHERE category != 'trash' AND access_count >= 3 "
            "AND importance IN ('LOW', 'MEDIUM') "
            "ORDER BY access_count DESC LIMIT 10"
        ).fetchall()
        access_low_imp = []
        for r in access_rows:
            access_low_imp.append({
                "id": r[0],
                "content": (r[1] or "")[:100],
                "category": r[2],
                "access_count": r[3],
                "importance": r[4],
            })

        return {
            "generated_at": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(now)),
            "total_memories": total,
            "growth_curve": growth_curve,
            "category_distribution": category_dist,
            "layer_distribution": layer_dist,
            "importance_distribution": importance_dist,
            "decay_warnings": decay_warnings,
            "top_access_low_importance": access_low_imp,
            "summary": {
                "categories": len(category_dist),
                "decay_warning_count": len(decay_warnings),
                "high_access_low_importance_count": len(access_low_imp),
                "avg_growth_per_day": round(cumulative / max(len(sorted_days), 1), 1),
            },
        }

    def rebuild_fts(self) -> dict:
        """重建 FTS 全文索引（v5.0.6 新增）

        清空并重建 memory_fts 表，消除孤立记录。
        配合 health_check 发现的 fts_orphans 问题使用。

        Returns:
            dict: {rebuilt: bool, indexed: int, duration_ms: float}
        """
        return self._storage.rebuild_fts()

    def purge_trash(self, actor: str = "system", session_id: str = "") -> int:
        """清空回收站，永久删除所有软删除的记忆（v5.0.6 新增）

        软删除的记忆 category 会被改为 'trash'，本方法将其彻底删除。

        Args:
            actor: 操作者（审计日志用）
            session_id: 会话 ID

        Returns:
            永久删除的记忆数量
        """
        return self._storage.purge_trash(actor=actor, session_id=session_id)

    def summarize(self,
                  category: Optional[str] = None,
                  group_by: str = "category") -> dict:
        """生成记忆摘要（v5.0.5 新增）

        Args:
            category: 限定分类，None=全部
            group_by: 分组维度 'category'|'layer'|'importance'|'privacy'

        Returns:
            dict: 含 total, grouped, recent_activity, top_tags
        """
        return self._storage.summarize(category=category, group_by=group_by)

    def stats(self, actor: str = "", session_id: str = "") -> dict:
        """获取全局统计；带 actor 时仅统计当前调用者可见记忆。"""
        if not actor:
            return self._storage.get_stats()
        entries = self._authorized_memories(
            limit=10000, actor=actor, session_id=session_id)
        by_privacy: Dict[str, int] = {}
        by_layer: Dict[str, int] = {}
        by_importance: Dict[str, int] = {}
        categories: Dict[str, int] = {}
        tags: Dict[str, int] = {}
        starred = 0
        pinned = 0
        for entry in entries:
            privacy = getattr(entry.privacy, "value", str(entry.privacy))
            layer = getattr(entry.layer, "value", str(entry.layer))
            importance = getattr(entry.importance, "value", str(entry.importance))
            by_privacy[privacy] = by_privacy.get(privacy, 0) + 1
            by_layer[layer] = by_layer.get(layer, 0) + 1
            by_importance[importance] = by_importance.get(importance, 0) + 1
            category = entry.category or "general"
            categories[category] = categories.get(category, 0) + 1
            starred += int(bool(entry.starred))
            pinned += int(bool(entry.pinned))
            for tag in entry.tags or []:
                tags[tag] = tags.get(tag, 0) + 1
        top_categories = dict(sorted(
            categories.items(), key=lambda item: (-item[1], item[0]))[:10])
        top_tags = dict(sorted(
            tags.items(), key=lambda item: (-item[1], item[0]))[:10])
        return {
            "total": len(entries), "trash_count": 0, "db_size_bytes": 0,
            "by_privacy": by_privacy, "by_layer": by_layer,
            "by_importance": by_importance, "top_categories": top_categories,
            "starred_count": starred, "pinned_count": pinned, "top_tags": top_tags,
        }

    def dashboard_summary(self,
                          actor: str = "",
                          session_id: str = "",
                          recent_limit: int = 10,
                          preview_chars: int = 240) -> Dict[str, Any]:
        """本地 Web 控制台聚合数据（v6.8.0 新增）。

        供 REST 端点 /api/dashboard 使用：统计卡 + 分布 + 最近记忆预览。
        隐私模型与 list/search 完全一致——带 actor 时仅统计/展示该
        actor 经 _filter_by_privacy 过滤后的可见记忆（上限 10000，与
        stats() 同口径）；不带 actor 时为本地单属主全量视图。

        Args:
            actor: 调用者身份（空 = 本地单属主全量视图）。
            session_id: 会话隔离键。
            recent_limit: 最近记忆条数（1–50）。
            preview_chars: 单条内容预览截断长度（1–1000）。

        Returns:
            dict：total / by_layer / by_privacy / by_importance /
            top_categories / top_tags / starred_count / pinned_count /
            db_size_bytes / encrypted / readonly / recent[]。
        """
        import os as _os

        recent_limit = max(1, min(int(recent_limit), 50))
        preview_chars = max(1, min(int(preview_chars), 1000))

        if actor:
            entries = self._authorized_memories(
                limit=10000, actor=actor, session_id=session_id)
            by_privacy: Dict[str, int] = {}
            by_layer: Dict[str, int] = {}
            by_importance: Dict[str, int] = {}
            categories: Dict[str, int] = {}
            tags: Dict[str, int] = {}
            starred = 0
            pinned = 0
            for entry in entries:
                privacy = getattr(entry.privacy, "value", str(entry.privacy))
                layer = getattr(entry.layer, "value", str(entry.layer))
                importance = getattr(entry.importance, "value",
                                     str(entry.importance))
                by_privacy[privacy] = by_privacy.get(privacy, 0) + 1
                by_layer[layer] = by_layer.get(layer, 0) + 1
                by_importance[importance] = by_importance.get(importance, 0) + 1
                category = entry.category or "general"
                categories[category] = categories.get(category, 0) + 1
                starred += int(bool(entry.starred))
                pinned += int(bool(entry.pinned))
                for tag in entry.tags or []:
                    tags[tag] = tags.get(tag, 0) + 1
            total = len(entries)
            top_categories = dict(sorted(
                categories.items(), key=lambda item: (-item[1], item[0]))[:10])
            top_tags = dict(sorted(
                tags.items(), key=lambda item: (-item[1], item[0]))[:10])
            recent_entries = sorted(
                entries, key=lambda e: getattr(e, "created_at", 0),
                reverse=True)[:recent_limit]
        else:
            base = self._storage.get_stats()
            total = base["total"]
            by_privacy = dict(base.get("by_privacy", {}))
            by_layer = dict(base.get("by_layer", {}))
            by_importance = dict(base.get("by_importance", {}))
            top_categories = dict(base.get("top_categories", {}))
            top_tags = dict(base.get("top_tags", {}))
            starred = base.get("starred_count", 0)
            pinned = base.get("pinned_count", 0)
            recent_entries = self._storage.list_memories(
                limit=recent_limit, sort_by="created_at", sort_order="desc")

        def _entry_view(entry) -> Dict[str, Any]:
            # v6.8.0：加密条目的 list_memories 行内容为空（磁盘静态加密），
            # 预览经 _plaintext_for_index 在内存解密——与 search/fuzzy 同一
            # 安全边界（明文仅驻留进程内存，绝不写回磁盘/FTS5）。
            content = self._storage._plaintext_for_index(entry)
            if len(content) > preview_chars:
                content = content[:preview_chars]
            return {
                "id": getattr(entry, "id", ""),
                "content": content,
                "category": entry.category or "general",
                "layer": getattr(entry.layer, "value", str(entry.layer)),
                "importance": getattr(entry.importance, "value",
                                      str(entry.importance)),
                "privacy": getattr(entry.privacy, "value",
                                   str(entry.privacy)),
                "created_at": getattr(entry, "created_at", 0),
                "starred": bool(entry.starred),
                "pinned": bool(entry.pinned),
                "tags": list(entry.tags or []),
            }

        try:
            db_size = Path(str(self.config.db_path)).expanduser().stat().st_size
        except (OSError, TypeError):
            db_size = 0

        return {
            "total": total,
            "by_layer": by_layer,
            "by_privacy": by_privacy,
            "by_importance": by_importance,
            "top_categories": top_categories,
            "top_tags": top_tags,
            "starred_count": starred,
            "pinned_count": pinned,
            "db_size_bytes": db_size,
            "encrypted": bool(getattr(self._storage, "encrypted", False)),
            "readonly": _os.environ.get("MINDFORGE_READONLY", "").strip().lower()
            in ("1", "true", "yes", "on"),
            "recent": [_entry_view(e) for e in recent_entries],
        }

    def dashboard_3d_snapshot(self,
                              actor: str = "",
                              session_id: str = "",
                              node_limit: int = 800,
                              link_limit: int = 500,
                              event_limit: int = 40,
                              event_since: float = 0.0,
                              preview_chars: int = 60) -> Dict[str, Any]:
        """三维可视化快照（v6.9.3 新增）。

        供 REST 端点 /api/dashboard3d 与 /dashboard/3d 页面使用：
        记忆节点（坐标在页面端按时间/重要性/层级确定性计算）+ 记忆关联边
        + 审计事件流（页面轮询 ``since`` 增量拉取，形成"工作时"的实时脉冲）。

        隐私模型与 dashboard_summary 完全一致：带 actor 时仅返回该 actor
        可见的记忆；链接只保留两端点均在可见集合内的边；事件经
        export_audit 的 actor 过滤。

        Args:
            actor: 调用者身份（空 = 本地单属主全量视图）。
            session_id: 会话隔离键。
            node_limit: 节点上限（1–5000，取最近的 node_limit 条）。
            link_limit: 关联边扫描上限（1–5000）。
            event_limit: 审计事件条数（1–200）。
            event_since: 只返回该时间戳之后的事件（增量轮询）。
            preview_chars: 单条内容预览截断长度（1–200）。

        Returns:
            {"nodes": [...], "links": [...], "events": [...],
             "total", "by_layer", "db_size_bytes", "encrypted",
             "readonly", "generated_at"}
        """
        import os as _os

        node_limit = max(1, min(int(node_limit), 5000))
        link_limit = max(1, min(int(link_limit), 5000))
        event_limit = max(1, min(int(event_limit), 200))
        event_since = max(0.0, float(event_since))
        preview_chars = max(1, min(int(preview_chars), 200))

        _IMPORTANCE_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

        if actor:
            entries = self._authorized_memories(
                limit=node_limit, actor=actor, session_id=session_id)
        else:
            entries = self._storage.list_memories(
                limit=node_limit, sort_by="created_at", sort_order="desc")

        nodes: List[Dict[str, Any]] = []
        visible_ids = set()
        for entry in entries:
            mid = getattr(entry, "id", "")
            if not mid:
                continue
            visible_ids.add(mid)
            content = self._storage._plaintext_for_index(entry)
            if len(content) > preview_chars:
                content = content[:preview_chars]
            imp = getattr(entry.importance, "value", str(entry.importance))
            nodes.append({
                "id": mid,
                "layer": getattr(entry.layer, "value", str(entry.layer)),
                "category": entry.category or "general",
                "importance": _IMPORTANCE_RANK.get(str(imp).upper(), 2),
                "privacy": getattr(entry.privacy, "value", str(entry.privacy)),
                "created_at": getattr(entry, "created_at", 0),
                "access_count": getattr(entry, "access_count", 0),
                "starred": bool(getattr(entry, "starred", False)),
                "preview": content,
                "tags": list(entry.tags or []),
            })

        links: List[Dict[str, str]] = []
        if visible_ids:
            # v6.9.10 修复：link_limit 此前用 SQL LIMIT 直接截断全表前
            # link_limit 行（rowid 序 ≈ 最早插入的连线），而可见节点是
            # created_at desc 的最新 node_limit 条 —— 两个集合天然错位，
            # links 表超过 link_limit 后大量本应可见的连线被静默丢弃。
            # 改为游标分批扫描、先按可见集过滤、凑满 link_limit 即停；
            # 保留扫描上限护栏（50k 行）避免超大连线表拖垮快照。
            _LINK_SCAN_CAP = 50000
            try:
                conn = self._storage._get_conn()
                cur = conn.execute(
                    "SELECT source_id, target_id FROM memory_links")
                scanned = 0
                while len(links) < link_limit and scanned < _LINK_SCAN_CAP:
                    batch = cur.fetchmany(1000)
                    if not batch:
                        break
                    scanned += len(batch)
                    for row in batch:
                        src = row[0] if isinstance(row[0], str) else row["source_id"]
                        tgt = row[1] if isinstance(row[1], str) else row["target_id"]
                        if src in visible_ids and tgt in visible_ids:
                            links.append({"s": src, "t": tgt})
                            if len(links) >= link_limit:
                                break
            except Exception:
                links = []

        events: List[Dict[str, Any]] = []
        try:
            for ev in self._storage.export_audit(
                    limit=event_limit, since=event_since, actor=actor):
                events.append({
                    "action": str(ev.get("action", "")),
                    "memory_id": str(ev.get("memory_id", "") or ""),
                    "ts": float(ev.get("timestamp", 0) or 0),
                    "query": str((ev.get("details") or {}).get("query", "") or ""),
                })
        except Exception:
            events = []

        by_layer: Dict[str, int] = {}
        for node in nodes:
            by_layer[node["layer"]] = by_layer.get(node["layer"], 0) + 1

        try:
            db_size = Path(str(self.config.db_path)).expanduser().stat().st_size
        except (OSError, TypeError):
            db_size = 0

        return {
            "nodes": nodes,
            "links": links,
            "events": events,
            "total": len(nodes),
            "by_layer": by_layer,
            "db_size_bytes": db_size,
            "encrypted": bool(getattr(self._storage, "encrypted", False)),
            "readonly": _os.environ.get("MINDFORGE_READONLY", "").strip().lower()
            in ("1", "true", "yes", "on"),
            "generated_at": datetime.now(timezone.utc).timestamp(),
        }

    def memory_health_dashboard(self) -> Dict[str, Any]:
        """记忆健康仪表盘（v5.7.0 新增）

        一站式健康视图：总记忆数、分类/层级分布、衰减状态、冲突数、
        加密比例、FTS 一致性、数据库完整性。数据聚合见
        StorageEngine.memory_health_dashboard。
        """
        return self._storage.memory_health_dashboard()

    def check_fts_consistency(self, repair: bool = False) -> Dict[str, Any]:
        """FTS 索引一致性自检（v5.7.0 新增）

        扫描 memories 与 memory_fts 差异（孤儿条目/缺失条目），
        repair=True 时自动修复。加密模式下返回 fts_enabled=False。
        """
        return self._storage.check_fts_consistency(repair=repair)

    def count_memories(self, category: Optional[str] = None,
                       layer: Optional[MemoryLayer] = None) -> int:
        """统计记忆数量（v5.4.8 P2-004 修复：补充缺失的 facade 方法）

        Args:
            category: 按分类筛选（可选）
            layer: 按层级筛选（可选）

        Returns:
            int: 记忆数量
        """
        return self._storage.count_memories(category, layer)

    def audit_log(self, memory_id: Optional[str] = None,
                  actor: Optional[str] = None,
                  limit: int = 100):
        """获取审计日志"""
        return self._storage.get_audit_log(memory_id, actor, limit)

    def backup(self, output_path: Optional[str] = None,
               include_key: bool = True) -> dict:
        """创建记忆库完整备份（v6.9.27 R5 一致性重写）

        使用 SQLite 在线备份 API（``StorageEngine._online_backup_to`` /
        ``Connection.backup``）在临时目录生成包含已提交 WAL 数据的一致
        快照并执行 ``PRAGMA integrity_check``，再写入同目录 ``.tmp`` 文件
        后原子 ``os.replace`` 到目标 ZIP，最后收紧权限为 0600。不再在
        ``checkpoint()`` 后直接裸写在线 ``memory.db``。

        Args:
            output_path: 输出 ZIP 路径，默认在 db 同目录下生成带时间戳的文件名
            include_key: 加密库备份是否包含 ``.key``（默认 True；设 False 时
                只备份数据库，恢复时需自行提供匹配的密钥文件）。包含 ``.key``
                时会写入审计记录与日志提示。

        Returns:
            dict with keys:
                - path: 备份文件绝对路径
                - size_bytes: 文件大小（字节）
                - size_mb: 文件大小（MB）
                - memory_count: 备份时的记忆总数
                - encrypted: 是否加密
                - created_at: 备份时间戳
                - version: MindForge 版本
        """
        import tempfile
        import time
        import uuid
        import zipfile
        from datetime import datetime

        db_path = Path(self.config.db_path)
        if not db_path.exists():
            raise ValueError(f"数据库文件不存在: {db_path}")

        # 生成默认输出路径
        if output_path is None:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_dir = db_path.parent
            output_path = str(output_dir / f"mindforge_backup_{timestamp}.zip")

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)

        # 获取记忆总数
        stats = self._storage.get_stats() if self._storage else {"total": 0}
        memory_count = stats.get("total", 0)
        include_key_now = bool(self.config.encrypted and include_key)

        # 构建清单与配置快照
        manifest = {
            "backup_version": "1.0",
            "mindforge_version": __version__,
            "created_at": time.time(),
            "created_at_iso": datetime.now().isoformat(),
            "encrypted": self.config.encrypted,
            "memory_count": memory_count,
            "files": {
                "database": "memory.db",
                "key_file": ".key" if include_key_now else None,
                "config": "config.json",
                "manifest": "manifest.json",
            },
        }
        config_snapshot = {
            "db_path": self.config.db_path,
            "key_file": self.config.key_file if include_key_now else None,
            "encrypted": self.config.encrypted,
            "default_privacy": self.config.default_privacy.value,
            "default_importance": self.config.default_importance.value,
            "default_layer": self.config.default_layer.value,
        }

        # 先解析并校验 key_file（在产生任何输出文件之前完成拒绝）
        key_path = Path(self.config.key_file) if include_key_now else None
        if key_path is not None:
            if key_path.is_symlink() or not key_path.is_file():
                raise ValueError(
                    f"备份拒绝打包：key_file 不存在、不是普通文件或为符号链接: {key_path}"
                )
            _safe_path(str(key_path), must_exist=True)
            # v6.9.27 R5：允许 db 同目录 / 标准默认目录 / 用户显式指定外部路径，
            # 只拒绝系统敏感路径与私钥目录（同时保留旧环境变量的显式放行能力）。
            if _is_sensitive_backup_key_path(key_path):
                raise ValueError(
                    f"backup() 拒绝打包敏感路径 key_file: {key_path}（疑似系统/私钥文件）"
                )

        # SQLite 在线备份到独立临时目录的一致快照，再做完整性校验
        with tempfile.TemporaryDirectory(prefix="mf_backup_snap_") as snap_dir:
            snapshot_db = Path(snap_dir) / "memory.db"
            if self._storage is not None and hasattr(
                    self._storage, "_online_backup_to"):
                self._storage._online_backup_to(snapshot_db)
            else:
                src_conn = sqlite3.connect(str(db_path))
                dst_conn = sqlite3.connect(str(snapshot_db))
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
                    src_conn.close()

            chk_conn = sqlite3.connect(str(snapshot_db))
            try:
                row = chk_conn.execute("PRAGMA integrity_check").fetchone()
            finally:
                chk_conn.close()
            if row is None or str(row[0]).lower() != "ok":
                raise ValueError(
                    f"备份快照完整性校验失败: {row[0] if row else '无结果'}")

            if key_path is not None:
                # 含 .key 的审计提示：落库审计 + 日志提示（备份是密文快照，
                # 只有同时持有 .key 才能解开，密钥随包分发须明确提示）
                logger.warning(
                    "backup 包含加密密钥文件 .key，请将备份 ZIP 视为高敏感凭据妥善保管: %s",
                    output.resolve())
                if self._storage is not None:
                    try:
                        self._storage._add_audit(
                            "backup", "", "system", "", "INTERNAL",
                            details={"include_key": True, "format": "zip"},
                        )
                    except Exception as _audit_err:
                        logger.debug("backup 审计记录写入跳过: %s", _audit_err)

            # 先写同目录 .tmp，再 os.replace 原子替换目标 ZIP
            tmp_zip = output.with_name(
                f".{output.name}.{uuid.uuid4().hex}.tmp")
            try:
                with zipfile.ZipFile(str(tmp_zip), "w",
                                     zipfile.ZIP_DEFLATED) as zf:
                    zf.write(str(snapshot_db), "memory.db")
                    if key_path is not None:
                        zf.write(str(key_path), ".key")
                    zf.writestr(
                        "config.json",
                        json.dumps(config_snapshot, indent=2, ensure_ascii=False))
                    zf.writestr(
                        "manifest.json",
                        json.dumps(manifest, indent=2, ensure_ascii=False))
                os.replace(str(tmp_zip), str(output))
            finally:
                try:
                    if tmp_zip.exists():
                        tmp_zip.unlink()
                except OSError:
                    pass

        try:
            os.chmod(str(output), 0o600)
        except OSError:
            pass  # Windows 等不支持 POSIX mode 的平台容错

        file_size = output.stat().st_size
        return {
            "path": str(output.resolve()),
            "size_bytes": file_size,
            "size_mb": round(file_size / (1024 * 1024), 2),
            "memory_count": memory_count,
            "encrypted": self.config.encrypted,
            "created_at": manifest["created_at"],
            "version": __version__,
        }

    def export_json(self, output_path: str,
                    category: Optional[str] = None,
                    layer: Optional[MemoryLayer] = None,
                    include_private: bool = False) -> int:
        """导出记忆为 JSON 文件（v5.2.9 安全加固：路径校验 + 权限收紧）"""
        entries = self._storage.list_memories(
            category=category,
            layer=layer,
            limit=100000,
            offset=0,
        )

        if not include_private:
            entries = [
                e for e in entries
                if e.privacy in (PrivacyLevel.PUBLIC, PrivacyLevel.INTERNAL)
            ]

        data = {
            "version": __version__,
            "export_time": "",
            "total": len(entries),
            "memories": [e.to_dict() for e in entries],
        }

        from datetime import datetime
        data["export_time"] = datetime.now().isoformat()

        # v5.2.9 安全加固：防止路径遍历
        path = _safe_path(output_path, allowed_exts={".json"})
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        # v5.2.9 安全加固：限制文件权限
        try:
            import stat
            import os
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # v5.5.1: 0600, owner-only
        except (OSError, ImportError):
            pass

        return len(entries)

    def import_json(self, input_path: str,
                    skip_duplicates: bool = True,
                    target_layer: Optional[MemoryLayer] = None,
                    dedup_threshold: float = 0.0,
                    progress_callback: Optional[Callable[[int, int], None]] = None,
                    progress_interval: int = 100) -> Dict[str, int]:
        """从 JSON 文件导入记忆

        v5.2.9 安全加固：路径校验 + 内容长度限制 + 枚举校验
        v5.4.6 新增：智能导入去重（dedup_threshold > 0 时启用语义相似度去重）
        v5.7.0 新增：progress_callback / progress_interval 批量导入进度回调，
        每处理 progress_interval 条调用一次 callback(已处理数, 总数)。

        Args:
            input_path: JSON 文件路径
            skip_duplicates: 是否跳过 ID 重复的记忆
            target_layer: 导入到指定层级
            dedup_threshold: 语义去重阈值 (0-1)，0=禁用，>0 时启用。
                             相似度 > 阈值则跳过（或合并标签）。
                             需要嵌入引擎可用，否则降级为文本相似度。
        """
        # v6.9.27 (O12)：大批量写入门面同样受多进程密钥代际保护
        self._check_key_generation()
        # v5.2.9 安全加固：防止路径遍历 + 文件大小限制
        path = _safe_path(input_path, must_exist=True, allowed_exts={".json"}, max_size=500 * 1024 * 1024)

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"JSON 解析失败（{path}）：{e}") from e

        # v6.9.2：结构校验——此前非对象/缺 memories 的文件会静默导入 0 条或抛 AttributeError
        if not isinstance(data, dict):
            raise ValueError(f"JSON 顶层必须是对象（包含 memories 数组）：{path}")
        if "memories" not in data:
            raise ValueError(f"JSON 缺少 memories 数组：{path}")

        # v5.2.9 安全加固：限制 memories 数组最大长度，防止 OOM
        memories_raw = data.get("memories", [])
        if not isinstance(memories_raw, list):
            raise ValueError(f"memories 必须是数组：{path}")
        if len(memories_raw) > 100000:
            raise ValueError(f"记忆条数过多（{len(memories_raw)} 条，上限 100000），请分批导入")

        memories = memories_raw
        total_memories = len(memories)
        stats = {"imported": 0, "skipped": 0, "failed": 0, "deduped": 0}

        # v6.9.27 (O16)：分批大小常量与超大导入内存提示
        _IMPORT_BATCH = 1000
        _interval = max(1, int(progress_interval))
        if total_memories > 20000:
            logger.warning(
                "import_json 导入规模较大（%d 条），已按每批 %d 条分批编码/写入与释放；"
                "超大迁移建议预先切片为多份 JSON 以进一步压低峰值内存",
                total_memories, _IMPORT_BATCH)
        del data  # 及时释放顶层 dict 引用，仅保留待处理的 memories 列表

        # v5.5.1 性能优化：预加载已有记忆；v6.9.27 O16 改为分批（1000/批）
        # 编码已有向量，避免一次性对最多 10 万条做无分批 encode 尖峰。
        _existing_contents = None
        _existing_vec_cache = {}  # v5.5.1: id -> precomputed embedding vector
        _dedup_engine = None
        if dedup_threshold > 0:
            from difflib import SequenceMatcher
            try:
                existing_entries = self._storage.list_memories(limit=100000)
                _existing_contents = [(e.id, e.content) for e in existing_entries]
            except Exception:
                _existing_contents = []
            # 尝试使用嵌入引擎（如果可用）
            try:
                eng = self._storage.embedding_engine
                if eng and eng.is_available:
                    _dedup_engine = eng
                    total_ex = len(_existing_contents)
                    for start in range(0, total_ex, _IMPORT_BATCH):
                        chunk = _existing_contents[start:start + _IMPORT_BATCH]
                        vecs = None
                        encode_batch_fn = getattr(_dedup_engine, "encode_batch", None)
                        if callable(encode_batch_fn):
                            try:
                                cand = encode_batch_fn([c for _, c in chunk])
                                if cand is not None and len(cand) == len(chunk):
                                    vecs = list(cand)
                            except Exception:
                                vecs = None
                        if vecs is None:
                            vecs = []
                            for _, ex_c in chunk:
                                try:
                                    vecs.append(_dedup_engine.encode(ex_c))
                                except Exception:
                                    vecs.append(None)
                        for (ex_id, _), v in zip(chunk, vecs, strict=False):
                            if v is not None:
                                _existing_vec_cache[ex_id] = v
                    logger.info("智能去重已启用 (threshold=%.2f, existing=%d, embedding=on, vec_cache=%d)",
                                dedup_threshold, len(_existing_contents), len(_existing_vec_cache))
            except Exception as _dedup_err:
                # v5.7.0 P2：去重辅助失败不影响记忆写入，降级为仅内容精确匹配
                logger.warning("智能去重辅助初始化失败，降级为精确匹配: %s", _dedup_err)
            if not _dedup_engine:
                logger.info("智能去重已启用 (threshold=%.2f, existing=%d, embedding=off)",
                            dedup_threshold, len(_existing_contents))

        # v5.2.9 安全加固：内容长度白名单常量
        _MAX_CONTENT = 1000000  # 单条记忆内容 1MB
        _MAX_CAT = 256
        _MAX_TAG = 128
        _MAX_TAGS = 64

        # v6.9.11（Bug 004）：跨库幂等判重。导入时 ID 由存储层重新生成，
        # 仅按原始 ID 判重挡不住「同一文件导入另一个库两次」。导入时把源 ID
        # 记入 metadata["_source_id"]，再次导入先按源 ID 命中即跳过。
        _source_ids = self._existing_source_ids() if skip_duplicates else None

        # 探测底层 batch_add 是否已支持 Cody 的 chunk_size 参数（未就绪时兼容回退）
        import inspect
        from collections import deque
        _supports_chunk = False
        try:
            _supports_chunk = "chunk_size" in inspect.signature(
                self._storage.batch_add).parameters
        except (TypeError, ValueError):
            _supports_chunk = False

        def _record_imported(entry_id: str, item: Dict[str, Any]) -> None:
            stats["imported"] += 1
            if _existing_contents is not None:
                _existing_contents.append((entry_id, item["content"]))
            if _source_ids is not None and item["existing_id"]:
                _source_ids.add(item["existing_id"])

        def _add_one_fallback(item: Dict[str, Any]) -> None:
            entry = self._storage.add_memory(
                content=item["content"],
                category=item["category"],
                tags=item["tags"],
                privacy=item["privacy"],
                importance=item["importance"],
                memory_type=item["memory_type"],
                layer=item["layer"],
                source_session=item["source_session"],
                source_agent=item["source_agent"],
                pinned=item["pinned"],
                starred=item["starred"],
                expires_at=item["expires_at"],
                valid_from=item["valid_from"],
                valid_to=item["valid_to"],
                metadata=item["metadata"],
            )
            self._index.index_memory(
                entry.id, item["content"], metadata={"category": item["category"]})
            _record_imported(entry.id, item)

        def _flush_batch(pending: List[Dict[str, Any]]) -> None:
            if not pending:
                return
            payload = [{
                "content": it["content"],
                "category": it["category"],
                "tags": it["tags"],
                "privacy": it["privacy"].value,
                "importance": it["importance"].value,
                "layer": it["layer"].value,
                "expires_at": it["expires_at"],
                "pinned": it["pinned"],
                "starred": it["starred"],
                "metadata": it["metadata"],
            } for it in pending]
            conn = self._storage._get_conn()
            prev_rowid = conn.execute(
                "SELECT COALESCE(MAX(rowid), 0) FROM memories").fetchone()[0]
            try:
                if _supports_chunk:
                    try:
                        self._storage.batch_add(payload, chunk_size=_IMPORT_BATCH)
                    except TypeError:
                        self._storage.batch_add(payload)
                else:
                    self._storage.batch_add(payload)
            except Exception as _ba_err:
                logger.warning("import_json batch_add 批次异常，回退逐条写入: %s", _ba_err)
                for it in pending:
                    try:
                        _add_one_fallback(it)
                    except Exception:
                        stats["failed"] += 1
                return

            # 识别本批实际写入的行（rowid 单调递增，batch_add 按列表顺序插入）
            rows = conn.execute(
                "SELECT rowid, id, content, metadata FROM memories "
                "WHERE rowid > ? ORDER BY rowid", (prev_rowid,)).fetchall()
            matched = {}  # pending_index -> entry_id
            by_src: Dict[str, deque] = {}
            for idx, it in enumerate(pending):
                sid = it["existing_id"]
                if sid:
                    by_src.setdefault(sid, deque()).append(idx)
            leftover_rows = []
            for row in rows:
                if len(matched) >= len(pending):
                    break
                rid_meta = {}
                try:
                    parsed = json.loads(row[3]) if row[3] else {}
                    if isinstance(parsed, dict):
                        rid_meta = parsed
                except (ValueError, TypeError):
                    pass
                sid = rid_meta.get("_source_id")
                q = by_src.get(sid) if sid else None
                if q:
                    idx = q.popleft()
                    matched[idx] = row[1]
                else:
                    leftover_rows.append(row)
            if leftover_rows:
                rem_idx = [i for i in range(len(pending)) if i not in matched]
                for row, idx in zip(leftover_rows, rem_idx, strict=False):
                    matched[idx] = row[1]

            # 补齐底层 batch_add 可能忽略的字段（valid_from/to、session/agent、
            # memory_type），一次批量 UPDATE，行为与逐条 add_memory 完全对齐
            backfill = []
            for idx, entry_id in matched.items():
                it = pending[idx]
                backfill.append((
                    it["memory_type"].value, it["source_session"],
                    it["source_agent"], float(it["valid_from"]),
                    float(it["valid_to"]), entry_id,
                ))
            if backfill:
                try:
                    conn.executemany(
                        "UPDATE memories SET memory_type = ?, source_session = ?, "
                        "source_agent = ?, valid_from = ?, valid_to = ? WHERE id = ?",
                        backfill)
                    conn.commit()
                except Exception as _bf_err:
                    logger.warning("import_json 批量字段补齐失败: %s", _bf_err)

            for idx, entry_id in matched.items():
                it = pending[idx]
                try:
                    self._index.index_memory(
                        entry_id, it["content"],
                        metadata={"category": it["category"]})
                except Exception as _idx_err:
                    logger.debug("import_json 索引加速写入失败（不阻断）: %s", _idx_err)
                _record_imported(entry_id, it)

            # 本批内写入失败（SAVEPOINT 回滚）的条目回退逐条 add_memory，精确保留 failed 统计
            for idx, it in enumerate(pending):
                if idx in matched:
                    continue
                try:
                    _add_one_fallback(it)
                except Exception:
                    stats["failed"] += 1

        for start in range(0, total_memories, _IMPORT_BATCH):
            chunk = memories[start:start + _IMPORT_BATCH]
            pending: List[Dict[str, Any]] = []
            milestones: List[int] = []
            for offset, mem_data in enumerate(chunk):
                pos = start + offset + 1
                if progress_callback is not None and (
                        pos % _interval == 0 or pos == total_memories):
                    milestones.append(pos)
                try:
                    if not isinstance(mem_data, dict):
                        stats["failed"] += 1
                        continue
                    # v5.2.9 安全加固：字段长度限制
                    content_raw = mem_data.get("content", "")
                    if not isinstance(content_raw, str):
                        stats["failed"] += 1
                        continue
                    content = content_raw[:_MAX_CONTENT]

                    cat_raw = mem_data.get("category", "general")
                    if not isinstance(cat_raw, str):
                        cat_raw = "general"
                    category = cat_raw[:_MAX_CAT]

                    tags_raw = mem_data.get("tags", [])
                    if not isinstance(tags_raw, list):
                        tags_raw = []
                    tags = [
                        str(t)[:_MAX_TAG] for t in tags_raw[:_MAX_TAGS]
                        if isinstance(t, (str, int, float)) and t
                    ]

                    existing_id = mem_data.get("id", "")
                    if not isinstance(existing_id, str):
                        existing_id = ""
                    existing = (self._storage.get_memory(existing_id[:64])
                                if existing_id else None)
                    if existing and skip_duplicates:
                        stats["skipped"] += 1
                        continue
                    if skip_duplicates and existing_id and existing_id[:64] in _source_ids:
                        stats["skipped"] += 1
                        continue

                    # v5.5.1 智能去重：语义相似度检查（使用预计算向量缓存）
                    if dedup_threshold > 0 and _existing_contents:
                        is_dup = False
                        if _dedup_engine and _existing_vec_cache:
                            new_vec = _dedup_engine.encode(content)
                            if new_vec:
                                for ex_id, ex_vec in _existing_vec_cache.items():
                                    sim = EmbeddingEngine.cosine_similarity(new_vec, ex_vec)
                                    if sim >= dedup_threshold:
                                        is_dup = True
                                        logger.debug("去重命中(semantic): sim=%.3f vs %s", sim, ex_id)
                                        break
                        else:
                            for ex_id, ex_content in _existing_contents:
                                sim = SequenceMatcher(None, content, ex_content).ratio()
                                if sim >= dedup_threshold:
                                    is_dup = True
                                    logger.debug("去重命中(text): sim=%.3f vs %s", sim, ex_id)
                                    break
                        if is_dup:
                            stats["deduped"] += 1
                            continue

                    layer = target_layer
                    if not layer and mem_data.get("layer"):
                        try:
                            layer = MemoryLayer(str(mem_data["layer"]))
                        except ValueError:
                            layer = self.config.default_layer

                    privacy = self.config.default_privacy
                    if mem_data.get("privacy"):
                        try:
                            privacy = PrivacyLevel(str(mem_data["privacy"]))
                        except ValueError:
                            pass

                    importance = self.config.default_importance
                    if mem_data.get("importance"):
                        try:
                            importance = Importance(str(mem_data["importance"]))
                        except ValueError:
                            pass

                    memory_type = MemoryType.TEXT
                    if mem_data.get("memory_type"):
                        try:
                            memory_type = MemoryType(str(mem_data["memory_type"]))
                        except ValueError:
                            pass

                    session_raw = mem_data.get("source_session", "")
                    agent_raw = mem_data.get("source_agent", "")
                    session_id = str(session_raw)[:128] if isinstance(session_raw, (str, int)) else ""
                    agent_id = str(agent_raw)[:128] if isinstance(agent_raw, (str, int)) else ""

                    meta_raw = mem_data.get("metadata")
                    metadata = dict(meta_raw) if isinstance(meta_raw, dict) else {}
                    metadata.pop("_source_id", None)
                    if existing_id:
                        metadata["_source_id"] = existing_id[:64]

                    pending.append({
                        "content": content,
                        "category": category,
                        "tags": tags,
                        "privacy": privacy,
                        "importance": importance,
                        "memory_type": memory_type,
                        "layer": layer or self.config.default_layer,
                        "source_session": session_id,
                        "source_agent": agent_id,
                        "pinned": bool(mem_data.get("pinned", False)),
                        "starred": bool(mem_data.get("starred", False)),
                        "expires_at": float(mem_data.get("expires_at", 0.0) or 0.0),
                        "valid_from": float(mem_data.get("valid_from", 0.0) or 0.0),
                        "valid_to": float(mem_data.get("valid_to", 0.0) or 0.0),
                        "metadata": metadata,
                        "existing_id": existing_id[:64],
                    })
                except (ValueError, TypeError, KeyError, AttributeError):
                    stats["failed"] += 1

            _flush_batch(pending)
            # 进度回调在本批写入落库后按序触发（skip/dedup/fail/import 均计入）
            for _pos in milestones:
                try:
                    progress_callback(_pos, total_memories)
                except Exception as _cb_err:
                    logger.warning("import_json 进度回调失败: %s", _cb_err)

        return stats

    def _existing_source_ids(self) -> set:
        """v6.9.11（Bug 004）：收集现有记忆 metadata 中的 _source_id 集合。

        供 import_json / import_csv 跨库幂等判重：源 ID 在导入时会由存储层
        重新生成，只有 metadata 里的 _source_id 能稳定对应同一份导出文件。
        收集失败返回空集合（宁可多导入，不可误跳过）。
        """
        ids = set()
        try:
            for e in self._storage.list_memories(limit=100000):
                if isinstance(e.metadata, dict):
                    sid = e.metadata.get("_source_id")
                    if sid:
                        ids.add(sid)
        except Exception:
            pass
        return ids

    def import_csv(self, input_path: str,
                   skip_duplicates: bool = True,
                   target_layer: Optional[MemoryLayer] = None,
                   dedup_threshold: float = 0.0) -> Dict[str, int]:
        """从 CSV 文件导入记忆（v5.4.6 新增）

        支持 smart import dedup（同 import_json）。

        Args:
            input_path: CSV 文件路径
            skip_duplicates: 是否跳过重复
            target_layer: 导入到指定层级
            dedup_threshold: 语义去重阈值 (0-1)，0=禁用

        Returns:
            {imported, skipped, failed, deduped}
        """
        path = _safe_path(input_path, must_exist=True, allowed_exts={".csv"}, max_size=500 * 1024 * 1024)

        import csv as _csv
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = _csv.DictReader(f)

            # v6.9.11：导入侧剥掉导出 _csv_safe 加的 Tab 前缀（= + - @ 开头单元格）
            # v6.9.13：条件剥离——「Tab 后跟 = + - @」或「双 Tab 转义」才剥，
            # 内容真实以 Tab 开头（Tab 后非特殊字符）时原样保留，不再误剥。
            # 旧版导出文件（= + - @ 防护前缀）行为不变。
            def _csv_unsafe(v):
                if isinstance(v, str) and v.startswith("\t"):
                    if v.startswith("\t\t") or (
                            len(v) > 1 and v[1] in ("=", "+", "-", "@")):
                        return v[1:]
                return v

            # 转为统一的 memories 格式
            memories = []
            for row in reader:
                tags_str = _csv_unsafe(row.get("tags", "") or "")
                tags = None
                if tags_str.startswith("["):
                    # v6.9.11（Bug 006）：新版导出把标签序列化为 JSON 数组，
                    # 含英文逗号的标签不再被错误拆分；解析失败回退旧格式。
                    try:
                        parsed = json.loads(tags_str)
                        if isinstance(parsed, list):
                            tags = [str(t) for t in parsed]
                    except (ValueError, TypeError):
                        tags = None
                if tags is None:
                    # 兼容旧版 CSV（逗号拼接）
                    tags = [t.strip() for t in tags_str.split(",") if t.strip()]
                memories.append({
                    "id": _csv_unsafe(row.get("id", "") or ""),
                    "content": _csv_unsafe(row.get("content", "") or ""),
                    "category": row.get("category", "general"),
                    "tags": tags,
                    "privacy": row.get("privacy", "INTERNAL"),
                    "importance": row.get("importance", "MEDIUM"),
                    "memory_type": row.get("memory_type", ""),
                    "layer": row.get("layer", ""),
                    "source_session": row.get("source_session", ""),
                    "source_agent": row.get("source_agent", ""),
                })

        # 复用 import_json 的去重逻辑
        stats = {"imported": 0, "skipped": 0, "failed": 0, "deduped": 0}

        _existing_contents = None
        _existing_vec_cache = {}  # v5.5.1: id -> precomputed embedding vector
        _dedup_engine = None
        if dedup_threshold > 0:
            from difflib import SequenceMatcher
            try:
                existing_entries = self._storage.list_memories(limit=100000)
                _existing_contents = [(e.id, e.content) for e in existing_entries]
            except Exception:
                _existing_contents = []
            try:
                eng = self._storage.embedding_engine
                if eng and eng.is_available:
                    _dedup_engine = eng
                    # v5.5.1: 预计算所有已有记忆的嵌入向量，避免 O(n*m) 重复 encode
                    for ex_id, ex_content in _existing_contents:
                        try:
                            v = _dedup_engine.encode(ex_content)
                            if v is not None:
                                _existing_vec_cache[ex_id] = v
                        except Exception:
                            # 单条预计算失败跳过，不影响其余条目
                            pass
            except Exception as _dedup_emb_err:
                # v5.7.0 P2：去重辅助失败不影响记忆写入，降级为仅内容精确匹配
                logger.warning("智能去重嵌入预计算失败，降级为精确匹配: %s", _dedup_emb_err)

        _MAX_CONTENT = 1000000

        # v6.9.11（Bug 004）：与 import_json 一致的跨库源 ID 判重
        _source_ids = self._existing_source_ids() if skip_duplicates else None

        for mem_data in memories:
            try:
                content = str(mem_data.get("content", ""))[:_MAX_CONTENT]
                if not content:
                    stats["failed"] += 1
                    continue

                category = str(mem_data.get("category", "general"))[:256]
                tags = [str(t)[:128] for t in mem_data.get("tags", [])[:64] if t]

                # v6.9.11（Bug 003）：skip_duplicates 此前完全未生效——既不读
                # CSV 的 id 列，也不判重，反复导入同一文件会无限堆积重复记忆。
                existing_id = str(mem_data.get("id", "") or "")[:64]
                if skip_duplicates and existing_id:
                    existing = self._storage.get_memory(existing_id)
                    if existing:
                        stats["skipped"] += 1
                        continue
                    if existing_id in _source_ids:
                        stats["skipped"] += 1
                        continue

                # 智能去重（v5.5.1: 使用预计算向量缓存）
                if dedup_threshold > 0 and _existing_contents:
                    is_dup = False
                    if _dedup_engine and _existing_vec_cache:
                        new_vec = _dedup_engine.encode(content)
                        if new_vec:
                            for _ex_id, ex_vec in _existing_vec_cache.items():
                                sim = EmbeddingEngine.cosine_similarity(new_vec, ex_vec)
                                if sim >= dedup_threshold:
                                    is_dup = True
                                    break
                    else:
                        for _ex_id, ex_content in _existing_contents:
                            sim = SequenceMatcher(None, content, ex_content).ratio()
                            if sim >= dedup_threshold:
                                is_dup = True
                                break
                    if is_dup:
                        stats["deduped"] += 1
                        continue

                layer = target_layer
                if not layer and mem_data.get("layer"):
                    try:
                        layer = MemoryLayer(str(mem_data["layer"]))
                    except ValueError:
                        layer = self.config.default_layer

                privacy = self.config.default_privacy
                if mem_data.get("privacy"):
                    try:
                        privacy = PrivacyLevel(str(mem_data["privacy"]))
                    except ValueError:
                        pass

                importance = self.config.default_importance
                if mem_data.get("importance"):
                    try:
                        importance = Importance(str(mem_data["importance"]))
                    except ValueError:
                        pass

                # v6.9.11（Bug 005）：恢复导出时的 memory_type——此前一律落回
                # TEXT，代码/其他类型记忆经 CSV 迁移后被静默改型。
                memory_type = MemoryType.TEXT
                if mem_data.get("memory_type"):
                    try:
                        memory_type = MemoryType(str(mem_data["memory_type"]))
                    except ValueError:
                        pass

                # v6.9.11（Bug 004）：记录源 ID 供下次跨库导入判重
                metadata = {"_source_id": existing_id} if existing_id else {}

                entry = self._storage.add_memory(
                    content=content,
                    category=category,
                    tags=tags,
                    privacy=privacy,
                    importance=importance,
                    memory_type=memory_type,
                    layer=layer or self.config.default_layer,
                    metadata=metadata,
                )

                self._index.index_memory(
                    entry.id,
                    content,
                    metadata={"category": category},
                )

                stats["imported"] += 1
                if _existing_contents is not None:
                    _existing_contents.append((entry.id, content))
                if _source_ids is not None and existing_id:
                    _source_ids.add(existing_id)
            except (ValueError, TypeError, KeyError, AttributeError):
                stats["failed"] += 1

        return stats

    def export_csv(self, output_path: str,
                   category: Optional[str] = None,
                   include_private: bool = False) -> int:
        """导出记忆为 CSV 文件（v5.2.9 安全加固：路径校验 + CSV 公式注入防护）"""
        entries = self._storage.list_memories(
            category=category,
            limit=100000,
            offset=0,
        )

        if not include_private:
            entries = [
                e for e in entries
                if e.privacy in (PrivacyLevel.PUBLIC, PrivacyLevel.INTERNAL)
            ]

        # v5.2.9 安全加固：防止路径遍历
        path = _safe_path(output_path, allowed_exts={".csv"})
        path.parent.mkdir(parents=True, exist_ok=True)

        # v5.2.9 安全加固：CSV 公式注入防护 - 以 = + - @ 开头的单元格加 Tab 前缀
        # v6.9.13：真实前导 Tab 内容同步转义（再加一个 Tab）——否则导入侧
        # 无法区分「公式防护前缀」与「内容自带的 Tab」，内容首字符为 Tab
        # （或 Tab 后跟 = + - @）的经 CSV 往返会被误剥。双 Tab 约定下
        # 导入剥离一个 Tab 即还原，对旧版导出文件向后兼容。
        def _csv_safe(v):
            if v is None:
                return ""
            s = str(v)
            if s and s[0] in ("=", "+", "-", "@"):
                return "\t" + s
            if s and s[0] == "\t":
                return "\t" + s
            return s

        # v6.9.11（Bug 006）：标签改用 JSON 数组序列化——此前 ",".join 会把
        # 含英文逗号的标签在导入时拆成多个。导入侧 json.loads 失败时回退
        # 逗号分割，仍兼容旧版 CSV。
        def _json_tags(tags):
            return json.dumps(list(tags or []), ensure_ascii=False)

        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "id", "content", "category", "tags", "privacy",
                "importance", "memory_type", "layer", "access_count",
                "created_at", "updated_at",
            ])

            for e in entries:
                writer.writerow([
                    _csv_safe(e.id),
                    _csv_safe(e.content),
                    _csv_safe(e.category),
                    _csv_safe(_json_tags(e.tags)),
                    _csv_safe(e.privacy.value),
                    _csv_safe(e.importance.value),
                    _csv_safe(e.memory_type.value),
                    _csv_safe(e.layer.value),
                    _csv_safe(e.access_count),
                    _csv_safe(e.created_at),
                    _csv_safe(e.updated_at),
                ])

        # v6.8.0 安全修复：CSV 导出含记忆明文，落盘收紧为 0600（与 JSON
        # 导出及密钥文件 0600 惯例对齐，杜绝同机其他用户可读）。
        try:
            import stat
            import os
            os.chmod(str(path), stat.S_IRUSR | stat.S_IWUSR)
        except (OSError, ImportError):
            pass

        return len(entries)

    @property
    def storage(self) -> StorageEngine:
        return self._storage

    @property
    def index(self) -> IndexEngine:
        return self._index

    @property
    def query(self) -> QueryEngine:
        return self._query

    def open_file_workspace(self, root: str) -> "FileWorkspace":
        """v6.9.15「记忆就是文件」：打开/创建一个文件工作区。

        工作区里的记忆是普通 Markdown（YAML frontmatter + 正文）：
        想看就看、想改就改，备份迁移全随文件工具链。检索返回片段
        （带文件路径与行号），证据不够沿路径展开接着读；索引只是
        派生状态，坏了从文件重建。

        Args:
            root: 工作区根目录（不存在则创建；内部状态存 .mindforge/）

        Returns:
            FileWorkspace：mirror / sync / rebuild / search / expand
        """
        from mindforge.core.file_workspace import FileWorkspace
        return FileWorkspace(root, self)

    @property
    def privacy_engine(self):
        """v5.6.2 安全修复：懒加载隐私引擎，集成访问控制到核心 API"""
        if self._privacy_engine is None:
            cls = self._mod("privacy_engine_cls")
            self._privacy_engine = cls(self._storage)
        return self._privacy_engine

    def cleanup(self, max_age_hours: int = 24, layer: str = "sensory") -> int:
        """清理过期记忆（v5.1.3 新增）

        Args:
            max_age_hours: 最大保留时长（小时），超过此时间的记忆将被软删除
            layer: 记忆层级（sensory/short_term/long_term/permanent）

        Returns:
            被清理的记忆数量
        """
        return self._storage.cleanup_expired(max_age_hours, layer)

    def auto_archive(self, max_age_hours: int = 24,
                     layer: str = "sensory") -> Dict[str, Any]:
        """自动归档过期记忆（v5.4.6 新增）

        将到期记忆移到 archived_memories 表，而非直接删除。
        可通过 restore_archived() 恢复。

        Args:
            max_age_hours: 最大保留时长（小时）
            layer: 记忆层级（sensory/short_term）

        Returns:
            {archived, layer, max_age_hours}
        """
        return self._storage.auto_archive(max_age_hours, layer)

    def list_archived(self, layer: Optional[str] = None,
                      category: Optional[str] = None,
                      limit: int = 50,
                      offset: int = 0,
                      actor: str = "",
                      session_id: str = "") -> List[Dict[str, Any]]:
        """列出归档记忆（v5.4.6 新增）

        F1 修复：新增 ``actor`` / ``session_id``。传了 actor 时按隐私引擎过滤，
        未传时保持原语义（不过滤）以兼容内部调用。归档行是 dict，因此用
        ``_ArchivedEntryView`` 轻量适配后交给 PrivacyEngine 判定。
        """
        rows = self._storage.list_archived(layer, category, limit, offset)
        if not actor or not rows:
            return rows
        engine = self.privacy_engine
        allowed: List[Dict[str, Any]] = []
        for row in rows:
            try:
                ok, _reason = engine.check_access(
                    _ArchivedEntryView(row), actor, session_id
                )
            except Exception:
                ok = False  # fail-closed
            if ok:
                allowed.append(row)
        return allowed

    def restore_archived(self, archive_id: str) -> Dict[str, Any]:
        """从归档恢复记忆（v5.4.6 新增）"""
        return self._storage.restore_archived(archive_id)

    def purge_archived(self, older_than_days: int = 90) -> int:
        """永久删除过期归档记忆（v5.4.6 新增）"""
        return self._storage.purge_archived(older_than_days)

    def batch_add(self, entries: List[Dict[str, Any]]) -> int:
        """批量添加记忆（v5.1.3 新增）

        Args:
            entries: 记忆条目列表，每个条目包含 content、category、tags 等字段

        Returns:
            成功添加的记忆数量
        """
        self._check_key_generation()
        return self._storage.batch_add(entries)

    def find_similar(self, content: str, limit: int = 5, threshold: float = 0.3):
        """查找相似记忆（v5.1.3 新增）

        Args:
            content: 参考内容
            limit: 返回数量限制
            threshold: 相似度阈值（0-1）

        Returns:
            相似记忆列表
        """
        return self._storage.find_similar(content, limit, threshold)

    def detailed_stats(self) -> Dict[str, Any]:
        """获取详细统计信息（v5.1.4 新增）"""
        return self._storage.get_detailed_stats()

    def random(self, count: int = 1, category: Optional[str] = None,
               layer: Optional[MemoryLayer] = None,
               min_strength: Optional[float] = None) -> List[Any]:
        """随机获取记忆（v5.1.7 新增）"""
        return self._storage.get_random_memories(count, category, layer, min_strength)

    def rename_tag(self, old_tag: str, new_tag: str) -> int:
        """重命名标签（v5.1.7 新增）"""
        return self._storage.rename_tag(old_tag, new_tag)

    def rename_category(self, old_cat: str, new_cat: str) -> int:
        """重命名分类（v5.1.7 新增）"""
        return self._storage.rename_category(old_cat, new_cat)

    def config_summary(self) -> Dict[str, Any]:
        """获取配置摘要（v5.1.7 新增）"""
        return self._storage.get_config_summary()

    def close(self):
        """幂等、线程安全地关闭引擎（v6.9.27 O13）。

        可重复调用不抛错；backup / restore / rekey 中若触发了临时连接或
        重建存储，旧 storage 也在内部先关闭后再替换，避免连接泄漏。
        """
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            st = self._storage
            if st is not None:
                try:
                    st.close()
                except Exception as exc:
                    logger.debug("close() storage 关闭异常已忽略: %s", exc)

    @classmethod
    def from_config(cls, config_path: str) -> "MindForge":
        """从配置文件创建 MindForge 实例（v5.2.9 安全加固：路径校验）"""
        # v5.2.9 安全加固：防止 config 路径遍历
        path = _safe_path(config_path, must_exist=True, allowed_exts={".json"}, max_size=10 * 1024 * 1024)

        with open(path, "r", encoding="utf-8") as f:
            config_data = json.load(f)

        config_kwargs = {}
        for key in [
            "db_path", "key_file", "encrypted",
            "default_privacy", "default_importance", "default_layer",
        ]:
            if key in config_data:
                if key == "default_privacy":
                    try:
                        config_kwargs[key] = PrivacyLevel(config_data[key])
                    except ValueError:
                        logger.warning("Invalid default_privacy in config %r: %r, using default", config_path, config_data[key])
                elif key == "default_importance":
                    try:
                        config_kwargs[key] = Importance(config_data[key])
                    except ValueError:
                        logger.warning("Invalid default_importance in config %r: %r, using default", config_path, config_data[key])
                elif key == "default_layer":
                    try:
                        config_kwargs[key] = MemoryLayer(config_data[key])
                    except ValueError:
                        logger.warning("Invalid default_layer in config %r: %r, using default", config_path, config_data[key])
                else:
                    config_kwargs[key] = config_data[key]

        config = MemoryConfig.from_dict(config_kwargs)
        instance = cls(config=config)
        # v5.6.3 安全增强：数据默认明文落盘（encrypted=False）时给出明确告警。
        # 敏感记忆的 content 将以明文存储在 SQLite 中，建议对含隐私数据的部署
        # 启用加密（config.json 设 "encrypted": true 并通过 init_with_password 初始化）。
        if not config.encrypted:
            logger.warning(
                "MindForge started with encryption DISABLED (config 'encrypted': false). "
                "Memory content will be stored as plaintext in the SQLite database. "
                "Enable encryption (set 'encrypted': true and call init_with_password) "
                "if the store holds sensitive data."
            )
        return instance

    @classmethod
    def load_config(cls, config_path: str) -> dict:
        """加载配置文件为字典（v5.2.9 安全加固：路径校验）"""
        path = _safe_path(config_path, must_exist=True, allowed_exts={".json"}, max_size=10 * 1024 * 1024)

        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def save_config(self, config_path: str):
        """保存当前配置到文件（v5.2.9 安全加固：路径校验 + 600 权限）"""
        config_data = {
            "db_path": self.config.db_path,
            "key_file": self.config.key_file,
            "encrypted": self.config.encrypted,
            "default_privacy": self.config.default_privacy.value,
            "default_importance": self.config.default_importance.value,
            "default_layer": self.config.default_layer.value,
        }

        # v5.2.9 安全加固：防止 config 路径写入敏感位置
        path = _safe_path(config_path, allowed_exts={".json"})
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "w", encoding="utf-8") as f:
            json.dump(config_data, f, ensure_ascii=False, indent=2)

        # v5.2.9 安全加固：限制文件权限（类 Unix 系统）
        try:
            import stat
            import os
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except (OSError, ImportError):
            pass

    def export_excel(self,
                     output_path: str,
                     category: Optional[str] = None,
                     layer: Optional[MemoryLayer] = None,
                     starred_only: bool = False):
        """导出记忆为 Excel 格式（v5.1.9 新增）"""
        return self._storage.export_as_excel(
            output_path=output_path,
            category=category,
            layer=layer,
            starred_only=starred_only,
        )

    def import_excel(self,
                     input_path: str,
                     target_category: Optional[str] = None,
                     target_layer: Optional[MemoryLayer] = None) -> Dict[str, int]:
        """从 Excel 文件导入记忆（v5.1.9 新增）"""
        # v5.6.2 安全修复：路径校验
        safe_in = _safe_path(input_path, must_exist=True,
                             allowed_exts={".xlsx", ".xls"}, max_size=50 * 1024 * 1024)
        return self._storage.import_from_excel(
            input_path=str(safe_in),
            target_category=target_category,
            target_layer=target_layer,
        )

    def copy(self, memory_id: str, new_category: str,
             actor: str = "", session_id: str = "") -> bool:
        """复制记忆到新分类（v5.1.9 新增）"""
        return self._storage.copy_memory(
            entry_id=memory_id,
            new_category=new_category,
            actor=actor,
            session_id=session_id,
        )

    def move(self, memory_id: str, new_category: str,
             actor: str = "", session_id: str = "") -> bool:
        """移动记忆到新分类（v5.1.9 新增）"""
        return self._storage.move_memory(
            entry_id=memory_id,
            new_category=new_category,
            actor=actor,
            session_id=session_id,
        )

    # ===== 搜索增强（v5.2.0 新增）=====

    def fuzzy_search(self,
                     query: str,
                     category: Optional[str] = None,
                     layer: Optional[MemoryLayer] = None,
                     limit: int = 20,
                     threshold: float = 0.3):
        """模糊搜索记忆（v5.2.0 新增）

        结合全文搜索和相似度计算，支持拼写纠错和近似匹配。
        """
        return self._storage.fuzzy_search(
            query=query,
            category=category,
            layer=layer,
            limit=limit,
            threshold=threshold,
        )

    def search_history(self, limit: int = 20):
        """获取搜索历史（v5.2.0 新增）"""
        return self._storage.get_search_history(limit)

    def highlight(self, text: str, query: str,
                  before_tag: str = "<mark>",
                  after_tag: str = "</mark>") -> str:
        """高亮搜索关键词（v5.2.0 新增，v5.5.2 增强多关键词支持）"""
        return self._storage.highlight_text(text, query, before_tag, after_tag)

    # ===== TTL / 过期管理（v5.5.2 新增）=====

    def set_ttl(self, memory_id: str, ttl_seconds: float,
                actor: str = "", session_id: str = "") -> bool:
        """为记忆设置 TTL（存活时间）

        v5.5.2 新增。

        Args:
            memory_id: 记忆 ID
            ttl_seconds: 存活秒数；<= 0 表示取消过期（永不过期）
            actor: 操作者
            session_id: 会话 ID

        Returns:
            是否成功
        """
        return self._storage.set_ttl(memory_id, ttl_seconds, actor, session_id)

    def list_expired(self, limit: int = 1000) -> List[MemoryEntry]:
        """列出所有已过期但尚未清理的记忆

        v5.5.2 新增。
        """
        return self._storage.list_expired(limit)

    def purge_expired(self, actor: str = "", session_id: str = "") -> int:
        """清理所有已过期记忆（移入回收站）

        v5.5.2 新增。
        v5.5.3 fix: 清理索引，避免过期记忆仍可搜索

        Returns:
            清理的记忆条数
        """
        # 先获取过期记忆 ID 列表
        expired_entries = self._storage.list_expired(limit=10000)
        expired_ids = [e.id for e in expired_entries]
        
        # 执行清理
        count = self._storage.purge_expired(actor, session_id)
        
        # 清理索引
        for mid in expired_ids:
            try:
                self._index.remove_memory(mid)
            except Exception:
                # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
        
        return count

    # ===== 按分类/标签批量删除（v5.5.2 新增）=====

    def batch_delete_by_category(self, category: str,
                                  actor: str = "", session_id: str = "",
                                  permanent: bool = False) -> int:
        """按分类批量删除记忆（移入回收站或永久删除）

        v5.5.2 新增。
        v5.5.3 fix: 删除后清理索引，避免搜索结果返回已删除记忆

        Args:
            category: 要删除的分类名称
            actor: 操作者
            session_id: 会话 ID
            permanent: True=永久删除，False=移入回收站

        Returns:
            删除的记忆条数
        """
        # 先获取匹配的记忆 ID
        matched_entries = self._storage.list_memories(category=category, limit=100000)
        matched_ids = [e.id for e in matched_entries]
        
        # 执行删除
        count = self._storage.batch_delete_by_category(category, actor, session_id, permanent)
        
        # 清理索引
        for mid in matched_ids:
            try:
                self._index.remove_memory(mid)
            except Exception:
                # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
        
        return count

    def batch_delete_by_tag(self, tag: str,
                             actor: str = "", session_id: str = "",
                             permanent: bool = False) -> int:
        """按标签批量删除记忆（移入回收站或永久删除）

        v5.5.2 新增。
        v5.5.3 fix: 删除后清理索引，避免搜索结果返回已删除记忆
        v5.5.4 fix: 用 storage 层 SQL 过滤替代全表加载，修复大数据量性能问题

        Args:
            tag: 要删除的标签
            actor: 操作者
            session_id: 会话 ID
            permanent: True=永久删除，False=移入回收站

        Returns:
            删除的记忆条数
        """
        # 先获取匹配的记忆 ID（SQL 级过滤，避免全表加载）
        matched_ids = self._storage.get_ids_by_tag(tag)
        
        # 执行删除
        count = self._storage.batch_delete_by_tag(tag, actor, session_id, permanent)
        
        # 清理索引
        for mid in matched_ids:
            try:
                self._index.remove_memory(mid)
            except Exception:
                # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
        
        return count

    # ===== 记忆合并（v5.5.4 新增）=====

    def merge_memories(self, source_id: str, target_id: str,
                       actor: str = "", session_id: str = ""):
        """合并两条记忆

        v5.5.4 新增。

        合并规则：
        - 内容：按行去重合并（target 在前，source 在后）
        - 标签：取并集
        - 重要性：取较高值
        - 层级：取较深层级
        - 访问次数：相加
        - 元数据：合并（target 优先）
        - source 记忆移入回收站

        Args:
            source_id: 源记忆 ID（将被移入回收站）
            target_id: 目标记忆 ID（保留并吸收内容）
            actor: 操作者
            session_id: 会话 ID

        Returns:
            合并后的目标记忆条目，失败返回 None
        """
        if actor:
            source = self._authorized_memory(source_id, actor, session_id)
            target = self._authorized_memory(target_id, actor, session_id)
            if source is None or target is None:
                return None
            if source.source_agent != target.source_agent:
                return None
        result = self._storage.merge_memories(source_id, target_id, actor, session_id)
        if result:
            # 更新内存索引
            try:
                self._index.remove_memory(source_id)
            except Exception:
                # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
            try:
                self._index.remove_memory(target_id)
                self._index.index_memory(target_id, result.content, {
                    "category": result.category,
                    "tags": result.tags or [],
                })
            except Exception:
                # 索引重建失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
            # 发布事件（惰性初始化 EventBus；v6.9.27 O10 收口 ModuleRegistry）
            try:
                bus = self._module_registry.get("event_bus")
                bus.publish("memory_updated", {
                    "memory_id": target_id,
                    "actor": actor,
                    "session_id": session_id,
                    "merge_from": source_id,
                })
                bus.publish("memory_deleted", {
                    "memory_id": source_id,
                    "actor": actor,
                    "session_id": session_id,
                    "soft_delete": True,
                    "merge_into": target_id,
                })
            except Exception as e:
                logger.warning("EventBus publish failed: %s", e)
        return result

    # ===== 最常访问 / 最近访问（v5.5.4 新增）=====

    def most_accessed(self, limit: int = 10,
                      category: Optional[str] = None,
                      layer: Optional[MemoryLayer] = None) -> list:
        """按访问次数降序返回最常访问的记忆

        v5.5.4 新增。

        Args:
            limit: 返回数量上限
            category: 按分类筛选（可选）
            layer: 按层级筛选（可选）

        Returns:
            记忆条目列表
        """
        return self._storage.most_accessed(limit, category, layer)

    def recently_accessed(self, limit: int = 10,
                          category: Optional[str] = None,
                          layer: Optional[MemoryLayer] = None) -> list:
        """按最近访问时间降序返回最近访问的记忆

        v5.5.4 新增。

        Args:
            limit: 返回数量上限
            category: 按分类筛选（可选）
            layer: 按层级筛选（可选）

        Returns:
            记忆条目列表
        """
        return self._storage.recently_accessed(limit, category, layer)

    # ===== 按筛选批量更新（v5.5.4 新增）=====

    def bulk_update_by_filter(self,
                              category: Optional[str] = None,
                              tag: Optional[str] = None,
                              updates: Optional[Dict[str, Any]] = None,
                              actor: str = "",
                              session_id: str = "") -> int:
        """按分类或标签筛选后批量更新记忆

        v5.5.4 新增。

        支持的更新字段：
        - new_category: 新分类
        - new_layer: 新层级
        - new_importance: 新重要性 (0-10)
        - new_privacy: 新隐私级别
        - add_tags: 要添加的标签列表
        - remove_tags: 要移除的标签列表
        - starred: 是否星标 (bool)
        - pinned: 是否置顶 (bool)

        Args:
            category: 按分类筛选
            tag: 按标签筛选
            updates: 要更新的字段字典
            actor: 操作者
            session_id: 会话 ID

        Returns:
            更新的记忆条数
        """
        count = self._storage.bulk_update_by_filter(category, tag, updates, actor, session_id)
        if count > 0:
            # 标记索引需要重新水合（批量更新可能影响大量条目）
            self._index._dirty = True
        return count

    # ===== 标签统计（v5.5.4 新增）=====

    def tag_stats(self, limit: int = 20) -> Dict[str, Any]:
        """标签统计信息

        v5.5.4 新增。

        Args:
            limit: Top 标签数量

        Returns:
            统计字典
        """
        return self._storage.tag_stats(limit)

    # ===== 索引一致性检查（v5.5.4 新增）=====

    def check_index_consistency(self) -> Dict[str, Any]:
        """检查 FTS5 索引与主表的一致性

        v5.5.4 新增。

        Returns:
            检查结果字典
        """
        return self._storage.check_index_consistency()

    # ===== 记忆分层与时间衰减（v5.5.5 新增）=====

    def memory_decay_weights(self, memory_id: str) -> Dict[str, float]:
        """计算单条记忆的综合权重（近期度、重要度、访问频率、强度）

        v5.5.5 新增。模仿人脑记忆模式，用于检索排序和自动分层。

        Args:
            memory_id: 记忆 ID

        Returns:
            包含各权重分量和 final_score 的字典
        """
        return self._storage.memory_decay_weights(memory_id)

    def auto_layer_consolidate(self, dry_run: bool = False) -> Dict[str, Any]:
        """自动记忆分层整合

        v5.5.5 新增。基于综合权重自动调整记忆层级：
        - 升级：访问频繁、重要度高的记忆向更高层级迁移
        - 降级：长期未访问、权重低的记忆向更低层级迁移
        - 低优先级标记：权重极低的短时记忆标记为低优先级

        Args:
            dry_run: True=只统计不实际修改

        Returns:
            {promoted, demoted, low_priority, dry_run, details}
        """
        result = self._storage.auto_layer_consolidate(dry_run)
        if not dry_run and result.get("promoted", 0) + result.get("demoted", 0) > 0:
            # 重建索引以反映层级变化
            try:
                self._index = IndexEngine()
                self._rebuild_index_from_storage()
            except Exception:
                # 索引重建失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
        return result

    def layered_retrieval(self, query: str, limit: int = 20, min_score: float = 0.1) -> List[Any]:
        """分层检索记忆

        v5.5.5 新增。按层级优先级检索：
        PERMANENT（30%）→ LONG_TERM（50%）→ SHORT_TERM（20%）
        过滤低权重记忆，按综合权重排序返回。

        Args:
            query: 检索关键词
            limit: 返回数量上限
            min_score: 最低权重阈值

        Returns:
            记忆条目列表
        """
        return self._storage.layered_retrieval(query, limit, min_score)

    def get_memory_layers_stats(self) -> Dict[str, Any]:
        """获取各层记忆统计

        v5.5.5 新增。返回每层的数量、平均重要度、平均访问次数等。
        """
        return self._storage.get_memory_layers_stats()

    # ===== 硬件自适应与缓存（v5.5.5 新增）=====

    def get_hardware_profile(self) -> Dict[str, Any]:
        """获取硬件性能画像

        v5.5.5 新增。自动检测 CPU、内存、磁盘性能，给出性能级别和推荐配置。
        """
        return self._storage.get_hardware_profile()

    def get_cache_stats(self) -> Dict[str, Any]:
        """获取记忆缓存统计

        v5.5.5 新增。返回缓存大小、命中率等统计信息。
        """
        return self._storage.get_cache_stats()

    def adapt_retrieval_params(self, base_limit: int = 20) -> Dict[str, Any]:
        """根据硬件性能自适应调整检索参数

        v5.5.5 新增。低配设备自动减少检索数量和深度，
        高性能设备放开检索深度以获得更全面的结果。

        Args:
            base_limit: 基础检索数量

        Returns:
            {limit, depth, use_vector, use_fts}
        """
        return self._storage.adapt_retrieval_params(base_limit)

    # ===== 前置过滤与冲突检测（v5.5.5 新增）=====

    def prefilter_memories(self, memory_ids: List[str], query: str = "") -> Dict[str, Any]:
        """前置过滤：送入大模型前筛掉重复、低关联、过期的记忆

        v5.5.5 新增。四步过滤：
        1. 去重（内容相似度 >= 0.85 只保留最新）
        2. 低关联过滤（与 query 相关性 < 0.2 移除）
        3. 过期过滤（已过期记忆移除）
        4. 低质量过滤（内容过短或纯空白移除）

        Args:
            memory_ids: 候选记忆 ID 列表
            query: 可选查询词，用于相关性计算

        Returns:
            {kept, removed, reasons, stats}
        """
        return self._storage.prefilter_memories(memory_ids, query)

    def detect_conflicts(self, memory_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """检测记忆中的事实冲突

        v5.5.5 新增。检测四种冲突类型：
        - value_update: 数值/价格等矛盾
        - timeline_inconsistency: 时间线不一致
        - factual_contradiction: 事实陈述矛盾（否定词检测）
        - 标签冲突

        Args:
            memory_ids: 可选，只检测指定记忆；不传则检测所有

        Returns:
            冲突列表，按置信度降序
        """
        return self._storage.detect_conflicts(memory_ids)

    def memory_report(self) -> Dict[str, Any]:
        """记忆健康报告（v5.9.0 新增）

        统计四层规模、TTL 过期、回收站、冲突审计、FTS 一致性、
        数据库健康与加密状态；不含任何记忆明文内容，可安全用于
        已认证的管理端点 / CLI / MCP。
        """
        return self._storage.memory_report()

    def privacy_report(self) -> Dict[str, Any]:
        """隐私健康体检（v5.9.2 新增）

        隐私等级分布、STRICT 保护、回收站可擦除、审计事件概览、
        加密与密钥文件状态、联邦共享面；不含任何记忆明文内容。
        """
        rep = self._storage.privacy_report()
        try:
            rep["federated_shared_count"] = len(self.federated.shared_memories)
        except Exception:
            rep["federated_shared_count"] = 0
        if rep.get("encrypted_at_rest") and rep.get("key_file_mode") is None:
            try:
                kf = Path(getattr(self.config, "key_file", "") or "")
                if kf.exists():
                    rep["key_file_mode"] = oct(kf.stat().st_mode & 0o777)
            except (OSError, TypeError):
                rep["key_file_mode"] = None
        return rep

    def export_audit(self, limit: int = 1000, since: float = 0.0,
                     actor: str = "") -> List[Dict[str, Any]]:
        """导出审计日志（v5.9.0 新增，GDPR/取证）

        按时间倒序返回机器可读审计条目，支持 limit / since / actor 过滤。
        """
        return self._storage.export_audit(limit=limit, since=since, actor=actor)

    def resolve_conflict(self, conflict: Dict[str, Any], strategy: str = "auto") -> Optional[str]:
        """解决记忆冲突

        v5.5.5 新增。

        Args:
            conflict: detect_conflicts 返回的冲突对象
            strategy: auto / keep_a / keep_b / merge

        Returns:
            保留的记忆 ID
        """
        result = self._storage.resolve_conflict(conflict, strategy)
        if result:
            # 清理索引
            try:
                if strategy == "keep_a" and conflict.get("memory_b_id"):
                    self._index.remove_memory(conflict["memory_b_id"])
                elif strategy == "keep_b" and conflict.get("memory_a_id"):
                    self._index.remove_memory(conflict["memory_a_id"])
            except Exception:
                # 索引清理失败不阻断主流程：检索可回退 FTS5/fuzzy 持久层
                pass
        return result

    def get_conflict_stats(self) -> Dict[str, Any]:
        """获取冲突统计

        v5.5.5 新增。返回总冲突数、各类型数量、置信度分布等。
        """
        return self._storage.get_conflict_stats()

    # ===== 标签批量管理（v5.2.0 新增）=====

    def batch_add_tags(self, entry_ids: List[str], tags: List[str],
                       actor: str = "", session_id: str = "") -> int:
        """批量添加标签（v5.2.0 新增）"""
        return self._storage.batch_add_tags(entry_ids, tags, actor, session_id)

    def batch_remove_tags(self, entry_ids: List[str], tags: List[str],
                          actor: str = "", session_id: str = "") -> int:
        """批量移除标签（v5.2.0 新增）"""
        return self._storage.batch_remove_tags(entry_ids, tags, actor, session_id)

    def merge_tags(self, source_tags: List[str], target_tag: str,
                   actor: str = "", session_id: str = "") -> int:
        """合并多个标签为一个标签（v5.2.0 新增）"""
        return self._storage.merge_tags(source_tags, target_tag, actor, session_id)

    def add_tags_by_category(self, category: str, tags: List[str],
                             actor: str = "", session_id: str = "") -> int:
        """按分类批量添加标签（v5.2.0 新增）"""
        return self._storage.add_tags_by_category(category, tags, actor, session_id)

    # ===== 数据备份与恢复（v5.2.0 新增）=====

    def create_backup(self, backup_dir: str = "./data/backups") -> Dict[str, Any]:
        """创建数据库备份（v5.2.0 新增）"""
        return self._storage.create_backup(backup_dir)

    def list_backups(self, backup_dir: str = "./data/backups"):
        """列出所有备份（v5.2.0 新增）"""
        return self._storage.list_backups(backup_dir)

    @staticmethod
    def restore_backup(backup_path: str, db_path: str,
                       key_file: Optional[str] = None,
                       force: bool = False) -> dict:
        """安全原子恢复 ZIP 备份（v6.9.27 R7 重写，签名保持不变）

        流程：
        1. 校验归档/manifest/权限；解压到目标同卷临时目录（不裸写在线库）；
        2. 对解压 DB 执行 ``PRAGMA integrity_check``，并校验 ``.key`` JSON 与
           ``verify_blob`` 结构合法性；
        3. 覆盖前把现库（含 WAL 已提交数据）与现 ``.key`` 冷备份到独立目录并
           记录路径；幂等关闭本进程指向目标库的实例连接并清理 ``-wal/-shm``；
        4. 同目录暂存后 ``os.replace`` 原子替换 DB，并立即就位配套 ``.key``
           （0600 权限），随即复核 ``.key`` 与备份字节一致、``verify_blob``
           可解析、DB integrity_check 通过；
        5. 任一环节失败自动回滚原库与原 ``.key``、清理残留并重新初始化
           受影响实例引擎使其可用。

        Args:
            backup_path: 备份 ZIP 文件路径
            db_path: 恢复后的数据库路径
            key_file: 恢复后的密钥文件路径（加密模式必需）
            force: 是否覆盖已存在的文件

        Returns:
            dict with keys（保持原有 7 个 key，另附 cold_backup_dir）:
                - memory_count, encrypted, backup_version, mindforge_version,
                  restored_db, restored_key, restored_at
        """
        import os
        import shutil
        import tempfile
        import time
        import uuid
        import zipfile

        from .encryption import EncryptedBlob

        # v5.6.2 安全修复：路径校验，防路径遍历
        backup = _safe_path(backup_path, must_exist=True,
                            allowed_exts={".zip"}, max_size=2 * 1024 * 1024 * 1024)
        target_db = _safe_path(db_path, allowed_exts={".db"})
        target_key = _safe_path(key_file) if key_file else None

        # 检查目标文件是否已存在
        if target_db.exists() and not force:
            raise FileExistsError(
                f"数据库文件已存在: {target_db}（使用 force=True 覆盖）"
            )
        if target_key and target_key.exists() and not force:
            raise FileExistsError(
                f"密钥文件已存在: {target_key}（使用 force=True 覆盖）"
            )

        target_db_abs = target_db.resolve()
        target_key_abs = target_key.resolve() if target_key else None
        target_db_abs.parent.mkdir(parents=True, exist_ok=True)
        if target_key_abs is not None:
            target_key_abs.parent.mkdir(parents=True, exist_ok=True)

        # 解压到目标库同卷临时目录（保证后续 os.replace 为同文件系统原子改名）
        work_dir = Path(tempfile.mkdtemp(
            prefix=f".{target_db_abs.name}.restore-work-",
            dir=str(target_db_abs.parent)))
        extracted_db = work_dir / "memory.db"
        key_bytes = b""
        cold_dir = None
        cold_db = None
        cold_key = None
        had_db = target_db_abs.exists()
        had_key = bool(target_key_abs and target_key_abs.exists())
        stage_key = None

        try:
            with zipfile.ZipFile(str(backup), "r") as zf:
                if "manifest.json" not in zf.namelist():
                    raise ValueError("备份文件无效：缺少 manifest.json")
                from .storage import _safe_json_loads as _safe_load_manifest
                manifest_raw = zf.read("manifest.json")
                if len(manifest_raw) > 10 * 1024 * 1024:
                    raise ValueError("备份文件无效：manifest.json 过大")
                manifest = _safe_load_manifest(
                    manifest_raw.decode("utf-8"), max_depth=16
                )
                if not isinstance(manifest, dict):
                    raise ValueError("备份文件无效：manifest.json 格式错误")
                if "memory.db" not in zf.namelist():
                    raise ValueError("备份文件无效：缺少 memory.db")
                if zf.getinfo("memory.db").file_size > 16 * 1024 * 1024 * 1024:
                    raise ValueError("备份文件无效：memory.db 解压体积异常超限")

                encrypted = bool(manifest.get("encrypted", False))
                if encrypted:
                    if ".key" not in zf.namelist():
                        raise ValueError("备份文件无效：加密模式但缺少 .key 文件")
                    if not target_key_abs:
                        raise ValueError("加密备份需要指定 key_file 参数")
                    if zf.getinfo(".key").file_size > 1024 * 1024:
                        raise ValueError("备份文件无效：.key 文件异常过大")

                # 流式解压到临时文件（只取固定成员名，无 Zip Slip 面）
                with zf.open("memory.db") as src, open(extracted_db, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                if encrypted:
                    key_bytes = zf.read(".key")

            # 校验解压 DB 完整性
            chk = sqlite3.connect(str(extracted_db))
            try:
                r = chk.execute("PRAGMA integrity_check").fetchone()
            finally:
                chk.close()
            if r is None or str(r[0]).lower() != "ok":
                raise ValueError(
                    f"备份数据库完整性校验失败: {r[0] if r else '无结果'}")
            for sfx in ("-wal", "-shm"):
                Path(str(extracted_db) + sfx).unlink(missing_ok=True)

            # 校验 .key JSON 与 verify_blob 结构
            if encrypted:
                try:
                    kdata = json.loads(key_bytes.decode("utf-8"))
                except Exception as exc:
                    raise ValueError(f"备份中的 .key 不是合法 JSON: {exc}") from exc
                if not isinstance(kdata, dict) or "salt" not in kdata:
                    raise ValueError("备份中的 .key 缺少 salt 字段，格式非法")
                if "verify_blob" in kdata:
                    try:
                        EncryptedBlob.from_dict(kdata["verify_blob"])
                    except Exception as exc:
                        raise ValueError(
                            f"备份中的 .key verify_blob 校验材料损坏: {exc}") from exc

            # 冷备份现库与现 key（只读快照到独立持久目录，不改动原 key 文件内容）
            cold_dir = Path(tempfile.mkdtemp(
                prefix=f".{target_db_abs.name}.pre-restore-cold-",
                dir=str(target_db_abs.parent)))
            if had_db:
                cold_db = cold_dir / "memory.db"
                src_c = sqlite3.connect(target_db_abs.as_uri() + "?mode=ro", uri=True)
                dst_c = sqlite3.connect(str(cold_db))
                try:
                    src_c.backup(dst_c)
                finally:
                    dst_c.close()
                    src_c.close()
            if had_key and target_key_abs is not None:
                cold_key = cold_dir / ".key"
                shutil.copy2(str(target_key_abs), str(cold_key))
                try:
                    os.chmod(str(cold_key), 0o600)
                except OSError:
                    pass
            logger.info("restore_backup 覆盖前冷备份已保存：dir=%s db=%s key=%s",
                        cold_dir, cold_db, cold_key)

            # 幂等关闭本进程内指向目标库的 MindForge 实例存储连接
            live_mfs = []
            for inst in list(MindForge._live_instances):
                try:
                    if (inst.config is not None
                            and Path(inst.config.db_path).resolve() == target_db_abs):
                        live_mfs.append(inst)
                except Exception:
                    continue

            def _close_live() -> None:
                for inst in live_mfs:
                    st = getattr(inst, "_storage", None)
                    if st is not None:
                        try:
                            st.close()
                        except Exception:
                            pass
                        try:
                            st.close_thread_conn()
                        except Exception:
                            pass

            _close_live()
            for sfx in ("-wal", "-shm", "-journal"):
                Path(str(target_db_abs) + sfx).unlink(missing_ok=True)

            # 同卷暂存新 key，便于 DB 替换后立即原子就位
            if encrypted and target_key_abs is not None:
                stage_key = target_key_abs.parent / (
                    f".{target_key_abs.name}.{uuid.uuid4().hex}.tmp")
                with open(stage_key, "wb") as f:
                    f.write(key_bytes)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(str(stage_key), 0o600)

            try:
                os.replace(str(extracted_db), str(target_db_abs))
                if encrypted and target_key_abs is not None and stage_key is not None:
                    os.replace(str(stage_key), str(target_key_abs))
                    try:
                        os.chmod(str(target_key_abs), 0o600)
                    except OSError:
                        pass
                # 非 POSIX 平台容错兜底（POSIX 上再次确保 0600）
                if encrypted and target_key_abs is not None:
                    try:
                        os.chmod(str(target_key_abs), 0o600)
                    except OSError:
                        pass

                # 替换后复核：key 必须是刚备份的那个（字节一致）且 verify_blob 可解析
                if encrypted and target_key_abs is not None:
                    placed_bytes = target_key_abs.read_bytes()
                    if placed_bytes != key_bytes:
                        raise ValueError("就位后的 .key 与备份内容不一致")
                    placed = json.loads(placed_bytes.decode("utf-8"))
                    if "verify_blob" in placed:
                        EncryptedBlob.from_dict(placed["verify_blob"])

                # 替换后 DB 完整性复核
                chk2 = sqlite3.connect(
                    target_db_abs.as_uri() + "?mode=ro", uri=True)
                try:
                    r2 = chk2.execute("PRAGMA integrity_check").fetchone()
                finally:
                    chk2.close()
                if r2 is None or str(r2[0]).lower() != "ok":
                    raise ValueError(
                        f"恢复后数据库完整性校验失败: {r2[0] if r2 else None}")

                # 让受影响的本进程实例在新库上重新初始化引擎
                for inst in live_mfs:
                    try:
                        inst._closed = False
                        if not getattr(inst, "_pending_encryption", False):
                            inst._init_storage()
                            inst._init_index()
                            inst._init_query()
                            inst._key_generation = inst._read_db_key_generation()
                            inst._storage._get_conn().execute(
                                "SELECT 1").fetchone()
                    except Exception as inst_err:
                        logger.warning("恢复后实例存储热重建跳过: %s", inst_err)
            except Exception as exc:
                # 失败回滚：恢复原库与原 key、清 -wal/-shm、重新初始化实例引擎
                _close_live()
                try:
                    for sfx in ("-wal", "-shm", "-journal"):
                        Path(str(target_db_abs) + sfx).unlink(missing_ok=True)
                    if cold_db is not None and cold_db.exists():
                        rb_tmp = target_db_abs.parent / (
                            f".{target_db_abs.name}.rb.{uuid.uuid4().hex}.tmp")
                        shutil.copy2(str(cold_db), str(rb_tmp))
                        os.replace(str(rb_tmp), str(target_db_abs))
                    elif not had_db:
                        target_db_abs.unlink(missing_ok=True)
                    if target_key_abs is not None:
                        if cold_key is not None and cold_key.exists():
                            rk_tmp = target_key_abs.parent / (
                                f".{target_key_abs.name}.rb.{uuid.uuid4().hex}.tmp")
                            shutil.copy2(str(cold_key), str(rk_tmp))
                            os.replace(str(rk_tmp), str(target_key_abs))
                        elif not had_key:
                            target_key_abs.unlink(missing_ok=True)
                except Exception as rb_err:
                    logger.error("restore_backup 回滚异常（冷备份在 %s）: %s",
                                 cold_dir, rb_err, exc_info=True)
                    raise RuntimeError(
                        f"恢复失败且自动回滚异常，请手动使用冷备份目录 {cold_dir} "
                        f"恢复（原始错误: {exc}）") from exc
                for inst in live_mfs:
                    try:
                        if not getattr(inst, "_pending_encryption", False):
                            inst._init_storage()
                            inst._key_generation = inst._read_db_key_generation()
                    except Exception:
                        logger.debug("回滚后实例重初始化跳过", exc_info=True)
                raise RuntimeError(
                    f"restore_backup 恢复失败，已回滚原库与原密钥: {exc}") from exc

            restored_key = (
                str(target_key_abs) if (encrypted and target_key_abs) else None)
            return {
                "memory_count": manifest.get("memory_count", 0),
                "encrypted": manifest.get("encrypted", False),
                "backup_version": manifest.get("backup_version", "unknown"),
                "mindforge_version": manifest.get("mindforge_version", "unknown"),
                "restored_db": str(target_db_abs),
                "restored_key": restored_key,
                "restored_at": time.time(),
                "cold_backup_dir": str(cold_dir) if cold_dir else None,
            }
        finally:
            try:
                if stage_key is not None and stage_key.exists():
                    stage_key.unlink()
            except OSError:
                pass
            shutil.rmtree(str(work_dir), ignore_errors=True)

    def delete_old_backups(self, backup_dir: str = "./data/backups",
                           keep_count: int = 10) -> int:
        """删除旧备份，保留最新的 N 个（v5.2.0 新增）"""
        return self._storage.delete_old_backups(backup_dir, keep_count)

    # ===== AI 短剧记忆模块（v5.2.1 新增）=====

    # --- 短剧系列 ---

    def add_drama(self,
                  title: str,
                  genre: str = "other",
                  total_episodes: int = 0,
                  status: str = "planned",
                  platform: str = "",
                  rating: float = 0.0,
                  description: str = "",
                  tags: Optional[List[str]] = None,
                  cover_url: str = "",
                  metadata: Optional[Dict[str, Any]] = None):
        """添加短剧（v5.2.1 新增）"""
        return self._storage.add_drama(
            title=title,
            genre=DramaGenre.from_string(genre),
            total_episodes=total_episodes,
            status=DramaStatus.from_string(status),
            platform=platform,
            rating=rating,
            description=description,
            tags=tags,
            cover_url=cover_url,
            metadata=metadata,
        )

    def get_drama(self, drama_id: str):
        """获取短剧详情（v5.2.1 新增）"""
        return self._storage.get_drama(drama_id)

    def list_dramas(self,
                    genre: Optional[str] = None,
                    status: Optional[str] = None,
                    platform: Optional[str] = None,
                    min_rating: float = 0.0,
                    limit: int = 50,
                    offset: int = 0,
                    sort_by: str = "updated_at",
                    sort_order: str = "desc"):
        """列出短剧（v5.2.1 新增）"""
        return self._storage.list_dramas(
            genre=DramaGenre.from_string(genre) if genre else None,
            status=DramaStatus.from_string(status) if status else None,
            platform=platform,
            min_rating=min_rating,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    def update_drama(self,
                     drama_id: str,
                     title: Optional[str] = None,
                     genre: Optional[str] = None,
                     total_episodes: Optional[int] = None,
                     current_episode: Optional[int] = None,
                     status: Optional[str] = None,
                     platform: Optional[str] = None,
                     rating: Optional[float] = None,
                     description: Optional[str] = None,
                     tags: Optional[List[str]] = None,
                     cover_url: Optional[str] = None,
                     metadata: Optional[Dict[str, Any]] = None,
                     mark_watched: bool = False) -> bool:
        """更新短剧信息（v5.2.1 新增）"""
        return self._storage.update_drama(
            drama_id=drama_id,
            title=title,
            genre=DramaGenre.from_string(genre) if genre else None,
            total_episodes=total_episodes,
            current_episode=current_episode,
            status=DramaStatus.from_string(status) if status else None,
            platform=platform,
            rating=rating,
            description=description,
            tags=tags,
            cover_url=cover_url,
            metadata=metadata,
            mark_watched=mark_watched,
        )

    def delete_drama(self, drama_id: str) -> bool:
        """删除短剧（v5.2.1 新增）"""
        return self._storage.delete_drama(drama_id)

    def drama_stats(self) -> Dict[str, Any]:
        """短剧统计（v5.2.1 新增）"""
        return self._storage.drama_stats()

    # --- 短剧场次 ---

    def add_scene(self,
                  drama_id: str,
                  episode: int,
                  scene_number: int,
                  title: str,
                  content: str = "",
                  location: str = "",
                  time_of_day: str = "",
                  tags: Optional[List[str]] = None,
                  metadata: Optional[Dict[str, Any]] = None):
        """添加短剧场次（v5.2.1 新增）"""
        return self._storage.add_scene(
            drama_id=drama_id,
            episode=episode,
            scene_number=scene_number,
            title=title,
            content=content,
            location=location,
            time_of_day=time_of_day,
            tags=tags,
            metadata=metadata,
        )

    def get_scene(self, scene_id: str):
        """获取场次详情（v5.2.1 新增）"""
        return self._storage.get_scene(scene_id)

    def list_scenes(self,
                    drama_id: Optional[str] = None,
                    episode: Optional[int] = None,
                    limit: int = 100,
                    offset: int = 0):
        """列出短剧场次（v5.2.1 新增）"""
        return self._storage.list_scenes(
            drama_id=drama_id,
            episode=episode,
            limit=limit,
            offset=offset,
        )

    def update_scene(self,
                     scene_id: str,
                     title: Optional[str] = None,
                     content: Optional[str] = None,
                     location: Optional[str] = None,
                     time_of_day: Optional[str] = None,
                     tags: Optional[List[str]] = None,
                     metadata: Optional[Dict[str, Any]] = None) -> bool:
        """更新场次（v5.2.1 新增）"""
        return self._storage.update_scene(
            scene_id=scene_id,
            title=title,
            content=content,
            location=location,
            time_of_day=time_of_day,
            tags=tags,
            metadata=metadata,
        )

    def delete_scene(self, scene_id: str) -> bool:
        """删除场次（v5.2.1 新增）"""
        return self._storage.delete_scene(scene_id)

    # --- 短剧角色 ---

    def add_character(self,
                      drama_id: str,
                      name: str,
                      role: str = "supporting",
                      actor: str = "",
                      description: str = "",
                      personality: str = "",
                      avatar_url: str = "",
                      tags: Optional[List[str]] = None,
                      metadata: Optional[Dict[str, Any]] = None):
        """添加短剧角色（v5.2.1 新增）"""
        return self._storage.add_character(
            drama_id=drama_id,
            name=name,
            role=role,
            actor=actor,
            description=description,
            personality=personality,
            avatar_url=avatar_url,
            tags=tags,
            metadata=metadata,
        )

    def get_character(self, char_id: str):
        """获取角色详情（v5.2.1 新增）"""
        return self._storage.get_character(char_id)

    def list_characters(self,
                        drama_id: Optional[str] = None,
                        role: Optional[str] = None,
                        limit: int = 100,
                        offset: int = 0):
        """列出短剧角色（v5.2.1 新增）"""
        return self._storage.list_characters(
            drama_id=drama_id,
            role=role,
            limit=limit,
            offset=offset,
        )

    def update_character(self,
                         char_id: str,
                         name: Optional[str] = None,
                         role: Optional[str] = None,
                         actor: Optional[str] = None,
                         description: Optional[str] = None,
                         personality: Optional[str] = None,
                         avatar_url: Optional[str] = None,
                         tags: Optional[List[str]] = None,
                         metadata: Optional[Dict[str, Any]] = None) -> bool:
        """更新角色信息（v5.2.1 新增）"""
        return self._storage.update_character(
            char_id=char_id,
            name=name,
            role=role,
            actor=actor,
            description=description,
            personality=personality,
            avatar_url=avatar_url,
            tags=tags,
            metadata=metadata,
        )

    def delete_character(self, char_id: str) -> bool:
        """删除角色（v5.2.1 新增）"""
        return self._storage.delete_character(char_id)

    # --- 短剧台词 ---

    def add_line(self,
                 drama_id: str,
                 line_text: str,
                 scene_id: str = "",
                 character_id: str = "",
                 character_name: str = "",
                 context: str = "",
                 episode: int = 0,
                 timestamp: str = "",
                 is_classic: bool = False,
                 tags: Optional[List[str]] = None,
                 metadata: Optional[Dict[str, Any]] = None):
        """添加短剧台词（v5.2.1 新增）"""
        return self._storage.add_line(
            drama_id=drama_id,
            line_text=line_text,
            scene_id=scene_id,
            character_id=character_id,
            character_name=character_name,
            context=context,
            episode=episode,
            timestamp=timestamp,
            is_classic=is_classic,
            tags=tags,
            metadata=metadata,
        )

    def get_line(self, line_id: str):
        """获取台词详情（v5.2.1 新增）"""
        return self._storage.get_line(line_id)

    def list_lines(self,
                   drama_id: Optional[str] = None,
                   scene_id: Optional[str] = None,
                   character_id: Optional[str] = None,
                   is_classic: Optional[bool] = None,
                   episode: Optional[int] = None,
                   limit: int = 100,
                   offset: int = 0):
        """列出台词（v5.2.1 新增）"""
        return self._storage.list_lines(
            drama_id=drama_id,
            scene_id=scene_id,
            character_id=character_id,
            is_classic=is_classic,
            episode=episode,
            limit=limit,
            offset=offset,
        )

    def update_line(self,
                    line_id: str,
                    line_text: Optional[str] = None,
                    character_name: Optional[str] = None,
                    context: Optional[str] = None,
                    is_classic: Optional[bool] = None,
                    tags: Optional[List[str]] = None,
                    metadata: Optional[Dict[str, Any]] = None) -> bool:
        """更新台词（v5.2.1 新增）"""
        return self._storage.update_line(
            line_id=line_id,
            line_text=line_text,
            character_name=character_name,
            context=context,
            is_classic=is_classic,
            tags=tags,
            metadata=metadata,
        )

    def delete_line(self, line_id: str) -> bool:
        """删除台词（v5.2.1 新增）"""
        return self._storage.delete_line(line_id)

    def search_lines(self,
                     query: str,
                     drama_id: Optional[str] = None,
                     is_classic_only: bool = False,
                     limit: int = 20):
        """搜索台词（v5.2.1 新增）"""
        return self._storage.search_lines(query, drama_id, is_classic_only, limit)

    def classic_lines(self,
                      drama_id: Optional[str] = None,
                      limit: int = 20):
        """获取经典台词（v5.2.1 新增）"""
        return self._storage.classic_lines(drama_id, limit)

    # ===== AI 短剧增强（v5.2.9 新增）=====

    def drama_stars(self,
                    genre: Optional[str] = None,
                    min_rating: float = 0.0,
                    limit: int = 50) -> List[Any]:
        """高分短剧排行榜（v5.2.9 新增，别名 drama-stars）

        Args:
            genre: 类型过滤（枚举白名单内）
            min_rating: 最低评分（0-10）
            limit: 返回数量

        Returns:
            高分短剧列表
        """
        # v5.2.9 安全加固：genre 在 storage 层再做枚举白名单
        min_rating = max(0.0, min(10.0, float(min_rating)))
        limit = max(1, min(1000, int(limit)))
        return self._storage.top_rated_dramas(
            genre=genre, min_rating=min_rating, limit=limit
        )

    def scene_lines(self,
                    scene_id: str,
                    limit: int = 500,
                    offset: int = 0) -> List[Any]:
        """按场次列出台词（v5.2.9 新增）"""
        if not scene_id or not isinstance(scene_id, str):
            return []
        return self._storage.list_lines_by_scene(
            scene_id=scene_id[:64], limit=limit, offset=offset
        )

    def character_lines(self,
                        character_id: str,
                        drama_id: Optional[str] = None,
                        limit: int = 500,
                        offset: int = 0) -> List[Any]:
        """按角色列出台词（v5.2.9 新增）"""
        if not character_id or not isinstance(character_id, str):
            return []
        cid = character_id[:64]
        did = drama_id[:64] if (isinstance(drama_id, str) and drama_id) else None
        return self._storage.list_lines_by_character(
            character_id=cid, drama_id=did, limit=limit, offset=offset
        )

    def import_dramas(self,
                      input_path: str,
                      skip_existing: bool = True) -> Dict[str, int]:
        """从 JSON 批量导入短剧（v5.2.9 新增）

        结构与 export_dramas 相同：{dramas: [{scenes, characters, lines}...]}
        """
        # v5.2.9 安全加固：路径再次校验（storage 层也会再校验一次，双重保险）
        p = _safe_path(input_path, must_exist=True,
                       allowed_exts={".json"}, max_size=500 * 1024 * 1024)
        return self._storage.import_dramas_from_json(
            str(p), skip_existing=bool(skip_existing)
        )

    # ===== v5.2.2 新增功能 =====

    def recommend_dramas(self,
                         genre: Optional[str] = None,
                         min_rating: float = 0.0,
                         exclude_ids: Optional[List[str]] = None,
                         status: Optional[str] = None,
                         limit: int = 5) -> List[Any]:
        """AI 短剧智能推荐（v5.2.2 新增）

        基于用户观看历史和评分，推荐高评分、状态良好的短剧。
        排除已看/弃剧的短剧，优先推荐未观看的高分作品。

        Args:
            genre: 类型筛选（如 "romance"）
            min_rating: 最低评分
            exclude_ids: 排除的短剧 ID 列表
            status: 状态筛选（None 表示全部，'planned' 表示仅推荐未观看的）
            limit: 返回数量

        Returns:
            推荐短剧列表
        """
        exclude = set(exclude_ids or [])

        # v5.2.2 修复：status 参数改为可选，None 时不过滤状态
        if status:
            status_enum = DramaStatus.from_string(status)
        else:
            status_enum = None

        # 获取候选短剧
        candidates = self._storage.list_dramas(
            genre=DramaGenre.from_string(genre) if genre else None,
            min_rating=min_rating,
            status=status_enum,
            limit=500,
        )

        # 过滤排除的
        candidates = [d for d in candidates if d.id not in exclude]

        # v5.2.2 优化：未指定 status 时，自动剔除已弃剧
        if not status:
            candidates = [d for d in candidates if d.status != DramaStatus.DROPPED]

        # 按评分 + 进度综合排序
        def score(drama) -> float:
            base_score = drama.rating * 10
            if drama.cover_url:
                base_score += 1
            if drama.tags and len(drama.tags) > 0:
                base_score += 0.5 * min(len(drama.tags), 5)
            # 已完成的短剧略微加分（因为用户已认可）
            if drama.status == DramaStatus.COMPLETED:
                base_score += 2
            # 计划中的高评分短剧加分
            if drama.status == DramaStatus.PLANNED and drama.rating >= 8.5:
                base_score += 3
            return base_score

        candidates.sort(key=score, reverse=True)
        return candidates[:limit]

    def drama_watching_progress(self) -> Dict[str, Any]:
        """观看进度统计（v5.2.2 新增）

        返回整体观看进度，包括：
        - 总集数（已规划）
        - 已观看集数
        - 完成度百分比
        - 按类型分布
        """
        dramas = self._storage.list_dramas(limit=1000)
        total_planned = sum(d.total_episodes for d in dramas)
        total_watched = sum(d.current_episode for d in dramas)
        progress_by_genre = {}

        for d in dramas:
            genre = d.genre.value
            if genre not in progress_by_genre:
                progress_by_genre[genre] = {
                    "total_planned": 0,
                    "total_watched": 0,
                    "count": 0,
                }
            progress_by_genre[genre]["total_planned"] += d.total_episodes
            progress_by_genre[genre]["total_watched"] += d.current_episode
            progress_by_genre[genre]["count"] += 1

        completion_rate = (total_watched / total_planned * 100) if total_planned > 0 else 0.0

        return {
            "total_dramas": len(dramas),
            "total_planned_episodes": total_planned,
            "total_watched_episodes": total_watched,
            "completion_rate": round(completion_rate, 2),
            "by_genre": progress_by_genre,
        }

    def export_dramas(self, output_path: str, drama_ids: Optional[List[str]] = None) -> int:
        """导出短剧数据（v5.2.2 新增，v5.2.9 安全加固：路径校验 + JSON 注入防护）

        导出短剧及其关联的场次、角色、台词为 JSON 文件。

        Args:
            output_path: 输出文件路径
            drama_ids: 指定导出的短剧 ID 列表（None 表示全部）

        Returns:
            导出的短剧数量
        """
        import json

        if drama_ids:
            # v5.2.9 安全加固：ID 长度限制白名单
            safe_ids = [did[:64] for did in drama_ids if isinstance(did, str) and 1 <= len(did) <= 64]
            dramas = [self._storage.get_drama(did) for did in safe_ids]
            dramas = [d for d in dramas if d is not None]
        else:
            dramas = self._storage.list_dramas(limit=10000)

        export_data = {
            "version": __version__,
            "export_time": "",
            "total": len(dramas),
            "dramas": [],
        }
        from datetime import datetime
        export_data["export_time"] = datetime.now().isoformat()

        for drama in dramas:
            drama_data = drama.to_dict() if hasattr(drama, "to_dict") else vars(drama)
            drama_data["scenes"] = [vars(s) if not hasattr(s, "to_dict") else s.to_dict()
                                     for s in self._storage.list_scenes(drama_id=drama.id, limit=1000)]
            drama_data["characters"] = [vars(c) if not hasattr(c, "to_dict") else c.to_dict()
                                         for c in self._storage.list_characters(drama_id=drama.id, limit=1000)]
            drama_data["lines"] = [vars(ln) if not hasattr(ln, "to_dict") else ln.to_dict()
                                    for ln in self._storage.list_lines(drama_id=drama.id, limit=10000)]
            export_data["dramas"].append(drama_data)

        # v5.2.9 安全加固：路径校验
        path = _safe_path(output_path, allowed_exts={".json"})
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        # v5.2.9 安全加固：权限收紧
        try:
            import stat
            import os
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # v5.5.1: 0600, owner-only
        except (OSError, ImportError):
            pass

        return len(dramas)

    # ===== Agent 记忆优化（v5.2.2 新增）=====

    def agent_stats(self, agent_id: Optional[str] = None) -> Dict[str, Any]:
        """Agent 记忆统计（v5.2.2 新增）

        统计按 Agent 来源分组的记忆数据。

        Args:
            agent_id: 指定 Agent ID（None 表示统计全部 Agent）

        Returns:
            Agent 统计数据
        """
        return self._storage.agent_stats(agent_id)

    def list_by_agent(self,
                      agent_id: str,
                      limit: int = 100,
                      offset: int = 0) -> List[Any]:
        """列出特定 Agent 的记忆（v5.2.2 新增）

        Args:
            agent_id: Agent ID
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            该 Agent 创建的记忆列表
        """
        return self._storage.list_by_agent(agent_id, limit, offset)

    def evolve_memories(self, dry_run: bool = False) -> Dict[str, Any]:
        """记忆演化 - 基于艾宾浩斯遗忘曲线自动升级记忆层级（v5.2.2 新增）

        Args:
            dry_run: 仅统计不执行

        Returns:
            演化统计结果
        """
        return self._storage.evolve_memories(dry_run=dry_run)

    def transfer_agent_memories(self,
                                from_agent: str,
                                to_agent: str,
                                category: Optional[str] = None) -> Dict[str, Any]:
        """Agent 记忆迁移 - 将一个 Agent 的记忆转移给另一个（v5.2.2 新增）

        Args:
            from_agent: 源 Agent ID
            to_agent: 目标 Agent ID
            category: 可选，仅迁移指定分类

        Returns:
            迁移统计
        """
        return self._storage.transfer_agent_memories(
            from_agent=from_agent,
            to_agent=to_agent,
            category=category,
        )

    def clean_agent_memories(self,
                             agent_id: str,
                             older_than_days: int = 90,
                             max_importance: Optional[str] = None,
                             dry_run: bool = False) -> Dict[str, Any]:
        """清理 Agent 的旧记忆（v5.2.2 新增）

        清理指定 Agent 创建的、超过指定天数、重要度低于等于指定级别的记忆，移入回收站。

        Args:
            agent_id: Agent ID
            older_than_days: 清理超过多少天的记忆
            max_importance: 最高清理的重要级别（LOW/MEDIUM/HIGH/CRITICAL），None 表示清理所有
            dry_run: 仅统计不执行

        Returns:
            清理统计
        """
        older_than_days = max(0, min(3650, int(older_than_days)))
        if max_importance:
            try:
                Importance.from_string(max_importance)
            except (ValueError, KeyError):
                max_importance = None
        return self._storage.clean_agent_memories(
            agent_id=agent_id,
            older_than_days=older_than_days,
            max_importance=max_importance,
            dry_run=dry_run,
        )

    def quality_score(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """记忆质量评分（v5.2.2 新增）"""
        return self._storage.quality_score(memory_id)

    # ===== Agent 记忆增强（v5.2.9 新增）=====

    def rank_agents(self,
                    by: str = "count",
                    limit: int = 20) -> List[Dict[str, Any]]:
        """Agent 排行榜（v5.2.9 新增）

        Args:
            by: 排序维度（count / last_active / avg_importance / starred）
            limit: 返回数量

        Returns:
            Agent 排名列表
        """
        # v5.2.9 安全加固：by 白名单枚举
        _ALLOWED = {"count", "last_active", "avg_importance", "starred"}
        if by not in _ALLOWED:
            by = "count"
        limit = max(1, min(1000, int(limit)))
        return self._storage.rank_agents(by=by, limit=limit)

    def forget_agent(self,
                     agent_id: str,
                     min_quality_score: int = 30,
                     older_than_days: int = 30,
                     dry_run: bool = False) -> Dict[str, Any]:
        """遗忘 Agent 的低质量旧记忆（v5.2.9 新增，代理 forget_agent_memories）"""
        # v5.2.9 安全加固：参数边界
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"evaluated": 0, "selected": 0, "cleaned": 0, "error": "无效 agent_id"}
        min_quality_score = max(0, min(100, int(min_quality_score)))
        older_than_days = max(0, int(older_than_days))
        return self._storage.forget_agent_memories(
            agent_id=agent_id[:128],
            min_quality_score=min_quality_score,
            older_than_days=older_than_days,
            dry_run=dry_run,
            actor="cli",
            session_id="forget",
        )

    # ===== Agent 记忆增强（v5.3.0 新增）=====

    def agent_profile(self, agent_id: str) -> Dict[str, Any]:
        """Agent 记忆画像（v5.3.0 新增）

        聚合分析指定 Agent 的记忆全景。
        """
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"error": "无效 agent_id"}
        return self._storage.agent_profile(agent_id[:128])

    def merge_agents(self,
                     from_agent: str,
                     to_agent: str,
                     dedup: str = "exact",
                     dry_run: bool = False) -> Dict[str, Any]:
        """合并两个 Agent 的记忆（v5.3.0 新增）

        Args:
            from_agent: 源 Agent ID
            to_agent: 目标 Agent ID
            dedup: 去重模式（exact / none）
            dry_run: 仅预览
        """
        # v5.3.0 安全加固
        _ALLOWED_DEDUP = {"exact", "none"}
        if dedup not in _ALLOWED_DEDUP:
            dedup = "exact"
        if not from_agent or not isinstance(from_agent, str) or len(from_agent) > 128:
            return {"evaluated": 0, "migrated": 0, "error": "无效 from_agent"}
        if not to_agent or not isinstance(to_agent, str) or len(to_agent) > 128:
            return {"evaluated": 0, "migrated": 0, "error": "无效 to_agent"}
        return self._storage.merge_agent_memories(
            from_agent=from_agent[:128],
            to_agent=to_agent[:128],
            dedup=dedup,
            dry_run=dry_run,
            actor="cli",
            session_id="merge",
        )

    def export_agent(self,
                     agent_id: str,
                     output_path: str,
                     include_audit: bool = False) -> Dict[str, Any]:
        """导出 Agent 全部记忆为独立 JSON 包（v5.3.0 新增）"""
        if not agent_id or not isinstance(agent_id, str) or len(agent_id) > 128:
            return {"error": "无效 agent_id"}
        # 路径校验（mindforge 层 + storage 层双重）
        _safe_path(output_path, allowed_exts={".json"})
        return self._storage.export_agent_memories(
            agent_id=agent_id[:128],
            output_path=output_path,
            include_audit=bool(include_audit),
        )

    # ===== AI 短剧增强（v5.3.0 新增）=====

    def drama_info(self, drama_id: str) -> Optional[Dict[str, Any]]:
        """短剧深度统计（v5.3.0 新增）

        台词数/角色数/场次数/总字数/经典占比/每集分布/角色 Top-5。
        """
        if not drama_id or not isinstance(drama_id, str):
            return None
        return self._storage.drama_detail_stats(drama_id[:64])

    def random_lines(self,
                     drama_id: Optional[str] = None,
                     character_id: Optional[str] = None,
                     is_classic: Optional[bool] = None,
                     count: int = 1) -> List[Any]:
        """随机抽取台词（v5.3.0 新增）"""
        count = max(1, min(100, int(count)))
        did = drama_id[:64] if (isinstance(drama_id, str) and drama_id) else None
        cid = character_id[:64] if (isinstance(character_id, str) and character_id) else None
        return self._storage.random_lines(
            drama_id=did, character_id=cid,
            is_classic=is_classic, count=count,
        )

    def character_profile(self,
                          character_id: str,
                          drama_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """角色画像分析（v5.3.0 新增）"""
        if not character_id or not isinstance(character_id, str):
            return None
        cid = character_id[:64]
        did = drama_id[:64] if (isinstance(drama_id, str) and drama_id) else None
        return self._storage.character_profile(character_id=cid, drama_id=did)

    # ===== v5.3.1 新增 =====

    def agent_search(self,
                     agent_id: str,
                     keyword: str,
                     limit: int = 50,
                     offset: int = 0) -> List[Any]:
        """在指定 Agent 的记忆中搜索关键词（v5.3.1 新增）

        Args:
            agent_id: Agent ID
            keyword: 搜索关键词
            limit: 返回数量上限
            offset: 偏移量

        Returns:
            匹配的记忆列表
        """
        if not agent_id or not isinstance(agent_id, str):
            return []
        if not keyword or not isinstance(keyword, str):
            return []
        # v5.3.1 安全加固：Unicode 控制字符过滤
        import unicodedata
        keyword = "".join(c for c in keyword if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        keyword = keyword[:200]
        agent_id = agent_id[:128]

        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))
        return self._storage.search_agent_memories(agent_id, keyword, limit, offset)

    def agent_compare(self,
                      agent_a: str,
                      agent_b: str) -> Dict[str, Any]:
        """对比两个 Agent 的记忆差异（v5.3.1 新增）

        Args:
            agent_a: Agent A ID
            agent_b: Agent B ID

        Returns:
            对比结果：各自记忆数、共同分类、独有分类、共同标签
        """
        if not agent_a or not isinstance(agent_a, str):
            return {"error": "Agent A ID 不能为空"}
        if not agent_b or not isinstance(agent_b, str):
            return {"error": "Agent B ID 不能为空"}
        return self._storage.compare_agents(agent_a[:128], agent_b[:128])

    def drama_search(self,
                     keyword: str,
                     genre: Optional[str] = None,
                     min_rating: float = 0.0,
                     limit: int = 50,
                     offset: int = 0) -> List[Any]:
        """按关键词搜索短剧（v5.3.1 新增）

        Args:
            keyword: 搜索关键词（匹配标题/描述/标签）
            genre: 类型过滤
            min_rating: 最低评分
            limit: 返回数量上限
            offset: 偏移量

        Returns:
            匹配的短剧列表
        """
        if not keyword or not isinstance(keyword, str):
            return []
        # v5.3.1 安全加固：Unicode 控制字符过滤
        import unicodedata
        keyword = "".join(c for c in keyword if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        keyword = keyword[:200]

        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))
        min_rating = max(0.0, min(10.0, float(min_rating)))

        # v5.5.0 修复：genre 枚举白名单与 DramaGenre 枚举对齐
        valid_genres = {"ROMANCE", "SUSPENSE", "COMEDY", "ACTION", "HORROR",
                        "SCIFI", "FANTASY", "DRAMA", "OTHER"}
        if genre and genre.upper() not in valid_genres:
            genre = None

        return self._storage.search_dramas(keyword, genre, min_rating, limit, offset)

    def character_ranking(self,
                          drama_id: Optional[str] = None,
                          sort_by: str = "lines",
                          limit: int = 20) -> List[Dict[str, Any]]:
        """角色台词排行榜（v5.3.1 新增）

        Args:
            drama_id: 限定短剧（可选）
            sort_by: 排序维度 lines/classic/scenes
            limit: 返回数量上限

        Returns:
            角色排行列表
        """
        limit = max(1, min(100, int(limit)))
        # v5.3.1 安全加固：sort_by 枚举白名单
        valid_sorts = {"lines", "classic", "scenes"}
        if sort_by not in valid_sorts:
            sort_by = "lines"
        did = drama_id[:64] if (isinstance(drama_id, str) and drama_id) else None
        return self._storage.character_ranking(drama_id=did, sort_by=sort_by, limit=limit)

    # ===== v5.3.2 新增 =====

    def agent_diff(self,
                   agent_id: str,
                   days_a: int = 7,
                   days_b: int = 1) -> Dict[str, Any]:
        """对比同一 Agent 在不同时间段的记忆差异（v5.3.2 新增）

        Args:
            agent_id: Agent ID
            days_a: 时间段 A 回溯天数
            days_b: 时间段 B 回溯天数

        Returns:
            差异报告字典
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        # v5.3.2 安全：Unicode 控制字符过滤 + 长度上限
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128] if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days_a = max(1, min(3650, int(days_a)))
        days_b = max(1, min(3650, int(days_b)))
        return self._storage.agent_diff_memories(agent_id, days_a, days_b)

    def agent_purge(self,
                    agent_id: str,
                    actor: str = "system",
                    session_id: str = "",
                    dry_run: bool = True) -> Dict[str, Any]:
        """清空指定 Agent 的全部记忆（v5.3.2 新增，高危操作）

        Args:
            agent_id: 目标 Agent ID
            actor: 操作者（审计日志）
            session_id: 会话 ID
            dry_run: True=仅预览，False=实际执行

        Returns:
            清理结果字典
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128] if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        actor = (actor or "system")[:64]
        session_id = (session_id or "")[:64]
        return self._storage.agent_purge(agent_id, actor, session_id, dry_run)

    def drama_progress(self,
                       drama_id: str,
                       current_episode: int,
                       status: Optional[str] = None,
                       user_rating: Optional[float] = None,
                       actor: str = "system") -> Dict[str, Any]:
        """更新短剧观看进度（v5.3.2 新增）

        Args:
            drama_id: 短剧 ID
            current_episode: 当前看到第几集（≥1）
            status: WATCHING/COMPLETED/DROPPED/PLANNING
            user_rating: 用户评分 0-10
            actor: 操作者

        Returns:
            更新结果字典
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64] if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        current_episode = max(1, min(10000, int(current_episode)))
        if user_rating is not None:
            user_rating = max(0.0, min(10.0, float(user_rating)))
        # v5.5.0 修复：status 枚举白名单与 DramaStatus 枚举对齐
        valid_status = {"WATCHING", "COMPLETED", "DROPPED", "PLANNED"}
        if status:
            status = status.upper()
            if status not in valid_status:
                status = None
        actor = (actor or "system")[:64]
        return self._storage.drama_update_progress(
            drama_id, current_episode, status, user_rating, actor)

    def drama_recommend_v2(self,
                           genre: Optional[str] = None,
                           min_rating: float = 0.0,
                           mode: str = "unwatched",
                           limit: int = 20) -> List[Dict[str, Any]]:
        """短剧智能推荐 v2（v5.3.2 新增）

        Args:
            genre: 类型过滤
            min_rating: 最低评分（0-10）
            mode: unwatched/watching/dropped/all
            limit: 返回数量上限（1-200）

        Returns:
            推荐短剧列表
        """
        limit = max(1, min(200, int(limit)))
        min_rating = max(0.0, min(10.0, float(min_rating)))
        # v5.5.0 修复：genre 枚举白名单与 DramaGenre 枚举对齐
        valid_genres = {"ROMANCE", "SUSPENSE", "COMEDY", "ACTION", "HORROR",
                        "SCIFI", "FANTASY", "DRAMA", "OTHER"}
        if genre:
            genre = genre.upper()
            if genre not in valid_genres:
                genre = None
        valid_modes = {"unwatched", "watching", "dropped", "all"}
        if mode not in valid_modes:
            mode = "unwatched"
        return self._storage.drama_recommend_v2(genre, min_rating, mode, limit)

    # ===== v5.3.3 新增 =====

    def agent_timeline(self,
                       agent_id: str,
                       days: int = 30) -> Dict[str, Any]:
        """Agent 记忆时间线分析（v5.3.3 新增）

        按天/小时统计记忆创建趋势，识别活跃时段和趋势方向。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            时间线分析：按天计数、按小时分布、活跃峰、趋势(rising/declining/stable)
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        # v5.3.3 安全加固：Unicode 控制字符过滤 + 长度上限
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_timeline(agent_id, days)

    def agent_heatmap(self,
                      agent_id: str,
                      days: int = 30) -> Dict[str, Any]:
        """Agent 记忆热力图矩阵（v5.3.3 新增）

        生成 分类 × 重要度 的记忆密度矩阵。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            热力图矩阵：分类行 × 重要度列的计数矩阵 + 行列总计 + 密度最高单元格
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        # v5.3.3 安全加固：Unicode 控制字符过滤 + 长度上限
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_heatmap(agent_id, days)

    def drama_binge(self,
                    drama_id: Optional[str] = None) -> Dict[str, Any]:
        """追剧统计（v5.3.3 新增）

        统计观看进度记录，包括完成率、评分分布、最近观看 Top-5。

        Args:
            drama_id: 指定短剧（可选，None=全部）

        Returns:
            追剧统计结果
        """
        did = drama_id[:64] if (isinstance(drama_id, str) and drama_id) else None
        # v6.7.3 修复：did 归一后误传原值——本方法与其他短剧门面
        # （list_lines_by_character / character_profile / drama_detail_stats
        # 等）同一模式：drama_id[:64] 归一后应传 did。原实现传 drama_id
        # 原值，超长 id / 非 str 边界行为偏离全部兄弟方法。
        return self._storage.drama_binge_stats(did)

    def char_network(self,
                     drama_id: str) -> Dict[str, Any]:
        """角色关系网络分析（v5.3.3 新增）

        分析短剧中角色间的共同出场频率，构建角色关系网络。

        Args:
            drama_id: 短剧 ID

        Returns:
            角色关系网络：节点列表 + 边列表（含共同出场次数权重）
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        # v5.3.3 安全加固：Unicode 控制字符过滤 + 长度上限
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.character_network(drama_id)

    # ===== v5.3.4 新增 =====

    def agent_sentiment(self,
                        agent_id: str,
                        days: int = 30) -> Dict[str, Any]:
        """Agent 记忆情感分析（v5.3.4 新增）

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            情感分析结果
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        # v5.3.4 安全：Unicode 控制字符过滤 + 长度上限
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_sentiment(agent_id, days)

    @property
    def evolution(self):
        """记忆演化引擎（v5.4.8 新增 facade）

        提供记忆巩固（短期→长期）、遗忘曲线计算等功能。
        """
        if self._evolution is None:
            cls = self._mod("memory_evolution_cls")
            self._evolution = cls(self._storage)
        return self._evolution

    def consolidate(self, agent_id: str = "", session_id: str = "") -> Dict[str, Any]:
        """记忆巩固：将短期记忆转化为长期记忆（v5.4.8 新增 facade）

        基于艾宾浩斯遗忘曲线，评估短期记忆的强度、访问频率和重要性，
        将符合条件的记忆提升到长期记忆层。

        Args:
            agent_id: 操作者 Agent ID（可选，用于审计日志）
            session_id: 会话 ID（可选）

        Returns:
            巩固结果：{promoted, demoted, consolidated, details}
        """
        return self.evolution.consolidate(agent_id, session_id)

    def memory_decay(self,
                     agent_id: str,
                     days: int = 30) -> Dict[str, Any]:
        """记忆衰减评分（v5.3.4 新增）

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            衰减分析结果
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.memory_decay(agent_id, days)

    def drama_compare(self,
                      drama_ids: List[str]) -> Dict[str, Any]:
        """短剧对比分析（v5.3.4 新增）

        Args:
            drama_ids: 短剧 ID 列表（最多 5 部）

        Returns:
            对比分析结果
        """
        if not drama_ids or not isinstance(drama_ids, list):
            return {"error": "短剧 ID 列表不能为空"}
        # v5.3.4 安全：每个 ID 消毒 + 数量限制
        import unicodedata
        clean_ids = []
        for did in drama_ids:
            if isinstance(did, str) and did:
                clean = "".join(c for c in did[:64]
                                if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
                if clean:
                    clean_ids.append(clean)
        if not clean_ids:
            return {"error": "无有效短剧 ID"}
        return self._storage.drama_compare(clean_ids[:5])

    def character_arc(self,
                      drama_id: str,
                      character_id: str) -> Dict[str, Any]:
        """角色成长弧线分析（v5.3.4 新增）

        Args:
            drama_id: 短剧 ID
            character_id: 角色 ID

        Returns:
            角色成长弧线数据
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        if not character_id or not isinstance(character_id, str):
            return {"error": "角色 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        character_id = "".join(c for c in character_id[:64]
                               if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.character_arc(drama_id, character_id)

    # ===== v5.3.5 新增 =====

    def memory_cluster(self,
                       agent_id: str,
                       days: int = 30,
                       max_clusters: int = 10) -> Dict[str, Any]:
        """记忆主题聚类（v5.3.5 新增）

        基于关键词和标签相似度，将 Agent 记忆聚合成主题组。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）
            max_clusters: 最大聚类数（1-50）

        Returns:
            主题聚类结果
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        max_clusters = max(1, min(50, int(max_clusters)))
        return self._storage.memory_cluster(agent_id, days, max_clusters)

    def agent_insight(self,
                      agent_id: str,
                      days: int = 30) -> Dict[str, Any]:
        """Agent 行为洞察（v5.3.5 新增）

        综合分析 Agent 记忆的活跃度趋势、标签偏好、记忆层分布。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            行为洞察报告
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_insight(agent_id, days)

    def drama_summary(self,
                      drama_id: str,
                      max_length: int = 500) -> Dict[str, Any]:
        """短剧剧情摘要（v5.3.5 新增）

        基于场景描述和经典台词，生成短剧核心剧情摘要。

        Args:
            drama_id: 短剧 ID
            max_length: 摘要最大字符数（100-2000）

        Returns:
            剧情摘要、核心角色、关键场景索引
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        max_length = max(100, min(2000, int(max_length)))
        return self._storage.drama_summary(drama_id, max_length)

    def scene_tension(self,
                      drama_id: str,
                      top_k: int = 10) -> Dict[str, Any]:
        """场景张力分析（v5.3.5 新增）

        识别高张力场景（冲突/高潮），分析张力曲线。

        Args:
            drama_id: 短剧 ID
            top_k: 返回 Top-K 高张力场景（1-50）

        Returns:
            张力排行、各场景张力曲线、高潮场景索引
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        top_k = max(1, min(50, int(top_k)))
        return self._storage.scene_tension(drama_id, top_k)

    # ===== v5.3.6 新增 =====

    def memory_link(self,
                    agent_id: str,
                    memory_id: str,
                    top_k: int = 10,
                    days: int = 90) -> Dict[str, Any]:
        """记忆关联推理（v5.3.6 新增）

        基于关键词重叠、标签共享、时间邻近度，自动发现指定记忆
        与同 Agent 其他记忆之间的隐式关联。

        Args:
            agent_id: Agent ID
            memory_id: 目标记忆 ID
            top_k: 返回 Top-K 关联记忆（1-50）
            days: 回溯窗口天数（1-365）

        Returns:
            关联记忆列表（含关联类型与关联强度）、关联图谱摘要
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        if not memory_id or not isinstance(memory_id, str):
            return {"error": "记忆 ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        memory_id = "".join(c for c in memory_id[:64]
                            if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        top_k = max(1, min(50, int(top_k)))
        days = max(1, min(365, int(days)))
        return self._storage.memory_link(agent_id, memory_id, top_k, days)

    def memory_recall(self,
                      agent_id: str,
                      query: str,
                      top_k: int = 10,
                      days: int = 180) -> Dict[str, Any]:
        """智能记忆召回（v5.3.6 新增）

        基于查询关键词的语义召回，按重要度、访问频次、
        时间衰减综合评分返回最相关记忆。

        Args:
            agent_id: Agent ID
            query: 查询文本
            top_k: 返回 Top-K 召回记忆（1-50）
            days: 回溯窗口天数（1-365）

        Returns:
            召回记忆列表（含召回分、匹配关键词）、召回统计
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        if not query or not isinstance(query, str):
            return {"error": "查询文本不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        # 查询文本：长度截断 + 剔除控制字符（保留换行/回车/制表）
        query = "".join(c for c in query[:500]
                        if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        top_k = max(1, min(50, int(top_k)))
        days = max(1, min(365, int(days)))
        return self._storage.memory_recall(agent_id, query, top_k, days)

    def drama_pacing(self,
                     drama_id: str,
                     window: int = 3) -> Dict[str, Any]:
        """剧集节奏分析（v5.3.6 新增）

        按场景分析节奏分布（快/中/慢），识别拖沓段和密集段，
        给出节奏健康度评分。

        Args:
            drama_id: 短剧 ID
            window: 滑动窗口大小（场景数，1-10）

        Returns:
            节奏分布、拖沓/密集段、节奏健康度
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        window = max(1, min(10, int(window)))
        return self._storage.drama_pacing(drama_id, window)

    def char_interaction(self,
                         drama_id: str,
                         top_k: int = 15) -> Dict[str, Any]:
        """角色互动分析（v5.3.6 新增）

        分析角色两两之间的台词互动频率、冲突度，
        构建角色互动矩阵，识别核心关系。

        Args:
            drama_id: 短剧 ID
            top_k: 返回 Top-K 互动关系（1-50）

        Returns:
            互动矩阵、Top 互动关系、核心角色识别
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        top_k = max(1, min(50, int(top_k)))
        return self._storage.char_interaction(drama_id, top_k)

    # ===== v5.3.7 新增 =====

    def agent_emotion(self,
                     agent_id: str,
                     days: int = 30, actor: str = "",
                     session_id: str = "") -> Dict[str, Any]:
        """Agent 情感追踪（v5.3.7 新增）

        基于记忆情感的时间追踪，构建情感时间线、情感转换、
        主导情感与情感波动性评分。参考 Zep 的情感记忆功能。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            情感分布、时间线、转换序列、主导情感、波动性评分
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_emotion(
            agent_id, days, actor=actor, session_id=session_id,
            authorizer=self._authorized_memory)

    def drama_genre_trend(self,
                          days: int = 90) -> Dict[str, Any]:
        """短剧类型趋势分析（v5.3.7 新增）

        分析所有短剧的类型分布与流行度趋势，识别上升/下降/稳定类型，
        按类型平均评分。参考竞品「爆款风向标」功能。

        Args:
            days: 回溯窗口天数（1-365）

        Returns:
            类型分布、趋势方向、各类型平均评分、热门类型
        """
        days = max(1, min(365, int(days)))
        return self._storage.drama_genre_trend(days)

    def drama_binge_score(self,
                          drama_id: str) -> Dict[str, Any]:
        """追剧粘性评分（v5.3.7 新增）

        计算短剧的追剧粘性评分（0-100），基于多因子加权：
        节奏健康度 25% + 平均张力 25% + 互动密度 20% +
        经典台词比 15% + 完成率 15%。

        Args:
            drama_id: 短剧 ID

        Returns:
            总分、因子分解、评级（低/中/高/极高）、推荐建议
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_binge_score(drama_id)

    def char_relationship(self,
                           drama_id: str,
                           char1_id: str,
                           char2_id: str) -> Dict[str, Any]:
        """角色关系深度分析（v5.3.7 新增）

        分析两个特定角色之间的关系：场景共现、对话交流模式、
        冲突水平、情感发展。关系类型：ally/rival/romance/
        family/mentor/stranger。

        Args:
            drama_id: 短剧 ID
            char1_id: 角色 1 ID
            char2_id: 角色 2 ID

        Returns:
            关系类型、互动数、冲突水平、情感弧线、关键场景、关系强度
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        if not char1_id or not isinstance(char1_id, str):
            return {"error": "角色 1 ID 不能为空"}
        if not char2_id or not isinstance(char2_id, str):
            return {"error": "角色 2 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        char1_id = "".join(c for c in char1_id[:64]
                            if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        char2_id = "".join(c for c in char2_id[:64]
                            if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.char_relationship(drama_id, char1_id, char2_id)

    # ===== v5.4.1 新增能力包装 =====

    def memory_lineage(self, memory_id: str, actor: str = "",
                       session_id: str = "") -> Dict[str, Any]:
        """记忆血缘/溯源追踪（v5.4.1 新增）

        追踪单条记忆的完整来源脉络：基础快照、版本历史、关联链接、
        审计事件与生命周期时间线。

        Args:
            memory_id: 记忆 ID
        """
        if not memory_id or not isinstance(memory_id, str):
            return {"error": "记忆 ID 不能为空"}
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return {"error": "记忆不存在或无权访问"}
        return self._storage.memory_lineage(memory_id)

    def drama_plot_thread(self, drama_id: str) -> Dict[str, Any]:
        """剧情线索/伏笔追踪（v5.4.1 新增）

        识别伏笔埋设（setup）与回收（payoff），输出线索列表、
        未回收线索与回收率。

        Args:
            drama_id: 短剧 ID
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_plot_thread(drama_id)

    def drama_episode_curve(self, drama_id: str) -> Dict[str, Any]:
        """分集张力曲线（v5.4.1 新增）

        按集聚合张力指标，生成全剧张力曲线、高潮集、波动率
        与曲线形态分类。

        Args:
            drama_id: 短剧 ID
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_episode_curve(drama_id)

    def drama_screen_time(self, drama_id: str) -> Dict[str, Any]:
        """角色戏份平衡分析（v5.4.1 新增）

        统计角色台词量/字数/出场占比，计算群像平衡度（Top 占比 +
        基尼系数），识别独角戏/双核/群像结构。

        Args:
            drama_id: 短剧 ID
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_screen_time(drama_id)

    def analyze_similarity(self,
                           memory_id: str,
                           limit: int = 10,
                           min_similarity: float = 0.3) -> List[Dict[str, Any]]:
        """相似度分析（v5.2.2 新增）

        分析指定记忆与其他记忆的相似度。

        Args:
            memory_id: 目标记忆 ID
            limit: 返回数量
            min_similarity: 最低相似度阈值

        Returns:
            相似记忆列表
        """
        limit = max(1, min(100, int(limit)))
        min_similarity = max(0.0, min(1.0, float(min_similarity)))
        return self._storage.analyze_similarity(memory_id, limit, min_similarity)

    def batch_quality_score(self,
                            category: Optional[str] = None,
                            limit: int = 100) -> Dict[str, Any]:
        """批量质量评分（v5.2.2 新增）

        对指定范围内的记忆进行批量质量评分。

        Args:
            category: 分类过滤
            limit: 数量限制

        Returns:
            批量评分结果
        """
        limit = max(1, min(1000, int(limit)))
        return self._storage.batch_quality_score(category, limit)

    # ===== v5.2.4 新增 API =====

    def add_note(self, memory_id: str, content: str, author: str = "",
                 tags: Optional[List[str]] = None) -> Dict[str, Any]:
        """添加记忆笔记/批注（v5.2.4 新增）

        Args:
            memory_id: 记忆 ID
            content: 笔记内容
            author: 作者
            tags: 笔记标签

        Returns:
            操作结果
        """
        if not content or not content.strip():
            return {"success": False, "error": "笔记内容不能为空"}
        if len(content) > 10000:
            return {"success": False, "error": "笔记内容不能超过 10000 字符"}
        return self._storage.add_note(memory_id, content.strip(), author, tags)

    def list_notes(self, memory_id: str, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """列出记忆的笔记（v5.2.4 新增）

        Args:
            memory_id: 记忆 ID
            limit: 数量限制
            offset: 偏移量

        Returns:
            笔记列表
        """
        limit = max(1, min(200, int(limit)))
        return self._storage.list_notes(memory_id, limit, offset)

    def delete_note(self, note_id: str) -> Dict[str, Any]:
        """删除笔记（v5.2.4 新增）

        Args:
            note_id: 笔记 ID

        Returns:
            操作结果
        """
        return self._storage.delete_note(note_id)

    def add_template(self, name: str, content_template: str, category: str = "general",
                     tags: Optional[List[str]] = None, importance: str = "MEDIUM",
                     layer: str = "short_term", description: str = "") -> Dict[str, Any]:
        """添加记忆模板（v5.2.4 新增）

        Args:
            name: 模板名称
            content_template: 模板内容（支持 {变量名} 占位符）
            category: 默认分类
            tags: 默认标签
            importance: 默认重要性
            layer: 默认层级
            description: 模板描述

        Returns:
            操作结果
        """
        if not name or not name.strip():
            return {"success": False, "error": "模板名称不能为空"}
        if not content_template or not content_template.strip():
            return {"success": False, "error": "模板内容不能为空"}
        if len(name) > 100:
            return {"success": False, "error": "模板名称不能超过 100 字符"}
        return self._storage.add_template(name.strip(), content_template.strip(),
                                          category, tags, importance, layer, description)

    def list_templates(self, category: Optional[str] = None,
                       limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """列出记忆模板（v5.2.4 新增）

        Args:
            category: 按分类筛选
            limit: 数量限制
            offset: 偏移量

        Returns:
            模板列表
        """
        limit = max(1, min(200, int(limit)))
        return self._storage.list_templates(category, limit, offset)

    def use_template(self, template_id: str, variables: Optional[Dict[str, str]] = None,
                     actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """使用模板创建记忆（v5.2.4 新增）

        Args:
            template_id: 模板 ID
            variables: 模板变量替换字典
            actor: 操作者
            session_id: 会话 ID

        Returns:
            操作结果（包含新创建的记忆 ID）
        """
        return self._storage.use_template(template_id, variables, actor, session_id)

    def delete_template(self, template_id: str) -> Dict[str, Any]:
        """删除模板（v5.2.4 新增）

        Args:
            template_id: 模板 ID

        Returns:
            操作结果
        """
        return self._storage.delete_template(template_id)

    def batch_update(self, memory_ids: List[str],
                     category: Optional[str] = None,
                     tags: Optional[List[str]] = None,
                     importance: Optional[str] = None,
                     layer: Optional[str] = None,
                     starred: Optional[bool] = None,
                     actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """批量更新记忆（v5.2.4 新增）

        Args:
            memory_ids: 记忆 ID 列表
            category: 新分类
            tags: 新标签
            importance: 新重要性
            layer: 新层级
            starred: 新收藏状态
            actor: 操作者
            session_id: 会话 ID

        Returns:
            批量更新结果
        """
        if not memory_ids:
            return {"success": False, "error": "未指定记忆 ID", "updated": 0}
        if len(memory_ids) > 500:
            return {"success": False, "error": "单次批量更新不能超过 500 条", "updated": 0}
        # 验证 importance 和 layer 合法性
        if importance:
            try:
                Importance.from_string(importance)
            except (ValueError, KeyError):
                return {"success": False, "error": f"无效的重要性级别: {importance}", "updated": 0}
        if layer:
            try:
                MemoryLayer.from_string(layer)
            except (ValueError, KeyError):
                return {"success": False, "error": f"无效的记忆层级: {layer}", "updated": 0}
        return self._storage.batch_update(memory_ids, category, tags, importance,
                                          layer, starred, actor, session_id)

    def create_review_schedule(self, memory_id: str, interval_days: float = 1.0,
                               actor: str = "") -> Dict[str, Any]:
        """创建复习计划（v5.2.4 新增）

        Args:
            memory_id: 记忆 ID
            interval_days: 复习间隔天数
            actor: 操作者

        Returns:
            操作结果
        """
        interval_days = max(0.1, min(365, float(interval_days)))
        return self._storage.create_review_schedule(memory_id, interval_days, actor)

    def list_due_reviews(self, limit: int = 20) -> List[Dict[str, Any]]:
        """列出到期复习（v5.2.4 新增）

        Args:
            limit: 数量限制

        Returns:
            到期复习列表
        """
        limit = max(1, min(100, int(limit)))
        return self._storage.list_due_reviews(limit)

    def complete_review(self, schedule_id: str) -> Dict[str, Any]:
        """完成复习（v5.2.4 新增）

        完成一次复习后自动安排下次复习（间隔重复算法）。

        Args:
            schedule_id: 复习计划 ID

        Returns:
            操作结果
        """
        return self._storage.complete_review(schedule_id)

    def get_review_stats(self) -> Dict[str, Any]:
        """复习计划统计（v5.2.4 新增）

        Returns:
            复习统计数据
        """
        return self._storage.get_review_stats()

    # ===== 记忆关联（v5.2.5 新增）=====

    def link_memories(self, source_id: str, target_id: str,
                      link_type: str = "related", note: str = "") -> Dict[str, Any]:
        """创建记忆关联（双向）

        Args:
            source_id: 源记忆 ID
            target_id: 目标记忆 ID
            link_type: 关联类型（related/depends_on/extends/contradicts/custom）
            note: 关联备注

        Returns:
            操作结果
        """
        return self._storage.link_memories(source_id, target_id, link_type, note)

    def list_links(self, memory_id: str) -> List[Dict[str, Any]]:
        """列出记忆的所有关联（双向）"""
        return self._storage.list_links(memory_id)

    def unlink_memories(self, link_id: str) -> bool:
        """删除记忆关联"""
        return self._storage.unlink_memories(link_id)

    # ===== 置顶功能（v5.2.5 新增，v5.5.6 增强 actor/session_id）=====

    def pin(self, memory_id: str, actor: str = "", session_id: str = "") -> bool:
        """置顶记忆

        v5.5.6 增强：支持 actor/session_id 审计。
        """
        return self._storage.update_memory(
            entry_id=memory_id, pinned=True, actor=actor, session_id=session_id
        )

    def unpin(self, memory_id: str, actor: str = "", session_id: str = "") -> bool:
        """取消置顶

        v5.5.6 增强：支持 actor/session_id 审计。
        """
        return self._storage.update_memory(
            entry_id=memory_id, pinned=False, actor=actor, session_id=session_id
        )

    def list_pinned(self, limit: int = 50) -> list:
        """列出所有置顶记忆"""
        return self._storage.list_pinned(limit)

    # ===== v5.5.6 新增功能 =====

    def batch_get(self, memory_ids: List[str],
                  actor: str = "", session_id: str = "") -> List[Any]:
        """批量获取记忆（v5.5.6 新增）

        单次查询获取多条记忆，避免 N+1 查询。

        Args:
            memory_ids: 记忆 ID 列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            按输入顺序排列的记忆列表
        """
        return self._storage.batch_get_memories(memory_ids, actor, session_id)

    def timeline(self, category: Optional[str] = None,
                 layer: Optional[MemoryLayer] = None,
                 limit: int = 500) -> Dict[str, Any]:
        """记忆时间线视图（v5.5.6 新增）

        按创建时间分组为：今天、昨天、本周、本月、更早。

        Args:
            category: 限定分类
            layer: 限定层级
            limit: 最大返回条数

        Returns:
            {"today": [...], "yesterday": [...], "this_week": [...], "this_month": [...], "earlier": [...]}
        """
        return self._storage.timeline_view(category, layer, limit)

    def search_suggestions(self, prefix: str, limit: int = 10,
                           category: Optional[str] = None) -> Dict[str, List[str]]:
        """搜索建议（v5.5.6 新增）

        基于已有标签和分类返回自动补全建议。

        Args:
            prefix: 输入前缀
            limit: 每类返回数量上限
            category: 限定分类范围

        Returns:
            {"tags": [...], "categories": [...]}
        """
        return self._storage.search_suggestions(prefix, limit, category)

    def check_duplicates(self, content: str,
                         similarity_threshold: float = 0.85,
                         category: Optional[str] = None,
                         limit: int = 5) -> List[Dict[str, Any]]:
        """添加前检测近重复记忆（v5.5.6 新增）

        Args:
            content: 待检测内容
            similarity_threshold: 相似度阈值（0-1）
            category: 限定分类范围
            limit: 最大返回数量

        Returns:
            [{"entry": MemoryEntry, "similarity": float, "match_type": str}, ...]
        """
        return self._storage.check_duplicates(content, similarity_threshold, category, limit)

    def add_tags_to_memories(self, memory_ids: List[str], tags: List[str],
                             actor: str = "", session_id: str = "") -> int:
        """按 ID 列表批量添加标签（v5.5.6 新增）

        Args:
            memory_ids: 记忆 ID 列表
            tags: 要添加的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            实际更新的记忆条数
        """
        return self._storage.add_tags_to_ids(memory_ids, tags, actor, session_id)

    def remove_tags_from_memories(self, memory_ids: List[str], tags: List[str],
                                  actor: str = "", session_id: str = "") -> int:
        """按 ID 列表批量移除标签（v5.5.6 新增）

        Args:
            memory_ids: 记忆 ID 列表
            tags: 要移除的标签列表
            actor: 操作者
            session_id: 会话 ID

        Returns:
            实际更新的记忆条数
        """
        return self._storage.remove_tags_from_ids(memory_ids, tags, actor, session_id)

    # ===== 记忆版本历史（v5.2.7 新增）=====

    def save_version(self, memory_id: str, content: str, category: str = "",
                     tags=None, importance="", actor: str = "") -> Dict[str, Any]:
        """保存记忆历史版本（v5.2.7 新增）"""
        return self._storage.save_version(memory_id, content, category, tags, importance, actor)

    def list_versions(self, memory_id: str, limit: int = 50,
                      actor: str = "", session_id: str = "") -> List[Dict[str, Any]]:
        """列出记忆的所有历史版本（v5.2.7 新增）"""
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return []
        return self._storage.list_versions(memory_id, limit)

    def get_version(self, version_id: str, actor: str = "",
                    session_id: str = "") -> Optional[Dict[str, Any]]:
        """获取指定版本详情（v5.2.7 新增）"""
        version = self._storage.get_version(version_id)
        if version and actor and self._authorized_memory(
                version["memory_id"], actor, session_id) is None:
            return None
        return version

    def rollback_to_version(self, version_id: str, actor: str = "",
                            session_id: str = "") -> Dict[str, Any]:
        """回滚记忆到指定历史版本（v5.2.7 新增）"""
        version = self._storage.get_version(version_id)
        if not version:
            return {"success": False, "error": "版本不存在"}
        if actor and self._authorized_memory(
                version["memory_id"], actor, session_id) is None:
            return {"success": False, "error": "无权限访问该记忆"}
        return self._storage.rollback_to_version(version_id, actor)

    def memory_diff(self, version_id_a: str, version_id_b: str,
                    actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """对比两个记忆版本的差异（v5.5.8 新增）

        比较两个历史版本的内容、分类、标签和重要度，
        返回结构化差异报告。

        Args:
            version_id_a: 版本 A 的 ID
            version_id_b: 版本 B 的 ID

        Returns:
            差异字典：version_a, version_b, changes (content/category/tags/importance)
        """
        ver_a = self._storage.get_version(version_id_a)
        ver_b = self._storage.get_version(version_id_b)
        if not ver_a:
            return {"error": f"版本 {version_id_a} 不存在"}
        if not ver_b:
            return {"error": f"版本 {version_id_b} 不存在"}
        if actor:
            for version in (ver_a, ver_b):
                if self._authorized_memory(
                        version["memory_id"], actor, session_id) is None:
                    return {"error": "无权限访问该记忆版本"}

        changes: Dict[str, Any] = {}

        # 内容差异
        content_a = ver_a.get("content", "")
        content_b = ver_b.get("content", "")
        if content_a != content_b:
            import difflib
            diff_lines = list(difflib.unified_diff(
                content_a.splitlines(keepends=True),
                content_b.splitlines(keepends=True),
                fromfile=f"v{ver_a.get('version_number', '?')}",
                tofile=f"v{ver_b.get('version_number', '?')}",
                lineterm=""
            ))
            changes["content"] = {
                "changed": True,
                "diff": "".join(diff_lines) if diff_lines else "",
                "length_a": len(content_a),
                "length_b": len(content_b),
            }
        else:
            changes["content"] = {"changed": False}

        # 分类差异
        cat_a = ver_a.get("category", "")
        cat_b = ver_b.get("category", "")
        if cat_a != cat_b:
            changes["category"] = {"changed": True, "from": cat_a, "to": cat_b}
        else:
            changes["category"] = {"changed": False}

        # 标签差异
        tags_a = set(ver_a.get("tags", []) if isinstance(ver_a.get("tags"), list) else [])
        tags_b = set(ver_b.get("tags", []) if isinstance(ver_b.get("tags"), list) else [])
        added_tags = sorted(tags_b - tags_a)
        removed_tags = sorted(tags_a - tags_b)
        if added_tags or removed_tags:
            changes["tags"] = {"changed": True, "added": added_tags, "removed": removed_tags}
        else:
            changes["tags"] = {"changed": False}

        # 重要度差异
        imp_a = ver_a.get("importance", "")
        imp_b = ver_b.get("importance", "")
        if imp_a != imp_b:
            changes["importance"] = {"changed": True, "from": imp_a, "to": imp_b}
        else:
            changes["importance"] = {"changed": False}

        changed_fields = [k for k, v in changes.items() if v.get("changed")]

        return {
            "version_a": {
                "version_id": ver_a["version_id"],
                "version_number": ver_a["version_number"],
                "changed_at": ver_a["changed_at"],
            },
            "version_b": {
                "version_id": ver_b["version_id"],
                "version_number": ver_b["version_number"],
                "changed_at": ver_b["changed_at"],
            },
            "changed_fields": changed_fields,
            "changes": changes,
        }

    # ===== 多 Agent 记忆空间（v5.2.8 实验性 — v6.0.0 全量推送预览）=====

    @property
    def multi_agent(self):
        """多 Agent 记忆空间管理器（v5.2.8 新增，实验性）

        EXPERIMENTAL: v6.0.0 全量推送预览，API 在正式发布前可能变化。
        提供共享记忆空间、角色权限隔离（owner/editor/reader）、
        隐私护栏（PRIVATE/STRICT 禁止共享）与冲突解决（last-write-wins）。
        """
        return self._module_registry.get("multi_agent")

    @property
    def memory_preview(self):
        """6G AI 记忆预览端口（v6.0.0 正式发布）

        提供与稳定版并行的实验分支：Preview Channel（独立预览库）、
        上下文蒸馏、增量索引统计与单记忆时间线可视化。
        """
        if self._memory_preview is None:
            cls = self._mod("memory_preview_port_cls")
            self._memory_preview = cls(
                self._storage, authorize=self._authorized_memory)
        return self._memory_preview

    def v6_status(self) -> Dict[str, Any]:
        """返回 v6 端口总览（多 Agent 协作 + 6G AI 记忆预览）。

        Returns:
            {
                "current_version": 当前版本号,
                "target_version": "6.0.0",
                "released": True,
                "ports": [...]
            }
        """
        return self._mod("v6_status_func")()

    def v6_port(self, capability: str):
        """按能力名获取 v6 端口实例（含依赖注入）。

        Args:
            capability: "multi_agent_collaboration" 或 "memory_preview"

        Returns:
            v6 端口实例（多 Agent 返回适配器，6G 返回 MemoryPreviewPort）

        Raises:
            ValueError: 未知能力
        """
        v6_cap = self._mod("v6_capability")
        get_v6_port = self._mod("get_v6_port_func")
        cap_map = {
            "multi_agent_collaboration": v6_cap.MULTI_AGENT_COLLABORATION,
            "memory_preview": v6_cap.MEMORY_PREVIEW,
        }
        if capability not in cap_map:
            raise ValueError(
                f"未知 v6 能力: {capability}（可选: {'/'.join(cap_map)}）")
        cap = cap_map[capability]
        if cap is v6_cap.MULTI_AGENT_COLLABORATION:
            return get_v6_port(cap, self.multi_agent)
        return get_v6_port(cap, self._storage, authorize=self._authorized_memory)

    # ===== 联邦记忆细粒度 ACL / 共享冲突解决（v5.4.2）=====

    @property
    def federated_acl(self):
        """联邦记忆细粒度 ACL 管理器（v5.4.2 新增）

        按「主体（peer）× 资源（记忆/分类/标签/全部）× 操作」配置
        allow/deny 规则，支持优先级、信任阈值与过期时间；默认拒绝。
        """
        if self._federated_acl is None:
            cls = self._mod("federated_acl_manager_cls")
            self._federated_acl = cls(self._storage)
        return self._federated_acl

    @property
    def share_conflict(self):
        """共享记忆冲突解析器（v5.4.2 新增）

        联邦/多 Agent 并发更新的冲突检测与解决：
        lww（版本+时间戳决胜）/ keep_both（分支保留）/ 人工挂起。
        """
        if self._share_conflict is None:
            cls = self._mod("shared_conflict_resolver_cls")
            self._share_conflict = cls(
                self._storage,
                authorize=self._authorized_memory,
                authorize_change=self._can_change_shared_memory,
            )
        return self._share_conflict

    @property
    def federated(self):
        """联邦记忆管理器（v5.4.2 接入主类）

        自动注入细粒度 ACL 与共享冲突解析器：
        share_memory 按信任度 + ACL 过滤节点，accept_incoming
        自动检测共享记忆冲突。
        """
        if self._federated is None:
            cls = self._mod("federated_memory_cls")
            self._federated = cls(
                storage=self._storage,
                acl=self.federated_acl,
                conflict_resolver=self.share_conflict,
                memory_authorizer=self._authorized_memory,
            )
        return self._federated

    # ===== v5.3.9 五大能力增强 API =====

    # --- 1. 意图分类路由 ---
    def classify_intent(self, text: str, force: Optional[str] = None) -> Dict[str, Any]:
        """意图分类路由（v5.3.9 新增）

        三层路由：规则正则 → 关键词加权 → （可选）LLM 兜底。
        """
        self._intent_router = self._module_registry.get("intent_router")
        result = self._intent_router.classify((text or "")[:4096], force_override=force)
        out = result.to_dict()
        out["routing_target"] = self._intent_router.routing_target(result.intent)
        return out

    # --- 2. 矛盾检测 + 自动衰减 ---
    def scan_conflicts(self,
                       category: Optional[str] = None,
                       limit: int = 500,
                       apply_decay: bool = False, actor: str = "",
                       session_id: str = "") -> Dict[str, Any]:
        """扫描记忆中的矛盾（反义词/属性值/时间线）并可自动衰减（v5.3.9 新增）"""
        entries = self._authorized_memories(
            category=category, limit=max(1, min(5000, int(limit))),
            actor=actor, session_id=session_id)
        mem_dicts = []
        by_id: Dict[str, Dict[str, Any]] = {}
        for e in entries:
            created_ts = 0.0
            try:
                created_ts = e.created_at.timestamp()
            except Exception:
                pass
            d = {"id": str(e.id), "content": str(e.content),
                 "created_at": created_ts, "importance": getattr(e, "importance", None),
                 "tags": list(getattr(e, "tags", None) or [])}
            mem_dicts.append(d)
            by_id[d["id"]] = d
        detector = self._module_registry.get("conflict_detector")
        conflicts = detector.scan_memories(mem_dicts)
        actions = detector.plan_decay(conflicts, by_id)
        if apply_decay:
            if actor:
                actions = [act for act in actions
                           if self._can_change_shared_memory(
                               act.memory_id, actor, session_id)]
            applied = 0
            for act in actions:
                try:
                    self._storage.adjust_importance(act.memory_id, act.delta_importance)
                    if act.added_tags:
                        self._storage.append_tags(act.memory_id, act.added_tags)
                    applied += 1
                except Exception as _act_err:
                    logger.warning("应用记忆动作（调整重要性/追加标签）失败: %s", _act_err)
            return {
                "conflicts_found": len(conflicts),
                "conflicts": [c.to_dict() for c in conflicts[:50]],
                "decay_planned": [a.to_dict() for a in actions[:100]],
                "decay_applied": applied,
            }
        return {
            "conflicts_found": len(conflicts),
            "conflicts": [c.to_dict() for c in conflicts[:100]],
            "decay_plan": [a.to_dict() for a in actions[:200]],
        }

    # --- 3. 记忆 → 技能转化 ---
    def extract_skills(self, category: Optional[str] = None,
                       limit: int = 2000,
                       min_cluster_size: int = 2, actor: str = "",
                       session_id: str = "") -> Dict[str, Any]:
        """从记忆中抽取可复用的技能模板（v5.3.9 新增）"""
        skill_extractor_cls = self._mod("skill_extractor_cls")
        entries = self._authorized_memories(
            category=category, limit=max(1, min(10000, int(limit))),
            actor=actor, session_id=session_id)
        mem_dicts = []
        for e in entries:
            mem_dicts.append({
                "id": str(e.id), "content": str(e.content),
                "tags": list(getattr(e, "tags", None) or []),
                "category": getattr(e, "category", ""),
            })
        extractor = skill_extractor_cls(min_cluster_size=max(1, int(min_cluster_size)))
        skills = extractor.extract(mem_dicts)
        return {
            "memories_processed": len(mem_dicts),
            "skills_found": len(skills),
            "skills": [s.to_dict() for s in skills[:50]],
        }

    # ------------------------------------------------------------------
    # v5.8.0 程序性记忆 / 经验蒸馏（Cases → Skills 自进化）
    # ------------------------------------------------------------------
    @property
    def _skill_store(self):
        """惰性加载经验存储（案例 + 技能模板，持久化恢复）"""
        if self._skill_store_obj is None:
            cls = self._mod("skill_store_cls")
            self._skill_store_obj = cls(storage=self._storage)
        return self._skill_store_obj

    def record_experience(self, task: str, content: str = "", result: str = "",
                          outcome: str = "success", duration_seconds: float = 0.0,
                          tags: Optional[List[str]] = None,
                          source_memory_ids: Optional[List[str]] = None,
                          agent_id: str = "", actor: str = "") -> Dict[str, Any]:
        """记录一次当前 owner 的任务经验。"""
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task 不能为空")
        owner = actor or agent_id
        case = self._skill_store.record_case(
            task=task, content=content, result=result, outcome=outcome,
            duration_seconds=duration_seconds, tags=tags,
            source_memory_ids=source_memory_ids, agent_id=owner)
        self._storage._add_audit(
            "experience_record", case.id, owner, "", "",
            {"note": f"task={str(task)[:80]}"})
        return case.to_dict()

    def distill_skills(self, min_cluster_size: int = 2, max_skills: int = 50,
                       actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """从当前 owner 的成功案例蒸馏技能模板并持久化。"""
        stats = self._skill_store.distill(
            min_cluster_size=max(1, int(min_cluster_size)),
            max_skills=max(1, min(500, int(max_skills))), actor=actor)
        self._storage._add_audit(
            "experience_distill", "", actor, session_id, "",
            {"note": f"cases={stats['cases_processed']} saved={stats['skills_saved']}"})
        return stats

    def skill_match(self, query: str, limit: int = 5,
                    actor: str = "") -> List[Dict[str, Any]]:
        """按新任务匹配当前 owner 的已存技能。"""
        return self._skill_store.match_skills(query, limit=limit, actor=actor)

    def skill_render(self, name: str, actor: str = "", **kwargs) -> Optional[str]:
        """用参数渲染当前 owner 的技能。"""
        return self._skill_store.render_skill(name, actor=actor, **kwargs)

    def skill_stats(self, actor: str = "") -> Dict[str, Any]:
        """当前 owner 的经验统计。"""
        return self._skill_store.stats(actor=actor)

    def skill_list(self, limit: int = 50, actor: str = "",
                   session_id: str = "") -> List[Dict[str, Any]]:
        """列出当前 owner 的已存技能。"""
        return self._skill_store.list_skills(limit=limit, actor=actor)

    def skill_cases(self, limit: int = 100, outcome: str = "", actor: str = "",
                    session_id: str = "") -> List[Dict[str, Any]]:
        """列出当前 owner 的经验案例。"""
        return self._skill_store.list_cases(limit=limit, outcome=outcome, actor=actor)

    def skill_case_delete(self, case_id: str, actor: str = "") -> bool:
        """删除当前 owner 的经验案例。"""
        return self._skill_store.delete_case(case_id, actor=actor)

    # ------------------------------------------------------------------
    # v6.0.0 功能 1-8：一键导入 / 时间线 / 技能包 / 演变 / 结果学习 /
    # 记忆护照 / 有原则遗忘 / 主动收尾
    # ------------------------------------------------------------------

    @staticmethod
    def _auto_evolve_reason(content) -> str:
        """自动生成演变原因（未显式提供时）"""
        if not content:
            return "属性调整（无内容变更）"
        return "记忆内容更新（v6.0.0 演变）"

    def import_chat_history(self, data, dry_run: bool = False,
                            actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """功能 1：一键导入记忆（ChatGPT/Claude 导出，v6.0.0）"""
        do_import = self._mod("import_chat_history_func")
        return do_import(self, data, dry_run=dry_run,
                         actor=actor, session_id=session_id)

    def timeline_visual(self, category: str = None, layer: str = None,
                        days: int = 365, limit: int = 20000,
                        actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """记忆时间线可视化；非空 actor 仅统计可见记忆。"""
        build_timeline_visual = self._mod("build_timeline_visual_func")
        memories = None
        graph_counts = None
        if actor:
            memories = self._authorized_memories(
                category=category, limit=limit, actor=actor, session_id=session_id)
            graph_counts = self.graph_stats(actor=actor, session_id=session_id)
        return build_timeline_visual(
            self._storage, category=category, layer=layer, days=days, limit=limit,
            memories=memories, graph_counts=graph_counts)

    def skill_pack_export(self, names=None, include_cases: bool = True,
                          max_cases: int = 200, actor: str = "",
                          session_id: str = "") -> Dict[str, Any]:
        """导出当前 owner 的可分享技能包。"""
        export_skill_pack = self._mod("export_skill_pack_func")
        return export_skill_pack(self._skill_store, names=names,
                                 include_cases=include_cases, max_cases=max_cases,
                                 actor=actor)

    def skill_pack_validate(self, pack) -> Dict[str, Any]:
        """功能 3：校验技能包（v6.0.0）"""
        return self._mod("validate_skill_pack_func")(pack)

    def skill_pack_import(self, pack, mode: str = "merge",
                          actor: str = "") -> Dict[str, Any]:
        """功能 3：导入技能包（merge/replace，v6.0.0）"""
        import_skill_pack = self._mod("import_skill_pack_func")
        return import_skill_pack(self._skill_store, pack, mode=mode, actor=actor)

    def evolve_memory(self, memory_id: str, content: str = None,
                      category: str = None, tags=None, importance=None,
                      layer=None, reason: str = "", actor: str = "",
                      session_id: str = "") -> Dict[str, Any]:
        """功能 4：记忆演变（保留旧版本 + 记录原因，v6.0.0）"""
        # v6.1.2：门面也要接受 add() 返回的 MemoryEntry 对象。此前只有存储层
        # 做了归一，但 get_memory 更早一步、对非 str 直接抛 ValueError，所以
        # `mf.evolve_memory(entry, ...)` 依然是错误路径（v6.1.1 修过同类三处）。
        # v5.7.3 隐私规则：本机调用不传 actor；传入 actor 则须通过访问检查
        entry = self._storage.get_memory(
            coerce_memory_id(memory_id) or "", actor, session_id)
        if entry is None:
            return {"success": False, "error": "记忆不存在"}
        ok, _reason = self.privacy_engine.check_access(entry, actor, session_id)
        if not ok:
            return {"success": False, "error": "无权限访问该记忆"}
        return self._storage.evolve_memory(
            memory_id=memory_id, content=content, category=category,
            tags=tags, importance=importance, layer=layer,
            reason=reason or self._auto_evolve_reason(content),
            actor=actor, session_id=session_id)

    def list_evolutions(self, memory_id: str, limit: int = 50,
                        actor: str = "", session_id: str = "") -> List[Dict[str, Any]]:
        """功能 4：查看记忆演变历史（v6.0.0）"""
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return []
        return self._storage.list_evolutions(memory_id, limit=limit)

    def evolution_stats(self, actor: str = "",
                        session_id: str = "") -> Dict[str, Any]:
        """功能 4：记忆演变统计（v6.0.0）"""
        stats = self._storage.evolution_stats()
        if not actor:
            return stats
        conn = self._storage._get_conn()
        rows = conn.execute(
            "SELECT DISTINCT memory_id FROM memory_evolutions").fetchall()
        allowed_ids = {row[0] for row in rows if self._authorized_memory(
            row[0], actor, session_id) is not None}
        evolutions = conn.execute(
            "SELECT memory_id, reason FROM memory_evolutions").fetchall()
        visible = [row for row in evolutions if row[0] in allowed_ids]
        reasons: Dict[str, int] = {}
        decrypt_text = getattr(self._storage, "_decrypt_text_field", None)
        for _mid, reason in visible:
            # v6.9.27 (O1 衔接)：reason 在加密库下以 MFENC1: 前缀落盘，
            # 聚合 key 必须先透明解密（与 storage.evolution_stats 口径一致），
            # 否则密文前缀会被当成原因分组 key。
            plain_reason = reason
            if callable(decrypt_text) and reason is not None:
                try:
                    plain_reason = decrypt_text(reason)
                except Exception:
                    plain_reason = "(解密失败)"
            if plain_reason is None:
                plain_reason = ""
            elif not isinstance(plain_reason, str):
                plain_reason = str(plain_reason)
            key = plain_reason[:50] or "(无原因)"
            reasons[key] = reasons.get(key, 0) + 1
        return {
            "total_evolutions": len(visible),
            "memories_evolved": len(allowed_ids),
            "top_reasons": [{"reason": key, "count": count} for key, count in
                            sorted(reasons.items(), key=lambda item: -item[1])[:10]],
        }

    # -- 功能 5：按结果学习的记忆（v6.0.0） --
    def learn_from_outcome(self, memory_id: str, outcome: str = "success",
                           note: str = "", actor: str = "",
                           session_id: str = "") -> Dict[str, Any]:
        """按结果学习：给记忆标记结果并调整重要度权重。

        outcome: success（重要度上调）/ partial（微调）/ failure（下调）
        """
        apply_outcome = self._mod("apply_outcome_func")
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return {"success": False, "error": "记忆不存在或无权访问"}
        return apply_outcome(self._storage, memory_id, outcome=outcome,
                             note=note, actor=actor, session_id=session_id)

    def outcome_stats(self, actor: str = "",
                      session_id: str = "") -> Dict[str, Any]:
        """按结果学习统计（v6.0.0）"""
        outcome_stats = self._mod("outcome_stats_func")
        if not actor:
            return outcome_stats(self._storage)
        entries = self._authorized_memories(actor=actor, session_id=session_id,
                                            limit=10000)
        conn = self._storage._get_conn()
        self._mod("outcome_ensure_columns_func")(conn)
        distribution: Dict[str, int] = {}
        ids = [entry.id for entry in entries]
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            if not chunk:
                continue
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT outcome, COUNT(*) FROM memories "
                f"WHERE outcome != '' AND id IN ({placeholders}) GROUP BY outcome",
                chunk).fetchall()
            for outcome, count in rows:
                distribution[outcome] = distribution.get(outcome, 0) + count
        total = sum(distribution.values())
        return {"total_marked": total, "distribution": distribution,
                "success_rate": round(distribution.get("success", 0) / total, 3)
                if total else 0.0}

    def search_weighted_by_outcome(self, query: str, max_results: int = 10,
                                   outcome: str = "success",
                                   min_relevance: float = 0.0) -> List[Dict[str, Any]]:
        """按结果加权检索：优先返回带来好结果的记忆（v6.0.0）"""
        search_weighted = self._mod("search_weighted_func")
        return search_weighted(self, query, max_results=max_results,
                               outcome=outcome, min_relevance=min_relevance)

    # -- 功能 6：记忆护照（跨模型迁移，v6.0.0） --
    def passport_export(self, include_skills: bool = True,
                        include_preferences: bool = True,
                        max_memories: int = 5000, actor: str = "",
                        session_id: str = "") -> Dict[str, Any]:
        """导出记忆护照：跨模型迁移的结构化记忆包（v6.0.0）"""
        export_passport = self._mod("export_passport_func")
        return export_passport(self, include_skills=include_skills,
                               include_preferences=include_preferences,
                               max_memories=max_memories, actor=actor,
                               session_id=session_id)

    def passport_import(self, passport, mode: str = "merge",
                        actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """导入记忆护照（跨模型迁移恢复，v6.0.0）"""
        import_passport = self._mod("import_passport_func")
        return import_passport(self, passport, mode=mode,
                               actor=actor, session_id=session_id)

    def passport_revoke(self, passport_id: str, actor: str = "",
                        session_id: str = "") -> Dict[str, Any]:
        """撤销记忆护照导入（删除来源标记与关联记忆，v6.0.0）"""
        revoke_passport = self._mod("revoke_passport_func")
        return revoke_passport(self, passport_id, actor=actor,
                               session_id=session_id)

    def passport_status(self, actor: str = "",
                        session_id: str = "") -> Dict[str, Any]:
        """记忆护照状态（v6.0.0）"""
        return self._mod("passport_status_func")(
            self, actor=actor, session_id=session_id)

    # -- 功能 7：有原则的遗忘（可解释，v6.0.0） --
    def forget_explain(self, memory_id: str,
                       actor: str = "", session_id: str = "") -> Dict[str, Any]:
        """解释某条记忆为什么（可能）被遗忘：可解释的遗忘决策（v6.0.0）"""
        explain_forgetting = self._mod("explain_forgetting_func")
        if actor and self._authorized_memory(memory_id, actor, session_id) is None:
            return {"success": False, "error": "记忆不存在或无权访问"}
        return explain_forgetting(self._storage, memory_id,
                                  actor=actor, session_id=session_id)

    def forget_run(self, dry_run: bool = False,
                   days: int = 30, actor: str = "",
                   session_id: str = "") -> Dict[str, Any]:
        """执行有原则的遗忘 GC：噪音淡出、重要模式保留，输出解释（v6.0.0）"""
        run_principled_gc = self._mod("run_principled_gc_func")
        return run_principled_gc(self, dry_run=dry_run, days=days,
                                 actor=actor, session_id=session_id)

    def forget_stats(self) -> Dict[str, Any]:
        """遗忘引擎统计（v6.0.0）"""
        return self._mod("forgetting_stats_func")(self)

    # -- 功能 8：记忆主动收尾（v6.0.0） --
    def follow_up_create(self, memory_id: str, due_at: float = 0.0,
                         note: str = "", actor: str = "",
                         session_id: str = "") -> Dict[str, Any]:
        """登记一条待跟进事项（主动收尾，v6.0.0）"""
        create_follow_up = self._mod("create_follow_up_func")
        return create_follow_up(self, memory_id, due_at=due_at, note=note,
                                actor=actor, session_id=session_id)

    def follow_up_due(self, limit: int = 20, actor: str = "",
                      session_id: str = "") -> List[Dict[str, Any]]:
        """查询已到期未办结的跟进事项（v6.0.0）"""
        return self._mod("list_due_func")(
            self, limit=limit, actor=actor, session_id=session_id)

    def follow_up_nag(self, interval_hours: float = 24.0,
                      max_nags: int = 3, actor: str = "",
                      session_id: str = "") -> Dict[str, Any]:
        """主动催办到期未办结事项并生成回执（v6.1.1）。

        v6.0.0 的 follow_up 只能被动查询；本方法把「到期 → 催办 → 回执」
        串成可自动触发的一步，并向 EventBus 发布 memory.follow_up.due。

        Args:
            interval_hours: 同一事项两次催办的最小间隔（小时）。
            max_nags: 单条事项的催办次数上限，防止无限骚扰。

        Returns:
            {"nagged": [{"follow_up_id", "note", "receipt", "nag_count", ...}],
             "skipped_recent": int, "skipped_maxed": int}
        """
        nag_due = self._mod("nag_due_func")
        return nag_due(self, interval_hours=interval_hours, max_nags=max_nags,
                       actor=actor, session_id=session_id)

    def follow_up_resolve(self, follow_up_id: str, actor: str = "",
                          session_id: str = "") -> Dict[str, Any]:
        """办结一条跟进事项（v6.0.0）"""
        resolve_follow_up = self._mod("resolve_follow_up_func")
        return resolve_follow_up(self, follow_up_id, actor=actor,
                                 session_id=session_id)

    def follow_up_list(self, include_resolved: bool = False,
                       limit: int = 50, actor: str = "",
                       session_id: str = "") -> List[Dict[str, Any]]:
        """列出跟进事项（v6.0.0）"""
        list_follow_ups = self._mod("list_follow_ups_func")
        return list_follow_ups(self, include_resolved=include_resolved, limit=limit,
                               actor=actor, session_id=session_id)

    def _agent_memory_ids(self, actor: str, session_id: str = "") -> set:
        return {entry.id for entry in self._authorized_memories(
            limit=10000, actor=actor, session_id=session_id)}

    def memory_importance(self, agent_id: str, days: int = 30,
                          actor: str = "", session_id: str = "") -> Dict[str, Any]:
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        allowed = self._agent_memory_ids(actor, session_id) if actor else None
        return self._storage.memory_importance(agent_id, days, allowed_ids=allowed)

    def memory_context(self, agent_id: str, query: str, max_tokens: int = 4000,
                       actor: str = "", session_id: str = "") -> Dict[str, Any]:
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        if not query or not isinstance(query, str):
            return {"error": "查询文本不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        query = "".join(c for c in query[:500]
                        if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        max_tokens = max(500, min(32000, int(max_tokens)))
        allowed = self._agent_memory_ids(actor, session_id) if actor else None
        return self._storage.memory_context(
            agent_id, query, max_tokens, allowed_ids=allowed)

    def memory_reflection(self, agent_id: str, days: int = 30,
                          actor: str = "", session_id: str = "") -> Dict[str, Any]:
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        allowed = self._agent_memory_ids(actor, session_id) if actor else None
        return self._storage.memory_reflection(agent_id, days, allowed_ids=allowed)

    def memory_reinforce(self, agent_id: str, days: int = 90, limit: int = 10,
                         actor: str = "", session_id: str = "") -> Dict[str, Any]:
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        limit = max(1, min(50, int(limit)))
        allowed = self._agent_memory_ids(actor, session_id) if actor else None
        return self._storage.memory_reinforce(
            agent_id, days, limit, allowed_ids=allowed)

    # --- 4. 混合检索增强：查询扩展 + Cross-Encoder 风格重排 ---
    def search_enhanced(self, query: str,
                        max_results: int = 20,
                        min_relevance: float = 0.0,
                        rerank_top_k: int = 20,
                        expand: bool = True,
                        rerank: bool = True, actor: str = "",
                        session_id: str = "",
                        fusion_strategy: Optional[str] = None,
                        rrf_k: Optional[float] = None) -> Dict[str, Any]:
        """混合检索增强版：查询扩展 + 多路召回 + 可选 RRF 融合 / 重排。

        v6.9.28：``fusion_strategy="rrf"``（默认）把原查询与各查询扩展
        rewrite 分别作为独立单路 ``search`` 召回（不改单路本身），再按标准
        RRF 去重合并排序；``"legacy"`` 保持原拼接查询与返回结构。RRF 候选
        随后进入 ``rerank`` 阶段。返回 dict 中新增 ``retrieval_meta`` 记录
        ``fusion_strategy``、``rrf_k`` 及融合明细。
        """
        query_expander_cls = self._mod("query_expander_cls")
        strategy, k_val = self._resolve_fusion_options(fusion_strategy, rrf_k)

        q = (query or "")[:2048]
        expansion = None
        search_query = q
        if expand:
            # v6.9.27 (O7)：与 search_broad 一致传入插件扩展词表（只读缓存）
            _ps, _pa = self._plugin_expansion_vocab()
            expander = query_expander_cls(
                extra_synonyms=_ps or None, extra_abbr=_pa or None)
            expansion = expander.expand(q)
            # 用 rewrite 列表里多个查询的并集作为召回（取第一个 rewrite 为主查询）
            search_query = " ".join(expansion.rewrites[:3]) if expansion.rewrites else q

        pool_limit = max(1, min(200, int(max_results) * 3))
        fusion_details: Dict[str, Any] = {}
        if strategy == "rrf":
            # 多路独立召回：原查询 + 各扩展 rewrite 各自排序，互不改单路结果
            route_queries: List[str] = []
            for candidate_q in [q] + list(
                    (expansion.rewrites or []) if expansion else []):
                if candidate_q and candidate_q not in route_queries:
                    route_queries.append(candidate_q)
            if search_query and search_query not in route_queries:
                route_queries.insert(1 if route_queries else 0, search_query)
            route_queries = (route_queries or [q])[:6]
            named_lists: Dict[str, List[Any]] = {}
            chunk_by_id: Dict[str, Any] = {}
            for idx, rq in enumerate(route_queries):
                sub = self.search(
                    query=rq,
                    max_results=pool_limit,
                    min_relevance=float(min_relevance),
                    agent_id=actor,
                    session_id=session_id,
                )
                named_lists[str(idx)] = [
                    (c.memory_id, c) for c in sub.chunks]
                for c in sub.chunks:
                    chunk_by_id.setdefault(c.memory_id, c)
            fused_items = reciprocal_rank_fusion(named_lists, k=k_val)
            ordered_chunks = []
            for item in fused_items[:pool_limit]:
                ch = chunk_by_id.get(item.item_id)
                if ch is not None:
                    ordered_chunks.append(ch)
                    fusion_details[str(item.item_id)] = {
                        "score": item.score,
                        "ranks": item.ranks,
                        "contributions": item.contributions,
                    }
            base_chunks = ordered_chunks
        else:
            base = self.search(
                query=search_query,
                max_results=pool_limit,
                min_relevance=float(min_relevance),
                agent_id=actor,
                session_id=session_id,
            )
            base_chunks = base.chunks

        retrieval_meta = {
            "fusion_strategy": strategy,
            "rrf_k": k_val,
        }
        if strategy == "rrf":
            retrieval_meta["fusion_details"] = fusion_details

        if not rerank:
            return {
                "query_original": q,
                "query_expansion": expansion.to_dict() if expansion else None,
                "chunks": [{"memory_id": c.memory_id, "content": c.content,
                            "relevance_score": float(c.relevance_score),
                            "category": c.category,
                            "layer": c.layer.value if hasattr(c.layer, 'value') else str(c.layer),
                            "tags": list(c.tags) if c.tags else []}
                           for c in base_chunks[:max_results]],
                "rerank": False,
                "retrieval_meta": retrieval_meta,
            }
        # 转成重排输入
        cands = []
        for c in base_chunks:
            meta = {"memory_id": c.memory_id}
            try:
                entry = self._authorized_memory(c.memory_id, actor, session_id)
                if entry is not None:
                    # v5.5.6 fix(P2-2): 透传元数据；枚举统一取 .value（layer 输出与 search 一致的小写）
                    imp_v = getattr(entry, "importance", None)
                    lay_v = getattr(entry, "layer", None)
                    meta["importance"] = getattr(imp_v, "value", imp_v)
                    meta["category"] = getattr(entry, "category", None)
                    meta["layer"] = getattr(lay_v, "value", lay_v)
                    meta["tags"] = getattr(entry, "tags", None)
            except Exception:
                pass
            cands.append({
                "memory_id": c.memory_id,
                "content": c.content,
                "original_score": float(c.relevance_score),
                **meta,
            })
        reranker = self._mod("cross_encoder_reranker_cls")()
        reranked = reranker.rerank(q, cands, top_k=max(1, int(rerank_top_k)))
        reranked = reranked[:max(1, int(max_results))]
        return {
            "query_original": q,
            "query_expansion": expansion.to_dict() if expansion else None,
            "initial_count": len(base_chunks),
            "reranked_count": len(reranked),
            "reranked": [r.to_dict() for r in reranked],
            "retrieval_meta": retrieval_meta,
        }

    # --- 5. 会话焦点增强 ---
    def session_focus(self, messages: List[Dict[str, Any]],
                      window_size: int = 40,
                      augment_query: Optional[str] = None) -> Dict[str, Any]:
        """会话焦点聚类 + 漂移检测 + 查询增强（v5.3.9 新增）

        messages: [{id, role, content, timestamp}]
        """
        session_focus_cls = self._mod("session_focus_cls")
        engine = session_focus_cls(max_messages_per_window=max(5, int(window_size)))
        summary = engine.summarize(messages or [], window_size=max(5, int(window_size)))
        out = summary.to_dict()
        if augment_query:
            out["enhanced_query"] = summary.enhance_query(str(augment_query))
        return out

    # ===== v5.4.3 新增 API 包装 =====

    def agent_influence_map(self,
                            agent_id: str,
                            days: int = 30) -> Dict[str, Any]:
        """Agent 记忆影响力图谱（v5.4.3 新增）

        分析指定 Agent 的记忆如何被其他 Agent 引用/关联，以及该 Agent
        引用了哪些其他 Agent 的记忆，构建双向影响力网络。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            影响力图谱：节点列表、边列表、入度/出度排行、核心影响力 Agent
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.agent_influence_map(agent_id, days)

    def memory_overlap(self,
                       agent_id_a: str,
                       agent_id_b: str,
                       days: int = 30) -> Dict[str, Any]:
        """记忆重叠分析（v5.4.3 新增）

        分析两个 Agent 的记忆在标签、分类、关键词层面的重叠度，
        识别共同知识领域和各自独有的知识领域。

        Args:
            agent_id_a: Agent A ID
            agent_id_b: Agent B ID
            days: 回溯天数（1-365）

        Returns:
            重叠分析：标签重叠率、分类重叠率、Jaccard 相似度
        """
        if not agent_id_a or not isinstance(agent_id_a, str):
            return {"error": "Agent A ID 不能为空"}
        if not agent_id_b or not isinstance(agent_id_b, str):
            return {"error": "Agent B ID 不能为空"}
        import unicodedata
        agent_id_a = "".join(c for c in agent_id_a[:128]
                             if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        agent_id_b = "".join(c for c in agent_id_b[:128]
                             if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.memory_overlap(agent_id_a, agent_id_b, days)

    def conflict_graph(self,
                       agent_id: str,
                       days: int = 30) -> Dict[str, Any]:
        """记忆冲突检测图（v5.4.3 新增）

        检测同一 Agent 记忆中潜在的知识冲突：相同标签/分类下
        重要性差异显著的记忆对，或内容关键词高度重叠但重要性
        矛盾的记忆对。

        Args:
            agent_id: Agent ID
            days: 回溯天数（1-365）

        Returns:
            冲突图：冲突节点对、冲突类型、严重度分布、冲突密度
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        days = max(1, min(365, int(days)))
        return self._storage.conflict_graph(agent_id, days)

    def drama_quote_map(self, drama_id: str) -> Dict[str, Any]:
        """经典台词地图（v5.4.3 新增）

        将短剧中的经典台词映射到集/场景/角色维度，分析经典台词的
        分布密度、角色贡献度和集数集中度。

        Args:
            drama_id: 短剧 ID

        Returns:
            台词地图：按集分布、按角色分布、按场景分布、台词时间线
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_quote_map(drama_id)

    def character_growth(self,
                         drama_id: str,
                         character_id: str) -> Dict[str, Any]:
        """角色成长深度分析（v5.4.3 新增）

        在 character_arc 基础上深化分析：情感成长轨迹、对话复杂度演变、
        角色活跃度阶段划分。

        Args:
            drama_id: 短剧 ID
            character_id: 角色 ID

        Returns:
            成长分析：情感弧线、复杂度曲线、活跃度阶段、成长评分
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        if not character_id or not isinstance(character_id, str):
            return {"error": "角色 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        character_id = "".join(c for c in character_id[:64]
                               if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.character_growth(drama_id, character_id)

    def scene_rhythm(self, drama_id: str) -> Dict[str, Any]:
        """场景节奏分析（v5.4.3 新增）

        分析短剧各场景的台词密度、对话节奏和场景长度分布，
        识别快节奏/慢节奏场景，评估整体节奏健康度。

        Args:
            drama_id: 短剧 ID

        Returns:
            节奏分析：各场景节奏数据、节奏曲线、节奏分类、整体评估
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.scene_rhythm(drama_id)

    # ===== v5.4.8 新增 =====

    def agent_memory_reinforce(self, agent_id: str,
                               min_access_count: int = 3,
                               boost_importance: bool = True,
                               dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆强化（v5.4.8）— 基于访问频率自动提升高频记忆重要性"""
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        min_access_count = max(1, int(min_access_count))
        return self._storage.agent_memory_reinforce(
            agent_id, min_access_count, boost_importance, dry_run)

    def agent_shared_memories(self, from_agent: str, to_agent: str,
                              categories: Optional[List[str]] = None,
                              max_count: int = 50,
                              dry_run: bool = False) -> Dict[str, Any]:
        """跨 Agent 记忆共享（v5.4.8）— 将源 Agent 记忆复制给目标 Agent"""
        if not isinstance(from_agent, str) or not isinstance(to_agent, str):
            return {"error": "Agent ID 必须为字符串"}
        if not from_agent or not to_agent:
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        from_agent = "".join(c for c in from_agent[:128]
                             if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        to_agent = "".join(c for c in to_agent[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        max_count = max(1, min(1000, int(max_count)))
        return self._storage.agent_shared_memories(
            from_agent, to_agent, categories, max_count, dry_run)

    def agent_knowledge_domains(self, agent_id: str,
                                top_n: int = 10) -> Dict[str, Any]:
        """Agent 知识领域分析（v5.4.8）— 分析 Agent 知识分布"""
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        top_n = max(1, min(100, int(top_n)))
        return self._storage.agent_knowledge_domains(agent_id, top_n)

    def drama_generate_scene(self, drama_id: str, scene_title: str,
                             characters: Optional[List[str]] = None,
                             mood: str = "neutral",
                             setting: str = "") -> Dict[str, Any]:
        """AI 短剧场景生成（v5.4.8）— 基于上下文生成新场景"""
        if not isinstance(drama_id, str) or not isinstance(scene_title, str):
            return {"error": "短剧 ID 和场景标题必须为字符串"}
        if not drama_id or not scene_title:
            return {"error": "短剧 ID 和场景标题不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        scene_title = "".join(c for c in scene_title[:256]
                              if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        mood = "".join(c for c in mood[:32]
                       if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        setting = "".join(c for c in setting[:512]
                          if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        if characters:
            characters = [str(c)[:64] for c in characters[:50] if c]
        return self._storage.drama_generate_scene(
            drama_id, scene_title, characters, mood, setting)

    def drama_emotion_timeline(self, drama_id: str) -> Dict[str, Any]:
        """短剧情感时间线（v5.4.8）— 分析情感走向和曲线"""
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_emotion_timeline(drama_id)

    # ===== v5.5.0 新增：Agent 记忆终极增强 =====

    def agent_memory_snapshot(self, agent_id: str,
                               label: str = "") -> Dict[str, Any]:
        """Agent 记忆快照（v5.5.0）— 创建指定时间点的记忆全量快照

        快照包含该 Agent 的所有记忆元数据与内容摘要，可用于备份、
        版本对比和回滚参考。快照本身为只读，不影响原记忆。

        Args:
            agent_id: Agent ID
            label: 快照标签（可选，用于标识快照用途）

        Returns:
            {snapshot_id, agent_id, label, memory_count, created_at, categories}
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        label = "".join(c for c in (label or "")[:128]
                        if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.agent_memory_snapshot(agent_id, label)

    def agent_memory_deduplicate(self, agent_id: str,
                                   similarity_threshold: float = 0.85,
                                   dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆去重（v5.5.0）— 识别并合并高度相似的重复记忆

        基于内容相似度、标签重叠和分类匹配检测重复记忆，
        保留访问次数最多/重要性最高的版本，将低版本标记为合并。

        Args:
            agent_id: Agent ID
            similarity_threshold: 相似度阈值（0.5-1.0），高于此值视为重复
            dry_run: 仅预览不执行合并

        Returns:
            {evaluated, duplicates_found, merged, groups, dry_run}
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        similarity_threshold = max(0.5, min(1.0, float(similarity_threshold)))
        return self._storage.agent_memory_deduplicate(
            agent_id, similarity_threshold, dry_run)

    def agent_memory_health_check(self, agent_id: str) -> Dict[str, Any]:
        """Agent 记忆健康检查（v5.5.0）— 全面评估记忆系统健康状态

        评估维度：记忆总量、层级分布、重复率、遗忘风险、质量分布、
        访问活跃度、分类均衡度、加密状态、索引完整性。

        Args:
            agent_id: Agent ID

        Returns:
            {agent_id, overall_score, dimensions, issues, recommendations}
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.agent_memory_health_check(agent_id)

    def agent_memory_importance_recalibrate(self, agent_id: str,
                                              dry_run: bool = False) -> Dict[str, Any]:
        """Agent 记忆重要度重校准（v5.5.0）— 基于实际使用模式重新评估重要性

        综合访问频率、最近访问时间、关联记忆数量、质量评分等因子，
        重新评估每条记忆的重要性等级，修正主观标注的偏差。

        Args:
            agent_id: Agent ID
            dry_run: 仅预览不执行更新

        Returns:
            {evaluated, upgraded, downgraded, unchanged, details, dry_run}
        """
        if not agent_id or not isinstance(agent_id, str):
            return {"error": "Agent ID 不能为空"}
        import unicodedata
        agent_id = "".join(c for c in agent_id[:128]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.agent_memory_importance_recalibrate(agent_id, dry_run)

    # ===== v5.5.0 新增：AI 短剧终极增强 =====

    def drama_generate_episode(self, drama_id: str,
                                episode_number: int,
                                theme: str = "",
                                num_scenes: int = 3,
                                mood: str = "neutral") -> Dict[str, Any]:
        """AI 短剧分集生成（v5.5.0）— 生成完整一集的多场景结构大纲

        基于短剧类型、已有剧情和角色设定，生成包含多个场景的
        分集大纲，每场景含标题、目的、情感基调和关键事件建议。

        Args:
            drama_id: 短剧 ID
            episode_number: 集数（≥1）
            theme: 本集主题（可选）
            num_scenes: 场景数量（1-10）
            mood: 整体情感基调

        Returns:
            {episode_id, drama_id, episode_number, theme, scenes, suggestions}
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        episode_number = max(1, min(10000, int(episode_number)))
        num_scenes = max(1, min(10, int(num_scenes)))
        theme = "".join(c for c in (theme or "")[:256]
                        if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        mood = "".join(c for c in (mood or "")[:32]
                       if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        return self._storage.drama_generate_episode(
            drama_id, episode_number, theme, num_scenes, mood)

    def drama_character_dialogue(self, drama_id: str,
                                   character_name: str,
                                   context: str = "",
                                   emotion: str = "neutral",
                                   num_lines: int = 3) -> Dict[str, Any]:
        """AI 短剧角色台词生成（v5.5.0）— 基于角色性格和情境生成台词建议

        分析角色的历史台词、性格设定和当前情境，生成符合角色人设的
        台词建议，支持指定情感倾向和台词数量。

        Args:
            drama_id: 短剧 ID
            character_name: 角色名称
            context: 当前情境/上下文描述
            emotion: 期望情感（neutral/happy/sad/angry/surprised/tense）
            num_lines: 生成台词数量（1-10）

        Returns:
            {character, drama_id, emotion, lines, context_analysis}
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        if not character_name or not isinstance(character_name, str):
            return {"error": "角色名称不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        character_name = "".join(c for c in character_name[:64]
                                 if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        context = "".join(c for c in (context or "")[:512]
                         if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        emotion = "".join(c for c in (emotion or "")[:32]
                         if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        num_lines = max(1, min(10, int(num_lines)))
        return self._storage.drama_character_dialogue(
            drama_id, character_name, context, emotion, num_lines)

    def drama_plot_twist_suggest(self, drama_id: str,
                                   num_suggestions: int = 3) -> Dict[str, Any]:
        """AI 短剧剧情反转建议（v5.5.0）— 基于已有剧情生成反转创意

        分析当前剧情走向、角色关系和伏笔设置，生成可能的剧情反转
        建议，包括反转类型、铺垫方式和对后续剧情的影响评估。

        Args:
            drama_id: 短剧 ID
            num_suggestions: 建议数量（1-10）

        Returns:
            {drama_id, current_analysis, twists, recommendations}
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        num_suggestions = max(1, min(10, int(num_suggestions)))
        return self._storage.drama_plot_twist_suggest(drama_id, num_suggestions)

    def drama_script_export(self, drama_id: str,
                             format: str = "standard") -> Dict[str, Any]:
        """AI 短剧剧本导出（v5.5.0）— 将短剧数据导出为格式化剧本

        整合场次、角色、台词信息，生成标准格式的剧本内容，
        支持按集导出和全剧导出。

        Args:
            drama_id: 短剧 ID
            format: 导出格式（standard/condensed/detailed）

        Returns:
            {drama_id, title, format, script_content, total_scenes, total_lines}
        """
        if not drama_id or not isinstance(drama_id, str):
            return {"error": "短剧 ID 不能为空"}
        import unicodedata
        drama_id = "".join(c for c in drama_id[:64]
                           if unicodedata.category(c)[0] != "C" or c in "\n\r\t")
        valid_formats = {"standard", "condensed", "detailed"}
        if format not in valid_formats:
            format = "standard"
        return self._storage.drama_script_export(drama_id, format)

