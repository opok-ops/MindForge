# 仓库曝光清单 / Repo Exposure Checklist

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
      美东周二–周四上午；发布前把文中数字核对到当版（v6.8.1 起为 1,680）。
- [ ] **Reddit**：r/LocalLLaMA 与 r/Python 各一帖（LAUNCH.md 第 4 节文案）。
- [ ] **知乎/掘金**：把 docs/BENCHMARKS.md 改写成《我给 AI Agent 写了个
      记忆系统：从 0 到 1680 项测试》长文——中文搜索流量主要在知乎。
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

## 7. 当前版本资产（v6.8.1）

- 头号卖点：`MindForge dashboard`（浏览器里看见记忆）+ `MindForge demo`（60 秒正反馈）
- 硬数字：1,680 tests · 100k 条 p50 3.0 ms · 单文件 98 MB · LoCoMo 58.4%
- v6.8.1 新增传播点：**评测可信度叙事**——「我们抓出并修正了自己基准里的
  类别映射 bug，还把判官分上限变成无 LLM 可复算的确定性指标（71.9%→83.6%，
  75% 理论可达）」；诚实修复是社区最吃的叙事，知乎长文可用作主线。
- 一句话：你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你。
