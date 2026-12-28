"""
MindForge v5.0 类型定义
"""

from enum import Enum
from dataclasses import dataclass, field
import warnings
from pathlib import Path
from typing import List, Optional, Dict, Any


class PrivacyLevel(Enum):
    """隐私级别"""
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    PRIVATE = "PRIVATE"
    STRICT = "STRICT"

    @classmethod
    def from_string(cls, value: str) -> "PrivacyLevel":
        try:
            return cls(value.upper())
        except ValueError:
            return cls.INTERNAL

    def to_int(self) -> int:
        mapping = {"PUBLIC": 0, "INTERNAL": 1, "PRIVATE": 2, "STRICT": 3}
        return mapping[self.value]


class Importance(Enum):
    """重要性级别"""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @classmethod
    def from_string(cls, value: str) -> "Importance":
        try:
            return cls(value.upper())
        except ValueError:
            return cls.MEDIUM

    def to_int(self) -> int:
        mapping = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
        return mapping[self.value]


class MemoryType(Enum):
    """记忆类型（多模态）"""
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    CODE = "code"
    STRUCTURED = "structured"
    MULTIMODAL = "multimodal"

    @classmethod
    def from_string(cls, value: str) -> "MemoryType":
        try:
            return cls(value.lower())
        except ValueError:
            return cls.TEXT


class MemoryLayer(Enum):
    """记忆层级（四层架构）"""
    SENSORY = "sensory"
    SHORT_TERM = "short_term"
    LONG_TERM = "long_term"
    PERMANENT = "permanent"

    @classmethod
    def from_string(cls, value: str) -> "MemoryLayer":
        try:
            return cls(value.lower())
        except ValueError:
            return cls.SHORT_TERM

    def to_int(self) -> int:
        mapping = {"sensory": 0, "short_term": 1, "long_term": 2, "permanent": 3}
        return mapping[self.value]


# 7.0 弃用政策 §2.2：计划于 7.0.0 移除的 10 个未接线 MemoryConfig 字段及其默认值。
# 7.0 主线开发早期执行第 2 步（显式传入非默认值时发 DeprecationWarning）；
# 字段物理删除、kw_only=True 与旧配置未知键宽容忽略在 7.0.0 第 3 步一并落地。
DEPRECATED_MEMORY_CONFIG_FIELDS = {
    "auto_consolidate": True,
    "consolidate_interval_hours": 24,
    "forget_curve_enabled": True,
    "vector_dim": 384,
    "max_short_term_items": 100,
    "sensory_buffer_size": 50,
    "sensory_retention_seconds": 30,
    "webhooks": None,
    "webhook_secret": "",
    "event_bus_enabled": True,
}


