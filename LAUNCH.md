# Launch Kit — 把工程价值翻译成传播价值

> 「做得对」和「被看见」是两份工作。本文件是第二份工作的弹药库：所有文案只用仓库里可查证的事实（README / CHANGELOG / docs/BENCHMARKS.md），不编数字、不编客户。
>
> 维护规则：每次发版后核对一遍数字（版本号、测试数、LoCoMo 口径），过期的文案比没有文案更伤可信度。

---

## 1. 一句话钩子（所有渠道的第一行）

- **EN**: *Your agent remembers what you told it last month — and won't feed you facts that expired three months ago.*
- **中文**: **你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你。**

支撑句（第二行，按需取用）：

- EN: Lifelong memory for AI agents in one local SQLite file — encrypted at rest, millisecond recall, no cloud account.
- 中文：AI Agent 的终身记忆库，就在本地一个文件里。正文加密、毫秒级召回、不需要云账号。

工程历程支撑句（事实叙事，不依赖年龄/学历标签）：

- EN: Built solo over eight months — no team, no funding — backed by 2,048+ tests and a reproducible benchmark suite.
- 中文：一个人持续写了八个多月，没有团队、没有融资，靠 2,048+ 项测试和开放可复现的评测协议一路打磨。

> 维护注（v6.9.27 起）：文案不再使用「18 岁中专生」等年龄/学历身份反差叙事；测试数 2,048+ 为当前基线，每次发版前请以 CI 最新计数与 `scripts/check_docs_consistency.py` 守卫数字统一刷新。

## 2. 三十秒 pitch（视频口播 / 电梯陈述）

> Every time you close your AI agent, it forgets you. Your name, your preferences, your project — gone.
> MindForge is a memory layer that lives in one local file. Teach it once; close the process; come back tomorrow — it still remembers. Encrypted on your disk, answers in milliseconds, no cloud account.
> It's open source, MIT, with 2,048+ tests and a reproducible benchmark suite. Built solo by one engineer over eight months.
> pip install mindforge-memory. Your agent, but it remembers you.

中文版：

> 你的 AI 每次关掉都会把你忘掉。名字、偏好、项目，全没了。
> MindForge 是一个装在本地单个文件里的记忆层。教它一次，关掉进程，明天回来——它还记得。数据加密在你磁盘上，毫秒级想起来，不需要云账号。
> 开源 MIT 协议，2,048+ 项测试，评测脚本与协议开放可复现。一个人独立写了八个多月。
> pip install mindforge-memory。让你的 Agent 认得你。

## 3. Show HN（英文首发主渠道）

**Title**（≤80 字符）:

> Show HN: MindForge – Local-first memory for AI agents in one SQLite file

**Body**:

