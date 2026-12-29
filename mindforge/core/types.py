"""
MindForge v5.0 类型定义
"""

from enum import Enum
from dataclasses import dataclass, field, fields
from difflib import get_close_matches
import logging
from pathlib import Path
from typing import List, Optional, Dict, Any

logger = logging.getLogger(__name__)

_SENSITIVE_HINT_FIELDS = (
    "encrypted", "key_file", "db_path", "default_privacy",
    "default_importance", "default_layer",
)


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


# 7.0 弃用政策 §2.2 第 3 步（v7.0.0 执行完毕）：已移除的 10 个未接线字段名。
# 供配置反序列化（from_dict）识别旧配置键并给出明确迁移提示；运行时不再存在这些字段。
REMOVED_MEMORY_CONFIG_FIELDS = (
    "auto_consolidate",
    "consolidate_interval_hours",
    "forget_curve_enabled",
    "vector_dim",
    "max_short_term_items",
    "sensory_buffer_size",
    "sensory_retention_seconds",
    "webhooks",
    "webhook_secret",
    "event_bus_enabled",
)


@dataclass(kw_only=True)
class MemoryConfig:
    """记忆系统配置

    v7.0.0（政策 §2.2 第 3 步）变更：原 10 个未接线字段（``auto_consolidate`` 等，
    全名见 ``REMOVED_MEMORY_CONFIG_FIELDS``）已**物理移除**，且所有构造参数改为
    **仅关键字传入（``kw_only=True``）**——位置参数传参会直接抛 ``TypeError``。
    替代方式：自动巩固显式调用 ``m.consolidate()``；事件/Webhook 用
    ``EventBus.configure_from_dict``；嵌入维度由嵌入后端实际输出决定。

    向后兼容底线：从旧 ``config.json`` / 字典恢复配置请用 ``MemoryConfig.from_dict(d)``，
    已删除字段及其他未知键会被忽略并输出 warning 日志（不抛 ``TypeError``）；
    门面 ``MindForge(**kwargs)`` 同样走该宽容路径，保证 6.9.x 备份/配置文件可用。
    而直接 ``MemoryConfig(auto_consolidate=...)`` 属显式写错代码参数，抛 ``TypeError``。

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
    # v5.7.9：add/update 后自动抽取实体/关系入知识图谱（此字段已接线）
    # v6.5.7 默认开启：图检索路（六路检索第 6 路）依赖 KG 数据，
    # 图空则该路空转——默认建图使六路开箱即用。正则抽取每条
    # 1-2ms 级，开销可忽略；显式置 False 可回到旧行为。
    auto_extract_graph: bool = True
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

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "MemoryConfig":
        """从字典安全构造配置：未知键（含 7.0.0 已删的 10 个字段）忽略并告警。

        用于旧 ``config.json``、环境配置字典与旧备份元数据恢复；保证携带 6.9.x
        时代字段的字典不会触发 ``TypeError``。未知值本身不做静默强转。
        """
        if not data:
            return cls()
        init_keys = {f.name for f in fields(cls) if f.init}
        unknown = sorted(str(k) for k in data.keys() if k not in init_keys)
        if unknown:
            removed = sorted(set(unknown) & set(REMOVED_MEMORY_CONFIG_FIELDS))
            logger.warning(
                "MemoryConfig: ignoring %d unknown/removed config key(s): %s%s",
                len(unknown), ", ".join(unknown),
                f" (removed in 7.0.0: {', '.join(removed)})" if removed else "",
            )
            sensitive_defaults = {
                f.name: f.default for f in fields(cls)
                if f.name in _SENSITIVE_HINT_FIELDS
            }
            for key in unknown:
                close = get_close_matches(key, list(sensitive_defaults), n=1, cutoff=0.8)
                if close:
                    target = close[0]
                    logger.warning(
                        "MemoryConfig: unknown key %r looks like %r; key %r is ignored "
                        "and the field default remains in effect (%s=%r)",
                        key, target, key, target, sensitive_defaults[target],
                    )
        return cls(**{k: v for k, v in data.items() if k in init_keys})

    def __post_init__(self):
        # v7.0.0：原 10 个未接线字段已移除；未知配置键的兼容忽略由 from_dict
        # 统一承担并打 warning 日志（本方法只保留 key_file 路径锚定）。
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
