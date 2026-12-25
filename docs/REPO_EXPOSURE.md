# 仓库曝光清单 / Repo Exposure Checklist

> ⚠️ **历史运营快照（非当前实时执行指令）**：本文主体制定于 v6.8.0–v6.9.9 阶段（§7 明确标注 v6.9.9 资产快照）。文中的打勾状态、排期窗口（如「2026-12-08 首发」）、PR 进度与测试数均为**当时快照**。当前版本真值以 `mindforge/core/version.py` 与 `CHANGELOG.md` 为准，测试数以当前 CI 实测（2,048+ 基线）为准，LoCoMo 最新全量判分口径以 [BENCHMARKS.md](BENCHMARKS.md) 与 README 为准。

> 目标：让「搜 agent memory 的人」在 5 分钟内找到 MindForge，并在 60 秒内
> 得到正反馈（`pip install mindforge-memory && MindForge demo`）。
> 本清单只列仓库与 GitHub 站内可操作项；站外渠道见 [LAUNCH.md](../LAUNCH.md)。
> 维护规则：每完成一项打勾；数字过期即更新（过期文案比没有文案更伤可信度）。

## 1. GitHub 仓库设置（Settings，5 分钟）

- [ ] **About 描述**（仓库首页右上角 ⚙️）：
  `Lifelong memory for AI agents in one local SQLite file — encrypted at rest, millisecond recall, no cloud. MCP/CLI/REST.`
- [ ] **Website**：`https://opok-ops.github.io/MindForge/`
- [ ] **Topics**（搜索流量的核心，建议 15 个满额）：
  `ai`, `agent`, `memory`, `agent-memory`, `llm`, `mcp`, `model-context-protocol`,
  `sqlite`, `knowledge-graph`, `rag`, `embeddings`, `local-first`, `privacy`,
  `python`, `claude`
  - 对照同类项目（mem0 / letta / zep）的高流量 topic 取并集；
  - `model-context-protocol` 与 `mcp` 两个都挂——两种搜索习惯都覆盖。
- [ ] **Social preview**：已提交 `.github/social-preview.png`（Settings → General → Social preview 上传同一张，GitHub 不会自动读取仓库内文件）。
- [ ] **Releases**：打 tag `v6.8.0` 后确认 release.yml 生成了 Latest（含 CHANGELOG 正文与 demo GIF）。
- [ ] **Discussions**：开启，分类建议 `announcements / q-a / ideas / show-and-tell`。
- [ ] **Pinned**：置顶本仓库 + dsh-mindforge 插件仓库。

## 2. 社区健康文件（已具备 / Community standards 全绿）

- [x] README（双语、硬数字、60 秒 demo）
- [x] LICENSE (MIT)
- [x] CONTRIBUTING.md
- [x] SECURITY.md（含私密披露渠道）
- [x] CODE_OF_CONDUCT.md
- [x] CITATION.cff（GitHub 侧栏出现 "Cite this repository"）
- [x] .github/FUNDING.yml（Sponsor 侧栏：抖音/小红书）
- [x] .github/ISSUE_TEMPLATE（bug / feature / config，安全类引导到私密渠道）
- [x] .github/pull_request_template.md
- [x] .github/dependabot.yml
- [x] CHANGELOG.md（62+ 条目，全部有日期）

> 验证：仓库 Insights → Community Standards 应为全绿。

## 3. 搜索与发现（站内流量）

- [ ] **每条 release 发布后 24h 内**：在 Discussions > announcements 贴 CHANGELOG 摘要（GitHub 会给 watchers 推送）。
- [ ] **README 首屏**保持：钩子句 → 硬数字条 → 60 秒 demo（`MindForge demo`）——转化率最高的顺序，勿动。
- [ ] **GIF**：`docs/assets/demo.gif` 是首屏唯一动图；v6.8.0 之后可用
      `scripts/make_demo_gif.py` 录一版 dashboard 的 15 秒 GIF（统计卡 + 搜索框），
      与 demo.gif 交替放（首屏放 CLI demo，Features 区放 dashboard demo）。
