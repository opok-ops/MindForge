# Benchmarks & Comparisons — the honest edition

本页只放**可复现的实测数字**，并把每个数字的口径写清楚。不能同口径对比的地方，直说，不硬比。

English summary at the bottom. 所有命令都在仓库内，欢迎复现后公开打脸。

---

## 1. 可复现案例：合同编号精确找回（零依赖模式）

场景：销售/法务 Agent 按唯一合同编号找回客户记录——编号是低频唯一 token，词法检索的主场。

```bash
python examples/contract_lookup_demo.py --json
```

实测（2026-12-02，Linux x86_64 云主机，Python 3.12.11，零依赖模式 TF-IDF + FTS5 + Fuzzy，固定种子 20261202）：

| 指标 | 结果 |
|---|---|
| 记录数 | 300 条客户记录，每条含唯一合同编号（HT-2026-0001 … HT-2026-0300） |
| 查询数 | 50 次随机编号查询 |
| **top-1 命中** | **50/50** |
| **top-10 命中** | **50/50** |
| 写入总耗时 | 0.52 s（300 条） |
| 查询延迟 | p50 2.52 ms / p95 2.76 ms |

换措辞的语义查询（"喜欢什么代码风格"→"prefers concise, type-hinted Python"）不在此案例保证范围内——零依赖模式没有语义路，见第 5 节诚实边界。

## 2. LoCoMo 全量评测（LLM 判官，1986 问 / 10 会话）

口径：LoCoMo 全量 1,986 问；三段式管道 Backend（检索）→ Answerer（生成）→ Judge（1–10 分，**≥9 记正确**）；会话隔离记忆库；生成器接口层不接触金标准答案；adversarial 类金标语义为"正确拒答"（v6.5.2 起，拒绝把陷阱当标准答案的口径）。

| 报告 | 总正确率 | 说明 |
|---|---|---|
| 裸上下文基线 | 24.2% | 同口径 context_window backend |
| 首次全量报告（2026-11-13） | 51.5% | 双判官交叉验证：DeepSeek 51.5% / Kimi K3.1 52.72%（Δ1.2pt） |
| **v6.5.12 检索修复后复验（发布口径）** | **58.4%（+5.6pt）** | temporal 40.2% · single-hop 66.4% · multi-hop 12.1% · open-domain 13.5% · adversarial 95.3% |
| **v6.8.2 生成侧 + k=30 复验（2026-12-04）** | **64.6%（+6.2pt）** | v5 提示词 + k=30 检索：multi-hop 30.5% · temporal 59.2% · single-hop 74.3% · open-domain 24.0% · adversarial 80.5%（详见 §2.6-2.7） |
| **v6.8.4 日历等价判官复验（2026-12-05）** | **73.6%（+9.0pt）** | 同一 v5@k30 preds、判官升级 v3（日历等价）：multi-hop 46.1% · temporal 72.3% · single-hop 85.0% · open-domain 34.4% · adversarial 78.9%（详见 §2.9） |
| **v6.8.5 门控 refine 全量终数（2026-12-06）** | **74.6%（+10.0pt）** | rgate preds + j3 日历等价判官：multi-hop 49.3% · temporal 71.3% · single-hop 86.0% · open-domain 32.3% · adversarial 80.5%（详见 §2.9） |
| **v6.8.6 推断感知 refine（2026-12-06）** | **75.0%（+10.6pt）** | rgate preds + 47 问差分重生成 + j3：open-domain 41.7% · multi-hop 49.3% · temporal 71.3% · single-hop 86.0% · adversarial 80.5%（详见 §2.10） |
| **v6.8.8 拒答救援（2026-12-07，差分协议最优基线）** | **75.8%（75.83%，1,506/1,986，差分最优）** | rgate+rinfer preds + 冻结其余 preds 仅对 128 道非对抗拒答门控重生成 + j3：open-domain 43.8% · multi-hop 49.6% · temporal 74.1% · single-hop 86.4% · adversarial 80.5%（详见 §2.11；排除 cat5 对抗拒答桶） |
| **最新同管道全量独立复跑（j3）** | **75.78%（1,505/1,986）** | 同管道独立全量重采样复跑：对转错 40 / 错转对 39（79 翻转中 6 道预测文本完全相同，含判分波动）；详表见文末「v6.9.14 历史判分复盘」。连续全量重采样复测另见 74.52%（1,480/1,986）。**75.78% 才是当前最新全量判分**，不要把 75.83% 差分最优或 77.14%（101 道拒答池救回 27 道的回收率外推估算，非全量判分）当作最新全量成绩 |

复现（自备 LoCoMo 数据与 LLM API key）：

```bash
MindForge-bench run --dataset locomo --data locomo10.json \
    --judge llm --answerer llm --judge-api-key sk-xxx --expand-context 2
# 装配层（v6.9.0；弱桶检索预算 2×，上限 60）：
MindForge-bench run --backend mindforge-assembly --dataset locomo \
    --data locomo10.json --k 30 --expand-context 2 --json report.json
# 导出官方 LoCoMo-Refined 提交格式：
MindForge-bench export report.json --format locomo-refined \
    --questions questions.jsonl --out predictions.jsonl
# 零成本冒烟（无需 key）：
MindForge-bench run
MindForge-bench run --backend context_window
MindForge-bench report out1.json out2.json --out cmp.md
```

注（v6.8.1）：官方 harness 此前缺坐标 tags 与时间锚、复现 58.4% 必失真，已对齐全量口径；`--expand-context 2` 为全量同款参数。数据文件不随包分发（`snap-research/locomo` 自备）；历史逐轮结果自 v6.9.21 起不随主干入库（见下方「结果文件存放」），按历史 tag 从 git 历史检出复核。

**结果文件存放（v6.9.21 起）**：为控制克隆体积与供应链噪音（外部质量评估 L-3，`benchmarks/results/` 曾约 15 MB），评测原始结果（逐题 JSONL / coverage.json / PDF 报告）不再随主干入库：

- **历史证据不丢**：v6.9.20 及之前的全部结果文件保留在 git 历史中，复核任一历史判分按对应 tag 检出即可（如 `git checkout v6.9.20 -- benchmarks/results/locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer_rrescue.jsonl`）；
- **新结果**：以 GitHub Release 资产或 PR/讨论附件提交，不进主干；
- **本页引用口径不变**：正文引用的判分数字均对应上述历史结果文件，可按 tag 复算。

