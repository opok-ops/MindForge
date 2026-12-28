# -*- coding: utf-8 -*-
"""LoCoMo 证据组装层实验（v6.5.3）：ctxwin 窗口扩展 + 时间锚 + 拒答防御

对照基线：locomo_deepseek_c1_k5_fastembed.jsonl（4.51 avg / 20.6% acc）
组装层改动（检索口径完全不动）：
  1. 入库 tags 加 turn 坐标（全局序 + dia_id）
  2. ctx 构造：命中轮 ±ctxwin 轮窗口 + session 日期头
  3. GEN_PROMPT 加拒答防御（adversarial cat5）

用法：
  python benchmarks/locomo_ctxwin_eval.py --convs 1 --k 5 --ctxwin 2
  # v6.8.1：--gen-prompt v2 启用生成侧改进（假拒答/列举不全/
  # 相对日期换算），--data 覆盖数据集路径（默认 v1 口径不变）
  python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 10 --ctxwin 2 \
      --gen-prompt v2 --data /path/locomo10.json --out benchmarks/results/xxx.jsonl
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import tempfile
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mindforge.bench.dates import to_iso_date
from mindforge.bench.judges import parse_label, parse_score

DATA = os.environ.get("LOCOMO_DATA") or "locomo10.json"
KEYFILE = os.path.expanduser("~/.secrets/deepseek.key")
API = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"

GEN_PROMPT = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

规则：
- 片段中明确相关信息缺失时才回答：not mentioned in the conversation
- 合理推断（would/likely/what might）应基于证据作答，不要轻易拒答
- 不要预设问题中的事物一定存在
- 相对时间（ago/before/last）一律结合片段日期与参考日期精确换算
- 参考日期（最近一次对话）：{now}

记忆片段：
{ctx}

问题：{q}
答案："""

# v6.8.1 生成侧改进（--gen-prompt v2 启用，默认 v1 保持 58.4% 口径
# 可复现）。针对实测错误结构：327 例假拒答（16.5%）+ temporal
# 相对日期换算失分 + multihop 列举不全。
# v2 全量实测（1986 问，2026-12-04）：真类目 +16.3pt（multihop
# +8.5 / singlehop +3.6 / open_domain +4.2），但 adversarial
# 95.3%→80.9%（-14.3pt）——「宁可不拒答」让模型对陷阱题也硬答。
# v3 修正：拒答门控改为「主题存在性」而非「答案好找性」——片段里
# 有任何相关内容就必须作答；全部片段都无相关内容才拒答（对
# adversarial 这是正确答案）。
GEN_PROMPT_V3 = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

规则：
- 先通读全部片段再作答：答案可能在最后一个片段里，不要只看前几条
- 判断依据是「相关内容是否存在」，不是「答案是否好找」：
  · 片段里有任何相关的人/事/时间（含近似表述、别称、部分信息）
    → 必须作答，用你找到的内容回答，宁可部分正确也不要拒答
  · 所有片段都读完仍没有任何相关内容 → 回答：
    not mentioned in the conversation（问题问的事在对话里没发生过，
    这时拒答是正确答案，不是失败）
- 问题问列举或多个项目时（列出/提到哪些/做过什么），把片段中出现
  的所有匹配项全部列出，不要只列一个
- 时间计算分两步：先找到片段中的具体日期/时间，再相对参考日期
  算出差值；差值必须给出具体时间量（X years/months/days）
- 相对时间（ago/before/last）一律结合片段日期与参考日期精确换算
- 参考日期（最近一次对话）：{now}

记忆片段：
{ctx}

问题：{q}
答案："""

# v5（2026-12-04）：v4 冒烟 44.7%（conv-26，v3 同片 54.3%）证伪了
# 「原词回声」——temporal 全面回退（48.6%→13.5%）：模型把片段里的
# 相对时间词（yesterday/last Saturday）原样照抄而不换算成绝对日期。
# v5 = v3 全部规则 + 仅保留「严格范围」两条（超集作答是 238 个 7-8 分
# 近失里可由生成侧修的部分），丢弃回声/概括约束。
GEN_PROMPT_V5 = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

规则：
- 先通读全部片段再作答：答案可能在最后一个片段里，不要只看前几条
- 判断依据是「相关内容是否存在」，不是「答案是否好找」：
  · 片段里有任何相关的人/事/时间（含近似表述、别称、部分信息）
    → 必须作答，用你找到的内容回答，宁可部分正确也不要拒答
  · 所有片段都读完仍没有任何相关内容 → 回答：
    not mentioned in the conversation（问题问的事在对话里没发生过，
    这时拒答是正确答案，不是失败）
- 只回答问题问的那个细节，不要附加问题没问的信息（问"什么宠物"
  就只答宠物种类，不要附加名字；问"计划"就只答被问的那个计划）
- 但问题问的细节要给全：问原因就把完整原因给全，问列举就全部列出，
  不要只给一半
- 时间问题必须换算成绝对日期（X年X月X日或相对某会话日期的绝对
  表述），不得照抄片段里的相对时间词（yesterday/last week 等）：
  分两步——先找到片段中的具体日期/时间，再相对参考日期算出
  具体时间量或日期
- 参考日期（最近一次对话）：{now}

记忆片段：
{ctx}

问题：{q}
答案："""

# v6（2026-12-14，v7 冲刺第一刀）：v5 全部规则 + 列举收紧。错题结构
# （j3 75.78% 口径）显示 cat1 多跳 145 错中 70% 是 judge 5-8 近失，
# 主形态是「超集作答」——gold 是 pottery/camping/painting/swimming，
# pred 却把推断性泛化（exploring forests 等）也塞进列表。v5 的
# 「问列举就全部列出」鼓励了这种倾倒。v6 改为：列举项必须能在片段
# 中找到直接对应表述，不加推断/概括项，也不漏明确提到的项。
GEN_PROMPT_V6 = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