> Hi HN, I'm Gu Fengyu. Over the last eight months I've been building MindForge, a lifelong memory layer for AI agents, solo — no team, no funding.
>
> The problem: every time you close your agent, it forgets you. MindForge stores memories in a single local SQLite file: four-tier lifecycle (sensory → short-term → long-term → permanent) with Ebbinghaus-based decay, hybrid retrieval, AES-256-GCM at rest, and MCP / CLI / REST interfaces. Close the process, reopen tomorrow — it still remembers.
>
> What's real today (metrics baseline: update to current CI count before posting; 2,048+ at latest baseline):
> - 2,048+ tests; CI matrix: Ubuntu Python 3.10–3.13 + Windows 3.12.
> - 100k entries (~10M chars): search p50 3.0 ms on realistic mixed queries in a resident, already-hydrated process (~700 MB TF-IDF process memory), 98 MB db file.
> - LoCoMo full suite (1,986 questions, LLM-judged): **75.83%** best differential-protocol result (v6.8.8: calendar-equivalence judge + gated refine + inference-aware refine + refusal rescue on 128 gated non-adversarial refusals, frozen preds elsewhere; up from 64.6% generation-side and the 58.4% release protocol) and **75.78% (1,505/1,986)** on the latest full-suite independent rerun under the same j3 judge, vs 24.2% bare-context baseline. An open benchmark suite (`mindforge.bench`) lets any memory system compete under one protocol — including beating us.
> - v6.9.0 assembly layer: weak-bucket retrieval routing (chain / bi-temporal filtering / broad) plus a fixed LoCoMo date-anchor bug. On the 276 wrong-pool questions with gold evidence, deterministic all-evidence recall improves 49.3% → 66.3% (no LLM; 47 gains / 0 regressions). Honest: a plain k=60 base still leads by 3.6pt overall — this is not a free win. Judged score unchanged in that round (no LLM rerun; later full rerun: 75.78%); `mindforge-bench export --format locomo-refined` now emits the official submission JSONL. 6.9.1 is a docs-only honesty patch: the 5 ms "cross-encoder" is a pure-CPU heuristic, not a neural model. 6.9.2 is a full-surface bug audit: SQLite treats negative LIMIT as "unlimited", so several CLI flags used to silently return every row — 126 numeric entry points are now validated, bench export refuses to write an empty submission, and 44 new contract tests pin all of it (historical 1,836 total at v6.9.2).
> - Latest measurement story: we audited our own 486 refusals and found 128 non-adversarial ones that were wrong by construction (gold answers never say "not mentioned") — one prompt patch rescued 16 with zero reversals. That's the 75.03% → 75.83% differential step, and the audit method is in docs/BENCHMARKS.md §2.11. Note: 75.83% is a differential-protocol best (only the 128 non-adversarial gated refusals regenerated on frozen preds); our latest full-suite independent rerun on the same j3 judge scored 75.78% (1,505/1,986).
> - Zero-dependency mode works with stdlib only (3-path lexical retrieval); `pip install mindforge-memory[embedding]` adds the semantic path.
>
> Honest limits: single-machine only (no horizontal scaling); under our strictest judge, multi-hop (49.6%) and open-domain (43.8%) are the weakest LoCoMo buckets, adversarial sits at 80.5% with a known judge-protocol tension. Zero-dependency mode can miss paraphrased queries; no public enterprise customers yet. mem0's published 92.5 uses a different protocol — we don't claim a like-for-like comparison (docs/BENCHMARKS.md explains).
>
> Repo: https://github.com/opok-ops/MindForge · Docs: https://opok-ops.github.io/MindForge/
>
> I'd love feedback on the retrieval architecture and the benchmark protocol. Happy to answer anything.

**跟帖弹药**（预写常见问题的诚实回答）：

- *Why not mem0?* Different trade-off: local-first single file vs cloud/hosted pipeline. Their published numbers use a different protocol; we invite same-protocol runs via `mindforge.bench`.
- *Why SQLite?* One file that moves with you, WAL + FTS5, zero ops. Horizontal scaling is explicitly out of scope.
- *Six-way retrieval?* Only with the embedding extra. Zero-dependency mode is 3-path; we say so everywhere.
- *Why should I trust a solo project?* 2,048+ tests (verify latest CI count before posting), public CI, reproducible benchmark scripts and protocols, honest limitations list, MIT. Bus factor is real — it's one person.
- *What changed in 6.9.2?* A bug audit, not features: all 126 numeric CLI flags are validated at the argparse boundary (SQLite silently treats negative LIMIT as unlimited — `list --limit -5` used to dump every row), `mindforge-bench` now fails loudly instead of writing a 0% report or an empty submission JSONL, REST/MCP clamp limit/depth params, and LLM/embedding endpoints must be http(s). 44 new contract tests; behavior on valid input unchanged.
- *What changed in 6.9.1?* 6.9.0 added bucket-routed retrieval assembly in the eval harness plus a real date-parsing bug fix (LoCoMo anchors were unparseable since day one). Deterministic evidence recall on our own wrong pools: 49.3% → 66.3%, zero regressions vs the k=30 base. It does **not** beat a plain k=60 base overall (that still leads by 3.6pt) and we did not rerun the LLM judge in that round — so the judged number quoted at that time remained unchanged, not upgraded (latest full rerun: 75.78%). 6.9.1 itself is docs-only: we corrected the label on our 5 ms reranker — it is a dependency-free heuristic, not a neural cross-encoder.
- *Is our 75.78% / 75.83% comparable to mem0's 92.5?* No. Different judge, different subset, different pipeline. We publish per-question protocol and invite same-protocol runs through `mindforge.bench`; that is the only comparison we will defend.
- *Where are the weak buckets now?* Judged: multi-hop 49.6%, open-domain 43.8%, adversarial 80.5%. v6.9.x moves the retrieval ceiling on all three weak buckets (deterministic, no LLM) but does not change those judged numbers until a new judged run exists.
- *How do 75.78% (latest full rerun) / 75.83% (differential best) compare to published SOTA?* Strict-ruler landscape (LoCoMo-Refined, Nanjing + Shanghai AI Lab): MemoraX 82.65%, MemOS 63.60%, Mem0 48.91% — most self-reported numbers use their own judges. We publish the full per-question protocol and invite same-protocol runs; the official refined ruler is our next milestone.