**类别勘误（v6.8.1）**：上表 per-category 数字源自 v6.5.12 全量跑分，其类别标签经证据跨 session 与问句形态双重核对确认为 1↔2 写反——真实归位为 **multi-hop 12.1%（34/282）· temporal 40.2%（129/321）**（其余三类不变）。总分不受影响，仅类别归位。

## 2.5 判官分 75% 可达性：确定性证据召回分析（v6.8.1）

判官分的天花板由「金标证据是否进入上下文」决定——证据不在场的题必然拒答或编造。`benchmarks/locomo_evidence_recall.py` 把这个上限变成无 LLM 可复算的确定性指标（与 58.4% 管道的入库 tags 与 ctx 组装逐行同源；全量 1977 问有证据，ctxwin=2，结果文件见下方「结果文件存放」）：

| 类别 | k=5 | k=8 | k=10 | k=15 | k=20 | k=25 | k=30 | 判官实分 | 缺口主因 |
|---|---|---|---|---|---|---|---|---|---|
| multi-hop (282) | 12% | 20% | 24% | 33% | 40% | 43% | 49% | 12.1% | 召回不足：金标证据横跨 ≥2 session，多证据枚举不全 |
| temporal (321) | 72% | 77% | 79% | 83% | 86% | 89% | 91% | 40.2% | **生成侧**：证据在库但相对日期换算失分 39pt |
| open-domain (96) | 30% | 34% | 36% | 45% | 48% | 53% | 56% | 13.5% | 召回与生成都缺 |
| single-hop (841) | 87% | 91% | 93% | 94% | 95% | 95% | 96% | 66.3% | **生成侧**：证据在库但答错 27pt（假拒答为主） |
| adversarial (446) | 90% | 93% | 95% | 96% | 97% | 97% | 98% | 95.3% | 已近满（拒答即正确，不受召回门控） |

（全证据命中列；ctxwin=3 再抬 2-6pt：k=20/30 时 multi-hop 42%/52%、open-domain 53%/61%，代价是上下文再翻倍。ctxwin=2 的 k=20/30 全量上限 78.7%→83.6%→**85.7%**（k=30）。）

**结论：75% 理论可达——检索硬上限随 k 从 71.9%（k=5）、78.7%（k=10）升至 83.6%（k=20）。** 到 75% 需要吃掉约 16.6pt 缺口的大头，而大头在生成侧而非检索侧（k≥10 后召回不再是第一约束；k 增大同时拉长上下文，生成长度噪声会吃掉部分上限收益，实际最优 k 需带 key 实测）：

1. single-hop 生成侧 27pt（×42.3% 权重 = 11.3pt 总分）：v6.5.12 全量里 327 例假拒答（16.5%）——证据在上下文里但答「not mentioned」；生成侧提示词迭代见下方 2.6 实测。
2. temporal 生成侧 39pt（×16.2% = 6.3pt 总分）：相对日期换算（"两年前"相对哪个 session）。
3. multi-hop 召回 24% 上限（×14.2% = 1.7pt 余量）：需要跨 session 多证据枚举，是唯一需要检索侧新机制的类别。

### 2.6 生成侧提示词实测（2026-12-04，DeepSeek deepseek-chat，全量 1,986 问，k=10 ctxwin=2）

五个提示词版本的同管道对照（判官分 ≥9/10，拒答率 r 括注）：

| 版本 | 总分 | multi-hop | temporal | open-domain | single-hop | adversarial | 要点 |
|---|---|---|---|---|---|---|---|
| v1（k=5 基线口径） | **58.36%** | 12.1% | 40.2% | 13.5% | 66.3% | **95.3%**(95%r) | 激进拒答 bias |
| v2 | 57.85% | 20.6% | 38.9% | 17.7% | 69.9% | 80.9%(81%r) | "宁可部分正确不要拒答"→真类目 +16.3pt 但陷阱题崩盘 |
| v3 | 58.36% | 18.1% | 38.9% | 17.7% | 70.0% | 84.5%(85%r) | 拒答门改"主题存在性"→部分恢复 |
| **v5（终选）** | **60.52%** | 19.1% | **52.6%** | 20.8% | 70.7% | 81.6%(82%r) | +绝对日期强制换算（temporal +12.5pt）+严格范围（不附加未问信息） |

（v4 = v3+原词回声，conv-26 冒烟 44.7% vs v3 同片 54.3%，证伪后未进全量：模型把 yesterday/last Saturday 原样照抄而不换算成绝对日期。）

四轮实测的结构性结论：

1. **纯提示词调优已到平台**：v1/v2/v3 三版净分都在 58%±0.5，得分只在类目间搬运（v2 的真类目 +16.3pt 被 adversarial -14.3pt 精确抵消）。v5 是第一个净增益（+2.17pt），全部来自 temporal 绝对日期换算与范围约束，不是拒答再平衡。
2. **adversarial 协议性张力**：LoCoMo cat5 的陷阱设计就是"近似证据在场但细节从未被说出/归属被调换"（adversarial_answer 即幻觉诱饵），任何"证据相关就作答"的门都必然漏进一部分陷阱。v1 的 95.3% 靠全量激进拒答，代价是真类目的假拒答。要两全需要一个与提示词无关的**答案核验 pass**（核对说话人归属与逐字在场性），属系统机制，留待下一轮。
3. **近失池是下一大金矿**：1,540 个真类目错题里 238 题判官给 7-8 分（超集作答/改写含糊/枚举漏限定词）——生成侧可修但 v4 证明不能靠"原词回声"，需要范围约束与绝对日期并举（v5 已含）。
4. **k=10 生成侧天花板**：以"任一金标证据进入上下文"计，真类目可达 86.9%（single-hop 93.3%）；v5 实分 single-hop 70.7%，缺口 196 题里 123 题是近失、73 题真错（长上下文提取失败）。

### 2.7 第二轮：k 网格与两个被证伪的机制（2026-12-04）

**k 网格（v5 提示词，ctxwin=2，全量 1,986 问）**：

