# -*- coding: utf-8 -*-
"""评测后端（参赛者协议）。

任何记忆系统实现 BaseBackend 协议即为同等地位的参赛者：
add() 接收对话轮，search() 对问题返回 top-K 记忆片段。

内置：
- MindForgeBackend     — MindForge 本体（临时库，评测后即弃）
- AssemblyMindForgeBackend — v6.9.0 装配层：按问题类别把
  search_chain / search_temporal / search_broad 接进同一评测管线
- ContextWindowBackend — 基线：无记忆检索，把全部轮次原样当片段
  返回（模拟「裸上下文窗口」，供对比记忆系统的增量价值）

远程系统（Mem0 / Zep 等 API 服务）实现同名方法即可接入；
CLI --backend 列表按注册表动态扩展。
"""
import os
import tempfile
from typing import Any, Dict, List, Optional, Protocol

from .dates import to_iso_date


class RetrievedChunk(Dict[str, Any]):
    """检索片段统一表示：content / category / score。"""


class BaseBackend(Protocol):
    """参赛者协议。实现方不继承也可（鸭子类型）。

    v6.8.1 起可选扩展：add() 接受 metas（轮次坐标），search() 接受
    expand_context / time_anchor（与 MindForge 本体同参）。v6.9.0
    再追加 category（数据集类别透传，装配层路由用）。只实现
    旧签名（add(texts, category) / search(query, k)）依然合法——
    runner 对 TypeError 逐级自动降级。
    """

    name: str

    def add(self, texts: List[str], category: str,
            metas: Optional[List[Dict[str, str]]] = None) -> int:
        """批量写入记忆，返回写入条数。"""

    def search(self, query: str, k: int, expand_context: int = 0,
               time_anchor: Optional[str] = None,
               category: Optional[str] = None) -> List[RetrievedChunk]:
        """检索 top-K，返回 [{content, category, score}]。"""

    def close(self) -> None:
        """释放资源（临时库/连接）。"""

    def reset(self) -> None:
        """清空当前记忆库（评测按会话分组，每组独立库）。"""


class MindForgeBackend:
    """MindForge 本体。每个评测对象一个临时库，评测后即弃。

    ``embedding``（v6.9.6）：dense 路后端名（fastembed /
    sentence_transformers / ollama / fake …），None = 纯词法三路
    （沿用 58.4% 口径）。设置的是进程级环境变量
    ``MINDFORGE_EMBEDDING_BACKEND``——EmbeddingEngine 由 storage
    惰性创建并读取该变量，评测进程是独立进程，无副作用。
    """

    name = "mindforge"

    def __init__(self, encrypted: bool = False, seed: int = 42,
                 workdir: Optional[str] = None,
                 embedding: Optional[str] = None) -> None:
        if embedding:
            os.environ["MINDFORGE_EMBEDDING_BACKEND"] = embedding
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig
        self._dir = workdir or tempfile.mkdtemp(prefix="mf_bench_")
        self._enc = encrypted
        cfg = MemoryConfig(
            db_path=os.path.join(self._dir, "bench.db"),
            key_file=None, encrypted=encrypted)
        self._mf = MindForge(config=cfg)
        if encrypted:
            self._mf.init_with_password(f"bench-pw-{seed}")

    def add(self, texts: List[str], category: str,
            metas: Optional[List[Dict[str, str]]] = None) -> int:
        """批量写入记忆。

        v6.8.1：metas 可选（与 texts 等长的 [{dia, day, date}, ...]，
        LoCoMo 加载器透传）。给定后按全量管道同源方案打坐标 tags
        （day:/ti:/dia:/ctxgrp:/ctxseq:/ctxdate:），使 search 的
        expand_context / time_anchor 生效——否则通用 harness 无法
        复现 58.4% 口径。
        """
        for i, t in enumerate(texts):
            tags = None
            if metas and i < len(metas):
                m = metas[i]
                raw_date = (m.get("date") or "").strip()
                # v6.9.0：ctxdate 必须是 ISO，否则 _normalize_temporal
                # 在窗口扩展时不会把 "last night" 换算成绝对日期。
                d = to_iso_date(raw_date) or raw_date
                tags = [f"day:{m.get('day', '')}", f"ti:{i}",
                        f"dia:{m.get('dia', '')}", f"ctxgrp:bench-{m.get('day', '')}",
                        f"ctxseq:{i}"] + ([f"ctxdate:{d}"] if d else [])
            self._mf.add(t, category=category, source_agent="bench_pipeline",
                         tags=tags)
        return len(texts)

    @staticmethod
    def _to_chunk(h: Any) -> RetrievedChunk:
        tags = list(getattr(h, "tags", []) or [])
        date = ""
        for t in tags:
            if t.startswith("ctxdate:"):
                date = t[8:]
                break
        content = h.content
        if h.context_expansion:
            # 与全量管道 ctx 组装同源：日期行 + 展开邻居轮
            lines = ([f"[{date}]"] if date else []) + [content]
            lines += [t for _, t in h.context_expansion]
            content = "\n".join(lines)
        elif date:
            # v6.9.0：单轮命中同样带日期前缀——时序题的证据自包含
            # 时间坐标，answerer 不需要再从 tags 猜。
            content = f"[{date}] {content}"
        return RetrievedChunk(content=content,
                              category=getattr(h, "category", ""),
                              score=float(getattr(h, "score", 0.0) or 0.0),
                              tags=tags)

    def search(self, query: str, k: int, expand_context: int = 0,
               time_anchor: Optional[str] = None,
               category: Optional[str] = None) -> List[RetrievedChunk]:
        hits = self._mf.search(query, max_results=k,
                               expand_context=expand_context,
                               time_anchor=time_anchor)
        return [self._to_chunk(h) for h in hits.chunks[:k]]

    def reset(self) -> None:
        """清空当前库：关闭旧实例，重建一个全新临时库。"""
        self.close()
        self._dir = tempfile.mkdtemp(prefix="mf_bench_")
        from mindforge.core.mindforge import MindForge
        from mindforge.core.types import MemoryConfig
        cfg = MemoryConfig(
            db_path=os.path.join(self._dir, "bench.db"),
            key_file=None, encrypted=self._enc)
        self._mf = MindForge(config=cfg)
        if self._enc:
            self._mf.init_with_password("bench-pw-reset")

    def close(self) -> None:
        try:
            self._mf.close()
        except Exception:
            pass
        try:
            os.remove(os.path.join(self._dir, "bench.db"))
        except OSError:
            pass


