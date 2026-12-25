# -*- coding: utf-8 -*-
"""纯函数融合算法（v6.9.28）：标准 Reciprocal Rank Fusion（RRF）。

只依赖标准库，不导入 ``mindforge.modules`` 或存储/门面模块，便于独立测试
与静态类型检查。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, Hashable, List, Mapping, Optional, Sequence, Tuple, Union


@dataclass
class RRFFusedItem:
    """单条 RRF 融合结果。

    Attributes:
        item_id: 去重后的候选标识（如 ``memory_id``）。
        score: RRF 总分 ``sum_i w_i / (k + rank_i)``。
        payload: 该候选首次出现时携带的负载（如 ``MemoryChunk``）。
        ranks: 各来源中的 1-based 名次（未命中该来源则不出现在字典中）。
        contributions: 各来源对该候选的 RRF 分值贡献。
        best_rank: 所有命中来源中的最佳（最小）名次。
    """

    item_id: Hashable
    score: float
    payload: Any = None
    ranks: Dict[str, int] = field(default_factory=dict)
    contributions: Dict[str, float] = field(default_factory=dict)
    best_rank: int = 0


def reciprocal_rank_fusion(
    ranked_lists: Union[Mapping[str, Sequence[Any]], Sequence[Sequence[Any]]],
    k: float = 60.0,
    weights: Optional[Union[Mapping[str, float], Sequence[float]]] = None,
) -> List[RRFFusedItem]:
    """标准 RRF 纯函数融合。

    公式严格为 ``score(d) = sum_i w_i / (k + rank_i(d))``（``rank`` 从 1 开始，
    未命中第 ``i`` 路不加分）。

    Args:
        ranked_lists: 每一路已按相关性从高到低排列的候选序列，元素可为
            ``(item_id, payload)`` 二元组或直接为 ``item_id``。传入 Mapping
            时键为来源名；传入 Sequence 时来源名为 ``"0"``、``"1"``……。
        k: RRF 平滑常数，必须为有限正数（默认 60.0）。
        weights: 各路权重（默认全 1.0）。Mapping 按来源名匹配；Sequence
            长度须与 ``ranked_lists`` 路数一致。权重须为有限非负数。

    Returns:
        按 ``score`` 降序排列的 ``RRFFusedItem`` 列表。同分确定性 tie-break：
        先比较 ``best_rank``（跨路最佳名次，越小越前），再按 ``item_id``
        字符串字典序升序——与输入列表遍历顺序无关，跨进程稳定。

    Notes:
        同一路内重复出现同一 ``item_id`` 时只计第一次出现的名次（防止
        单路重复候选刷分）。
    """
    k_val = float(k)
    if not math.isfinite(k_val) or k_val <= 0:
        raise ValueError(f"rrf k 必须为有限正数，收到: {k!r}")

    named_lists: List[Tuple[str, Sequence[Any]]] = []
    if isinstance(ranked_lists, Mapping):
        for name, seq in ranked_lists.items():
            named_lists.append((str(name), seq))
    else:
        for idx, seq in enumerate(ranked_lists):
            named_lists.append((str(idx), seq))

    n_lists = len(named_lists)
    w_list: List[float] = []
    for i, (name, _seq) in enumerate(named_lists):
        raw_w: Any = 1.0
        if weights is not None:
            if isinstance(weights, Mapping):
                raw_w = weights.get(name, 1.0)
            else:
                if len(weights) != n_lists:
                    raise ValueError(
                        f"weights 长度 ({len(weights)}) 须与路数 ({n_lists}) 一致")
                raw_w = weights[i]
        w = float(raw_w)
        if not math.isfinite(w) or w < 0.0:
            raise ValueError(f"RRF 权重必须为有限非负数，收到: {raw_w!r}")
        w_list.append(w)

    scores: Dict[Hashable, float] = {}
    payloads: Dict[Hashable, Any] = {}
    ranks_map: Dict[Hashable, Dict[str, int]] = {}
    contrib_map: Dict[Hashable, Dict[str, float]] = {}
    best_ranks: Dict[Hashable, int] = {}

    for (name, seq), w in zip(named_lists, w_list, strict=False):
        if w == 0.0:
            continue
        seen_in_list = set()
        rank = 0
        for entry in seq:
            if isinstance(entry, tuple) and len(entry) == 2:
                item_id, payload = entry
            else:
                item_id, payload = entry, None
            if item_id in seen_in_list:
                continue
            seen_in_list.add(item_id)
            rank += 1
            contrib = w / (k_val + rank)
            scores[item_id] = scores.get(item_id, 0.0) + contrib
            if item_id not in payloads:
                payloads[item_id] = payload
            ranks_map.setdefault(item_id, {})[name] = rank
            contrib_map.setdefault(item_id, {})[name] = contrib
            prev_best = best_ranks.get(item_id)
            if prev_best is None or rank < prev_best:
                best_ranks[item_id] = rank

    ordered_ids = sorted(
        scores.keys(),
        key=lambda mid: (-scores[mid], best_ranks[mid], str(mid)),
    )
    return [
        RRFFusedItem(
            item_id=mid,
            score=scores[mid],
            payload=payloads.get(mid),
            ranks=ranks_map.get(mid, {}),
            contributions=contrib_map.get(mid, {}),
            best_rank=best_ranks[mid],
        )
        for mid in ordered_ids
    ]