| 配置 | 总分 | multi-hop | temporal | single-hop | adversarial |
|---|---|---|---|---|---|
| v5 @ k=10 | 60.52% | 19.1% | 52.6% | 70.7% | 81.6% |
| **v5 @ k=20** | **62.99%** | **27.7%** | **58.6%** | **72.9%** | 79.1% |

k=20 全证据召回上限（multi-hop 40% / temporal 86%）大部分转化为判官分：multi-hop +8.6pt、temporal +6.0pt、single-hop +2.2pt。代价是 adversarial 继续被长上下文侵蚀（81.6→79.1%）：上下文越长，"相关内容"越多，陷阱题的拒答门越漏。

**两个被确定性/冒烟证伪的机制（省下全量成本）**：

1. **上下文选择多样性（groupdiv/hybrid）**：把 `locomo_evidence_recall.py` 加上 --strategy 做了无 LLM 全量对比——groupdiv（纯组均衡）把 single-hop 全证据命中从 93% 打到 84%（轮转饿死主 session）；hybrid（60%rank+40%广度）与同 k 纯 topk 打平（multi-hop 26% vs 24%，single-hop 反降）。**同 k 下多样性选择无净收益，multi-hop 的增益只能靠加大 k**。
2. **答案核验 pass（--verify）**：两版设计都被冒烟证伪——单档核验 conv-26 跑到 21-33%（temporal 换算出的绝对日期永不逐字在场，整批误杀）；三档核验（SUPPORTED/DERIVED/UNSUPPORTED，只降级第三档）仍然 30%。根因是结构性的：陷阱题的近似证据在片段层"看起来支持"，真类目的推算型答案在片段层"看起来不支持"——核验器面对的两种分布无法在片段层面分离。**adversarial 的张力只能靠判分口径解决（如官方双判官），不属系统侧**。

**k=30 收尾（全量判官分，证据文件 `locomo_ctxwin_w2_pv5_k30.jsonl`，见下方「结果文件存放」）**：

| 配置 | 总分 | multi-hop | temporal | open-domain | single-hop | adversarial |
|---|---|---|---|---|---|---|
| v1 @ k=5（基线口径） | 58.36% | 12.1% | 40.2% | 13.5% | 66.3% | 95.3% |
| v5 @ k=10 | 60.52% | 19.1% | 52.6% | 20.8% | 70.7% | 81.6% |
| v5 @ k=20 | 62.99% | 27.7% | 58.6% | 19.8% | 72.9% | 79.1% |
| **v5 @ k=30（终选）** | **64.60%** | **30.5%** | **59.2%** | **24.0%** | **74.3%** | 80.5% |

k=30 全证据上限（multi-hop 49% / temporal 91% / single-hop 96%）与判官实分的转化率：multi-hop 0.62 / temporal 0.65 / single-hop 0.77 / open-domain 0.43。**检索侧任务完成（真类目证据在场 91-98%），剩余缺口全部在生成与判分侧**：

1. **近失池**（判官 7-8 分的超集作答/改写含糊/枚举漏限定词）仍是最大单一金矿，约 +10-12pt 潜力——需要判分口径（语义等价判官）或生成侧更强的范围控制，前者是"换尺子"、后者 v4 已证伪一种实现。
2. **adversarial 张力**（-14.8pt 相对 v1 口径，约 -3.3pt 总分）：两版核验 pass 均被证伪，系统侧无解；官方双判官口径下此项会自然回收。
3. **k=30 的 token 成本**：每问上下文 ~70 块（约 15-20k tokens），检索 p50 仅 56.8ms，成本瓶颈在生成侧 API。

75% 的现实路径（按本轮证据排序）：换语义等价判官/双判官口径（+10-12pt，含 adversarial 回收）> temporal 日期算术结构化（+3-5pt）> open-domain 生成侧（+1.5pt）。纯系统侧（检索+提示词）本轮已推到 64.6%。

复现：

```bash
python benchmarks/locomo_evidence_recall.py --data locomo10.json --k 5 8 10 15 20 --ctxwin 2
python benchmarks/locomo_evidence_recall.py --data locomo10.json --k 25 30 --ctxwin 2 --strategy topk
# v5 提示词全量复现（DeepSeek key 自备）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 20 --ctxwin 2 \
    --gen-prompt v5 --data locomo10.json
```

### 2.8 判分口径升级实测：语义等价判官（2026-12-05）

近失池分析（§2.6 结论 3）指向判分口径本身：238 题 7-8 分的答案在
「所问信息是否给出」意义上是正确的，被逐字/细节严苛的 v1 判官压在
及格线下。`locomo_ctxwin_eval.py --judge-prompt v2` 提供语义等价判官
（判据改为「问题所问的信息是否给出」：措辞差异与额外信息不扣分，
缺所问细节/答错才扣），与发布口径分开报告、互不覆盖：

| 口径 | 总分 | multi-hop | temporal | open-domain | single-hop | adversarial |
|---|---|---|---|---|---|---|
| 发布口径（v1 判官，v1@k5） | 58.36% | 12.1% | 40.2% | 13.5% | 66.3% | 95.3% |
| 生成侧升级（v1 判官，v5@k30） | 64.60% | 30.5% | 59.2% | 24.0% | 74.3% | 80.5% |
| **+ 语义等价判官（v5@k30，judge-v2）** | **71.30%** | 42.9% | 67.3% | 28.1% | 83.2% | 78.9% |

判官升级的增益全部来自近失池转化（single-hop +8.9pt、multi-hop
+12.4pt、temporal +8.1pt），adversarial 仅 -1.6pt（金标语义换算层
不变，陷阱防线未动）。

**--refine 自校补全 pass：证伪**。judge-v2 71.3% 后残余错题 166 题
7-8 分（细节不全）+ 310 题硬错。自校 pass（模型见初稿后重读片段
补漏）conv-26 冒烟净 -0.5pt：multi-hop +9.4 但 temporal -8.1——二次
检查把算对的日期改错。按类目门控（仅枚举/多部件问句启用 refine）
是 v6.8.3 候选，需先冒烟。

