# MindForge

### 你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你。

**AI Agent 的终身记忆库，就在本地一个文件里。** 今晚关掉你的 Agent，明天它还记得你的名字、你的偏好、你的项目。正文静态加密、毫秒级召回、不需要任何云账号。

**硬实力数字，不是下载量：** 2385 项测试 · 10 万条（约千万字）检索 p50 **3.0 ms**（常驻进程、内存索引已完成水合）· 单个 **98 MB** SQLite 文件（10 万条 TF-IDF 模式进程内存约 700 MB）。提供可复现脚本与明确口径——[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

> **开发历程** — 一个人写了八个多月，从 v1.0（2026 年 3 月）到 v6.9.29：没有团队，没有融资，2385 项测试的完整套件。[读完整故事 →](https://opok-ops.github.io/MindForge/#developer)

> **维护者** — **顾冯雨** · GitHub: [opok-ops](https://github.com/opok-ops) · 抖音: [shidianduo3116](https://www.douyin.com/user/shidianduo3116) · 小红书: [4406811524](https://xhslink.cn/o/3m71WBRPD17) · 反馈: [2638895480@qq.com](mailto:2638895480@qq.com)

*单机定位：无横向扩展路径，10^5 条以上需另行评估，实测边界见[规模与质量实测](#规模与质量实测v649)。*

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-6.9.29-green.svg)](https://github.com/opok-ops/MindForge/releases)
[![Stars](https://img.shields.io/github/stars/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/stargazers)
[![Forks](https://img.shields.io/github/forks/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/forks)
[![Open Issues](https://img.shields.io/github/issues/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/issues)
[![Last Commit](https://img.shields.io/github/last-commit/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/commits/master)
[![CI](https://github.com/opok-ops/MindForge/actions/workflows/ci.yml/badge.svg)](https://github.com/opok-ops/MindForge/actions/workflows/ci.yml)
[![Documentation](https://img.shields.io/badge/docs-pages-blue.svg)](https://opok-ops.github.io/MindForge/)

[English](README.md) · [中文文档](README.zh-CN.md) · [在线体验](https://opok-ops.github.io/MindForge/) · [完整文档](docs/) · [讨论区](https://github.com/opok-ops/MindForge/discussions)

![接入前后对比——普通 LLM 跨会话翻脸不认人（模拟画面）；接入 MindForge 后新进程依然召回（真实 CLI 输出）。生成脚本 scripts/make_before_after_gif.py](docs/assets/before_after.gif)

![MindForge CLI 演示——写入记忆，关掉重开，依然召回](docs/assets/demo.gif)

### 60 秒验证——一条命令，不用读文档

装完跑一条命令。它在一个进程里教一句话、退出，再在**全新进程**里对着临时库召回（不碰你的真实库）。零依赖模式就够：

```bash
pip install mindforge-memory && MindForge demo
```

```text
Day 1 · teach your agent something
  ✅ saved. process exits.
Day 2 · brand-new process — does it still remember?
  ✅ recalled: "User's name is Alex. Prefers concise, type-hinted Python."
Still remembered. One local file · no cloud · two separate processes.
```

看到这行就说明跨会话记忆在你机器上成立。约 2 秒，不需要 API key、不需要云账号。

### 记忆可携带权——跨工具、跨平台，带着你的记忆走

记忆是你生成的数据，不该被锁在某一家产品的服务器里。把其他 AI 已经知道你的事带过来，再随时带走：

```bash
# ChatGPT：Settings → Data Controls → Export data（拿到 ZIP，直接喂进来，不用解压）
MindForge import-chat ~/Downloads/chatgpt_export.zip

# Claude：Settings → Privacy → Export data（同理）
MindForge import-chat claude_export.zip

# 先预览、不写入：
MindForge import-chat chatgpt_export.zip --dry-run

# 任何时刻带走——开放格式、可再导入：
MindForge export-md memories.md && MindForge export-obsidian vault/
```

自动嗅探平台；第一人称画像事实（我叫 X / 我住在 X / 我在学 X）记为 HIGH 重要度；助手寒暄与注入样文本自动过滤；每条记忆带来源标记。完整说明：[docs/MEMORY_PORTABILITY.md](docs/MEMORY_PORTABILITY.md)。

### 中文语义检索 + 插件生态——换个说法也能召回（v6.9.25）

零依赖检索补上中文语义层：内置 110 组同义词/缩写词表参与查询扩展（会议↔开会↔例会，生日↔诞辰，KPI↔绩效考核……），换说法写的记忆照样召回——自建 24 条中文换说法评测集 hit@3 从 79% 提到 96%（`scripts/eval_zh_semantic.py`，诚实口径：这是词表覆盖的增量，不是语义向量）。生态层同步打开：

```bash
MindForge plugin list                      # 官方内置 zh-business-pack 业务词包随包分发
MindForge plugin create my-pack            # 脚手架 → manifest.json + setup(ctx)
MindForge plugin install ./plugins/my-pack # 把领域同义词注入检索扩展
MindForge plugin search 词包               # 浏览随包 registry
```

插件是可信代码（无沙箱，边界如实写在 [docs/PLUGIN_SDK.md](docs/PLUGIN_SDK.md)）；坏插件有界隔离，绝不拖垮检索主路径。

---

## 项目简介

说人话：**你的 Agent 的记忆不怕重启、只存在你的磁盘上、毫秒级就能想起来。** 底层是四层记忆生命周期、知识图谱、混合检索、正文静态加密（派生索引除外）与 MCP / CLI / REST 统一接口——但用起来不需要懂这些词。

依赖云端的 Agent 记忆方案会引入延迟、成本与隐私权衡。MindForge 采取相反的设计：记忆在本机计算与存储、落盘加密，并通过现有 Agent 已熟悉的统一接口对外提供。

核心设计原则：

- **本地优先。** 零云端依赖。存储基于 SQLite + FTS5（WAL 模式），单文件携带，可随环境迁移。
- **结构化记忆。** 四层模型（感官 / 短期 / 长期 / 永久），依据艾宾浩斯遗忘曲线自动晋升与衰减。
- **检索质量。** 六条互补检索通路融合为一份排序结果，而非单一向量索引。
- **默认加密。** 落盘 AES-256-GCM，新密钥默认 scrypt 派生（PBKDF2 仅历史兼容）。准确边界：加密对象是**正文**。派生索引并非开启 `MINDFORGE_ENCRYPT_DERIVED` 就全部加密——该开关**仅加密向量 embedding**（v2 `MFv2` blob）；知识图谱实体、审计明细与时间字段仍保持明文。v6.9.27 起，加密库中另有两处派生文本字段默认加密存储（`memory_evolutions` 的 `from_preview`/`to_preview`/`reason` 与 `memory_notes.content`，密文带 `"MFENC1:"` 前缀，读取透明解密并兼容历史明文行）。完整边界见 [SECURITY.md](SECURITY.md) 与 [ADR-001](docs/ADR-001-derived-data-encryption.md)。
- **开放接口。** MCP Server（90 个工具）、Python SDK、带 Shell 补全的 CLI，以及面向非 Python 应用的 REST API。

## 标准化评测工具集（v6.7.0，`mindforge.bench`）

开放横向对比 Agent 记忆系统的标准化评测管道——三段式解耦：**Backend（检索）→ Answerer（生成）→ Judge（评分）**。MindForge 只是内置 backend 之一，任何实现 `BaseBackend` 协议（add/search）的系统同等地位参赛。

```bash
# 零成本链路：无需任何 API key，可复现
MindForge-bench run                                        # 冒烟集（12 条中文问题）
MindForge-bench run --backend context_window               # 裸上下文窗口基线
MindForge-bench report out1.json out2.json --out cmp.md    # 对比表

# 完整链路（与 58.4% LoCoMo 全量报告同口径）
MindForge-bench run --dataset locomo --data locomo10.json \
    --judge llm --answerer llm --judge-api-key sk-xxx
```

- 数据集：内置中文冒烟集（12 问，singlehop/multihop/temporal）+ LoCoMo 加载器（1986 问 / 10 会话；类别映射与 v6.5.12 全量报告逐类核对）。LoCoMo 数据文件不随包分发，自备下载（`snap-research/locomo`）。
- 判官：`deterministic`（关键词 / 金标子串匹配，零成本）与 `llm`（1-10 分，**≥9 记正确**——58.4% 全量报告的同一口径）。
- 防泄漏：会话隔离记忆库（防跨会话串记忆）；生成器接口层不接触金标准答案；判官失败显式计数进报告，绝不静默漂白。

## 规模与质量实测（v6.4.9）

| 规模 | add 吞吐 | search p50（稀有词锚） | search p50（真实感混合） | search p50（病态全库词） | 库体积 |
|---|---|---|---|---|---|
| 200 条（基线） | — | 1.8 ms | — | — | <1 MB |
| 1 万条 | 1,080/s | ~9.5 ms | ~16 ms | — | 10 MB |
| 10 万条（约 1 千万字） | ~546/s | 6.8 ms | 3.0 ms | 0.4 ms | 98 MB |

- **千万字库全查询类型毫秒级（v6.4.9）**：病态 218→**0.4ms**（−99.8%）、混合 143→**3.0ms**（−98%）、稀有词 6.8ms、组合查询 17.8ms（100k 全管线、干净环境实测）。最后一块瓶颈——FTS5 高频短语 bm25 评分——经查询侧 trigram df 预查剪枝（短语 df 上界 = min trigram df，超库容 5% 剔除，与 TF-IDF max_df 对称设计；df 走进程内缓存——**坑：fts5vocab 是流式虚拟表，逐 term 点查/IN 批查都触发全表扫，combined 曾 17→45ms 回退**）。
- **索引失明修复（v6.4.8）**：TF-IDF 词表自 v6.4.6 起被锁死在前 5 条文档——此后所有增量 add 以空向量入索引（TF-IDF 路实际半瘫痪，既往数字由 FTS5/fuzzy 扛）。本版修复为增量词表生长，上表全部数字自此为**真·全管线实测**。
- 检索质量（固定种子，`benchmarks/quality_bench.py`，2k 条）：needle Recall@1 = 1.0、MRR = 1.0、topic Recall@1 = 1.0、干扰查询零误召回。
- **LoCoMo 全量 LLM 判官基准已实际跑过**（1,986 问 / 10 会话）：首次全量报告 **51.5%**（≥9/10 判官口径，2026-11-13），双判官交叉验证 **DeepSeek 51.5% / Kimi K3.1 52.72%**（Δ1.2pt）；裸上下文窗口基线 24.2%。后续同一生成管道判分阶梯推进到 **75.83%（1,506/1,986，v6.8.8 差分协议最优）**；最新一次全量独立复跑为 **75.78%（1,505/1,986，judge-v3**，v6.9.11 记录、v6.9.14 判分复盘复核；所谓 refuse-retry 折算 77.14% 是用 101 道拒答错题池救回 27 道外推全量的估算，**不是全量判分**）。原始逐题结果文件自 v6.9.21 起不随主干入库（`benchmarks/results/` 仅保留 `.gitkeep`），需按历史 git tag 检出（如 `git checkout v6.9.14 -- benchmarks/results/`），评测脚本仍在 `benchmarks/`。
- **51.5% → 75.83% 口径变化说明**：该阶梯并非固定协议下的单变量提升——检索上下文从 k=5 扩大到 k=30（58.4% 发布口径保持 v1 提示词 + k=5），生成提示词从 v1 迭代到 v5，判官从 v1 放宽到 v2（语义等价）再放宽到 v3（日历等价，仅这一项就在同一 preds 上把 71.30% 推到 73.57%）；v6.8.8 的 75.83% 采用差分协议，只对非对抗类（排除 `category == 5` 对抗拒答金标桶）128 道门控拒答在冻结 preds 上重生成。同管道连续全量重采样复测为 **74.52%**（1,480/1,986，j3）。逐轮证据见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。
- LongMemEval：接口已备、**未跑**（需外部 LLM API key）。
- **延迟测量条件**：上表 3.0 ms p50 测自**常驻进程且内存索引已完成水合**后的稳态查询（不含冷启动建索引开销）。TF-IDF 降级模式 100k 进程内存 **~700 MB**（约为 98 MB SQLite 文件体积的 **7 倍**）；索引 LRU 上限 100,000 文档（`MINDFORGE_INDEX_MAX_DOCS`）。这是本地单机边界：无横向扩展路径，超过 10 万条 / 700MB 需另行评估。

## 快速开始

PyPI 直装或源码安装，几分钟内即可写入与检索记忆：

```bash
pip install mindforge-memory               # 零 ML 依赖：三路检索（TF-IDF + FTS5 + 模糊）
pip install "mindforge-memory[embedding]"  # + 向量通路 → 完整六路混合检索
```

或源码安装：

```bash
git clone https://github.com/opok-ops/MindForge.git
cd MindForge
pip install -e .               # 零 ML 依赖：三路检索（TF-IDF + FTS5 + 模糊）
pip install -e ".[embedding]"  # + 向量通路 → 完整六路混合检索
```

> 未安装 `embedding` 扩展时，MindForge 以零依赖模式运行——功能完整，但换词表述的查询可能无法召回（无语义通路）。安装后首次向量检索会下载一个轻量 sentence-transformers 模型。

> **默认数据库路径因接口而异**：CLI 与 MCP 默认使用 `~/.MindForge/data/store/memory.db`（见 `mindforge/core/paths.py`），而 Python SDK（`MemoryConfig`）默认使用相对当前工作目录的 `./data/memory.db`。需要不同接口共享同一库时，请显式传入 `--db-path`（CLI/MCP）或 `db_path=`（Python）。

```python
from mindforge import MindForge

m = MindForge(db_path="./data/memory.db", encrypted=False)
m.add("用户偏好带类型提示的 Python 代码", category="preferences", importance="HIGH")
result = m.search("编码偏好")
print(result.chunks[0].content)
```

命令行：

```bash
MindForge add "用户喜欢猫" --category preferences --importance HIGH
MindForge search "用户喜欢什么"
MindForge stats
```

## 最新动态

> **口径与时效说明**：首条为当前 v6.9.28 发布摘要，其后条目为精选历史摘录（主要截至 v6.9.10）。逐版本完整记录以 **[CHANGELOG.md](CHANGELOG.md)** 为准（唯一最新权威来源）。下文历史条目中的「最新判分仍为 75.83%」指当时发布时点的数字，最新一次全量复跑判分为 **75.78%**（见上方「规模与质量实测」）。

- **v6.9.28 — 存储物理拆包与分层解耦完成 + 标准 RRF 主路径融合 + 加密检索扩容与密钥托管找回**（2026-12-25）。`storage.py` 物理拆为 **968 行外观** + `mindforge/core/storage_engines/` 下 **11 个领域 mixin**（拆分前 304 个方法签名与 71 个模块级导出符号 100% 保留，已入 wheel）。除 `module_defaults.py` 外 core→modules 直接 import 从 44 处降为 **0**（44 个懒加载工厂键，AST 守卫防回流）。`search_broad` / `search_enhanced` 默认改为**标准 RRF**（`fusion_strategy='rrf'`、`rrf_k=60.0`；`relevance_score` 变为 RRF 量纲约 0.016–0.05，需旧行为可传 `fusion_strategy='legacy'` 或设 `MINDFORGE_FUSION_STRATEGY=legacy`；单路 `mf.search` 分数不变，`search_multi` 默认仍为 legacy）。加密检索新增 DEK 域分离 HMAC 盲索引（`memory_blind_index`），候选窗口截断时可召回窗口外老记忆（`MINDFORGE_BLIND_INDEX=0` 可关）；向量检索改流式分块 + 有界最小堆，取消默认 10 万条扫描硬顶。新增可选密钥托管口令找回（`key-recovery create` / `reset-password` 与 `MFREC1-` 恢复密钥，默认不开启；口令与恢复密钥同时丢失仍不可逆）。备份支持 `--keep N` / `MINDFORGE_BACKUP_KEEP` 轮转。mypy 门禁扩至 10 个模块（0 error）；CI 新增真实 Docker 构建冒烟 job 与轮询式 `release_gate.py` 发布门禁。全量测试收集 **2317** 项（2300 passed / 17 skipped / 0 failed）。本版未重跑 LoCoMo LLM judge（最新全量复跑 75.78%）。详见 **[CHANGELOG.md](CHANGELOG.md)** 与 [docs/RELEASE_NOTES_v6.9.28.md](docs/RELEASE_NOTES_v6.9.28.md)。
- **v6.9.27 — 安全与可靠性加固 + 加密库全入口解锁**（2026-12-25）。`rekey` 同事务重加密归档密文与 `MFENC1:` 演进/笔记文本列（加密库默认加密，独立于仅控向量的 `MINDFORGE_ENCRYPT_DERIVED`）；加密库 fuzzy 新记忆优先（`created_at DESC`，默认候选上限 50,000）且截断显式提示。MCP（`--password` / `MINDFORGE_PASSWORD`）与 daemon（`MINDFORGE_PASSWORD`）支持解锁加密库，未提供口令仍 fail-closed（MCP 退出码 2）。REST 新增 Host/Origin 白名单、CSRF Content-Type 415 防护、`MINDFORGE_ADMIN_KEY`（守卫 `/api/meta/report` 与 `/api/meta/privacy`）与 `critical` 健康状态 HTTP 503。在线快照原子 ZIP 备份（`MindForge.backup`）与原子回滚恢复（ZIP 静态 `MindForge.restore_backup` / `.db` `StorageEngine.restore_backup`）、`doctor --fix` 前置备份与坏库拒修/确认护栏、`key_generation` 跨进程旧密钥写保护、KDF legacy 下限防降级与密钥原子写。插件安装拒绝 symlink 并限制体积/条目、移至初始化或显式加载。CI 新增 Ruff 零豁免、覆盖率门禁（总 55%，实测 63.27%；`encryption.py` 60%，实测 88.13%）与 mypy 扩至 5 个核心模块（0 error）。全量测试 **2,145** 项。本版未重跑 LoCoMo 判分，最新全量复跑仍为 **75.78%**（75.83% 为 v6.8.8 差分协议最优）。Breaking 与升级说明详见 **[CHANGELOG.md](CHANGELOG.md)** 与 [docs/RELEASE_NOTES_v6.9.27.md](docs/RELEASE_NOTES_v6.9.27.md)。
- **v6.9.10 — bug 修复版：安装 + 静态分析 + 语义审查**（2026-12-12）。仓库从零安装（venv + 可编辑），以 ruff 严格规则 / mypy / bandit -lll / pip-audit、全量测试、三个端到端脚本与语义级代码审查全面清查。三处修复：(1) CLI `forget-run --days 0` 自 v6.9.2 起被 `_positive_int`（≥1）误拒，而 0 = 关闭冷却在核心与 MCP 层（`lo=0`）都合法 → 改用 `_non_negative_int`，负数仍拒绝；(2) `dashboard_3d_snapshot` 的 `link_limit` 用 SQL LIMIT 截全表前 N 行（rowid 序 ≈ 最早插入），而可见节点是最新 `node_limit` 条——超过上限后可见连线被静默丢弃 → 改为游标扫描、先按可见集过滤、凑满 `link_limit` 即停，保留 50k 行扫描护栏；(3) 删除 `knowledge_graph.find_path` 里脆弱的 `from queue import deque`（未文档化转手导出，遮蔽顶部 `collections.deque`）。新增 7 项契约，全量 **1895** 项（1884 passed / 11 skipped）。
- **v6.9.9 — 答案质量预演：确定性相对时间换算**（2026-12-10）。`resolve_relative_time()` 按片段 `[YYYY-MM-DD]` 锚点把 yesterday / last night / the day before yesterday / N days ago 换算成绝对日期（ISO + 英文长格式），**只追加不替换**原句——0 反转是构造性保证；重叠保护确保长表达式优先。497 问 A/B（确定性判官、无 LLM）：**+4 temporal 回收 / 0 反转**，代理 acc 6.6% → 7.4%——严格子串代理指标，**不是判官分**（最新判分仍为 75.83%）。存在性门实测 **0 触发**（抽取式最佳句与问句重叠不可能为 0）→ 保持默认关。runner 把 `category` 透传给 answerer（旧签名 TypeError 自动降级）；防泄漏契约改为「参数白名单 + 禁 gold 形参」。新增 26 项契约，全量 **1888** 项（1885 passed / 3 skipped）。产品默认行为不变。
- **v6.9.8 — 装配层对齐 + v6.9.6 归因修正**（2026-12-10）。纯文档/口径版，无代码变更。v6.9.6 的「装配层 28→36、dense 36→74」是在 `base_results=None` 协议下测得——底座占满预算、路由贡献 ≈0，74% 应归因 **dense + k60 底座**。对齐协议全池（1,977 问）：装配层 92.3% vs 纯底座 93.9%（整体 **−1.6pt**、多跳 −4pt）；k=90 打平。评测口径冻结为**纯底座 dense k=90**（整体 96.1%，逐桶 0 回退）；`mindforge-assembly` 保留为实验后端。教训入档：3 会话子集曾显示装配层 +4pt，全池复测符号反转——子集只用于选参，结论一律以全池为准。
- **v6.9.7 — 检索上限 II：k=90 帕累托点，反馈式二跳证伪**（2026-12-10）。全池（1,977 问，ctxwin=3，dense = fastembed bge-small-en-v1.5）：纯底座 **k=90** 达到 多跳 **84%** / 时序 97% / 开放域 81% / 单跳 100% / 对抗 100%——整体 **96.1%**，对照 v6.9.6 基线逐桶 0 回退；验收线（多跳 ≥80% / 时序 ≥90% / 开放域 ≥75%）全部达成。检索反馈式二跳**证伪**：fb0 == fb1（追加候选只能在预算余量内补位；留名额变体更差 79% → 74%）→ 开关保留、默认 0。修复真缺陷：`object.__new__` 构造的后端调 `search()` 曾抛 AttributeError。新增 16 项契约，全量 **1862** 项。
- **v6.9.6 — 检索上限 I：bench 接入 dense + 三路混合召回**（2026-12-10）。bench 后端新增 `embedding` 参数（fastembed = 本地 ONNX，BAAI/bge-small-en-v1.5，零 torch；fake = 确定性伪向量），`mindforge-bench run --embedding fastembed`；证据召回 harness 新增 `--backend mindforge-assembly`。全池 1,977 问实测：多跳全证据命中 28%（词法 k30）→ 52%（dense k30）→ **74%**（k60；归因已在 v6.9.8 修正），逐桶 0 回退。默认行为不变——dense 只在显式传入时启用。新增 10 项契约，全量 **1846** 项。
- **v6.9.5 — 全面 bug 审计：语义级 fuzz 清偿**（2026-12-09）。F1：单字符 token（"42"、"plan B"）不再被静默丢出 TF-IDF 索引——数值型事实查询实测 top-1 正确。F2：评测日期解析接受月份缩写并用真实日历校验（不再产出假 `2023-02-30` 锚点）。F3：`add/update/supersede` 时间参数接受 datetime/ISO 字符串，不再抛裸 `float()` 栈。审计面全绿：面级不变量 fuzz（6 轮 × 150 步随机操作）、MCP 90 工具 × 27 组对抗参数 = 0 异常、REST 全端点 0×5xx、加密/rekey/备份恢复/双时态往返。新增 16 项契约，全量 **1836** 项。
- **v6.9.4 — 打包完整性：dashboard 进入 wheel**（2026-12-09）。`mindforge.dashboard` 自 v6.8.0 起漏在 packages 列表外——pip 安装下 `/dashboard` 一律 404（源码安装正常）。修复，并加两类对账契约：全部常规 `mindforge.*` 子包必须出现在 packages 列表（以后漏打包 CI 直接红）、真实构建 wheel 必须包含 dashboard 模块。新增 6 项契约，全量 **1820** 项。
- **v6.9.3 — 三维可视化预览：看见记忆库正在工作**（2026-12-09）。`MindForge dashboard` 现在同时服务 `/dashboard/3d`：记忆是星点、`memory_links` 关联是连线、审计事件是涟漪脉冲。三维布局确定性计算——半径环 = 记忆层级（sensory 内环 → permanent 外环）、角度 = category 扇区 + id 哈希抖动、高度 = 重要性、点大小 = 访问次数；悬停显示预览/标签/访问数；拖拽旋转、滚轮缩放、双击复位、空闲自动旋转。"工作时"实时感：页面 2s 轮询审计事件增量，add / search / delete / evolve 实时点亮对应记忆节点，search 事件在顶部横幅显示查询词。零依赖 3D：Canvas 2D + 手写透视投影（不引 three.js/WebGL），与 2D 控制台同一套壳/数据分离与 textContent-only XSS 姿态，隐私模型与 `/api/dashboard` 完全一致。新增 11 项契约测试，全量 **1814** 项（1811 passed / 3 skipped）。默认行为不变。
- **v6.9.2 — 全面 bug 审计：消灭"静默错误结果"与"抛栈"**（2026-12-08）。SQLite 把负数 LIMIT 当成"不限"、负数 OFFSET 当成 0——`list --limit -5` 曾静默返回全部行并打印 `使用 --offset -5 查看更多`，`tags --top -5` 静默丢掉统计，`search --limit -3` 直接抛 ValueError 栈。126 处数值型 CLI 入口（`--limit/--offset/--top/--count/--days/--port` 等）统一在 argparse 边界校验，`--port` 限 1–65535。bench CLI 校验 `--k/--convs/--expand-context/--assembly-*`，缺 `--data`、缺判官 key、报告缺失/损坏一律改为可读错误 + 退出码 2；`mindforge-bench export` 拒绝写空提交（缺 `records`、报告或 `--questions` 损坏此前会静默写出 0 条预测且退出码 0）。`import_json` 对非对象 JSON、缺/非数组 `memories`、JSON 损坏显式报错（此前静默导入 0 条或抛 AttributeError）；REST 层 `limit/depth/min_cluster_size/max_nags/max_tokens` 统一走 `_safe_int` 夹取，MCP 去掉三处裸 `int(args.get("limit"))`，LLM/嵌入端点限定 http(s) 防 `file://` 误配。新增 44 项契约测试，全量 **1803** 项（1800 passed / 3 skipped）。正常输入下行为不变。
- **v6.9.1 — 文案诚实性：重排是启发式，不是神经 cross-encoder**（2026-12-08）。纯文档补丁，无行为变更。5 ms 的 "Cross-Encoder Rerank" 一直是零依赖多特征启发式（token / 短语 / n-gram / 词距先验）——`CrossEncoderReranker` 不加载任何 transformer 权重。表格改为 "+启发式重排"，并加脚注说明神经重排属于可选 `[embedding]` 路径、不在该表内；官网 / CLI / MCP / Facade 文案同步。同时合入 6.9.0 后的审计修正：`CITATION.cff` 同步 6.9.1、路线图覆盖 v6.4–v6.9、`BASELINE.md` 标注为 2026-12-03 冻结快照、`REPO_EXPOSURE` 刷新为 1,759 项 / 75.83%。打包复核：wheel 仅含 `mindforge/*` 与 `MindForge.py` 垫片；`import mindforge` 129 ms，不拉任何重型可选依赖。全量 1759 项。
- **v6.9.0 — 装配层：按桶路由检索 + LoCoMo-Refined 导出**（2026-12-08）。评测管线不再在 harness 里重写检索，而是按类别路由到既有产品能力：多跳 → `search_chain`（零 LLM 实体拆解）、时序 → 新增 `search_temporal`（bi-temporal `_fact_current` + 时间锚迭代）、开放域 → `search_broad`；单跳 / 对抗桶保持普通检索。底座候选原序全量保留，装配结果只填补剩余预算——0 回退是构造性的（初版全局按相关度重排实测会把时序证据挤出 top-K，1.0→0.0，已废弃）。修复 LoCoMo 时间锚长期失效的根因：`"1:56 pm on 8 May, 2023"` 这类日期被 `[:10]` 截断成不可解析字符串，`_parse_query_window` / `_normalize_temporal` 从未生效；`mindforge/bench/dates.py` 现统一解析为严格 ISO。新增 `mindforge-bench export --format locomo-refined`，输出官方 `{"qa_id": "conv-26#q0000", "predicted_answer": ...}` JSONL。三个 v6.8.8 错题池（276 条有金标证据，无 LLM）确定性证据召回：全证据 49.3% → **66.3%**（多跳 34.5→55.6、时序 74.4→84.1、开放域 50.0→67.3；47 增 / 0 退）。诚实边界：纯 k=60 底座在多跳仍更高（62.7%），合计领先 3.6pt——装配层是用按桶路由换回大部分加大 k 的收益，不是免费超过 k=60。本轮未重跑判分（环境无 LLM key），最新判分仍为 **75.83%**。33 项新契约，全量 1759 项。默认行为不变。
- **v6.8.8 — 拒答救援：相对时间换算**（2026-12-07）。错题结构显示：非对抗类的拒答全部是错题（j3 口径 128/128 条 <9——cat1-4 金标不存在 not mentioned），其中 73 条注释证据就在 top-30 检索内。病根是表达形而非证据缺失：片段用相对时间陈述事实（last night / for 3 years now / next Sunday），而每条片段自带 `[会话日期]` 前缀——v5 逐字存在性拒答门宁可拒答也不敢换算。`--refine-rescue` 只对非对抗类的拒答草稿触发（adversarial 金标就是拒答——358 条正确拒答由类别排除在构造上绝不触碰，不依赖提示词自觉），分派救援提示词：相对时间按片段日期换算、两片段日期相减得时长、对方说出的事实按内容归属。差分口径（仅对 128 条门控拒答在 rgate+rinfer 冻结预测之上重生成，双层重判）：j3 **75.03% → 75.83%**（1,506/1,986，**16 回收 / 0 反转**）；j2 72.21% → 73.01%（16 回收 / 0 反转）。反向风险在构造上为零——这 128 题起点全是 0 分。temporal 71.3% → 74.1%、open_domain 41.7% → 43.8%、multihop 49.3% → 49.6%；adversarial 359/446 一位未动。提示词迭代备注：两步法变体得分更低（+10 vs +16）被整体否决——只发一个提示词，只做全量差分。10 项新契约，全量 1726 项；默认行为不变。
- **v6.8.6 — LoCoMo 75% 达成：推断感知 refine**（2026-12-06）。74.57% 的错题结构显示最大可修簇：open_domain 推断形问题（would / might / could / likely / based on，gold 本身是推断）——v5 的逐字存在性拒答门对它们是结构性伤害（假拒答 45 题、证据在场 21 题）。`--refine-infer` 只对推断形且非时间形的问题触发（只看问题文本、无类别标签；全量覆盖 47/1,986：open_domain 41 / singlehop 3 / adversarial 3），并分派专用推断 refine 提示词——把「片段没有逐字说过」从拒答理由改为推断许可。差分口径（仅对推断门覆盖的 47 问用 shipped 实现离线重生成，其余 1,939 问 preds 不动，双层重判该 47 问）：j3 **74.57% → 75.03%**（1,490/1,986，**9 回收 / 0 反转**）——75% 达成，恰好补齐 9 题缺口；j2 71.60% → 72.21%（12 回收 / 0 反转）。open-domain 32.3% → 41.7%；adversarial 359/446 一分未动（0 反转——门在 adversarial 仅覆盖 3 问，健康拒答 10→10）。同一生成管道判分阶梯：58.4%（发布口径）→ 64.6% → 71.3% → 71.6% → 73.6% → 74.6% → **75.0%**。9 项新契约，全量 1716 项；默认行为不变。
- **v6.8.5 — LoCoMo 73.6% → 74.6% 终数：门控 refine 全量兑现**（2026-12-06）。纯文档收口版，无代码变更：v6.8.3 的问题形态门控（`--refine-gate`）全量 1,986 问跑完——j2 口径 71.30% → **71.60%**（+0.30pt），j3 日历等价口径重判同一 preds → **74.57%**。同 preds 对照 73.57% → 74.57%：门控 refine 的真实全量效应 **+1.0pt**，与冒烟完全一致。同一生成管道上的判分阶梯：58.4%（发布口径）→ 64.6% → 71.3% → 71.6% → 73.6% → **74.6%**——距 75% 仅 0.43pt（9 题）。逐类目终数：multi-hop 49.3%、temporal 71.3%、single-hop 86.0%、open-domain 32.3%、adversarial 80.5%（60 题回收 / 1 题反转，防线未动）。
- **v6.8.4 — LoCoMo 71.3% → 73.6%：日历等价判官**（2026-12-05）。temporal 缺口分解：judge-v2 下 105 题 temporal 错题里 79 题金标证据全在——其中 27 题 when 型问句的 gold 本身是模糊关系式表述（"the week before 6 July"），给出算术正确的绝对日期反被判错（实证："the Tuesday before 20 July" 答 "18 July" 是正确日历算术却被判错）。判官 v3（`--judge-prompt v3`）在 v2 判据上加一条日历等价规则：关系式 gold ≡ 换算正确的绝对日期，算错照常扣分。同一 v5@k30 preds 全量重判 1,986 问：**71.30% → 73.57%**（+2.26pt），46 题回收 / **0 题反转**，adversarial 防线分毫未动（78.9%，0 反转）。结构化日期表（`--date-table`，上下文前置会话日期+星期锚）冒烟证伪：-2.0pt——机制把答案推向精确绝对日期而 27 题 gold 是关系式，证实 temporal 缺口在判分口径、不在生成侧。门控自校 refine 于 v6.8.3 发布（`--refine-gate`，问题形态门控：仅枚举形问题、时间形排除；冒烟 71.4→72.4%，multi-hop +9.4pt、temporal 伤害区归零；全量终数 v6.8.5 收口：j2 口径 71.60%（+0.30），j3 口径 74.57%——门控 refine 真实效应 +1.0，与冒烟一致）。全仓 bug 级 lint 归零：清偿 12 处真缺陷（from-import 遮蔽导致降级警告静默从未生效、闭包晚绑定、无效果死循环体等）。15 项新契约，全量 1707 项；默认行为不变。
- **v6.8.2 — LoCoMo 58.4% → 64.6%：生成侧提示词 + 检索 k 网格**（2026-12-05）。六个提示词版本、两种上下文选择策略、两版答案核验 pass 全部在全量 1,986 问上实测，四个方向三个被证伪并如实记录。v5 提示词（temporal 强制绝对日期换算 + 严格范围）是第一个净增益：k=10 达 60.5%（temporal 40.2%→52.6%）。k 网格：k=20 63.0%，k=30 **64.6%**（+6.2pt vs 58.4% 发布口径；multi-hop 12.1%→30.5%、temporal 40.2%→59.2%、single-hop 66.3%→74.3%、open-domain 13.5%→24.0%；adversarial 95.3%→80.5%——积极作答的既有代价）。证据召回 harness 新增 `--strategy`（topk/groupdiv/hybrid）：同 k 下多样性选择无净收益——证伪；全证据命中上限 k=30 达 **85.7%**（真类目 91-98%），剩余缺口在生成与判分侧（近失池、adversarial 协议张力、日期算术）。`--verify` 答案核验 pass 两版证伪（陷阱与推算在片段层不可分）；语义等价判官（`--judge-prompt v2`，独立报告口径）实测回收近失池：同一管道 **71.3%**（single-hop 83.2%、multi-hop 42.9%、temporal 67.3%）；无门控自校 pass 证伪（temporal -8.1pt）。12 项新契约，全量 1692 项；默认行为不变（v1 + k=5 保持 58.4% 口径可复现）。
- **v6.8.1 — 评测正确性修复：类别映射勘误 + 复现链路对齐**（2026-12-04）。修正 LoCoMo 类别映射 1↔2 写反（1→multihop(282)、2→temporal(321)；双重核对：cat1 的 95% 金标证据跨 ≥2 session、cat2 的 82% 为时间问句——总分不变，类别归位）。打通 `MindForge-bench` 到 58.4% 全量口径的复现链路：LoCoMo 条目透传 `turn_metas`、backends 打坐标 tags、runner 算组级时间锚、CLI 新增 `--expand-context`（旧协议第三方后端 TypeError 自动降级）。新增无 LLM 确定性证据召回 harness：判官分检索硬上限随 k 从 71.9%（k=5）升至 83.6%（k=20）——75% 理论可达，缺口大头在生成侧（327 例假拒答、相对日期换算）；全量评测脚本新增 `--gen-prompt v2`（先通读全部片段/列举强制穷举/时间两步换算），默认 v1 保持 58.4% 口径可复现。8 项新契约，全量 1680 项；默认行为不变。

- **v6.8.0 — 让记忆看得见：本地仪表盘 + 一条命令接入**（2026-12-04）。新增 `MindForge dashboard`：由 REST API 服务的本地只读 Web 控制台——统计卡片、层次/隐私/分类分布、高频标签、最近记忆与搜索，自包含单页零依赖（无 CDN、无构建步骤）。纵深防御：数据/外壳分离（外壳不含任何记忆数据，数据全部经 `_check_auth`）、仅 `textContent` 渲染 + 严格 CSP（`default-src 'none'`）、actor 隐私过滤与 list/search 完全一致、加密库预览仅进程内解密。新增 `MindForge integrate`：打印 MCP / LangGraph / CrewAI / Python / REST / CLI 可复制接入片段，入口名与真实包逐一核对。安全清扫：6 处明文导出路径从全局可读收紧到 0600（agent/Excel/CSV/Markdown/Obsidian/CLI JSON·HTML·XML）。30 项新契约，全量 1672 项；默认行为不变。

- **v6.7.11 — 安全审计复核收口 + 只读最小权限**（2026-12-02）。对照当前源码逐条复核外部审计点名（唯一高危 SSRF 项确为误报：metadata.google.internal 在 webhook 拒绝黑名单；硬编码"密钥"均为测试假口令；base64/Δimp 非混淆）。清偿剩余两项低级别建议：新增 `MINDFORGE_READONLY=1` 只读模式（REST 拒一切写、MCP 只读白名单 fail-closed），便于给不可信 Agent 发最小权限 token；dsh 插件依赖改精确版本并与已入库 lockfile 同步。5 项新契约，全量 1642 项；默认行为不变。

- **v6.7.10 — 「60 秒正反馈」版本**（2026-12-02）。新增 `MindForge demo`：一条命令在临时库跑两个独立进程，教一句话→退出→新进程召回（约 2 秒、零依赖模式、不碰真实库）。README 中英第一屏改为 `pip install mindforge-memory && MindForge demo` + 硬实力数字条（2385 项测试 · 10 万条 p50 3.0ms · 单文件 98MB），不以下载量为卖点。4 项新契约，全量 1637 项。

- **v6.7.9 — 主张人话化 + 主张审计抓出真 bug**（2026-12-02）。价值主张压成一句可复述的人话：「你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你。」对着这句主张审计代码，抓到真 bug：被 supersede / 冲突 reconcile 关窗的已作废事实仍被 search 当现状召回。修复：`_fact_current` 在结果构建点与补盲点统一过滤；as-of 历史（`valid_at`）、版本与审计不受影响。7 项新契约，全量 1633 项；ruff F/E9/B/PLE 深扫归零（8 处 zip strict 加固、2 处常量 getattr、13 处未用循环变量清偿）。

- **v6.7.8 — 「被看见」版本**（2026-12-02）。功能代码零变更：双语 README 钩子重写、真实 CLI 演示 GIF（`docs/assets/demo.gif`，`scripts/make_demo_gif.py` 可再生成）、可复现合同编号查询案例（**top-1 命中 50/50，p50 2.52ms**，`examples/contract_lookup_demo.py`）、英文首发套件（[LAUNCH.md](LAUNCH.md)）、统一口径评测页与诚实短板清单（[docs/BENCHMARKS.md](docs/BENCHMARKS.md)）。

v6.1.3 – v6.4.9 连发（2026-11-01 → 11-11，两日内四发），由 **1258 项测试**（1257 通过 + 1 环境性跳过）护航。

- **v6.4.9 — 千万字毫秒级：FTS5 高频短语评分剪枝**（2026-11-11）。收割 v6.4.8 账本上如实记录的最后一块瓶颈。根因（30k 分路计时）：trigram 分词下全库高频短语（模板语料的「陈述性记忆」）匹配全部行——bm25 全匹配行评分 50.5ms/查询，是 100k 混合查询延迟的主要剩余构成。修复：查询侧 df 预剪枝（与 TF-IDF max_df 对称）——短语 df 上界 = min(其全部 trigram df)（短语匹配行 ⊆ 每个 trigram 行集交集），超库容 5% 剔除；全被剔除时保留上界最小的一个。df 由进程内缓存供给（max(rowid) 失效标记，覆盖 add/update；硬删使 df 偏大=剪枝更保守）——**两个真坑：fts5vocab 是流式虚拟表，逐 term 点查与 IN 批查都触发全表扫（combined 曾 17→45ms 回退，缓存后 17.8ms）**。另：病态回退时跳过 FTS5 路（无区分度信号）。干净环境 100k 复测：病态 122→**0.4ms**（−99.7%）、混合 134.9→**3.0ms**（−98%），千万字库全查询类型毫秒级。AI 味注释治理（论文化 docstring 压回工程师人话）。新增 5 项守卫。

- **v6.4.8 — 病态查询 O(N) 消灭 + 索引失明深坑修复**（2026-11-11）。比 v6.4.6 压测挖到更深的两层：① 全库词查询触发回退分支遍历**全部**倒排链（O(N×查询维)——100k 实测 p50 209ms），且 0.5×N 阈值仍放半库词链进 active；② **TF-IDF 词表自 v6.4.6 起锁死在前 5 条文档**——此后所有增量 add 以空向量入索引（TF-IDF 路实际半瘫痪，既往延迟数字由 FTS5/fuzzy 扛着）。六刀修复：max_df 0.5×N→**0.05×N**；回退改「**最短链优先**」（≤3 维+单链截断 5000，islice）；fuzzy 候选 SQL 预算 2000 + 精确子串命中优先排序；fuzzy 门控（仅 TF-IDF 零命中时兜底——真正的拼写纠错场景；加密模式不受影响）；`incremental_fit()` 增量词表生长（旧向量不回算——新词在旧文档 tf=0 无分量贡献，数学安全）；空查询回退信号复位。30k 复现：病态稳态 3825→**4.0ms**（−99.9%）、混合管线 1607→1.2ms、fuzzy 单路 −93%。100k 复测：病态 −44%，全部数字自此为真·全管线实测。剩余瓶颈如实记录：FTS5 高频短语评分（v6.5 刀位）。新增可观测量 `_last_traversed` + 确定性预算契约。新增 9 项守卫（`tests/test_v648_fixes.py`）。

- **v6.4.6 — 规模验证与检索基准**（2026-11-10）。首次 100,000 条压测：add 吞吐 ~600 条/s（线性）、db ~98MB、TF-IDF 降级模式内存峰值 ~700MB、查询 p50 7.4ms（稀有词锚，较修复前 −92%）/ 143ms（真实感混合）；病态全库词查询 421→218ms（−48%）。压测发现真瓶颈并修复：中文长查询 p50 曾 421ms——profile 定位低 IDF 常见词的倒排链全量遍历退化，修复为两层剪枝（eps 相对阈值 + 标准 IR max_df 停用词）+ heapq.nlargest；合成模板数据的全库词病态查询如实记录为已知 O(N) 特性（非缺陷），真实查询实测不受影响（30k 对照：混合 43ms vs 病态 86ms）。可复现基准入仓（`benchmarks/scale_bench.py`、`quality_bench.py`）：needle Recall@1 = 1.0 / MRR = 1.0、干扰零误召回。完整 LLM 判官基准（LoCoMo/LongMemEval）已留接口未跑（需外部 LLM API key，下版议题）。新增 7 项守卫。
- **v6.4.5 — 审计驱动修复**（2026-11-10；6.4.4 经维护者决策跳过）。两类「文档-代码反向不一致」——v6.4.3 修的是「宣称了没做」，本版修的是「做了没跟上」：`connectors.py` 对外请求 UA 硬编码 `MindForge-Connector/5.8.9`，5.8.9 时代起一直向目标站点谎报版本（`event_bus.py` v5.6.8 修过同款病，此处漏网）——改为动态引用版本唯一真值。官网「核心模块」数过时（正文 17 / 统计卡 15 / 实测 31）——统一修正为实测 31；MCP 工具数 87 实测精确，不动。审计存档（非缺陷）：WAL auto-checkpoint 在 daemon 级负载下验证健康——四轮 × 400 次混合操作 WAL 稳定收敛 ~4.1MB（默认 1000 页阈值）无无限膨胀，TRUNCATE 归零。新增 5 项守卫（`tests/test_v645_fixes.py`）。
- **v6.4.3 — 文档-代码一致性修复**（2026-11-10）。发版前全仓审计发现：v6.4.2 宣称的五刀第一刀「WAL + `synchronous=NORMAL`」**从未落地**——`_get_conn()` 只设了 `journal_mode=WAL`（v5.5.7 起即有），`synchronous` 维持 SQLite 默认 FULL。实测 2.1× 的检索收益**真实、但由其余四刀独立扛下**——数字真实、归因失真。本版补齐：WAL 分支加 `PRAGMA synchronous=NORMAL`（per-connection、跨线程生效；网络 FS 降级 DELETE 分支维持 FULL 从严）。SSD 同机 A/B（400 条 / 4.7 万字，各 3 轮中位）：search p50 1.8→1.8ms——**无统计显著差异**（fsync 本机 ~0.1ms 量级），收益面在慢盘 / 高 IO 容器；更核心的是兑现语义：v6.4.2 文档声明的掉电窗口（未 checkpoint 的访问计数 / search 审计可能丢、进程崩溃不丢事务、合规审计仍即时落盘）自此真实成立。新增 4 项守卫测试（`tests/test_v643_fixes.py`）。
- **v6.4.2 — 万字级延迟再压 2 倍**（2026-11-09）。同机 A/B 实测（400 条 / 4.7 万字，各 3 轮取中位）：**search p50 6.3→3.0ms（2.1×）、p95 11.7→4.2ms（2.8×）**；2.4 万字库 p50 2.5ms，快态 1.8ms；add 全程无退化。五刀：WAL + `synchronous=NORMAL`（commit 免逐次 fsync）、枚举降级 memo、行反序列化列集合复用、首访访问计数挂账 + search 尾单事务批量落库、search 审计 INSERT 合并进同一 commit。v5.6.3 节流契约与 v5.5.4 recently_accessed 语义由 23 项契约测试钉住全绿；合规类审计仍即时落盘。*（勘误：其中 synchronous=NORMAL 一刀实际在 v6.4.3 落地，见上条。）*
- **v6.4.1 — 百万字毫秒级检索**（2026-11-09）。规模化基准（8000 条 / 98.7 万字）揪出 fuzzy 兜底长尾（search p95 881ms）——SequenceMatcher 数学剪枝 + SQLite 层候选集预筛，**p95 881→30.7ms（28×）**，add p50 2.6ms 万条不退化。`scripts/bench_scale.py` + CI 规模守卫。
- **v6.3.5 — 记忆压缩与自适应上下文**（2026-11-07）。两项新能力：MemoryCompressor 聚类近重复记忆（TF-IDF 余弦）并替换为可检索的摘要，`decompress` 一步还原——已压缩源在全部检索路径不再独立出现；STRICT 隐私记忆永不参与。AdaptiveContextEngine 按会话查询模式动态调整相关度阈值（探索模式降低、聚焦模式升高、恒有界）。门面方法 + CLI 四命令（`compress` / `compress-list` / `decompress` / `adaptive-search`）。同版修复压缩写路径草稿的五项集成缺陷（裸 SQL 绕过 FTS/嵌入/审计，含加密库明文直插安全缺陷）与关键词检索除零。
- **v6.3.2 — 可解释性全接口对齐**（2026-11-06）。检索得分分解从 CLI/Python 门面扩展到全部三层接口：MCP `memory_search` 新增 `explain` 参数、REST `/api/search` 支持 `?explain=1`——每条结果的四路召回分、胜出路径、融合明细随处可得；不请求时零开销且响应与旧版逐字节一致。
- **v6.3.1 — 加密系统升级：scrypt KDF**（2026-11-06）。默认密钥派生从 PBKDF2 升级为 scrypt（N=2^16, r=8, p=1，64 MiB 内存墙）：GPU/ASIC 无法再并行离线暴破，单次派生约 0.3s。新密钥文件与加密导出默认 scrypt；全部历史密钥文件（PBKDF2 600k / 60k / 极旧格式）解密兼容不变，`rekey` 一步迁移存量库。同版修复 P0：门面 `rekey()` 自 v5.8.13 起因死导入路径不可用；cryptography 升至 ≥50.0.2。
- **v6.3.0 — 检索可解释性**（`search --explain`）。混合检索不再是黑盒：每条结果可携带完整得分分解——四条召回路（TF-IDF / FTS5 / 模糊 / 向量）各自的原始分、胜出路径、文本+向量双命中时的融合权重。调试「这条记忆为什么排第一」「那条为什么没召回」，直接看数据。关闭 explain 时热路径零开销。
- **v6.2.0 — 增长治理与可复现基准**。审计日志装上刹车：搜索审计 60 秒去抖（合规类事件不采样不裁剪）、`audit-prune` 裁剪命令、doctor 第 7 项增长检查。同时收编 `benchmarks/repro_benchmark.py`——那套杀死「加密写入更快」基准伪影的方法学：同 N 交替对照、每类查询 50 轮 P50/P95 分位、8 线程并发压测、孤儿修复验证。
- **v6.1.3 — 数据完整性自愈**。GDPR 擦除覆盖派生数据：嵌入、笔记、复习计划、演变历史与图谱关系（此前五张表在「被遗忘权」行使后残留）。`doctor` 新增孤儿数据检测与一键修复（`--fix`），清理历史级联删除留下的失效引用与孤儿行，`dry_run` 可先评估影响面。
- **v6.1.1 — 跟进闭环**。记忆不再只等着被查——到点主动催办。跟进事项支持自动触发提醒（MCP 工具增至 87 个）。

## 核心特性

*下文括号中的版本号表示该能力首次落地的版本；当前版本请看页面顶部徽章。*

**v6.0.0 — 多 Agent 空间与 6G 预览（2026-10-31）**

- **多 Agent 记忆空间** — 三级角色（owner / editor / reader）的共享空间、last-write-wins
  冲突仲裁，以及 PRIVATE / STRICT 隐私护栏。本版由实验性能力升级为正式支持能力，
  通过 `multi_agent` facade、CLI `space-*`、MCP `space_*` 与 v6 端口注册表
  （状态 `AVAILABLE`）对外提供。
- **6G AI 记忆预览** — 预览端口的四项能力均由占位实现补全为可用功能：与稳定库并行的
  Preview Channel（独立 SQLite 预览库，不污染主库）、上下文蒸馏（`distill_context`
  按 HIGH / MEDIUM / LOW 分层并施加 Token 预算）、增量索引统计（写入即索引，提供近实时
  召回指标）、单记忆时间线（版本历史 + 演变记录 + 审计足迹）。通过 CLI `preview-*`、
  REST `/api/preview/*`、MCP `preview_*` 对外提供。
- **Agent 工作流工具集** — 八项覆盖记忆全生命周期的能力：对话历史导入（冷启动）、
  时间线可视化、可分享技能包、记忆演变、按结果学习、跨模型迁移的记忆护照、
  可解释的有原则遗忘，以及跟进事项闭环。八项能力在 CLI、REST、MCP 三层接口上保持一致暴露。
- **v6 端口注册表** — `v6_status()` 报告各项能力的就绪状态，`v6_port(capability)`
  按能力注入可直接使用的实例（多 Agent 适配器或记忆预览），使调用方依赖端口而非具体模块。

**检索**

- **六路混合检索** — 向量、FTS5、TF-IDF、模糊、时间锚定与知识图谱邻接，融合为单一排序结果。单路 `mf.search` 前四路仍采用逐路最大分数融合（max-score）保持不变；多视角扩展入口 **`search_broad` / `search_enhanced` 自 v6.9.28 起默认标准 RRF 融合**（`rrf_k=60.0`，参数/`MINDFORGE_FUSION_STRATEGY`/`MemoryConfig` 可切 `legacy`；RRF 模式下 `relevance_score` 量纲约 0.016–0.05）。**第 5–6 路合并方式不同（`mindforge/core/query.py`）**：第 5 路 **temporal 混排进主排序**（时间窗口命中写入 `score_map`，仅当分数更高时覆盖既有分）；第 6 路 **graph 仅在尾部补位**（只在前四路结果不足 `max_results` 时追加，绝不挤掉四路既有命中）。降级矩阵：加密库跳过 temporal（密文不可 SQL 匹配；KG 实体为明文故 graph 路仍可在加密库运行，KG 为空或实体未命中时 graph 返回空），无时间锚时 temporal 退化为绝对日期匹配。加密库 fuzzy 候选按 `created_at DESC` 优先取新记忆、超上限明确提示截断，v6.9.28 起可由 DEK 派生 HMAC 盲索引（`memory_blind_index`）在窗口截断时召回窗口外老记忆（`MINDFORGE_BLIND_INDEX=0` 关闭）；向量暴力扫描排序确定化并改为流式分块 + O(top_k) 有界堆（取消默认 10 万条硬顶）。
- **知识图谱** — 自动实体与关系提取、路径查找、关联推理召回。
- **加权召回** — 覆盖率、重要度、访问频次、时间衰减多因子打分，而非单纯的相似度排序。

**记忆生命周期**

- **四层记忆** — 感官缓冲、短期、长期与永久四层，艾宾浩斯衰减 + 显式巩固。巩固**没有后台自动调度器**：`MemoryConfig.auto_consolidate` / `consolidate_interval_hours` 目前为未接线的遗留旋钮（对「自动定时调度」语义已废弃，勿依赖其自动触发），需显式调用 `m.consolidate()`（或对应 CLI/MCP 入口）执行巩固。
- **冲突检测** — 反义词对、属性值不一致、时间线冲突三类检测，并自动衰减。
- **技能抽取** — 从记忆聚类中沉淀可复用的槽位、步骤与触发词。

**隐私与安全**

- **隐私引擎** — 四级隔离（PUBLIC / INTERNAL / PRIVATE / STRICT），细粒度访问控制。
- **落盘加密** — AES-256-GCM + scrypt 默认密钥派生（PBKDF2-SHA256 仅历史密钥/密文兼容）。
- **加密导出 / 导入** — `export-json --password` 与 `import-json --password` 生成加密备份，文件泄露也无法读取（v5.7.3 新增）。

**集成**

- **本地仪表盘（v6.8.0 新增，v6.9.4 修复 wheel 打包缺失）** — `MindForge dashboard` 打开只读 Web 控制台：统计卡片、分布图、标签、最近记忆与搜索。自包含单页，零依赖，无构建步骤。v6.9.3 起同时服务 `/dashboard/3d` —— 记忆库的零依赖 3D 实时视图（星点 = 记忆、连线 = 关联、涟漪 = 审计事件）。
- **一条命令接入（v6.8.0 新增）** — `MindForge integrate --target mcp` 打印 MCP / LangGraph / CrewAI / Python / REST / CLI 可复制接入片段。
- **MCP Server** — 90 个工具，可直接接入 Claude Code、OpenClaw 或任意 MCP 客户端。
- **联邦记忆** — 联邦协议与本地队列，含信任等级、ACL 与冲突解决；传输由宿主应用提供。
- **REST API** — 面向非 Python 应用的标准 HTTP 接口。
- **CLI** — 200+ 命令，支持 bash / zsh / fish 自动补全。
- **多后端 Embedding** — sentence-transformers、OpenAI、Ollama 或自定义 HTTP 端点。

## 系统架构

```
┌──────────────────────────────────────────────────────┐
│  认知层  人格引擎 · 知识图谱 · 记忆演化 · 联邦记忆    │
├──────────────────────────────────────────────────────┤
│  功能层  召回引擎 · 混合检索 · 意图路由 · 冲突检测    │
│          技能抽取 · 会话焦点                           │
├──────────────────────────────────────────────────────┤
│  核心层  存储 (SQLite+FTS5) · 索引 · 加密 · 查询     │
├──────────────────────────────────────────────────────┤
│  适配层  OpenClaw · Claude Code · MCP · REST · CLI   │
└──────────────────────────────────────────────────────┘
```

### 四层记忆模型

| 层级 | 保留时长 | 容量 | 用途 |
|------|----------|------|------|
| 感官记忆 | 秒~分钟 | ~50 条 | 输入缓冲，噪声过滤 |
| 短期记忆 | 小时~天 | ~100 条 | 工作记忆，当前会话 |
| 长期记忆 | 周~月 | 无上限 | 已巩固的语义记忆 |
| 永久记忆 | 永久 | 无上限 | 核心知识、偏好、关键经验 |

高价值条目通过巩固机制随时间强化，低价值条目自然衰减。

## 性能基准

测试环境：i7-12700H / 32GB RAM / NVMe SSD / Python 3.12 / SQLite WAL 模式。

| 操作 | 1K 条 | 10K 条 | 100K 条 |
|------|-------|--------|---------|
| 写入（明文） | 0.3 ms | 0.5 ms | 0.9 ms |
| 写入（加密） | 0.8 ms | 1.2 ms | 2.1 ms |
| TF-IDF 检索 P50 | 4 ms | 12 ms | 38 ms |
| FTS5 检索 P50 | 0.4 ms | 0.9 ms | 3.2 ms |
| Cross-Encoder 风格启发式重排 P50 | 5 ms | 15 ms | 45 ms |
| 巩固 100 条 | 45 ms | 120 ms | 580 ms |

检索精度（500 条多领域记忆，50 条标注查询）：

| 指标 | TF-IDF | +FTS5+Fuzzy | +启发式重排 | +查询扩展+向量 |
|------|--------|-------------|----------------|---------------|
| MRR@10 | 0.62 | 0.71 | **0.82** | **0.85** |
| NDCG@10 | 0.60 | 0.69 | **0.80** | **0.84** |
| Recall@10 | 0.70 | 0.80 | **0.88** | **0.92** |

*注：这里的重排是零依赖的多特征启发式（token 重叠、短语/n-gram 命中、词距、类别与重要性先验），**不加载任何神经网络 cross-encoder**。5 ms 是这套启发式的成本，不是 transformer 模型的成本；神经重排属于可选 `[embedding]` 路径，未计入本表。*

## 集成方式

**Claude Code**

```python
from mindforge.adapters import ClaudeCodeAdapter

adapter = ClaudeCodeAdapter.from_env()
adapter.remember("用户偏好简洁代码风格", ["preferences"])
context = adapter.get_context("数据库优化")
```

**MCP Server**

```bash
MindForge-mcp --db-path ./data/memory.db
```

**REST API**

```bash
MindForge serve --api --port 9000
# GET  /api/memories
# POST /api/memories
# GET  /api/search?q=...
# GET  /api/stats
```

**OpenClaw**

```yaml
memory:
  adapter: MindForge
  adapter_config:
    db_path: ~/.MindForge/data/store/memory.db
    encrypted: true
# 注意：auto_consolidate 是未接线的遗留旋钮（无后台调度器），
# 请显式调用 consolidate() 执行巩固。
```

## 安全说明

- **加密数据库**：存在密钥文件时，需设置 `MINDFORGE_PASSWORD` 以便进程解锁存储。dsh-mindforge 桥接及一切非交互集成（MCP / daemon / REST API / 脚本）访问加密存储时均需该变量。v6.9.27 起 **MCP**（`MindForge-mcp`，另有可选 `--password` 参数——优先级低于环境变量 `MINDFORGE_PASSWORD`）与 **`MindForge daemon`** 同样支持通过 `MINDFORGE_PASSWORD` 解锁加密库；**未提供密码时 fail-closed 拒绝启动（退出码非 0），绝不会把加密库当明文库打开**。共享主机上避免在命令行参数明文传密码（进程列表可见）。换钥与 `.rekey-tmp` 恢复见 [docs/RUNBOOK_KEY_RECOVERY.md](docs/RUNBOOK_KEY_RECOVERY.md)；v6.9.28 起新增可选恢复密钥托管找回遗忘口令（默认不开启，需提前创建 escrow 并持有 `MFREC1-` 恢复密钥）：[docs/RUNBOOK_RECOVERY_KEY.md](docs/RUNBOOK_RECOVERY_KEY.md)。
- **API 认证**：使用 `MINDFORGE_API_KEY` 配合 `Authorization: Bearer <token>`（`hmac.compare_digest` 常量时间比较）。**`MINDFORGE_ALLOW_NOAUTH` 默认为 `0`**：未配置 API key 时请求一律返回 **401**（fail-closed），即使绑定在 `127.0.0.1` 也一样，除非显式设置 `MINDFORGE_ALLOW_NOAUTH=1`（仅限单用户本机）。`anonymous` **不是**绕过 401 的匿名通行身份——它只是请求已通过认证门（或显式本机 noauth 模式）之后由 `_extract_actor()` 产生的受限身份，仅能访问 PUBLIC 记忆。全部读写路径携带操作者身份用于授权与审计。v6.9.27 起 API 增加 Host/Origin 校验（防 DNS rebinding 与跨站请求）、无有效 Bearer 的写请求显式非 JSON `Content-Type` 返回 **415**，`/api/meta/report` 与 `/api/meta/privacy` 需 `MINDFORGE_ADMIN_KEY`（`/api/stats` 与 `/api/gdpr/*` 仍限无 API key 的本机管理员上下文访问）。详见 [docs/REST_API.md](docs/REST_API.md) 与 [docs/DEPLOYMENT_SECURITY.md](docs/DEPLOYMENT_SECURITY.md)。
- **日志脱敏**：访问日志剥离搜索词与记忆 ID。
- **升级提示**：v5.5.7 已移除实验性 HMAC-XOR 降级加密路径。曾启用该开关创建的密文无法再解密，升级前请先备份数据库。

完整安全策略与威胁模型见 [SECURITY.md](SECURITY.md)。

## 路线图

- [x] **v6.0** — 多 Agent 记忆空间与 6G AI 记忆预览均由实验性端口升级为正式支持能力，并同步落地八项 Agent 工作流功能（2026-10-31 发布）
- [x] **v6.1 – v6.3** — 信任与质量：检索可解释性（`search --explain`）、doctor 数据自愈、GDPR 全量擦除、审计增长治理、可复现基准（2026-11-05 发布）
- [x] **v6.4 – v6.9** — 度量与发版工程：搜索 p50 降至 3.0 ms（v6.4.9）、六路检索与 GDPR/安全修复包（v6.6.0）、标准化 `mindforge.bench` 套件（v6.7.0）、本地 dashboard 与一键集成（v6.8.0）、LoCoMo 判分阶梯 58.4% → 75.83% 差分最优（含拒答救援，v6.8.2–v6.8.8；最新全量复跑 75.78%），以及带 `locomo-refined` 导出的 v6.9.0 评测装配层（2026-12-08 发布）
- [ ] **v7.0** — 判官 90% 冲刺（诚实分阶段）：v6.10 检索上限（bench 接入 embedding 路径、chain 二跳、k/预算扫描——全部可无 LLM key 验证）、v6.11 答案质量（相对时间 prompt、开放域生成式 answerer、对抗桶存在性门校准）、v7.0 全量重判；可行性测算与逐桶错题预算见 [docs/V7_ROADMAP.md](docs/V7_ROADMAP.md)
- [ ] 向量数据库后端（Qdrant / Chroma）
- [x] Web UI 仪表盘（v6.8.0 落地，3D 实时视图于 v6.9.3 落地）
- [x] 插件生态（v1 插件 SDK 与 registry 于 v6.9.25 落地初版，见 [docs/PLUGIN_SDK.md](docs/PLUGIN_SDK.md)）

## 文档

- [完整文档](docs/) · [更新日志](CHANGELOG.md)（最新权威发版记录）
- [REST API 参考（67 分发点）](docs/REST_API.md) · [MCP 工具参考（90 工具）](docs/MCP_TOOLS.md)
- [密钥找回与恢复 Runbook](docs/RUNBOOK_KEY_RECOVERY.md) · [备份与恢复](docs/BACKUP_AND_RESTORE.md) · [升级与迁移](docs/UPGRADE_AND_MIGRATION.md) · [故障排查](docs/TROUBLESHOOTING.md)
- [安全策略与威胁模型](SECURITY.md) · [部署安全指南](docs/DEPLOYMENT_SECURITY.md) · [GDPR 工具包](docs/GDPR.md)
- [v6.9.28 发布说明](docs/RELEASE_NOTES_v6.9.28.md) · [架构 ADR-002：分层与端口](docs/ADR-002-layering-and-ports.md) · [记忆可携带权](docs/MEMORY_PORTABILITY.md) · [插件 SDK](docs/PLUGIN_SDK.md)
- [评测与对标——诚实版](docs/BENCHMARKS.md)
- [首发套件（英文首发文案与清单）](LAUNCH.md)
- [贡献指南](CONTRIBUTING.md)

## 关于作者

独立维护者，专注构建面向 AI Agent 的**开源记忆基础设施**——让 AI 像人一样记忆、遗忘、检索知识。

研究方向：Agent 记忆架构 · 本地优先基础设施（不锁定云服务） · 隐私保护 AI（加密、访问控制、端侧数据） · 混合检索（向量 + 词法 + 图 + 模糊）。

技术栈：`Python 核心` · `TypeScript 客户端插件` · `SQLite` · `Python 标准库 http.server（本地 REST）` · `MCP` · `Embeddings` · `知识图谱`

官方插件：[dsh-mindforge](https://github.com/opok-ops/dsh-mindforge) — DeepSeek Harness 的加密记忆桥接。

## 许可证

[MIT](LICENSE) — Copyright (c) 2026 MindForge Project。如果 MindForge 对你有用，欢迎在 GitHub 上点亮 Star，这会让项目保持活跃与可见。
