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
| **v6.5.12 检索修复后复验（终局数字）** | **58.4%（+5.6pt）** | temporal 40.2% · single-hop 66.4% · multi-hop 12.1% · open-domain 13.5% · adversarial 95.3% |

复现（自备 LoCoMo 数据与 LLM API key）：

```bash
MindForge-bench run --dataset locomo --data locomo10.json \
    --judge llm --answerer llm --judge-api-key sk-xxx --expand-context 2
# 零成本冒烟（无需 key）：
MindForge-bench run
MindForge-bench run --backend context_window
MindForge-bench report out1.json out2.json --out cmp.md
```

注（v6.8.1）：官方 harness 此前缺坐标 tags 与时间锚、复现 58.4% 必失真，已对齐全量口径；`--expand-context 2` 为全量同款参数。数据文件不随包分发（`snap-research/locomo` 自备）；历史逐轮结果在 `benchmarks/results/`。

**类别勘误（v6.8.1）**：上表 per-category 数字源自 v6.5.12 全量跑分，其类别标签经证据跨 session 与问句形态双重核对确认为 1↔2 写反——真实归位为 **multi-hop 12.1%（34/282）· temporal 40.2%（129/321）**（其余三类不变）。总分不受影响，仅类别归位。

## 2.5 判官分 75% 可达性：确定性证据召回分析（v6.8.1）

判官分的天花板由「金标证据是否进入上下文」决定——证据不在场的题必然拒答或编造。`benchmarks/locomo_evidence_recall.py` 把这个上限变成无 LLM 可复算的确定性指标（与 58.4% 管道的入库 tags 与 ctx 组装逐行同源；全量 1977 问有证据，ctxwin=2，结果入库 `benchmarks/results/`）：

| 类别 | k=5 全证据命中 | k=8 | k=10 | k=15 | k=20 | 判官实分(k=5) | 缺口主因 |
|---|---|---|---|---|---|---|---|
| multi-hop (282) | 12% | 20% | 24% | 33% | 40% | 12.1% | 召回不足：金标证据横跨 ≥2 session，多证据枚举不全 |
| temporal (321) | 72% | 77% | 79% | 83% | 86% | 40.2% | **生成侧**：证据在库但相对日期换算失分 39pt |
| open-domain (96) | 30% | 34% | 36% | 45% | 48% | 13.5% | 召回与生成都缺 |
| single-hop (841) | 87% | 91% | 93% | 94% | 95% | 66.3% | **生成侧**：证据在库但答错 27pt（假拒答为主） |
| adversarial (446) | 90% | 93% | 95% | 96% | 97% | 95.3% | 已近满（拒答即正确，不受召回门控） |

**结论：75% 理论可达——检索硬上限随 k 从 71.9%（k=5）、78.7%（k=10）升至 83.6%（k=20）。** 到 75% 需要吃掉约 16.6pt 缺口的大头，而大头在生成侧而非检索侧（k≥10 后召回不再是第一约束；k 增大同时拉长上下文，生成长度噪声会吃掉部分上限收益，实际最优 k 需带 key 实测）：

1. single-hop 生成侧 27pt（×42.3% 权重 = 11.3pt 总分）：v6.5.12 全量里 327 例假拒答（16.5%）——证据在上下文里但答「not mentioned」；`locomo_ctxwin_eval.py --gen-prompt v2` 的改进提示词（先通读全部片段/列举强制穷举/时间两步换算）即针对此处，待带 key 复验。
2. temporal 生成侧 39pt（×16.2% = 6.3pt 总分）：相对日期换算（"两年前"相对哪个 session）。
3. multi-hop 召回 24% 上限（×14.2% = 1.7pt 余量）：需要跨 session 多证据枚举，是唯一需要检索侧新机制的类别。

复现：

```bash
python benchmarks/locomo_evidence_recall.py --data locomo10.json --k 5 8 10 15 20 --ctxwin 2
# 带 key 复验生成侧改进（v6.5.12 同款管道 + v2 提示词）：
python benchmarks/locomo_ctxwin_eval.py --convs 10 --k 10 --ctxwin 2 \
    --gen-prompt v2 --data locomo10.json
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

**正确的比法**：`mindforge.bench` 的 `BaseBackend` 协议（add/search）对任何系统开放——把 mem0 OSS、LangChain Memory、Zep 或你自己的实现接进来，同一数据、同一 answerer、同一 judge 跑一遍。我们欢迎任何人提交同口径对比结果（含 MindForge 输掉的），PR 直接进 `benchmarks/results/`。在同口径结果出来之前，本页不写"谁更强"。

## 4. 规模与检索质量（实测口径见 README）

- 10 万条（约千万字）：add ~546/s，search p50 稀有词 6.8ms / 真实混合 3.0ms / 病态全库词 0.4ms，库体积 98MB（v6.4.9 干净环境全管线实测）。
- 固定种子质量基准（2k 条）：needle Recall@1 = 1.0，MRR = 1.0，干扰查询零误召回（`benchmarks/quality_bench.py`）。
- LongMemEval：接口已备，**未跑**（需外部 LLM API key）。不报没跑过的数字。

## 5. 诚实边界（短板清单）

- **零依赖模式只有三路检索**（TF-IDF + FTS5 + Fuzzy）：换措辞的语义查询可能召回不到。装 `.[embedding]` 才有向量路，六路融合才完整。README 的"六路混合检索"不是零依赖模式的默认能力。
- **单机定位**：无横向扩展路径；>10^5 条 / TF-IDF 降级模式 ~700MB 进程内存需另行评估。
- **LoCoMo 弱项如实挂着**：multi-hop 12.1%、open-domain 13.5%——组装层聚合与查询拆解是已命名的改进目标，不是已解决项；证据召回分析（第 2.5 节）给出各弱项的确定性上界与主因归位。
- **加密边界**：正文静态加密，派生索引默认不加密（可选开关见 `docs/ADR-001-derived-data-encryption.md`）。
- **没有可公开讲的企业客户**：商业模式尚未成形，不做客户案例包装。
- 融合权重为小样本调参（非标准 RRF），校准 tracked as M3；`search --explain` 可查每条结果的逐路得分。

## English summary

- **Reproducible case**: 300 client records with unique contract IDs, 50 random ID queries, zero-dependency mode — **50/50 top-1 hits**, p50 2.52 ms (`python examples/contract_lookup_demo.py --json`, fixed seed).
- **LoCoMo full suite** (1,986 questions, LLM judge ≥9/10): 24.2% bare-context baseline → 51.5% first report (dual-judge) → **58.4%** after v6.5.12 retrieval fixes. Category labels corrected in v6.8.1 (1↔2 were swapped): multi-hop 12.1% (34/282), temporal 40.2% (129/321).
- **75% feasibility (v6.8.1)**: deterministic evidence-recall harness (no LLM) shows the judged-score hard ceiling rises from 71.9% (k=5) to **78.7% (k=10)** — 75% is theoretically reachable, but ~82% of the remaining gap must come from the generation side (327 false refusals across the suite, relative-date arithmetic on temporal), not retrieval.
- **vs mem0**: mem0's published 92.5 uses a different protocol (~300-question subset, full product pipeline, hosted optimizations). We do not claim a like-for-like win or loss. `mindforge.bench` accepts any `BaseBackend` implementation — run everything under one protocol and publish the result, including ours losing.
- **Known weaknesses stay listed**: 3-path retrieval in zero-dependency mode, single-machine bounds, multi-hop 12.1% / open-domain 13.5% on LoCoMo, no public enterprise customers yet.