**75% 缺口（71.30% → 75%，约 74 题）**：multihop ev-present 残余
123 题（证据全在但跨 70 块组装不全）> adversarial 口径张力（94 题，
系统侧已证无解）> temporal 日期算术硬错 51 题。纯检索+提示词+判官
口径已推到 71.3%；剩余需要类目门控的 refine、temporal 结构化日期
算术等生成侧工程。

复现：

```bash
# 语义等价判官口径（独立报告，不覆盖发布口径）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v2 --data locomo10.json
```

### 2.9 第三轮：门控 refine、日期表证伪与日历等价判官（2026-12-05 → 12-06）

**temporal 硬错分解（v6.8.4 起点）**。j2 全量 71.30% 的 temporal 105 题
错题与证据召回 k=30 对照：79 题金标证据全在上下文。其中 duration 类
（how long / how many months / passed between）11 题、when 型 60 题、
其他 8 题。when 型 60 题再分：27 题 gold 本身是模糊关系式表述
（the week before 6 July / since 2016 / few years ago）、33 题 gold 为
绝对日期——后者内含 14 假拒答（证据在场仍拒）与 19 锚点/算术错。
结构化日期表（会话日期表）的收益上界只有 11+19=30 题（+1.5pt），
且需先过下面的证伪关。

**门控 refine（v6.8.3）**。ungated refine 的伤害区（temporal -8.1）与
受益区（multi-hop +9.4）都真实存在，唯一可行组合是按问题形态放行：
`--refine-gate` 用两个正则（时间形排除 + 枚举形放行）在 1,986 问上
实测覆盖 785 问（39.5%），multi-hop 覆盖 66.7%、temporal 泄漏 4 题
（1.2%，均无时间标记，无法在不看类别标签的前提下修复）。conv-26
冒烟（v5@k30 + j2）：

| 口径（conv-26，n=199） | 总分 | multi-hop | temporal | open-dom | single-hop | adversarial |
|---|---|---|---|---|---|---|
| v5@k30 + j2（基线） | 71.4% | 43.8% | 73.0% | 23.1% | 84.3% | 83.0% |
| **+ 门控 refine** | **72.4%** | 53.1% | 73.0% | 7.7% | 85.7% | 83.0% |
| （对照）ungated refine | 70.9% | 53.1% | 64.9% | 23.1% | 82.9% | 83.0% |

门控完整保留 multi-hop 收益（+9.4）、temporal 伤害归零、adversarial
分毫未动；open-domain -15.4（n=13）经逐题核对为判官采样噪声（2 题
翻转均未触发门控）。全量 1,986 问终数（v6.8.5 收口）：71.30% →
**71.60%**（+0.30，j2 口径）；j3 重判同一 preds → **74.57%**，
门控 refine 真实效应 **+1.0pt**（74.57% vs 73.57%），与冒烟完全一致。

**`--date-table` 结构化日期表：证伪**。前置全部 session 日期 + 星期锚
（组装层，可叠任意提示词）——conv-26 冒烟 **-2.0pt**（temporal
-8.1）：日期表把答案形态推向精确绝对日期，而 27 题 when 型 gold 是
模糊关系式表述，j2 判官不认等价日期。直接实证：「the Tuesday before
20 July 2023」答「18 July」是正确日历算术却被判错；收益上界 11 题
duration（+0.55pt）不值得赌负向漂移。结论：temporal 残余主缺口在
判分口径，不在生成侧。flag 保留默认关闭。

**日历等价判官（v6.8.4）**。`--judge-prompt v3` = v2 判据 + 日历等价
规则：关系式 gold 与换算正确的绝对日期/时间量语义相同（9-10 分），
换算错误照常扣分。同一 v5@k30 全量 preds 离线重判 1,986 问
（只换判官，生成零改动）：

| 口径（同一 preds） | 总分 | multi-hop | temporal | open-dom | single-hop | adversarial |
|---|---|---|---|---|---|---|
| judge-v2（§2.8） | 71.30% | 42.9% | 67.3% | 28.1% | 83.2% | 78.9% |
| judge-v3（日历等价） | 73.57% | 46.1% | 72.3% | 34.4% | 85.0% | 78.9% |
| **+ rgate 门控 refine（j3）** | **74.57%** | 49.3% | 71.3% | 32.3% | 86.0% | 80.5% |

+2.26pt，46 题回收、**0 题反转**（单侧收益，非判官噪声），adversarial
一分未动（0 反转——金标语义换算层与陷阱防线不受判据放宽影响）。

**rgate preds 重判（v6.8.5 终数）**：门控 refine 全量 preds（j2 判
71.60%）换 j3 重判 → **74.57%**：60 题回收 / 1 题反转（single-hop），
adversarial 80.5% 一分未动。同 preds 对照 73.57% → 74.57%，
**+1.00pt 即门控 refine 的真实全量效应**，与 conv-26 冒烟 +1.0 完全
一致。

**75% 缺口更新（74.57% → 75%，仅 9 题 / 0.43pt）**：multi-hop
ev-present 残余（跨 70 块组装不全）> open-domain 能力边界 >
adversarial 口径张力（94 题，系统侧已证无解）> temporal 算术错
残余。判分口径阶梯（58.4 → 64.6 → 71.3 → 71.6 → 73.6 → 74.6，
同一生成管道）到此为止；最后一档需要 multi-hop 组装或
open-domain 能力侧的真实机制。

复现：

```bash
# 日历等价判官口径（独立报告，v2 之上只加日历等价规则）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v3 --data locomo10.json
# 门控 refine（v6.8.3 机制，与 judge 口径正交）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v2 --refine-gate --data locomo10.json
# v6.8.5 终数口径（rgate + j3，74.57%）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v3 --refine-gate --data locomo10.json
```

### 2.10 第四轮：推断感知 refine，75% 达成（2026-12-06）

**74.57% 错题结构**。j3 口径 505 错题的证据召回对照：证据全在上下文
的错题里，最大可修簇是 open_domain 推断形问题——`would / might /
could / likely / based on` 问「这个人可能会怎样」，gold 本身是推断
（「Would Caroline want to move back to her home country soon?」的
gold=「No; she's in the process of adopting children.」）。v5 的逐字
存在性拒答门对它们是结构性伤害：open_domain 假拒答 45 题（证据在场
21 题），j3 口径下这类问题只对 7/43。而推断形问句在 multihop /
temporal 上零分布、adversarial 仅 3 题——外科手术级杠杆。