@dataclass(init=False)
class MemoryConfig:
    """记忆系统配置

    v6.9.27 (O21) 诚实口径说明——以下字段在全仓生产代码中经 grep 核实
    没有 ``config.<field>`` 读取点（仅有字段定义或 dict 配置读取），自
    v6.9.27 起标记 deprecated，未接线，勿依赖自动调度：
      - ``auto_consolidate`` / ``consolidate_interval_hours``（自动巩固调度未接线）
      - ``forget_curve_enabled``（遗忘曲线开关未读取本字段）
      - ``max_short_term_items`` / ``sensory_buffer_size`` /
        ``sensory_retention_seconds``（容量与感官层参数未读取本字段）
      - ``webhooks`` / ``webhook_secret`` / ``event_bus_enabled``
        （EventBus 走 ``EventBus.configure_from_dict`` 的字典参数而非本配置对象；
        ``EventBus`` 本身在门面惰性使用，不受 ``event_bus_enabled`` 控制）
      - ``vector_dim``（嵌入维度由实际后端模型输出决定，未读取本字段）

    兼容性说明（7.0 主线起）：旧「保留默认值、不删除、不发 deprecation warning」
    承诺已由 v6.9.30 弃用预告正式废止（见 docs/VERSIONING_AND_DEPRECATION.md §2.2）。
    当前 7.0 主线开发早期执行第 2 步：字段与默认值保留、显式传入**非默认值**时发
    ``DeprecationWarning``（默认实例化及显式传默认值不发噪音）；``7.0.0`` 将执行第 3 步：
    删除这 10 个字段并设 ``kw_only=True``，旧配置中的未知键忽略并输出 warning 日志。

    v6.9.28 新接线字段（非 deprecated）：``fusion_strategy``（默认 ``"rrf"``，
    用于主多路召回 ``search_broad`` / ``search_enhanced``；可设 ``"legacy"``）与
    ``rrf_k``（默认 ``60.0``）。``search_multi`` 为保留首查优先序契约默认
    ``"legacy"``，可经其 ``fusion_strategy`` 参数或环境变量切 ``"rrf"``。
    """
    db_path: str = "./data/memory.db"
    # v6.7.4 环境事故根治：旧默认 "./data/.key" 依赖 cwd——db 在临时目录而
    # key 落进 cwd/data 的错位曾致本地 8 例 CLI 测试误判加密态（CHANGELOG
    # v6.7.4 环境事故小节）。None = 未显式指定，__post_init__ 锚定 db_path
    # 同目录 ".key"；显式传参者（含旧值 "./data/.key"）行为完全不变。
    key_file: Optional[str] = None
    encrypted: bool = True
    default_privacy: PrivacyLevel = PrivacyLevel.INTERNAL
    default_importance: Importance = Importance.MEDIUM
    default_layer: MemoryLayer = MemoryLayer.SHORT_TERM
    # v6.9.27 起标记 deprecated，未接线，勿依赖自动调度（保留默认值，不告警）
    auto_consolidate: bool = True
    # v5.7.9：add/update 后自动抽取实体/关系入知识图谱（此字段已接线）
    # v6.5.7 默认开启：图检索路（六路检索第 6 路）依赖 KG 数据，
    # 图空则该路空转——默认建图使六路开箱即用。正则抽取每条
    # 1-2ms 级，开销可忽略；显式置 False 可回到旧行为。
    auto_extract_graph: bool = True
    # v6.9.27 起标记 deprecated，未接线，勿依赖自动调度（保留默认值，不告警）
    consolidate_interval_hours: int = 24
    # v6.9.27 起标记 deprecated，未接线，勿依赖自动调度（保留默认值，不告警）
    forget_curve_enabled: bool = True
    # v6.9.27 起标记 deprecated，未接线（维度由嵌入后端实际输出决定）
    vector_dim: int = 384
    # v6.9.27 起标记 deprecated，未接线，勿依赖自动调度
    max_short_term_items: int = 100
    # v6.9.27 起标记 deprecated，未接线（grep 核实生产无 config 读取点）
    sensory_buffer_size: int = 50
    sensory_retention_seconds: int = 30  # 同上：v6.9.27 起标记 deprecated，未接线
    # v5.4.9 新增：Webhook / 事件通知配置
    # v6.9.27 起标记 deprecated，未接线（事件配置请用 EventBus 方法或字典）
    webhooks: Optional[List[Dict[str, Any]]] = None
    webhook_secret: str = ""  # 同上：v6.9.27 起标记 deprecated，未接线
    event_bus_enabled: bool = True  # v6.9.27 起标记 deprecated，未接线
    # v6.9.27 (O7/O22)：是否在初始化阶段自动加载插件并缓存词表（默认开启，
    # 可用 MINDFORGE_PLUGIN_AUTOLOAD=0 关闭；检索热路径始终只读已缓存词表）。
    auto_load_plugins: bool = True
    # v6.7.6 F5：派生数据（当前为向量 embedding）加密开关，默认关闭。
    # 仅对加密库生效；明文库即便显式开启也不生效（fail-safe）。
    encrypt_derived: bool = False
    # v6.9.28：多路候选合并融合策略（"legacy" 或 "rrf"）与 RRF 平滑常数。
    # 仅作用于门面 search_multi / search_broad / search_enhanced 的多路合并，
    # 不改单路 QueryEngine.search 内部的分数尺度与 min_relevance 契约。
    fusion_strategy: str = "rrf"
    rrf_k: float = 60.0
    key_file_explicit: bool = field(default=False, init=False, repr=False, compare=False)

    def __init__(self, *args, **kwargs):
        # 自定义 __init__ 的目的仅为识别「显式传入」的字段名（dataclass 自动 init
        # 无法区分默认值与显式传同值），其余行为（默认值、位置参数顺序、重复/未知
        # 参数 TypeError、__post_init__）与标准 dataclass init 保持一致。
        from dataclasses import fields as _dc_fields, MISSING as _MISSING
        init_fields = [f for f in _dc_fields(type(self)) if f.init]
        if len(args) > len(init_fields):
            raise TypeError(
                f"MemoryConfig() takes {len(init_fields)} positional arguments "
                f"but {len(args)} were given")
        for idx, arg in enumerate(args):
            name = init_fields[idx].name
            if name in kwargs:
                raise TypeError(
                    f"MemoryConfig() got multiple values for argument '{name}'")
            kwargs[name] = arg
        explicit: Dict[str, Any] = {}
        for f in init_fields:
            name = f.name
            if name in kwargs:
                val = kwargs.pop(name)
                explicit[name] = val
            elif f.default is not _MISSING:
                val = f.default
            elif f.default_factory is not _MISSING:
                val = f.default_factory()
            else:
                raise TypeError(f"MemoryConfig() missing required argument: '{name}'")
            setattr(self, name, val)
        if kwargs:
            first = next(iter(kwargs))
            raise TypeError(
                f"MemoryConfig() got an unexpected keyword argument '{first}'")
        for name, default in DEPRECATED_MEMORY_CONFIG_FIELDS.items():
            if name in explicit and explicit[name] != default:
                warnings.warn(
                    f"MemoryConfig.{name} 未接线且计划于 7.0.0 移除"
                    "（docs/VERSIONING_AND_DEPRECATION.md §2.2）；替代方式："
                    "m.consolidate() / EventBus.configure_from_dict / 嵌入后端实际维度。"
                    "请停止传入该参数。",
                    DeprecationWarning,
                    stacklevel=2,
                )
        self.__post_init__()

    def __post_init__(self):
        # v6.9.27 (O21) 校验说明：O21 所列 deprecated/未接线字段刻意不做
        # 抛错式强校验、不发 warning、不改默认值，避免破坏历史配置反序列化；
        # 其「未接线」事实已在类 docstring 与各字段注释明确标注。
        # v6.7.4 环境事故根治：key_file 未显式指定时锚定 db_path 同目录。
        # 键文件与库文件同处是加密库的合理默认（错位会导致「key 找得到、
        # 库换位置就解不开」的 cwd 陷阱）；显式传参者行为不变。
        self.key_file_explicit = self.key_file is not None
        if self.key_file is None:
            self.key_file = str(Path(self.db_path).parent / ".key")