class AssemblyMindForgeBackend(MindForgeBackend):
    """v6.9.0 装配层后端：按问题类别路由产品检索能力。

    - 多跳聚合 → ``search_chain``（实体回流 + 底座融合）
    - 时序      → ``search_temporal``（bi-temporal 过滤 + 时间锚迭代）
    - 开放域    → ``search_broad``（召回不足触发扩展）
    - 其余      → 普通 ``search``

    ``budget_multiplier``：弱桶（多跳/时序/开放域）的检索预算倍数。
    v6.8.1 证据召回分析显示同 k 的多样性选择无净收益、多跳全证据
    召回只能靠加大 k（k=30 49% → k=60 约 78% 上限）；装配层把
    「按问题类型加预算」变成显式协议参数，默认 2 倍、上限 60，
    单跳/对抗桶不受影响。
    """

    name = "mindforge-assembly"
    # v6.9.7：类级默认值——search() 不得依赖 __init__ 一定跑过
    # （object.__new__ 构造的鸭子类型后端 / 子类覆盖场景）。
    _chain_feedback = 0

    def __init__(self, encrypted: bool = False, seed: int = 42,
                 workdir: Optional[str] = None,
                 budget_multiplier: int = 2,
                 max_budget: int = 60,
                 embedding: Optional[str] = None,
                 chain_feedback: int = 0) -> None:
        super().__init__(encrypted=encrypted, seed=seed, workdir=workdir,
                         embedding=embedding)
        self._budget_multiplier = max(1, int(budget_multiplier))
        self._max_budget = max(1, int(max_budget))
        self._chain_feedback = max(0, int(chain_feedback))
        self.last_strategy: str = ""

    def search(self, query: str, k: int, expand_context: int = 0,
               time_anchor: Optional[str] = None,
               category: Optional[str] = None) -> List[RetrievedChunk]:
        from .assembly import assemble_search, classify_question

        kind = classify_question(query, category)
        budget = k
        if kind in ("multihop", "temporal", "open_domain"):
            budget = min(self._max_budget,
                         max(k, k * self._budget_multiplier))
        res = assemble_search(
            self._mf, query, max_results=budget,
            expand_context=expand_context, time_anchor=time_anchor,
            category=category, base_results=k,
            chain_feedback=getattr(self, "_chain_feedback", 0))
        self.last_strategy = getattr(res, "strategy_used", "")
        return [self._to_chunk(h) for h in res.chunks[:budget]]


class ContextWindowBackend:
    """裸上下文窗口基线：不做任何检索，把全部轮次直接当片段返回。

    用途：证明记忆系统的增量价值（对比「不用记忆系统」的下限）。
    检索延迟记为 0（无检索发生），Recall/MRR 仍按片段位置正常计算。
    """

    name = "context_window"

    def __init__(self, **kwargs: Any) -> None:
        self._turns: List[RetrievedChunk] = []

    def add(self, texts: List[str], category: str,
            metas: Optional[List[Dict[str, str]]] = None) -> int:
        self._turns = [RetrievedChunk(content=t, category=category, score=1.0)
                       for t in texts]
        return len(texts)

    def search(self, query: str, k: int, **_kw: Any) -> List[RetrievedChunk]:
        return self._turns[:k]

    def reset(self) -> None:
        self._turns = []

    def close(self) -> None:
        self._turns = []


BACKEND_REGISTRY: Dict[str, Any] = {
    "mindforge": MindForgeBackend,
    "mindforge-assembly": AssemblyMindForgeBackend,
    "context_window": ContextWindowBackend,
}