**`--refine-infer` 推断感知 refine（v6.8.6）**。门控只看问题文本
（`REFINE_GATE_INFER` 推断形 + `REFINE_GATE_TEMPORAL` 时间形排除，
无类别标签），全量 1,986 问测得覆盖 **47 问**（open_domain 41 /
singlehop 3 / adversarial 3）。触发的 47 问分派专用
`REFINE_INFER_PROMPT`：把「片段没有逐字说过」从拒答理由改为推断
许可——把片段当已知事实直接推断并给一句话依据（判官语义等价判据
只看所问信息是否给出）；时间形排除沿用 refine 门控的伤害区原则
（refine 二猜日期换算是实测 -8.1 的伤害区）。冒烟 47 题（推断门 +
j3 重判）：**回收 9 / 反转 0**，两个健康 adversarial 拒答 10→10
未受扰动。

**全量差分实测（75% 达成）**。在 rgate 全量 preds 基础上，仅对推断
门覆盖的 47 问用 shipped 实现离线重生成（其余 1,939 问 preds 原样
不动，隔离机制效应、消除采样噪声混杂），j2/j3 双层重判该 47 问：

| 口径（同一 1,939 preds + 47 问差分重生成） | 总分 | multi-hop | temporal | open-dom | single-hop | adversarial |
|---|---|---|---|---|---|---|
| rgate 终数（§2.9） | 74.57% | 49.3% | 71.3% | 32.3% | 86.0% | 80.5% |
| **+ rinfer 推断感知 refine** | **75.03%** | 49.3% | 71.3% | 41.7% | 86.0% | 80.5% |

- **j3：74.57% → 75.03%（1,490/1,986，9 回收 / 0 反转）——75% 达成**，
  恰好补齐 0.43pt（9 题）缺口；open-domain 32.3% → **41.7%**。
- j2：71.60% → **72.21%**（1,434/1,986，12 回收 / 0 反转）。
- adversarial 359/446 一分未动（0 反转——推断门在 adversarial 仅
  覆盖 3 问，陷阱防线完整）。
- 逐题差分证据 `rinfer_delta_47q.jsonl`（见下方「结果文件存放」）；
  双层全量产物 `locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer.jsonl` /
  `locomo_ctxwin_w2_pv5_k30_j3_rgate_rinfer.jsonl`。

**判分口径阶梯（同一生成管道，2026-12 全量）**：58.4%（发布口径）
→ 64.6% → 71.3% → 71.6% → 73.6% → 74.6% → **75.0%**。
剩余缺口（249 错题）：multi-hop ev-present 组装（50 题）>
open-domain 非推断形残余（56 题）> adversarial 口径张力（87 题，
系统侧已证无解）> temporal 算术错残余。

**连续全量复测（独立采样 replicate）**。完整管道一次连续重跑
（`--refine-gate --refine-infer`，1,986 问全新采样 + j3 全量重判）：
j3 **74.52%**（1,480/1,986）、j2 72.46%。open-domain **41.7%
（40/96）与差分口径逐题一致**——机制效应完整复现；-0.5pt 来自其余
1,939 问重采样的边界题抖动（multihop -9 / adversarial -5 /
temporal +2 / single-hop +2，跨 run 采样方差如实记录）。差分口径
75.03%（机制隔离）与复测 74.52%（连续实现）并存报告。

复现：

```bash
# 推断感知 refine（与 --refine-gate 正交可叠加；完整管道）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v3 --refine-gate --refine-infer \
    --data locomo10.json
```

### 2.11 第五轮：拒答救援，75.83%（2026-12-07）

**75.03% 错题结构**。非对抗类（cat1-4）的拒答全部是错题：j3 口径
128/128 条拒答 <9——cat1-4 金标不存在 not mentioned，拒答在这些
类别必错，反向风险在构造上为零（救援失败也不掉分）。其中 73 条
注释证据在 top-30 检索内（temporal 31 / cat134 42）。逐类拒答数：
temporal 48、open_domain 28、singlehop 35、multihop 17；对照
adversarial 的 358 条拒答全部 j3≥9（金标语义就是拒答）。

**病根是表达形，不是证据缺失**。证据在场仍拒答的题，片段几乎都用
相对时间陈述事实：「My mom and I made some dinner together
**last night**!」（片段日期 [4 May 2023] → 问 May 3 的晚餐 =
her mother）、「I've had them **for 3 years now**」（[2022] →
2019 年领养）、「See you tomorrow at McGee's Pub!」（[27 Aug] →
8 月 27 日）。每条片段自带 `[会话日期]` 前缀，时间坐标在上下文里，
v5 的逐字存在性拒答门宁可拒答也不敢换算——「May 3」不是片段的
逐字内容，但「last night + 片段日期」就是。

**`--refine-rescue` 拒答救援（v6.8.8）**。门控 = 草稿拒答 ∧
非对抗类：adversarial 金标语义就是拒答（358 条拒答全部 j3≥9），
由类别排除**在构造上**绝不触碰——安全属性不依赖提示词自觉，与
v6.8.6「问题文本门控」的取舍不同：拒答救援的打击面由草稿状态
定义，问题文本无法区分对抗陷阱与假拒答，类别排除是唯一构造级
防线。救援提示词（槽位与 `REFINE_PROMPT` 一致）：相对时间按片段
日期换算、两片段日期相减得时长、对方说出的事实按内容归属；
与 `--refine-infer` 正交可叠加。

**全量差分实测**。在 rgate+rinfer 全量 preds（1,490 基线）之上，
仅对 128 条门控拒答用 shipped 实现离线重生成（其余 1,858 问
preds 原样不动），j2/j3 双层重判该 128 问：

| 口径（同一 1,858 preds + 128 问差分重生成） | 总分 | multi-hop | temporal | open-dom | single-hop | adversarial |
|---|---|---|---|---|---|---|
| rgate+rinfer 终数（§2.10） | 75.03% | 49.3% | 71.3% | 41.7% | 86.0% | 80.5% |
| **+ rrescue 拒答救援** | **75.83%** | 49.6% | 74.1% | 43.8% | 86.4% | 80.5% |