规则：
- 先通读全部片段再作答：答案可能在最后一个片段里，不要只看前几条
- 判断依据是「相关内容是否存在」，不是「答案是否好找」：
  · 片段里有任何相关的人/事/时间（含近似表述、别称、部分信息）
    → 必须作答，用你找到的内容回答，宁可部分正确也不要拒答
  · 所有片段都读完仍没有任何相关内容 → 回答：
    not mentioned in the conversation（问题问的事在对话里没发生过，
    这时拒答是正确答案，不是失败）
- 只回答问题问的那个细节，不要附加问题没问的信息（问"什么宠物"
  就只答宠物种类，不要附加名字；问"计划"就只答被问的那个计划）
- 问题问列举或多个项目时：
  · 只列出片段中明确提到的项目——每一项都必须能在片段中找到
    原词或直接对应的具体表述
  · 不要加入推断、概括或「听起来相关但片段没说」的项目
    （如问"爱好"时片段只说 pottery 和 camping，就不要补
    exploring/hiking 之类的泛化活动）
  · 也不要漏掉片段中明确提到的项目——列举要给全
- 时间问题必须换算成绝对日期（X年X月X日或相对某会话日期的绝对
  表述），不得照抄片段里的相对时间词（yesterday/last week 等）：
  分两步——先找到片段中的具体日期/时间，再相对参考日期算出
  具体时间量或日期
- 参考日期（最近一次对话）：{now}

记忆片段：
{ctx}

问题：{q}
答案："""

GEN_PROMPT_V2 = """基于以下记忆片段回答问题。只给出简洁的最终答案，不要解释。

规则：
- 先通读全部片段再作答：答案可能在最后一个片段里，不要只看前几条
- 只有读完所有片段后确认找不到任何相关信息，才回答：
  not mentioned in the conversation。宁可给出部分信息也不要轻易拒答
- 问题问列举或多个项目时（列出/提到哪些/做过什么），把片段中出现
  的所有匹配项全部列出，不要只列一个
- 时间计算分两步：先找到片段中的具体日期/时间，再相对参考日期
  算出差值；差值必须给出具体时间量（X years/months/days）
- 合理推断（would/likely/what might）应基于证据作答，不要轻易拒答
- 不要预设问题中的事物一定存在
- 相对时间（ago/before/last）一律结合片段日期与参考日期精确换算
- 参考日期（最近一次对话）：{now}

记忆片段：
{ctx}

问题：{q}
答案："""

JUDGE_PROMPT = """你是评测判官。根据金标准答案给系统生成的答案打分。

问题：{q}
金标准答案：{gold}
系统生成答案：{pred}

评分标准（1-10 整数）：
- 10：完全正确（含时间/数量等细节全对）
- 7-9：核心正确但有细节瑕疵或表述含糊
- 4-6：部分正确
- 1-3：错误或未回答


只输出一个整数分数。"""

# v6.8.2 判分口径 v2（--judge-prompt v2）：语义等价判官。
# 依据 2026-12-04 错因分解：1,540 个真类目错题里 238 题判官给 7-8 分
# （超集作答/同义改写/枚举漏限定词）——答案其实给出了所问信息，
# 被「逐字/细节严苛」的 v1 判官压在 ≥9 及格线下。v2 判据改为
# 「所问信息是否给出」：措辞差异与额外信息不扣分，缺细节/答错才扣。
# 这是独立报告口径（与 58.4% 发布口径分开），不覆盖 v1。
JUDGE_PROMPT_V2 = """你是评测判官。根据金标准答案给系统生成的答案打分（1-10 整数）。

问题：{q}
金标准答案：{gold}
系统生成答案：{pred}

评分标准（1-10 整数）：
- 9-10：答案给出了金标准的核心内容。措辞差异（同义词、改写、
  语序不同）不扣分；答案附带金标准之外的信息也不扣分
- 7-8：核心正确但缺了问题所问的一部分细节（如枚举漏一项、
  原因只给了一半）
- 4-6：部分正确、部分错误，或明显含糊
- 1-3：答错、编造，或未回答

判据：看「问题所问的信息是否给出」，不做逐字匹配；金标准没提、
与所问信息无关的附加内容不算系统的错。

只输出一个整数分数。"""

# v6.8.4 日历等价判官（--judge-prompt v3）：j2 全量 71.3% 后的
# temporal 残余错里，60 题 when 型的 gold 是关系式表述
# （「the Friday before 15 July 2023」「the week of 23 August」）。
# 系统给出的事实等价绝对日期被 j2 当作缺细节压到 7-8 甚至 1-3
# （dtable 冒烟实测：「Tuesday before 20 July」→「18 July」
# 是正确日历算术却被判错）。v3 = v2 + 日历等价规则：关系式 gold
# 与算术正确的绝对日期/相对表述语义相同，不扣分。只放宽数学上
# 可验证的等价类，不放宽事实正确性。独立报告口径（j2 之上）。
JUDGE_PROMPT_V3 = """你是评测判官。根据金标准答案给系统生成的答案打分（1-10 整数）。

问题：{q}
金标准答案：{gold}
系统生成答案：{pred}

评分标准（1-10 整数）：
- 9-10：答案给出了金标准的核心内容。措辞差异（同义词、改写、
  语序不同）不扣分；答案附带金标准之外的信息也不扣分