class DramaGenre(Enum):
    """短剧类型"""
    ROMANCE = "romance"
    SUSPENSE = "suspense"
    COMEDY = "comedy"
    ACTION = "action"
    HORROR = "horror"
    SCIFI = "scifi"
    FANTASY = "fantasy"
    DRAMA = "drama"
    OTHER = "other"

    @classmethod
    def from_string(cls, value: str) -> "DramaGenre":
        try:
            return cls(value.lower())
        except ValueError:
            return cls.OTHER


class DramaStatus(Enum):
    """短剧状态"""
    WATCHING = "watching"
    COMPLETED = "completed"
    PLANNED = "planned"
    DROPPED = "dropped"

    @classmethod
    def from_string(cls, value: str) -> "DramaStatus":
        try:
            return cls(value.lower())
        except ValueError:
            return cls.PLANNED


@dataclass
class DramaSeries:
    """短剧系列"""
    id: str
    title: str
    genre: DramaGenre = DramaGenre.OTHER
    total_episodes: int = 0
    current_episode: int = 0
    status: DramaStatus = DramaStatus.PLANNED
    platform: str = ""
    rating: float = 0.0
    description: str = ""
    tags: List[str] = field(default_factory=list)
    cover_url: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0
    last_watched_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "genre": self.genre.value,
            "total_episodes": self.total_episodes,
            "current_episode": self.current_episode,
            "status": self.status.value,
            "platform": self.platform,
            "rating": self.rating,
            "description": self.description,
            "tags": self.tags,
            "cover_url": self.cover_url,
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_watched_at": self.last_watched_at,
        }