- **j3：75.03% → 75.83%（1,506/1,986，16 回收 / 0 反转）**。
- j2：72.21% → **73.01%**（1,450/1,986，16 回收 / 0 反转）。
- adversarial 359/446 位级不变（门控构造性零触碰，陷阱防线完整）。
- 逐题差分证据
  `locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer_rrescue_delta128.jsonl`（见下方「结果文件存放」）；
  双层全量产物
  `locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer_rrescue.jsonl` /
  `locomo_ctxwin_w2_pv5_k30_j3_rgate_rinfer_rrescue.jsonl`。

**提示词迭代如实记录**。两步法变体（第一步找事实句、第二步算时间，
附 few-shot 换算示例）同协议重跑 128 问：j3 +10 vs 单步 +16——
更结构化的指令反而更保守，被整体否决。只发一个提示词、只做全量
差分，不按题挑结果。

**判分口径阶梯（同一生成管道，2026-12 全量）**：58.4%（发布口径）
→ 64.6% → 71.3% → 71.6% → 73.6% → 74.6% → 75.0% → **75.8%**。
剩余错题（480）：multi-hop 组装（142，其中跨 70 块 ev-present
约 50）> single-hop 证据在场答错（114，抽取/打包层）>
adversarial 口径张力（87，系统侧已证无解）> temporal 残余
（83，其中证据在场仍拒答 53——检索窗口或更深的时间推理）>
open-domain 非推断形（54）。

复现：

```bash
# 拒答救援（与 --refine-gate / --refine-infer 正交可叠加；完整管道）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 30 --ctxwin 2 \
    --gen-prompt v5 --judge-prompt v3 --refine-gate --refine-infer \
    --refine-rescue --data locomo10.json
```

### 2.12 第六轮：装配层（v6.9.0，确定性证据召回，无 LLM）

v6.9.0 不在 harness 里重写检索，而是把产品侧能力按问题类别接进
评测管线：multi-hop → `search_chain`（零 LLM 实体拆解）、temporal
→ 新增 `search_temporal`（bi-temporal `_fact_current` + 时间锚
迭代）、open_domain → `search_broad`、single-hop / adversarial
→ 普通 `search`。弱桶预算默认 2×（上限 60）；底座候选原序全量
保留，装配结果只填补剩余预算——0 回退是构造性的（初版全局按
相关度重排实测会把时序证据挤出 top-K，1.0→0.0，已废弃）。

同时修复了一个自 v6.5 起就存在的评测根因：LoCoMo 会话日期形如
`"1:56 pm on 8 May, 2023"`，旧 harness 用 `[:10]` 截断成
`"1:56 pm on"`——`time_anchor` 与 `ctxdate:` 都不是合法 ISO，
`_parse_query_window` / `_normalize_temporal` 在 LoCoMo 评测中
实质全程空转。`mindforge/bench/dates.py` 现严格解析
ISO / `8 May, 2023` / `May 8, 2023`；runner 锚点取组内最晚合法
日期，backend 的 `ctxdate:` 统一 ISO。

**口径**：v6.8.8 三个错题池中 276 条有金标证据的题；与评测管线
同源的入库 tags + ctxwin=2；证据文本同时接受原始相对时间表述与
日期归一化后的表述（否则度量的是措辞而不是证据）。「全证据」=
该题全部金标证据都进入 answerer 上下文。

| 桶（错题池） | n | k=30 底座 | 装配层（2× 预算） | k=60 纯底座（参照） |
|---|---|---|---|---|
| multi-hop | 142 | 34.5% | **55.6%** | 62.7% |
| temporal | 82 | 74.4% | **84.1%** | 85.4% |
| open-domain | 52 | 50.0% | **67.3%** | 65.4% |
| 合计 | 276 | 49.3% | **66.3%** | 69.9% |

- 对 k=30 底座 **47 题新增全证据命中 / 0 题回退**；任证据命中率
  90.1%/82.9%/69.2% → 96.5%/91.5%/84.6%。
- **这是证据召回，不是判分分数**。本轮环境没有 LLM API key，
  判分未重跑；本轮（v6.9.0）当时可引用的判分是 §2.11 的 75.83%
  （v6.8.8 差分协议最优基线）。**截至 v6.9.14 同管道全量独立复跑的最新全量判分为 75.78%**
  （1,505/1,986，见文末「v6.9.14 历史判分复盘」）。不把 66.3% 与判分分数混写，也不宣称 79–81%。
- **诚实边界**：纯 k=60 底座在多跳上仍高于装配层（62.7% vs
  55.6%），合计高 3.6pt。装配层的价值是用按桶路由换回大部分
  加大 k 的收益，并在 open-domain 超过 k=60（67.3% vs 65.4%）；
  它不是「免费超过加大 k」。若把组装质量本身做上去，还需要
  多跳聚合层的进一步工作。

复现（需要 locomo10.json；装配后端按类别路由，无需改数据）：

```bash
MindForge-bench run --backend mindforge-assembly --dataset locomo \
    --data locomo10.json --k 30 --expand-context 2 --json assembly.json
# 官方 LoCoMo-Refined 提交（1,382 问子集）：
MindForge-bench export assembly.json --format locomo-refined \
    --questions questions.jsonl --out predictions.jsonl
```

## 3. 和 mem0 怎么比：口径不同，不硬比

mem0 官方公布的 LoCoMo 成绩为 **92.5**（2026-04 发布的 token-efficient 算法，平均 6,956 tokens/查询；见其官方评测页与博客）。这个数字**不能**和上表的 58.4% 直接比大小，因为口径至少差在三处：

1. **题量与切分**：mem0 开源评测框架的 LOCOMO 为 10 段对话约 300 问；MindForge 报告是全量 1,986 问。
2. **系统边界**：mem0 数字来自其完整产品管线（LLM 抽取 + 其生成/回答栈，托管平台含私有优化）；MindForge 的 58.4% 是"检索 backend + 独立 answerer + 独立 judge"的解耦口径，检索层不碰生成。
3. **adversarial 判法**：MindForge 把 cat5 金标语义改为"正确拒答"；不同框架对陷阱题的判分口径不一。