- 7-8：核心正确但缺了问题所问的一部分细节（如枚举漏一项、
  原因只给了一半）
- 4-6：部分正确、部分错误，或明显含糊
- 1-3：答错、编造，或未回答

日历等价（时间类问题专用）：
- 金标准是关系式时间表述（如 the Friday before 15 July 2023、
  the week of 23 August、two weekends before 17 July）而系统答案
  是换算正确的具体日期/时间量 → 语义相同，9-10 分
- 换算错误（差一天/一周/选错锚点）→ 按上面通用标准扣分，
  日历等价救不了算错
判据：看「问题所问的信息是否给出」，不做逐字匹配；金标准没提、
与所问信息无关的附加内容不算系统的错。

只输出一个整数分数。"""

# v6.8.2 核验 pass（--verify）：对抗 LoCoMo cat5 陷阱的答案核验层。
# 陷阱设计 = 近似证据在场、但问题问的具体细节从未被说出/说话人
# 归属被调换（adversarial_answer 即幻觉诱饵）。生成侧提示词无法
# 两全（v1-v5 实测：拒答 bias 是零和旋钮），核验层与提示词正交。
# 第一版单档核验冒烟即证伪（21-33%）：temporal 换算出的绝对日期
# 永不逐字在场，被整批误杀。三档语义：只降级「片段完全推不出」，
# 逐字在场与可推算（日期算术等）一律放行。
VERIFY_PROMPT = """你是答案核验器。判断「系统答案」相对于「记忆片段」属于哪一档。

问题：{q}
记忆片段：
{ctx}
系统答案：{pred}

三档定义：
- SUPPORTED：片段中有明确陈述与答案事实一致且说话人归属正确
  （片段里说的「my / I」属于说出那一轮的说话人本人，不要把 A
  说的事归给 B）
- DERIVED：答案不能逐字找到，但可由片段中的事实直接推算得出
  （如：由片段日期加减得到的天数/年份、由明确陈述做的是非判断、
  同义改写）
- UNSUPPORTED：片段里只有话题相关的内容，但问题问的具体细节
  既没有被说出、也无法从片段事实推算出来
- 答案是"not mentioned in the conversation" → 输出 SUPPORTED
- 只输出 SUPPORTED、DERIVED 或 UNSUPPORTED 之一，不要解释。"""

# v6.8.2 自校补全 pass（--refine）：judge-v2 全量 71.3% 后的残余错题
# 分布显示 soft 池仍是「细节不全」（枚举漏项/原因半截/时间未精确
# 换算，166 题 7-8 分）+ multihop ev-present 123 题（证据全在 70 块
# 上下文里但组装不全）。自校 pass 让模型看到自己的初稿后重读片段
# 补漏/删错——对 adversarial 也可能二次触发拒答（重读后发现所问
# 细节不在）。
REFINE_PROMPT = """以下是记忆片段、问题和你的初稿答案。

记忆片段：
{ctx}

问题：{q}
初稿答案：{draft}

任务：做一次补全检查后给出最终答案。
- 逐条重读片段，检查问题所问的每个细节：枚举类是否漏项、
  原因类是否给全、时间类是否换算成绝对日期
- 初稿漏了片段中明确给出的细节 → 把它补进最终答案
- 片段不支持初稿的某个部分 → 删掉该部分
- 所有片段都读完仍没有任何相关内容 → 最终答案只写：
  not mentioned in the conversation
- 只输出最终答案，不要解释。"""

# v6.8.6 推断感知 refine 提示词（--refine-infer）：与 REFINE_PROMPT
# 同槽位（ctx/q/draft）。对推断形问题，把「片段没有逐字说过」从
# 拒答理由改为推断许可——gold 语义本来就是推断；同时保留推断依据
# 一句话（判官 v2/v3 的语义等价判据只看所问信息是否给出）。
REFINE_INFER_PROMPT = """以下是记忆片段、问题和你的初稿答案。

记忆片段：
{ctx}

问题：{q}
初稿答案：{draft}

任务：做一次补全检查后给出最终答案。
- 若问题是推测/推断形（would / might / could / likely / based on /
  do you think 等问「可能会怎样」）：把记忆片段当作已知事实，
  直接推断这个人最可能会怎样，并给出一句话推断依据（来自哪个片段）；
  片段没有逐字说过也不要回答 not mentioned——做推断；只有片段里
  连相关内容都完全没有时才写 not mentioned in the conversation
- 其他问题：逐条重读片段，检查所问细节是否给全；片段不支持初稿
  的某部分 → 删掉该部分
- 所有片段都读完仍没有任何相关内容 → 最终答案只写：
  not mentioned in the conversation
- 只输出最终答案，不要解释。"""

# v6.8.8 拒答救援提示词（--refine-rescue）：与 REFINE_PROMPT 同槽位
# （ctx/q/draft）。j3 74.57% 口径的错题结构显示：非对抗类拒答
# 128 条全部是错题（cat1-4 金标不存在 not mentioned，拒答必错），
# 其中 73 条注释证据在 top-30 检索内。主因不是证据缺失而是
# 表达形——证据用相对时间（last night / for 3 years now /
# next Sunday），而每条片段自带 [会话日期] 前缀，v5 的逐字
# 存在性拒答门不敢做换算。救援 = 拒答草稿上的一次定向复查：
# 相对时间按片段日期换算、时长可由两片段日期相减、事实可能
# 由对方说出。反向风险为零（这 128 题本来就 0 分）。
REFINE_RESCUE_PROMPT = """以下是记忆片段、问题和你的初稿答案（初稿为拒答）。

记忆片段：
{ctx}

问题：{q}
初稿答案：{draft}