## 4. Reddit

**r/LocalLLaMA** — Title: *I built a local-first memory layer for agents so your LLM remembers you after restart — one SQLite file, no cloud (open source)*

Body：用 Show HN body 的前四段 + 本地部署细节（Ollama embedding 后端支持、MCP 接 Claude Code / 任意 MCP client、零依赖模式纯 stdlib）。强调 local / privacy / no-telemetry。

**r/Python** — Title: *MindForge: a pure-stdlib-capable memory library for AI agents (SQLite + FTS5, 2,048+ tests, MIT)*

Body：侧重工程质量——type hints、mypy、bandit、pip-audit、契约测试文化、`--explain` 可解释检索。

## 5. Product Hunt

- **Tagline** (≤60): *Remembers last month. Won't cite expired facts.*
- **Description**: Lifelong memory for AI agents in one local file. Encrypted at rest, millisecond recall, MCP/CLI/REST. Open source, MIT, 2,048+ tests. Built solo over eight months.
- **First comment**: 用三十秒 pitch + 诚实边界段。
- **Gallery**: demo.gif（仓库 docs/assets/demo.gif）→ 架构图 → BENCHMARKS 表格截图。

## 6. X / Twitter thread（5 条）

1. Your agent should remember what you told it last month — and never feed you facts that expired three months ago. I spent 8 months building that, solo, no team, no funding. MindForge is open source today. 🧵
2. One local SQLite file. Teach it once → close the process → reopen tomorrow → it still remembers. AES-256-GCM at rest. No cloud account. [附 demo.gif]
3. Reproducible scripts & protocols: 100k entries, 3.0 ms p50 search (resident, hydrated process; ~700MB TF-IDF memory). LoCoMo full suite: 75.83% best differential-protocol (judge ladder on one pipeline: 58.4% release → 64.6% → 71.3% → 71.6% → 73.6% → 74.6% → 75.0% → 75.83%; latest full rerun 75.78%) vs 24.2% bare-context baseline. 2,048+ tests.
4. What it can't do (yet): no horizontal scaling; multi-hop recall is weak; zero-dependency mode misses paraphrases. The limits list ships with the README, not buried.
5. pip install mindforge-memory · github.com/opok-ops/MindForge — an open benchmark suite lets any memory system beat us under one protocol. Come try.
6. （借势备用，热点期发）4.5M lines of Lean proving the Riemann Hypothesis is trending. Meanwhile your production agent can't recall what you told it last Tuesday. Long-term memory is the unglamorous bottleneck — we shipped the measurement for it.

## 7. 中文渠道（工程实践叙事）

- **V2EX / 掘金**：标题《一个人写了八个多月：给 AI Agent 做一个本地优先的记忆库》。正文 = 开发历程 + 技术干货（FTS5 高频短语剪枝、索引失明修复这类真实踩坑，CHANGELOG 里全是素材）+ 诚实边界。
- **小红书 / 抖音**：三十秒口播用第 2 节中文版；封面字「你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你」；画面用 demo.gif 的三幕结构（教一次 → 关掉 → 还记得）。
- **即刻**：钩子 + GIF + 一句「评测套件开放，欢迎同口径来打」。

### 7.1 热点借势钩子（黎曼热搜期专用，第一行直接用）

- **中文**：当 AI 在 Lean 里写 450 万行证明黎曼猜想的时候，你生产环境里的 Agent 连你上周说过的话都记不住。记忆才是那个没人愿意做的瓶颈——所以我们把尺子做出来了。
- **英文**：4.5M lines of Lean proving the Riemann Hypothesis is trending. Meanwhile your production agent can't recall what you told it last Tuesday. Long-term memory is the unglamorous bottleneck — we shipped the measurement for it.
- 使用规则：只在热点窗口内用，且必须带可查证的数字并写清口径（75.78% 最新全量复跑 / 75.83% 差分最优 / 1,986 题 / 24.2% 基线），不蹭事件本身、不评价证明。