来源：
- <https://docs.mem0.ai/core-concepts/memory-evaluation>
- <https://mem0.ai/blog/state-of-ai-agent-memory-2026>
- <https://github.com/mem0ai/memory-benchmarks>

**正确的比法**：`mindforge.bench` 的 `BaseBackend` 协议（add/search）对任何系统开放——把 mem0 OSS、LangChain Memory、Zep 或你自己的实现接进来，同一数据、同一 answerer、同一 judge 跑一遍。我们欢迎任何人提交同口径对比结果（含 MindForge 输掉的），以 Release 资产或 PR/讨论附件提交（结果文件自 v6.9.21 起不随主干入库）。在同口径结果出来之前，本页不写"谁更强"。

## 4. 规模与检索质量（自包含测量口径）

- 10 万条（约千万字）：add ~546/s，search p50 稀有词 6.8ms / 真实混合 3.0ms / 病态全库词 0.4ms，库体积 98MB（v6.4.9 干净环境全管线实测）。
  - **延迟测量条件**：这里的 `p50 3.0ms` 是**常驻进程内、TF-IDF/FTS 等索引已充分水合（warm/hydrated）后的稳态查询延迟**，不包含首次冷启动建索引/水合耗时。冷启动后的前几次查询会明显更慢，生产容量规划应按冷启动与稳态分开测算。
  - **内存放大口径**：98MB 是磁盘 SQLite 库体积；TF-IDF 零依赖降级模式在 10 万条规模下进程内存占用约 **~700MB**（约为库文件大小的 **7 倍**）。索引 LRU 文档上限由 `MINDFORGE_INDEX_MAX_DOCS=100000` 控制。
- 固定种子质量基准（2k 条）：needle Recall@1 = 1.0，MRR = 1.0，干扰查询零误召回（`benchmarks/quality_bench.py`）。
- LongMemEval：接口已备，**未跑**（需外部 LLM API key）。不报没跑过的数字。

## 5. 诚实边界（短板清单）

- **零依赖模式只有三路检索**（TF-IDF + FTS5 + Fuzzy）：换措辞的语义查询可能召回不到。装 `.[embedding]` 才有向量路，六路融合才完整。README 的"六路混合检索"不是零依赖模式的默认能力。
- **单机定位**：无横向扩展路径；>10^5 条 / TF-IDF 降级模式 ~700MB 进程内存需另行评估。
- **LoCoMo 弱项如实挂着**：判分口径 multi-hop 49.6%、open-domain 43.8%（§2.11）；装配层（v6.9.0）把同桶确定性证据召回从 34.5%/50.0% 提到 55.6%/67.3%，但判分未重跑，且纯 k=60 底座在多跳仍更高（62.7%）——组装质量本身仍是已命名的改进目标，不是已解决项；证据召回分析（第 2.5 节、第 2.12 节）给出各弱项的确定性上界与主因归位。
- **加密边界**：正文静态加密；向量派生索引默认不加密（可选开关 `MINDFORGE_ENCRYPT_DERIVED` **只加密向量 v2 `MFv2` blob**，详见 [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)，注意相对路径不写 `docs/` 前缀以免在本目录下拼成不存在的 `docs/docs/`）；知识图谱、时间戳、审计 `details` 等派生元数据在加密库中仍为明文。v6.9.27 起加密库的 `memory_evolutions.from_preview/to_preview/reason` 与 `memory_notes.content` **默认以 `MFENC1:` 前缀密文存储**（独立于上述向量开关，读取透明解密、兼容历史明文）。加密库无 FTS5 全文索引、第 5 路 temporal 混排跳过；v6.9.28 起加密库有 DEK 派生 HMAC 盲索引辅助窗口外老记忆 fuzzy 召回、向量改流式 O(top_k) 堆扫描（详见 [SECURITY.md](../SECURITY.md) 静态加密边界表）。
- **没有可公开讲的企业客户**：商业模式尚未成形，不做客户案例包装。
- 融合口径（v6.9.28 更新）：单路 `mf.search` / `QueryEngine.search` 内部仍为逐路 max-score 融合（权重为小样本调参，`search --explain` 可查逐路得分）；多视角扩展入口 `search_broad` / `search_enhanced` 自 v6.9.28 起默认标准 RRF（`reciprocal_rank_fusion`，`k=60.0`，可用 `fusion_strategy='legacy'` 回切）。本地无 LLM A/B：中文换说法 24 问 Recall@10 均 1.0、MRR 0.9583→0.9792；合成异尺度 3 路 200 问 Recall@10 0.4575→0.7362（+0.2787）而 MRR 0.8499→0.8368（-0.0131）；未重跑 LoCoMo 外部 LLM judge，详见 `CHANGELOG.md` v6.9.28 与 `docs/RELEASE_NOTES_v6.9.28.md`。

## English summary