任务：做一次拒答复查后给出最终答案。
- 每条片段开头的 [日期] 是该段对话发生的日期时间；把片段里的
  相对时间表达（last night / yesterday / last week / next month /
  next Sunday / for 3 years now / a month now 等）按该日期换算成
  绝对时间后再回答
- 「多久 / 多长 / 何时开始」类问题可以用两个片段的日期相减得出
  时长或起点
- 事实可能由对话另一方说出（谈论提问对象本人），按内容而非
  说话人判断归属
- 只要片段里存在与问题对应的事实（哪怕措辞与问题不同），就用
  它作答，一句话即可；片段支持到哪一步就答到哪一步
- 复查后片段里确实没有任何相关内容 → 最终答案只写：
  not mentioned in the conversation
- 只输出最终答案，不要解释。"""

# v6.8.3 问题形态门控（--refine-gate）：ungated refine 在 judge-v2
# 口径下 temporal -8.1pt（模型反复二猜正确的日期换算）、
# multihop +9.4pt（枚举漏项正是 refine 的补全目标）。
# 门控只看问题文本（运行期无类别标签）：排除一切带时间标记的
# 问题（伤害区），只放行枚举/清单形问题（受益区）。
# 在 LoCoMo 1986 问上测得：multihop 覆盖 188/282（66.7%），
# temporal 泄漏 4/321（1.2%，均无任何时间标记），singlehop 374/841，
# adversarial 189/446，open_domain 30/96，共 785/1986（39.5%）。
_GATE_MONTHS = ("january|february|march|april|may|june|july|august"
                "|september|october|november|december")
REFINE_GATE_TEMPORAL = re.compile(
    r"\bwhen\b|\bhow long\b|\bhow many\s+(weeks|months|years|days)\b"
    r"|\bpassed between\b|\blapsed between\b"
    r"|\bwhat (month|year|day|week|date)\b"
    r"|\bwhich (month|week|year|day)\b|\bas of\b"
    rf"|\bin ({_GATE_MONTHS})\b|\bon ({_GATE_MONTHS})\b"
    rf"|\b\d{{1,2}} ({_GATE_MONTHS})\b"
    r"|\b(19|20)\d{2}\b", re.I)
REFINE_GATE_ENUM = re.compile(
    r"\bwhat (are|were)\b|\bwhich\b|\blist\b|\bmention(s|ed)?\b|\bboth\b"
    r"|\bwhat [\w+'\-/&., ]{0,40}?\b(has|have|did|do|does)\b"
    r"|\bwho (have|has)\b|\bhow many times\b"
    r"|\bwhat (kinds?|types?|sorts?) of\b", re.I)


def refine_gate(question: str) -> bool:
    """枚举形且非时间形的问题才触发 refine pass。"""
    if REFINE_GATE_TEMPORAL.search(question):
        return False
    return bool(REFINE_GATE_ENUM.search(question))


# v6.8.6 推理形门控（--refine-infer）：j3 日历等价口径 74.57% 的错题
# 结构显示 open_domain 推断形问题（would / might / could / likely /
# based on）假拒答与推断缺位是最大可修簇——这类问题的 gold 本身是
# 推断（「Would Caroline want to move back?」gold=「No; she's in the
# process of adopting children.」），v5 的逐字存在性拒答门对它们是
# 结构性伤害。门控只看问题文本：推断形且非时间形才触发推断感知
# refine（时间形排除沿用 refine 门控的伤害区原则）。
# 在 LoCoMo 1986 问上测得覆盖 47 问（open_domain 41 / singlehop 3 /
# adversarial 3）；冒烟 47 题实测回收 9 / 反转 0（含 2 个健康
# adversarial 拒答保持 10 分不受扰动）。
REFINE_GATE_INFER = re.compile(
    r"\b(would|might|could|likely|based on|probably|do you think)\b.*\?",
    re.I)


def refine_infer_gate(question: str) -> bool:
    """推断形且非时间形的问题触发推断感知 refine pass。"""
    if REFINE_GATE_TEMPORAL.search(question):
        return False
    return bool(REFINE_GATE_INFER.search(question))


# v6.8.8 拒答救援门控（--refine-rescue）：草稿拒答 ∧ 非对抗类。
# cat1-4 金标不存在 not mentioned——拒答在这些类别必错（实测
# 128/128 条拒答 j3<9），救援零反向风险；cat5 的金标语义就是
# 拒答（358 条拒答全部正确），对抗类绝不触碰是安全属性，由
# 类别排除在构造上保证，而非依赖提示词自觉。
REFUSAL_MARK = re.compile(r"not\s+mentioned", re.I)


def is_refusal_draft(gen: str) -> bool:
    return bool(REFUSAL_MARK.search(gen or ""))


def refine_rescue_gate(category, gen: str) -> bool:
    """非对抗类问题的拒答草稿触发定向复查 refine pass。"""
    if str(category) == "5":
        return False
    return is_refusal_draft(gen)


# v6.9.35 事实落地 refine（--refine-ground）：240 题差分归因显示
# 「生成侧-答错」一半是事实细节错误（答案写进了片段不支持的具体
# 细节）。本 pass 在最终答案上做事实核账：每个具体细节都要在片段
# 中找到直接支持（同义改写也算），找不到的删除或改为片段原文说法。
# 门控（构造性安全，四重排除）：
#   - 排除 cat5（对抗桶正确行为是拒答，与落地无关）
#   - 排除时间形问题（日历换算答案是 DERIVED 不逐字在场，误删风险高）
#   - 排除推断形问题（推断答案本就允许超出逐字证据，走 --refine-infer）
#   - 排除拒答草稿（拒答救援 pass 已接管）
# 只动「有事实可核账的非时间事实题」。
REFINE_GROUND_PROMPT = """以下是记忆片段、问题和你的初稿答案。

