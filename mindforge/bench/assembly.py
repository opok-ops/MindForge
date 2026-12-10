# -*- coding: utf-8 -*-
"""检索装配层（v6.9.0）。

把产品侧已有的三件能力接进评测管线，而不是在 harness 里重写检索：

- ``search_chain`` / ``search_two_hop`` → 多跳聚合题（list / 跨会话证据）
- ``search_temporal``（bi-temporal ``_fact_current`` + 时间锚迭代）→ 时序题
- ``search_broad`` → 开放域推断题

路由优先使用数据集给出的 ``category``（评测协议的一部分，runner 透传），
缺失时退回纯问句形态分类——产品运行期没有类别标签。所有分支都以
普通 ``search`` 为安全底座：底座结果原序全量保留，装配路只填补
剩余预算——装配只能补充候选，不能把底座已有证据挤掉。
"""
import re
from typing import Any, List, Optional

# 与 mindforge.bench.datasets.LOCOMO_CATEGORY_MAP 对齐，同时接受数字/名称
CATEGORY_ALIASES = {
    "1": "multihop", "multihop": "multihop", "multi-hop": "multihop",
    "multi_hop": "multihop", "multi hop": "multihop",
    "2": "temporal", "temporal": "temporal", "time": "temporal",
    "3": "open_domain", "open_domain": "open_domain",
    "open-domain": "open_domain", "open domain": "open_domain",
    "opendom": "open_domain",
    "4": "singlehop", "singlehop": "singlehop", "single-hop": "singlehop",
    "single_hop": "singlehop", "single hop": "singlehop",
    "5": "adversarial", "adversarial": "adversarial",
}

_TEMPORAL_RE = re.compile(
    r"^\s*(when|what\s+(year|month|date|time)|which\s+(year|month|day|date)|"
    r"how\s+long|how\s+many\s+(days|weeks|months|years|hours|minutes)|"
    r"how\s+old)\b|\b(ago|yesterday|today|tomorrow|last\s+(night|week|"
    r"month|year)|next\s+(week|month|year)|as\s+of)\b",
    re.IGNORECASE)

_OPEN_DOMAIN_RE = re.compile(
    r"\b(would|might|could|likely|probably|possibly|be\s+considered|"
    r"personality|traits|what\s+kind\s+of\s+\w+\s+(might|could|would)|"
    r"based\s+on|what\s+.*\s+(be\s+likely|would|might))\b",
    re.IGNORECASE)

_MULTIHOP_RE = re.compile(
    r"\b(all|both|list|activities|hobbies|books|movies|films|places|pets|"
    r"recipes|events|things|skills|recommendations|interests|games|songs|"
    r"instruments|deserts|desserts|foods|sports|trips|travels)\b|"
    r"how\s+many\s+times|what\s+.*\s+(share|in\s+common)",
    re.IGNORECASE)

_STOP = set(
    "what is are was were has have had did does do the a an of in on at to "
    "for from with and or by his her their its both about kind kinds type "
    "types name names how many much when where who whom which why whose "
    "does did do would might could likely".split())


def classify_question(question: str,
                      category: Optional[str] = None) -> str:
    """类别优先，问句形态兜底；返回 multihop/temporal/open_domain/..."""
    if category is not None:
        key = str(category).strip().lower()
        if key in CATEGORY_ALIASES:
            return CATEGORY_ALIASES[key]
    q = question or ""
    if _TEMPORAL_RE.search(q):
        return "temporal"
    if _OPEN_DOMAIN_RE.search(q):
        return "open_domain"
    if _MULTIHOP_RE.search(q):
        return "multihop"
    return "singlehop"


def _tokens(text: str) -> List[str]:
    return re.findall(r"[A-Za-z0-9']+", text or "")


def decompose_multihop(question: str) -> List[str]:
    """枚举型多跳问题的零 LLM 拆解：实体锚 + 属性词两条子查询。

    例：``What recipes has Joanna made?`` →
    ``["What recipes has Joanna made?", "Joanna recipes made",
    "recipes made"]``。目标不是语义拆解，而是让链式检索的 hop1
    结果实体（人名/地名）回流到 hop2，补足跨会话证据。
    """
    q = (question or "").strip()
    if not q:
        return []
    toks = _tokens(q)
    entities: List[str] = []
    for i, t in enumerate(toks):
        base = t[:-2] if t.lower().endswith("'s") else t
        if i > 0 and base[:1].isupper() and base.lower() not in _STOP:
            if base not in entities:
                entities.append(base)
    terms = []
    for t in toks:
        base = t[:-2] if t.lower().endswith("'s") else t
        if base.lower() not in _STOP and len(base) > 1 and base not in entities:
            terms.append(base)
    out = [q]
    if entities and terms:
        out.append(" ".join(entities + terms[:6]))
        out.append(" ".join(terms[:6]))
    elif terms:
        out.append(" ".join(terms[:6]))
    dedup: List[str] = []
    for x in out:
        if x and x not in dedup:
            dedup.append(x)
    return dedup[:4]