- **Reproducible case**: 300 client records with unique contract IDs, 50 random ID queries, zero-dependency mode — **50/50 top-1 hits**, p50 2.52 ms (`python examples/contract_lookup_demo.py --json`, fixed seed).
- **LoCoMo full suite** (1,986 questions, LLM judge ≥9/10): 24.2% bare-context baseline → 51.5% first report (dual-judge) → 58.4% after v6.5.12 retrieval fixes → **64.6%** with v5 generation prompt + k=30 retrieval → **71.3%** with the semantic-equivalence judge → **73.6%** with the calendar-equivalence judge → **74.6%** with question-shape-gated self-refine under the same judge → **75.0%** with inference-aware refine on inference-shaped questions (v6.8.6, differential protocol on 47 gated questions, 9 rescues / 0 reversals; open-domain 32.3%→41.7%; adversarial 80.5% intact) → **75.8%** with refusal rescue on non-adversarial refusal drafts (v6.8.8, differential protocol on 128 gated refusals, 16 rescues / 0 reversals; temporal 71.3%→74.1%, open-domain 41.7%→43.8%; adversarial 80.5% bit-identical — every non-adversarial refusal is a wrong answer, so reversal risk is structurally zero). Category labels corrected in v6.8.1 (1↔2 were swapped).
- **v6.9.0 assembly layer (deterministic, no LLM)**: bench routes weak buckets to product capabilities — multi-hop → `search_chain`, temporal → new `search_temporal` (bi-temporal filtering + time-anchor iteration), open-domain → `search_broad`; strong buckets keep plain search. Base candidates are preserved in order and assembly only fills the remaining budget, so zero regressions vs the k=30 base is structural. Also fixed the LoCoMo date-anchor root cause: `"1:56 pm on 8 May, 2023"` was truncated by `[:10]` into an unparseable string, so temporal normalization never fired; dates now parse to strict ISO. All-evidence recall on the 276 wrong-pool questions with gold evidence: **49.3% → 66.3%** (multi-hop 34.5→55.6, temporal 74.4→84.1, open-domain 50.0→67.3; 47 gains / 0 regressions). Honest boundary: a plain k=60 base still leads multi-hop (62.7%) and by 3.6pt overall — assembly recovers most of the larger-k gain via routing, it is not a free win. No judge rerun in that round (no LLM key), so the judged score cited at the time remained **75.83%** (the v6.8.8 differential-protocol optimum). **Latest full-suite independent rerun on the same j3 judge: 75.78% (1,505/1,986)** — see the Chinese v6.9.14 retrospective at the end of this document. `MindForge-bench export --format locomo-refined` now emits the official submission JSONL.
- **75% feasibility (v6.8.1)**: deterministic evidence-recall harness (no LLM) shows the all-evidence containment ceiling reaches **85.7% at k=30** (real categories 91-98%); judged-score conversion is now the bottleneck (0.62-0.77). Six prompt iterations, two diversity-selection strategies, and two verification-pass designs were tested: prompt-only tuning plateaus (points move between categories — anti-refusal gains cancel against adversarial-trap collapse), same-k diversity selection is net-zero, and fragment-level verification cannot separate traps from derived answers. The semantic-equivalence judge recovered the near-miss pool (+6.7pt); the calendar-equivalence judge recovered the relational-date pool (+2.3pt, 46 rescues / 0 reversals). Question-shape-gated self-refine (v6.8.3) keeps the multi-hop gain with the temporal damage zone gated to zero on smoke; its full-suite effect is confirmed at **+1.0pt** (74.57% vs 73.57% on identical preds, 60 rescues / 1 reversal — exactly matching smoke); structured date-table refuted (answer-shape drift on fuzzy relational gold — the temporal gap is judge-protocol, not generation-side). The inference-aware refine (v6.8.6) crossed 75% by re-licensing inference on would/might/could-shaped questions (open-domain false refusals were the largest fixable cluster; adversarial untouched at 80.5%). The refusal-rescue pass (v6.8.8) resolves the expression-shape disease: fragments state facts in relative time ("last night", "for 3 years now") while carrying [session date] prefixes — the rescue prompt resolves relative time against fragment dates (a two-step structured variant scored worse, +10 vs +16, and was rejected wholesale). Remaining levers: multi-hop assembly over ~70 blocks (142 wrongs), single-hop evidence-present answer errors (114), non-inference open-domain questions (54), and the adversarial protocol tension (87, unsolved system-side).
- **vs mem0**: mem0's published 92.5 uses a different protocol (~300-question subset, full product pipeline, hosted optimizations). We do not claim a like-for-like win or loss. `mindforge.bench` accepts any `BaseBackend` implementation — run everything under one protocol and publish the result, including ours losing.
- **Known weaknesses stay listed**: 3-path retrieval in zero-dependency mode, single-machine bounds, multi-hop 49.3% / open-domain 41.7% on LoCoMo (calendar-judge + gated-refine + inference-aware protocol; release protocol: 12.1% / 13.5%), no public enterprise customers yet.

## v6.9.14 历史判分复盘（2026-12-17）

按 qid 对齐历史结果文件（存放位置与 git tag 检出方式见上文「结果文件存放（v6.9.21 起）」一节）下的
`locomo_ctxwin_w2_pv5_k30_j3_rgate_rinfer_rrescue.jsonl` 与
`judged_v699c_j3.jsonl`，以 9 分为通过线。两边各 1,986 个唯一题号，集合相同。
前一轮的题面和预测取自同名 j2 文件，题面逐条一致。

| 类别 | 总题数 | 前轮正确 | 复跑正确 | 对转错 | 错转对 | 复跑错误 |
|---|---:|---:|---:|---:|---:|---:|
| 多跳 | 282 | 140 | 137 | 14 | 11 | 145 |
| 时间 | 321 | 238 | 240 | 7 | 9 | 81 |
| 开放域 | 96 | 42 | 45 | 1 | 4 | 51 |
| 单跳 | 841 | 727 | 727 | 9 | 9 | 114 |
| 对抗 | 446 | 359 | 356 | 9 | 6 | 90 |
| 总计 | 1986 | 1506 | 1505 | 40 | 39 | 481 |

全量从 75.83% 到 75.78%。79 道翻转中有 6 道预测文本完全一致，需单独检查判分波动。
`judged_v5_rretry90_refusals.jsonl` 的 101 题在复跑中全部答错，重答救回 27 题
（26.73%，多跳 4、时间 10、开放域 3、单跳 10）。这个数仅衡量错题回收率。
仓库未提供可对应 30% 的近期全量 j3 记录。

达到 90% 至少需要 1788 题正确，较复跑净增 283 题。优先检查多跳题中
101 道得分 5–8 的答案是否缺少证据或漏列要点。v6 列举提示词在多跳错题中救回
17/145，但在抽取的正确题中损失 14/100，保留实验开关。时间题日期表试验
救回 18/81，回归文件只有 12 条。应先补齐其余正确题，避免只测错题高估效果。

下次运行请使用空输出文件，保留同一判官和原始 1,986 个题号。示例命令使用
仓库历史评测的生成与复核开关，需准备 LoCoMo 数据、fastembed 和本机 API 凭据。

```sh
python benchmarks/locomo_ctxwin_eval.py --data locomo10.json --convs 10 \
  --k 30 --ctxwin 2 --gen-prompt v5 --judge-prompt v3 \
  --refine-gate --refine-infer --refine-rescue --out run-6914.jsonl
```

续跑终端仅报告新增题目。全量分数须在文件内题号唯一、与基线完全一致且所有
评分有效时计算。单独试验日期表和拒答重检索，记录新增正确数和新增错误数。
本版日期与评分修复的净收益尚未实测。
