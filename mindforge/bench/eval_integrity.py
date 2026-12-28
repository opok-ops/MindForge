"""评测题数守恒不变量（7.0 评估完整性契约）。

背景：v6.9.36 记录过核验器标签格式导致 5 题静默丢写、断点续跑反复补不回来的
事故。仅靠最终汇总打印不够，收尾处必须有一条可独立单测的集合级不变量：
``scope - written == pending``。任何「不在 written 里也落不出 pending」的
静默丢失都会使两侧集合不相等而抛 ValueError。
"""
from typing import Dict, Iterable, Set


def check_conservation(
    target_qids: Iterable[str],
    written_qids: Iterable[str],
    pending_qids: Iterable[str],
) -> Dict[str, int]:
    """校验目标集合的未落盘部分与 pending 集合严格相等。

    参数:
        target_qids: 本次评测目标范围内的全部题号（独立由数据侧收集）。
        written_qids: 已累计写盘的题号（含断点续跑前文件内已完成部分）。
        pending_qids: 处理过但未写盘（仍待续跑重试）的题号集合。

    返回:
        {"target": 目标题数, "written": 落盘题数, "unwritten": 未写盘题数}

    异常:
        ValueError: 集合关系不成立，说明存在静默丢题或 pending 计数漂移。
    """
    target: Set[str] = set(target_qids)
    written: Set[str] = set(written_qids)
    pending: Set[str] = set(pending_qids)
    unwritten = target - written
    if unwritten != pending:
        missing = sorted(unwritten - pending)[:5]
        extra = sorted(pending - unwritten)[:5]
        raise ValueError(
            f"评测题数不守恒：未落盘 {len(unwritten)} 题但 pending 为 "
            f"{len(pending)} 题（静默丢失示例 {missing}，多余 pending {extra}）"
        )
    return {
        "target": len(target),
        "written": len(target & written),
        "unwritten": len(unwritten),
    }