@dataclass
class DramaScene:
    """短剧场次"""
    id: str
    drama_id: str
    episode: int
    scene_number: int
    title: str
    content: str = ""
    location: str = ""
    time_of_day: str = ""
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "drama_id": self.drama_id,
            "episode": self.episode,
            "scene_number": self.scene_number,
            "title": self.title,
            "content": self.content,
            "location": self.location,
            "time_of_day": self.time_of_day,
            "tags": self.tags,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


@dataclass
class DramaCharacter:
    """短剧角色"""
    id: str
    drama_id: str
    name: str
    role: str = "supporting"
    actor: str = ""
    description: str = ""
    personality: str = ""
    avatar_url: str = ""
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "drama_id": self.drama_id,
            "name": self.name,
            "role": self.role,
            "actor": self.actor,
            "description": self.description,
            "personality": self.personality,
            "avatar_url": self.avatar_url,
            "tags": self.tags,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


@dataclass
class DramaLine:
    """短剧台词（可关联为记忆）"""
    id: str
    drama_id: str
    line_text: str
    scene_id: str = ""
    character_id: str = ""
    character_name: str = ""
    context: str = ""
    episode: int = 0
    timestamp: str = ""
    is_classic: bool = False
    memory_id: str = ""
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "drama_id": self.drama_id,
            "scene_id": self.scene_id,
            "character_id": self.character_id,
            "character_name": self.character_name,
            "line_text": self.line_text,
            "context": self.context,
            "episode": self.episode,
            "timestamp": self.timestamp,
            "is_classic": self.is_classic,
            "memory_id": self.memory_id,
            "tags": self.tags,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


# ---------------------------------------------------------------------------
# 入参归一助手（v6.1.2）
# ---------------------------------------------------------------------------

def coerce_memory_id(value: Any) -> Optional[str]:
    """把 memory_id 入参归一为字符串，识别失败返回 None。

    为什么需要它：`mf.add()` 返回的是 `MemoryEntry` 对象，用户很自然地把它原样
    传回其它接口（如 `list_evolutions(m.add(...))`）。历史上各处写的是
    `if not memory_id or len(memory_id) > 128`，对对象求 `len()` 直接抛
    `TypeError: object of type 'MemoryEntry' has no len()`——对外表现为崩溃。
    v6.1.1 已在三个入口（learn_from_outcome / follow_up_create / forget_explain）
    修过这类问题，但每个模块各留了一份私有副本；v6.1.2 把规则收敛到此处的唯一
    实现，供 storage 的演变/版本接口共用。

    接受：
      - `str`：原样返回；
      - 带 `id` 字符串属性的对象（`MemoryEntry`、`ExperienceCase` 等）：返回其 `id`。
    其余（int / list / dict / None / 空串 / 超长）一律返回 None，由调用方按各自的
    错误约定处理（返回 error dict 或空列表），不再抛 TypeError。
    """
    if isinstance(value, str):
        candidate = value
    else:
        try:
            inner = getattr(value, "id", None)
        except Exception:  # noqa: BLE001 病态对象（属性访问抛异常）与非法类型同等对待
            return None
        if not isinstance(inner, str):
            return None
        candidate = inner
    if not candidate or len(candidate) > 128:
        return None
    return candidate