### 7.2 知乎（回答角度，不发新问题）

三个现成回答位置，各给一段核心论证：

1. **「如何评价 Mem0 / MemOS 等 AI 记忆产品？」类问题**——核心论点：各家自报分数用的判分器不同，直接比数字是自欺；南京大学 + 上海 AI Lab 的 LoCoMo-Refined 才是严格尺（MemoraX 82.65%、MemOS 63.60%、Mem0 48.91%）。我们能晒的是全量 1,986 题的评测脚本与判分协议开放可复现：v6.8.8 差分协议最优 75.83%（1,506/1,986），最新同管道全量独立复跑 75.78%（1,505/1,986，j3 判官）。注意自 v6.9.21 起原始逐题 JSONL 结果不再随主干入库（`benchmarks/results/` 仅留 `.gitkeep`），需从历史 git tag（如 `v6.9.14`）用 `git checkout v6.9.14 -- benchmarks/results/` 检出或按 `docs/BENCHMARKS.md` 本地重跑生成。短板桶（多跳约 49.6%、开放域约 43.8%，v6.8.8 基线口径）如实写在文档里。
2. **「AI Agent 为什么总是记不住事？」类问题**——核心论点：记不住通常不是模型问题而是检索问题。举 v6.8.8 的真实案例：486 条拒答里 128 条非对抗题拒答全部判错（标准答案永远不会写「未提及」），一条提示词修复 16 条、零回退。根因是「证据在但相对时间没换算」（"last night" + 片段日期 → 具体哪天）。
3. **「一个人能做出什么开源项目？」类问题**——独立工程实践叙事：一个人、八个多月、2,048+ 项测试（发前核对最新 CI 数）、CI 全绿、无团队无融资。重点写真实踩坑（索引失明、高频短语剪枝、判分器阶梯 58.4%→75.83% 的每一步为什么涨，以及差分协议与全量复跑的区别）。

### 7.3 V2EX / 掘金正文骨架（直接可写）

1. 开头：一句话钩子 + 一句话工程事实（一个人独立开发八个多月、2,048+ 项测试、本地加密单文件，两行内）。
2. 问题定义：Agent 关掉就失忆；现成方案要么上云要么记错。
3. 架构干货：单 SQLite 文件、四层生命周期 + 艾宾浩斯衰减、FTS5 高频短语剪枝、零依赖模式 3 路检索。
4. 评测干货：判分器阶梯表（58.4→75.83 差分最优，最新全量复跑 75.78%，每一步涨在哪）、拒答救援的故事、诚实边界（多跳/开放域弱）。
5. 结尾：pip install mindforge-memory + 评测套件开放同口径打榜邀请。

## 8. 首发执行清单

0. [ ] **排期（历史首发排期记录，非未来排期承诺）**：原首发计划制定于 v6.9.2 开发期；后续任何二次投放/新版宣发请另定实际日期。参考窗口 = 北京时间周二 22:00–24:00（美东周二 9:00–11:00）；窗口前完成预检（§8 第 1–2 条 + 按当前最新版本与 CI 数字刷新文案）。
1. [ ] 核对文案数字与当前版本一致（版本号 / 测试数 / LoCoMo 口径）。
2. [ ] 确认 Release 与 PyPI 发布成功（`pip install mindforge-memory` 可用）。
3. [ ] 英文首发窗口：Show HN 建议美东周二至周四 9:00–11:00 提交；同一小时内作者在线回评。
4. [ ] Show HN 发出后 24h 内不跨渠道轰炸；Reddit 隔 1–2 天，Product Hunt 单独排期。
5. [ ] 每条评论必回；被指出短板先认再答（短板清单就在 docs/BENCHMARKS.md）。
6. [ ] 不买 star、不互赞、不刷榜——可信度是唯一护城河。
7. [ ] 一周后复盘：star 来源、issue 质量、PyPI 下载量，写进 CHANGELOG 或 blog。

## 9. 素材索引

| 素材 | 位置 |
|---|---|
| 演示 GIF（真实 CLI 输出） | `docs/assets/demo.gif`（`scripts/make_demo_gif.py` 可再生成） |
| 架构图 | `docs/architecture.png` |
| 对标与诚实边界 | `docs/BENCHMARKS.md` |
| 可复现案例 | `examples/contract_lookup_demo.py` |
| 开发历程 | 官网 #developer 板块 |