def _merge_ranked(primary, extra, limit: int):
    """底座优先合并：primary 原序保真，extra 仅填充剩余名额。

    v6.9.0 实测修正：若跨策略按相关度全局重排，装配候选会把底座已有
    证据挤出 top-K（时序桶出现 1.0→0.0 的回退）。底座是安全线，必须
    原序全部保留；装配路只允许在预算余量内补充新候选。
    """
    merged = []
    seen = set()
    for group in (primary, extra):
        for ch in group:
            if ch.memory_id in seen:
                continue
            seen.add(ch.memory_id)
            merged.append(ch)
            if len(merged) >= limit:
                return merged
    return merged


def _extract_anchors(mf: Any, chunks, limit: int = 5) -> List[str]:
    """从检索结果里抽实体锚（KG 规则抽取，零 LLM；失败则尾部词兜底）。

    v6.9.7：search_chain 内部用的是同一套抽取逻辑，这里抽成装配层
    公共函数，供检索反馈式追加跳复用——追加跳的锚来自「链式检索的
    产物」，而不是原问句的实体词典。
    """
    anchors: List[str] = []
    try:
        kg = mf._knowledge_graph
        texts = " ".join(c.content for c in chunks)
        for name, _etype in kg.extract_entities(texts):
            if name and name not in anchors:
                anchors.append(name)
            if len(anchors) >= limit:
                break
    except Exception:
        anchors = []
    if not anchors:
        for c in chunks[:limit]:
            tail = " ".join(c.content.split()[-3:])
            if tail and tail not in anchors:
                anchors.append(tail)
            if len(anchors) >= limit:
                break
    return anchors


def assemble_search(mf: Any, query: str, max_results: int,
                    expand_context: int = 0,
                    time_anchor: Optional[str] = None,
                    category: Optional[str] = None,
                    base_results: Optional[int] = None,
                    chain_feedback: int = 0):
    """按问题类别路由到产品检索能力，并以普通 search 为安全底座。

    ``base_results``：底座检索名额（默认 = ``max_results``）。装配后端
    传入原始 k，让底座证据全量保留，路由结果只填剩余预算。

    ``chain_feedback``（v6.9.7）：多跳路由的检索反馈式追加跳数。>0 时
    从链式检索产物里再抽实体锚，带着锚追加一次普通检索，新候选排在
    链式结果之后——底座优先合并不变，追加跳只能在预算余量内补位，
    构造上不会把底座证据挤掉。实测全证据命中口径 0 增益（见 CHANGELOG
    v6.9.7 证伪记录），因此**默认 0**，仅作量测实验开关保留。
    """
    from mindforge.core.query import RecallResult

    kind = classify_question(query, category)
    base_limit = max_results if base_results is None else min(
        max_results, max(1, int(base_results)))
    base = mf.search(query, max_results=base_limit,
                     expand_context=expand_context,
                     time_anchor=time_anchor)

    routed = None
    strategy = kind
    if kind == "multihop":
        parts = decompose_multihop(query)
        if len(parts) > 1:
            routed = mf.search_chain(
                parts, per_hop=max(3, max_results // 2),
                max_results=max_results,
                expand_context=expand_context,
                time_anchor=time_anchor)
            strategy = "chain+base"
            hops = 0
            for _ in range(max(0, int(chain_feedback))):
                if not routed or not routed.chunks:
                    break
                # v6.9.7 实测：追加候选排在链式结果之后，只能在预算余量内
                # 补位（链式结果常占满路由名额）——全证据命中口径 0 变化，
                # 仅 2 题证据覆盖率 0.5 → 0.75。给链式结果留名额的变体
                # （截断到预算一半）实测更差（多跳 79% → 74%），已否决。
                seed_chunks = list(routed.chunks)
                anchors = _extract_anchors(mf, seed_chunks)
                if not anchors:
                    break
                extra = mf.search(f"{query} {' '.join(anchors)}",
                                  max_results=max_results,
                                  expand_context=expand_context,
                                  time_anchor=time_anchor)
                known = {c.memory_id for c in seed_chunks}
                new = [c for c in extra.chunks
                       if c.memory_id not in known]
                if not new:
                    break
                hops += 1
                routed = RecallResult(
                    chunks=seed_chunks + new,
                    total_found=len(seed_chunks) + len(new),
                    query_time_ms=round((routed.query_time_ms or 0.0)
                                        + (extra.query_time_ms or 0.0), 2),
                    strategy_used=routed.strategy_used,
                    token_estimate=0)
            if hops:
                strategy = f"chain+feedback{hops}+base"
    elif kind == "temporal":
        routed = mf.search_temporal(
            query, max_results=max_results,
            expand_context=expand_context,
            time_anchor=time_anchor, iterations=2)
        strategy = "temporal+base"
    elif kind == "open_domain":
        routed = mf.search_broad(
            query, max_results=max_results,
            expand_context=expand_context,
            time_anchor=time_anchor)
        strategy = "broad+base"

    if routed is None or not routed.chunks:
        base.strategy_used = f"assemble:{strategy}:base"
        return base

    merged = _merge_ranked(base.chunks, routed.chunks, max_results)
    return RecallResult(
        chunks=merged,
        total_found=len(merged),
        query_time_ms=round((base.query_time_ms or 0.0)
                            + (routed.query_time_ms or 0.0), 2),
        strategy_used=f"assemble:{strategy}",
        token_estimate=sum(len(c.content) for c in merged) // 4)