- [ ] **awesome-list PR**（按影响力与契合度排序，v6.8.0 复核后的真实目标，
      每个都附 60 秒 demo 链接）：
  - [x] `punkpeye/awesome-mcp-servers`（MCP 列表标杆，🧠 Knowledge & Memory 区，
    单行格式 + 语言/平台 emoji）—— **已提交，EN+zh 双份**：
    [punkpeye/awesome-mcp-servers#21658](https://github.com/punkpeye/awesome-mcp-servers/pull/21658)
    ⚠️ **待办（glama-check 机器人）**：清单新规要求条目带 Glama 徽章——
    MindForge 尚未收录 Glama（404）。需人工走 <https://glama.ai/mcp/servers>
    「Add Server」提交（含 Dockerfile 冒烟检查），收录后用
    `[![opok-ops/MindForge MCP server](https://glama.ai/mcp/servers/opok-ops/MindForge/badges/score.svg)](https://glama.ai/mcp/servers/opok-ops/MindForge)`
    更新 PR。
  - [x] `XiaomingX/awesome-ai-memory`（中文记忆项目精选，§2 Agent 与本地记忆工具，
    表格行格式）—— **已提交**：
    [XiaomingX/awesome-ai-memory#36](https://github.com/XiaomingX/awesome-ai-memory/pull/36)
  - [x] `IAAR-Shanghai/Awesome-AI-Memory`（1.2k 星研究向知识库）—— **已提交，
    💻 开源系统表尾**：
    [IAAR-Shanghai/Awesome-AI-Memory#218](https://github.com/IAAR-Shanghai/Awesome-AI-Memory/pull/218)
  - [x] `e2b-dev/awesome-ai-sdks`（原 awesome-sdks-for-ai-agents，已改名）——
    **已提交，LangSmith 与 SID 之间**：
    [e2b-dev/awesome-ai-sdks#466](https://github.com/e2b-dev/awesome-ai-sdks/pull/466)
    ⚠️ **待办（cla-bot）**：需仓库所有者本人签 CLA：<https://e2b.dev/docs/cla>，
    签后在 PR 里评论 `@cla-bot check`。
  - [ ] **官方 MCP Registry**（glama/smithery 等目录的上游，2026 排序建议第一顺位）：
    <https://registry.modelcontextprotocol.io> —— 仓库加 `server.json`
    （namespace `io.github.opok-ops`，GitHub 验证）+ `mcp-publisher publish`
    （需 GitHub OAuth 设备授权，须本人操作）。
  - ~~`Shubhamsaboo/awesome-llm-apps`~~（自包含教程仓库，README 无贡献规则，
    不收外部项目条目——勿投）
  - ~~`mem0ai/awesome-llm-memory`~~、~~`mcp-contributors/awesome-mcp-servers`~~
    （核实不存在，勿投）
- [ ] **PyPI 侧完善**：`mindforge-memory` 项目页链接 GitHub、官网；
  分类器保持 `Development Status :: 4 - Beta`。

## 4. 内容复用（一鱼多吃）

- [ ] **Show HN**：LAUNCH.md 第 3 节已备好标题与正文，发帖时间选
      美东周二–周四上午；发布前把文中数字核对到当版（历史 v6.9.9 为 1,862；当前测试规模以 `scripts/check_docs_consistency.py` 实测收集数与版本守卫为准）。
- [ ] **Reddit**：r/LocalLLaMA 与 r/Python 各一帖（LAUNCH.md 第 4 节文案）。
- [ ] **知乎/掘金**：把 docs/BENCHMARKS.md 改写成《我给 AI Agent 写了个
      记忆系统：从 0 到 2000+ 项测试》长文——中文搜索流量主要在知乎。
- [ ] **抖音/小红书**：60 秒 demo 命令即脚本——录屏演示
      `pip install && MindForge demo`，封面放「你的 AI 会记得你」。

## 5. 让 star 更容易发生

- [ ] README 末尾已有 star 引导句；PR 模板、issue 模板均已就位。
- [ ] 每个新版本 release notes 末尾固定一行：
      `If MindForge saves you time, a ⭐ helps other agents find it.`
- [ ] 对外部 PR/issue 的首次响应尽量 < 24h——响应速度是 star 转化的
      最强先导指标。

## 6. 数据看板（每周核对）

| 指标 | 入口 | 健康线 |
| --- | --- | --- |
| Stars / Forks | 仓库首页 | 周环比 +5% |
| PyPI 下载量 | pypi.org/project/mindforge-memory（仅参考，含镜像噪音） | 不作为卖点 |
| 流量 views/clones | Insights → Traffic | Referring sites 中 PyPI 占比 > 30% |
| 搜索命中 | Insights → Traffic → GitHub search | topics 挂满后观察 2 周 |
| Community Standards | Insights → Community | 全绿 |

## 7. 当前版本资产（v6.9.9，2026-12-10）

- 头号卖点：`MindForge dashboard`（浏览器里看见记忆）+ `MindForge demo`（60 秒正反馈）
- 硬数字：测试规模以 `scripts/check_docs_consistency.py` 实测收集数与版本守卫为准（v6.9.9 快照当时为 1,862）· 100k 条 p50 3.0 ms（常驻已水合稳态；~700MB TF-IDF 进程内存）· 单文件 98 MB · LoCoMo **75.83%**（v6.8.8 差分协议最优基线，1,506/1,986，j3 口径；**最新同管道全量独立复跑为 75.78%，1,505/1,986**）
- v6.9 新增传播点：**评测装配层**——按桶路由到产品既有能力（多跳 `search_chain` / 时序
  `search_temporal` / 开放域 `search_broad`），在 276 道有金标证据的错题上确定性全证据召回
  49.3% → **66.3%**（47 增 / 0 退）；修复 LoCoMo 日期锚长期失效的根因；新增
  `mindforge-bench export --format locomo-refined`。诚实边界：纯 k=60 底座整体仍高 3.6pt，
  该轮判分未重跑（当时引用 75.83% 基线；最新全量复跑为 75.78%）——不包装成免费胜利。
- v6.9.2 传播点：**全面 bug 审计**——126 处数值 CLI 入口边界校验（负数 LIMIT
  在 SQLite 里是"不限"，此前 `list --limit -5` 静默返回全部行）、bench export
  拒绝写空提交、REST/MCP 参数夹取、LLM/嵌入端点限定 http(s)。44 项新契约，
  全量 1,803 项；正常输入下行为不变。
- v6.9.3 传播点：**三维可视化预览 `/dashboard/3d`**——记忆是星点、关联是连线、
  审计事件是涟漪脉冲（层级 = 半径环、重要性 = 高度、访问次数 = 点大小）；
  Canvas 2D 手写透视投影，零依赖零外链，隐私模型与 /api/dashboard 一致。
  截图/GIF 是最省力的传播素材。
- 一句话：你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你。