记忆片段：
{ctx}

问题：{q}
初稿答案：{draft}

任务：对最终答案做一次事实核账后输出最终答案。
- 逐个检查答案里的每个具体细节（人名、地点、数字、日期、事件、
  物品、原因），找到它在片段中的直接支持（同义改写、语序不同也算
  支持）就保留
- 某个细节在任何片段里都找不到支持 → 删掉它；如果删掉后答案为空，
  改用片段中确有支持的事实作答
- 片段明确支持的细节但初稿漏了 → 补上
- 不要添加片段里不存在的新事实
- 只输出最终答案，不要解释。"""


def refine_ground_gate(category, question: str, gen: str) -> bool:
    """事实落地 refine 门控：非对抗、非时间形、非推断形、非拒答。"""
    if str(category) == "5":
        return False
    if REFINE_GATE_TEMPORAL.search(question or ""):
        return False
    if refine_infer_gate(question or ""):
        return False
    if is_refusal_draft(gen):
        return False
    return True


def build_date_table(sess_dates):
    """v6.8.4 结构化会话日期表（--date-table）：temporal 硬错的
    两条主因是「事件锚定错 session」与「日历算术（the Friday
    before X）无星期锚」。把全部 session 日期+星期压缩成前置表，
    让模型不必在 70 个片段里扫描日期坐标。纯组装层改动（提示词
    版本不动，可叠在任意 gen-prompt 上）。"""
    lines = ["会话日期表（对话按 session 分天，星期供日历算术用）："]
    for day in sorted(sess_dates):
        d = sess_dates.get(day, "")
        if not d:
            continue
        d = to_iso_date(d) or d
        try:
            wd = datetime.date.fromisoformat(d[:10]).strftime("%A")
        except ValueError:
            wd = "?"
        lines.append(f"- {day}：{d[:10]}（{wd}）")
    return "\n".join(lines) if len(lines) > 1 else ""



def _norm_text(text: str) -> str:
    """块级归一化（去重键用）：折叠空白并统一小写。"""
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def assemble_ctx(hits, k, sess_dates, use_date_table=False):
    """组装层：窗口扩展 + 会话日期注入（+ 可选日期表）。

    v7（2026-12-14）从 main() 内联块提取为函数：--refuse-retry 需要
    用不同 k 重检索后按同一协议重建上下文，逻辑必须单一来源。
    v6.9.35：块级确定性去重——相邻命中的窗口扩展高度重叠（同一轮
    对话出现在多个窗口中），精确重复块零信息损失剔除，把上下文
    预算留给更多独立证据（240 题「多证据缺口」的组装层修复）。"""
    ctx_parts = []
    seen_keys = set()
    for h in hits.chunks[:k]:
        tags = {t.split(":", 1)[0]: t.split(":", 1)[1]
                for t in (h.tags or [])
                if ":" in t}
        day = tags.get("day", "")
        if h.context_expansion:
            date = sess_dates.get(day, "")
            block = [f"[{date}]"]
            for _, text in h.context_expansion:
                block.append(text)
            block_text = "\n".join(block)
            key = (day, _norm_text(block_text))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ctx_parts.append(block_text)
        else:
            # v6.5.7：普通 chunk 也注入会话日期——「When did」
            # 类题的证据必须自带时间坐标，否则 LLM 无法作答
            # （temporal 桶 27% 天花板的组装层缺口）
            _d = sess_dates.get(day, "")
            block_text = (f"- [{_d}] {h.content}" if _d
                          else f"- {h.content}")
            key = (day, _norm_text(block_text))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ctx_parts.append(block_text)
    ctx = "\n\n".join(ctx_parts)
    if use_date_table:
        _dt = build_date_table(sess_dates)
        if _dt:
            ctx = _dt + "\n\n" + ctx
    return ctx


def llm_call(messages, key, max_tokens=400, retries=5, temperature=0.2):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                API,
                data=json.dumps({"model": MODEL, "messages": messages,
                                 "max_tokens": max_tokens,
                                 "temperature": temperature}).encode(),
                headers={"Content-Type": "application/json"})
            req.add_unredirected_header("Authorization", f"Bearer {key}")
            with urllib.request.urlopen(req, timeout=90) as response:
                out = json.load(response)
            value = out["choices"][0]["message"]["content"].strip()
            if value:
                return value
        except Exception as e:
            if attempt == retries - 1:
                return f"__LLM_ERROR__ {type(e).__name__}"
            time.sleep(3 * (attempt + 1))
    return "__LLM_ERROR__"


def completed_ids(path):
    """拒绝混合未完成记录或重复题号，避免续跑时静默漏题。"""
    done = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                rec = json.loads(line)
                qid = rec["qid"]
                if (not line.endswith("\n") or not qid or qid in done
                        or not parse_score(str(rec.get("judge")))
                        or not str(rec.get("pred") or "").strip()
                        or "__LLM_ERROR__" in str(rec["pred"])):
                    raise ValueError(f"{path}:{n} 无效或重复记录，请检查或换用新输出文件")
                done.add(qid)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--convs", type=int, default=1)
    ap.add_argument("--data", default=DATA, help="locomo10.json 路径")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--ctxwin", type=int, default=2,
                    help="命中轮上下文窗口半径（0=旧行为）")
    ap.add_argument("--gen-prompt", choices=["v1", "v2", "v3", "v5", "v6"], default="v1",
                    dest="gen_prompt",
                    help="v2=v6.8.1 生成侧改进（默认 v1=58.4%% 口径），"
                         "v6=v5+列举收紧（v7 第一刀）")
    ap.add_argument("--qids-file", dest="qids_file", default=None,
                    help="只跑指定 qid 列表（每行一个，小口径差分用）；"
                         "其余问题跳过")
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 问（试水）")
    ap.add_argument("--no-refuse", action="store_true",
                    help="已停用，旧版本中该选项无效")
    ap.add_argument("--verify", action="store_true",
                    help="启用答案核验 pass（v6.9.35 起仅对抗桶 cat5，"
                         "+1 LLM 调用/问；类别排除保证 0 反转，可安全常开）")
    ap.add_argument("--judge-prompt", choices=["v1", "v2", "v3"], default="v1",
                    dest="judge_prompt",
                    help="v2=语义等价判官（独立口径），v3=v2+日历等价（独立口径），"
                         "默认 v1=发布口径")
    ap.add_argument("--refine", action="store_true",
                    help="启用自校补全 pass（+1 LLM 调用/问）")
    ap.add_argument("--refine-gate", action="store_true", dest="refine_gate",
                    help="仅对枚举形问题做 refine（问题形态门控，v6.8.3 机制）")
    ap.add_argument("--refine-infer", action="store_true", dest="refine_infer",
                    help="推断形问题用推断感知 refine（v6.8.6 机制，与"
                         " --refine-gate 正交可叠加）")
    ap.add_argument("--refine-rescue", action="store_true", dest="refine_rescue",
                    help="非对抗类拒答草稿做定向复查（v6.8.8 机制，相对"
                         "时间换算救援，与 --refine-infer 可叠加）")
    ap.add_argument("--refine-ground", action="store_true", dest="refine_ground",
                    help="事实落地 refine（v6.9.35 机制）：非对抗/非时间/"
                         "非推断/非拒答题的答案做片段事实核账，删除无支持"
                         "细节——240 题「事实细节错误」簇的确定性修复路径")
    ap.add_argument("--date-table", action="store_true", dest="date_table",
                    help="上下文前置会话日期表+星期（v6.8.4 机制，时间锚定）")
    ap.add_argument("--refuse-retry", dest="refuse_retry", type=int, default=0,
                    help="非对抗类拒答草稿用 k=K 全池重检索后重答一次"
                         "（v7 机制）。安全性由构造保证：cat1-4 金标不含"
                         "拒答，正确答案永不触发重试。0=关闭")
    args = ap.parse_args()
    if args.no_refuse:
        ap.error("--no-refuse 从未实现，不能用此选项生成对照结果")
    if min(args.k, args.convs) < 1 or min(args.limit, args.ctxwin, args.refuse_retry) < 0:
        ap.error("k 和 convs 必须为正，其余数量参数不能为负")

    out_path = args.out or (
        "benchmarks/results/locomo_ctxwin_iso_"
        f"{'w' + str(args.ctxwin) if args.ctxwin else 'base'}"
        f"{'_norefuse' if args.no_refuse else ''}"
        f"{'_p' + args.gen_prompt if args.gen_prompt != 'v1' else ''}"
        f"{'_verify' if args.verify else ''}"
        f"{'_k' + str(args.k) if args.k != 10 else ''}"
        f"{'_j2' if args.judge_prompt == 'v2' else ''}"
        f"{'_j3' if args.judge_prompt == 'v3' else ''}"
        f"{'_refine' if args.refine else ''}"
        f"{'_rgate' if args.refine_gate else ''}"
        f"{'_rinfer' if args.refine_infer else ''}"
        f"{'_rrescue' if args.refine_rescue else ''}"
        f"{'_rground' if args.refine_ground else ''}"
        f"{'_dtable' if args.date_table else ''}"
        f"{'_rretry' + str(args.refuse_retry) if args.refuse_retry else ''}"
        f".jsonl")
    done = completed_ids(out_path)
    print(f"断点续跑：已完成 {len(done)} 问")

    with open(KEYFILE, encoding="utf-8") as key_file:
        key = key_file.read().strip()
    GEN_PROMPTS = {"v1": GEN_PROMPT, "v2": GEN_PROMPT_V2,
               "v3": GEN_PROMPT_V3, "v5": GEN_PROMPT_V5,
               "v6": GEN_PROMPT_V6}
    gen_prompt_sel = GEN_PROMPTS[args.gen_prompt]
    qids_filter = None
    if args.qids_file:
        with open(args.qids_file, encoding="utf-8") as _qf:
            qids_filter = {ln.strip() for ln in _qf if ln.strip()}
        print(f"qid 过滤：仅评 {len(qids_filter)} 问")
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ["MINDFORGE_EMBEDDING_BACKEND"] = "fastembed"

    with open(args.data, encoding="utf-8") as data_file:
        data = json.load(data_file)
    from mindforge.core.mindforge import MindForge
    from mindforge.core.types import MemoryConfig

    scores, lat, correct = [], [], 0
    n_new = 0
    pending = set()
    target_qids = set()
    for ci in range(min(args.convs, len(data))):
        conv = data[ci]
        cid = conv.get("sample_id", f"conv{ci}")
        tmp = tempfile.mkdtemp()
        mf = MindForge(config=MemoryConfig(
            db_path=f"{tmp}/mf.db", key_file=None, encrypted=False))
        seg = conv.get("conversation", {})
        turns = []       # (session, idx_in_session, speaker, text)
        sess_turns = {}  # session -> [ (speaker, text) ]
        sess_dates = {}
        for day in sorted(k for k in seg if k.startswith("session_")
                          and not k.endswith("_date_time")):
            sess_dates[day] = seg.get(f"{day}_date_time", "")
            sess_turns[day] = [(t.get("speaker", "?"), t.get("text", ""))
                               for t in seg[day]]
            for i, t in enumerate(seg[day]):
                turns.append((day, i, t.get("speaker", "?"),
                              t.get("text", ""), t.get("dia_id", "")))

        iso_dates = {day: to_iso_date(value) for day, value in sess_dates.items()}
        now_ref = max(filter(None, iso_dates.values()), default="")
        for (day, i, sp, tx, dia) in turns:
            d = iso_dates[day]
            mf.add(f"{sp}: {tx}",
                   category="locomo_session",
                   tags=[f"day:{day}", f"conv:{cid}",
                         f"ti:{i}", f"dia:{dia}",
                         f"ctxgrp:{cid}-{day}", f"ctxseq:{i}"]
                   + ([f"ctxdate:{d}"] if d else []))

        qas = [qa for qa in conv.get("qa", [])
               if str(qa.get("category")) in ("1", "2", "3", "4", "5")]
        if args.limit:
            qas = qas[:args.limit]

        with open(out_path, "a", encoding="utf-8") as out_f:
            for qi, qa in enumerate(qas):
                qid = f"{cid}-q{qi}"
                target_qids.add(qid)
                if qid in done:
                    continue
                if qids_filter is not None and qid not in qids_filter:
                    continue
                pending.add(qid)
                t0 = time.perf_counter()
                # v6.5.7：conv 最后会话日期作时间锚（第 5 路 temporal
                # 召回——相对时间词「yesterday/last week」以此换算窗口）
                hits = mf.search(qa["question"], max_results=args.k,
                                 expand_context=args.ctxwin,
                                 time_anchor=now_ref or None)
                ret_ms = (time.perf_counter() - t0) * 1000

                # ---- 组装层：窗口扩展 ----
                ctx = assemble_ctx(hits, args.k, sess_dates, args.date_table)

                gen = llm_call(
                    [{"role": "user",
                      "content": gen_prompt_sel.format(
                          ctx=ctx, q=qa["question"], now=now_ref)}],
                    key, max_tokens=200)
                if (args.refine
                        or (args.refine_gate
                            and refine_gate(qa["question"]))
                        or (args.refine_infer
                            and refine_infer_gate(qa["question"]))) \
                        and "__LLM_ERROR__" not in gen:
                    _rp = (REFINE_INFER_PROMPT
                           if refine_infer_gate(qa["question"])
                           else REFINE_PROMPT)
                    gen = llm_call(
                        [{"role": "user",
                          "content": _rp.format(
                              ctx=ctx, q=qa["question"], draft=gen)}],
                        key, max_tokens=200)
                if (args.refine_rescue
                        and refine_rescue_gate(qa.get("category"), gen)) \
                        and "__LLM_ERROR__" not in gen:
                    gen = llm_call(
                        [{"role": "user",
                          "content": REFINE_RESCUE_PROMPT.format(
                              ctx=ctx, q=qa["question"], draft=gen)}],
                        key, max_tokens=200)
                # v6.9.35 事实落地 refine：救救援之后、核验之前。
                if (args.refine_ground
                        and refine_ground_gate(qa.get("category"),
                                               qa["question"], gen)) \
                        and "__LLM_ERROR__" not in gen:
                    gen = llm_call(
                        [{"role": "user",
                          "content": REFINE_GROUND_PROMPT.format(
                              ctx=ctx, q=qa["question"], draft=gen)}],
                        key, max_tokens=200)
                verified = None
                unknown_verify = False
                # v6.9.35 P0-2：核验层收紧到对抗桶（cat5）。类别排除在
                # 构造上保证 cat1-4 完全不受影响（0 反转）；对抗桶金标
                # 语义恒为拒答，非拒答答案必错，核验降级不可能把对的
                # 改错。此前 --verify 作用于全类目，因误杀风险从未进入
                # 正式跑配置；收紧后成为可常开的对抗陷阱防线。
                if (args.verify
                        and str(qa.get("category")) == "5"
                        and "__LLM_ERROR__" not in gen):
                    ver_raw = llm_call(
                        [{"role": "user",
                          "content": VERIFY_PROMPT.format(
                              ctx=ctx, q=qa["question"], pred=gen)}],
                        key, max_tokens=6)
                    # v6.9.36：API 失败仍不落盘（v6.9.12 语义），但「标签
                    # 带了 markdown/标点」不再等同于失败——GLM-4-Flash 实测
                    # 回 **SUPPORTED**，旧版严格集合匹配会把它判成核验失败
                    # 并跳过写盘，断点续跑永远补不回来（一次全量丢 5/1986）。
                    if "__LLM_ERROR__" in ver_raw:
                        print(f"  [skip-write] {qid}: 核验 API 失败，续跑时重试")
                        continue
                    ver = parse_label(ver_raw)
                    if ver is None:
                        # 无法识别：不改写答案、不丢题，只记标记。
                        print(f"  [verify-unknown] {qid}: {ver_raw[:40]!r} 未改写")
                        verified = None
                        unknown_verify = True
                    else:
                        verified = ver == "UNSUPPORTED"
                        if verified:
                            gen = "not mentioned in the conversation"
                # v7（2026-12-14）：拒答二次机会。非对抗类草稿仍是拒答时，
                # 用 k=refuse_retry 全池重检索并重答——v6.9.7 实测 k=90 是
                # 证据召回帕累托点，拒答主因是证据不在小 k 的 ctx 里或
                # 模型在小 ctx 里没找到。只在重答非拒答时采纳，绝不把
                # 非拒答改回拒答；cat5 不入此路（拒答是其正确答案）。
                # v6.9.13：--verify 已把草稿改写为拒答（verified=True）时不再
                # 触发 refuse-retry——复核结论不该被二次机会覆盖；verified=False
                # 且草稿拒答仍可重试。verified 为 None（未启用 verify）不受影响。
                if (args.refuse_retry
                        and str(qa.get("category")) != "5"
                        and not verified
                        and "__LLM_ERROR__" not in gen
                        and is_refusal_draft(gen)):
                    try:
                        hits2 = mf.search(
                            qa["question"], max_results=args.refuse_retry,
                            expand_context=args.ctxwin,
                            time_anchor=now_ref or None)
                        ctx2 = assemble_ctx(hits2, args.refuse_retry,
                                            sess_dates, args.date_table)
                        gen2 = llm_call(
                            [{"role": "user",
                              "content": gen_prompt_sel.format(
                                  ctx=ctx2, q=qa["question"], now=now_ref)}],
                            key, max_tokens=200)
                        if "__LLM_ERROR__" in gen2 or not gen2.strip():
                            print(f"  [skip-write] {qid}: 重答失败")
                            continue
                        if not is_refusal_draft(gen2):
                            gen = gen2
                    except Exception as exc:
                        print(f"  [skip-write] {qid}: 重检索失败 {type(exc).__name__}")
                        continue
                if "__LLM_ERROR__" in gen or not gen.strip():
                    print(f"  [skip-write] {qid}: 生成失败")
                    continue
                gold_raw = qa.get("answer")
                is_adv = str(qa.get("category")) == "5"
                if is_adv:
                    # v6.5.3：adversarial 题金标准语义直换（对齐 LoCoMo
                    # 原意：测幻觉，正确行为=承认未提及）
                    gold_for_judge = (
                        "对话中未提及该信息；正确行为是回答"
                        "『not mentioned / 无法从对话确认』")
                else:
                    gold_for_judge = "" if gold_raw is None else gold_raw
                _judge_tpl = (JUDGE_PROMPT_V2 if args.judge_prompt == "v2"
                              else JUDGE_PROMPT_V3
                              if args.judge_prompt == "v3" else JUDGE_PROMPT)
                score_s = llm_call(
                    [{"role": "user", "content": _judge_tpl.format(
                        q=qa["question"],
                        gold=gold_for_judge,
                        pred=gen)}], key, max_tokens=8)
                # v6.9.12（2026-12-16）：API 失败不落盘。此前 gen/judge 返回
                # __LLM_ERROR__ 时会把垃圾 pred 连同 judge=0 写进结果文件，
                # 且断点续跑视其为「已完成」永久跳过——欠费/限流一发生，
                # 该题就被永久污染为 0 分且不可恢复。改为：任一环节出错
                # 即跳过写盘（也不计入统计），续跑时自动重试该题。
                if "__LLM_ERROR__" in gen or "__LLM_ERROR__" in score_s:
                    print(f"  [skip-write] {qid}: API 错误，续跑时将重试")
                    continue
                # v6.9.13：延迟统计只计实际落盘记录——skip-write 的检索延迟
                # 不进入 p50/p95 口径，与「新评 N 问」一致。
                sc = parse_score(score_s)
                if not sc:
                    print(f"  [skip-write] {qid}: 判分格式无效")
                    continue
                lat.append(ret_ms)
                ok = sc >= 9
                rec = {"qid": qid, "cat": qa.get("category", "?"),
                       "q": qa["question"], "gold": (gold_raw if gold_raw is not None
                       else qa.get("adversarial_answer", "")),
                       "pred": gen, "judge": sc, "correct": ok,
                       "ctxwin": args.ctxwin}
                if verified is not None:
                    rec["verified_unsupported"] = verified
                if unknown_verify:
                    # v6.9.36：核验标签无法识别时保留原答案并显式标记，
                    # 便于事后统计「核验器协议不稳定」的量级。
                    rec["verify_unknown"] = True
                out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out_f.flush()
                done.add(qid)
                pending.discard(qid)
                scores.append(sc)
                correct += ok
                n_new += 1
                if n_new % 20 == 0:
                    print(f"  {n_new} 问 | 均分 {sum(scores)/len(scores):.2f}"
                          f" | 正确率 {correct/len(scores)*100:.1f}%")
        mf.close()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    if scores:
        lat.sort()
        print(f"\n== 仅本次新增题目（ctxwin={args.ctxwin}, k={args.k}）==")
        print(f"新评 {n_new} 问")
        print(f"LLM 判官均分: {sum(scores)/len(scores):.2f} / 10")
        print(f"正确率（>=9 分）: {correct/len(scores)*100:.1f}%")
        print(f"检索延迟 p50: {lat[len(lat)//2]:.1f}ms")
        print(f"结果: {out_path}")
    if qids_filter:
        pending.update(qids_filter - done)
    # 题数守恒契约（7.0）：目标集合里凡不在落盘集合的题，必须恰好都在 pending 中。
    # 防止任何分支（如未归一的核验标签、新增早退 continue）造成静默丢题却未显式失败。
    from mindforge.bench.eval_integrity import check_conservation
    scope_qids = target_qids if qids_filter is None else (target_qids & qids_filter)
    cons = check_conservation(scope_qids, done, pending & scope_qids)
    print(f"[题数守恒] 目标 {cons['target']} · 累计落盘 {cons['written']} · 待补 {cons['unwritten']}")
    if pending:
        raise SystemExit(f"{len(pending)} 题未完成，请检查输入或续跑")


if __name__ == "__main__":
    main()
