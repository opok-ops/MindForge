#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v6.9.25 中文语义检索评测（零依赖，确定性，可复跑）。

方法：固定 24 条记忆 + 24 个「换说法」中文查询（查询用词与记忆用词
不同、但在词表同义组内），对比 QueryExpander 中文包开/关下的
hit@3（top3 是否含目标记忆）。跑法：

    python scripts/eval_zh_semantic.py

诚实边界：这是词表覆盖的自建评测集，不是公开学术基准；查询由词表
反推构造，数字衡量的是「词表对换说法召回的增量」，不能外推为通用
中文语义理解能力（那是 embeddings 后端 / 未来向量化路线的事）。
"""
import os
import sys
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MINDFORGE_EMBEDDING_BACKEND", "none")

from mindforge.core.mindforge import MindForge  # noqa: E402
from mindforge.core.types import MemoryConfig  # noqa: E402

# (记忆正文, category)——刻意用「表达 A」书写
MEMORIES = [
    ("上周例会决定三月上线新版本", "work"),
    ("季度绩效面谈安排在周五下午", "work"),
    ("新同事入职第一天需要开通邮箱", "work"),
    ("项目复盘会输出三条改进项", "work"),
    ("客户王总生日是五月初八", "clients"),
    ("甲方的合同盖完章寄回公司", "clients"),
    ("供应商发票月底前寄到财务", "finance"),
    ("差旅报销需要附发票原件", "finance"),
    ("服务器半夜告警，磁盘快满了", "ops"),
    ("生产环境数据库备份每晚两点执行", "ops"),
    ("接口限流阈值调到每秒一千次", "ops"),
    ("把登录密码改成强口令并开二次验证", "security"),
    ("女儿的疫苗第二针约在下周一", "family"),
    ("周末去体检，早上要空腹", "family"),
    ("给妈妈挑选生日礼物，预算五百内", "family"),
    ("十月旅行住宿订在杭州西湖边", "life"),
    ("快递到了放前台代收", "life"),
    ("这个月房租涨了两百", "life"),
    ("健身教练建议每周三次锻炼", "health"),
    ("我对花生过敏，忌口名单里有坚果", "health"),
    ("读书笔记：认知偏差那一章值得摘录", "study"),
    ("英语课程课件已下载到平板", "study"),
    ("喜欢喝手冲咖啡，讨厌速溶", "preference"),
    ("开会时习惯把待办当场记下来", "preference"),
]

# (查询, 目标记忆索引)——查询刻意用「表达 B」（同义组内的另一说法）
QUERIES = [
    ("会议记录谁来整理", 0),
    ("业绩考核面谈定了吗", 1),
    ("新人报到流程是什么", 2),
    ("回顾会结论有几条", 3),
    ("王总的诞辰什么时候", 4),
    ("甲方契约签了吗", 5),
    ("供货商收据到了没", 6),
    ("差旅费用申领要什么材料", 7),
    ("主机半夜报警，磁盘紧张", 8),
    ("生产库备份任务几点跑", 9),
    ("接口流控阈值多少", 10),
    ("登录口令怎么换强一些", 11),
    ("孩子接种第二针约了吗", 12),
    ("周末健康检查要空腹吗", 13),
    ("给妈妈挑什么礼品", 14),
    ("十月出游订房订在哪", 15),
    ("包裹到哪了", 16),
    ("这个月租金涨了多少", 17),
    ("教练建议一周练几次", 18),
    ("坚果能不能吃", 19),
    ("认知偏差章节值得摘抄吗", 20),
    ("网课课件下载了吗", 21),
    ("钟意手冲咖啡吗", 22),
    ("喜欢把待办当场记吗", 23),
]


def _make_mf():
    tmp = tempfile.mkdtemp(prefix="mf_eval_zh_")
    mf = MindForge(config=MemoryConfig(
        db_path=os.path.join(tmp, "m.db"), encrypted=False))
    for content, cat in MEMORIES:
        mf.add(content, category=cat)
    return mf, tmp


def _hit_at_k(mf, query, target_idx, k=3):
    try:
        chunks = mf.search_broad(query, max_results=k).chunks
    except Exception:
        return False
    return any(MEMORIES[target_idx][0] in (c.content or "")
               for c in chunks[:k])


def main():
    mf, tmp = _make_mf()
    try:
        # 关：core 英文词表口径（zh_lexicon=False + 无插件词表）
        import mindforge.core.mindforge as mfmod

        orig = mfmod.MindForge._plugin_expansion_vocab
        mfmod.MindForge._plugin_expansion_vocab = lambda self: (None, None)
        import mindforge.modules.hybrid_search as hs

        base_off = 0
        for q, t in QUERIES:
            exp = hs.QueryExpander(zh_lexicon=False).expand(q)
            rewrites = list(exp.rewrites or []) or [q]
            fused = mf.search_multi(rewrites[:5], per_query=3, max_results=3)
            content = MEMORIES[t][0]
            if any(content in (c.content or "") for c in fused.chunks[:3]):
                base_off += 1
        mfmod.MindForge._plugin_expansion_vocab = orig

        on = sum(1 for q, t in QUERIES if _hit_at_k(mf, q, t, 3))
        total = len(QUERIES)
        print(f"查询数: {total}")
        print(f"hit@3  关闭中文语义包: {base_off}/{total} ({base_off/total:.0%})")
        print(f"hit@3  开启中文语义包: {on}/{total} ({on/total:.0%})")
        print(f"增量: +{on - base_off} 条查询被同义扩展救回")
    finally:
        shutil.rmtree(tmp, True)


if __name__ == "__main__":
    main()
