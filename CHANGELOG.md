# Changelog

All notable changes to MindForge will be documented in this file.

## [7.0.5] - 2027-01-02

🎇 **PATCH 新年边界收口：REST 非有限浮点与阈值区间复核**：零 Breaking、零默认行为变更、数据库 schema_version 仍为 2；延续 7.0.4 的边界排查，仅收录已实测复现的真实缺陷。

- **`POST /api/experience` 拒绝非有限 `duration_seconds`**：此前 `duration_seconds` 传 `nan`/`inf` 会通过 `float()` 校验，返回 201 并把 Infinity 持久化，响应直接输出裸 `Infinity`（非严格合法 JSON，浏览器 `JSON.parse` 等严格解析器报错）。现以 `math.isfinite` 在写入前拒绝并返回 400，合法有限值照常 201，响应可用严格 JSON 解析。
- **`POST /api/follow-ups/nag` 拒绝非有限 `interval_hours`**：此前 `interval_hours` 传 `nan`/`inf` 会原样进入催办时间间隔比较（NaN 比较恒为 False），接口却返回 200。现对非有限浮点返回 400；保留既有非数字输入回落 24.0 与有限值（含 0、负值）语义不变。
- **`POST /api/compress` 阈值区间收口**：`threshold` 传 `nan`/`inf` 或 `[0,1]` 之外的值（如 `5.0`、`-3.0`）此前均返回 200；现统一要求有限且位于 `[0, 1]`，否则返回 400，边界值 0.0 与 1.0 保持正常。
- **契约测试**：新增 `tests/test_v705_boundary_fixes.py`（4 项：experience 非有限拒绝且不落库、有限时长 201 且严格 JSON 可解析、nag 非有限 400 且既有有限/回落口径不变、compress 阈值区间与边界值验证；HTTP 响应全程用拒绝 NaN/Infinity 常量的严格 JSON 解析器校验）。
- **全量 2469 项通过**（pytest 2469 collected：Linux 实测 2465 passed / 4 skipped / 0 failed；含 tag v7.0.5 发布时 2464 项，以及发布后合入 master 的 5 项非有限时间参数契约）。

## [7.0.4] - 2026-12-31

🧭 **PATCH 全量 Bug 排查：CLI 时间筛选与 REST 非有限浮点边界收口**：零 Breaking、零默认行为变更、数据库 schema_version 仍为 2；本轮全量复核仅收录已实测复现的真实边界缺陷。

- **CLI `--after` / `--before` 时间解析加固**：`list` 与 `batch-delete` 此前直接调用 `datetime.fromisoformat()`，在 Python 3.10 下不支持标准 ISO `Z`/`z` 尾缀（核心 `_coerce_time` 早已支持），且非法日期抛裸 `ValueError` 栈，发生在打开数据库连接之后。现统一走 `_parse_cli_datetime`（兼容 `Z`/`z`，对齐 ISO 8601），在连接数据库**之前**完成解析，非法输入打印可读中文错误并返回退出码 1，不再抛裸栈。
- **CLI `batch-delete` 预览路径连接泄漏修复**：不带 `--force` 的预览分支此前 `return 1` 前未调用 `cm.close()`；现显式关闭连接。
- **REST 非有限浮点（NaN / ±Infinity）拒绝**：`_validate_float_ts`（`POST /api/memories` 与 `PUT` 的 `valid_from`/`valid_to`）与 `GET /api/valid-at?ts=` 此前接受 `nan`/`inf`——其中 SQLite 会把浮点 `NaN` 绑定为 `NULL`，静默破坏双时态边界；现统一以 `math.isfinite` 拒绝并返回 400。
- **REST `/api/follow-ups` `due_at` 返回码修正**：非数字 `due_at` 此前未捕获 `ValueError` 而落入顶层 500 Internal server error；现与 `/api/compress` 等端点口径一致，非法或非有限 `due_at` 返回 400 及明确错误信息。
- **契约测试**：新增 `tests/test_v704_boundary_fixes.py`（5 项：`Z`/`z` 解析与可读报错、非法日期不打开数据库即返回 1、预览分支关闭连接、`_validate_float_ts` 拒绝非有限数、REST 四个端点非有限/非法参数 400 及合法 `due_at` 正常创建）。
- **全量 2460 项通过**（pytest 2460 collected：Linux 实测 2456 passed / 4 skipped / 0 failed，较 7.0.3 净增 5 项边界契约）。

## [7.0.3] - 2026-12-29

🛡️ **PATCH 安全加固与导出权限窗口收敛**：零 Breaking、零默认行为变更、数据库 schema_version 仍为 2；针对导出文件权限窗口与嵌入端点响应读取上限做纵深加固。经复核，早期外部评估清单中的路径包含守卫（M-1）、GDPR 表/列白名单（M-2）、密钥文件 0600（M-3）、SSRF 解析钉住（M-4）在当前代码中此前均已落地，本版在此基础上修新发现的残余问题。

- **敏感导出“先写后 chmod”权限窗口收敛**：在 `core/paths.py` 新增 `open_private_text_file` / `open_private_binary_file` / `write_private_text`（`os.open(..., 0o600)` + POSIX 写前 `fchmod`），替换 JSON 明文导出、CSV（含 utf-8-sig）、HTML、Markdown、Excel/CSV 回退、Obsidian 笔记、Agent 导出、配置保存与恢复暂存 `.key` 等全部先按默认 umask（常见 0644）写入再 chmod 0600 的路径——写入第一字节前文件即已是 owner-only，覆盖旧 0644 文件同样先生效。
- **备份 ZIP 原子就位前收紧权限**：含 `.key` 的备份临时 ZIP 在 `os.replace` 到目标路径之前即 `chmod 0600`，消除替换后与最终 chmod 之间的权限时间窗。
- **嵌入端点防内存放大与 URL 校验收紧**：`OpenAIBackend` / `OllamaBackend` 此前直接 `resp.read()` 无上限读入响应体，改为与 `HTTPBackend` 一致的 16 MiB 流式上限读取（超限抛 `ValueError` 并由既有异常处理安全回落为 None）；`_require_http_url` 新增拒绝 `userinfo`（内嵌账密）与缺失主机名的 URL（仍允许本机回环 Ollama/OpenAI 兼容服务）。
- **契约测试**：新增 `tests/test_v703_security_hardening.py`（6 项：覆盖旧 0644 写入前即 0600、`json.dump` 执行期间 fd 权限实测 0600、备份 ZIP 0600、OpenAI/Ollama 响应分块有界读取禁止无参 `read()`、17 MiB 超大响应安全中止返回 None、userinfo/非 http 协议拒绝）。
- **安全与质量复扫**：`pip-audit`（运行时 requirements）无已知漏洞；bandit `-lll` High 0；mypy 10 模块门禁 0 error；ruff 与 SQL f-string 守卫通过。
- **全量 2455 项通过**（pytest 2455 collected：Linux 实测 2451 passed / 4 skipped / 0 failed，较 7.0.2 净增 6 项安全加固契约；mypy 10 模块 0 error、e2e CLI 16/16 与守护进程 13/13 同步通过）。

## [7.0.2] - 2026-12-29

🩹 **PATCH 配置诊断加固与发布文档回填**：零 Breaking、零默认行为变更、数据库 schema_version 仍为 2；把 7.0.1 发布后合入的 `from_dict` 近似拼写提示正式交付给用户，并修正政策文档滞后表述。

- **`MemoryConfig.from_dict` 敏感键近似拼写提示（N3 非破坏落地）**：对未知键仍严格执行政策 §4.2「忽略 + warning、不抛异常」，新增基于 `difflib.get_close_matches`（cutoff 0.8）的敏感键（`encrypted` / `key_file` / `db_path` / `default_privacy` / `default_importance` / `default_layer`）近似匹配；命中时额外告警疑似目标键与当前生效的字段默认值（例如 `encryptd` → 提示 `looks like 'encrypted'`、`encrypted=True`），方便一眼发现拼写错误。默认 `encrypted=True` 不变。
- **发布状态与供应链文档回填（N1 / N2）**：回填 7.0.1 / 7.0.0 发布状态（`CHANGELOG.md`、官网更新卡片、升级指南与 7.0.0 Release Notes）；`SECURITY.md` 支持范围更正为当前最新发布版（`7.0.x`），新增经 PyPI API 核实的可用版本序列说明（明确 `6.9.24`、`6.9.27`、`6.9.32`–`6.9.36` 未上 PyPI 及 6.x 最后 PyPI 版为 `6.9.31`）；同步清理 `VERSIONING_AND_DEPRECATION.md` 中「7.0.0 尚未发布」「6.x 最后一版 6.9.30」等滞后表述。
- **契约测试**：新增 `tests/test_v702_from_dict_hint.py`（3 项：`encryptd` 近似告警并回落 `encrypted=True`、`key_fil` 近似告警并保持键文件默认锚定、无关未知键只发基础忽略告警不发近似提示）。
- **全量 2449 项通过**（pytest 2449 collected：Linux 实测 2445 passed / 4 skipped / 0 failed，较 7.0.1 净增 3 项近似拼写契约；ruff、docs 一致性守卫 146 项、SQL f-string 守卫、bandit `-lll` High 0 同步通过）。


## [7.0.1] - 2026-12-28

🧩 **PATCH 纯内部架构重构：拆分 `cli/main.py` 参数解析层（SemVer 政策 §1 PATCH 合规）**。零新功能、零默认行为变更、零公开签名/返回/异常语义变更；数据库 schema_version 仍为 2。

- **纯内部物理拆分**：将 `mindforge/cli/main.py` 中 `main()` 内部的 1,039 条 argparse 构造语句（约 2,570 行、257 个子命令注册）原样抽取为新内部模块 `mindforge/cli/parser.py::build_parser()`；`main.py` 从 15,091 行减至 12,523 行，`main()` 内以 `parser = _build_cli_parser()` 调用，`parser.parse_args(argv)` 及后续分发逻辑原地保留。
- **公开接口与导入路径 100% 保留**：`main(argv=None)` 签名不变；`_main_dispatch` 及全部 `cmd_*` 函数仍定义在 `mindforge.cli.main` 原模块中（`inspect.getsource` 与 `from mindforge.cli.main import cmd_*` 路径均不变）；`mindforge.cli.main` 模块级导入和 `python -m mindforge.cli.main` 入口不变。新模块位于已声明的 `mindforge.cli` 包内，wheel 打包自动包含。
- **零差异实证**：拆分前后分别抓取完整 `ArgumentParser` 结构快照（全部 action 的 option_strings/dest/nargs/default/type/choices/required/help/metavar 与 257 个子命令映射）以及根命令 + 257 个子命令共 258 份 `--help` 标准输出，两份结果比对均 **100% 相等**。
- **测试同步与契约**：仅更新 1 处按文件路径正则查 `add_parser("agent-insight")` 的旧测试读取位置（`main.py` → `parser.py`，断言内容不变）；新增 `tests/test_v701_cli_parser_split.py`（4 项：公开签名与 `cmd_*` 模块归属、`build_parser` 子命令数与 `--json` 默认值、解析器入口挂钩、`--version` 子进程）。
- **全量 2446 项通过**（pytest 2446 collected：Linux 实测 2442 passed / 4 skipped / 0 failed，较 7.0.0 净增 4 项契约；ruff、docs 一致性守卫 145 项、SQL f-string 守卫、bandit `-lll` High 0 同步通过）。
- **发布边界（2026-12-29 回填）**：已于 2026-12-29 正式发布（tag `v7.0.1`、GitHub Release 与 PyPI `mindforge-memory==7.0.1` 均已上线）。原段“仅在本地分支 `v7-mainline` 提交、未推远端、未打 tag、未发布 PyPI”为提交时点快照，发布后回填修正。


## [7.0.0] - 2026-12-28

🚀 **7.0 主线首个 MAJOR 版本（未单独打 tag / 发 PyPI，全部变更已随已正式发布的 `7.0.1` 上线）**：按 `docs/VERSIONING_AND_DEPRECATION.md` §2.2 执行完毕 `MemoryConfig` 弃用过渡第 3 步，并补齐评测题数守恒不变量与 6.9.35/36 CI ruff 红灯根因修复。无 `schema_version` 变更（仍为 2），数据库文件与加密格式不变。

### Breaking（破坏性变更）

- **删除 `MemoryConfig` 的 10 个未接线字段**：`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled` 已从 dataclass 字段与实例属性中**物理移除**（常量 `REMOVED_MEMORY_CONFIG_FIELDS` 记录名单）。
  - 直接 `MemoryConfig(auto_consolidate=False)` 等显式传已删字段将抛 `TypeError`。
  - 字段在 v6.9.27–v6.9.x 本就无生产代码读取点，移除不改变检索、巩固或事件的运行时行为。
- **`MemoryConfig` 改为 `kw_only=True`**：所有构造参数仅接受关键字传参，`MemoryConfig("./x.db", None, False)` 等位置参数写法抛 `TypeError`（消除中间删字段导致的位置错位）。

### 迁移指南（6.9.x → 7.0.0）

- **位置参数改关键字参数**：`MemoryConfig("./x.db", None, False)` → `MemoryConfig(db_path="./x.db", key_file=None, encrypted=False)`。
- **删除 10 个未接线字段传参**：从代码中的 `MemoryConfig(...)` 移除上述关键字；自动巩固请显式调用 `m.consolidate()`（或 CLI/MCP 巩固入口），事件/Webhook 改用 `EventBus.configure_from_dict(...)`，嵌入维度由嵌入后端实际输出决定。
- **旧 `config.json` / 旧配置字典 / 6.9.x 备份恢复（向后兼容底线）**：
  - 新入口 `MemoryConfig.from_dict(d)` 对**已删字段及一切未知键忽略并输出 warning 日志**（日志标明 `removed in 7.0.0` 的具体键名），不抛 `TypeError`；缺失字段补当前默认值。
  - `MindForge(**kwargs)`（`config=None` 时）内部已改走 `MemoryConfig.from_dict`，携带旧字段的 6.9.x 参数字典可直接恢复。
  - `MindForge.restore_backup` 只替换 DB 与 `.key`（不拿 ZIP 内 `config.json` 直接 `MemoryConfig(**...)` 实例化），6.9.x 标准备份 ZIP 可正常恢复。

### 评测完整性与工程修复

- **评测题数守恒不变量（`mindforge/bench/eval_integrity.py`）**：新增 `check_conservation(target_qids, written_qids, pending_qids)` 校验「目标题集 − 已写盘题集 == 待跑题集」，不等即抛 `ValueError`；`benchmarks/locomo_ctxwin_eval.py` 收尾输出前强制校验并打印 `[题数守恒]` 行，从机制上封堵「既未写盘又不在 pending」的静默丢题（含断点续跑差集核对）。
- **修复阻断 CI 的 ruff F541**：移除 `tests/test_v6935_bench.py` 无占位符 f-string 前缀 `f"conv:c1"`（6.9.35 / 6.9.36 tag 的 CI `lint` 唯一失败项，该失败导致 Release 失败、PyPI 发布按门禁跳过，PyPI 与 GitHub Latest 仍停在 6.9.31）。6.x 不再补发 6.9.37 补救，演进统一进入 7.x 主线。
- **契约测试**：新增 `tests/test_v700_config_removal.py`（9 项：字段物理移除、`kw_only` 与已删字段 `TypeError`、`from_dict` warning 日志与未知键忽略、6.9 参数/kwargs/`from_config` 恢复、内嵌 6.9 风格 `config.json` 的备份 ZIP 恢复并检索）及 `tests/test_v70_eval_conservation.py`（5 项题数守恒契约），同步更新旧死旋钮与位置参数测试。
- **全量 2442 项通过**（pytest 2442 collected：Linux 实测 2438 passed / 4 skipped / 0 failed，skipped 为平台条件跳过；ruff、docs 守卫 144 项、SQL 守卫、bandit `-lll` High 0 同步通过）。

### 诚实边界与发布状态

- 本条目对应版本号 `7.0.0`（纯 `X.Y.Z`，符合政策 §3.1 工具链约束）；`7.0.0` **未单独创建 tag、未单独发布 PyPI**，其全部变更已包含在 2026-12-29 正式发布的 `7.0.1`（tag `v7.0.1` / GitHub Release / PyPI）中（原“当前未推远端”表述为本地提交时点快照，2026-12-29 发布后回填）。
- 本版未重跑 LoCoMo 外部 LLM 判分（判分 API 欠费未充值）；最新全量判分仍为 **75.78%**（75.83% 为 v6.8.8 差分协议最优基线）。Task State Pin 属 MINOR 新功能，按 SemVer 政策留待后续 7.1.0 评估。


## [6.9.36] - 2026-12-27

🩹 **核验器协议归一化补丁（v6.9.35 判官端到端重测暴露的静默丢题）**：v6.9.35 把 `--verify` 提为「可常开」的对抗陷阱防线后，其标签校验成为可达代码路径。用免费 GLM-4-Flash 做生成器 + 判官对 1986 题全量重测时，5 题反复出现 `[skip-write] ... 核验失败` 且断点续跑永远补不回来——根因不是模型答错，而是**标签格式**：核验器回包是 `**SUPPORTED**`（带 markdown 粗体），而校验用严格集合匹配 `raw in {"SUPPORTED", "DERIVED", "UNSUPPORTED"}`，于是被判成「无效响应」→ `continue` → 该题不写盘。**这是评测覆盖率的静默损失（不报错、不退码）**，影响任何非 DeepSeek 核验器（GLM / Qwen / 本地模型）。

- **新增 `parse_label()` 归一化（`mindforge/bench/judges.py`）**：去 markdown 粗体/反引号/引号/中英标点、大写归一、只取首个 token 后做三档匹配。**只取首 token，不做全文搜索**——全文搜索会把 `not SUPPORTED` 误判成 `SUPPORTED`，安全性优先于召回率。
- **`--verify` 分支不再因标签格式丢题（`benchmarks/locomo_ctxwin_eval.py`）**：API 失败（`__LLM_ERROR__`）仍不落盘并提示续跑重试（保留 v6.9.12 语义）；标签无法识别时**保留原答案、不丢题**，记录 `verify_unknown: true` 供事后统计核验器协议不稳定量级。
- **回归契约 +10 项**：`tests/test_v6936_fixes.py`——`parse_label` 行为契约 5 项（粗体/标点/反引号/不可识别返回 None/三档协议）+ benchmark 源层 AST 锚 5 项（走归一化、API 失败仍不落盘、无静默丢题分支、`verify_unknown` 落盘、import 真实存在）。

- **全量 2428 项通过**（pytest 2428 collected：2412 passed / 16 skipped / 0 failed；较 v6.9.35 净增 10 项回归契约；本机 Windows 实测）

### 实测证据（`v7-evaluation/06-e2e-judge/`）

- 全量 1986 题、GLM-4-Flash 生成 + GLM v3 判官：**1981 完成 / 5 题被上述 bug 丢弃**，API 错误 0 次，判官均分 6.96，正确率 54.16%。
- 同一 bug 在 `debug_verify.py` 下以 6/24 token 双跑复现：`6tok='**SUPPORTED**'`，与截断无关，纯格式修饰。
- 该版本不改变任何评测口径（判官 prompt v3、`>=9` 记正确、cat5 金标替换规则均不变），历史结果可比。

> **封版声明修订**：v6.9.35 声明「6.x 最后一个版本」自本版废止——端到端重测发现该版引入的可常开路径上有静默丢题缺陷，属应修问题，故补发 6.9.36。`v6.9.36` 为当前 6.x 封版版本；历史 tag（含 `v6.9.31` / `v6.9.35`）永不移动或改写。7.0 主线计划不变。


## [6.9.35] - 2026-12-27

📈 **v7.0 评估第一轮修复版（6.x 补丁窗口二次重开）**：v7.0 评估四线（480 错题静态归因、240 题 LLM 差分归因、1986 题双判官交叉验证、77 题三判官仲裁）的结论落地为评测 harness 的四个确定性机制，全部以「构造性安全」为第一原则——每一处改动要么类别排除保证 0 反转，要么只做零信息损失的确定性变换。无 `schema_version` 变更（仍为 2），无公开 API 变更（改动集中在 `benchmarks/locomo_ctxwin_eval.py` 与新增回归契约）。

- **`--verify` 答案核验收紧到对抗桶 cat5（P0-2：对抗误答 81 题的确定性防线）**：此前 `--verify` 作用于全类目，因误杀风险从未进入正式跑配置；现按类别排除收紧——cat1-4 在构造上完全不受影响，而对抗桶金标语义恒为拒答、非拒答答案必错，核验降级（UNSUPPORTED → 拒答）不可能把对的改错。**可安全常开**，正面对应 480 错题中「对抗误答」81 题（全部为非拒答陷阱硬答）。
- **`--refine-ground` 事实落地 refine（证据编排层：240 题「生成侧-答错」簇）**：差分归因显示该簇一半是「事实细节错误」（答案写进片段不支持的具体细节）。新 pass 在最终答案上做事实核账：每个具体细节须在片段中有直接支持（同义改写也算），找不到的删除、漏掉的补上。四重门控保证构造安全：排除 cat5（对抗）、排除时间形（日历换算是 DERIVED，不逐字在场）、排除推断形（走 `--refine-infer`）、排除拒答草稿（走 `--refine-rescue`）。对 480 错题集离线量测：240 题中 **164 题触发**（72 题时间形、4 题推断形按设计排除）。
- **`assemble_ctx` 块级确定性去重（证据编排层：多证据缺口）**：窗口扩展（ctxwin）使同一轮对话出现在多个相邻窗口中，重复块白占上下文预算。现按「会话日 + 归一化块文本」精确去重，零信息损失剔除重复，把预算留给更多独立证据。
- **修复跑配置定版（P0-1：假拒答 99 题的主修复路径）**：`--refuse-retry 90`（拒答草稿用 k=90 全池重检索重答，v6.9.7 实测 k=90 是全证据召回帕累托点 96.1%）+ 上述去重。离线量测：99 题假拒答中 98 题触发重试、91 题证据在 k=90 可得（7 题 k=90 也够不到）。标准跑配置：

  ```powershell
  python benchmarks/locomo_ctxwin_eval.py --data locomo10.json --k 90 --ctxwin 2 `
    --gen-prompt v5 --judge-prompt v3 --date-table `
    --refine-gate --refine-infer --refine-rescue --refine-ground `
    --verify --refuse-retry 90
  ```

- **回归契约 +12 项**：`tests/test_v6935_bench.py`——refine_ground 四重门控 7 项、组装层去重 4 项、verify 收紧接线 AST 回归锚 1 项。

- **全量 2418 项通过**（pytest 2418 collected：2402 passed / 16 skipped / 0 failed；较 v6.9.31 净增 12 项回归契约；本机 Windows 实测）

### 评估数据（本版本动机，详见 `v7-evaluation/` 评估目录）

- 480 错题三判官仲裁：77 题判官口径存疑集中 **70 题改判正确、7 题维持错误**（确认错 403）。
- 双判官交叉验证（DeepSeek judge3 vs GLM-4-Flash）：全量 1986 题一致率 92.75%。
- 240 题差分归因：事实细节错误 50% / 答非所问 25.8% / 漏答 20.8%。

> **⛳ 6.x 封版声明（本版生效）**：**6.9.35 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。** 已打 `v6.9.35` 发布 tag；历史 tag（含 `v6.9.31`）永不移动或改写。6.9.31 的「最后一版」声明自本版本起废止（v7.0 评估产生了应修的 P0 机制缺口，故补发 6.9.35；7.0 主线计划不变）。


## [6.9.31] - 2026-12-26

🔧 **外部安全审计补丁版（6.x 补丁窗口重开）**：经独立审计（本机实测 + ruff / bandit / pip-audit / npm audit / 手工安全审查）确认 3 项代码问题并修复：`serve` Web UI 静态目录未随发行包分发导致全路径 404、CLI 枚举参数大小写敏感（`--importance high` 报错）、加密库密码缺失报错未提示同目录共享密钥文件误识别；另补齐 npm 依赖面并修复 plugins/dsh 传递依赖 zod 高危。原「6.9.30 为 6.x 最终版、不再发布 6.9.31」的封版声明自本版本起废止（审计结论：存在应修问题，故补发 6.9.31；7.0 主线计划不变）。无 `schema_version` 变更（仍为 2），无公开方法签名变更。

- **修复 `serve`（Web UI 模式）全路径 404（F1）**：Web UI 静态目录此前硬编码为包内 `mindforge/website`，但该目录从未随源码与 wheel 分发，导致 `MindForge serve` 启动后所有请求返回 404。现按回退链解析：包内 `mindforge/website` → 仓库根 `website/`（源码开发环境）；两者均不存在时 fail-closed 报错退出并引导改用 `MindForge dashboard`（本地控制台 + REST API，实测可用）或 `serve --api`，不再静默启动一个 404 服务。
- **CLI 枚举参数大小写归一（F2）**：`--importance` / `--privacy` 增加 `type=str.upper`、`--layer` 增加 `type=str.lower`，覆盖 `add` / `update` / `supersede` / `export-graph` / `template-add` / `batch-update` / `import-url` / `export-obsidian`；`agent-pin` 的 `--importance` 选项值由小写统一为大写并同样归一。此前 `add --importance high` 直接报 `invalid choice`（合法值为大写 HIGH），与核心层 `Importance.from_string`（本就大小写兼容）不一致。
- **加密库密码缺失报错补充诊断提示（F3）**：密钥文件默认位于数据库同目录（`.key`，目录级共享）。同目录下多库混用（如 SDK 加密库与 CLI 明文库并存）时，明文库可能被该共享密钥文件误判为加密库并要求密码。现在报错中补充数据库路径、密钥文件路径与处置建议（显式 `--key-file` 或迁移到独立目录），降低排查成本。
- **dsh 插件传递依赖修复（F4，安全）**：`npm audit`（`plugins/dsh`，此前审计面未覆盖 npm）检出传递依赖 zod 4.6.5（`<4.6.6`，GHSA-mrhx-c7xc-m3w5 高危：校验超大受限集合可耗尽内存）。`npm audit fix --package-lock-only` 将锁文件升到 zod 4.6.7（父包约束 `^4.4.3` 兼容，`package.json` 未改动），audit 归零。

### 审计结论（本版本动机）

- **安全**：运行时依赖 `pip-audit` 零已知漏洞；`npm audit`（plugins/dsh）零漏洞（zod 升 4.6.7）；bandit `-r mindforge` High 0（Medium 74 / Low 109 逐条复核均为参数化占位符、HTTPS 带令牌调用、DDL 硬编码白名单或既有防护代码，非可利用问题）；手工审查确认 REST/MCP 鉴权使用 `hmac.compare_digest`、密钥文件 0600、scrypt N=2^16、Host/Origin 白名单防 DNS rebinding、REST 413 drain 与限流、XML 导入拒绝 DOCTYPE/ENTITY（防 XXE）等防护均实际生效。无新增安全缺陷。
- **全量 2406 项通过**（pytest 2406 collected：2389 passed / 17 skipped / 0 failed；较 v6.9.30 净增 5 项回归契约 `tests/test_v6931_patch_fixes.py`；ruff 全过；本机 Windows 实测）

> **⛳ 6.x 重新封版声明（本版生效）**：**6.9.31 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。** 已打 `v6.9.31` 发布 tag；历史 tag（含 `v6.9.29`、`v6.9.30`）永不移动或改写。**〔2026-12-27 修订〕v7.0 评估产生了应修的 P0 机制缺口，该封版声明已废止：补发 6.9.35（见上文），7.0 主线计划不变。**

### 回归契约

- 新增 `tests/test_v6931_patch_fixes.py`：CLI 枚举大小写归一（`add --importance high` / `--privacy strict` / `--layer SHORT_TERM` 正常解析并落库）、`agent-pin --importance high` 兼容、`serve` 静态目录缺失时 fail-closed 退出并提示改用 dashboard。


## [6.9.30] - 2026-12-26

🔒 **6.x 系列最终封版（Final 6.x Release）与故障安全收口版**：收编盲索引增量同步异常安全（杜绝「ready + 残缺索引」）、跨 Agent 共享分类截断 SQL 参数对齐、审计只读过滤 `_filter_audit_readable` fail-closed、REST 413 drain 不完整时关闭 keep-alive 连接、`publish-pypi.yml` / `release.yml` 串行 `concurrency` 消除双触发重复上传 409，以及 `update_memory` 主事务原子性补强。无 `schema_version` 变更（仍为 2），无公开方法签名变更。

> **6.x 封版声明**：**6.9.30 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。** `mindforge/core/version.py` 中 `NEXT_MAJOR_TARGET` 保持 `"7.0.0"`，本次亦不创建 `7.0.0`。详见 [docs/RELEASE_NOTES_v6.9.30.md](https://github.com/opok-ops/MindForge/blob/v6.9.30/docs/RELEASE_NOTES_v6.9.30.md) 与 [docs/VERSIONING_AND_DEPRECATION.md](https://github.com/opok-ops/MindForge/blob/v6.9.30/docs/VERSIONING_AND_DEPRECATION.md)。**〔2026-12-26 修订〕经外部安全审计确认存在应修问题，该封版声明已废止：补发 6.9.31 补丁版（见上文），7.0 主线计划不变。**

- **全量 2401 项通过**（pytest 2401 collected：2384 passed / 17 skipped / 0 failed；较 v6.9.29 净增 16 项回归契约 `tests/test_v6930_final_patch_fixes.py`；总覆盖率 79.37%，`encryption.py` 93.96% / `fusion.py` 100.00% / `backup_retention.py` 97.14%，均高于门禁 75% / 85% / 85% / 85%；ruff、mypy 10 模块、bandit `-lll` High 0、SQL f-string 守卫全部通过；本机 Windows 实测）

### 存储与盲索引正确性（Blind Index & Storage Integrity）

- **`_blind_index_sync_tx` 增量同步异常安全（fail-closed）**：修复基线中只捕获 `sqlite3.Error` 后吞错返回、导致半截盲索引 DELETE/INSERT 随业务事务一起 commit（甚至状态仍为 `ready`）的缺陷。现同步任一步骤抛错（含 `sqlite3.Error` 与非 sqlite 异常）时：先 `conn.rollback()` 清除当前连接未提交事务中的部分盲写；确认 `not conn.in_transaction`（回滚彻底完成）后用**独立小事务**写入并提交 `blind_index_state='stale'`（避免 stale 标记随业务回滚丢失），最后**原样重新抛出异常**；若回滚本身抛 `sqlite3.Error` 则直接向上抛出、绝不继续 commit。所有调用方（`add_memory`、`update_memory`、`batch_add`、`restore_archived`、`agent_shared_memories`）遇异常均不会提交半成品状态，且状态不会保持 `ready`。
- **`rebuild_blind_index` 拒绝在外层未提交事务内执行**：基线 `if conn.in_transaction: conn.rollback()` 会静默回滚调用方的外部未提交业务事务。现检测到连接存在未提交事务时记录 warning 并返回 `{"success": False, "indexed": 0, "error": "active uncommitted transaction on connection"}`，不触碰、不回滚外部事务；正常独立上下文调用行为与 v6.9.29 完全一致。
- **`update_memory` 版本快照不破坏主事务原子性**：`save_version` 内部自带 `conn.commit()`/`conn.rollback()`，此前在 `update_memory` 主事务提交前调用会提前提交业务 UPDATE/FTS 写或在失败时回滚主事务。现移至 `conn.commit()` 与 `_add_audit("update")` 之后执行（入参仍为更新前 `old_entry` 快照，失败不影响已提交主流程），保证盲索引同步失败时业务 UPDATE 整体回滚、记忆正文不变、不写半截更新审计。`agent_shared_memories` 补充 `@_with_rollback` 装饰器，消除非同步阶段异常留下悬挂未提交事务、被同线程后续写夹带提交的风险。
- **`agent_shared_memories` 分类 >10 参数绑定修复**：`categories` 非空时先执行 `categories = categories[:10]`，再用截断后的长度生成 `placeholders` 并追加参数，修复传入超过 10 个分类时 `placeholders`（12+）与绑定参数（10）数量不符导致 `sqlite3.ProgrammingError` 的问题；最多前 10 个分类上限与分类过滤语义不变。

### REST API 与发布流水线（Interface & Release Safety）

- **`_filter_audit_readable` 只读过滤 fail-closed**：修复基线中 `not caller` 返回原始 `entries`、以及 `storage`/`privacy` 缺失或缺 `_get_conn`/`_row_to_entry` 方法时返回 `list(entries)` 的 fail-open 兜底。现无 `caller` 或上述依赖缺失/不完整时一律返回 `[]`；`caller` 非空而 `entries` 为空仍返回原空列表。`/api/audit` 路由原有的 `if caller:` 分支守卫保留，正常已认证调用者的只读过滤（不改 `access_count`、不解密正文）行为不变。
- **413 drain 不完整时关闭 keep-alive 连接**：`server.py` 413 分支在有界 drain 后检查 `drained < content_length`——若短超时内未读满客户端声明的请求体长度（含超时、提前 EOF 或超出 drain 上限），设置 `self.close_connection = True` 并发送单次 413 后关闭连接，防止 socket 中残留字节污染下一请求（与 408 分支对齐）；全部读满时仍保留连接复用，drain 前超时值照常恢复。
- **发布工作流串行防并发 409**：`publish-pypi.yml` 与 `release.yml` 新增顶层 `concurrency`，分组键分别为 `release-publish-${{ github.workflow }}-${{ github.event.release.tag_name || github.event.workflow_run.head_branch || github.event.inputs.ref || github.ref_name }}` 与 `release-publish-${{ github.workflow }}-${{ github.event.inputs.tag || github.ref_name }}`，均设 `cancel-in-progress: false`（绝不中途取消进行中的发布）。同一 tag 的 `release: published` 与 `workflow_run` 双触发落入同一组串行排队，后执行者通过既有 PyPI 目标版本 JSON HTTP 200 幂等检查跳过上传；不同 tag 分组不同、互不取消或阻塞。`publish-pypi.yml` 中 `release_gate.py` 前的 `GH_TOKEN: ${{ github.token }}` 与 PyPI JSON 幂等逻辑保持不变。

### 弃用预告（Deprecation Notices）

- **正式废止 `MemoryConfig` 10 个未接线字段的「不删除、不发 warning」旧承诺（面向 7.0.0）**：依据 `docs/VERSIONING_AND_DEPRECATION.md` §2.2 的前置预告窗口要求，借 6.x 最后一个版本窗口正式公布并废止旧表述。受影响字段（共 10 个）：`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled`。
  - **计划移除版本**：`7.0.0`（`NEXT_MAJOR_TARGET`）；届时同步将 `MemoryConfig` 设为 `kw_only=True`，并对旧 `config.json` / 备份配置中已删除的未知键忽略并输出 warning 日志，保证 6.9.x 备份 ZIP 可正常恢复。
  - **替代方式**：自动巩固请显式调用 `m.consolidate()`；嵌入维度由嵌入后端实际输出决定；事件/Webhook 配置请使用 `EventBus.configure_from_dict` 或对应 `EventBus` 方法而非配置字段。
  - **与代码现状的如实对应**：6.9.30 运行时行为不变——上述字段仍保留原默认值、未删除、代码暂不主动发出 `DeprecationWarning`（与 `mindforge/core/types.py` 当前实现一致）；代码级 `DeprecationWarning` 将在 7.0 主线开发早期于字段显式非默认传入时落地（`docs/VERSIONING_AND_DEPRECATION.md` §2.2 已同步该口径）。

## [6.9.29] - 2026-12-25

🛡️ 安全与数据正确性热修版：恢复密码重置故障安全（escrow `.rekey-tmp` 绝不误删）、盲索引单事务原子重建与跨进程防风暴、跨 Agent 共享记忆加密修复、压缩掩蔽与去重根治、对话导入原始时间戳保真、知识图谱类型持久化/边权/词边界修复、REST 慢连接超时与审计只读过滤、PyPI 发布门禁与幂等统一、隐私正则/TOTP 告警/测试隔离加固。无 `schema_version` 变更（仍为 2），无破坏性 API 移除。

- **全量 2385 项通过**（pytest 2385 collected：2368 passed / 17 skipped / 0 failed，含 wheel 真构建对账 6/6 实跑；本机 Windows 实测）

### 恢复密钥托管与加密（安全）

- **修复恢复密码重置误删 `.rekey-tmp` 的致命缺陷（R-1）**：6.9.28 在重加密或文件替换失败、回滚未完成时会在 `finally` 中无条件删除预写临时密钥文件 `.rekey-tmp`，若库已切新 DEK 将造成永久数据丢失风险。现按真实状态机处理：持 `<key_file>.lock` 跨进程排他锁（复用 `filelock.exclusive_file_lock`）；预写失败清理 tmp；重加密抛错保守保留 tmp；备份/替换失败尝试反向 `rekey_memories(new→old)` 回滚，**仅确认回滚成功才删除 tmp**，回滚失败保留 tmp 并在 `SecurityError` 中给出 tmp 完整路径（可用 `init_with_password(新口令)` 自动提升 tmp 救回）；库与正式 `.key` 已切新 DEK 后 escrow 更新失败**绝不回滚库**，明确报错指引重建托管。成功返回新增/保持 `escrow_updated: True`。
- **`reset-password` 派生向量前置 fail-closed**：与 `_rekey_locked` 对齐，改库前检查 `encrypt_derived` / `_get_encrypt_derived_meta()` 与 `_count_sealed_embeddings()`，开启派生加密或存在 v2 sealed 向量即抛 `SecurityError` 拒绝（绝不动库/不写 tmp）；检查本身异常同样 fail-closed 拒绝。
- **`key-recovery create` 防误覆盖**：escrow 目标文件已存在时默认拒绝并返回退出码 `1`（stderr 提示旧恢复密钥将作废），需显式 `--force` 或 `--yes` 确认覆盖；自定义 `--recovery-key` 增加高熵提醒。
- **CLI 凭据环境变量卫生**：`key-recovery` 读取后立即 `os.environ.pop`（`MINDFORGE_PASSWORD` / `MINDFORGE_OLD_PASSWORD` / `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD`），防止子进程继承；`_key_recovery_redact` 跳过 `<6` 字符短串避免误脱敏；help 文案更正为如实说明 `VAR=xxx cmd` 行内前缀仍会进入 shell history，推荐 TTY `getpass` 或 `read -s`。
- **隐私正则误报修复（B-9）**：`phone` / `id_card` / `bank_card` 正则改用 `(?<!\d)` / `(?!\d)` 数字前后向断言（替代 `\b` 避免汉字属 `\w` 导致紧贴中文漏报，同时避免 20 位长数字串内嵌误报），不加 Luhn 校验。
- **TOTP 明文持久化告警（B-7）**：`register_totp_secret` 在明文库（`storage.encryption` 为 None）或 `encrypt()` 异常退化为内存态时输出 `logger.warning`，明确说明未持久化、进程重启后失效、仅当前会话可用（日志不含密钥明文）。`_verify_second_factor` 状态机不变。

### 盲索引、向量检索与跨 Agent 共享（存储正确性）

- **`rebuild_blind_index` 根除窗口丢写与重建风暴**：独立锁文件 `<db_path>.blind-index.lock`（非 `.key.lock`，非阻塞 `timeout=0.0`，忙时返回 `success=False, error="rebuild lock busy"` 并记 warning 防跨进程重建风暴）；`_write_gate` 内实例级完成序号 `_blind_rebuild_completed_seq` double-check 合并并发线程重复重建；单一 `BEGIN IMMEDIATE` 大事务内 `fetchmany(1000)` 流式计算插入（中间不 commit）、同事务校验 `key_generation` 并直写 `ready` 与代际，最后一次 commit；异常整体回滚后独立小事务标 `stale`，绝不假 ready。
- **盲索引遥测与回退告警如实化**：`blind_index`（blind_used，`bool`）仅在真正由盲索引产出且未回退窗口时为 `True`；新增 `blind_fallback: bool`；`candidate_coverage` 改为实际候选扫描覆盖比例（限制在 `[0,1]`）；非 ready 回退且候选超限时输出一次不含明文的 `logger.warning`。
- **`restore_archived` 同事务同步盲索引**：恢复归档（含 UPDATE 与重新 INSERT 分支）在提交前调用 `_blind_index_sync_tx`，保持 `ready` 且无孤儿索引行，恢复后即可盲检索命中。
- **`vector_search` 过滤下推**：`categories` / `layers` 以参数化 `IN (?,...)` 下推到 SQL `WHERE`（过滤先于候选堆截断，空列表/`None` 保持不过滤），修复高选择性过滤下召回不足问题。

### 检索、导入与知识图谱（检索与数据正确性）

- **修复压缩掩蔽与去重键不一致（B-11 / B-1）**：`QueryEngine.search` 主路与补盲路统一先过滤 `compressed_into` 再登记去重集合；去重键由 `hash(content_text)`（主路 int）与补盲 str 混用统一改为字符串 `content_text` 本身，消除哈希碰撞与 str/int 恒不等导致的漏去重/误掩蔽。
- **对话导入保留原始时间戳（B-2）**：`MindForge.add` 与 `StorageEngine.add_memory` 末尾新增可选参数 `created_at: Optional[float] = None`（`None` 取当前时间，`0.0` 精确保留；`bool`、非数值、`NaN`/`inf` 抛 `ValueError`；`updated_at`/`last_accessed_at` 仍为当前时间）；导入器 `_build_memory_payload` 显式 None 与 `math.isfinite` 判断并向 `mf.add` 透传 `created_at`。`add_memory` 签名快照已同步。
- **知识图谱三项缺陷（B-3 / B-4 / B-8）**：
  - B-3：`_get_or_create_entity` 接受具体 `entity_type` 落库，已存在 `general` 实体升级为具体类型时在 `_lock` 内参数化 `UPDATE knowledge_graph SET entity_type = ?` 落盘，重启后类型不回落。
  - B-4：`find_path` BFS 队列携带累积权重 `acc_w`，`GraphPath.total_weight` 返回该最短跳数路径的边权连乘值（如单边 weight=2.0 返回 2.0），返回类型与字段不变。
  - B-8：实体匹配顺序为精确相等（大小写归一）→ 含 ASCII 字母数字实体按 `(?<![A-Za-z0-9_])...(?![A-Za-z0-9_])` 词边界匹配（非 ASCII 保留子串）→ 候选按名称长度最长优先，杜绝 `AI` 误配 `OPENAI` 等脏边。
- **`search_broad` meta 真实性**：`retrieval_meta` 新增 `fusion_applied: bool` 作为“是否真正执行 RRF 合并”的权威判定（非空未融合单路结果标 `fusion_strategy="single"`, `fusion_applied=False`；空结果集为兼容既有契约保留请求策略名但标 `fusion_applied=False`）。
- **`_set_encryption` 同步布尔标志**：写闸内同步 `self.encrypted = engine is not None` 并清缓存，避免 setter 切换引擎后布尔残留。

### CLI、REST API 与 Webhook（运维与接口安全）

- **`db-backup` 双轮转修复**：`MindForge.create_backup` 未透传 `auto_rotate` 时 CLI 直调底层 `storage.create_backup(..., auto_rotate=False)`，由外层 `_apply_backup_rotation` 统一执行一次；未指定 `--keep` / `MINDFORGE_BACKUP_KEEP` 时不再被底层默认 `auto_rotate=True` 静默按 10 份删旧备份。
- **REST 慢连接超时防护（S-4）**：`BoundedThreadingHTTPServer` 新增 `request_queue_size = 128` 与 `request_timeout`（环境变量 `MINDFORGE_HTTP_READ_TIMEOUT`，默认 `15.0` 秒，非有限/<=0/非法回退 15.0）；handler `setup()` 即对 socket `settimeout`；413 drain 恢复 drain 前超时值（不再恢复 `None` 无限阻塞）；`_read_body` 读超时返回 HTTP **408** 并关闭连接（复用 `_BODY_RESPONSE_SENT` 防二次发包）；连接超时/断连 `handle_error` 仅记简短 warning。
- **`/api/audit` 只读可见性过滤与参数校验（B-6 / B-5）**：新增 `_filter_audit_readable` 批量只读过滤，替代逐条 `mf.get`，不再更新 `access_count`、不触发自动过期写库/审计写入、不解密正文（可见性判定含 trash/expires_at、`privacy.check_access` 与压缩摘要源链路）；`since` 与 `_safe_float` 增加 `math.isfinite` 校验，`NaN`/`inf` 不再绕过过滤或产生异常截断。
- **Webhook 4xx 停止重试**：`event_bus` urllib 降级路径遇到 4xx（含 `HTTPError` 4xx）立即终止重试返回失败，与 `requests` 路径一致；5xx/网络异常仍按退避策略重试。
- **`cmd_export` 死代码清理（B-10）**：非法/不支持格式的兜底分支改为明确报错、关闭资源并返回 `1`（消除不可达 `output = args.output` 死分支）。

### 发布链路与测试质量

- **`publish-pypi.yml` 门禁与幂等统一**：CI 门禁改用与 `release.yml` 同源的 `python3 scripts/release_gate.py`（`--sha` 轮询，`--force` 仅豁免无 run/超时，已完成 failure 仍阻断）；PyPI 跳过判断改为精确查询 PyPI 目标版本 JSON 接口 HTTP 200（不再依赖顶层 `info.version`）。
- **文档与 GitHub 安全设置**：`SECURITY.md` 新增 GHSA 私密漏洞上报主渠道（已开启 GitHub Private Vulnerability Reporting、Dependabot alerts 与安全自动修复）、支持版本与协调披露、escrow/盲索引/明文列威胁模型与 shell history/`.bak` 说明；`RUNBOOK_RECOVERY_KEY.md`、`UPGRADE_AND_MIGRATION.md`、新增 `VERSIONING_AND_DEPRECATION.md`（SemVer、至少提前 1 minor 弃用预告、纯 `X.Y.Z` 工具链限制与 `MemoryConfig` 过渡政策）；master 分支保护必需检查更新为实际 12 个 CI job。
- **测试隔离**：`TestCliMegaBatches` 四个 part 顺序解耦（part4 幂等前置预置 `follow_up` 记录）且临时目录迁至 OS Temp 不再污染仓库根 `.cov_tmp*`，`__ROOT__/` 正斜杠跨平台统一；`test_v576_bitemporal.py` 5 个测试类 setUp/tearDown 完整快照恢复 `os.environ`；`.gitignore` 忽略 `.cov_tmp*`。新增回归测试 **68** 项（2317 → 2385）。

## [6.9.28] - 2026-12-25

🏗️ 架构与可靠性大项落地版：存储物理拆包（968 行外观 + 11 mixin）、core→modules 依赖清零、标准 RRF 主路径融合、加密盲索引与流式向量检索、可选密钥托管恢复（escrow）闭环与 CI 门禁全面升级。

- **全量 2317 项通过**（pytest 2317 collected：2300 passed / 17 skipped / 0 failed，含 wheel 真构建对账 6/6 实跑；本机 Windows 实测）

### Breaking / 行为变化

- **`search_broad` 与 `search_enhanced` 默认融合改为标准 RRF**：默认 `fusion_strategy="rrf"`、`rrf_k=60.0`（新增 `MemoryConfig` 末尾字段 `fusion_strategy: str = "rrf"`、`rrf_k: float = 60.0`；优先级为显式参数 > 环境变量 `MINDFORGE_FUSION_STRATEGY` / `MINDFORGE_RRF_K` > `MemoryConfig`）。需要旧行为时传 `fusion_strategy="legacy"` 或设 `MINDFORGE_FUSION_STRATEGY=legacy` 即可回切。
  - **分数尺度提醒**：RRF 模式下返回 chunk 的 `relevance_score` 为 **RRF 量纲（约 0.016–0.05）**而非原始相似度；依赖原始相似度固定阈值做二次业务过滤的用户需调整筛选方式（改用名次/前 K 截断，或回切 `"legacy"`）。
  - **保持不变项**：`RecallResult` 类型不变（`retrieval_meta` 新增 `fusion_strategy` / `rrf_k` / `fusion_details`；`search_enhanced` 返回 dict 新增顶层 `retrieval_meta` 键，`rerank=True/False` 返回项键集合不变）；单路 `mf.search` / `QueryEngine.search` 分数、排序与 `min_relevance` 语义完全不变；`search_multi` 因 query-priority 契约默认仍为 `"legacy"` 与 `strategy_used="multi:Nqueries"`（显式参数或 env 切 RRF 后标签为 `"multi:Nqueries+rrf"`）。
- **可选密钥托管默认关闭**：`key-recovery` / escrow 为显式 opt-in 功能，不开启时行为与旧版完全一致（纯口令 KDF 派生）。开启托管不会绕过加密本身：escrow 文件与恢复密钥缺一不可解密；口令与恢复密钥（或 escrow 文件）同时丢失仍数学不可逆。
- **加密库新增盲索引表**：启用盲索引的加密库新增 `memory_blind_index` 表（落盘占用增加，不存明文词项）；`rekey` 会同事务将其清空标 `stale` 并按新 `key_generation` 流式重建。该表不计入 `gdpr_report` 原 17 表 `table_counts` 统计口径，但 GDPR 擦除会单独清理它。可用 `MINDFORGE_BLIND_INDEX=0` 禁用。

### 新增功能

- **恢复密钥托管与口令重置（R8）**：`encryption.py` 新增 `generate_recovery_key()`、`create_key_escrow(...)`、`recover_key_from_escrow`、`recover_engine_from_escrow`、`reset_password_with_recovery_key(...)`（恢复密钥前缀 `MFREC1-`）。Escrow 以恢复密钥 AES-256-GCM（AAD 固定 `MFRESCROW1`，不绑路径）加密 DEK，0600 原子写，不含明文密钥。CLI 新增 `key-recovery create` 与 `key-recovery reset-password`（支持 `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD` / `MINDFORGE_PASSWORD` 或 TTY `getpass`；非 TTY 必须 `--yes`；escrow 默认 `<key_file>.recovery.json`；重置经 `.rekey-tmp` 预写 → 全库/归档/`MFENC1` 事务重加密 → `.bak` 备份 → 原子替换 → 用同一恢复密钥更新 escrow，故同一恢复密钥可多次找回；错恢复密钥/篡改/明文库拒绝且不动库）。应急手册见 `docs/RUNBOOK_RECOVERY_KEY.md`。
- **备份轮转（Y5）**：新增 `mindforge/core/backup_retention.py` 的 `rotate_backups`（`keep>=1` 校验，白名单模式 `mindforge_backup_*.zip` / `memory_backup_*.db`，防 symlink/子目录/冷备份/隐藏文件误删，支持 `dry_run`）。CLI `backup` / `db-backup` 新增 `--keep N` 与环境变量 `MINDFORGE_BACKUP_KEEP`：未设或 `0` 不自动删保持兼容；显式 `--keep<1` 或删除失败返回 **rc=2** 且保留新备份；非法 env 只告警不删文件。
- **标准 RRF 纯函数模块**：`mindforge/core/fusion.py` 提供 `reciprocal_rank_fusion(ranked_lists, k=60.0, weights=None) -> List[RRFFusedItem]`（标准公式 `Σ w_i/(k+rank_i)`，支持带权重与 Mapping 输入）。

### 架构与存储重构

- **存储物理拆包（O11 完成）**：`mindforge/core/storage.py` 由 20,363 行拆为 **968 行外观** + `mindforge/core/storage_engines/` 下 **11 个领域 mixin 模块**。拆分前 **304 个方法签名与 71 个模块级导出符号 100% 保留**；`inspect.getsource` 锚点测试全过；`storage_engines/__init__.py` 已加入 `pyproject.toml` packages，真实构建 wheel 包含全部新文件。
- **core→modules 解耦清零（O10 完成）**：`mindforge/core/` 内（唯一白名单装配模块 `mindforge/core/module_defaults.py` 除外）对 `mindforge.modules` 的直接 import 由 **44 处降为 0**（`mindforge.py` 42 处 + `embedding.py` 2 处全部收口）；`default_module_factories()` 统一注册 **44 个**工厂键，`ModuleRegistry` 保持懒加载与实例缓存语义；`ports.py` 新增 `ModuleRegistryPort` / `ModuleDefaultsPort` / `RankedFusionPort`。永久 AST 守卫测试钉住分层边界。

### 检索与存储容量

- **加密 fuzzy 盲索引扩容（R3）**：新增 keyed-hash 盲索引表 `memory_blind_index(token_hash, memory_id)`，HMAC 子密钥由 DEK 域分离派生（明文词项不落盘），写/更新/批量写事务内同步维护。加密 `fuzzy_search` 在候选窗口确实截断（`total_cand > candidate_limit`）时优先按盲索引命中票数聚合召回**超出候选窗口的老记忆**（50,050 条规模实测最老目标可命中）；0 命中或窗口充足回退原窗口路径（小库拼写容错与旧截断元数据语义不变）。`MINDFORGE_BLIND_INDEX=0` 可禁用，`MINDFORGE_FUZZY_CANDIDATE_LIMIT` 仍为候选安全上限并透传截断元数据。
- **加密向量流式扫描**：`vector_search` 取消默认 10 万条扫描硬顶，改为流式分块 + 有界最小堆（内存 **O(top_k)**），100,050 条规模实测最老目标向量可召回；新增可选 `max_scan` 参数按需限量。
- **FTS 硬删修复**：修复硬删加密记忆对 contentless FTS5 执行 delete 导致 `database disk image is malformed` 的问题。
- **本地 A/B 实测（无外部 LLM）**：中文换说法 24 问 Recall@10 均 1.0000、MRR `0.9583` → `0.9792`（+0.0209）；10 个多视角实体查询 Recall@10/MRR 均 1.0；合成 3 路异尺度 200 问 Recall@10 `0.4575` → `0.7362`（+0.2787），MRR `0.8499` vs `0.8368`（-0.0131）。**本版未重跑 LoCoMo 外部 LLM judge**（最新全量复跑仍 75.78%，75.83% 为 v6.8.8 差分最优）。

### 工程与 CI / 发布门禁

- **mypy 1.14.1 门禁扩至 10 模块**：在原有 5 个基础上新增 `lang.py`、`ports.py`、`fusion.py`、`query.py`、`module_defaults.py`，0 error 且未加 `disable_error_code`。
- **CI 新增真实 Docker job**：`ci.yml` 新增 `docker` job（`docker (build & smoke)`）在 `ubuntu-latest` 真实 `docker build` 并跑 `scripts/docker_smoke.py`（非 root、无挂载与 named volume 两种 `/data` 可写、`MindForge-mcp --help`、Content-Length 帧 MCP stdio `initialize` / `tools/list` 90 工具、Healthcheck/User 元数据）。Docker 真实构建与容器冒烟由 CI `docker` job 执行验证（本机无 docker daemon，以 GitHub Actions 该 job 通过结果为准）。
- **发布门禁防竞态**：`release.yml` 门禁改为 `scripts/release_gate.py` 轮询（最长 45 分钟，有已完成 success 即放行、有进行中 run 等待、全失败/无运行立即拒、已完成红 CI 连 `--force` 也不豁免），修复同 SHA 同时推 master+tag 时 Release 误拒。
- **构建依赖与覆盖率门禁**：`requirements-dev.txt` 补 `build==1.6.1`、`setuptools==84.2.1`、`wheel==0.48.0`，使 wheel 构建对账测试不再 skip；CI 覆盖率门禁上调至总覆盖率 `--cov-fail-under=75`（≥75%）与 `encryption.py` 行覆盖率 ≥85%（85.0），并新增 `fusion.py` 与 `backup_retention.py` 行覆盖率门禁均 ≥85%；本机 Windows 全量实测总覆盖率 **79.01%**、`encryption.py` **93.33%**、`fusion.py` **100%**、`backup_retention.py` **97.14%**。
- **工具脚本修复**：`scripts/release.py` 的 `PIN_TEST_FILES` 补齐 `test_v694_packaging_dashboard.py` 与 `test_v6928_storage_split.py`，测试计数扫描支持 4 位及以上与逗号分隔数字，`apply_bump` 改为精确点位替换避免污染历史条目并覆盖全部 5 处官网计数与 `CITATION.cff`。

## [6.9.27] - 2026-12-25

🔐 安全与可靠性加固 + 加密库全入口解锁：rekey 与派生文本列加密收敛、加密库 MCP/daemon 口令解锁、备份恢复与 `doctor --fix` 护栏、REST/MCP/HTTP embedding 边界加固与 CI 质量门禁升级。

- **全量 2145 项通过**（pytest 2145 collected：2128 passed / 17 skipped；较 v6.9.26 的 2048 项净增 97 项测试，新增 6 个 `test_v6927_*` 专项测试文件）。

### 安全修复

- **rekey 与派生文本列加密**：`rekey` 在单事务内重加密 `memories`、`archived_memories` 及 v6.9.27 起默认加密的 `memory_evolutions.from_preview/to_preview/reason`、`memory_notes.content`（`"MFENC1:" + JSON(EncryptedBlob.to_dict())` 前缀格式，读取透明解密、兼容历史明文行；空串/NULL 不膨胀）。该文本列保护独立于 `MINDFORGE_ENCRYPT_DERIVED`（该开关仍只控制向量 v2 `MFv2` blob）。
- **KDF 与密钥文件加固**：KDF legacy 分支统一经 `KDFParams.from_dict` 下限校验（scrypt N≥4096、PBKDF2 ≥60,000，防参数降级绕过）；`_write_key_file` 原子写入并设置权限；口令错误/未解锁守卫 fail-closed。
- **插件安全与加载契约**：`install_plugin` 安装前显式拒绝一切符号链接（含源目录本身 symlink 与目录/文件 symlink）和非普通文件，默认限制体积 `max_bytes=20MB`、文件数 `max_files=200`；插件改为初始化阶段加载一次（受 `MINDFORGE_PLUGIN_AUTOLOAD` 与新增 `MemoryConfig.auto_load_plugins=True` 控制）或显式 `load_plugins(force=True)`，检索热路径只读缓存词表、不再隐式 `exec_module`。
- **HTTP embedding SSRF 防护**：拦截云元数据与链路本地地址，私网地址默认拦截并可用环境变量显式放行；响应体上限 16 MB。
- **REST API 边界加固**：`Host`/`Origin` 白名单校验（不符返回 403）；无有效 Bearer 时非 `application/json` 的显式 Content-Type 返回 **415** CSRF 防护；`MINDFORGE_ADMIN_KEY` 精确守卫 `/api/meta/report` 与 `/api/meta/privacy`（支持 `X-Admin-Key` 或 Bearer admin key），`/api/stats` 与 `/api/gdpr/*` 保持 `_global_admin_allowed` 本机无 key 上下文约束；`/api/health` 在 `critical` 状态返回 HTTP **503**（最小指纹响应体不变）。
- **MCP 健壮性与工具级治理**：畸形 `params`/`_meta` 类型守卫（防进程崩溃，返回规范 JSON-RPC 错误）；`MINDFORGE_MCP_DISABLED_TOOLS` 支持按名单禁用工具（先于只读检查，写 stderr 审计不记参数明文，抛 `-32601`）；`MINDFORGE_READONLY=1` 对非 48 个只读白名单工具返回 `isError: true` envelope；`TOOL_SCHEMAS` 对外保持 90 个工具。
- **导入器护栏**：`MAX_IMPORT_MESSAGES=20000` 真正生效；畸形消息字段防御；`_safe_json_loads` 增加嵌套深度与大小护栏。
- **配置旋钮标记**：`MemoryConfig` 中未接线的自动巩固旋钮（`auto_consolidate`、`consolidate_interval_hours`）标记 deprecated（未接线、无后台调度器，请显式调用 `m.consolidate()`）。

### 数据可靠性

- **rekey 与跨进程密钥一致性**：CLI `rekey` 修正默认 `.key` 路径解析（修复 `Path(None)` TypeError）；`key_generation` 跨进程轮换检测——检测到其它进程已轮换密钥时，写操作/rekey 抛 `SecurityError` 防止旧密钥覆盖新数据；`close()` 幂等且线程安全。
- **在线 ZIP 备份与原子恢复**：`MindForge.backup(output_path=None, include_key=True)` 使用 SQLite 在线备份快照（含已提交 WAL）+ `integrity_check` → 原子写 ZIP（含 `memory.db`、`config.json`、`manifest.json` 及可选 `.key`）并 best-effort `chmod 0600`（含 key 路径安全校验与 CLI 含密钥红字提示）；`MindForge.restore_backup`（静态方法，恢复 ZIP）执行预检、现库/现密钥冷备份（保留 `.pre-restore-cold-*` 目录供人工回滚，返回新增 `cold_backup_dir`）、清 `-wal/-shm`、原子替换与失败自动回滚。
- **存储层 `.db` 恢复与 CLI 对齐**：`StorageEngine.restore_backup(backup_path, create_backup_before=True)` 与 CLI `db-restore`（`cmd_db_restore` 已修正为调用 `cm.storage.restore_backup`）职责与 ZIP 恢复（`backup-restore`）清晰分离，恢复前自动备份并做完整性校验与回滚。
- **`doctor --fix` 护栏**：强制前置备份；坏库或加密状态不一致拒绝修库；非 TTY 未传 `--yes` 时跳过破坏性修复步骤。
- **GDPR 防呆与报告**：`gdpr_erase_all` 默认擦除前备份失败即中止删除（含密钥副本失败；`force=True` 可显式容忍失败继续，明文库无 `.key` 不误伤；`MindForge.gdpr_erase_all(backup=True, actor=..., force=False)` 门面已透传 `force`）；`gdpr_report` 新增 `table_counts`（17 表精确计数）与 `tables_tracked=17`，保留 `data_categories` 原 5 键兼容。`gdpr_export_all` 仍导出原 5 表原始行，文档已如实区分。

### 检索与入口

- **加密库 fuzzy 候选与确定性**：加密库 fuzzy 候选优先新记忆（`created_at DESC`）；候选上限默认 **50,000**（可用 `candidate_limit` 或环境变量 `MINDFORGE_FUZZY_CANDIDATE_LIMIT` 覆盖，`<=0` 不限），截断时写入 `RecallResult.fuzzy_candidate_truncated`、`warnings` 与 `retrieval_meta` 提示可感知；`vector_search` 暴力扫描排序确定化；`get_indexable_documents` 改流式 `fetchmany`。
- **索引与查询开销收敛**：`_fts_vocab_cache` 增加 TTL 与容量上限；读路径去除多余 DDL；`restore_archived` 缓存失效修复；`_sanitize_html` 不再对 10k 后内容静默截断。
- **写入与迁移正确性**：`batch_add` 支持可选 `chunk_size` 分批提交并补审计记录；迁移改为先执行 SQL 后盖章 `schema_version`（修复 0002 非每次重跑问题），`_init_db` 显式事务。

### 接口解锁与可运维

- **加密库全入口口令解锁**：MCP（`--password` 或 `MINDFORGE_PASSWORD`，环境变量优先）与 daemon（`MINDFORGE_PASSWORD`）支持解锁加密库；未提供口令或口令错误仍 **fail-closed 拒绝启动（MCP 退出码 2）**，日志不记录口令。Python SDK 加密库使用 `init_with_password(password)` 解锁。
- **daemon 加固与新命令**：单行上限 16 MB；参数类型/范围夹紧；SIGTERM/SIGINT 优雅 checkpoint + close；新增 `memory-report` 命令（CLI 同步新增 `memory-report`；MCP `stats` 附 `memory_report` 摘要）。
- **运维与部署**：CLI `deploy` 增加数据库所在卷磁盘检查并修正 KDF 文案；REST 支持优雅关闭 close 引擎与可选 JSON 日志（`MINDFORGE_LOG_LEVEL` / `MINDFORGE_LOG_JSON`）；新增 `MINDFORGE_FAIL_ON_NETWORK_FS=1` 网络盘 fail-closed 选项；注册 `none` embedding 后端避免无向量环境异常降级；Dockerfile 改为本地源码锁定安装 + 非 root `USER mindforge` + `VOLUME` + `HEALTHCHECK`；`filelock` 释放异常不再掩盖原始异常。
- **渐进式架构端口**：新增 `mindforge/core/ports.py`（`StoragePort`/`IndexPort`/`PluginRegistryPort`/`EventBusPort` 静态 `Protocol` 契约，不做运行时强校验）与门面 `ModuleRegistry` 惰性模块装配注册表（详见 `docs/ADR-002-layering-and-ports.md`）。

### CI、测试与文档

- **CI 门禁升级**：新增独立 `lint` job（ruff 0.17.6，0 豁免）与 Dockerfile 静态检查；覆盖率总门禁 `--cov-fail-under=55`（实测总覆盖率 **63.27%**，21,800/34,458 行）、`encryption.py` 覆盖率门禁 **60%**（实测 **88.13%**）；mypy 范围扩至 `types`/`encryption`/`filelock`/`paths`/`version` 5 个文件（mypy 1.14.1 实测 0 error）。清理脚本与测试中的硬编码绝对路径。
- **测试规模**：新增 6 个 v6.9.27 专项契约测试文件并修正旧测试装置/路径问题，测试收集数由 2,048 增至 **2,145**（全量基线预期 2,128 passed + 17 skipped，以 CI 最终输出为准）。**本版未重跑 LoCoMo 判分**：最新全量独立复跑判分仍为 **75.78%**（1,505/1,986，j3），v6.8.8 差分协议最优基线为 **75.83%**（1,506/1,986）；原始逐题结果自 v6.9.21 起不随主干入库，可从历史 git tag 检出。
- **声明纠错与文档体系补齐**：纠正 README/SECURITY 中认证 `anonymous` 误述（默认 401 fail-closed，`anonymous` 为认证后受限身份）、`MINDFORGE_ENCRYPT_DERIVED` 仅向量范围、GDPR 5/17 表口径；`SECURITY.md` 增加威胁模型与 opt-in 出站面并把特定 CVE 绑定改为依赖地板 + pip-audit；新增 `docs/RUNBOOK_KEY_RECOVERY.md`、`docs/BACKUP_AND_RESTORE.md`、`docs/UPGRADE_AND_MIGRATION.md`、`docs/TROUBLESHOOTING.md`、`docs/REST_API.md`（67 分发点）、`docs/MCP_TOOLS.md`（90 工具）6 份运维/接口参考与 `docs/ADR-002-layering-and-ports.md`；修正 `75.78%` 全量最新 vs `75.83%` 差分最优口径、3.0 ms 常驻已水合与 ~700MB TF-IDF 内存口径、`from mindforge.adapters import ClaudeCodeAdapter`、dashboard/integrate v6.8.0 等声明；`LAUNCH.md` 去除年龄/学历身份反差叙事并修正逐题结果可复现表述。

### 版本兼容与已知事项

- **行为变化提醒**：`MemoryConfig` 新增 `auto_load_plugins=True`（默认仍加载插件，但时机移至初始化阶段而非首次检索；可用环境变量或配置关闭）。`restore_backup` 恢复后保留 `.pre-restore-cold-*` 冷备份目录供人工回滚（不会自动删除，需自行确认后清理）。
- **部署验证边界**：本机环境对 Dockerfile 做了静态检查与 CI 配置校验，**未实际执行 `docker build`**；容器构建验证以 CI/目标环境实测为准。
- **架构演进路线（诚实边界）**：物理拆分约 1.9 万行的巨型 `storage.py`、以标准 RRF 替换当前小样本调参的融合权重、引入 ANN 向量索引这三项架构性大项已在 `docs/ADR-002-layering-and-ports.md` 记录路线与权衡，留待 **v7.x** 渐进演进，本版未宣称完成这些重构。

## [6.9.26] - 2026-12-23

🔧 wheel 打包热修：补进内置插件入口 `plugin.py`。v6.9.25 是功能版，
本版是它的发布物修复——PyPI 版本不可变，6.9.25 wheel 保持原样不再
发布，本版为唯一干净 wheel。

- **问题**：PyPI 6.9.25 wheel 里 `zh-business-pack` 只有 manifest.json、
  缺入口 `plugin.py`（package-data 只配 `builtin/*/manifest.json`——
  非包目录里的非模块 .py 不会被 setuptools 自动收录）。后果：pip /
  wheel 安装用户加载内置插件报「入口 plugin.py 不存在」，词表注入
  钩子整体失效（有界错误、不崩，core 中文词表不受影响）；源码安装
  与本地测试完全看不出，只有真构建才能抓到。
- **修复**：pyproject package-data 补 `builtin/*/plugin.py`；
  test_v694 的 wheel 内容契约扩展为
  `test_wheel_contains_dashboard_and_plugins`（真构建钉住 registry /
  manifest / plugin.py 三件，v6.9.4 F1 dashboard 漏打包同一手法）。
- **复核**：本地真构建 wheel 三件套齐全；pip-audit 0 漏洞；bandit
  -lll 0 High；全量测试通过。
- **全量 2048 项通过**（pytest 2048 collected：2044 passed / 4
  skipped，以 CI 输出为准）。诚实边界：本版未重跑 LoCoMo 判分
  （LLM API 欠费），最新判分仍为 75.78%（refuse-retry 折算 77.14%）。

## [6.9.25] - 2026-12-23

🀄 中文语义检索 + 插件生态 v1：零依赖检索补上中文语义层，生态机制
（manifest 契约 / 有界隔离 / 词表注入）立起来，官方首个内置词包插件
随包分发。版本号跳过 6.9.24。

- **中文语义层（零依赖）**：自研 `modules/zh_lexicon.py`（110 组同义词
  + 21 条缩写，覆盖会议/协作、决策/汇报、人事/组织、财务/业务、开发/
  运维、学习/生活/情绪域），并入 `QueryExpander` 默认词表参与查询
  扩展——检索前把查询映射到同义表达，词面索引（FTS5 trigram /
  TF-IDF bigram）即可召回「换了说法写」的记忆。
- **CJK 整词匹配修复**：分词袋只切 2/3-gram，≥4 字词条（会议纪要、
  需求变更、活动复盘…）此前永远命中不了；expand 改为对原始查询做
  子串包含匹配，与分词解耦，词条长度不再受限。
- **诚实数字**：自建 24 条「换说法」中文评测集（24 记忆 + 24 查询，
  查询词与记忆词刻意不同但在同义组内）hit@3 从 79%（19/24）提到
  96%（23/24），`scripts/eval_zh_semantic.py` 可复跑。该数字衡量词表
  对换说法召回的增量，不是通用中文语义理解能力（那是 embeddings
  后端的事）；评测集由词表反推构造，非公开学术基准。
- **插件生态 v1**：`mindforge/plugins/`（manifest 契约校验：缺字段 /
  api_version 不符 / 入口不符拒绝加载；发现只限内置 builtin/ 与用户
  目录；单插件失败有界隔离，不拖垮检索主路径）；CLI 新增
  `MindForge plugin list|info|create|install|uninstall|search`；
  `MINDFORGE_PLUGINS_DIR` 环境变量隔离多实例。钩子面 v1 收窄为
  词表注入（add_synonym / add_abbr 直达 QueryExpander）与 EventBus
  事件订阅；门面 `_plugin_expansion_vocab` 懒加载 + 实例内缓存，
  失败返回空不阻塞检索。
- **官方首个内置插件 `zh-business-pack`**：25 组业务同义词（销售/
  运营/履约/排班）+ 8 条业务缩写，随 wheel 分发（pyproject 补
  packages 与 package-data，打包对账同步），演示词表注入钩子。
- **安全面（如实告知）**：插件是可信代码、加载即执行、无沙箱
  （docs/PLUGIN_SDK.md 写明全部边界）；远程安装 v1 不做（registry
  只做目录检索，拉远程代码执行的风险大于收益）；安装路径过 CLI
  路径校验体系（防遍历 / symlink），内置插件不可卸载。
- **README 双语新增「中文语义 + 插件生态」小节**；docs/PLUGIN_SDK.md
  含诚实边界（可信代码/无沙箱/远程安装不做/钩子面收窄口径）。
- 新增 28 项契约（tests/test_v6925_zh_plugins.py：词表自检与规模、
  CJK 包含匹配、缩写还原、显式关断、manifest 契约、生命周期往返、
  有界隔离、端到端换说法召回、内置插件词表直达检索、CLI JSON
  契约、SDK 文档诚实边界），测试数 2020 → **2048**。
- **dev 依赖审计面收窄**：matplotlib / reportlab 移出 requirements-dev
  ——两者仅 benchmarks/generate_report.py 使用（运行时/测试不导入），
  传递依赖 pillow 13.0.0 触发 GHSA-rr9w-vmjp-9cg9
  （CVE-2026-137940），上游无修复版发布（PyPI 最新即受影响末版），
  pip-audit --strict 无法通过升级解决；报告生成改手动安装口径，
  pillow 出修复版后重新评估。v575 reportlab 双 pin 契约同步改写。
- **GIF 帧数契约去 PIL 化**：test_v6922 的多帧断言改为纯字节解析
  （与 PIL n_frames=90 交叉验证一致）——CI 环境不再安装 pillow，
  契约语义不变。
- **全量 2048 项通过**（pytest 2048 collected：2044 passed / 4
  skipped，以 CI 输出为准）。诚实边界：本版未重跑 LoCoMo 判分
  （LLM API 欠费），最新判分仍为 75.78%（refuse-retry 折算 77.14%）。

## [6.9.23] - 2026-12-21

🎯 记忆可携带权（Memory Portability）：让用户把在 ChatGPT / Claude 等
平台上的记忆带回 MindForge，跨工具跨平台带着记忆走。本版是导入面的
**缺口收口**（导入面 v6.0.0 起已有平台嗅探 / 噪音过滤 / dry-run /
200MB 护栏），不是绿地新功能。

- **官方导出 ZIP 直吃**：ChatGPT / Claude「导出数据」是 ZIP 压缩包，
  此前 `import-chat` 只认 `.json`（`_ALLOWED_IMPORT_EXTS` 白名单），
  用户必须手动解压。新增 `importer.load_export_file`：JSON 直读；
  ZIP 在内存中解析（ZipFile.open），优先挑 `conversations.json`，
  其余 JSON 成员按体积兜底；zip-slip 成员（`/` 前缀或 `..` 组件）
  跳过、单成员体积超 `MAX_EXPORT_SIZE` 拒绝、无 JSON 成员报中文
  错误。CLI 白名单补 `.zip`，其余导入命令不受影响。
- **官方口径顶层数组解析**：真实导出的 `conversations.json` 是顶层
  数组（ChatGPT 每项含 `mapping`、Claude 每项含 `chat_messages`），
  此前 `detect_platform` 只认 accounts / conversations 包裹变体，
  真实导出直接报「未识别到有效对话」。现在顶层数组可嗅探平台，
  `parse_chatgpt_export` / `parse_claude_export` 接受 dict 或 list，
  多会话全量解析（此前只解析最后一个会话口径为测试 fixture 习惯，
  非官方口径）。
- **体积护栏位置契约同步**：v6.1.2 契约「CLI 必须在解析前拦截体积」
  的锚点从 `json.load(f)` 改为 `load_export_file(path)`——护栏语义
  不变（`export_size_error(os.path.getsize(...))` 仍在解析前执行），
  只是解析入口换成 ZIP 感知版本。
- **README 双语新增「记忆可携带权」小节**：ZIP 导入命令、dry-run、
  export-md / export-obsidian 带走命令，链接
  `docs/MEMORY_PORTABILITY.md`（含诚实边界：导入的是用户消息画像
  记忆，非逐条聊天记录复刻；gdpr-erase 仍可整体带走）。
- **首屏对比 GIF 打磨**：chrome 标题改为「Cursor / any LLM chat ·
  Day N · (simulated)」（B 帧 Cursor 编辑器场景），AFTER 仍为真实
  subprocess CLI stdout（stderr 丢弃、--json 模式），`simulated`
  标注与 alt 文本保留。
- 新增 18 项契约（tests/test_v6923_portability.py：顶层数组检测/
  解析、ZIP 优先成员/兜底/zip-slip/炸弹护栏、`_safe_import_path`
  放行 .zip、dry-run 不落库、真实导入后 user_preference 标签可召回、
  可携带权文档与双语 README 引用）。
- **全量 2020 项通过**（pytest 2020 collected：2016 passed / 4
  skipped，以 CI 输出为准）。诚实边界：本版未重跑
  LoCoMo 判分（LLM API 欠费），最新判分仍为 75.78%（refuse-retry
  折算 77.14%）。

## [6.9.22] - 2026-12-21

一行命令体验入口收口：README 首屏「接入前后对比」GIF + Docker 用法
注释 + 首屏数字纠偏。核心体验本身（`MindForge demo`，约 2 秒跨进程
召回）为 v6.7.10 已落地能力，本版补齐对比叙事与契约。

- **README 首屏「接入前后对比」GIF**：`docs/assets/before_after.gif`
  （389 KB，90 帧，生成脚本 `scripts/make_before_after_gif.py`
  入库可复现）。BEFORE——普通 LLM 跨会话翻脸不认人；AFTER——
  MindForge 教一句话、进程退出、新进程依然召回。真实性契约与
  demo.gif 同款：AFTER 每一行都来自真实 subprocess 运行的 CLI
  stdout（两次调用即两个独立进程），BEFORE 是模拟画面且帧内标题与
  alt 文本均显式标注 simulated——不冒充真实记录。
- **一行命令入口如实记录**：`pip install mindforge-memory &&
  MindForge demo` 既有可用（v6.7.10），README 首屏 GIF 之外原
  demo.gif 保留在 60 秒验证区。
- **Docker 入口（部分暂缓，如实记录）**：Dockerfile 具备 demo 一行
  命令用法（`docker run --rm --entrypoint MindForge <image> demo`，
  一次性临时库不落卷）；ghcr.io 自动发布工作流因 PAT 缺 workflow
  scope 无法推送（与 CI Ruff lint 步骤同批），workflow 内容已存档
  待 12.25 Classic PAT 上线。README 在镜像实际发布前不宣称 docker
  命令可用。
- **README 首屏数字纠偏**：中英 README 硬实力条「1,895 tests」为
  v6.9.10 时代陈旧口径，修正为当前实收 2,002（docs guard 只护官网
  五处，README 口径本轮一并人工对齐）。
- 新增 4 项契约（tests/test_v6922_demo_entry.py：GIF 入库与体积
  上限（>100KB / <5MB）、多帧、双语 README 首屏引用 + simulated
  标注、生成脚本真实性契约），测试数 1998 → **2002**；全量
  **2002** 项通过（1998 passed / 4 skipped）。
- 诚实边界：本版未重跑 LoCoMo 判分（LLM API 欠费），最新判分仍为
  v6.9.11 的 75.78%（refuse-retry 折算 77.14%）。

## [6.9.21] - 2026-12-21

外部双评估修复包（安全 A- 清单 M-2…M-5/L-2/L-4 + 质量 3.5 快赢项）：
逐条核实后落地 4 项代码修复 + 2 项文档约束 + 1 项工程化补齐，报告
不实项如实澄清。M-1（工作区路径校验）已由 v6.9.20 `_safe_path` 覆盖。

- **SQL 标识符白名单（M-2，低，潜伏型）**：GDPR 报表/导出/擦除的
  表名与排序列此前经 f-string 拼接（当前调用方全是硬编码字面量，
  无外部输入入口——审计同样确认）。修复：新增 `_GDPR_TABLES` /
  `_GDPR_EXPORT_ORDERS` 白名单，`_count`/`_all`/擦除循环入口对未知
  标识符直接 `ValueError`，不依赖「现在没有外部输入」作为长期防护；
  v6 预览通道列表查询改为四条完全静态 SQL 字面量（bandit B608 该
  两处清零，owner 值仍走参数化）。
- **已存在密钥文件权限收紧（M-3，低–中）**：`os.open(..., 0o600)`
  的权限位只在文件新建时生效，已存在的 0o644 密钥文件截断重写后
  权限不收紧。修复：open 后无条件 `os.fchmod(fd, 0600)`。复查全仓
  其余 14 处密钥/导出 chmod 路径（mindforge.py ×6、storage.py ×3、
  cli/main.py ×3 等）均为「写完再 chmod」语义，天然覆盖已存在文件，
  无同类缺口。
- **SSRF DNS rebinding TOCTOU 收口（M-4，低）**：SSRF 校验与实际
  建连之间存在二次解析窗口（校验时公网 IP、连接时重绑定到内网 IP
  可绕过）。修复：新增 `_validated_addrinfo` + `_ssrf_pinned_delivery`
  ——域名 URL 解析校验通过后，投递期间让 `socket.getaddrinfo` 对该
  主机名只返回已校验 IP（requests 与 urllib 两条投递路径统一覆盖，
  连接层复用同一解析结果）；字面量 IP URL（含 127.1/0x7f000001 等
  非规范写法）不经过 DNS，无 rebinding 面，直接放行。全局补丁期间
  以模块级锁串行化（安全不变式不依赖该锁：任何并发场景下返回的
  都是通过校验的 IP 集合）。
- **部署边界文档约束（M-5 + L-4）**：`docs/DEPLOYMENT_SECURITY.md`
  明确 noauth 模式仅限单用户本地主机（不得桥接/转发到网络）、stdio
  信任模型边界（不得桥接网络/套接字/不可信进程，网络化部署必须配
  `MINDFORGE_MCP_SECRET`）；新增「Webhook 接收端义务」——接收方必须
  重算 HMAC 并常量时间比较 `X-MindForge-Signature`、校验负载
  `timestamp` 防重放；checklist 补「Webhook 仅配置可信地址」。
  noauth 一次性风险告警日志已存在（此前版本已落地），无需改代码。
- **hash() 用途澄清（L-2）**：`EncryptionEngine.hash()`（SHA-256 无盐）
  docstring 明确仅用于完整性校验/指纹比对，凭据派生必须走
  PBKDF2/scrypt；复核全仓无调用点将其用于凭据。
- **宽泛异常定性（L-1，本版不改）**：全仓 `except Exception` 约 305 处
  复核——报告所引「裸 except: 1 处」实为注释文本，无真实裸 except；
  安全关键路径（解密/2FA/路径守卫/SQL 擦除）失败路径均抛
  SecurityError/ValueError 或留上下文日志，未发现静默吞错升级为
  数据损坏的实例。逐点收窄列入 v7.x 工程债（与质量报告 P1 同项）。
- **Ruff 配置固化 + CI lint 门禁（质量报告快赢）**：仓库此前无 Ruff
  配置、CI 无 lint 步骤（lint 一直靠外部临时命令）。`[tool.ruff]`
  入 pyproject.toml（F/E7/E9/W6/B/PLE，与发布电池同款选择器，
  当前 0 违规），`ruff==0.17.6` 入 requirements-dev.txt，ci.yml
  静态检查 job 新增 Ruff lint 步骤。
- **报告不实项澄清（如实记录）**：质量报告「tests/
  test_v566_encrypted_search.py 为 0 字节空文件」不实（9,244 字节、
  含用例）；「实测 626 个用例 / 25 个测试文件」与仓库实况（1998
  collected / 125 文件）不符，疑似基于 PyPI wheel 或部分检出运行；
  「README 测试数与实测不符」基于其错误口径，不采纳（仓库口径
  以 CI 实际收集数为准）。L-3（benchmarks/results 约 15 MB 入库）
  迁出需重写主干历史，属破坏性操作，待维护者决策后另行处理。
- 新增 11 项回归契约（tests/test_v6921_audit_fix.py），测试数
  1987 → **1998**；全量 **1998** 项通过（1994 passed / 4 skipped）。
- 诚实边界：本版未重跑 LoCoMo 判分（LLM API 欠费），最新判分仍为
  v6.9.11 的 75.78%（refuse-retry 折算 77.14%）。

## [6.9.20] - 2026-12-21

外部安全审计修复包：6 项发现逐条核实，3 项真问题清偿（KDF 内存
DoS / 2FA 竞态 / 工作区路径校验），1 项文档缺口补齐，2 项设计权衡
如实入档。

- **KDF 内存墙乘积封顶（内存 DoS，中）**：scrypt N（≤2^22）与
  r（∈{1,8}）此前独立放开，最坏组合 128·2^22·8 = 4 GiB——不可信
  输入（密钥文件/加密头）单次派生即可耗尽内存；原注释
  「≤4 GiB（r=1 时）」写错（r=1 是 512 MiB，4 GiB 在 r=8）。
  修复：`KDFParams.from_dict` 增加 `128·N·r ≤ 1 GiB` 乘积累加封顶，
  单独合法、组合超标的参数同样拒绝；现网全部真实参数（默认
  N=2^16, r=8 = 64 MiB；历史 PBKDF2 60k/600k）不受影响。
  旧契约 test_n_upper_bound 同步改用 r=1 测 N 边界。
- **2FA 竞态加固（中）**：privacy 的 `_verified_2fa_sessions` /
  `_2fa_fail_counts` / `_2fa_locked_until` 三个内存字典此前无锁
  （`_grants_lock` 只护 grants），REST 多线程并发验证存在
  check-then-act 竞争（最坏 fail-count 丢失更新 → 锁定绕过/误锁）。
  修复：新增 `_2fa_lock`，验证与 TOTP 路径整体持锁原子化。
  sqlite 异常处理补 guarded rollback（`conn.in_transaction` 才回滚——
  storage 各写方法自带 commit，正常路径无未决事务，盲目 rollback
  反而有干扰共享连接的风险，故不采用无守卫回滚）。
- **工作区路径校验统一 + mirror 抢救收编（低）**：`search()`/
  `_path_for()`/mirror unlink 此前直接 `root / rel`（rel 来自可编辑
  的 workspace-map，symlink 场景与 expand 同构）——统一走
  `_safe_path`（is_relative_to + resolve 双重校验），越界 rel 不再
  读写工作区外文件。审计指出的「sync 里 rename+content 被 continue
  跳过」实测不成立（unchanged 分支 continue 前已更新 map）；真实
  缺口在 mirror：陈旧副本 unlink 前不做内容对比，改名+改内容后直接
  mirror 会丢失未收编编辑。修复：unlink 前与库内正文对比（与 sync
  同口径尾随宽容），不一致时先抢救收编进库再清理副本
  （mirror 返回值新增 `conflicts` 计数）——不丢数据，也不产生
  同 id 双副本的 sync 排序翻转。
- **README 加密表述补准确边界（文档）**：加密对象为正文，派生索引
  （向量/知识图谱实体/审计明细）默认明文、可显式开启
  `MINDFORGE_ENCRYPT_DERIVED`（与 SECURITY.md v6.7.6 口径对齐）。
  README 中英双语 + 官网 hero 同步。
- 设计权衡如实入档（本版不改）：GCM nonce 为随机 12 字节/条
  （NIST 同 key ~2^32 条上限），计数器 nonce 需崩溃安全的持久计数器，
  现阶段风险大于收益，先记账方案排 v7.x；blob `salt` 字段仅作 AAD
  绑定、不参与密钥派生，字段名兼容不改、文档写清。bandit 降 -ll 需
  先定性 71 项 Medium（bench 评测脚本 urlopen 等），排 v7.1。
- 新增 11 项回归契约（tests/test_v6920_security_patch.py），测试数
  1975 → **1987**；全量 **1987** 项通过（1983 passed / 4 skipped，
  其中 1 项 symlink 契约在无权限环境跳过）。
- 诚实边界：本版未重跑 LoCoMo 判分（LLM API 欠费），最新判分仍为
  v6.9.11 的 75.78%（refuse-retry 折算 77.14%）。

## [6.9.19] - 2026-12-20

daemon 错误契约修复版：daemon 协议对抗探测挖出 1 处内部异常
类型泄漏并清偿。daemon add 在 facade 校验之前调用
`taxonomy.suggest_category(content)`，`content=None` 时裸
`AttributeError: 'NoneType' object has no attribute 'lower'`
直接进了协议错误——客户端看到的是内部异常堆栈细节而非契约错误。

- **categorizer None / 非 str 守卫（错误契约，中）**：
  `suggest_category` 对非 str / 空白内容回退 `"general"`，
  `suggest_tags` 同样回退 `[]`。daemon add `content=None` 现在
  返回 facade 的可读契约错误 `ValueError: content 必须是 str
  类型`，空串 / 空白返回 `ValueError: content 不能为空`——
  内部异常类型（AttributeError）不再泄漏进协议错误。
- daemon 协议对抗探测（通过，不加防护）：坏 JSON、空行、缺
  method、未知命令、2MB 单行——全部有界错误响应、进程存活、
  exit 0；`content` 超 1,000,000 字符有界 `ValueError`。
- CRLF 内容经 daemon add 存库保真（`\r\n` 原样保留），
  daemon search / adaptive-search 命中。
- 新增 4 项回归契约（tests/test_v6919_daemon_error_contract.py：
  categorizer 守卫 2 项 + daemon 错误契约 2 项），测试数
  1971 → **1975**；全量 **1975** 项通过（1972 passed /
  3 skipped）。
- 诚实边界：纯修复版，未重跑 LoCoMo 判分（LLM API 欠费），
  最新判分仍为 v6.9.11 的 75.78%（refuse-retry 折算 77.14%）。
- 发版后补记（2026-12-20）：版本号全量复查发现 CITATION.cff
  自 v6.9.10 起漏更（漂移 9 个版本，一致性守卫此前未覆盖该文件）。
  已同步至 6.9.19 / 2026-12-20，并在 docs 守卫中新增 2 项断言
  （CITATION.cff version = version.py、date-released = CHANGELOG
  最新版日期），守卫 128 → 130 项。纯元数据修正，PyPI 包内容
  不变，不发新版本。

## [6.9.18] - 2026-12-19

对抗性探测版：12 类边界输入实测打在文件工作区与 REST 面上，
挖出 2 处「静默内容变异」真缺陷并清偿（都是 mirror → sync 循环
把文件层排版规范化误判为外部编辑，进而改写库内容）：

- **CRLF 内容静默变异（数据保真，高）**：默认 `read_text` 的
  universal-newlines 把 `\r\n` 翻译成 `\n`——库内容
  `"第一行\r\n第二行\r\n"` 经 mirror 写文件后，sync 读回的正文
  已是 LF 形态，比较不等 → `update_memory` 把库里的 CRLF 永久
  改写成 LF。修复：新增 `_read_file`（`newline=""` 禁用翻译）
  统一全部 6 处文件读取；写文件强制 `newline="\n"`（跨平台防
  CRLF 回写往返震荡）。往返零变异，mirror/sync 完全幂等。
- **尾随换行静默删除（数据保真，中）**：mirror 写文件按排版约定
  剥尾随 `\n`（文件以单换行收尾），sync 读回的正文比库内容少
  尾随换行 → 触发回写，库里的 `"abc\n\n\n"` 一轮后变 `"abc"`。
  修复：sync 比较对尾随 `\r\n` 取宽容（排版差异不回写 DB）；
  `_render_memory` / `_rewrite_id` 尾随规范统一 `\r\n`。
  库内容原样保留，文件保持规范形态，双侧幂等。
- 边界确认安全（探测通过，不加防护）：正文伪造 frontmatter
  （mirror 外层包裹后按字面正文往返）、category 含 `/` 与 `..`
  （目录 slug 化防护，frontmatter 里是元数据回显非路径）、引号
  转义、Tab 缩进、emoji、5000 字符单行、空 frontmatter 变体。
- REST 畸形请求探测：Content-Length 谎报 / 负数 / 超大、缺 body、
  坏 JSON、CL 与实际不符、70KB URI、注入头——全部有界 4xx
  响应，0×5xx、无挂起；`/api/health` 免认证为文档化设计
  （P2-02）。probe 甄别记录：`_strip_control` 后的控制字符内容
  rebuild 精确还原。
- **CI Windows 复验补丁（同版追加）**：本地 Linux 全绿但 CI
  `test (3.12 [windows])` 挂——Windows 编辑器/`write_text` 以
  CRLF 落盘，保真读取后 `\r` 进入正文参与比较与回写（实测库内容
  被 `\r` 污染为 `"\r\n…\r"`）。补三处：sync/rebuild 解析前与
  `_rewrite_id` 显式 LF 归一（`_normalize_lf`）；sync 比较库侧
  同步归一；真实 CRLF 编辑收编为 LF 规范正文、纯换行风格差异
  不算外部编辑。镜像字节比较仍走保真读取（幂等不受影响）。
  新增 2 项 Windows 场景契约（29 → 33 项）。
- 诚实边界：rebuild 从文件还原时，尾随换行按文件层规范化
  （文件是事实源，文件正文以单换行收尾）；非尾随内容零损失。
  本版未重跑 LoCoMo 判分（LLM API 欠费），最新判分仍为
  v6.9.11 的 75.78%（refuse-retry 折算 77.14%）。
- 新增 4 项回归契约（tests/test_v6915_file_memory.py 29 → 33
  项），测试数 1967 → **1971**；全量 **1971** 项通过
  （1968 passed / 3 skipped）。

## [6.9.17] - 2026-12-18

「再全面」扫描加固版：v6.9.16 修复后再来一轮更广的全仓查 bug——
宽规则静态扫描 + AST 模式审查 + v6.9.14 修复面逐 diff 复查。
**0 个新功能 bug**，1 项原子写加固 + 1 项契约：

- **宽面扫描归零（全部定性，0 真 bug）**：compileall 全过；
  ruff 宽规则（F/B/PLE/E9/E7x + SIM/PIE/RUF bug 类规则）产品代码
  11 项发现全部为风格类（三元表达式建议 / Yoda 条件 /
  `in dict.keys()`），语义不变不修；AST 扫描可变默认参数 0、
  裸 `except:` 0、`shell=True` / `eval` 0、`shutil.rmtree` 0、
  无 encoding 的文本 `open()` 0；`startswith(str(` 前缀校验模式
  全仓仅 v6.9.16 已修的 1 处；pip-audit 指向开发环境包（pdfkit /
  zipp 旧版），非项目运行时依赖（零第三方运行时依赖不变）。
- **安全面复核**：REST 认证 `hmac.compare_digest` ✓；MCP `--db-path=`
  参数解析 `split("=", 1)[1]` 有 `startswith` 守卫 ✓；urllib
  unredirected Bearer 头（answerers / judges / embedding）重定向
  不转发 ✓；URL 连接器重定向逐跳 SSRF 复核 ✓；float `== 0.0`
  全部为除零护栏 ✓。
- **v6.9.14 修复面复查**：REST 每监听器 handler 子类隔离
  （`ServerHandler` 遮蔽基类属性、关闭钩子走
  `RequestHandlerClass.mindforge`）与 LoCoMo 判分 / 断点续跑收紧
  逐 diff 复查，无新发现。
- **workspace-map 原子写加固**：`FileWorkspace._save_map` 此前
  `write_text` 直写——崩溃窗口可留半截 JSON（加载侧虽有 `{}` 回退
  兜底，但绑定丢失后纯 Markdown 文件有重复导入风险）。改临时文件
  + `replace` 原子写；损坏 map 的优雅退化路径新增契约钉住（新实例
  空 map 启动不抛异常，带 id 文件经 frontmatter 重新绑定）。
- 新增 1 项契约，测试数 1966 → **1967**；全量 **1967** 项通过
  （1964 passed / 3 skipped）。诚实边界：纯加固版，未重跑 LoCoMo
  判分（LLM API 欠费），最新判分仍为 v6.9.11 的 75.78%
  （refuse-retry 折算 77.14%）。

## [6.9.16] - 2026-12-18

「记忆就是文件」全面 bug 检查修复版：对 v6.9.15 的
`file_workspace.py` 做语义级审查 + 全量电池复验，修复 5 处真缺陷。
每处均带回归契约钉住（tests/test_v6915_file_memory.py
`TestV6915Bugfixes`，22 → 28 项）：

- **expand 同级目录前缀绕过（安全）**：路径校验此前用
  `str(p).startswith(str(root))` 字符串前缀匹配——工作区内符号链接
  指向 `root` 的同名前缀目录（如 root=`ws` 时指向 `ws-secret`）会
  通过校验读到工作区外文件。改为 `Path.is_relative_to`（按路径组件
  比较）；`../` 与绝对路径注入原有防护不变。
- **sync 断绑重复导入（数据一致性）**：用户误删/改坏文件
  frontmatter 的 `id` 行后，sync 此前把它当「手写新文件」重复导入
  一条新记忆（同内容两条、旧记忆变孤儿）。现按 workspace-map 的
  路径反向绑定做断绑恢复：id 写回文件、不产生重复记忆；导入路径
  同时清掉同一 rel 的旧绑定（防映射歧义）。
- **sync 字段收编缺口（诚实性）**：docstring 称「文件改了字段 →
  收编」，实际只认正文/tags/category——importance / layer / privacy
  / pinned / starred / valid_from / valid_to 的 frontmatter 改动被
  静默无视且会被下一次 mirror 回滚。现全部经 update_memory 收编
  （枚举值大小写不敏感、布尔宽容解析、浮点 1e-9 容差），仅正文/
  标签/类目变更时刷新检索索引；`expires_at` 不在 update_memory
  支持范围内，docstring 如实标注「改动会被 mirror 回滚」。
- **mirror 同 id 陈旧副本（一致性）**：同 id 文件被复制/移动、sync
  收编后 map 只认一个路径，另一份同 id 副此前永久残留（且每次
  sync 双份都算 unchanged）。mirror 清理阶段现移除 rel ≠ map 绑定
  的同 id 文件，镜像后全工作区每条记忆恰好一个文件。
- **rebuild 丢 frontmatter 字段（低）**：纯 Markdown 经 rebuild
  导入后，`_rewrite_id` 此前不传 meta_defaults——回写的
  frontmatter 只剩 id，category/tags 从文件上丢失（库里还在）。
  现补传 category/tags。
- 全量电池复验：pytest 1963 passed / 3 skipped、ruff
  F/E7/E9/W6/B/PLE 0、bandit -lll High 0、SQL lint 76 文件 PASS、
  e2e_cli 16/16 + e2e_daemon 13/13。诚实边界：本版为纯修复版，
  未重跑 LoCoMo 判分（LLM API 欠费），最新判分仍为 v6.9.11 的
  75.78%（refuse-retry 折算 77.14%）。
- 新增 6 项回归契约，测试数 1960 → **1966**；全量 **1966** 项通过
  （1963 passed / 3 skipped）。

## [6.9.15] - 2026-12-17

「记忆就是文件」（file-as-memory）：普通 Markdown，躺在工作区里。

- **新模块 `mindforge/core/file_workspace.py`（零第三方依赖）**：
  `MindForge.open_file_workspace(root)` 打开文件工作区——每条记忆是
  一个带 YAML frontmatter 的 .md（id/category/tags/importance/layer/
  privacy/双时态窗口等结构化字段 + 正文本体），按 category 分目录。
- **`mirror()`**：库 → 文件全量镜像（幂等：内容未变不重写；库中
  已删除记忆的文件随之移除）。
- **`sync()`**：外部编辑收编——vim/VS Code 改了正文/标签 →
  update_memory + FTS 索引刷新；**纯 Markdown 新文件（没有
  frontmatter 也能进来）**导入后自动回写 id 绑定，二次 sync 幂等。
- **带坐标检索 `search()`**：底座召回 + 片段（文件路径 + 绝对行号，
  与编辑器行号语义一致）；**`expand()`** 沿路径展开接着读
  （before/after 窗口，路径穿越防护）。
- **派生重建 `rebuild(force=True)`**：DB/FTS/向量索引坏了从文件
  全量还原（文件是事实源，破坏性清库后重建）。
- **CLI `workspace` 子命令**：`mindforge workspace
  mirror|sync|rebuild|search|expand --dir D`（search/expand 支持
  `--json` 稳定契约）。
- 22 项契约（tests/test_v6915_file_memory.py）：frontmatter 往返
  （引号转义/标签列表/无 frontmatter/未闭合围栏）、镜像幂等、
  外部编辑收编、新文件导入幂等、清库重建还原、绝对行号坐标对齐、
  路径穿越拒绝。
- 诚实边界：本版功能新增未重跑 LoCoMo 判分（LLM API 欠费），
  最新判分仍为 v6.9.11 的 75.78%（refuse-retry 折算 77.14%）；
  90% 冲刺待 API 恢复后执行（date-table 回归池重跑 + 全量判分）。
- 新增 22 项契约 + 3 skipped 环境条件，测试数 1938 → **1960**；
  全量 **1960** 项通过（1957 passed / 3 skipped）。

## [6.9.14] - 2026-12-17

- 嵌入后端、评测生成器与判官仅向初始请求发送 Bearer 认证头，避免自动重定向转发密钥。
- 修复 LoCoMo 自然语言会话日期截断及按时刻排序问题。检索、重检索和生成使用同一个最新 ISO 日期，日期表显示实际星期。默认文件名前缀改为 `locomo_ctxwin_iso_`，避免混入旧协议结果。
- 判官只接受单个 1–10 整数。保留数字 0 金标，防止把 2/10 拼成高分。标准评测将无效响应计为判官失败，LoCoMo 脚本跳过失败项并报告未完成状态。
- 修复重判零新增除零、重复写入及失败永久记零。拒绝无效续跑数据，停用此前未生效的 `--no-refuse` 对照开关。
- 隔离同进程 REST 服务的记忆库、TLS 和代理配置，防止第二次启动覆盖已有服务。修复 3D 看板测试端口冲突。
- 修复 HTTPS 导入连接参数错误、无效响应入库、批量 JSON 数组导入、默认导出路径与符号链接检查。XML 采用私有临时文件原子写入，导入保留记忆类型和星标。Webhook 拒绝非公网地址。
- 修正通用 LoCoMo 评测中的对抗题金标、数字零与字符串分类。旧版评测工具独立命名输出，跳过无效评分，重试失败项，重定向不转发密钥。报告及站点地图拒绝 DTD，推送错误信息隐藏密钥。
- URL 连接器校验所有 DNS 结果并逐跳使用新地址。新增 26 项离线测试。全量 **1938** 项中 1936 项通过，2 项因环境条件跳过。历史 j3 全量复跑为 1505/1986（75.78%），本版尚未全量重判。详见 docs/BENCHMARKS.md。

## [6.9.13] - 2026-12-17

全面 bug 检查修复版（1 个产品缺陷 + 3 处评测脚本口径收紧）：

- **CSV Tab 往返无损（v6.9.11 引入的回归面）**：`import_csv` 的
  `_csv_unsafe` 此前无条件剥一个前导 Tab——内容真实以 Tab 开头
  （或 Tab 后跟 `= + - @`）的记忆经 CSV 迁移被静默变形（实测
  `\tleading-tab content` → `leading-tab content`）。改为：导出
  `_csv_safe` 对真实前导 Tab 转义（双 Tab），导入按「Tab 后跟
  特殊字符 / 双 Tab」条件剥离；全 case 往返无损，且对 v6.9.11
  及更早导出文件的公式防护前缀行为完全不变（向后兼容）。
  3 项契约钉住（tests/test_v6913_csv_tab_roundtrip.py）。
- **评测脚本 `--verify` × `--refuse-retry` 冲突消除**
  （benchmarks/locomo_ctxwin_eval.py）：verify 把草稿改写为拒答
  （verified=True）时不再触发二次机会——复核结论不该被覆盖；
  verified=False 且草稿拒答仍可重试，未启用 verify 时行为不变。
- **延迟统计口径**：skip-write（API 错误不落盘）记录的检索延迟
  不再进入 p50/p95，与「新评 N 问」一致。
- **`--qids-file` 句柄**：改 with-open 显式关闭。
- 新增 3 项契约，测试数 1909 → **1912**；全量 **1912** 项通过
  （1910 passed / 2 skipped）。

## [6.9.12] - 2026-12-16

评测工具强化版（`mindforge.bench`，产品默认行为零变更）：

- **API 失败不落盘**：LLM 生成/判分返回 `__LLM_ERROR__`（超时、
  限流、欠费等）时，此前垃圾 pred 会连同 judge=0 写进结果文件，
  且断点续跑视其为「已完成」永久跳过——一次 API 故障即把题目
  永久污染为 0 分且不可恢复。改为任一环节出错即跳过写盘
  （不计入统计），续跑自动重试；契约测试钉住该行为。
- **小口径差分协议 `--qids-file`**：只评指定 qid 列表，逐杠杆
  验证从「全量 6,000 调用」降到「错题池几百调用」。
- **拒答二次机会 `--refuse-retry K`**：非对抗类拒答草稿用 k=K
  全池重检索后重答一次（k=90 为 v6.9.7 实测证据召回帕累托点）。
  安全性由构造保证：cat1-4 金标不含拒答，正确答案永不触发重试；
  仅在重答非拒答时采纳。小口径实测：拒答错题 101 回收 27
  （26.7%），折算全量 75.78% → 77.14%（+1.36pt）。
- **组装层提取 `assemble_ctx()`**：上下文组装单一来源，
  refuse-retry 重检索复用同一协议。
- **`--gen-prompt v6`（列举收紧，已证伪保留开关）**：cat1 错题池
  +17/145 但对题池回归 -14/100，净亏损，不推荐；与
  `--verify` 的全量版复核结论一并如实入档。
- 判分结果 JSONL 入库：j2/j3 全量复跑（73.11% / 75.78%）、
  cat1 四组差分、refuse-retry 组、date-table cat2 差分
  （+18/81 回收，全部为日历算术修正，回归池待 API 恢复后重跑）、
  `rejudge_v3.py`（j2→j3 重判工具）。
- 契约同步：`test_v682` choices/`--refuse-retry`/skip-write 断言。
- 产品零变更，测试数保持 1909；全量 **1909** 项通过
  （1907 passed / 2 skipped）。

## [6.9.11] - 2026-12-14

数据迁移一致性修复版：外部审计（基于 bbfce55，独立环境实测复现）报告
7 个导入/导出缺陷，逐条独立验证全部属实后修复。导出 → 导入 → 逐字段
比对的往返（round-trip）全部成立：

- **JSON 导入恢复 bi-temporal 有效窗口（高）**：导出保存了
  `valid_from/valid_to`，导入却漏传，迁移后时间有效性约束全部归零
  （0/0），AI 召回不再受时间边界约束。补传两个参数。
- **JSON 导入恢复自定义 metadata（高）**：此前写死 `metadata={}`，
  用户自定义属性（语言、业务标记等）在 JSON 迁移中静默丢失且仍提示
  成功。现读取并校验（非 dict 安全丢弃，仍过存储层 `_sanitize_metadata`
  递归清洗）后写入。
- **CSV 导入 `skip_duplicates` 生效（高）**：参数此前完全未被使用——
  既不读 CSV 的 id 列也不判重，反复导入同一文件无限堆积重复记忆
  （实测 1 条变 2 条）。现与 JSON 路径对齐，按导出的 id 判重。
- **JSON/CSV 跨库重复导入幂等（中）**：导入时 ID 由存储层重新生成
  （v6.7.3 起 `add_memory` 不再接受自定义 id），仅按原始 ID 判重挡不住
  「同一文件导入另一个库两次」（实测 1 条变 4 条）。导入时把源 ID 记入
  `metadata["_source_id"]`，再次导入按源 ID 精确命中即跳过——不动存储层
  ID 生成语义。源 ID 精确判重先行接管，内容相同但源 ID 不同的文件仍走
  v5.4.6 语义去重路径（回归守护）。
- **CSV 导入恢复 memory_type（中）**：导出含 `memory_type` 列，导入却
  一律落回 TEXT——代码型记忆经 CSV 迁移被静默改型。现按枚举校验恢复，
  非法值降级 TEXT。
- **CSV 标签往返不再拆分（中）**：导出 `",".join` / 导入 `split(",")`
  对含英文逗号的标签不对称（`["北京,上海"]` → `["北京", "上海"]`）。
  导出改用 JSON 数组序列化；导入优先 `json.loads`，失败回退逗号分割，
  **旧版 CSV 导入行为不变**（兼容回归）。顺带导入侧剥掉导出防公式注入
  加的 Tab 前缀（`=1+1` 开头内容此前往返后带回前缀）。
- **JSON 导入进度回调触达所有路径（低）**：skip/dedup/failed 路径经
  `continue` 直接跳过回调代码，进度条可能永远到不了 100%。回调移入
  `finally`，四条路径全部触达。
- 新增 13 项往返契约（`tests/test_v6911_import_export_fixes.py`） +
  1 项语义去重回归，测试数 1895 → **1909**；全量 **1909** 项通过
  （1907 passed / 2 skipped）。

## [6.9.10] - 2026-12-12

Bug 修复版：仓库从零安装（venv + 可编辑），以 ruff 严格规则 / mypy /
bandit -lll / pip-audit、全量测试、三个端到端脚本（CLI / daemon / drama）
与语义级代码审查全面清查。三处修复：

- **CLI `forget-run --days 0` 误拒**：v6.9.2 把 `--days` 换成
  `_positive_int`（≥1），但 0 = 关闭冷却是核心
  （`principled_forgetting.py` 的 `max(0, min_age_days)`）与 MCP 层
  （`_safe_int(..., lo=0)`）都支持的合法值，CLI 成为唯一传不进 0 的
  入口。改用 `_non_negative_int`，负数仍拒绝（exit 2）。
- **`dashboard_3d_snapshot` 连线截断错位**：`link_limit` 此前用
  SQL LIMIT 截全表前 N 行（rowid 序 ≈ 最早插入的连线），而可见节点是
  `created_at desc` 的最新 `node_limit` 条——两个集合天然错位，links
  表超过 N 后大量本应可见的连线被静默丢弃（构造 999 条连线实测只返回
  386 条）。改为游标分批扫描、先按可见集过滤、凑满 `link_limit` 即停，
  保留 50k 行扫描护栏避免超大连线表拖垮快照。
- **`knowledge_graph.find_path` 脆弱导入**：删除局部的
  `from queue import deque`——queue 模块并未文档化导出 deque（能
  import 纯属其内部 `from collections import deque` 的转手副作用，
  mypy/typeshed 也不承认），且会遮蔽顶部的同名导入；复用顶部导入。
- 新增 7 项契约（`tests/test_v6910_fixes.py`），测试数 1888 →
  **1895**；全量 **1895** 项通过（1884 passed / 11 skipped，Windows
  3.12 本地）。

## [6.9.9] - 2026-12-10

答案质量预演（v7 路线五小版本序列第 5 步）：无 LLM key 环境下的确定性
answerer 强化 + 差分口径冻结。产品默认行为不变（answerer 属评测层）。

- **确定性相对时间换算（默认开）**：`resolve_relative_time()` 按片段
  `[YYYY-MM-DD]` 锚点把 yesterday / last night / the day before
  yesterday / last week / next week / N days ago / N weeks ago 换算成
  绝对日期（ISO + 英文长格式），**只追加不替换**原句——原句命中的金标
  不受影响，0 反转是构造性保证。重叠保护保证长表达式优先
  （"the day before yesterday" 不再同时产出 −2 与 −1）。
- **存在性门（对抗桶，默认关）**：仅 adversarial 类别、最佳句与问句
  零 token 重叠时答 "not mentioned"；非对抗桶不触碰。
- **A/B 实测（3 会话 497 问，确定性判官，无 LLM）**：换算 **+4 题回收
  （全部 temporal）/ 0 反转**，确定性判官 acc 6.6% → 7.4%；存在性门
  **0 题预测变化**——抽取式最佳句与问句的 token 重叠几乎不可能为 0，
  门在实测中从未触发，故保持默认关（开关保留）。
  **诚实边界**：确定性判官是严格子串代理指标，不是判官分；最新判分仍是
  v6.8.8 的 **75.83%**（1,506/1,986，j3）。
- **runner 类别透传**：`run_benchmark` 把 `category` 传给 answerer，旧
  签名 answerer 在 TypeError 上自动降级——第三方 answerer 零改动。
- **CLI**：`--no-resolve-time` / `--existence-gate` 差分开关。
- **防泄漏契约更新**：answerer 签名新增 `category`（问题类别标签，与
  backend 路由同源，非金标），`tests/test_bench_v670.py` 的防泄漏断言
  改为「参数白名单 + 禁 gold 形参」。
- 新增 26 项契约（`tests/test_v699_answerer.py`），测试数 1862 →
  **1888**；全量 **1888** 项通过（1885 passed / 3 skipped）。

## [6.9.8] - 2026-12-10

装配层对齐（v7 路线五小版本序列第 4 步）：对齐协议重扫装配预算，
**修正 v6.9.6 的增量归因**，并冻结评测推荐口径。纯文档/口径版，
无代码行为变更。

- **归因修正（诚实记录）**：v6.9.6 条目写的「装配层 28→36、dense 36→74」
  是在 `base_results=None` 协议下测得的——该协议下底座检索占满全部
  预算，装配路由的产物进不了合并窗口，**实际贡献 ≈ 0**。74% 应归因于
  **dense + k60 底座**，不是装配层。本条更正此前表述。
- **对齐协议实测（LoCoMo 全池 1,977 问，ctxwin=3，`--base-results 30`
  / 预算 60，即与 `AssemblyMindForgeBackend` 同口径）**：

  | 桶 | 装配层（对齐） | 纯底座 k60 | 纯底座 k90 |
  |---|---|---|---|
  | multihop | 70% | 74% | **84%** |
  | temporal | 94% | 95% | **97%** |
  | open_domain | 78% | 76% | **81%** |
  | singlehop | 97% | 99% | **100%** |
  | adversarial | 99% | 100% | **100%** |
  | **整体** | **92.3%** | 93.9% | **96.1%** |

  同预算下装配路由整体 **−1.6pt**、多跳 −4pt；k=90 下两者多跳打平
  （86% vs 86%，3 会话子集），整体仍低 0.9pt。验收线「整体 ≥ 80%」
  达成（纯底座 96.1%），**纯底座差值如实记录为负**。
- **子集选择教训**：3 会话子集（494 问）上装配层曾显示 +4pt（多跳
  79% vs 75%），全池复测符号反转——子集只用于选参，结论一律以全池
  为准。
- **口径冻结**：评测推荐路径 = **纯底座 dense k=90**（整体 96.1%，
  逐桶 0 回退）；`mindforge-assembly` 保留为实验后端，默认不推荐。
- 全量 **1862** 项通过（1859 passed / 3 skipped）；无新增契约。

## [6.9.7] - 2026-12-10

检索上限 II：k/预算帕累托扫描落地（v7 路线五小版本序列第 3 步，验收线
「多跳 ≥ 80% / 时序 ≥ 90% / 开放域 ≥ 75%」全部达成）；多跳检索反馈式
二跳**实测证伪**，保持默认关闭。产品默认行为不变。

- **帕累托点实测（LoCoMo 全池 1,977 问，ctxwin=3，dense = fastembed
  BAAI/bge-small-en-v1.5 384 维）**：纯底座 dense **k=90** —— 多跳
  **84%** / 时序 **97%** / 开放域 **81%** / 单跳 **100%** / 对抗
  **100%**，整体 **96.1%**（任一命中口径：多跳 100% / 时序 98% /
  开放域 94%）。逐桶对照 v6.9.6 的 k60 dense+装配基线（74 / 95 / 76 /
  99 / 100，整体 93.9%）**0 回退**。
- **反馈式二跳（`chain_feedback`）：证伪**。3 会话子集（494 问）同口径
  对照：fb0 与 fb1 多跳全证据命中同为 **79%**、整体同为 94.7%——链式
  结果常占满路由名额，追加候选只能在预算余量内补位，逐题差分仅 2 题
  证据覆盖率 0.5 → 0.75（`all` 命中口径 0 变化）。给链式结果留名额的
  变体（截断到预算一半）实测**更差**（多跳 79% → 74%，整体 94.7% →
  93.9%），整体否决。开关保留（`--chain-feedback N` / 后端
  `chain_feedback=`），**默认 0**。
- **量测协议开关**：`benchmarks/locomo_evidence_recall.py` 新增
  `--base-results K`（装配层底座名额；0 = v6.9.6 协议，>0 = 与
  `AssemblyMindForgeBackend` 同口径），为 v6.9.8 的装配层对齐量测就位。
- **修复（真缺陷）**：`AssemblyMindForgeBackend.search()` 依赖 `__init__`
  写入的 `_chain_feedback`，经 `object.__new__` 构造的后端（既有契约
  测试形态）直接 `AttributeError`。改为类级默认值 `_chain_feedback = 0`
  + `getattr` 兜底，并补回归契约。
- 新增 16 项契约测试（`tests/test_v697_chain_feedback.py`），测试数
  1846 → **1862**；全量 **1862** 项通过（1859 passed / 3 skipped）。

## [6.9.6] - 2026-12-10

检索上限 I：bench 接入 `[embedding]` dense 路 + 三路词法混合召回（v7 路线
五小版本序列第 2 步，验收线「多跳全证据召回 ≥ 70%」达成）。产品默认行为
不变——dense 路只在评测后端显式传入 `embedding` 参数时启用。

- **bench dense 接入**：`MindForgeBackend` / `AssemblyMindForgeBackend`
  新增 `embedding` 参数（fastembed = 本地 ONNX 轻量后端，零 torch 依赖；
  fake = 确定性伪向量），`mindforge-bench run --embedding fastembed`。
  缺省仍是纯词法三路（58.4% 口径原样保留，0 回退约束的对照基线）。
- **证据召回量测协议扩展**：`benchmarks/locomo_evidence_recall.py` 新增
  `--backend mindforge-assembly`（装配层路由：search_chain /
  search_temporal / search_broad + 底座融合，类别透传）。
- **实测（LoCoMo 全部 1,977 道有金标证据题，ctxwin=3，bge-small-en-v1.5
  384 维）**，多跳（category=1）全证据命中率：

  | 配置 | k=30 | k=60 |
  |---|---|---|
  | 词法三路（对照） | 28% | 36%（+装配层） |
  | + dense | 52% | — |
  | + dense + 装配层 | 52% | **74%**（任一命中 100%，覆盖率 0.90） |

  同协议逐桶对照词法+装配基线 **0 回退**：时序 91→95、开放域 54→76、
  单跳 95→99、对抗 98→100（k60 口径）。增量归因如实记录：装配层对多跳
  28→36（+8），dense 是主要杠杆（36→74）。v6.9.0 装配层的 55.6% 是
  276 道错题子集口径，与本表全池口径不可直比。
- **EmbeddingEngine 单例语义如实记录**：进程级单例，一个评测进程只能
  绑定一个 dense 后端；契约测试用单例重置夹具隔离。
- 新增 10 项契约测试（`tests/test_v696_embedding_bench.py`），测试数
  1836 → **1846**；全量 **1846** 项通过（1843 passed / 3 skipped）。

## [6.9.5] - 2026-12-09

全面 bug 审计版：语义级 fuzz（面级不变量 + 90 个 MCP 工具对抗参数 + REST
全端点 0×5xx）挖出三类真缺陷并清偿。默认行为（正常输入下的结果）不变。

- **F1 检索召回：单字符 token 不再静默丢弃**。`TFIDFVectorizer._tokenize`
  旧实现 `len(segment) > 1` 把纯数字/单字母 token（"42 号合同"、"plan B"、
  "3 个孩子"）丢出索引——TF-IDF 路上永远命中不了，同前缀查询全库同分
  （0.7071）、top-1 排序失真。修复后单字符 token 进索引，噪声由 IDF 自然
  降权 + max_df 剪枝兜底。数值型事实查询（"42"、"1200"）实测 top-1 正确。
- **F2 评测日期归一化**。`bench.dates.to_iso_date` 此前拒绝月份缩写
  （"8 Sep 2023" → None），且只查 1–31 允许 Feb 30 产出假 ISO
  （2023-02-30）混进时间锚。修复：接受 ≥3 字符缩写（sep/sept），改用
  `datetime.date` 做真实日历校验。
- **F3 时间参数抛栈清偿**。`add/update/supersede` 的 `expires_at` /
  `valid_from` / `valid_to` 传 ISO 字符串或 datetime 对象时直接
  `float()` 抛裸 ValueError 栈（Agent 侧高频误传形态）。统一归一化：
  接受 epoch 秒 / None / datetime / ISO 字符串（含 Z 尾缀），垃圾输入
  报可读 ValueError。
- 审计面（本轮 fuzz 全过，蒸馏为守护契约）：面级不变量 fuzz（6 轮 ×
  150 步随机操作序列：搜索不召回已删除、分页拼接一致、对抗查询不抛）、
  MCP 90 工具 × 27 组对抗参数 = 0 异常、REST 全端点 0×5xx、加密/rekey
  往返、backup→restore 往返、双时态窗口（过期隐藏 / 未来事实不提前）、
  归档/回收站/gdpr 语义。
- 新增 16 项契约测试（`tests/test_v695_fixes.py`），测试数 1820 →
  **1836**；全量 **1836** 项通过（1833 passed / 3 skipped）。

## [6.9.4] - 2026-12-09

打包完整性修复：dashboard 包进入 wheel。默认行为不变。

- **v6.8.0 起 `/dashboard` 在 pip 安装下一律 404**（F1）：`pyproject.toml`
  的 `[tool.setuptools].packages` 列表漏掉 `mindforge.dashboard`——
  控制台壳页（含 v6.9.3 的 `/dashboard/3d`）从未进入 PyPI wheel，
  只有源码/仓库安装可用。补入 packages，并由
  `tests/test_v694_packaging_dashboard.py` 做两类对账：
  （1）源码树全部 `mindforge.*` 常规子包必须出现在 packages 列表，
  以后新增子包漏打包直接 FAIL；（2）真实构建一次 wheel，断言
  `mindforge/dashboard/__init__.py` 与 `page3d.py` 在产物内。
- 新增 6 项契约测试，测试数 1814 → **1820**；全量 **1820** 项通过
  （1817 passed / 3 skipped）。默认行为不变。

## [6.9.3] - 2026-12-09

三维可视化预览：把"记忆库正在工作"变成一眼可见的画面。

- **`/dashboard/3d` 页面**（`MindForge dashboard` 启动后直接访问）：
  记忆是星点、`memory_links` 关联是连线、审计事件是涟漪脉冲。三维布局
  确定性计算——半径环 = 记忆层级（sensory 内环 → permanent 外环）、
  角度 = category 扇区 + id 哈希抖动、高度 = 重要性、点大小 =
  访问次数；星标记忆加亮描边，悬停显示预览/标签/访问数。交互：拖拽
  旋转、滚轮缩放、双击复位、空闲自动旋转。
- **"工作时"实时感**：页面 2s 轮询审计事件增量（`since` 时间戳），
  add / search / delete / evolve 等动作触发对应记忆节点的脉冲涟漪，
  search 事件在顶部横幅显示查询词；右侧为滚动事件流。
- **零依赖 3D**：不引 three.js / WebGL——Canvas 2D + 手写透视投影
  （约 60 行），符合仓库零依赖与 CSP `default-src 'none'` 约定；壳与
  数据端点分离（壳免认证且无数据，快照走认证后
  `/api/dashboard3d`），动态数据一律 `textContent` 构建。
- **隐私模型与 /api/dashboard 完全一致**：带 actor 时仅返回该 actor
  可见的记忆，关联边只保留两端点均在可见集合内的边。
- 新增 11 项契约测试（`tests/test_v693_dashboard3d.py`）；全量
  **1814** 项通过（1811 passed / 3 skipped）。默认行为不变。

## [6.9.2] - 2026-12-08

全面 bug 审计版：消灭「静默错误结果」与「抛栈」两类缺陷，统一输入校验
与错误出口。默认行为（正常输入下的结果）不变。

- **主 CLI 数值参数全线校验**：SQLite 把负数 LIMIT 当成"不限"、负数
  OFFSET 当成 0——`list --limit -5` 曾静默返回全部行并打印
  `使用 --offset -5 查看更多`，`tags --top -5` 静默丢掉统计，
  `search --limit -3` 直接抛 ValueError 栈。126 处
  `--limit/--offset/--top/--count/--days/--port` 等 argparse 入口统一改为
  `_positive_int` / `_non_negative_int` 校验；`--port` 限 1–65535。
- **bench CLI 校验与错误出口**：`--k 0` 曾静默产出 0% 报告、`--k -5` 抛栈；
  `--dataset locomo` 缺 `--data`、`--judge llm` 缺 key、报告缺失/损坏、
  `report` 读失败等全部改为可读错误 + 退出码 2。judge/answerer 先于
  backend 构造，失败不再泄漏 backend。
- **bench export 防空提交**：报告缺 `records` / 非对象 / records 非数组、
  `--questions` 文件损坏或解析不出 qa_id 时显式报错（此前静默写出 0 条
  预测且退出码 0）；导出 0 条预测现在按失败处理。
- **JSON 导入结构校验**：`import_json` 对非对象顶层、缺 `memories` 数组、
  `memories` 非数组、JSON 损坏显式报 ValueError（此前分别静默导入 0 条或
  抛 AttributeError）；`import` / `import-json` / `import-csv` CLI 入口
  改为可读错误。
- **REST / MCP 边界夹取**：`/api/skills*`、`/api/experience/cases`、
  `/api/evolution/history`、`/api/follow-ups*`、`/api/graph` depth 与
  `min_cluster_size` / `max_nags` / `max_tokens`，以及 MCP 三处裸
  `int(args.get("limit"))`，统一走 `_safe_int` 夹取（此前负数会进入
  SQLite 变成"不限"）。
- **端点协议校验**：LLM 判官/生成器与三个嵌入 HTTP 后端的 base URL 限定
  http(s)，避免 urllib 支持的 `file://` 等协议被配置误用。
- 清理 3 处测试未用导入（ruff F401）。
- 新增 44 项契约测试（`tests/test_v692_input_validation.py`）；全量
  **1803** 项通过（1800 passed / 3 skipped）。正常输入下的行为不变。

## [6.9.1] - 2026-12-08

文案诚实性与发版面同步（纯文档/字符串，无行为变更）。

- **重排不是神经网络**：5 ms 的 "Cross-Encoder Rerank" 实际是
  `CrossEncoderReranker` 的零依赖多特征启发式（token / 短语 / n-gram /
  词距 / 类别与重要性先验），不加载任何 transformer 权重。README 中英文
  性能表改为 "+启发式重排"，并加脚注说明神经重排属于可选 `[embedding]`
  路径、未计入该表；官网 / CLI / MCP / Facade 文案统一为
  "Cross-Encoder 风格"。
- **发版面审计**：`CITATION.cff` 同步 6.9.1；README 路线图补
  v6.4–v6.9；`BASELINE.md` 标注为 2026-12-03 冻结快照（基线值不追新）；
  `REPO_EXPOSURE` 刷新为 1,759 tests / 75.83%；`MindForge.py` 文档头明确
  版本唯一真值在 `mindforge/core/version.py`。
- **打包与导入复核**：wheel 顶层仅 `mindforge/*` 与 `MindForge.py` 垫片；
  `import mindforge` 129 ms，未加载 sentence-transformers / fastembed /
  torch；重依赖仍为函数内导入，缺可选依赖不影响核心导入。
- 全量 **1759** 项通过；默认行为不变。

## [6.9.0] - 2026-12-08

装配层版：把已有产品检索能力按问题类别接进评测管线——多跳走
`search_chain`、时序走新增的 `search_temporal`、开放域走
`search_broad`；同时修复 LoCoMo 日期锚长期失效的根因，并新增
`mindforge-bench export --format locomo-refined`。判分分数本次
**没有**重跑（运行环境无 LLM API key）：最新判分仍是 v6.8.8 的
**75.83%**；v6.9.0 的增益用无 LLM 的确定性证据召回度量，不把
代理指标冒充判分分数。

### 新增

- **`search_temporal`（门面能力）**：时序问题迭代检索。首轮普通
  检索（内含 v6.7.9 的 bi-temporal `_fact_current` 过滤——已作废 /
  尚未生效事实不进入候选）；用 `time_anchor` 把问句里的相对时间词
  归一化为绝对日期；从首轮 top chunks 的 `ctxdate:` 坐标提取候选
  日期回流为后续子查询；按 memory_id 去重合并。
- **装配后端 `mindforge-assembly`**：bench 按数据集类别路由——
  multihop → `search_chain`（零 LLM 实体拆解）、temporal →
  `search_temporal`、open_domain → `search_broad`、singlehop /
  adversarial → 普通 `search`。弱桶检索预算默认 2×（上限 60），
  由 `--assembly-budget-multiplier` / `--assembly-max-budget` 控制。
- **底座安全合并**：装配结果与普通检索按 memory_id 去重，底座候选
  原序全量保留，装配路只填补剩余预算——0 回退是构造性的，不依赖
  调参。初版「全局按相关度重排」实测会把时序桶证据挤出 top-K
  （1.0→0.0），已废弃。
- **门面透传**：`search_multi` / `search_chain` / `search_broad`
  接收并透传 `expand_context` / `time_anchor`；`search_chain` 的
  hop1、实体回流与融合三处同参。
- **`mindforge-bench export --format locomo-refined`**：把 bench
  报告导出为官方 LoCoMo-Refined 提交 JSONL
  （`{"qa_id": "conv-26#q0000", "predicted_answer": ...}`），
  支持 `--questions` 按官方题集过滤、`--allow-preview` 兼容旧报告；
  qid 同时接受 `<sample>:<i>` 与 `<sample>-q<i>` 两种历史形态。
  新增小写 CLI 别名 `mindforge-bench`（Linux 大小写敏感）。

### 修复

- **LoCoMo 日期锚从未生效（根因）**：数据里的会话日期形如
  `"1:56 pm on 8 May, 2023"`，旧 harness 用 `[:10]` 截断成
  `"1:56 pm on"`——`time_anchor` 与 `ctxdate:` 都不是合法 ISO，
  `_parse_query_window` / `_normalize_temporal` 在 LoCoMo 评测中
  实质全程空转。新增 `mindforge/bench/dates.py` 严格解析
  ISO / `8 May, 2023` / `May 8, 2023` 形态（解析失败保留原值），
  runner 锚点取组内最晚合法日期，backend 的 `ctxdate:` 统一 ISO。
- 展开邻居里的相对时间词随 `ctxdate` 修复开始正确换算为绝对日期
  （`last night` → 具体日期），时序题片段自包含时间坐标。

### 实测（确定性证据召回，无 LLM；LoCoMo v6.8.8 错题池 276 条有金标证据）

口径：与评测管线同源的入库 tags + ctxwin=2；证据文本同时接受原始
相对时间表述与 v6.9.0 日期归一化后的表述（否则度量的是措辞而非
证据）。「全证据」= 该题全部金标证据都进入 answerer 上下文。

| 桶（错题池） | n | k=30 底座 | 装配层（2× 预算） | k=60 纯底座（参照） |
|---|---|---|---|---|
| multi-hop | 142 | 34.5% | **55.6%** | 62.7% |
| temporal | 82 | 74.4% | **84.1%** | 85.4% |
| open-domain | 52 | 50.0% | **67.3%** | 65.4% |
| 合计 | 276 | 49.3% | **66.3%** | 69.9% |

- 对 k=30 底座共 **47 题新增全证据命中 / 0 题回退**（构造性保证）；
  任证据命中率 90.1%/82.9%/69.2% → 96.5%/91.5%/84.6%。
- 诚实边界：纯 k=60 底座在 multi-hop 上仍高于装配层（62.7% vs
  55.6%），合计高 3.6pt——装配层的价值是用按桶路由换回大部分
  k=60 收益，并在 open-domain 超过 k=60（67.3% vs 65.4%）；
  它不是「免费超过加大 k」。判分增益未测，不宣称 79–81%。
- 复算脚本与逐题结果本轮未随包发布（依赖本地 LoCoMo 数据）；
  方法、参数与数字均在上表可复现。

### 测试与版本面

- 33 项新契约（tests/test_v690_assembly.py：日期解析 / 类别路由 /
  多跳拆解 / 底座安全合并 / 门面透传 / 预算与顶点 / runner 降级 /
  export 映射与过滤 / CLI 接线）；全量 **1759** 项通过
  （1756 passed / 3 skipped / 0 failed）。
- `mindforge/core/version.py`、RELEASE.md、LAUNCH.md、README
  （中英）、官网、7 个版本钉住测试同步到 6.9.0；发布口径
  （58.4%，v1 提示词 + k=5 + v1 判官）保持可复现不变。


## [6.8.8] - 2026-12-07

拒答救援版：`--refine-rescue` 把非对抗类拒答的「表达形病灶」修掉
——LoCoMo 全量 j3 口径 75.03% → **75.83%**（1,506/1,986，16 回收 /
0 反转）。公开 API 不变；发布口径（v1 提示词 + k=5 + v1 判官，
58.4%）保持可复现不变。

### 新增

- **拒答救援（`--refine-rescue`）**：74.57% → 75.03% 之后的错题
  结构显示：非对抗类（cat1-4）的拒答全部是错题——j3 口径
  128/128 条 <9（cat1-4 金标不存在 not mentioned，拒答必错），
  其中 73 条注释证据在 top-30 检索内。病根是表达形而非证据缺失：
  片段用相对时间陈述事实（last night / for 3 years now /
  next Sunday），而每条片段自带 `[会话日期]` 前缀，v5 逐字存在性
  拒答门宁可拒答也不敢换算。门控 = 草稿拒答 ∧ 非对抗类：
  adversarial 金标语义就是拒答（358 条拒答全部 j3≥9），由类别
  排除在构造上绝不触碰——安全属性不依赖提示词自觉。救援提示词：
  相对时间按片段日期换算、两片段日期相减得时长、对方说出的事实
  按内容归属；槽位与 `REFINE_PROMPT` 一致（ctx/q/draft），与
  `--refine-infer` 正交可叠加；输出命名新增 `_rrescue` 后缀。

### 实测（差分口径：仅对 128 条门控拒答在 rgate+rinfer 冻结预测之上重生成，其余 1,858 问 preds 不动，j2/j3 双层重判该 128 问）

- j3 日历等价口径：75.03% → **75.83%**（1,506/1,986，**16 回收 /
  0 反转**）。
- j2 语义等价口径：72.21% → **73.01%**（1,450/1,986，16 回收 /
  0 反转）。
- 逐类目终数（j3）：multi-hop 49.3% → **49.6%**（140/282）/
  temporal 71.3% → **74.1%**（238/321，+2.8pt）/ open-domain
  41.7% → **43.8%**（42/96，+2.1pt）/ single-hop 86.0% →
  **86.4%**（727/841）/ adversarial **80.5% 一分未动**（359/446
  位级不变——门控构造性零触碰，陷阱防线完整）。
- 反向风险在构造上为零：128 题起点全是 0 分，救援失败也不掉分。
- 提示词迭代如实记录：两步法变体（先找事实再算时间 + few-shot
  换算示例）实测更保守（j3 +10 vs +16），被整体否决——只发一个
  提示词、只做全量差分，不按题挑结果。
- 128 题逐题差分证据：
  `benchmarks/results/locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer_rrescue_delta128.jsonl`；
  双层拼接全量产物：
  `locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer_rrescue.jsonl` 与
  `locomo_ctxwin_w2_pv5_k30_j3_rgate_rinfer_rrescue.jsonl`。

### 测试与版本面

- 10 项新契约（tests/test_v688_rrescue.py：拒答草稿识别 /
  对抗类绝不触碰 / 非对抗拒答放行 / 非拒答草稿不动 / argparse
  接线 / 命名后缀 / rescue 分派 / 提示词槽位一致性）。全量
  **1726** 项通过（1724 passed / 2 skipped，0 failed）。
- `mindforge/core/version.py`、RELEASE.md、LAUNCH.md、README
  （中英）、官网、7 个版本钉住测试同步到 6.8.8。


## [6.8.6] - 2026-12-06

75% 达成版：推断感知 refine（`--refine-infer`）把 LoCoMo 全量推过
75%——同一生成管道的判分阶梯 58.4（发布口径）→ 64.6 → 71.3 →
71.6 → 73.6 → 74.6 → **75.0%**（1,490/1,986）。公开 API 不变；
发布口径（v1 提示词 + k=5 + v1 判官，58.4%）保持可复现不变。

### 新增

- **推断感知 refine（`--refine-infer`）**：74.57% 错题结构分析显示
  open_domain 推断形问题（would / might / could / likely / based on，
  gold 本身是推断——「Would Caroline want to move back?」的
  gold=「No; she's in the process of adopting children.」）是最大
  可修簇：假拒答 45 题（证据在场 21 题），v5 的逐字存在性拒答门
  对它们是结构性伤害。门控只看问题文本（推断形且非时间形，时间形
  排除沿用 refine 门控的伤害区原则），全量 1,986 问测得覆盖 47 问
  （open_domain 41 / singlehop 3 / adversarial 3）。
- **refine 分派**：推断形问题走 `REFINE_INFER_PROMPT`（把「片段
  没有逐字说过」从拒答理由改为推断许可 + 一句话推断依据，槽位与
  `REFINE_PROMPT` 一致）；其余触发 refine 的问题仍走原补全提示词。
  与 `--refine-gate` 正交可叠加；输出命名新增 `_rinfer` 后缀。

### 实测（差分口径：仅对推断门覆盖的 47 问用 shipped 实现离线重生成，其余 1,939 问 preds 不动，j2/j3 双层重判该 47 问）

- j3 日历等价口径：74.57% → **75.03%**（1,490/1,986，**9 回收 /
  0 反转**）——**75% 达成**（此前缺口恰为 9 题 / 0.43pt）。
- j2 语义等价口径：71.60% → **72.21%**（1,434/1,986，12 回收 /
  0 反转）。
- 逐类目终数（j3）：multi-hop 49.3% / temporal 71.3% /
  **open-domain 41.7%**（32.3 → 41.7，+9.4pt）/
  single-hop 86.0% / adversarial 80.5%——**359/446 一分未动**
  （0 反转：推断门在 adversarial 仅覆盖 3 问，既有健康拒答
  10→10 未受扰动，陷阱防线完整）。
- 47 题逐题差分证据：`benchmarks/results/rinfer_delta_47q.jsonl`；
  双层拼接全量产物：`locomo_ctxwin_w2_pv5_k30_j2_rgate_rinfer.jsonl`
  与 `locomo_ctxwin_w2_pv5_k30_j3_rgate_rinfer.jsonl`。

### 测试与版本面

- 9 项新契约（tests/test_v685_rinfer.py：推断门纯函数语义 /
  时间形排除 / 非推断形不动 / 问句形态 / argparse 接线 / 命名
  后缀 / refine 分派 / 提示词槽位一致性）。全量 **1716** 项通过
  （1714 passed / 2 skipped，0 failed）。
- `mindforge/core/version.py`、RELEASE.md、LAUNCH.md、README
  （中英）、官网、7 个版本钉住测试同步到 6.8.6。


## [6.8.5] - 2026-12-06

文档收口版（无代码变更）：门控 refine 全量 1,986 问终数落档——
同一生成管道上的判分阶梯走到 **74.6%**（58.4 发布口径 → 64.6 →
71.3 → 71.6 → 73.6 → 74.57），距 75% 仅 0.43pt（9 题）。公开 API
不变；发布口径（v1 提示词 + k=5 + v1 判官）保持可复现不变。

### 数据收口

- **门控 refine 全量终数**：`--refine-gate` 全量 1,986 问
  （v5@k30 + j2）实测 **71.60%**（对照 71.30%，+0.30）；j3 日历
  等价判官重判同一 preds → **74.57%**。同 preds 对照
  73.57% → 74.57%：门控 refine 的真实全量效应 **+1.0pt**，与
  conv-26 冒烟 +1.0 完全一致——temporal 伤害区在门上归零，
  multi-hop 收益全量兑现（46.1% → 49.3%）。
- **j3 在 rgate preds 上**：60 题回收 / 1 题反转（single-hop），
  adversarial 80.5% 分毫未动（0 反转——陷阱防线不受判据放宽影响）。
  逐类目终数：multi-hop 49.3% / temporal 71.3% / open-domain
  32.3% / single-hop 86.0% / adversarial 80.5%。
- **75% 缺口归位（74.57% → 75%，仅 9 题）**：multi-hop ev-present
  残余（跨 70 块组装不全）> open-domain 能力边界 > adversarial
  口径张力（系统侧已证无解）> temporal 算术错残余。最后一档需要
  组装层或能力侧的真实机制，判分口径阶梯到此为止。全部数字入档
  `docs/BENCHMARKS.md` §2.9 与主表 v6.8.5 行。

### 版本面

- `mindforge/core/version.py`、RELEASE.md、LAUNCH.md、README
  （中英）、官网、7 个版本钉住测试同步到 6.8.5。全量 **1707** 项通过
  （1705 passed / 2 skipped）——纯文档版，无新增契约。


## [6.8.4] - 2026-12-05

75% 冲刺第二轮（判分口径 + temporal 诊断）：日历等价判官把同一管道的
全量分数从 71.30% 推到 **73.57%**（+2.26pt，46 题回收、0 题反转，
adversarial 防线分毫未动）；结构化日期表证伪并如实记录；全仓 bug 级
体检归零。发布口径（v1 提示词 + k=5 + v1 判官）保持可复现不变；
公开 API 不变。

### 新增

- **日历等价判官（`--judge-prompt v3`）**：v2 判据之上加日历等价规则——
  关系式时间 gold（the Friday before 15 July 2023 / the week of
  23 August / two weekends before 17 July）与换算正确的绝对日期语义
  相同，9-10 分；换算错误（差一天/一周/选错锚点）照常扣分。在
  v5@k30 全量 preds 上离线重判 1,986 问（同一 preds，只换判官）：
  **71.30% → 73.57%**（temporal 67.3% → 72.3%、open-domain 28.1% →
  34.4%、multi-hop 42.9% → 46.1%、single-hop 83.2% → 85.0%，
  adversarial 78.9% 一分未动）。
- **评测 harness 扩展**：`--date-table`（结构化会话日期表 + 星期锚，
  组装层）、`--refine-gate`（问题形态门控，见 6.8.3）、judge v3 路由；
  输出命名新增 `_dtable` / `_rgate` / `_j3` 后缀。

### 证伪（如实记录）

- **`--date-table` 结构化日期表：证伪**。temporal 硬错分解显示
  79 题全证据硬错中仅 11 题 duration 类（收益上限 +0.55pt），而
  conv-26 冒烟 **-2.0pt**（temporal -8.1）：日期表把答案形态推向精确
  绝对日期，而 27 题 when 型 gold 本身是模糊关系式表述——判分需要
  日历等价而非生成侧改写。实证：「the Tuesday before 20 July 2023」
  答「18 July」是正确日历算术却被 j2 判错。结论：temporal 残余主缺口
  在判分口径，不在生成侧（flag 保留默认关闭）。

### 体检（全仓 bug 级归零）

- ruff bug 级规则（F/E7/E9/W6/B/PLE）全仓 0：12 处清偿——
  embedding_eval 降级警告静默从未生效（from-import 后局部赋值，
  改模块属性赋值）、评估闭包晚绑定（default-arg 显式绑定）、
  评估结果集死循环体（整段无效果代码）等真问题 + 死赋值/无效导入。

### 实测与测试

- 15 项新契约（tests/test_v683_bench.py：门控纯函数 / 时间形排除 /
  枚举形放行 / 日期表构造与星期锚 / j3 契约与路由）；全量
  **1707 项通过（1705 passed / 2 skipped）**。


## [6.8.3] - 2026-12-05

multihop 门控 refine：把 v6.8.2 证伪的 ungated 自校补全（temporal
-8.1pt）按问题形态重新启用——只对「枚举/清单形且非时间形」的问题
做 refine，伤害区（temporal）在门上归零。

### 新增

- **`--refine-gate` 问题形态门控**：`REFINE_GATE_TEMPORAL`（一切带
  时间标记的问题排除：when / how long / how many weeks / passed
  between / 月份词 / 年份 / as of）+ `REFINE_GATE_ENUM`（what are/
  were、which、list、mention、both、what ... did、who have、how many
  times 等）。只看问题文本，运行期无类别标签。全量 1,986 问测得
  覆盖 785 问（39.5%）：multi-hop 66.7%、temporal 泄漏仅 4/321
  （1.2%，均无任何时间标记）、single-hop 44.5%、adversarial 42.4%。

### 实测

- conv-26 冒烟（v5@k30 + judge-v2 + 门控 refine）：71.4% → **72.4%**
  （+1.0pt）。multi-hop 43.8% → 53.1%（+9.4，与 ungated 相同的收益
  被完整保留）、temporal 73.0% 不变（伤害区归零，对照 ungated
  -8.1）、single-hop 84.3% → 85.7%、adversarial 83.0% 不变；
  open-domain -15.4（n=13，2 题翻转，经核对均未触发门控，属判官
  采样噪声）。
- 全量 1,986 问复验收口（v6.8.5 测得终数）：71.30% → **71.60%**
  （j2 口径，+0.30）；j3 日历等价口径重判同一 preds → **74.57%**。
  同 preds 对照 73.57% → 74.57%，门控 refine 真实效应 **+1.0pt**，
  与冒烟完全一致（详见 6.8.5 与 docs/BENCHMARKS.md §2.9）。


## [6.8.2] - 2026-12-05

75% 冲刺第一轮（生成侧 + 检索 k 网格）：LoCoMo 全量 1,986 问从发布口径
58.4% 提升到 **64.6%**（+6.2pt），六个提示词版本、两种上下文选择策略与
两版答案核验 pass 全部实测，四个方向三个被证伪并如实记录。发布口径
（v1 提示词 + k=5）保持可复现不变；公开 API 不变。

### 新增

- **生成提示词 v5（`--gen-prompt v5`）**：在 v3「主题存在性拒答门」之上
  加两条产出约束——temporal 强制换算绝对日期（禁照抄 yesterday/last week
  等相对时间词，分两步：先找片段日期、再相对参考日期换算）+ 严格范围
  （只答所问细节、不附加未问信息；问到的细节要给全）。全量 k=10 实测
  58.36% → **60.52%**（temporal 40.2% → 52.6%，+12.5pt），是提示词系列
  第一个净增益（v2/v3 净分持平，得分只在类目间零和搬运）。
- **评测脚本 k 网格支持**：`locomo_ctxwin_eval.py` 输出文件名含 k≠10 后缀
  （修复 k=15/20 冒烟误撞 k=10 断点文件的命名 bug），`--verify` 核验
  pass 开关与三档核验提示词（SUPPORTED/DERIVED/UNSUPPORTED，只降级
  UNSUPPORTED）。
- **证据召回策略对照（`locomo_evidence_recall.py --strategy`）**：topk /
  groupdiv（过取 4k 组轮转均衡）/ hybrid（60%rank+40% 组广度）三策略
  纯函数实现，确定性可复算。全量结论：同 k 下多样性选择无净收益
  （groupdiv 把 single-hop 全证据命中 93% → 84%，hybrid 与 topk 打平），
  multi-hop 增益只能靠加大 k。
- **k 上限网格扩到 k=25/30 × ctxwin=2/3**：全证据命中上限
  k=30/ctxwin=2 达 **85.7%**（multi-hop 49% / temporal 91% / single-hop
  96%）；ctxwin=3 再抬 2-6pt（k=30 multi-hop 52%）。

### 实测（全量 1,986 问，DeepSeek deepseek-chat，判官 ≥9/10）

- v5 @ k=10：60.52%（v5 冒烟链路：v4「原词回声」被证伪——temporal
  崩到 13.5%，模型照抄相对时间词；v4 未进全量）
- v5 @ k=20：62.99%（multi-hop 27.7%、temporal 58.6%）
- **v5 @ k=30：64.60%（终选）**：multi-hop 12.1% → 30.5%、temporal
  40.2% → 59.2%、open-domain 13.5% → 24.0%、single-hop 66.3% → 74.3%；
  adversarial 95.3% → 80.5%（拒答 bias 零和旋钮的既有代价）。检索
  p50 56.8ms，成本瓶颈在生成侧 API（每问约 70 块上下文）。
- 证伪记录（省下全量成本的关键）：--verify 单档核验 conv-26 冒烟
  21-33%（temporal 换算日期被整批误杀）；三档核验仍 30%——陷阱的
  近似证据与真类目的推算答案在片段层不可分，adversarial 张力只能
  靠判分口径（双判官/语义等价）解决，系统侧无解。
- **语义等价判官（`--judge-prompt v2`，独立报告口径）**：判据改为
  「问题所问的信息是否给出」——措辞差异与额外信息不扣分，缺所问
  细节/答错才扣。全量 v5@k30 实测 **71.30%**（较 v1 判官口径 +6.7pt：
  single-hop 74.3%→83.2%、multi-hop 30.5%→42.9%、temporal
  59.2%→67.3%；adversarial 仅 -1.6pt，金标语义换算层不变）。与发布
  口径分开报告，互不覆盖。
- **--refine 自校补全 pass：证伪**。conv-26 冒烟净 -0.5pt：multi-hop
  +9.4 但 temporal -8.1（二次检查把算对的日期改错）。按类目门控
  （仅枚举/多部件问句）列为 v6.8.3 候选。
- 剩余 75% 缺口归位（71.30% → 75%，约 74 题）：multihop ev-present
  残余 123 题（证据全在但跨 70 块组装不全）> adversarial 口径张力
  （94 题，系统侧已证无解）> temporal 日期算术硬错 51 题。详见
  `docs/BENCHMARKS.md` §2.6-2.8。

### 契约

- 新增 `tests/test_v682_bench.py`：12 项契约（选择策略纯函数性与
  确定性、组均衡语义、提示词槽位一致性、v3/v5 关键规则在场、
  --verify 三档标签、argparse 选择面与命名约定）；版本钉值同步
  6.8.1 → 6.8.2。**全量 1692 项通过**（1690 passed / 2 skipped）。

### 兼容性

- 公开 API 不变；`mindforge.bench` 协议不变；默认生成口径仍为 v1
  （58.4% 可复现）；存量库字节级兼容。

## [6.8.1] - 2026-12-04

评测正确性修复版：修正 LoCoMo 类别映射 1↔2 写反；打通 MindForge-bench
到 58.4% 全量口径的复现链路（此前 harness 缺坐标 tags 与时间锚，复现
必失真）；新增无 LLM 的确定性证据召回 harness，把「判官分 75% 可达性」
变成可本地度量的问题。公开 API 不变；存量库字节级兼容。

### 修复

- **LoCoMo 类别映射修正（1↔2 写反）**：`mindforge/bench/datasets.py`
  的 `LOCOMO_CATEGORY_MAP` 此前为 1→temporal / 2→multihop，与真实数据
  相反。修正为 **1→multihop(282) / 2→temporal(321) / 3→open_domain(96)
  / 4→singlehop(841) / 5→adversarial(446)**。核对依据（可对 locomo10.json
  复算）：category=1 的题 95%（269/282）金标证据横跨 ≥2 个 session
  （多跳特征），category=2 仅 9%；category=2 有 82%（263/321）为
  "When did/How long" 型时间问句。v6.5.12 全量 58.4% 报告按真实映射
  解读为：multihop 34/282=12.1%、temporal 129/321=40.2%、singlehop
  558/841=66.3%、open_domain 13/96=13.5%、adversarial 425/446=95.3%
  （总分不变，仅类别归位；钉住测试同步更新）。
- **MindForge-bench 复现口径对齐（此前无法复现 58.4%）**：通用
  harness 的 `MindForgeBackend.add/search` 此前不带 `day:/dia:/ctxgrp:/
  ctxseq:/ctxdate:` 坐标 tags、不透传 `expand_context`/`time_anchor`，
  导致 `MindForge-bench run` 与全量管道复分必失真。v6.8.1：LoCoMo
  加载器随条目透传 `meta.turn_metas`（dia/session/日期），backends 按
  全量管道同源方案打 tags，runner 按组计算时间锚（组内最晚 session
  日期）并透传参数；CLI 新增 `--expand-context N`（全量口径用 2）。
  只实现旧协议（`add(texts, category)` / `search(query, k)`）的第三方
  后端在 TypeError 上自动降级，行为兼容。

### 新增

- **确定性证据召回 harness（`benchmarks/locomo_evidence_recall.py`）**：
  无 LLM、纯确定性——对每问检查金标证据轮原文是否出现在检索组装
  的上下文里（与 58.4% 管道的入库 tags 与 ctx 组装逐行同源），一次
  入库测多组 k，输出逐问 NDJSON + 按类别汇总。k=5/8/10/15/20
  （ctxwin=2，全量 1977 问，结果入库 `benchmarks/results/`）：
  全证据命中率 multihop 12→40%、temporal 72→86%、open_domain
  30→48%、singlehop 87→95%、adversarial 90→97%。**判官分检索硬上限
  随 k 从 71.9% 升至 83.6%（k=20）**——75% 理论可达，k≥10 后召回
  不再是第一约束，缺口大头在生成侧（singlehop 证据在库但答错 27pt、
  temporal 相对日期换算 39pt）。
- **生成侧改进提示词（`--gen-prompt v2`）**：全量评测脚本
  `locomo_ctxwin_eval.py` 新增 v2 提示词（先通读全部片段再答/列举题
  强制穷举/时间两步换算给具体差值），默认 v1 保持 58.4% 口径可复现；
  另增 `--data` 覆盖数据集路径。指向实测错误结构：327 例假拒答
  （16.5%）+ temporal 日期换算失分 + multihop 列举不全。

### 测试与版本面

- 测试数 1672 → **1680**（+8：映射修正 1 / harness 口径契约 6 /
  turn_metas 对齐 1）。全量 **1680** 项测试通过情况以 CI run 日志为
  准（本地实测 1678 passed / 2 skipped，均为 LoCoMo 数据条件跳过）。
- `mindforge/core/version.py`、RELEASE.md、LAUNCH.md、版本钉住测试
  同步到 6.8.1。docs 一致性守卫全量 PASS。


## [6.8.0] - 2026-12-04

「看见记忆」版：路线图 Web UI 落地——本地只读控制台一条命令进浏览器；集成片段生成器把接入摩擦压到一次复制粘贴；全面体检揪出 6 处导出明文落盘权限漏洞并清零。公开 API 不变；存量库字节级兼容。

### 新增

- **`MindForge dashboard`（本地 Web 控制台，v6.8.0 头号特性）**：`MindForge dashboard` 一条命令起服务，浏览器打开 `/dashboard` 即可查看记忆库——统计卡（总数/分类/标签/星标/置顶/库大小）、层级/隐私/分类分布条形图、Top 标签、最近记忆、关键词检索。只读、零依赖：自包含单页 HTML+CSS+JS（无 CDN/外链资源），复用 REST API 既有认证与隐私模型。安全设计三层：壳数据分离（`/dashboard` 壳不含任何记忆数据，数据全部位于 `_check_auth` 之后的 `/api/dashboard` 与 `/api/search`）；XSS 双保险（页面 JS 一律 `textContent` 渲染 + 严格 CSP `default-src 'none'` 下发）；隐私过滤（`/api/dashboard` 按 actor 走 `_filter_by_privacy`，与 list/search 同口径；加密条目预览经 `_plaintext_for_index` 在内存解密，不写回磁盘/FTS5，沿用 v6.7.9 安全边界）。非 localhost 绑定必须设 `MINDFORGE_API_KEY`（fail-closed）；`MINDFORGE_READONLY=1` 时页面显示只读徽标。13 项新契约（`tests/test_v680_dashboard.py`）。
- **`MindForge integrate`（集成片段生成器）**：`MindForge integrate --target mcp|langchain|crewai|langgraph|python|rest|cli` 一条命令输出可复制集成代码——MCP 注册 JSON（入口名与 pyproject 真值一致）、LangGraph/CrewAI 适配器（类名与真实模块对齐，防文档漂移）、Python SDK、REST curl、CLI。路径参数经 JSON 转义，任意 db 路径不破坏片段结构。9 项新契约（`tests/test_v680_integrate.py`）。
- **facade `dashboard_summary()`**：控制台聚合数据方法（actor 隐私过滤、recent 上限 50、preview 截断 1–1000 钳制），REST `/api/dashboard`（第 66 个分发点）与未来 MCP 工具共用。

### 修复 / 安全

- **导出文件权限收紧（0644 → 0600，P1）**：全面排查导出明文落盘路径，修复 6 处同机其他用户可读——Agent 导出（含审计日志）与 Excel/CSV 双分支（core/storage.py）、Facade CSV 与 Markdown（core/mindforge.py）、Obsidian vault 逐文件（core/mindforge.py）、CLI export JSON（含全部明文，独立于 facade 的写出路径）、CLI export HTML/XML（write_text 直写）、CLI 加密导出（盐值+密文头）。与 JSON 导出、密钥文件、备份恢复的 0600 惯例对齐。8 项新契约（`tests/test_v680_security_fixes.py`）。
- **测试静态检查归零复验**：ruff F/E9/B/PLE 深扫 90 → 0（49 处未用 import、30 处未用变量赋值——一律保留调用副作用、5 处 `zip()` 补 `strict=True`、1 处循环变量闭包显式绑定、1 处 `assertRaises(Exception)` 盲断收紧为 rekey 实际抛出的 `SecurityError`、可用性探测改 `find_spec`）；修复 1 处测试自身 NameError 隐患（v657 图测试 `stats` 引用）。

### 测试与版本面

- 测试数 1642 → **1672**（+30：dashboard 13 / integrate 9 / 安全修复 8）。全量 **1672** 项测试通过情况以 CI run 日志为准（本地实测 1670 passed / 2 skipped，均为环境条件跳过：LoCoMo 数据集不在本地、openpyxl 已装时走 xlsx 路径的互补用例）。
- `mindforge/core/version.py`、README（中英）徽章/故事行/硬数字条、官网（JSON-LD / 顶栏 / hero / 安装示例 / 开发者板块 / 五处测试数 / 更新日志）、RELEASE.md、LAUNCH.md、版本钉住测试全量同步到 6.8.0。


## [6.7.11] - 2026-12-02

外部安全审计复核收口版：对照当前源码逐条核验审计点名（高危 SSRF 项确为误报、硬编码密钥均为测试假口令、base64/Δimp 非混淆），并清偿剩余两项低级别建议。公开 API 不变；存量库字节级兼容；默认行为不变。

### 安全 / 最小权限

- **只读最小权限模式（`MINDFORGE_READONLY=1`）**：REST 拒绝一切 POST/PUT/DELETE（403），GET 检索/统计保留；MCP 仅放行只读白名单工具（fail-closed，非白名单返回工具错误且不执行副作用）。为对外发放最小权限 token 提供机制——不可信 Agent 指向只读实例即可召回/查询但无法增删改。默认关闭，存量部署不变。5 项新契约（`tests/test_v6711_readonly.py`）。SECURITY.md 增补最小权限部署说明。
- **dsh 插件依赖锁版本**：`plugins/dsh/package.json` 的 `^` 浮动依赖/dev 依赖改精确版本（dsh-session/dsh-tools 0.2.0-rc.2、@types/node 22.20.5、typescript 5.9.3），并同步已入库的 `package-lock.json`（lockfileVersion 3）根条目，`npm ci` 复现审计树；peerDependencies 保留范围语义。

### 审计复核结论（误报澄清，见 SECURITY.md / 本条目）

- 高危 `metadata.google.internal`（event_bus.py）位于 SSRF **拒绝黑名单**，命中即 raise，非访问；Webhook 有 DNS 全解析校验、禁跟 3xx、拒内网/回环/链路本地（fail-closed）。
- 5 项"硬编码密钥"均在 tests/ 下，为 rekey/加密导出/2FA 的假测试口令，非真实凭证。
- base64 为加解密序列化与多模态/联邦传输编码；`Δimp` 为 CLI 输出符号；均非代码混淆。

### 测试与版本面

- 测试数 1637 → **1642**（+5 只读契约）。全量 **1642** 项测试通过情况以 CI run 日志为准（本地实测 1641 passed / 1 skipped，LoCoMo 数据集条件跳过）。
- `mindforge/core/version.py`、README（中英）徽章/故事行/硬数字条、官网（JSON-LD / 顶栏 / hero / 安装示例 / 开发者板块 / 五处测试数 / 更新日志）、RELEASE.md、LAUNCH.md、7 个版本钉住测试全量同步到 6.7.11。


## [6.7.10] - 2026-12-02

「60 秒正反馈」版：把安装变成一条命令立刻可见的跨会话记忆证明；首屏改用无法伪造的硬实力数字。公开 API 不变；存量库字节级兼容。

### 新增

- **`MindForge demo`（60 秒验证）**：一条命令在临时库跑两个**独立进程**——进程 A 教一句话 → 退出 → 进程 B 召回，成功退出码 0、失败 1；不触碰用户真实库，零依赖模式即可，实测约 2 秒。README 中英第一屏放置 `pip install mindforge-memory && MindForge demo` 与真实输出示例，让「安装→正反馈」在 60 秒内闭环，而非读完长文档再决定。4 项新契约（`tests/test_v6710_demo.py`：跨进程召回 / cwd 零污染 / --help 可见 / <60s）。

### 传播口径

- **首屏硬实力数字条**（README 中英，随 PyPI 长描述同步）：1637 项测试 · 10 万条（约千万字）检索 p50 3.0 ms · 单文件 98 MB，全部指向可复现的 docs/BENCHMARKS.md；不以下载量为卖点（下载量含镜像与扫描器，不可作为真实用户证据）。

### 测试与版本面

- 测试数 1633 → **1637**（+4 demo 契约）。全量 **1637** 项测试通过情况以 CI run 日志为准（本地实测 1636 passed / 1 skipped，LoCoMo 数据集条件跳过）。
- `mindforge/core/version.py`、README（中英）徽章/故事行/硬数字条、官网（JSON-LD / 顶栏 / hero / 安装示例 / 开发者板块 / 五处测试数 / 更新日志）、RELEASE.md、LAUNCH.md、7 个版本钉住测试全量同步到 6.7.10。


## [6.7.9] - 2026-12-02

主张人话化 + 主张审计抓出真 bug 版：价值主张压成一句可复述的人话；审计发现「已作废事实仍被当现状召回」的真实缺陷并修复；全面体检深扫归零。公开 API 不变；存量库字节级兼容。

### 价值主张人话化

- **一句人话**：「你的 Agent 会记得你上个月说过什么，也不会拿三个月前就作废的事糊弄你 / Your agent remembers what you told it last month — and won't feed you facts that expired three months ago.」同步 README（中英）首屏、官网 hero、LAUNCH.md 钩子/Tagline/首推、OG 分享卡片重生成。

### 修复（主张审计发现的真实 bug）

- **P1 已作废 / 尚未生效事实仍被当前检索召回**：`supersede` 与 conflict reconcile 会关闭旧事实有效窗口（`valid_to=now`），但 `query.search` 主路径此前不过滤 bi-temporal 窗口——旧事实关窗后仍被当现状召回，与产品主张和 README「expires the old fact」表述不符。修复：新增 `_fact_current`（`valid_to>0 且 <=now` 或 `valid_from>now` 判非当前），在结果构建点与第 5/6 路补盲点统一过滤；`valid_at` as-of 历史查询、版本与审计保留不受影响；0=无边界的既有默认行为不变。7 项新契约（`tests/test_v679_expired_facts.py`：过期隐藏 / 未来生效隐藏 / 无边界回归 / supersede 旧隐新显 / as-of 历史保留 / temporal 路过期过滤 / 加密库过期隐藏）。

### 全面体检与清偿

- **ruff F/E9/B/PLE 深扫归零**：B905 `zip()` 无 strict 8 处加 `strict=True`（两侧长度同源构造或有 len 守卫，正常路径零行为变更；杜绝静默截断导致的错配缓存/错配向量）；B009 常量 getattr 2 处改直接属性访问；B007 未用循环变量 13 处改名（按循环实例精确改，同名有用循环不动）。
- 门禁复验：compileall 全过；bandit -lll High 0；SQL f-string lint 69 文件 0 unsafe；mypy（收敛清单）Success；e2e CLI 16/16、daemon 13/13；文档一致性守卫全过。

### 测试与版本面

- 测试数 1626 → **1633**（+7 过期事实契约）。全量 **1633** 项测试通过情况以 CI run 日志为准（本地实测 1632 passed / 1 skipped，LoCoMo 数据集条件跳过）。
- `mindforge/core/version.py`、README（中英）徽章/架构图/故事行、官网（JSON-LD / 顶栏 / hero / 安装示例 / 开发者板块 / 五处测试数 / 更新日志）、RELEASE.md、LAUNCH.md、7 个版本钉住测试全量同步到 6.7.9。


## [6.7.8] - 2026-12-02

「被看见」版本：功能代码零变更，把工程价值翻译成传播价值。公开 API、异常类型与文案零变更；存量库字节级兼容；测试数维持 1626。

### 钩子与叙事

- **README 双语钩子重写**：开头从技术栈陈述改为结果导向——「你的 AI 关掉再打开，还认得你 / Your AI forgets you every time you close it. MindForge makes it remember.」；身份反差故事（18 岁中专生、八个多月、1626 项测试）前置到第一屏；中文 README「项目简介」上移至评测细节之前；单机边界声明保留在头部。

### 演示与复现

- **真实 CLI 演示 GIF**（`docs/assets/demo.gif`，365KB）：三幕结构「教一次 → 关掉进程 → 新进程依然召回」，全部画面来自真实 subprocess 运行的 CLI stdout（零依赖模式 --json），无手拼数据；生成脚本 `scripts/make_demo_gif.py` 入库可复现（Pillow 仅为生成依赖）。
- **可复现案例**（`examples/contract_lookup_demo.py`）：300 条带唯一合同编号的客户记录、50 次随机编号查询，固定种子 20261202，零依赖模式实测 **top-1 命中 50/50**、查询 p50 2.52ms / p95 2.76ms、写入 0.52s。

### 渠道与首发

- **LAUNCH.md 首发套件**：一句话钩子（中英）、三十秒 pitch、Show HN / Reddit / Product Hunt / X 英文文案、中文渠道叙事、首发执行清单与跟帖弹药；所有数字可溯源到 README / CHANGELOG / docs/BENCHMARKS.md。
- **官网 SEO**：新增 1200×630 OG 分享卡片（`website/assets/og-card.png`）与 og:image / twitter:image 元信息；预留 Google 站点验证插槽。

### 效果证明与诚实边界

- **docs/BENCHMARKS.md**：实测数字统一口径页——合同编号案例、LoCoMo 全量演进（24.2% 基线 → 51.5% 双判官 → 58.4% 终局）、与 mem0 官方 92.5 的口径差异说明（题量 / 系统边界 / adversarial 判法三处不同，不硬比），以及短板清单（零依赖三路检索、单机边界、multi-hop 12.1% / open-domain 13.5%、无可公开企业客户）。
- 同口径对比邀请：`mindforge.bench` 的 `BaseBackend` 协议对任何系统开放，欢迎提交 MindForge 输掉的同口径结果。

### 版本面

- `mindforge/core/version.py`、README（中英）徽章与架构图、官网（JSON-LD / 顶栏 / hero / 安装示例 / 开发者板块 / 更新日志）、RELEASE.md 全量同步到 6.7.8；7 个历史版本钉住测试随动到 6.7.8。

### 测试与验证

- 全量 **1626** 项测试通过情况以 CI run 日志为准（本地 `pytest --collect-only` 实测收集 1626 项）。
- 本地全量复验：1625 passed / 1 skipped（LoCoMo 数据集条件跳过）；文档一致性守卫 98 项断言全过；ruff F/E9/B 对新增脚本 0 发现；演示 GIF 与合同编号案例均为真实运行产物。


## [6.7.7] - 2026-12-02

异常链清偿与全面体检收口版：对 v6.7.6 做全面体检（CI 六 job 本地全量复现 + compileall + ruff F/E9/B/PLE 高信号规则深扫），确认无功能性 bug；清偿全部 9 处 B904 异常链缺失，4 处非功能死代码已随 62981e6 先行合入。公开 API、异常类型与文案零变更；存量库字节级兼容。

### 修复与清偿

- **B904 异常链全量清偿（9 处）**：`api/server.py` 时间戳校验、`cli/main.py` 路径解析与 DNS 校验、`core/filelock.py` 锁竞争超时、`core/mindforge.py` backup key_file 拒绝、`core/storage.py` 路径解析与 rekey 回滚、`scripts/baidu_push.py` Sitemap 解析、`scripts/e2e_cli.py` JSON 契约——统一补 `raise ... from`，底层异常显式保留为 `__cause__`，traceback 不再把原始错误降级为隐式上下文；异常类型与文案不变。
- **死代码清偿（4 处，62981e6）**：`recall.py` 自赋值改注释化 pass；`e2e_daemon.py` p95 死代码纳入延迟契约输出（断言仍仅 p50<50ms）与多余 f 前缀移除；`check_sql_fstring.py` 未使用 `Dict` 导入移除。

### 测试与验证

- 新增 6 项异常链契约（`tests/test_v677_exception_chains.py`）：API 时间戳 / storage 与 CLI 路径解析（mock 注入 OSError/RuntimeError）/ CLI DNS（mock gaierror，零网络）/ 文件锁超时（真实双 fd 竞争，Linux flock 与 Windows msvcrt 均适用）/ Sitemap 非法 XML（真实临时文件）。
- 本版 CI `pytest --collect-only` 实测收集 **1626** 项，官网、README（中英）与本条目已统一为 1626。
- 全量 **1626** 项测试通过情况以 CI run 日志为准（本地 `pytest --collect-only` 实测收集 1626 项）。
- 本地全量复验全绿：pytest 1625 passed / 1 skipped（LoCoMo 数据集条件跳过）/ 27 subtests、e2e_cli 16/16、daemon 13/13、latency/scale guard、mypy、bandit -lll High 0、SQL f-string lint、docs 一致性守卫、wheel 干净环境冒烟、pip-audit 运行时+开发双扫描；ruff F/E9/B904 复扫 0 发现。

## [6.7.6] - 2026-11-30

诚实修复收口版：围绕 schema 版本与迁移、加密边界与派生数据、写入一致性、交付门禁、文档口径与索引水化完成 F1–F24 共 24 项修复。公开 API 不变；默认关闭派生数据加密时与上一版本字节级兼容；存量库可读、可迁移。

### P0：加密边界与 schema 迁移

- **F1 schema 版本诚实化**：`new_db` 在连接打开前判定；存量库不再被盖章为最新版本，`get_db_version()` 返回真实值；`doctor` 如实报告 v0 / 版本落后，不再假绿灯。
- **F2 版本化迁移框架**：新增 `mindforge/core/migrations/` 与 `0001/0002` up/down 脚本；`migrate_to_latest(dry_run=False)` 纯增量执行、整批单事务、失败回滚、升级前备份、迁移审计；新增 `migrate_down_to()`；脚本随 wheel 打包。
- **F3/F4 加密边界澄清与 ADR**：准确表述改为“正文静态加密（派生索引除外）”；`SECURITY.md` 增静态加密边界表；新增 `docs/ADR-001-derived-data-encryption.md`（8 章）。
- **F5 可选派生数据加密**：`MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived` 默认关闭，仅加密库可用；v2 blob (`MFv2` + nonce + salt + AES-GCM(base64(float32))) 与 v1 读路径兼容；开关状态持久化到 `mindforge_meta`；存在派生密文或开关开启时 `rekey()` fail-closed。

### P1：rekey、写入一致性、打包与 CI 门禁

- **F6 rekey 备份路径**：返回实际写入的 `backup_path`，修复 `data/.key` 误报为 `data/.key.key.bak`；覆盖三种 key_file 形态。
- **F7 FTS fail-closed**：update / rename_category 等三处 FTS 写入失败不再 warning 吞掉，纳入 `_with_rollback` 回滚主数据。
- **F8/F9 bench 打包与 wheel 冒烟**：`mindforge.bench` 进入 packages；CI 新增 `smoke-wheel`，干净 venv 安装 wheel 后验证 3 个 console script 与全部 packages import。
- **F10 发布 gate**：`release.yml` / `publish-pypi.yml` 发布前按同 SHA 反查 `ci.yml` 结论，CI 红阻断；保留补发幂等与显式 force 通道。
- **F11 覆盖率**：口径改为 `--cov=mindforge --cov-fail-under=0`，上传 `.coverage` / HTML / JSON artifact，阈值收紧留 TODO。
- **F12 写闸注释与单点 setter**：`encryption` 改为 property + setter，所有切换走 `_set_encryption()` 并在写闸内清空缓存。
- **F17 typecheck 真实化**：移除 `continue-on-error` 与命令尾放行；新增 `mypy.ini` 限定已收敛模块，注入类型错误即失败。
- **F20 embedding 同事务**：`_store_embedding(commit=False)` 并入 `add_memory` 主事务与 `batch_add` savepoint，失败随主事务回滚。
- **F21 连接注册表竞态**：`_all_conns` / `_conn_owners` 注册移入 `_access_lock`，与注销对称。
- **F24 归档恢复语义**：按归档记录 `encrypted` 状态重建密文/明文；缺密文时降级为明文，避免不可解记录；不新增 DDL。

### P2：文档、索引、脚本与版本收口

- **F13/F14 文档偏差**：部署指南删除无效 `MINDFORGE_RATE_LIMIT`，审计改为 SQLite `audit_log` 表 + `audit-prune` + 备份，MCP 仅 stdio；KDF 统一为 scrypt 默认 / PBKDF2 历史兼容；cryptography 版本统一为 `>=50.0.2,<52`，FastAPI 表述改为 Python 标准库 `http.server`。
- **F15 产品表述与一致性**：P2P 联邦网络改为“联邦协议与本地队列（传输由宿主提供）”；RRF-style 改为“未校准逐路最大分数融合”（权重校准记 M3）；100k / 700MB 明确为单机边界；production-grade 限定为“生产可用的单机工具”；README / 中文 README / 官网同步，文档一致性守卫 91 项 PASS。
- **F16 版本升级**：`__version__` 与 `VERSION_INFO` 升到 6.7.6；`pyproject.toml` dynamic version 自动跟随；README / 中文 README / 官网版本 spots 与测试钉同步。
- **F18 requests 可选依赖**：新增 `webhook = ["requests>=2.31"]` extra；未安装时 Webhook 降级 urllib 并显式告警。
- **F19 索引水化上限**：`get_indexable_documents(limit=100000, offset=0)` 支持按 `created_at DESC` 分页；超限时 warning + `hydration_truncated` 状态，明确加密库 FTS 为空时老记忆召回会真实缺失。
- **F22 SQL f-string lint**：新增 `scripts/check_sql_fstring.py`，AST 检查 `execute/executemany/executescript` 首参，白名单覆盖表名、排序列、占位符与参数化值，支持 `--warn-only`；接入 CI security job。
- **F23 复合索引**：v6.7.6 全部 DDL 集中在 `0002_v676.up.sql` 增量创建 `(category, created_at)` / `(layer, created_at)` / `(valid_from, valid_to)`；低基数单列索引保留不动。

### 测试数与验证口径（Q2）

- 本版 CI `pytest --collect-only` 实测收集 **1620** 项（历史口径：官网宣称 1,613 / AST 静态统计 1,610，均为旧版数据），官网、README（中英）与本条目已统一为 1620。
- 全量 **1620** 项测试通过情况以 CI run 日志为准（本地 `pytest --collect-only` 实测收集 1620 项）。
- 文档一致性守卫 `scripts/check_docs_consistency.py` 已实测全绿（含「官网 5 处测试数 == pytest 实际收集数」闭环比对）；动态门禁（全量测试、wheel smoke、coverage、mypy、发布 gate 预演）以 CI 结果为最终判据。
- 覆盖率门禁以 0 为临时基线（Q4 书面豁免），待 CI 实测总覆盖率后收紧（F11 后续项）。

## [6.7.5] - 2026-11-29

终极缺陷与安全修复版：围绕加密密钥、接口隐私、文件边界、事务原子性、资源上限与发布可复现性完成全链路加固。Windows / Python 3.12 本地全量 1613 项测试通过（1612 passed + 1 skipped，0 failed）；生产源码 pyflakes 无告警，bandit `-lll` High 级 0。

### 安全与正确性

- **跨进程密钥轮换互斥**：新增持久化 sidecar 文件锁（Windows `msvcrt` / POSIX `fcntl`），实例内 `rekey`、跨进程轮换与 `.rekey-tmp` 崩溃恢复全部串行化，避免并发覆盖唯一新密钥或竞争临时文件。
- **加密状态 fail-closed**：统一只读检测数据库密文与默认/旧版密钥文件；CLI、daemon 与 MCP 不再把未解锁加密库静默打开为明文库。显式指定但不存在的密钥路径不再回退到其他密钥。
- **MCP 身份与隐私边界**：启用共享密钥时由服务端绑定 `MINDFORGE_AGENT_ID`；list/search/valid-at 要求 actor，context 校验 actor 与 agent_id 一致，lineage 先验证记忆访问权，避免客户端伪造身份或读取 PRIVATE / STRICT 内容。
- **写权限与聚合隐私**：冲突自动调和、冲突衰减要求所有者或显式写授权，只读授权不再改写记忆；统计、时间线、情感分析、技能、联邦与共享冲突仅聚合或返回当前 actor 可见数据，压缩摘要不得降低源记忆隐私。
- **REST 身份防伪**：护照导出、agent/forget 与 GDPR erase 使用服务端派生 actor，不再信任请求体自报身份；时间线天数限制为 1–3650。
- **连接器文件沙箱**：JSON / CSV / Markdown / File 连接器校验真实路径，默认仅允许数据库目录及 `MINDFORGE_CONNECTOR_ROOTS`；限制 5 MiB、UTF-8 与换行归一。仅受信任本地 CLI 可显式导入外部路径，远程 MCP 无此旁路。
- **护照隐私与解密**：改为分页走存储读取、隐私过滤与内存解密，STRICT 始终排除；修复 PRIVATE 导出越权及加密库导出空白明文。
- **批量写入原子性**：`batch_add` 每条记录使用 savepoint，FTS 写入失败时回滚该条内存及索引，不再留下半提交记录。
- **资源与协议稳定性**：时间线核心函数强制 1–3650 天上限；daemon stdin/stdout/stderr 固定 UTF-8 JSONL，修复 Windows cp936 下中文响应无法按 UTF-8 解析的问题。

### 质量与发布工程

- **基准真实性**：并发错误、仍存活线程与并发写入计数不一致均计入失败，HTML 报告展示线程和异常诊断，不再误报 PASS。
- **可复现构建**：新增 `requirements-build.txt` 固定 build / twine / setuptools / wheel；发布工作流使用锁定工具，CI Action 全部固定为不可变提交 SHA；许可证元数据迁移到 SPDX `MIT`，消除构建弃用警告；reportlab 按 Python 版本分流，3.10 保留 5.1.0，避免 Pillow 13 的兼容性回归。
- **回归守护**：新增 62 项安全与隐私契约，覆盖跨进程锁、加密检测、actor 隐私、连接器越界、护照解密、批次回滚、中文 daemon 响应、只读越权、派生数据与聚合信息泄漏；同步更新 explain 和 bitemporal 的 actor 调用契约。

## [6.7.4] - 2026-11-24

静态卫生终清版：pyflakes 残留告警 **42 → 0 全量归零**（含 doctor 探测块 find_spec 化）。40 处修复全部经人工定性——15 处 argparse 无参子命令裸调用化、20 处死 import 清偿、field shadowing 清偿、死赋值消费化；另含一次发版前全量测试暴露的环境污染事故的根因记录与根治（key_file 默认锚定 db 同目录，含老用户兼容探测）。全量 1547 项测试通过（1545 passed + 2 skipped，0 failed）。

### 代码卫生（pyflakes 残留终清，均经人工复核非行为变更）

- **argparse 无参子命令 parser 变量裸调用化（15 处）**：`p_analyze = sub.add_parser(...)` 等——注册必须调用但返回值从未被引用（无参子命令没有 add_argument 链），pyflakes F841。裸调用语义完全等价，CLI 注册表行为不变。
- **死 import 全量清偿（20 处）**：typing.Tuple ×4 / Optional ×4 / Any ×2 / Dict / List 精简，json ×2 / re / shutil / hashlib ×2 / os as _os / json as _json / PBKDF2 局部冗余 redefinition 逐一删除。防误删机制：删除前对每个名字扫描全文件非 import 行引用（含字符串注解形态），借此检出 pyflakes 漏报——Any 在 memory_passport / follow_up / principled_forgetting 真实使用，避免误删。
- **doctor 环境探测块 find_spec 化（最后 2 条告警）**：`import cryptography` / `import sentence_transformers` 的 try-import 探测改为 `importlib.util.find_spec()`——探测语义下不执行模块代码（doctor 提速：sentence_transformers 真实 import 需数秒），ModuleNotFoundError 是 ImportError 子类故异常契约不变。pyflakes 不识别 noqa 的遗留告警就此清零。
- **storage.migrate_to_latest 的 current 消费化**：v6.7.3 如实记录为"未来迁移脚本占位"的死赋值，本版消费化——迁移起点版本 `from_version` 进返回体（迁移可观测，纯增量字段）。
- **storage.update_evolution 的 field 循环变量改名 fname**：此前 shadow 顶层 `from dataclasses import field`（dataclass 字段定义在 434/453/503 行真实使用 field()），shadowing 告警清偿，校验行为不变。
- **mindforge.rekey_from_password 的 PBKDF2_ITERATIONS_CURRENT 局部导入删除**：v5.7 时代局部导入遮蔽顶层同名导入且局部未用（pyflakes "redefinition of unused"）。教训如实记录：该告警语义是"局部定义冗余"而非"名字无引用"——首次修复误删顶层导入触发 F821（legacy 密钥文件验证路径真实使用），pyflakes 复扫立即暴露并恢复，顶层导入保留并补注释。

### 行为变更：key_file 默认锚定数据库同目录（环境事故根治）

- **MemoryConfig.key_file 默认值 `"./data/.key"` → `None`（锚定 db_path 同目录 `.key`）**：旧默认依赖 cwd，是 11-23 环境事故（见下）的根因——db 与 key 分处导致"库在临时目录、key 落进 cwd/data"的错位。新默认下键文件始终与库文件同处，跨 cwd 稳定；CLI `--key-file` 默认同步改为 None。**显式传 key_file 者（含旧值 `"./data/.key"`）行为完全不变**；encryption.py 底层 API 的函数级默认值不动（门面总是显式传参）。
- **老用户兼容探测（升级可解密保证）**：v6.7.3 及以前从固定 cwd 运行的部署，key 可能仍在 `cwd/data/.key`。初始化守卫在新 key 路径不存在而旧默认位置存在时，自动沿用旧路径（写回 config，后续 rekey/doctor 等消费点一致）并输出迁移指引日志——只读沿用不做静默移动，move 由用户显式决定。
- **升级注意事项**：若您此前显式传过 key_file，无任何影响；若依赖默认值，新库的 key 将建在库旁而非 cwd/data，旧库通过兼容探测自动沿用旧 key 位置。

### 环境事故（发版前全量测试暴露，如实记录）

- **data/.key 工作区污染**：v6.7.3 发布日（11-23 上午）加密库端到端抽查在仓库根 cwd 下运行，旧默认 `key_file="./data/.key"` 为相对路径——抽查的加密密钥文件落进仓库工作区。此后本地 CLI 类测试（v576 bitemporal / gdpr、v577 agent governance 共 8 例）读到该文件误判"加密库未提供密码"而失败。v6.7.3 发布前仅跑核心批次未跑全量故未暴露；本版全量测试暴露后清理（`rm data/.key`），8 例复绿，无数据损坏（该 key 无关联密文库）。根治见上方「行为变更」。

### 诚实边界

- pyflakes 全量归零（42 → 0），无保留项。剩余告警治理依赖上游 pyflakes 版本。
- `key_file` 锚定为本版唯一行为变更（默认值场景），已含兼容探测与升级说明；显式传参者零影响。
- `from_version` 为纯增量返回体字段；无新增契约文件（探测块 find_spec 化沿用既有 doctor 断言）。

## [6.7.3] - 2026-11-22

终极修 bug 版：全仓静态审查（pyflakes F821/F841 全量清偿）+ 安全扫描逐条复核 + 死代码清理。8 处未定义名（运行时 NameError 级）与 20+ 处死赋值全部修复/清偿，bandit 中高危告警逐条人工定性（全部为误报或防护已完备）。15 项新契约（tests/test_v673_fixes.py），全量 1547 项测试通过。

### Bug 修复（pyflakes F821，运行时 NameError 级）

- **K1（高）：knowledge_graph 4 处 except 块引用未定义 logger。** `_ensure_tables` / `_load_from_db` / 实体与关系写入路径的 `except sqlite3.OperationalError` 处理块全部调用 `logger.warning(...)`，但模块从未定义 logger——一旦建表/加载/写入失败，`NameError` 在 except 块内抛出并**掩盖原始 sqlite3 异常**，且该路径是静默降级设计（fail-safe），NameError 会把降级变成崩溃。修复：补模块级 `logger = logging.getLogger(__name__)`（与 storage/query/api.server 等全项目同一惯例）。契约：BrokenConn 注入 disk I/O error，无 NameError + warning 确实落日志（test_v673_fixes.TestKnowledgeGraphLogger）。
- **K2（中）：门面 5 处方法签名字符串注解引用未导入的 RecallResult。** `search` / `search_multi` / `search_chain` / `search_two_hop` 的返回注解 `-> "RecallResult"` 引用了从未导入的名字——运行时靠函数内局部导入兜底不崩，但 `typing.get_type_hints()` 反射与静态类型检查直接 KeyError/F821。修复：顶部导入 `from .query import QueryEngine, RecallResult`（query 本就在顶部导入，无循环导入风险），`search` 方法签名补上缺失的返回注解。契约：四个方法 `get_type_hints` 全部可解析且 return 注解为 RecallResult。

### Bug 修复（pyflakes F841 暴露的功能缺失/性能）

- **K3（高）：隐私合规报告两个恒零字段。** `generate_compliance_report` 的 `total_access_events` 只统计 `action=="access"` 的审计——全项目没有任何 `_add_audit("access", ...)` 写入点，该字段**自诞生起恒为 0**；`denied_count` 硬编码 0 且不进返回 dict。修复：读访问统计纳入实际落审计的动作（`access`/`search`），拒绝事件改为真实统计 `acl_deny`（federated_acl.check_access 的实际写入点），并作为新字段 `denied_access_events` 输出。契约：search 后计数增长 + ACL deny 规则命中后 denied_access_events ≥ 1（test_v673_fixes.TestComplianceReport）。
- **K4（中）：drama_binge 门面 did 归一后误传原值。** 归一化 `did = drama_id[:64] ...` 计算后传给 storage 的却是 `drama_id` 原值——与 list_lines_by_character / character_profile / drama_detail_stats 等全部兄弟方法模式相悖，超长 id / 非 str 边界行为偏离。修复：传 `did`。契约：None/非 str/超长 id 三种入参门面结果与直连 storage 等价（test_v673_fixes.TestDramaBingeFacade）。
- **K5（中）：检索阈值放宽降级不可观测。** v6.6.1「全候选弱相关放宽入榜线」的 `threshold_relaxed` 赋值后从未被读取（只留 debug 日志）——调用方拿到的 RecallResult 与正常检索无从区分，弱相关结果（~0.15 分）看起来像正常命中。修复：放宽触发时 `strategy_used` 追加 `+relaxed` 标注，与 `chain:`/`multi:` 系列同一可观测性契约。契约：弱相关场景 strategy_used 含 relaxed 且宁给弱相关不给空；正常命中不误标（test_v673_fixes.TestThresholdRelaxedAnnotation）。
- **K6（性能）：vector_search 逐条解密结果从未消费。** 每条向量命中都执行 `decrypt_content()` 但结果赋给 `content_text` 后丢弃——加密库下每轮检索白做 top_k×3 次 AES-GCM 解密。修复：删除无效解密，entry 保持密文态返回（docstring 未承诺明文；唯一消费方 query.search 融合阶段只读 entry.id/score，chunk 构造时自行按需解密——v5.6.2 既有逻辑）。契约：返回结构与 strategy 字段保持（test_v673_fixes.TestVectorSearchNoDoubleDecrypt）。

### 代码卫生（死代码清偿，均经人工复核非行为变更）

- outcome_learning：`old_outcome` 死变量清理，`importance_before` 对外契约字段保持（test_v673_fixes.TestOutcomeLearningContract 钉住）。
- memory_compressor：删除被实例方法同名覆盖的静态方法 `_idx_to_term`（类体顺序求值下前者不可达，唯一调用点走单参版本）。
- storage/knowledge_graph/mindforge/query/evolution/share_conflict：15 处死赋值清理（evolve_memories 衰减配置死变量、import_json 的 new_id 死表达式、review_schedule 的 next_review 纯浪费计算、多起解包/统计死变量等），每处留注释说明为何删除。
- CLI：7 处无占位 f-string 去 f 前缀、3 处循环体内重复 `from datetime import datetime` 上提循环外。
- 保留项如实记录：`migrate_to_latest` 的 `current` 为未来迁移脚本占位（注释明确）；CLI argparse 的 `p_*` 子命令变量为风格噪音非缺陷，不动。

### 安全复核（bandit 中高危逐条定性，全部不动）

- B104（cli serve 绑 0.0.0.0）：告警点恰是**阻止**绑 0.0.0.0 的 SSRF 防护代码，误报。
- B314（ElementTree fromstring）：已有 DOCTYPE/ENTITY 预检 + Python 3.12 expat 默认禁外部实体，防护完备。
- B608 ×2（indexer/query）：FTS5 MATCH 实为参数化（拼接串是参数值且双引号已转义）、`",".join("?"*n)` 为标准占位符模式，均误报。
- B310 ×5（urllib urlopen）：出站目标为用户自配的 OpenAI 兼容 api_base 与文档站 URL，标准 REST client 模式，非不可信输入。
- B615（HF load_dataset 无 revision）：bench 的 `load_dataset` 为本地数据集加载器（smoke 内置 / locomo 自备本地文件），与 huggingface hub 同名不同物，彻底误报。

### 诚实边界

- 本版修复全部来自静态分析暴露 + 人工复核，无新增功能面；K1/K3 属「从未正确工作过的路径」——修复后行为与设计意图对齐，无既有用户数据兼容风险（合规报告新增字段为纯增量）。
- pyflakes 余量：`bench/cli.py` 等处 unused import 为文档化常驻（`typing.Any` 预留接口），未在本版强清。

### Tests

- 新增 `tests/test_v673_fixes.py`：15 项契约（K1 logger 三态 / K2 注解解析 ×4 / K3 合规报告 ×2 / K4 did 归一 ×2 / K5 relaxed 标注 ×2 / K6 向量结果结构 / K7 outcome 契约）。
- 全量 **1547 项**（1545 passed + 2 skipped，0 failed；2 项 skip 为设计内环境条件跳过），2026-11-22 实测，91 个测试文件分 4 批全绿。
- bandit -lll 门禁档维持 0 High；`scripts/release.py bump 6.7.3 --count 1547` 预检全绿。

## [6.7.2] - 2026-11-21

开发/构建依赖维护版：清偿全部 4 个开放依赖升级 Issues（#19 / #18 / #16 / #5），运行时依赖零变更（`cryptography==50.0.2` 锁定不动）。另随版发布 v6.7.1 tag 后的 Windows 3.12 CI 挂死取证补丁（pytest-timeout 180s 强制 fail 守护，3de69ff）。全量 1532 项测试通过（1530 passed + 2 skipped，0 failed，与 v6.7.1 基线完全一致）。

### 依赖升级（#19 / #18 / #16 / #5，均为开发/构建工具链）

- **reportlab 5.0.1 → 5.1.0（#19）**：`requirements-dev.txt` 锁定升级。reportlab 仅用于 `benchmarks/generate_report.py` 的 PDF 性能报告（运行时代码与 tests/ 均不导入）。升级后报告生成全流程冒烟实测通过（PDF 正常产出、日志无错误）；Python 3.10 wheel 可用，CI 矩阵最低档不受影响。
- **setuptools >=61.0 → >=84.2.1（#18）**：`pyproject.toml [build-system]` 构建下限提升。61.0 是 2022 年首个 PEP 621 支持版，与最新版跨 23 个大版本；84.2.1 修复 wheel 标签与 stable-ABI 校验改用 sysconfig 数据、free-threaded 3.13/3.14 扩展后缀问题。升级后 `pip wheel` 构建 + editable 重装实测通过；setuptools 84.2.1 为 py3-none-any wheel，3.10 矩阵可装。
- **bandit 1.8.6 → 1.9.4（#16，按锁定注释惯例单独提交）**：升级前后以 CI security 作业同款命令（`bandit -r . -x tests,.venv,venv,website,examples -lll`）复核：**High 级 0 → 0，门禁档零新增**；新增 2 条 Low 级 B105（`token_estimate` / `auth_secret` 键名启发式误报，值为 0 / None），低于 -lll 阈值、不影响 CI。原锁定 1.8.6 的顾虑（3.9 矩阵）已随最低支持版升至 3.10 消除；security 作业本就使用未固定安装的最新 bandit，本次升级使本地锁定与 CI 实际行为对齐。
- **pip-audit 2.7.3 → 2.10.1（#5）**：`requirements-dev.txt` 锁定升级。2.10.x 修复 OSV 漏洞记录缺 `ranges` 字段时的 KeyError 崩溃、新增 `--osv-url` 自定义 OSV 源支持。升级后以 CI 同款步骤（pyproject dependencies 提取 + `pip-audit --strict -r`）实测：No known vulnerabilities found；Python 3.10 wheel 可用。

### 诚实边界

- 本版无运行时代码改动、无新增契约测试（纯依赖维护版，同 v6.5.3 发版工程版先例）；验证方式为逐项工具链冒烟（bandit -lll 前后对比 / PDF 报告生成 / wheel 构建 + editable 重装 / pip-audit 审计）+ 全量回归。
- bandit 1.9.4 新增的 2 条 Low 级 B105 误报如实记录（见上），未加 `# nosec` 压制——低于门禁阈值，留待后续规则基线统一治理。

### Tests

- 全量 1532 项（1530 passed + 2 skipped，0 failed；2 项 skip 为设计内环境条件跳过：LoCoMo 本地数据集缺失、openpyxl 已装走 xlsx 路径），2026-11-21 实测。
- 版本钉/文档一致性：`scripts/release.py bump` 预检（docs consistency guard + 7 文件版本钉测试组）全绿。

## [6.7.1] - 2026-11-19

海量记忆检索优化 + 多语种记忆对齐 + 端侧部署自检。检索 p50 全规模段下降约 16%（40k 库实测 67.3 → 56.3ms）；`metadata.lang` 语种元数据 + 跨语种锚点召回打通「英文查询 × 中文记忆库」中含版本号/数字形态的最小召回路径；`mindforge deploy` 环境自检让中小企业与独立开发者的本地化部署前置检查一条命令完成。26 项新契约（tests/test_v671_retrieval_i18n.py），全量 1532 项测试通过。

### 新增

- **多语种记忆对齐（P3，零依赖最小可行）**：`mindforge.core.lang` 三件套——`detect_language`（zh/en/mixed 双显著判定）、`normalize_cjk_variant` / `to_traditional_candidates`（繁简高频字归一）、`cross_lang_anchor_terms`（跨语种锚点抽取）。`add` 自动注入 `metadata.lang`（显式传入优先）；`search` 跨语种锚点补盲路：四路+FTS 全空且 query 含数字锚（v6.7.1 / 42 / 2026）时按 0.5 补盲分召回——中文库 × 英文查询的版本号/编号事实实测打通。
- **端侧部署自检（P4）**：CLI `mindforge deploy`（`--json` 供脚本消费）——python/sqlite FTS5 trigram/磁盘/加密依赖/嵌入引擎五项只读检查，零云依赖声明与快速开始指引。
- **规模延迟回归护栏**：test_search_latency_at_scale 以 4k 库 p50<70ms 守门（40k 同比例基线 67.3ms）。

### 优化

- **FTS5 检索（P1a probe 两阶段）**：AND 多词查询先以 df 上界最小的词做单链 probe（M1 计划）+ Python 层连续子串共现验证（trigram 短语语义严格等价），数学上 AND 共现行 ⊆ 任一词命中集；probe 候选不足/短词/OR/括号任一触发即回退原 M3 全链路，召回不劣化。真实低 df 多词查询为主要受益场景。
- **FTS5 检索（P1b 子查询先截断）**：原形态对全匹配行 JOIN memories 后才 LIMIT，JOIN 放大随库容线性涨；改为内层 LIMIT 后再 JOIN（40k 库 micro-bench 44.4 → 33.0ms，-26%）。trash 过滤保留在外层。
- **写入事务合并（P2）**：`add` 的审计 INSERT 并入主写事务（`commit=False`）——synchronous=FULL 配置下每条 add 少 1 次 fsync；审计 fail-closed 语义不变（"add" 非高敏动作，失败仅告警，主事务原子提交）。

### 诚实边界

- 无翻译模型，跨语种**语义**对齐不做——锚点召回仅覆盖含数字/编号形态的混合语料（v6.7.1 / 42 / 2026）；纯中文↔纯英文语义查询在降级检索下仍不可达，待向量引擎多语模型接线。
- 繁简归一为高频字表（~250 字对），非 OpenCC 全量映射；存储内容不做变体改写，归一只发生在查询侧。
- audit 合并在 SQLite WAL + synchronous=NORMAL 默认配置下收益≈0（commit 不 fsync），FULL 模式下才有 fsync 级收益——不夸大。

### 实测数据（v6.7.1 验收）

- 检索 p50：5k 9.9→8.3 / 10k 18.0→15.1 / 20k 34.6→28.8 / 40k 67.3→56.3ms（全规模段 -16%，p95 -12%）
- 写入：add p50 1.82→1.81ms（WAL-NORMAL 下 audit 合并收益≈0，如实记录）
- 全量 1532 项测试（1506 存量 + 26 新契约）

## [6.7.0] - 2026-11-18

标准化评测工具集：`mindforge.bench` 开放横向对比 Agent 记忆系统的统一基准。三段式解耦管道（Backend 检索 → Answerer 生成 → Judge 评分），MindForge 只是内置 backend 之一——任何实现 BaseBackend 协议的系统同等地位参赛。19 项契约测试，全量 1506 项测试通过。

### 新增

- **CLI `MindForge-bench`**（run / report 子命令）：零成本链路开箱即跑——`MindForge-bench run` 无需任何 API key（冒烟集 + 抽取式生成 + deterministic 判官）；`report` 多 run 聚合出 Markdown 对比表（总 acc / 类别 acc / Recall@K / MRR@K / 延迟分位）。
- **数据集**：内置中文冒烟集（12 问，singlehop/multihop/temporal 三类）+ LoCoMo 加载器（1986 问 / 10 会话，用户自备数据文件）。LoCoMo 官方类别数字映射（1→temporal / 2→multihop / 3→open_domain / 4→singlehop / 5→adversarial）已与 v6.5.12 全量报告类别分布逐项核对（113/282、39/321、558/841、425/446）。
- **判官双模式**：deterministic（must_have 关键词全命中；QA 式数据自动切换金标子串匹配，短答案支持反向命中）与 LLM（1-10 分，**≥9 记正确**——与 58.4% LoCoMo 全量报告同一口径，DeepSeek/OpenAI/本地 vLLM 等 OpenAI 兼容接口均可）。判官失败显式记 0 分并计数进报告，绝不静默漂白。
- **评测防泄漏**（接口层硬边界）：按会话分组独立记忆库（防跨会话串记忆，与全量管道同口径）；生成器只见「片段+问题」，接口层不接触金标准答案；每份报告自带环境声明（版本/Python/平台/seed/数据集/后端/判官）。
- **基线后端**：`context_window` 裸上下文窗口基线（不做检索，全部轮次直接当片段）——量化记忆系统的增量价值（冒烟集实测：MindForge 58.3% vs 基线 16.7%，MRR 0.792 vs 0.167）。

## [6.6.4] - 2026-11-17

并发登记与 daemon 契约修复：根除 v6.5.7 / v6.6.1 缺陷 #5 / v6.6.2 P3-7 三轮 Windows 文件锁修复的残余（pthread handle 复用使 ident 判活系统性误判），修复 v6.6.3「次要-2」回归（decompress 可逆契约恢复绿）。全量 1487 项测试通过。

### Bug 修复

- **缺陷 #10（高）：pthread handle 复用让死线程连接永久悬挂。** 实测连续 5 个线程 ident 全同——pthread handle 回收复用是常态资源。ThreadingHTTPServer 每请求一线程，死线程连接的属主 ident 会被下一个请求线程撞上，`_close_conns` 的 enumerate().ident 判活把它误判「属主存活」→ skip → 连接永久悬挂：Windows WinError 32 文件锁只是概率性躲过、从未根除。修复：`_conn_owners` 改存 Thread 对象，判活用 `owner.is_alive()`（基于 tstate_lock 状态，与 ident 复用无关）。契约：tests/test_v663_conn_registry.py 六项登记守护（死连接回收、存活登记保留、源码级防倒退）。
- **缺陷 #11（中）：daemon error 字段存在性判定误伤成功响应。** v6.6.3「次要-2」把返回 dict 含 error 键一律转 ok:false——decompress 成功返回 `{"decompressed": true, "restored_count": N, "error": ""}`（error 是压缩域状态位，空串 = 无错）被误转成 `ok:false, error:""`，e2e「decompress 可逆原子契约」自 376dad1 起红灯。修复：判定收紧为 error 非空才转失败。探针：e2e daemon 13/13 全绿。

### 文档

- 官网测试计数 1481 → 1487（六项连接登记契约）；中文 README 全量口径 1441 → 1447。

## [6.6.3] - 2026-11-17

终极修复版 + 检索增强：外审稳定性狩猎 3 项必修 + 2 项次要全清偿，temporal 解析六项修复（含一个 v6.5.7 既有量级 bug），检索层新增链式两跳 / 图路径感知 / open-domain 召回入口（named v6.6 targets 落地）。36 项新契约测试（tests/test_v663_fixes.py），全量 1481 项测试通过。

### Bug 修复（稳定性狩猎）

- **M1（高）：daemon 非法 UTF-8 输入杀死整个常驻进程。** v6.6.2 F2/F3 把 stdin 解码改为 strict，但 `for line in sys.stdin` 的迭代解码发生在单行 try/except 之外——任何一行含非法 UTF-8 字节（宿主 bug、二进制误写）直接抛 UnicodeDecodeError 逃出全部兜底，毫秒级主路径整 session 死亡。修复：daemon/server.py 与 cli/main.py 双处 strict → replace，坏字节行降级为 U+FFFD 走既有 bad json → ok:false 分支，进程继续服务。契约：真实子进程写坏字节行后 ping 仍存活（test_v663_fixes.TestDaemonContract）。
- **M2（中）：REST 413 之后对同一连接再发一个 400（双 HTTP 响应）。** `_read_body` 用 None 同时表达「已回 413」与「body 非法」，超限请求收到两个拼接的完整响应（413 + 400 "Invalid JSON body"）；keep-alive 客户端/反向代理会把第二个响应错配到下一个请求，静默丢请求。修复：新增 `_BODY_RESPONSE_SENT` 哨兵，do_POST/do_PUT 对已响应分支直接返回。契约：11MB 请求原始字节恰好一个 HTTP 响应（TestRestSingleResponse）。
- **M3（中）：加密写路径 lone surrogate 未捕获 UnicodeEncodeError。** JSON 规范允许 `\ud800` 转义，`json.loads` 产出含 lone surrogate 的 str，`add()` 全链路无清洗，encrypt() UTF-8 编码抛异常——REST 表现为 500 + 全 traceback。修复：facade add() 入口统一清洗（surrogatepass → decode replace），真实内容不可能合法携带 lone surrogate，全部接口受益。契约：add/search 全通（TestLoneSurrogate）。
- **次要-1：并发 rekey 竞态误报「数据损坏」。** 两线程同时 rekey 时失败一方被定性为「解密失败：数据损坏」，实际是竞态且回滚后数据一致。修复：facade rekey 加实例级互斥锁（主体移入 `_rekey_locked`），失败消息恢复真实定性。契约：并发 rekey 无「数据损坏」、错密码如实报「旧密码错误」（TestRekeyMutex）。
- **次要-2：daemon 错误被包装成 ok:true。** `memory-recall`/`memory-context` 在 agent 为空时返回含 error 字段的 dict，daemon 包装为 ok:true 静默吞掉配置错误。修复：handler 返回 dict 自带 error 字段时转发为 ok:false。契约：TestDaemonContract.test_minor2。

### Bug 修复（temporal 解析，第 5 路召回前置）

- **T1（实锤 bug）：年月查询解析恒 None。** 「2024年5月」命中旧第一分支后 `int(None)` 抛 TypeError 被静默吞掉，年月类查询整类失效（elif 分支为死代码）；ISO 年月（2024-05）完全无 pattern。修复：绝对日期模式带 kind 标签按类分派，年月返回**整月窗口**。
- **T2：英文月名日期完全不支持。** 「17 July 2023」「July 17, 2023」「May 2023」全解析 None——而 LoCoMo 语料与 fact 抽取 prompt 的日期恰全是该格式，时间锚定召回的证据匹配端在英文语料上基本死路。修复：新增 D Month YYYY / Month D, YYYY / Month YYYY 三类模式（月名全称+缩写，"may" 仅在强制带年份的模式内参与，不与情态动词冲突）。
- **T3（既有量级 bug）：N-数量分支 mult 算了从未乘上去。** 「两周前」窗口只有 2 天、「三个月前」只有 3 天——自 v6.5.7 起该路径窗口量级全错（v6.5.7 修复报告只发现了 regex 不匹配层，没发现这一层）。同轮修复：「三个月前」的「个」字隔断（regex 加 `个?`）与英文数字词（three months ago）。
- **T4：星期级表达无精确解析。** 英文 weekday（last Wednesday）完全不支持；中文「上周三」只能蹭「上周」-7±3 粗窗且 label 错标为「上周」。修复：last/next <weekday>（最近出现）与 上/下周X（日历周、周一锚定）精确日历运算，先于短语表匹配（「上周三」含子串「上周」，CN 短语循环加 offset 守卫防覆盖）。
- **T5：`_normalize_temporal` 对中文与星期零效果。** 旧归一化循环只遍历英文短语表——组装层窗口扩展对中文时间词完全无效。修复：补遍历 `_CN_TEMPORAL_RULES`（先长后短）+ 星期级归一（英文/中文）。
- **T6：证据端英文日期扫描空转 + 月粒度 LIMIT 无序。** `_temporal_candidates` 的 ISO LIKE 在英文语料上恒空、0.6 精确加权全程无效；月粒度 LIMIT 30 无 ORDER BY 命中子集任意。修复：SQL 端追加英文月名/日级 pattern（短窗口 ≤10 天时逐日生成），评分统一走 `_iter_window_dates`（ISO + 英文月名双格式），ORDER BY id 确定性。

### 新功能（检索增强，named v6.6 targets）

- **`decompose_two_hop()`（core/query.py，纯规则零 LLM）**：「X 然后 Y」式两跳问句规则拆解，只对显式分隔词触发，漏检查询安全降级原样直通（承 v6.5.4 LLM 拆解证伪教训）。
- **`search_chain()`（facade 新 API）**：链式两跳检索——hop1 先检索，从 top chunks 抽实体（KG 规则抽取，零 LLM），实体注入后续子查询再检索，融合去重。与 search_multi 的本质区别是子查询之间交换产物：multi-hop 桶 25.2% 的结构性根因（缺「hop1 结果 → 实体 → hop2」链式编排）落地。hop1 空召回自动退回并行融合。
- **`search_two_hop()`（facade 新 API）**：一站式入口——拆解命中走链式，未命中走普通 search。
- **图路径感知（第 6 路 `_graph_candidates` 增强）**：query 命中 ≥2 实体时在 graph_relations 上做有界 BFS 找实体对最短路径，路径桥接记忆加权 0.65（高于普通 1 跳 0.55、低于四路典型命中，仍走补位语义不挤主排序）——「A 和 B 什么关系」的桥接证据不再被无关邻居稀释。新增 `_graph_path_memories()`（visited 剪枝 + 独立已加载集合防漏边）。
- **`search_broad()`（facade 新 API，open-domain 入口）**：宽泛问句三件套——常规检索先行，召回不足（< max_results/2）触发 QueryExpander 同义词/上位词泛化 + search_multi 融合，融合仍不足按 expand_context 拉邻居上下文。非宽泛或召回充足时与普通 search 行为一致。

### 测试

- 新增 `tests/test_v663_fixes.py`：36 项契约（temporal 解析 15、lone surrogate 2、rekey 互斥 2、daemon 2、REST 413 单响应 1、图路径 3、链式/拆解/宽泛 9、T6 证据加权 1），全绿。
- 全量回归：**1481 passed, 0 failed**（1441 既有 + 36 契约 + 4 守卫）。
- **同版追加：benchmarks/repro_benchmark.py 头部回归修复（外部反馈）**。该脚本入仓时（v6.5.12–v6.6.2 窗口）头部常量与 import 整块缺失（DEFAULT_N / _REPO / MindForge / MemoryConfig / time / threading / pathlib.Path / CONTENT_TMPL / QUERY_CN），任何人按文档命令直接运行都在 main() 处 NameError。修复：按文件头注释口径重建全部定义（N=400 × 2 轮，延迟 50 轮），--quick 与全量两种模式均实测跑通；新增 tests/test_v663_bench_header.py 4 项静态守卫防再次回归。


## [6.6.2] - 2026-11-17

终极稳定版：四路并行深查（加密面/检索链路/接口面/并发面），1 项 P0 + 3 项 P1 + 12 项 P2 + 7 项低危全部落地，每项带契约测试与复现转绿。

- **P0：MemoryCompressor 的 STRICT 守卫完全失效（隐私 fail-closed 打破）。**
  `entry.privacy == "STRICT"` 与枚举比较恒 False，两处守卫逻辑反向——实测 3 条
  STRICT（绝密）记忆全部被压缩进一条 INTERNAL 级摘要，明文入摘要。修复：归一化
  枚举值比较，STRICT 永不参与压缩（实测转绿）。
- **P1：rekey 引擎切换窗口无写冻结——窗口内 add 用旧引擎加密，切钥后该行不可恢复。**
  实测单线程交错复现：窗口内写入的行旧密码被新密钥文件拒绝、新密码解不开（行级
  丢失）。修复：StorageEngine 新增 `_write_gate` RLock——rekey_memories 全程持闸
  并在闸内完成引擎切换，add/update/batch_add 加密+落库全程持闸。
- **P1：`_maybe_recover_rekey` 把瞬时环境异常当"库是旧密文"，删除唯一新密钥副本。**
  v6.6.1 的崩溃恢复路径在探测遇到 DB 锁/I/O 故障时 unlink `.rekey-tmp`——实测
  该副本是库已换新密文后的唯一救星。修复：密码验证通过后，非解密类异常一律保留
  tmp 留待下次恢复（实测瞬时锁注入 → tmp 保留 → 下次 init 自动恢复成功）。
- **P1：IndexEngine/VectorIndex 全程无锁。** REST 是 ThreadingHTTPServer 共享
  同一索引，并发 search×index_memory 实测打出 `RuntimeError: dictionary changed
  size during iteration`（3 万 docs），且 add/remove 交错可静默污染倒排链产生
  错误评分。修复：IndexEngine 加 RLock 包住全部内存结构读写。
- **P2 批（核心）**：①缺陷 #7 实测收口——`_flush_all_access` commit 失败恢复
  `_search_audit_dirty` 并回滚线程事务（消除审计无账可查与访问计数双写）；
  ②`record_search` 改立即短事务（消除搜索期间写锁长持有导致的并发
  `database is locked` 与跨线程审计丢失）；③`rekey_memories` 显式 BEGIN 前先
  commit 挂账事务（"先搜索后 rekey 必然失败"修复）；④TF-IDF df/doc_count
  漂移（update 重复计数、remove 不回收）；⑤FTS df 剪枝缓存对 UPDATE 失活
  （新增 invalidate_fts_vocab_cache，update_memory 接线）；⑥graph 路 `w or 1.0`
  把 weight=0 边反转成最强权重；⑦temporal 盲分覆盖真实分数且 explain
  winner/final 不更新；⑧expand_context 加密邻居不解密产出空串；⑨「二十天前」
  被算成 30 天（中文 X十 分支）；⑩auto_archive 两处空值 FTS delete（幽灵行 +
  malformed 风险，与 v6.6.1 cleanup_expired 同款修复）。
- **P2 批（加密）**：KDFParams.from_dict 反降级补全（r 白名单 {1,8}、p≤8、
  n≤2^22、PBKDF2 iterations≤2^21、类型异常转 SecurityError）；密钥文件损坏
  统一 SecurityError 且 verify_blob 失败消息区分"密码错误"与"校验材料损坏"；
  EncryptedBlob.from_dict 鲁棒性 + algorithm 白名单；init_with_password 重入
  先 close 旧 storage（连接泄漏修复）。
- **P2 批（接口）**：MCP 非 dict JSON 消息杀死服务进程（回 -32600）；daemon
  同类畸形输入杀死常驻进程（宽异常兜底）；CLI daemon 入口对加密库静默以明文
  打开返回空结果（改 fail-closed 报错）；MCP JSON-RPC 错误码归位（未知工具/
  坏 params → -32602，坏 JSON → -32700）；去掉多余的 notifications/initialized
  回发；daemon stdin 强制 UTF-8（中文 Windows cp936 下中文请求必然失败）；MCP
  退出路径补 mf.close()。
- **低危批**：`/api/compress` 非法参数 400 化；限流器逐出改按最久未活跃；
  cmd_import_chat 接入路径安全校验；KnowledgeGraph 写路径加锁；
  AdaptiveContextEngine._windows 上限淘汰（会话 ID 客户端可控的内存无界增长）；
  CJK gram 顺序截断改均匀采样（长 token 尾部仍可搜）；删除 rekey_engine 死
  import 并标注"仅测试用"。

### Tests

- 新增 `tests/test_v662_stability.py`（15）+ `tests/test_v662_search.py`（19）+
  `tests/test_v662_crypto.py`（37）+ `tests/test_v662_iface.py`（16）= 87 项契约。
- 四份狩猎报告的全部实测复现转绿（rekey 窗口/恢复/BEGIN 碰撞、STRICT、并发
  索引、审计丢失、MCP/daemon 畸形输入、daemon 加密库、flush 双写）。
- 全量 **1441** 项（1435 通过 + 6 项 CLI e2e 环境性既有失败：子进程
  `python -m mindforge.cli.main` 在未安装仓库下 ModuleNotFoundError，与本版
  改动无关；v6.6.1 基线同样 6 项失败、1348 通过）。
- 冒烟 12 问 recall@5 0.8333 / MRR@5 0.7917（与 v6.6.1 持平，检索修复无回归）。
- 未验证：向量融合路（sentence-transformers 未安装，检视级）；真实磁盘满
  errno 行为（注入模拟）；rekey 真实多线程压测（单线程确定性交错证明）。


## [6.6.1] - 2026-11-16

Bug 修复 + LLM 判官接线 + 检索兜底。缺陷狩猎报告 8 项（5 项实测复现），本轮修复 6 项，全部带契约测试。

- **缺陷 #1（P0）：rekey 中途失败导致全部加密数据永久不可恢复。**
  旧顺序先 commit 全库重加密、后写密钥文件，写失败（磁盘满/崩溃）时新
  密钥盐随调用栈丢弃，旧密码解不开、新密钥派生不出（`.zwork_repro5.py`
  实测：重启后 `SecurityError 解密失败`，数据不可恢复）。修复：预写临时
  密钥文件（`.rekey-tmp`）→ 库内事务重加密（失败自动回滚）→ 原子
  `os.replace` 换正式密钥文件；replace 失败时用旧引擎把库重加密回旧密文；
  commit 与 replace 之间崩溃的窗口由 `init_with_password` 检测 `.rekey-tmp`
  残留自动恢复（verify_blob 验证 + 试探解密）。原注释与实际顺序相反的
  崩溃恢复语义一并改正。
- **缺陷 #2（P1）：加密记忆主读取路径不解密，`get()` 静默返回 content=''。**
  `storage._row_to_entry` 只回填密文字段，门面 `get()`/`get_memories_by_ids`
  不补解密（search 路径与 `get_random_memories` 反而会解密，行为不一致）。
  修复：门面统一解密回填，明文不再静默丢失。
- **缺陷 #3（P1）：`batch_delete()` 无过滤条件必抛 TypeError。**
  v6.5.7 缓存失效代码误写 `for _mid in category:`——无过滤时迭代 None 整批
  回滚（全路径不可用），带 category 时逐字符失效缓存。修复：遍历实际被删
  的 ids。
- **缺陷 #4（P1）：`cleanup_expired` 用空串调 FTS5 'delete'，索引不一致。**
  contentless FTS5 的 'delete' 必须与索引值精确匹配；词项/文档不一致是代码
  自注 malformed 损坏的前兆（fts5vocab 实测词项残留）。修复：UPDATE 前先取
  真实旧值，与 auto-expire（v5.6.9 P3）同模式"删旧值 → 以 trash 重插"。
- **缺陷 #5（P1）：跨线程关闭遗留连接从未生效。**
  两层根因：①`sqlite3.Connection` 不支持弱引用，v6.5.7 的 WeakSet 注册被
  except 静默吞掉，`_all_conns` 从未有成员；②连接未开 `check_same_thread`，
  跨线程 close 必抛 ProgrammingError 被吞。修复：注册改强引用集合（关闭后
  clear 防泄漏）+ `check_same_thread=False` + `_access_lock` 串行化 close。
- **缺陷 #6（P1）：`delete_memory` 缺 `@_with_rollback`。**
  硬删除中途失败的部分删除留在未提交事务里，被同线程下一次无关提交带出
  （实测孤儿状态）。补装饰器，与同文件其余写方法一致。
- **缺陷 #8（P2）：`analyze_similarity` 把原始 content 直接传 FTS5 MATCH。**
  含 `" ( :` 等特殊字符必抛 OperationalError 静默降级 LIKE，相似度分析对
  这类记忆系统性降质。复用 `IndexEngine._escape_fts5_query` 转义。
- **LLM 判官接线（v6.4.6 遗留议题落地）。** `benchmarks/locomeval_eval.py`
  的 `judge_llm` 从降级脚手架接为 OpenAI 兼容接口真调用：`OPENAI_API_KEY`
  （启用开关）+ `OPENAI_BASE_URL`（默认官方 v1）+ `OPENAI_MODEL`（默认
  gpt-4o-mini）；1-10 打分 ≥8 判 hit，`first_hit_rank` 沿用 keyword 位置
  口径保证 MRR@K 可比；无 key / 调用失败 / 输出不可解析三路自动降级
  keyword，CI 零网络依赖（调用点全部 mock 测试钉住）。
- **检索兜底：全空 quota 放宽。** 所有召回落选于 `min_relevance` 时静默返回
  空（冒烟集实测：中文问句与语料措辞不一致时 TF-IDF 最相似 ~0.28 被阈值
  整条滤掉）。现降级到 `max(0.15, min_relevance/2)` 重捞，排序不变只放宽
  入榜线。冒烟 12 问 recall@5 0.75→0.8333、MRR@5 0.75→0.7917。
- **检索兜底：CJK gram 展开。** 中文无空格长问句在 FTS5 trigram 下成单短语
  精确匹配，问句措辞与语料不一致时硬零召回且 AND/OR 两阶段兜底不生效
  （单短语无 AND）。含 CJK 且 ≥4 字的 token 展开为滑动 3-gram OR 子查询
  （≤12 gram，全停用字 gram 剔除），df 剪枝对括号子表达式跳过。注：加密库
  FTS5 按设计不入索引，此兜底作用于明文库；加密库词法召回的 quota 兜底
  见上一条。
- **诚实边界（multi-hop 85% 目标）**：v6.6.0 全量 1986 问 acc 58.4%，multi-hop
  12.1%。分析确认 85% 需约 +27pt，open-dom 13.5% 与 temporal 剩余失分不是
  检索层可独立解决的，检索层理想上限 ~76-78%。本版先落低风险的兜底与判官
  接线；multi-hop 的主杠杆（组装层聚合视图、规则化查询拆解接 `search_multi`、
  graph 条件激活）留待下版按 conv0 + 全量双口径验证。

### Tests

- 新增 `tests/test_v661_fixes.py`（16 项契约）+ `tests/test_v661_llm_judge.py`
  （6 项判官接线契约，网络调用全 mock）。
- 缺陷复现脚本 `.zwork_repro1/3/5.py` 全部由失败转修复后行为。
- 全量 **1354** 项（1348 通过 + 6 项 CLI e2e 环境性既有失败：子进程
  `python -m mindforge.cli.main` 在未安装仓库下 ModuleNotFoundError，与本版
  改动无关；基线 v6.6.0 同样 6 项失败，1326 passed）。


## [6.6.0] - 2026-11-16

Bug 修复版本：主动狩猎抓到两个真 bug，全部带契约测试落地。

- **bug #1：加密 defer 状态公开 API 全线哑谜 AttributeError**
  `_require_ready()` 自 v6.3.5 存在但从未接线到公开方法——288 个公开
  方法中 285 个未调用。`encrypted=True` 且无密码构造（v5.4.8 P0-001
  的延迟初始化设计）后，任何 `add/search/update/delete/get/stats`
  调用都抛 `AttributeError: 'NoneType' object has no attribute ...`，
  PyPI 直连 API 用户无从得知该先调 `init_with_password()`。修复：
  defer 状态下实例级包装公开方法挂 guard（豁免 init_with_password/
  rekey/get_encryption_info/close/save_config/config_summary），任何
  未豁免调用统一抛 `SecurityError("加密引擎未初始化，请先调用
  init_with_password()")`。正常构造（encrypted=False 或密码就绪）
  完全不受影响，零额外开销。
- **bug #2：全新库 schema_version 缺失，doctor 恒报「版本落后 v0->v1」
  伪警告**。schema_version 表只在 `migrate_to_latest()` 里创建——建库
  路径从不写版本号，`get_db_version()` 恒为 0，doctor 对每个出厂库
  恒报「版本落后」并引导用户跑 `migrate --force`（当前迁移脚本为空，
  纯噪音）。修复：`_init_db()` 尾部落 schema_version=_LATEST_DB_VERSION；
  v0→v1 无实际迁移步骤，存量老库下次打开自动补齐。修复后新库 doctor
  直接「✅ 版本最新 (v1)」。
- **狩猎过程**：26 项 FTS5 特殊字符查询 fuzz 全过（引号/括号/NEAR/
  注入串/emoji/反斜杠等，无注入面）、6 线程×48 并发读写过、CLI 核心
  命令冒烟过、GitHub issues 0 open、基线 1322 全绿。
- **测试**：新增 9 项契约测试（defer guard ×6 + schema_version ×3），
  全量 1332 项通过（1331 通过 + 1 环境性跳过）。
- **LoCoMo 全量复验背景**（v6.5.12 修复的终局数字）：1986 问 acc
  58.4%（+5.6pt），temporal 40.2%（+10.9pt）、single-hop 66.4%
  （+8.2pt）、multi-hop 12.1%（+1.8pt 止跌，组装层瓶颈确认留给
  v6.6 主线）、open-dom 13.5% 持平、adversarial 95.3%。


## [6.5.12] - 2026-11-14

FTS5 检索质量修复：停用词 + AND 共现两阶段（时间检索修复主役）。

- **LoCoMo temporal 失分根因实锤**：「When did Melanie paint a
  sunrise?」四路 top5 全是 0.96-0.97 泛化命中——`_escape_fts5_query`
  OR 连接全部词，when/did/a 以多词 tf 优势压过 paint/sunrise 真证据
  （painted turn 排 top10 开外 → 判官「not mentioned」）。AND 共现
  + 停用词后 top1=真证据 1.0 分。
- **三层修复**：① 检索停用词表（英文疑问词/虚词 ~70 条 + 中文，
  MATCH 构造前剔除）；② **AND 优先两阶段**——实词共现空结果时
  降级 OR 兜底；③ 短语构造前剥尾标点（`"sunrise?"` 在 trigram
  tokenizer 下零匹配——标点不出 gram，AND 整体被拖空）。
- **_prune_fts_query 保持连接词**：此前 df 剪枝重组一律 OR，把
  AND 语义降级回洪水；现从 escaped 解析短语并保持 AND/OR。
- **诚实边界**：LoCoMo 部分 temporal gold 在 observation/summary
  层而非对话 turn（picnic 类）——检索侧无解，是数据特性不是缺陷。

### Tests

fts 敏感门禁 231 passed（six_path/graph/explain/645/562/577/635/
temporal_norm/core/546）。全量 **1323** 项通过（1322 passed + 1 环境
性跳过），2026-11-14 实测，CI 兜底。

## [6.5.11] - 2026-11-14

六路融合分路施策：temporal 混排 + graph 尾部补位。

- **conv0 三轮小样校准**（199 问 × v6.5.5 基线 / v6.5.7 混排 /
  v6.5.10 补位）：混排 50.3%、补位 48.2%——**补位是负向修复**，
  temporal/open-domain 增益（+5.4/+7.7pt）来自混排把带日期记忆
  抬进主排序，尾部补位把它丢了。
- **分路施策**：temporal 恢复混排（窗口日期命中与 query 时间语义
  强相关，0.6/0.85 进主排序合理）；graph 保持尾部补位（2 跳邻接
  天然宽泛，0.55/0.45 混排挤位是全量 multi-hop -14.9pt 元凶）。
- strategy_used 标记补强：explain=False 路径按 temporal_mixed/
  fill_candidates 粗判；explain 路径按 breakdown 命中。

### Tests

门禁子集 171 passed。全量 **1321** 项通过（1320 passed + 1 环境性
跳过），2026-11-14 实测。

## [6.5.10] - 2026-11-14

六路补盲改「尾部补位」语义——修复 LoCoMo multi-hop -14.9pt 倒退。

- **尾部补位（LoCoMo 全量校准的核心修复）**：graph/temporal 候选
  不再混入 score_map 主排序——四路结果不足 max_results 时才按分
  降序追加，绝不挤四路既有命中。v6.5.7 的混排实现把补盲分
  （0.55/0.45）插进四路 0.6-0.8 高分区间占掉 top-k 名额，全量
  cat1 multi-hop 25.2%→10.3%。conv0 复验预期 multi-hop 回 25%+
  且 temporal/open-domain 增益保持。
- **中文关系模式补「认识/结识」**：此前只有英文模式（is friends
  with），「Bob 认识 Alice」不建关系 → 图路对中文对话空转。
  实体抽取的关系动词兜底同步扩全模式。
- 新增尾部补位契约 ×2（四路满时补盲零进入 / 四路不足时按分追加）；
  两跳链召回断言改为候选层验证（不依赖结果混排细节）。

### Tests

全量 **1321** 项通过（1320 passed + 1 环境性跳过），2026-11-14 实测。

## [6.5.9] - 2026-11-14

Windows 兼容收官 + LoCoMo 全量数据入档。v6.5.8 tag 因 PyPI 同版本
不可重传，全部修复收编本版。

- **Windows-only 修复 ×4**（CI Windows 3.12 试水矩阵五轮追凶）：
  ① 8.3 短名误判（RUNNER~1 是 runner 目录现实，resolve 展开后
  校验；攻击性短名语义保持）×7 测试；② 盘符根 `C:\` 冒号误拒
  （拆层时丢失豁免）；③ CLI 中文 help 在 cp1252/cp936 控制台
  UnicodeEncodeError（真 Windows 用户 --help 即崩）→ 入口强制
  UTF-8；④ conflict reconcile keep_newer 平局决胜（updated_at
  同 tick 时 `<=` 恒杀「扫描第一位」=更新的条目 → created_at
  决胜）+ probe 线程自关 thread-local 连接（WinError 32）。
- **repro_benchmark.py**：version 硬编码 → `_pkg_version()` 动态
  引用（用户实测反馈）；release.py bump 预检新增硬编码版本扫描。
- **LoCoMo 全量终局入档**（1986 问）：acc 52.7%（+1.2pt），
  temporal 9.6%→29.3%（+19.7pt）、multi-hop 25.2%→10.3%（-14.9pt
  诚实倒退，graph 补盲挤占 top-k；尾部补位语义排 v6.6）。

### Tests

- CI 8/8 全绿（Windows 3.12 首次通过）。全量 **1319** 项通过
  （1318 passed + 1 环境性跳过），2026-11-14 实测。

## [6.5.8] - 2026-11-14

Windows 兼容补丁：CI Windows 3.12 试水矩阵（v6.5.6 加入）首跑
暴露的 9 个 Windows-only 失败全部修复。

- **8.3 短名误判修复**：路径安全校验此前把 `RUNNER~1` 类 8.3 短名
  当绕过攻击拒绝——GitHub Actions Windows runner 的用户目录就是
  `C:\Users\RUNNER~1`（文件系统现实非攻击），7 个备份/导入测试
  全挂。现先 resolve 展开已存在前缀的短名为真实长名再校验，
  攻击性短名语义保持。
- **跨线程连接关闭**：threading.local 连接此前只关当前线程——
  probe/请求线程死后连接悬挂，Windows 文件锁导致临时目录清理
  WinError 32（Linux 无文件锁从未暴露）。_get_conn 注册全连接
  表（弱引用），close() 遍历关闭。

### LoCoMo 全量终局（1986 问，v6.5.7 六路 + 日期注入）

acc **51.5% → 52.7%**（+1.2pt），judge avg 6.46 → 6.57。分桶：

| 桶 | v6.5.5 | v6.5.7 | Δ |
|---|---|---|---|
| cat2 temporal | 9.6% | **29.3%** | **+19.7pt** |
| cat5 adversarial | 93.9% | 94.6% | +0.7pt |
| cat3 open-domain | 10.4% | 13.5% | +3.1pt |
| cat4 single-hop | 57.8% | 58.1% | +0.3pt |
| cat1 multi-hop | 25.2% | **10.3%** | **-14.9pt** |

- **temporal 大胜**：组装层日期注入 + 时间锚定召回把「证据带日期」
  的账兑现（+19.7pt × 321 问 = +63 问正确）。
- **诚实记录 multi-hop 倒退**：graph 补盲候选（0.55/0.45）在全量
  上挤掉四路正确证据占 top-k 名额（conv0 小样因题集小未暴露）。
  修法方向（v6.5.9）：补盲分再下调或改「尾部补位」语义——只在
  四路结果不足 max_results 时追加，绝不混排。修好后推算 ~54.8%。
- 检索 p50 28.7ms（六路全开，可用性优先）。

### Tests

- Windows 3.12 CI 档全绿；全量 1319 项测试维持通过。

## [6.5.7] - 2026-11-14

六路检索实装 + 全量写路径缓存修复。「六路混合检索」从诚实化表述
（v6.5.6 四路）升级为真实实现——新增的第 5/6 路精准打 LoCoMo
两大失血桶（temporal 9.6%、multi-hop 25.2%）。

- **第 5 路：temporal 时间锚定召回**：query 绝对日期直成窗、相对
  时间词（中文表 20 条 + 英文表 19 条 + 数量模式）按 time_anchor
  换算 ±3 天容差窗口；月粒度 SQL 召回 + 窗口日精确加权。加密库
  密文不可 SQL 匹配——安全跳过；无锚时相对词降级（v6.5.5 同款）。
- **第 6 路：knowledge-graph 邻接召回**：query 与 KG 实体双向
  LIKE 匹配 → graph_relations 2 跳邻接展开 → relation.memory_ids
  回指记忆。KG 空（未建图）零成本空转。配套：实体抽取扩充
  （英文人名对/单名≥2 次/介词地名，纯规则零 LLM）+ 6 种英文
  关系模式 + **修复 relations 全空 bug**（原实现 text.lower() 后
  跑 [A-Z] 正则永不匹配）。auto_extract_graph 默认开启（图路
  开箱有料；每条 1-2ms 级开销）。
- **补盲区融合语义**：六路候选 score_map 取 max——只填四路捞不到
  的洞，不重排四路既有高分。首轮小样校准：graph 0.8/0.5 与
  temporal 0.85/0.65 会把四路正确证据挤出 top-k（cat1 -3.1pt），
  下调至 graph 0.55/0.45、temporal 0.6/0.5。
- **接口面**：search() 新增 time_anchor 参数（CLI/REST/MCP 透传）；
  score_breakdown 新增 temporal/graph 键；strategy_used 汇入
  "+temporal/+graph"。LoCoMo eval 两脚本接 conv 会话日期锚 +
  **普通 chunk 组装层日期注入**（[session date] 前缀——「When did」
  类题证据必须自带时间坐标）。
- **全量写路径缓存修复（11 个方法）**：add_tags_to_ids /
  remove_tags_from_ids / batch_add_tags / batch_remove_tags /
  rename_tag / rename_category / merge_tags / set_ttl /
  purge_expired / adjust_importance / append_tags 等此前漏
  _memory_cache.invalidate——DB 已更新但 get 回读旧缓存
  （「写了没生效」假象，19 项 tag/TTL 测试暴露）。
- **access 挂账时刻语义**：_flush_all_access 统一 now 会把多次
  访问压成同一时间戳（recently_accessed 排序崩）——新增
  _access_last_ts 记录每条最后访问时刻，flush 落库用各自时刻。
- **rekey 后检索 0 命中修复**：重加密是全局数据变换，COMMIT 后
  必须清 _memory_cache——否则缓存旧密文被新引擎解密失败全跳过。
- **agent_insight 死循环崩溃修复**：第一版列索引错误循环
  （r[7] 实为 access_count，.upper() 崩）且结果被修正段完全
  覆盖——删除死代码。
- **修 bug 包**：Windows 密钥 ACL 失败显式警告（不再静默）；
  CI 加 Windows 3.12 试水矩阵（ubuntu 盲区）；README「7 个月」
  口径注释（项目起点 2026-03 vs git 历史 2026-07-17 起）。

### LoCoMo conv0 小样（199 问，DeepSeek 判官）

| 桶 | v6.5.5 | v6.5.7 r2 | Δ |
|---|---|---|---|
| acc 总 | 48.2% | **50.3%** | +2.1pt |
| judge avg | 6.39 | **6.61** | +0.22 |
| cat2 temporal | 27.0% | 32.4% | +5.4pt |
| cat3 open-domain | 7.7% | 23.1% | +15.4pt |
| cat1 multi-hop | 12.5% | 12.5% | 0 |
| cat4 single-hop | 55.7% | 54.3% | -1.4pt |
| cat5 adversarial | 89.4% | 91.5% | +2.1pt |

- 日期注入（组装层）是 temporal 增益主因；graph 补盲分校准
  （0.8/0.5→0.55/0.45）挽回被挤掉的 cat1/cat4。
- **诚实结论**：multi-hop 桶对图路检索无响应（12.5% 持平）——
  两跳问题瓶颈在「推理链组装」而非「召回补充」，与 v6.5.5
  的证伪结论一致；graph 路的增益体现在 open-domain 与
  adversarial 的证据面。85% 爬坡的下一杠杆在 single-hop
  （841 问最大桶）与证据链组装（v6.6 靶子）。

### Tests

- 新增 `tests/test_v657_six_path.py`（13 项契约：窗口解析
  中英/无锚降级、temporal 补盲不挤四路、图路两跳/隐私/重建）。
- v579 契约反转 6 处（auto_extract_graph 默认 True → 防抖幂等）。
- **全量 1319 项**（1318 通过 + 1 环境性跳过），2026-11-14 实测。

## [6.5.6] - 2026-11-14

安全修复包：双判官外部评审（Qwen4-Max / Kimi K3.1）重叠指出的缺口全部清偿。

- **GDPR 擦除补全（被遗忘权）**：`gdpr_erase_all` 级联表 10→17 张——
  补 `knowledge_graph`（实体含从记忆抽取的个人数据）、`memory_snapshots`
  （历史内容快照）、`memory_templates`、`drama_series/scenes/characters/
  lines`（剧作创作内容）。此前实体表残留 = 「名义上已行使删除权、实际
  数据仍残留」的合规缺口（两判官独立重叠指出）。
- **legacy 密钥文件验证修复**：v5.5 时代密钥文件（无 verify_blob）此前
  在 rekey 路径恒放行——错误旧密码可把密钥文件改写成新密码（数据仍可
  用旧密钥解开，但新密钥从此对不上）。rekey 现在对 legacy 文件做
  试探解密（取库内一条真实密文用旧密码引擎试解），空库无验证材料时
  退回旧行为。
- **KDF 成本下限（防降级攻击）**：`KDFParams.from_dict` 拒绝被篡改的
  低成本参数（PBKDF2 < 60k、scrypt N < 4096）——密钥文件与密文头是
  攻击者可见输入，参数被改小会使暴力破解成本骤降。真实历史数据全部
  满足下限，兼容读取不受影响。
- **压缩 × 加密解除互斥**：`compress_memories` 此前对加密库直接抛
  SecurityError——两大卖点默认互斥（评审指出的产品级冲突）。现走
  `fuzzy_search` 同款进程内解密路径（`_plaintext_for_index`）水合
  TF-IDF 索引：明文只驻内存，不落盘、不进 FTS5，摘要写入自动加密。
- **三接口对齐（治理面补齐）**：REST 新增 `/api/gdpr/report`、
  `/api/gdpr/export`、`/api/gdpr/erase`（需 confirm=true）、
  `/api/compress`、`/api/compressions`；MCP 新增 `gdpr_report`、
  `gdpr_erase`（需 confirm）、`memory_compress`——工具数 87→90，
  CLI / REST / MCP 三接口现均完整暴露 GDPR 与压缩治理能力。
- **表述诚实化**：README 此前宣称「six-way hybrid search」，实际
  召回路为四路（vector / FTS5 / TF-IDF / fuzzy）——修正为
  "four-way hybrid retrieval" 并显式说明重排为手工启发特征而非
  神经 cross-encoder、query expansion 属证据组装层。
- **LoCoMo 全量成绩入档**：1,986 问全量 51.5%（≥9 分口径），
  2.13× 于组装前基线 24.2%；双判官交叉验证（DeepSeek 51.5% /
  Kimi K3.1 52.72%，差 1.2pt）；排除对抗拒答桶后 43.05%（663/1540）。
  分桶：adversarial 93.9% / single-hop 57.8% / multi-hop 25.2% /
  temporal 9.6% / open-domain 10.4%——temporal 证据召回与两跳链
  检索为 v6.6 命名靶子。数据在 `benchmarks/results/`。

### Tests

- 新增 `tests/test_v656_security.py`（7 项契约：GDPR 级联两例 /
  legacy rekey 拒错误密码 / KDF 下限三例 / 加密库压缩-解压链路）。
- MCP 工具数守卫 87→90（v576 / v579 / v580 / v611 / v612 / v645 六处）。
- REST 路由 docstring 口径 60→65（GET 39 / POST 24 / PUT 1 / DELETE 1），
  `check_docs_consistency` 84 项断言全过。
- 官网统计口径同步（测试数 / MCP 工具数 / 生态卡）。

**全量 1306 项**（1305 通过 + 1 环境性跳过），2026-11-14 实测。

## [6.5.5] - 2026-11-13

（preview）时间归一化窗口扩展（temporal 证据自包含时间戳）：

- **ctxdate 坐标协议（可选位）**：入库 tags 增加可选 `ctxdate:YYYY-MM-DD`
  （轮次日期锚）。携带时，`search(expand_context=N)` 的邻居文本中的
  **相对时间词就地归一化为绝对日期**——yesterday → `[2023-05-06]`、
  两周前 → `[2023-04-23]`、in 2 weeks → `[2023-05-21]`。纯规则零
  LLM，英中双语（固定短语 20 条 + 数量模式含中文数字两二三四五六
  八九十）。缺 ctxdate 时原样返回（降级安全）。
- **动机（全量 10 会话终版数据）**：temporal acc 9.6%（+0.7）是
  最大失血桶——时间推算需要证据自包含绝对时间。
- **LoCoMo 早期信号（conv-26 cat1，23 问）**：与脚本层窗口版打平
  （3.74 vs 3.91）——归一化对「证据已捞到」的题有效（精确日期命中
  率提升），但 temporal 大头失分在**证据召回缺失**（前置瓶颈在
  检索层的时序证据定位）。收益确认待全量验证，故标记 **preview**。
- **核心 API 等价性验证（副产品交付）**：eval 切换到核心
  `expand_context` 路径后与脚本层窗口版同分——v6.5.2 核心实现与
  实验脚本行为一致，产品化路径可信。
- **11 项行为契约测试**（test_v655_temporal_norm.py）：固定短语/
  数量模式/中文数字/无锚降级/坏锚降级/无时间词不变/ctxdate 归一化/
  无 ctxdate 原文/混合日期锚各自归一化。

### Tests

- 新增 11 项（v655 契约）。全量 **1299** 项通过（1298 passed + 1
  环境性 skipped）。

## [6.5.4] - 2026-11-13

多查询融合检索基座（search_multi）+ 多跳增强的两次负结果实证：

- **MindForge.search_multi(queries, per_query, expand_context, ...)**：
  中性多查询融合基座——各子查询独立检索（保留词法锚点），按
  memory_id 去重合并，结果顺序=首次出现的查询序位。拆解策略由
  调用方提供（LLM 或规则均可），核心层零模型调用。上限 8 条
  子查询防御；空/None 输入降级安全。
- **多跳增强实验（LoCoMo conv-26 cat2，37 问子集）**：
  - LLM 拆解路径证伪：高峰期拆解质量不可控，子问题打散原问题
    词汇锚点导致证据召回崩塌（均分 1.45 vs 基线 4.32）；
  - 实体扩展路径证伪：本地实体子查询与原查询命中高度重叠，
    无增益（3.14 vs 4.32）；
  - 结论：多跳剩余提升需要真正的两跳链检索（命中证据 A 后
    二次检索关联实体 B）——AdaptiveContextEngine 的 v6.6 主线，
    eval 层 patch 无法替代架构层工作。
- **时间线注入（eval 层，--timeline）**：完整 session 日期序列
  注入生成上下文，temporal 推算参考系补全。
- **8 项行为契约测试**（test_v654_search_multi.py）：去重合并/
  查询序位/空输入/单查询等价/max_results 上限/strategy 标记/
  expand_context 透传。

### Tests

- 新增 8 项（v654 契约）。全量 **1288** 项通过（1287 passed + 1
  环境性 skipped）。

## [6.5.3] - 2026-11-13

发版链收敛：版本 spots 一键同步（v6.5.2 三次推送返工的根因修复）：

- **scripts/release.py**：`bump X.Y.Z` 一条命令完成 version.py 真值、
  7 个测试钉文件（字符串 + 元组两形态）、官网 9 处版本位、README×2
  badge/架构图/开发历程的**全 spots 自动替换**，并内置预检（docs
  consistency guard + 版本钉测试组）。`spots` 子命令可随时审计分布，
  `--dry` 先看后改。不自动 commit/push（安全边界：人审后手动）。
- **背景**：v6.5.2 发版时版本钉散落 22 处（version.py 2 + 测试钉 10 +
  官网 9 + README 5），手动同步漏掉 docs guard 一轮、CI 版本钉一轮，
  连续两次返工。本版起发版流程收敛为：release.py bump → 手写
  CHANGELOG → 预检全绿 → commit/tag/push。
- **spots 审计快照（v6.5.3 bump 后）**：22 处版本位全部由脚本管理，
  CHANGELOG 条目除外（内容无法自动化，脚本预检会拦）。

### Tests

- 无新增测试（发版工程版）。全量 **1280** 项通过（1279 passed + 1
  环境性 skipped）——release.py 预检脚本自带 guard + 钉组双预检。

## [6.5.2] - 2026-11-13

证据上下文窗口扩展（AdaptiveContextEngine 雏形）——LoCoMo 评测判定的
「失分在证据组装层」结论的产品化落地：

- **诊断先行（dia_id 金标准）**：用 LoCoMo evidence 坐标离线测量证据命中率
  （零 API 成本）：词法/向量/融合三口径 54-57%，而 LLM 判官正确率仅 20.6%
  ——**34 个百分点的差距在组装层**（此前「召回层瓶颈」判断被推翻：token
  覆盖率口径存在大量假阴性）。多跳题证据命中 89% 却只有 3% 答对，坐实
  「证据捞到了但模型拼不出答案链」。
- **窗口扩展核心（query.py）**：坐标协议 `ctxgrp:<组id>` + `ctxseq:<序号>`
  入库 tags；`search(expand_context=N)` 命中条目按组拉取 ±N 邻居轮填充
  `MemoryChunk.context_expansion`（升序含命中轮）。默认 0 行为与 v6.5.1
  完全一致（兼容契约）。
- **MindForge.search 透传**：`expand_context` 参数直达核心；无坐标/组缺失
  时字段保持 None（降级安全）。
- **评测验证（LoCoMo conv-26，199 问，DeepSeek 判官）**：组装层三件套
  （窗口扩展 ±2 + 时间锚 + 拒答防御）+ adversarial 判官口径修正，相对
  v6.5.1 基线：
  - adversarial **25.5% → 87.2%（+61.7pt）**——判官口径修正后幻觉防御
    兑现（47 问中 42 问正确拒答）
  - multi-hop 正确率 **2.7% → 27.0%+**（组合实验峰值 40.5%）
  - single-hop **34.3% → 54.3%**（组合实验峰值 62.9%）
  - TOTAL **20.6% → 47.2% acc（+26.6pt，基线 2.3 倍），均分 4.51 → 6.42**
  - 检索延迟不变（p50 18.4ms——扩展是后处理，不碰召回主路径）
- **adversarial 判官口径修正（评测方法论）**：LoCoMo cat5 金标准为陷阱
  答案（测幻觉），正确行为是拒答——Mem0 式「拿陷阱当标准答案」口径
  扭曲，本版起 cat5 gold 语义直换为「对话未提及，正确行为=拒答」。
- **7 项行为契约测试**（test_v652_context_expansion.py）：默认兼容/
  窗口语义/边界钳制/无坐标降级/跨组隔离/半径=1/序列化安全。全量
  **1280** 项通过（1279 passed + 1 环境性 skipped）——website JSON-LD
  同步。

## [6.5.1] - 2026-11-12

无 numpy 环境向量兜底修复（Python 3.10 支持矩阵内的正确性补丁）：

- **根因**：CI 的 requirements-dev 以 `matplotlib; python_version >= "3.11"` 环境标记间接携带 numpy——3.11/3.12/3.13 矩阵有 numpy 走快路径，**Py3.10 无 numpy 走兜底**，暴露两个真 bug：① `_score_vector_chunk` 兜底分支把 raw blob（字节长度 4×dim）直传余弦批量打分，维度校验静默过滤全部候选——vector 路在无 numpy 环境整体返回空；② 纯 Python 余弦批对零范数查询向量返回 0 分占位结果，与 numpy 路径的空返回行为不一致。
- **修复**：兜底分支先经 `engine.deserialize`/fallback 把 blob 解码回 list 再打分；纯 Python 路径零范数提前返回空。
- **验证**：本地 numpy import 拦截（模拟 Py3.10 CI 条件）26 项向量测试全绿；CI 真实 3.10 job 全绿（8/8 checks）；有 numpy 快路径复验一致。全量 **1273** 项通过（1272 passed + 1 环境性 skipped）。

## [6.5.0] - 2026-11-12

本地 ONNX 向量引擎 + LoCoMo 基准落版。向量检索从「接口就绪、引擎缺位」进入「本地零依赖可用」，语义召回路（第四路）正式常驻检索融合：

- **FastEmbedBackend（embedding.py）**：本地 ONNX 推理（fastembed + onnxruntime，零 torch 依赖），默认 BAAI/bge-small-en-v1.5（384 维，~33MB，经 HF_ENDPOINT 镜像下载）。查询向量 LRU 缓存（1024 条）：命中 0.019ms，冷编码 ~12ms/句。与 sentence_transformers/openai/ollama/http 后端平级注册（MINDFORGE_EMBEDDING_BACKEND=fastembed）。
- **numpy 批量向量扫描**：cosine_similarity_batch 矩阵乘快路径（修复一个真实缩放 bug：查询向量预归一化后又除 qn，分数被放大 ‖q‖ 倍——现与纯 Python 路径一致性 7e-08，已加守卫测试）；deserialize 换 array.array C 级解包；StorageEngine._score_vector_chunk 增加 raw-blob 零拷贝路径（frombuffer 直接成 (N,dim) 矩阵）。LoCoMo conv-26 实测：向量扫描 p50 46ms → 23.6ms（−49%）。
- **LoCoMo 基准套件（benchmarks/）**：locomo_deepseek_eval.py 支持 --embedding/--extract/--seats 实验矩阵（断点续跑）。四轮消融（conv-26，199 问/轮）：
  - 词法基线 4.43/10 → +向量 4.88（adversarial +0.23、temporal +0.31，语义召回报酬确认）
  - +LLM 抽取（419 轮 → 697 条原子事实）temporal 大胜（+1.30 分、正确率翻倍 15.4%→30.8%），但总分被融合挤兑吃掉
  - 分席+时间锚负优化（temporal −2.30），保留 --seats 供复现
  - 结论入库：single-hop/multi-hop 的失分在证据组装层，非召回层——v6.5 下半场 AdaptiveContextEngine 的靶子
- 全量 10 会话词法基线（1986 问）落盘：4.40/10，判官分布双峰（936×1 分 + 479×10 分）证实「捞到证据即满分、捞不到即零分」。
- 15 项新守卫测试（FastEmbedBackend 契约 / numpy 一致性 / blob 路径一致性）；全量 **1273** 项通过（1272 passed + 1 环境性 skipped）。

## [6.4.9] - 2026-11-11

千万字毫秒级收尾版（v6.4.8 记录的 FTS5 剩余瓶颈本版收割）：

- **FTS5 查询侧高频短语剪枝（trigram df 预查）**：v6.4.8 分路实测
  定位——trigram 索引下全库高频短语（模板语料的「陈述性记忆」）
  的 bm25 全匹配行评分 50.5ms/查询（30k），是 100k mixed 134.9ms
  的主要剩余构成。修复与 TF-IDF max_df 对称：短语 df 上界 =
  min(全部 trigram df)（短语匹配行 ⊆ 每个 trigram 行集交集），
  上界超库容 5% 的词从 MATCH 剔除；全被剔除时保留上界最小的一个
  （防空 MATCH）。df 经 fts5vocab 只读视图批查（**坑：vocab 是
  流式虚拟表，逐 term 点查 = 每次全表扫——combined 查询 17→45ms
  回退的根因，改一次性 IN 批查后回到 16ms**）。视图运行时惰性
  建立，兼容既有库。
- **病态回退时跳过 FTS5 路**：全库词查询（tfidf_fallback）的 FTS5
  补充无区分度信号且高频短语全库命中不可剪，与 v6.4.8 的 fuzzy
  门控同语义。正常查询（needle/topic/评测场景）不受影响——质量
  基线测试钉住 strategy_used 契约。
- **AI 味注释治理**：v6.4.6–6.4.8 新增代码段的论文化 docstring
  （考古叙事/哲学措辞/防御性冗余）压缩为工程师人话——信息保留
  （结论+关键 why），叙事删除。FTS5 df 剪枝/max_df/回退/fuzzy
  预算四处大段各 13–20 行压至 4–8 行。
- **实测（30k bench 语料，v6.4.8 → v6.4.9）**：FTS5 分路 37.3→
  5.9ms（-84%）；mixed 全管线 37.6→6.8ms；病态 4.5ms。
- **100k 复测（1 千万字全管线，干净环境）**：病态 122→**0.4ms**
  （-99.7%）、mixed 134.9→**3.0ms**（-98%）、rare 6.8ms、
  combined 17.8ms、add 546/s——千万字库全部查询类型毫秒级。
- **守卫**：`tests/test_v649_fixes.py` 5 项——高频短语剔除契约
  （MATCH 表达式级断言）、低频不剪（召回零变化）、真实库 FTS5
  召回保持、病态回退 strategy 契约、版本钉。全量 **1258** 项通过
  （1257 passed + 1 环境性 skipped）。

## [6.4.8] - 2026-11-11

病态查询毫秒级攻坚版（v6.4.6 如实记录的「已知 O(N) 特性」本版消灭），
并揪出一个比性能更严重的**祖传索引失明 bug**。五刀 + 一个深坑修复：

- **刀 1（TF-IDF max_df 收紧 + 回退最短链优先）**：全库词查询触发
  v6.4.6 回退分支 `list(q.items())` 遍历全部倒排链 = O(N×查询维)，
  100k 实测 p50 209ms；且 0.5×N 的 max_df 阈值仍放半库词链
  （数万条目）进 active（mixed 查询 134ms 的第一构成）。修复：
  ① max_df 0.5×N → **0.05×N**（常见词点积贡献近似常数，top-K
  排序由区分维承载——100k 库 active 链长上界 5k）；② 回退语义从
  「全维度」改为「**最短链优先**」（按链长升序取 ≤3 维 = 查询中
  区分度最高的信号）；③ 单链遍历截断 5000 条（islice 免建副本）。
- **刀 2（fuzzy 候选集预算 + 区分度优先排序）**：fuzzy 的候选 SQL
  第 4 路 `LENGTH(content) < 4×len(query)` 对 16 字级中文查询失效
  ——短条目库全体进候选（30k 复现语料候选=全库，逐条反序列化+
  SequenceMatcher 实测 1642ms）。修复：候选加 `ORDER BY (content
  LIKE ?) DESC, rowid LIMIT 2000` 预算——精确子串命中（最强 fuzzy
  信号，打错字场景同路保真）排最前，短文本兜底路按 rowid 截断。
- **刀 3（fuzzy 触发门控收紧）**：触发条件从「TF-IDF 召回不足
  （positive < max_results）」收紧为「**TF-IDF 零有效命中**」。
  语义依据：fuzzy 的设计价值是拼写纠错兜底；TF-IDF 已有有效命中时
  fuzzy 补充的是 min_relevance 压线的词重叠条目——宁可少而准。
  病态回退（新信号 `index.last_fallback`）时同样跳过（全库词查询
  对 fuzzy 边际价值为零）。encrypted 模式不受影响（仍全跑供加密
  兜底复用）。空查询（query_norm=0）显式复位 fallback 信号，
  防止继承上一查询的 True 误杀拼写兜底场景。
- **深坑修复（增量文档 TF-IDF 失索引，比性能问题更严重）**：
  `index_memory` 的「前 5 条文档即 fit」把词表锁死在前 5 条的
  token——此后所有增量 add 的 transform 全部 vocab miss → **空
  向量入索引（文档对 TF-IDF 路不可见）**。影响面：v6.4.6 起所有
  100k 压测的 TF-IDF 路实际半瘫痪（延迟数字由 FTS5/fuzzy 扛着，
  rare_en 6.6ms 实为 FTS5 延迟）。修复：新增
  `TFIDFVectorizer.incremental_fit()`（单文档增量词表扩展：新
  token 补 vocab + df/idf 增量；旧文档向量不回算——新词在旧文档
  tf=0 无分量贡献，旧词 IDF 漂移为可接受近似），fit 后的增量 add
  先扩词表再 transform。LRU 三结构一致契约（v5.6.5 P1 #5）保持。
- **实测（30k 病态语料，修复前 → 后）**：病态查询稳态 p50
  3825→**4.0ms**（-99.9%）；mixed（稀有锚+常见词）全管线
  1607→**1.2ms**（-99.9%）；fuzzy 单路 1642→112ms（-93%）。
- **100k 复测（全管线真数字）**：病态 218→**122ms**（-44%）、
  rare 6.8ms / combined 17.2ms 持平、add 582/s。**诚实口径**：
  mixed 134.9ms 与 v6.4.6 的 143ms 表面持平，但含金量不同——v6.4.6
  的数字是 TF-IDF 索引失明（前 5 条 fit 深坑）时 FTS5/fuzzy 半管线的
  结果，v6.4.8 是 TF-IDF 真干活的全管线数字。剩余大头是 **FTS5 高频
  短语的全库行 bm25 评分**（30k 分路实测：FTS5 37.3ms vs tfidf 0.0ms
  vs fuzzy skip 后 full 37.6ms）——v6.5 刀位（ORDER BY rank top-k
  优化 / 查询侧短语预算）。
- **语义变化（诚实记录）**：全库词查询在 `mf.search` 层从「凑数
  返回 10 条」（旧行为由 fuzzy 词重叠兜底给分）变为「返回 0 条
  （相关度不足 min_relevance）」——数学上诚实（0.16 分=无区分度），
  IndexEngine 层回退契约仍保证非空 top-K。行为差异已由守卫钉住。
- **守卫**：`tests/test_v648_fixes.py` 9 项——遍历预算确定性契约
  （回退 ≤3×5000、active ≤0.05×N，不依赖 CI 机器速度）、回退
  最短链语义（独有信号置顶）、全库词非空、fuzzy 门控行为契约
  （有命中不跑/零命中必跑）、fallback 信号门面透传、版本钉值。
  全量 **1253** 项通过（1252 passed + 1 环境性 skipped）。

## [6.4.6] - 2026-11-10

规模验证版（三短板攻坚：基准分数 / 规模验证 / 规模证据入文档）：

- **100k 规模实测入档**：100,000 条记忆全量压测——add 吞吐 ~600 条/s
  （线性）、db ~98MB（~1KB/条）、查询延迟分档：英文锚 p50 7.4ms
  （两层剪枝后 −92%）、真实感混合查询（稀有锚+常见词）p50 143ms、
  病态全库词查询 421→218ms（−48%）、TF-IDF 降级模式
  进程内存峰值 ~700MB。**规模数据进 README**（此前仅有 200 条基线
  1.8ms，无规模档位数据——对外口径不完整）。
- **倒排索引两层剪枝 perf（真瓶颈修复）**：100k 压测发现中文长查询
  p50 421ms，profile 定位到低区分度词的倒排链全量遍历退化。修复：
  ① eps 相对阈值（qval/query_norm < 0.02 的维不遍历）；② max_df
  停用词（信息检索标准做法，df > 0.5×N 的全库词跳过——平滑 IDF 下
  qval≈tf×1 无区分度，全文档点积同加近似常数，top-K 排序不变）；
  ③ heapq.nlargest 替代全量 sort。**病态边界如实记录**：合成模板
  数据的全库词查询（词表熵过低）触发回退分支仍 O(N)——已知特性
  非缺陷，真实查询（含稀有词）剪枝有效（8k A/B 验证 + 30k 对照
  实测：混合查询 43ms vs 病态 86ms）。
- **检索质量基准入仓（`benchmarks/quality_bench.py`）**：可复现固定
  种子基准——needle 查询 Recall@1 = 1.0 / MRR = 1.0（2k 条）、topic
  多 gold 查询 Recall@1 = 1.0、干扰查询 0 误召回。**完整 LLM 判官
  基准（LoCoMo/LongMemEval）留接口未跑**（依赖外部 LLM API key，
  下版议题）。
- **规模基准入仓（`benchmarks/scale_bench.py`）**：延迟曲线/吞吐/
  体积可复现脚本，查询集区分「真实感」与「病态」档位。
- **守卫**：`tests/test_v646_fixes.py` 7 项——剪枝数学安全性（top-K
  保序、退化回退、常见词显著相关）、基准脚本随仓、LRU 上限文档化、
  版本钉值。全量 **1244** 项通过（1243 passed + 1 环境性 skipped）。

## [6.4.5] - 2026-11-10

审计驱动修复版（同日第二发；版本号 6.4.4 经维护者决策跳过，无对应
发布）。发版前全仓审计两类「文档-代码反向不一致」——v6.4.3 修的是
「宣称了没做」，本版修的是「做了没跟上」：

- **User-Agent 版本谎报（P1）**：`connectors.py` 对外 HTTP 请求的
  UA 硬编码 `MindForge-Connector/5.8.9`——5.8.9 时代写死后 20+
  个版本未跟上，一直在向目标站点谎报版本。`event_bus.py` 曾在
  v5.6.8 修过同款病（当时硬编码 5.4.9），此处漏网。修复：动态
  引用 `mindforge/core/version.py` 唯一真值（与 event_bus / CLI
  URL Importer 同款已验证模式）。
- **官网「核心模块」数过时（P2）**：正文 17 / 统计卡 15 互相矛盾，
  实测 `mindforge/modules/` 为 31 个模块文件。两处统一修正为 31；
  MCP 工具数 87 经 import 实测精确无误，不动。
- **审计存档（非缺陷）**：WAL auto-checkpoint 行为验证——四轮 ×
  400 次混合操作（add + search），WAL 稳定收敛于 ~4.1MB（默认
  1000 页阈值）无无限膨胀；主动 `wal_checkpoint(TRUNCATE)` 归零。
  v6.4.3 的 synchronous=NORMAL 在 daemon 长连接场景健康。
- **守卫**：`tests/test_v645_fixes.py` 5 项——UA 动态形态 + 全包
  运行时标识扫描（防再硬编码）、官网模块数 = modules/ 实测钉值、
  官网 MCP 工具数 = TOOL_SCHEMAS 实测、版本钉值。
  全量 **1233** 项通过（1232 passed + 1 环境性 skipped）。

## [6.4.3] - 2026-11-10

文档-代码一致性修复版：v6.4.2 宣称的「WAL + synchronous=NORMAL」
从未落地，本版补齐。

- **问题**（发版前全仓审计发现）：v6.4.2 的 CHANGELOG / README /
  官网与 commit message 均宣称五刀第一刀「WAL +
  synchronous=NORMAL（commit 免逐次 fsync）」已上线；实测
  `_get_conn()` 仅设置 `journal_mode=WAL`（v5.5.7 起即有），
  `synchronous` 维持 SQLite 默认 FULL——**该优化只存在于文档里**。
  v6.4.2 实测的 search 2.1× 由其余四刀独立达成：延迟数字真实、
  归因失真。
- **修复**：WAL 分支补 `PRAGMA synchronous=NORMAL`。synchronous 是
  per-connection 参数，已在每连接创建点设置；网络 FS 降级 DELETE
  journal 的分支维持默认 FULL（远程盘耐久性语义从严，不做削弱）。
- **实测**（A/B 同机同时段，400 条 / 4.7 万字，各 3 轮取中位）：
  search p50 1.8 → 1.8ms、add p50 0.4 → 0.4ms——SSD 快态下无统计
  显著差异（fsync 开销 ~0.1ms 量级，叠入 search 尾单事务不显著）。
  收益面在慢盘 / 高 IO 负载容器环境；更核心的是语义兑现：v6.4.2
  文档声明的掉电窗口（未 checkpoint 的访问计数 / search 审计可能
  丢失，进程崩溃不丢事务，合规类审计仍即时落盘）自此真实成立。
- **守卫**：`tests/test_v643_fixes.py` 4 项——WAL 分支
  `synchronous==1`、`journal_mode==wal`、跨线程新连接同样 NORMAL
  （REST / daemon 多线程场景防静默回退）、版本钉值。
  全量 **1228** 项通过（1227 passed + 1 环境性 skipped）。

## [6.4.2] - 2026-11-09

万字级延迟压深版。目标：几万字库 search 延迟向 1ms 逼近。同机 A/B
实测（400 条 / 4.7 万字，各 3 轮取中位，bench_scale.py）：
**search p50 6.3→3.0ms（2.1×）、p95 11.7→4.2ms（2.8×）**；2.4 万字
小库 p50 2.5ms；机器快态（IO 冷缓存刷净后）p50 1.8ms。add 全程无
退化。剩余 ~2.5ms 为每查询固定开销（7.5 次 SQL 往返 + 行反序列化 +
TF-IDF/FTS 打分本体），压入 1ms 属 v6.5 架构活（结果缓存/SQL 合并）。
手段（五刀，全部幂等可回退）：

- **WAL + synchronous=NORMAL**（SQLite 官方推荐组合）：commit 免逐次
  fsync，checkpoint 统一刷盘。进程崩溃不丢事务；仅主机掉电可能丢未
  checkpoint 的访问计数/search 审计（均非合规数据，与 v5.6.3 挂账
  哲学一致）。
- **枚举降级 memo**（`_ENUM_DOWNGRADE_MEMO`）：行反序列化每行 4 次
  枚举逐值匹配 → dict 命中。值域天然有界（成员数 × 类数）；Enum
  单例不可变共享安全；跨模块路径同名类身份不同，key 天然隔离。
- **`_row_to_entry` 列集合复用**：每行 5 次 `row.keys()` 分配 + 线性
  `in` 扫描 → 单次 set 构造。
- **首访访问计数挂账 + search 尾批量 flush**（`get_memory(_batch_access)`
  分流）：批量检索上下文首访只挂账，QueryEngine.search 尾部
  `flush_access()` 单事务 executemany 统一落库；直连 `get_memory`/
  `mf.get()` 首访仍立即落库——**v5.6.3 节流契约与 v5.5.4
  recently_accessed 排序语义均保持**（测试钉住：23 项契约测试全绿）。
- **search 审计 INSERT 合并进批量事务**：`record_search` 挂账
  （`commit=False`，v5.6.0 既有机制），与 flush_access 的 UPDATE 同
  一次 commit 提交。search 审计为非合规数据（v6.2.0 prune 同一分类），
  崩溃丢失窗口 ≤ 单次 search 时长；合规类审计（写/删/导出）不受
  影响仍即时 commit。

全量 1224 项通过。排查（修 bug 面）：cProfile 三轮热点定位未发现存量
功能 bug；分批 893 项 + 契约 53 项全绿。过程中发现 v6.4.2 开发自身
引入的一处方法名笔误（`flush_all_access` → `flush_access`，AttributeError
被兜底 except 静默吞掉导致 search 尾部批量落库从未执行）——已修复并
将兜底语义收紧为显式调用。

## [6.4.1] - 2026-11-09

百万字毫秒级检索修复版。规模化实测（8000 条 / 98.7 万字）发现 fuzzy
兜底路严重长尾：search p95 881ms——根因两层：① SequenceMatcher 对
「短 query vs 长文本」白跑（ratio = 2M/(m+n) 且 M ≤ m，n ≥ 4m 时
数学上不可能超过 0.4 门槛，v5.6.3 剪枝对中文失效）；② Python 逐条
反序列化+打分 ~50μs/条 的全库税。修复：

- **数学上限剪枝**：content 长度 ≥ 4×query 时直接跳过 SequenceMatcher
  （语义无损——该比对本来就不可能过阈值）；中长文本退回 bigram 门槛。
- **SQLite 层候选集预筛**：子串 LIKE（content/category/tags）∪ 短文本
  LENGTH 条件 ∪ 中文 tag 字符 LIKE（拼写容错保真，钉测
  test_tag_fuzzy_match_kept）；词级召回归还 FTS5 路（消除重复劳动）；
  英文 query 不走逐字 LIKE（字母撞 tag 曾把候选炸回全库、p50 回 218ms）。
- **实测收益**：search p50 33.8→22.5ms，**p95 881→30.7ms（28×）**，
  max 910→67ms；add p50 2.6ms 全程无退化（万条级写入稳定）。
- **守卫固化**：scripts/bench_scale.py 入库（MF_SCALE_N 环境变量控
  规模，CI 3000 条档），CI 新增 Scale guard 步骤（search p95 < 150ms
  契约）；新增 4 项行为级回归测试（子串召回/近似语义/候选集不退化/
  毫秒级契约），全量 1224 项通过（1219+4 passed、1 skipped）。

## [6.4.0] - 2026-11-08

常驻守护进程（daemon）与 CI 性能守护版。延迟实测（2026-11-08）：
引擎直连 add p50 2.0ms / search p50 2.9ms，但 CLI 子进程路径
p50 698ms——差距全部来自 Python 解释器启动税。daemon 把引擎
实例常驻在长生命周期进程里，宿主通过行式 JSON over stdio 调用。
全量 1220 项通过（1219 passed + 1 skipped，无新增 pytest 项）。

### 新增：常驻守护进程 `mindforge daemon`

- 行式 JSON 协议：每行请求 `{"id","cmd","args"}`，每行响应
  `{"id","ok","data"|"error"}`；stdout 纯净无横幅污染，日志走 stderr。
- 单请求延迟 p50 2.5ms（对照 CLI 子进程 698ms，约 280 倍）。
- 命令集 v1：add / search / memory-recall / memory-context / stats /
  compress / compress-list / decompress / adaptive-search，输出契约
  与 CLI `--json` 完全对齐（同一套键名，宿主可无缝切换）。
- 生命周期：`ping` 握手（含 pid/uptime）、`shutdown` 优雅退出、
  EOF 退出；单请求异常不杀进程。

### 新增：CI 性能守护（性能回归也是回归）

- `scripts/bench_latency.py`：引擎 in-process 基准进 CI，断言
  add p95 < 50ms、search p50 < 30ms、search p95 < 150ms（阈值≈实测
  10 倍余量，容忍 CI 抖动、拦数量级退化）。
- `scripts/e2e_daemon.py`：daemon 13 步真实子进程守护（协议握手 →
  种子 → 检索链 → 压缩链 → adaptive → 延迟契约 p50 < 50ms），
  与 `scripts/e2e_cli.py` 共用 P0/P1 历史缺陷断言。

### 新增：CLI E2E 守护（v6.3.6 后补强）

- `scripts/e2e_cli.py`：16 步真实子进程调用进 CI（v6.3.6 引入，
  此前未提交），每步断言钉住历史实测缺陷。

## [6.3.6] - 2026-11-07

E2E 实测修复版。对 dsh-mindforge v3.0 插件做真实桥接测试
（15 工具逐一真 CLI 调用）时发现 5 个缺陷，本版全部修复。
测试规模 1210 → 1220（新增 10 项 v6.3.6 回归），全量 1220 项通过。

### 修复：记忆压缩在真实库上恒为 0 簇（P0）

`MemoryCompressor.auto_compress` 依赖 `IndexEngine._doc_texts` 提供
候选，但门面/CLI 的搜索主路径走 FTS5，索引从未被填充——
`find_similar_clusters` 静默返回空列表，**compress 在任何真实
库上都报告 0 簇**。单元测试用手工填充的索引未能暴露此问题。
修复：空索引时从 storage 现场加载明文记忆并索引
（`_hydrate_index_from_storage`，过滤 trash/已压缩源/STRICT，
上限 10000 条）。实测 9 条种子库在低阈值下聚出 2 簇，管线全通。

### 修复：四个 v6.3.5 命令无视 --json（P0）

`compress` / `compress-list` / `decompress` / `adaptive-search`
的 parser 挂了 `json_parser`，但 handler 只打印人类格式——插件
与脚本集成只能拿到装饰字符文本，无法解析。四个 handler 补齐
`json_output` 分支（decompress 未挂 json_parser，主 parser 的
前置 `--json` 同样生效）。

### 修复：adaptive_search 恒为空结果（P1）

门面 `adaptive_search` 把 `session_id`（会话统计维度）透传给
`search` 的隐私访问控制。INTERNAL 级记忆（写入默认级别）对
非空 session 一律精确匹配 `source_session`（v5.7.3 防越权语义），
而记忆通常无来源 session——**自适应检索在默认配置下永远返回
空结果**。修复：不再把 session_id 传给访问控制，会话统计
（`record_search`）照常记录。实测同查询从 0 条恢复至 3 条。

### 修复：key_file 空串误判加密模式（P2）

`_get_memory` 对 `key_file=""` 执行 `Path("")` 解析为 cwd
（恒存在），明文库被误判为加密库并索要密码。空值现在跳过
存在性检查。库用户以空串显式关闭加密时不再触发。

### 说明：压缩阈值与中文语义相似

TF-IDF 压缩为**字面相似**（字 bigram + 词级）。中文同义改写
（如"喜欢/偏好/爱用"）两两相似度实测仅 0.12-0.21，默认阈值
0.75 是 fail-closed 设计（宁缺勿误聚，误聚可用 decompress 还原
但消耗位序）。CLI help 已注明：中文近重复建议 0.30-0.45；
语义相似需安装 sentence-transformers 启用向量召回。


## [6.3.5] - 2026-11-07

记忆压缩与自适应上下文。两个新模块（MemoryCompressor、
AdaptiveContextEngine，作者于 2026-11-06 夜间提交，本版完成集成与
安全修复）、一项除零修复，以及 CLI 四条新命令。工具数不变（87，
新能力先接门面与 CLI 层，MCP/REST 暴露列入下版计划）。测试规模
1180 → 1210（功能 23 项 + 集成 7 项）。

### 版本号勘误

作者夜间提交时将版本写为 6.1.5——低于已发布的 6.3.2（版本倒流），
触发全仓版本守卫 7 项红灯。本版重订为 **6.3.5**（新增功能本应为
minor 号，从作者指定值）。

### 新增：记忆压缩（`mindforge/modules/memory_compressor.py`）

- **聚类检测**：TF-IDF 余弦相似度贪心聚类（`find_similar_clusters`），
  阈值 / 最小簇 / 最大簇 / 类别过滤可调
- **摘要生成**：簇内关键词（TF-IDF top-8）+ 首句要点抽取
- **压缩语义**：源记忆打 `compressed_into` 标记后**不再独立参与召回**
  （由摘要代表，检索管线在 chunk 构建点过滤，对 query / recall /
  CLI / REST / MCP 全路径生效）；`decompress` 一步还原
- **隐私红线**：STRICT 记忆永不参与压缩（自动跳过并计数）
- **dry_run**：只报告将压缩的簇，不动数据

### 修复：压缩写路径五项集成缺陷（P1，含一项安全缺陷）

作者原实现（v6.1.5 草稿）直插 memories 表：
1. `created_at` 以 TEXT 写入 REAL 列（类型错配）
2. FTS 索引不同步——摘要对 FTS5 检索路**不可见**
3. **加密库明文直插**（安全缺陷：摘要绕过加密层直写明文行）
4. 不生成嵌入向量——向量路不可见
5. 不落审计日志

重写为走存储层标准通道：摘要经 `add_memory`（id 分配 / FTS / 嵌入 /
审计自动正确），源标记经 `update_memory`（读-合并-写回），解压时
摘要经 `delete_memory` 级联清理（FTS / 嵌入 / 子表）。加密库在
`auto_compress` / `compress_group` 入口即显式拒绝（防明文直插）。

### 修复：`_keyword_search` 空文本 ZeroDivisionError（Bug-2）

`IndexEngine._keyword_search` 遍历 `_doc_texts` 时空文本触发除零
崩溃。修复：空文本 `continue` 跳过（一行守卫，作者提交，保留原样）。

### 新增：自适应上下文引擎（`mindforge/modules/context_window.py`）

- 会话窗口追踪查询模式（QueryPattern：时间戳 / 结果数 / 命中类别）
- **自适应阈值**：连续快速查询（≥5 次/30s，探索模式）→ 阈值降
  0.08 多召回；长时间空闲（>60s，聚焦模式）→ 阈值升高精准召回
- 有界调整：floor 0.15 / ceiling 0.5，防失控

### 接线（v6.3.5 完成：门面 + CLI）

- 门面：`compress_memories()` / `list_compressions()` /
  `decompress_cluster()` / `adaptive_search()`
- CLI：`compress [--dry-run --threshold --category --min-cluster-size]`、
  `compress-list`、`decompress <cluster_id>`、`adaptive-search <query>`
- MCP / REST 暴露：列入下一版本计划（保持三层一致暴露承诺的推进）

### 测试

- `tests/test_v635_features.py` 23 项（作者提交，原名
  test_v615_fixes，随版本勘误更名；行为契约层面全部保留通过）
- `tests/test_v635_integration.py` 7 项：压缩后源隐藏/摘要可见、
  解压完整还原、dry_run 零写入、加密库入口拒绝、STRICT 排除
  （存储层通道）、CLI 冒烟
- 全量 **1210** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.3.2] - 2026-11-06

检索可解释性全接口对齐。v6.3.0 把 `search --explain` 给了 CLI 与
Python 门面，但 REST 与 MCP 两层未暴露——违背项目「三层接口一致
暴露」的自身承诺。本版补齐：MCP `memory_search` 与 REST
`/api/search` 均支持 explain。工具数不变（87，参数加在既有工具上），
测试规模 1172 → 1180（新增 8 项接口回归）。

### MCP：`memory_search` 新增 `explain` 参数

- schema 增加布尔参数（默认 `false`，描述注明零开销）
- handler 透传至门面 `search(..., explain=)`；`explain=true` 时每条
  结果携带 `score_breakdown`（四路召回原始分、`winner` 胜出路径、
  `final` 最终分、双命中时 `fusion` 融合明细）
- 非布尔值按 `false` 处理（类型安全，不炸）
- **不传 explain 时响应键集与 v6.3.1 完全一致**——不新增 null 键，
  既有客户端零感知

### REST：`/api/search` 新增 `explain` 查询参数

- `?explain=1/true/yes/on` 开启，其余值（含缺省）关闭
- 开启时每条结果携带 `score_breakdown`；响应顶层结构不变
- 路由文档字符串同步（`?q=&limit=&explain=`）

### 测试

- 新增 `tests/test_v632_explain_interfaces.py` 8 项：MCP schema
  声明、explain off/on 键集与分解字段完整性（final 与 winner 一致）、
  非布尔容错、REST 缺省/`0`/`1`/`true` 四种参数行为。
- 全量 **1180** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.3.1] - 2026-11-06

加密系统升级 + 安全加固 + 门面 rekey 修复。三件事：默认 KDF 从
PBKDF2 升级为 scrypt（内存难解，抗 GPU/ASIC 并行暴力破解）、修复
门面 rekey 自 v5.8.13 起不可用的死路径、cryptography 依赖地板升至
50.0.2。工具数不变（87），测试规模 1149 → 1172（新增 22 项 scrypt /
rekey 回归与 1 项 PBKDF2 兼容语义钉，另有 4 项 v5.6.0 KDF 测试改钉新默认值）。

### 加密系统升级：默认 KDF = scrypt（N=2^16, r=8, p=1）

- **为什么**：PBKDF2 无论迭代多少次都可被 GPU/ASIC 高度并行暴力
  破解；scrypt 是内存难解函数（本次参数 64 MiB 内存墙），攻击者
  每秒可尝试的密码数被内存带宽而非算力限制，离线暴破成本提升
  数个量级。实测单次派生约 0.3s（进程启动一次的开销）。
- **库层**：`KDFParams` 扩展 `n / r / p` 字段，`algorithm` 支持
  `"scrypt"`；`from_password()` 新增 `kdf_params` 参数按算法分派
  派生（`_derive_key` 统一分派器）；`_get_crypto()` 懒加载元组增加
  `Scrypt`（第 4 位，下标兼容）。
- **默认值变化**：`KDFParams()` / `from_password()` 不带参 /
  `init_engine` 新建密钥文件 / `rekey`（不指定 `new_iterations`）/
  加密导出——全部默认 scrypt。**显式传 `iterations`（非 None）仍为
  PBKDF2 兼容路径，行为与旧版一致**。
- **密钥文件**：格式版本 `5.6` → `6.3`（`kdf_params` 含 n/r/p）。
  历史密钥文件（PBKDF2 600k / 60k / 仅 iterations 极旧格式）解密
  兼容不变——升级后旧库照常打开，无需任何迁移。
- **加密导出**：payload `version` 1 → 2，`kdf` 字段携带完整
  KDF 参数（含 n/r/p）；导入端按 `algorithm` 分派派生，v1（PBKDF2）
  与仅 iterations 的极旧导出均可继续导入。注意：v2（scrypt）导出
  文件无法被 ≤6.3.0 的旧版本导入（派生参数缺失，报解密失败）。
- **rekey**：密码不变仅升级 KDF 时，默认升级到 scrypt——
  「rekey 即 KDF 迁移通道」，旧 PBKDF2 库一步换到内存难解派生。

### 修复：门面 `MindForge.rekey()` 自 v5.8.13 起不可用（P0）

- 症状：包安装模式下调用门面 rekey 必然抛
  `ModuleNotFoundError: No module named 'core'`——密钥文件写入前
  的 `_write_key_file = __import__("core.encryption", ...)` 用的是
  v5.8.13 命名空间迁移前的顶层路径。v5.8.13（2026-10-02）起顶层
  `core.*` 已不存在，该行成为死代码；既有测试只覆盖模块级
  `rekey_engine`，门面路径漏网 1149 项测试全绿。
- 修复：改为 `from mindforge.core.encryption import _write_key_file`
  包内绝对导入；同时门面旧密码验证路径改传完整 `kdf_params`（原
  `iterations=` 强制 PBKDF2，scrypt 密钥文件会误报「旧密码错误」）。
- 回归：`tests/test_v631_scrypt.py::TestFacadeRekeyFixed` 端到端钉死
  （创建 → 加数据 → rekey → 新密码下读回）。

### 安全加固

- **cryptography 依赖地板 50.0.1 → 50.0.2**（Dependabot #17），
  `requirements.txt` 锁定同步；pyproject 与 CI 安装路径一致。
- `_derive_key` 派生失败统一转 `SecurityError`，不向调用方泄露
  KDF 参数细节。
- 门面 `get_encryption_info()`：`is_current` 判定改为与当前默认
  KDF（scrypt）全参数比对（原 `iterations == 600000` 对 scrypt 密钥
  文件恒为 False）；返回值新增 `kdf_params` 完整字段。
- CLI `rekey` 命令状态区与结果区改按算法展示（scrypt N/r/p vs
  PBKDF2 迭代次数），移除对 scrypt 无意义的「迭代次数提升 %」展示。

### 测试

- 新增 `tests/test_v631_scrypt.py` 22 项：scrypt 默认值与往返、
  密钥文件 v6.3 创建/重载/错密码、三类历史密钥文件兼容
  （600k / 60k / 仅 iterations）、`rekey_engine` 升级路径与显式
  iterations 兼容路径、门面 rekey 端到端与错密码拒绝、
  `get_encryption_info().is_current`、加密导出 v2/v1/v0 三代
  payload 导入兼容、错密码导入干净失败。
- 更新 `tests/test_v560_kdf_versioning.py` 4 项：默认值断言从
  PBKDF2-600k 改钉 scrypt（`test_default_values`、
  `test_from_password_carries_kdf_params`、
  `test_init_engine_creates_current_params`、
  `test_rekey_engine_upgrades_iterations`），并新增
  `test_from_password_explicit_iterations_is_pbkdf2` 钉死兼容语义。
- 全量 **1172** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.3.0] - 2026-11-05

检索可解释性（search --explain）。六路混合检索一直是黑盒：用户只看到
最终排名，看不到「为什么这条排第一」。本版把融合过程拆开给你看。
工具数不变（87），测试规模 1143 → 1149（新增 6 项 explain 回归）。

### 新增：检索得分分解（`search --explain`）

- **库层**：`QueryEngine.search(..., explain=False)` 新增 explain 参数；
  `MemoryChunk.score_breakdown`（默认 `None`，序列化兼容）携带：
  四条召回路（tfidf / fts5 / fuzzy / vector）各自的原始分数、
  最终胜出路径 `winner`、最终分 `final`；文本+向量双命中时附带
  加权融合明细（`fusion: {text, vector, text_weight, vector_weight,
  fused}`）。explain=False 时热路径零额外开销。
- **Facade**：`MindForge.search(..., explain=False)` 透传。
- **CLI**：`mindforge search "查询词" --explain` 每条结果追加
  「路径: winner | tfidf 0.35 | fts5 0.50 | fuzzy 0.80 | vector 0.00
  | final 0.80」；JSON 模式（`--json --explain`）输出含
  `score_breakdown` 字段。
- **适用场景**：检索质量调试（某条记忆为什么排第一/为什么没召回）、
  权重调优验证、检索教学的直观教具。

### 测试

- 新增 `tests/test_v630_search_explain.py` 6 项：默认 None 兼容、
  四路字段与 winner/final 齐全、final 与胜出分一致、tfidf 分与
  单路召回一致、facade 透传、CLI 文本/JSON 双模式输出。
- 全量 **1149** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.2.0] - 2026-11-05

可复现基准 + 审计增长治理。本版聚焦「让性能结论可信、让长期运行不腐化」：
把等参数基准方法学收编成正式工具，给 audit_log 装上增长刹车。发布前第三轮
全面审计（吞错模式 64 处逐一核对、并发共享态、双时间戳边界、刁钻输入
炮弹）未发现 patch 级缺陷，故按语义发 minor。工具数不变（87），测试规模
1136 → 1143（新增 7 项治理回归）。

### 新增：等参数可复现基准（`benchmarks/repro_benchmark.py`）

背景：v6.1.3 发布当天抓到一个典型基准伪影——「加密写入 616 条/s vs
明文 526 条/s」的假对比，真因是两侧语料规模与预热状态不同，叠加
「加密库刻意不维护 FTS5 索引」这一真实机制。本工具把正确方法学固化：

- **明文 vs 加密写入对照**：同 N、同内容模板、交替各两轮取均值，
  消除顺序偏差与缓存状态差；
- **检索延迟分位**：同查询词 50 轮采样，报 P50/P95（关键词/中文/
  未命中/模糊/加密库五路）；
- **并发压测**：8 线程 × 50 条，吞吐与错误数；
- **孤儿修复验证**：注入 → 修复 → 复查，报残留数。

`--quick` 减半采样、`--json` 机器可读输出；引用口径约定写在文件头，
杜绝「数字脱离环境被引用」。

### 新增：audit_log 增长治理（搜索审计去抖 + 裁剪）

问题：`record_search` 每次搜索落一条审计，交互式会话下 audit_log 以
每小时数万行的速度膨胀，且无任何清理路径（v6.2.0 发布前的第三轮
审计发现）。三件套治理：

- **写入端去抖**：同一查询词 60 秒窗口内只落一条审计（线程安全，
  词表超 1024 清最旧一半）；搜索历史的 count 语义随之从「检索调用
  次数」修正为「独立查询会话次数」。合规类审计（写/删/导出/GDPR）
  不采样、不裁剪，留痕义务完整保留。
- **`prune_audit_log(keep_days=90)`**：存储层裁剪 API，默认只裁
  `search` 流水；`actions=[]` 为显式无操作守卫。
- **CLI `audit-prune --days N [--dry-run]`** + **doctor 第 7 项
  检查**（`[7/7] 审计日志增长`，超 50000 行提示裁剪建议）。

### 测试

- 新增 `tests/test_v620_growth_governance.py` 7 项：去抖落一条/词表
  防御回退、裁剪只动 search 且保留 400 天前的合规审计、keep_days≤0
  无操作守卫、doctor 第 7 项健康路径、CLI dry-run/实裁。
- 全量 **1143** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.1.3] - 2026-11-05

数据完整性收口 + 被遗忘权补全。本版做三件事：给 v6.1.2 级联删除修复
补上「历史脏数据」的修复工具（代码修了，存量数据也得能修）、堵上
GDPR 删除权的数据残留缺口、修掉预览通道的序列化缺陷。工具数不变
（87），测试规模 1130 → 1136（新增 6 项完整性回归）。

### 修复：gdpr_erase_all 被遗忘权数据残留（隐私缺陷）

问题现场：`gdpr_erase_all`（被遗忘权）只清理 memory_links /
memory_versions / audit_log / archived_memories / memories 五张表，
**memory_embeddings / memory_notes / review_schedules /
memory_evolutions / graph_relations 全部残留**。嵌入是从记忆内容
派生的向量数据——GDPR 视角下同样属于个人数据，「名义上已行使删除权、
实际派生数据仍残留」构成合规缺口；孤儿图谱关系与复习计划则持续污染
图查询与调度。修复：清理列表补齐上述五表。

### 修复：预览通道 tags 以 Python repr 落库

`MemoryPreviewPort.snapshot_memory` 用 `str(entry.tags)` 存标签，
产出 `"['a', 'b']"` 这类 Python repr——下游 `json.loads` 必然失败，
与主库 tags 列的 JSON 约定不一致。修复：改用 `json.dumps`。

### 修复：doctor 文案错误指引

FTS 孤立记录的建议写的是「运行 vacuum 命令」，但 `--fix` 的实际
修复动作是 `rebuild_fts()`。文案已更正。

### 新增：doctor 孤儿数据检测与修复（`repair_orphaned_data`）

背景：v6.1.2 之前级联删除存在 4 处 bug（kg_edges 表名错误、
passport 裸删、agent_purge FTS 空值删除、模板死代码），历史硬删除
留下的脏数据不会自愈。本版在存储层新增
`repair_orphaned_data(dry_run)`，并在 `doctor` 中作为第 6 项检查
集成（`--fix` 即修复）：

- **图谱修复**：`graph_relations.memory_ids` 中指向已删除记忆的
  失效引用被移除；支撑记忆全部失效的关系整体删除；原本就为空数组
  的关系不受牵连（只修复「可证明发生过引用失效」的行）；孤儿实体
  保守不删（实体可被独立创建）。
- **子表孤儿行清理**：memory_versions / memory_notes /
  memory_embeddings / review_schedules / memory_evolutions /
  memory_links 中引用不存在记忆的行——孤儿嵌入一并清理，不留
  派生数据残留。
- **dry_run 模式**：默认只统计不动数据，便于评估影响面。

### 测试

- 新增 `tests/test_v613_integrity.py` 6 项：gdpr 全表清理、tags
  JSON 序列化、repair 的 dry_run 不动数据 / 移除失效引用并保留
  部分有效关系 / 空关系删除而原生空数组保留 / 干净库零报告。
- 全量 **1136** 项通过（`pytest tests/` 收集数与通过数一致）。


## [6.1.2] - 2026-11-02

发布链路补全 + 静默错误集中修复。本版做三件事：把 tag → GitHub Release 变成
自动的（修掉「代码到 v6.x、Releases 页 Latest 还停在 v5.8.13」的漂移根因）、
清掉一批**不崩溃但给出错误答案**的缺陷、并把三个「写在文档里却从未被实现」的
参数真正接通。工具数不变（87），测试规模 1063 → 1130（新增 57 项回归，
另有发布后审计补充的 10 项级联删除回归）。

### 新增：tag → GitHub Release 自动化（`.github/workflows/release.yml`）

问题现场：README 与架构图已写到 v6.1.1，git tag `v6.0.0` / `v6.1.0` / `v6.1.1`
也都在远端，但 GitHub Releases 页面上标注 Latest 的正式版本仍是 v5.8.13
（10 月 3 日），全部只有 4 个 Release。外部读者从 Releases 页判断，会认为
最新版是 v5.8.13。

根因不是忘了点按钮，而是**仓库里没有任何创建 Release 的 workflow**：
唯一的发布类文件 `publish-pypi.yml` 触发条件是 `on: release: published`，
即它**依赖 Release 已经存在**，而不是创建 Release；Release 全靠人工在网页上
手建，于是打 tag 与发 Release 这两步之间的漂移反复发生。

- 新增 `release.yml`：推 `v*` 标签即执行
  1) 校验 tag 与 `core/version.py` 的 `__version__` / `VERSION_INFO` 一致；
  2) 校验 `CHANGELOG.md` 中存在对应版本小节（否则 Release Notes 会是空的）；
  3) 运行 `scripts/check_docs_consistency.py` 文档守卫；
  4) 从 CHANGELOG 抽取该版本小节作为正文，`gh release create --latest`
     创建（已存在则 `release edit` 更新，重跑幂等）。
- Release 创建后，`publish-pypi.yml` 才真正接力，形成
  tag → Release → PyPI 的单链路。实际首跑发现一个平台限制：
  `release.yml` 用 `GITHUB_TOKEN` 创建的 Release，其 `release` 事件会被
  GitHub 抑制（防递归设计），不会触发其他 workflow；因此 `publish-pypi.yml`
  改挂 `workflow_run`（Release 工作流成功完成、且该 run 由 `v*` 标签触发时
  才发布；补发历史版本的 dispatch run 以 master 为 head_branch，不会误发），
  并内置「PyPI 已有同版本则跳过」的幂等守卫（重打标签重跑也不会 409）。
  手动在网页上发布 Release 时仍由 `release: published` 触发。
- `release.yml` 同时支持 `workflow_dispatch` 手动填 tag，用于补发历史版本
  （补齐 v6.0.0 / v6.1.0 / v6.1.1 即走这条路；v6.1.2 由标签推送自动创建）。
  补发时会 checkout 到该 tag 本身（版本/CHANGELOG 校验与 Release 正文都取自
  那个版本自己的代码与文档），跳过文档守卫重放（当年发布时其时代的 CI 已
  验证过，重放旧 commit 只会引入工具链漂移的失败面），且不带 `--latest`——
  补发历史版本不会把 Latest 从当前版本抢走；Release 已存在时直接跳过，
  连 edit 都不做，避免降级既有 Release。
- 相应地，`publish-pypi.yml` 移除 `on: push: tags` 触发：那条触发本是
  「Release 没人创建」时的兜底，现在 tag 已能自动生成 Release，两者并存会让
  同一版本被两条流水线重复上传，第二条必然被 PyPI 以 409 拒绝，留下红色记录。
  需要绕过 Release 直接补发时，改用该 workflow 新增的手动 `workflow_dispatch`。
- 首次真实触发暴露一处 CI 配置缺陷：校验 job 只安装 `requirements.txt`
  （仅 cryptography），而文档守卫第 [4] 组需要 `pytest --collect-only`
  核对测试数，导致校验失败、Release 未创建。已改为同时安装
  `requirements-dev.txt`（与 `ci.yml` 的 docs job 同口径），
  v6.1.2 标签指向修复后的提交。

### 修复：不崩溃、但答案错误的一批（静默失效）

这类缺陷比崩溃更难发现——接口正常返回，返回值却是错的。

- **多模态过滤恒空 / 不过滤即崩**（`modules/multimodal.py`）：
  `entry.memory_type` 是 `MemoryType` 枚举，代码却拿它和 `[t.value for t in
  content_types]` 这个字符串列表比对，枚举永远不等于字符串，传了 `content_types`
  就全部丢弃；不传时又走到 `MultimodalType(枚举对象)` 抛 ValueError。
  现在两侧统一归一到 `.value`，无法识别的类型按 TEXT 暴露而不是丢结果。
- **重排不支持 dataclass**（`modules/hybrid_search.py`）：`rerank()` 其余字段
  一律经 `_get_field()` 读取（v5.4.7 H-5 明确承诺「支持 dict 和 dataclass」），
  唯独 `memory_id` 直接 `c.get(...)`，传 `MemoryChunk` 在首个候选即
  AttributeError——对外承诺的 dataclass 支持此前一直是失效的。
- **嵌入可用性恒为 False**（`modules/v6.py`）：`incremental_index_stats()`
  调的是 `storage.get_embedding_status()`，而那是**门面**上的方法，
  `StorageEngine` 并没有；AttributeError 被宽 except 吞掉，于是健康报告里
  「嵌入后端就绪」这一项永远显示不可用。改读 `storage.embedding_engine.is_available`。
- **技能列表不是全局 top-N**（`modules/experience.py`）：`list_skills()` 先按
  插入顺序截前 `limit` 条、再排序，返回的是「插入序前 N 名内部有序」；
  置信度更高但入库较晚的技能会被整批漏掉。改为先排序后截断。
- **时间线活跃数失去意义**（`modules/timeline_viz.py`）：读
  `getattr(m, "is_archived", False)`，但 `MemoryEntry` 没有该字段（本项目的
  「归档」实为 `category == 'trash'`，`list_memories` 早已排除），
  于是 `active_memories` 恒等于 `total_memories`。改用真实信号：过 `valid_to`
  边界的不再计入活跃。
- **遗忘 GC 的噪音关键词元组重复**（`modules/principled_forgetting.py`）：
  `("工作","喜欢","住在","住在","是","目标")` 里 "住在" 写了两遍（笔误），已去重。
- **文档口径与实现不符**（`modules/conflict_detector.py`）：docstring 写的
  加减分与常量不一致，改为 `+0.08 (auto_boost_resolve_winner)` /
  `-0.20 (auto_decay_resolve_loser)`。

### 修复：崩溃与数据损坏

- **MCP 把失败当成功返回**（`mcp/server.py`）：`tools/call` 无论工具成败都返回
  同一个成功信封，客户端只能解析文本才知道失败，自动化流程会以为写入成功。
  新增 `_is_tool_error()`（只认显式 `ok`/`success is False`，避免误判正常结果），
  失败时在信封上置 `isError: true`（JSON-RPC 层仍为成功，符合 MCP 规范）。
- **传 `add()` 返回值即崩**（v6.1.1 同类缺陷收口）：`save_version` /
  `save_evolution` / `evolve_memory` / `list_evolutions` / `list_versions` 五处
  都写着 `if not memory_id or len(memory_id) > 128`，把 `MemoryEntry` 传回即
  `TypeError: object of type 'MemoryEntry' has no len()`。v6.1.1 为三个入口
  各写了一份私有归一函数，本版收口为 `core/types.coerce_memory_id()` 单一实现，
  门面 `evolve_memory` 也一并归一（此前它在 `get_memory` 处就抛 ValueError）。
- **非字符串 content 写坏数据后才崩**（`core/storage.py`）：`evolve_memory`
  把 dict 交给 `_strip_control()`，被静默 `str()` 成 Python repr 写进库；
  随后 `save_evolution` 里 `to_preview[:200]` 对原始 dict 切片抛 TypeError，
  该内部异常串又被当作对外 error 返回——形成「内容已被改写、却又报失败」的
  半途失败。现在校验阶段直接拒绝（`content 必须是字符串，收到 dict`），
  并保证原内容不变、不留 evolution 记录。
- **经验链路对外 500**（`modules/experience.py`）：`record_case` 的
  `task/content/result/agent_id` 直传 SQLite 绑定，非字符串抛
  `sqlite3.ProgrammingError`——它既不是 ValueError 也不是 TypeError，
  REST/MCP 的 400/友好错误分支都接不住。现统一 ValueError；None 按空串处理，
  非字符串一律拒绝而非 `str()` 强转。
- **降级分支自身 NameError**（`intent_router.py` / `personality.py` /
  `share_conflict.py`）：三模块共 7 处 except 分支调用 `logger.warning(...)`，
  但模块从未 `import logging`、也未定义 `logger`——「LLM 失败回退启发式」
  「画像加载失败降级」「冲突解决前备份失败」这些兜底路径本身会崩。已补
  模块级 logger。
- **蒸馏列表混入对象即整次失败**（`modules/v6.py`）：`distill_context` 逐个
  `get_memory(mid)`，混入 `MemoryEntry` 会抛 ValueError 使整次蒸馏失败；
  现按 `coerce_memory_id` 归一，识别不了的跳过。

### 新增：三个「文档承诺但从未实现」的参数落地（三层一致）

- **`forget_run(days=30)` 冷却窗口**（`modules/principled_forgetting.py`）：
  `days` 自 v6.0.0 起就在签名与门面里一路传进来，函数体却从未引用它——调用者
  以为在调「GC 年龄窗口」，实际改了个寂寞。现在是真正的冷却窗口：创建不足
  `days` 天的记忆不归档，单独计入 `skipped_too_fresh`；`days=0` 关闭冷却。
  三层接入：CLI `forget-run --days`、REST `POST /api/forget/run`（body.days）、
  MCP `forget_run`（schema 补 days 及说明）。
- **`close_preview_channel(purge=True)`**（`modules/v6.py`）：文档自 v6.0.0 起
  就写着「可逆：仅标记时用 purge=False 保留文件」，但签名里没有这个参数，
  函数体无条件删库文件。现在参数真实存在并生效，返回值补 `purged` 与
  `db_path_kept`。三层接入：CLI `preview-close --keep-files`、
  REST `POST /api/preview/close`（body.purge）、MCP `preview_close`（schema 补 purge）。
- **`MAX_EXPORT_SIZE` 护栏**（`modules/importer.py`）：常量 200MB 自 v6.0.0 就
  定义并写在模块文档里（「超大导出直接拒绝」），但全项目零引用，几百 MB 的
  导出文件照样被 `json.load` 整份读进内存。新增 `export_size_error()`，
  CLI 在 `os.path.getsize()` 之后、打开文件之前拦截；facade 对未解析的原始
  str/bytes 同样拦截。另修正 `skipped_noise` 的语义说明（它统计的是被过滤掉的
  非用户消息数，不是「错误数」）。

### 测试

- 新增 `tests/test_v612_fixes.py` 56 项，按「崩溃 / 静默错误 / 文档承诺落地 /
  三层接线」四组覆盖上述每一条缺陷；其中降级分支用 `assertLogs` 验证
  「日志确实发出且不再 NameError」，参数落地用真实 CLI argparse `--help`
  与 MCP `_handle_tools_call` 走通，而非只看源码文本。
- 全量 **1130** 项通过（`pytest tests/` 收集数与通过数一致）。
- 发布后审计（2026-11-05）：修复级联删除 4 处 bug——`kg_edges` 表名
  错误（实为 `graph_relations`，报错被 except 吞掉导致硬删除后图谱
  关系从未清理）、`agent_purge` FTS 空值删除（rowid 复用后搜索串台）、
  `memory_templates` 引用不存在的 `memory_id` 列（死代码）、passport
  replace/revoke 裸删无级联。新增 `tests/test_v612_cascade_fixes.py`
  10 项回归，全量 1130 项通过。
- 新增两组文档守卫（`scripts/check_docs_consistency.py`）：
  [7] MCP 工具数——真值取自 `TOOL_SCHEMAS` 并校验 schema/handler 自洽，
  再比对 README 中英文 4 处 + 官网 4 处（本版即抓到官网架构图与生态卡
  仍写 86 的两处漏改）；[8] REST 路由数——从 `do_*` 方法体解析分发点数
  （60：GET 37 / POST 21 / PUT 1 / DELETE 1），要求 `api/server.py` 文档
  字符串声明同一口径。此前该表只列 24 条，读代码的人会低估接口规模一半以上。
- `ci.yml` 的 MCP 冒烟断言仍为 87（本版未增删工具）。

### 其他

- 版本号推进 6.1.1 → 6.1.2：`core/version.py` 真值、`test_v568_fixes.py` 的
  `_EXPECTED_VERSION`、两份 README 徽章、英文 README 架构图标题行、
  官网 6 处受守卫位置 + 测试数 5 处 + 更新日志新条目。
- 官网 `website/index.html` 新增 v6.1.2 更新日志条目，v6.1.1 的「最新」标记
  相应下移为「发布」（守卫要求全页仅一条 latest，且日期与 CHANGELOG 一致）。

## [6.1.1] - 2026-11-01

演示链路修复 + 功能补全。本版修复两个 v6.0.0 引入、且被 1032 项测试漏过的
真实缺陷，并把「记忆主动帮你收尾」从被动查询补全为可自动触发的催办闭环。
新增 MCP 工具 1 个（86 → 87），测试规模 1032 → 1063（新增 31 项回归）。

### 修复：按结果学习的记忆权重恒为 0（P0，影响演示）

`mindforge/modules/outcome_learning.py` 的 `search_weighted()` 读取召回得分时
用了字段名 `score`，但 RecallEngine 实际写入的是 `relevance_score`
（见 `mindforge/modules/recall.py:145/168/182`）。`getattr(chunk, "score", 0.0)`
取不到属性便落回默认值，导致**返回的 relevance 永远是 0.0**。

影响：「左右分屏对比」这类演示拿不到任何权重数字可展示；排序虽仍正确
（outcome 分组优先），但分值列全为零。

- 新增 `_chunk_score()`：按 `relevance_score` → `score` → `similarity` 顺序
  读取，并兼容 dict 形态；取不到才返回 0.0。
- 实测修复后同一场景得到 0.222 / 0.250 / 0.0925 的真实分值。

### 修复：传入 add() 返回值即崩溃（P0）

`mf.add()` 返回 `MemoryEntry` 对象，但三个 v6.0.0 入口直接执行
`if not memory_id or len(memory_id) > 128`，把返回值原样传回会抛
`TypeError: object of type 'MemoryEntry' has no len()`——对外表现为崩溃而非
友好报错。v5.9.0 曾为 `get()` 修过同类问题（ValueError），v6.0.0 新代码漏了。

- `learn_from_outcome` / `follow_up_create` / `forget_explain` 统一改为接受
  字符串或 `MemoryEntry`（自动取 `.id`），其余类型返回明确错误文案。
- 崩溃点：`outcome_learning.py`、`follow_up.py`、`principled_forgetting.py`。

### 新增：跟进事项主动催办与回执（功能 8 的「主动」部分）

`mindforge/modules/follow_up.py` 自 v6.0.0 起，模块文档就写着
「与 EventBus 联动：到期时 publish `memory.follow_up.due` 事件」，但全文
**没有任何 publish 调用**；`follow_ups` 表也只有 open / resolved 两态，
无处记录「已催了几次」。所以「记忆主动帮你收尾」当时只能靠外部轮询，
无法演示「AI 自己弹出回执」。

- `follow_ups` 幂等补三列：`nag_count` / `last_nagged_at` / `receipt`
  （`ALTER TABLE ... ADD COLUMN`，旧库首次访问时自动升级，无需迁移）。
- 新增 `nag_due()`：筛出到期且未办结事项 → 递增催办次数 → 生成中文回执
  （如「「跟进和老王的合同」到期 3 天 仍无结果，已催了一次。」）→ 审计
  `follow_up_nag` → 发布 `memory.follow_up.due` 事件。
- 防骚扰设计：两次催办之间有 `interval_hours`（默认 24h）间隔守卫，
  单条事项最多催 `max_nags`（默认 3）次；已办结、未到期均跳过。
  事件发布失败不影响催办落库（事件仅为通知面）。
- 三层接口接入：CLI `follow-up-nag`、REST `POST /api/follow-ups/nag`、
  MCP `follow_up_nag`（工具数 86 → 87）；`follow_up_due()` / `follow_up_list()`
  返回值新增 `nag_count` 与 `receipt`，回执已持久化，进程重启后仍可取用。
- 审计动作白名单补 `follow_up_nag`，否则会被降级记为 `other`。

### 测试

- 新增 `tests/test_v611_fixes.py` 31 项，覆盖：字段名回归（权重不得全零）、
  对象入参（含 6 种非法类型不得崩溃）、催办全流程（首次必执行、间隔守卫、
  上限守卫、已办结/未到期跳过、回执持久化与重启存活）、事件发布与
  「事件失败不影响催办」、以及 87 工具数与三层注册自洽性。
- 全量 1063 项通过（`pytest tests/` 收集数与通过数一致）。
- 修复过程中该文件自身曾有 3 处断言写错（误以为 `export_audit` 返回 dict、
  未注意事件信封的 `data` 嵌套、tearDown 关闭已被置空的实例），均已按
  接口实际契约修正，非实现问题。
- 官网四处测试数与工具数、`ci.yml` 冒烟断言、四份 v5.7x/v5.8 回归测试的
  工具数断言一并同步（86 → 87，1032 → 1063）。

### 其他

- 版本号推进 6.1.0 → 6.1.1：版本真值、两份测试的版本断言、README 中英文
  徽章、英文 README 架构图标题行、dsh 插件徽章、官网 6 处受守卫校验位置。
- 补一处上一轮（6.1.0）漏改：`website/index.html` 开发者正文「从第一行代码
  到现在 v6.0.0」未被守卫覆盖，本轮一并更正为 v6.1.1。

## [6.1.0] - 2026-11-01

质量修复版，不新增功能。本版全部改动集中在 **CI 配置、对外数字一致性、
联系方式正确性与命名残留**：产品代码在 v6.0.0 即已通过全量测试，本版未修改
任何运行时行为、数据库 schema 或接口签名。

### 修复：CI（test 作业自 v6.0.0 起持续判红）

- **MCP 冒烟断言过期（P0）**：`.github/workflows/ci.yml` 的 `tools/list`
  冒烟步骤仍断言 `len(tools) == 56`，而工具数自 v6.0.0 起为 86。该断言与
  1032 项测试是否通过无关，却使 test 作业在全部 Python 版本上判红。
  已更正为 `== 86`，与 `TOOL_SCHEMAS` 实际长度一致。
- **矩阵包含已 EOL 的 Python 3.9（P0）**：`ubuntu-latest` 自 2026-10-19 起
  指向 Ubuntu 26.04，该镜像已移除 Python 3.9（3.9 于 2025-10 结束官方支持），
  `setup-python` 报 `The version '3.9' ... was not found for Ubuntu 26.04`，
  `test (3.9)` 必然失败且与代码无关。矩阵移除 `"3.9"`，保留 3.10–3.13。

### 变更：放弃 Python 3.9 支持

与上述 CI 决定保持一致，避免「声明支持却从不验证」：

- `pyproject.toml`：`requires-python` 由 `>=3.9` 提升至 `>=3.10`，
  并移除 `Programming Language :: Python :: 3.9` 分类标签。
- README / README.zh-CN：Python 徽章由 `3.9+` 改为 `3.10+`。
- `requirements-dev.txt`：`bandit==1.8.6` 的固定理由原为「3.9 上需装本文件」，
  现已失效；本版保持版本不动（升级 1.9.x 会引入新扫描规则、可能使 security
  作业出现新告警），仅订正注释说明。`matplotlib` 的
  `python_version >= "3.11"` 标记**保留**——矩阵仍含 3.10，
  而 matplotlib 3.11 要求 3.11+。

### 修复：对外内容错误

- **官网反馈邮箱数字错位（P0）**：`website/index.html` 页脚两处
  （链接列表与版权行）写作 `2638898280@qq.com`，正确地址为
  `2638895480@qq.com`。该错误地址已随 GitHub Pages 部署，此前访客点击反馈
  会发往错误邮箱；README 与 SECURITY.md 中的地址一直正确，仅官网错。
- **JSON-LD 工具数过期**：结构化数据 `"toolCount": 56` → `86`，与页面正文
  及 README 对齐（该字段不被守卫覆盖，故此前未被发现）。
- **hero 徽标状态过期**：第二个徽标仍标「多 Agent 协作 · 下一代记忆引擎 ——
  开发中」，而该能力已随 v6.0.0 发布，改为「已发布」。
- **v6.0.0 条目端点数错误**：官网更新日志称 v6.0.0「REST 23 端点」，实测为
  28 个处理条目（八项功能那批 20 + 预览那批 8），已更正。同行 CLI 22 命令
  与 MCP 30 工具经核对无误，保持不变。

### 修复：命名与文案残留

- `cli/main.py` 辅助函数 `_print_experimental_banner` 更名为
  `_print_multi_agent_banner`：函数名声称「实验性」，但其打印的横幅文案实为
  「多 Agent 记忆空间（v6.0.0 正式版）」，且底层 `EXPERIMENTAL` 已为 `False`。
  同步更新 7 处调用点。
- 移除 7 条 `space-*` 命令 docstring 与 `--help` 文本中的「实验性」
  「v6.0.0 预览」措辞，以及 3 处区块注释中的同类表述，使 CLI 对外描述
  与能力定级一致。
- `tests/test_v557_banner_insight_wal.py`：同步被改名的测试方法与导入，
  校验意图（横幅函数检查 `_json_mode`）不变。
- `core/version.py`：`NEXT_MAJOR_TARGET` 由 `6.0.0` 改为 `7.0.0`
  （6.0.0 已发布，作为「下一个大版本」目标已过期）；两处函数 docstring
  示例版本由 `5.6.1` 更新为当前版本。
  注意 `V6_TARGET_VERSION` **保持 `6.0.0`**——它是 v6 能力线的目标版本，
  6.1.0 仍属该线，不应随之变动。

### 修复：更新日志结构

- 移除文件中部（v5.8.2 条目之前）误留的第二个 `# Changelog` 标题。该重复
  标题由历史一次性脚本写入，会使更新日志结构在中段断裂。
- 订正 v6.0.0 条目中「CLI 的 `space-*` 命令仍会打印实验性横幅」的表述：
  横幅文案实际已是正式版，遗留的是函数名与 docstring / `--help` 措辞；
  该残留在本版已清理。

### 仓库整洁

- `.gitignore` 补充三条规则：`mf_v*/`（旧规则只覆盖 579/580 两版，后续版本
  的测试临时目录未被忽略）、`preview_channels/`（6G 预览库目录，内含 `.db`）、
  `scripts/_*`（发版辅助一次性脚本与日志）。
- 清理 `scripts/` 下 15 个未跟踪的一次性脚本与日志（含曾误覆盖
  CHANGELOG 头部的 `_sync_version.py`）。它们此前未入库，不影响 GitHub
  主页显示，但会持续堆积并可能被误提交。

### 版本与文档同步

- 版本唯一真值升至 6.1.0；`tests/test_v568_fixes.py` 的 `_EXPECTED_VERSION`
  与 `tests/test_v575_release_consistency.py` 的版本断言同步。
- README / README.zh-CN 版本徽章、英文 README 架构图标题行同步至 v6.1.0。
- 官网 6 处受守卫校验的版本串（JSON-LD、顶栏 brand-ver、hero 当前徽标、
  安装示例输出、开发者板块标题、更新日志导语）全部同步；更新日志新增
  v6.1.0 条目并迁移「最新」标记。
- `plugins/dsh/README.md` 主版本徽章同步。
- `RELEASE.md`：标题升至 v6.1.0，并移除两处不实陈述——原文称「`master` 与
  标签 `v5.8.15` 指向同一发布提交」，实测仓库最新标签为 `v5.9.5`，
  **v6.0.0 与 v6.1.0 均未打标签**；原文称「本地全量测试 938 通过」与
  「METADATA `Version: 5.8.15`」也与实际版本矛盾，已按实测值改写并注明
  发版前需补打标签。

### 测试

- 全量 1032 项通过（在与 CI 等价的依赖环境下实测：Python 3.13 +
  cryptography 50.0.1 + pytest 8.4.2 + pytest-cov 6.3.0，
  `pytest tests/` 收集数与通过数一致）。本版未新增用例，数量与 v6.0.0 持平。
- 文档一致性守卫 `scripts/check_docs_consistency.py` 51 项断言全部通过，
  含官网四处测试数、各处版本号与 CHANGELOG 声明值的交叉校验。
- CI 的 `security` / `docs` / `typecheck` / `deploy` 四个作业在 v6.0.0
  即为绿色，本版改动不影响其判定。

## [6.0.0] - 2026-10-31

v6.0.0 是本项目的第一个大版本：路线图规划的八项 Agent 工作流能力全部落地；
两项 v6 旗舰能力（多 Agent 记忆空间、6G AI 记忆预览）由实验性端口升级为正式支持能力；
上述能力统一接入 CLI / REST / MCP 三层接口。版本唯一真值升至 6.0.0，
MCP 工具数由 56 增至 86，CLI 子命令增至 241 条。

本版未新增运行时依赖（`dependencies` 仍为 `cryptography`）。除下文「兼容性说明」中
列出的 `space_stats()` 响应字段调整外，既有存储格式、加密方案与对外接口签名保持不变，
既有数据库文件无需迁移即可直接打开。

### 新增：八项 Agent 工作流能力

1. **一键导入记忆（冷启动）**：`import_chat_history` 解析 ChatGPT（mapping 树结构）
   与 Claude（accounts / conversations 结构）的对话导出文件，自动识别第一人称画像
   信号并标记为 HIGH 重要度偏好；内置噪音过滤、`dry_run` 试运行与审计记录。
2. **记忆时间线可视化**：`timeline_visual` 输出按日聚合的统计视图
   （层级分布、分类、偏好主题、偏好趋势、知识图谱规模、四层摘要）。
   仅返回聚合结果（aggregate-only），不含任何记忆明文。
3. **可分享技能包**：`skill_pack_export` / `skill_pack_validate` / `skill_pack_import`
   支持技能包的导出、校验与安装，包格式 schema 为 `mindforge-skill-pack/1.0`，
   导入支持 `merge` 与 `replace` 两种模式。
4. **记忆演变**：`evolve_memory` 在更新记忆时保留旧版本并记录演变原因
   （新增 `memory_evolutions` 表），复用 v5.2.7 的自动版本存档机制；
   配套 `list_evolutions` 与 `evolution_stats` 查询接口。
5. **按结果学习的记忆**：`learn_from_outcome` 为记忆标记 success / partial / failure，
   成功结果上调重要度、失败结果降权；`search_weighted_by_outcome` 在检索时
   优先返回曾带来良好结果的记忆。
6. **记忆护照（跨模型迁移）**：`passport_export` / `passport_import` /
   `passport_revoke` / `passport_status` 实现一次授权、记忆随用户迁移、
   随时可撤销；撤销按 `passport_id` 删除对应来源记忆，操作可逆。
7. **有原则的遗忘**：`forget_explain` 输出遗忘评分的因子分解
   （时效、访问频率、重要度保护、结果标记、噪音判定），`forget_run` 据此执行
   可解释的垃圾回收；HIGH 重要度记忆受保护，不参与回收。
8. **记忆主动收尾**：`follow_up_create` / `follow_up_due` / `follow_up_resolve` /
   `follow_up_list` 支持登记跟进事项、到期提醒与办结闭环（新增 `follow_ups` 表）。

### 接口接入

八项能力在三层接口上保持一致暴露，均经过参数校验与审计埋点：

- **CLI**：新增 15 条子命令（`import-chat` / `timeline-viz` /
  `skill-pack-export` / `skill-pack-import` / `evolve-memory` / `evolution-history` /
  `learn-outcome` / `passport-export` / `passport-import` / `passport-revoke` /
  `forget-explain` / `forget-run` / `follow-up-create` / `follow-up-due` /
  `follow-up-resolve`）。
- **REST**：新增 20 个端点处理条目（11 个 GET + 9 个 POST，共涉及 19 个路径；
  `/api/follow-ups` 同时承载 GET 列表与 POST 创建）。
  GET：`/api/timeline`、`/api/skill-pack/export`、`/api/passport/export`、
  `/api/passport/status`、`/api/evolution/stats`、`/api/evolution/history`、
  `/api/outcome/stats`、`/api/forget/stats`、`/api/forget/explain`、
  `/api/follow-ups`、`/api/follow-ups/due`。
  POST：`/api/import-chat`、`/api/skill-pack/import`、`/api/passport/import`、
  `/api/passport/revoke`、`/api/evolve`、`/api/learn-outcome`、`/api/forget/run`、
  `/api/follow-ups`、`/api/follow-ups/resolve`。
- **MCP**：新增 15 个工具（`chat_import` / `timeline_viz` / `skill_pack_export` /
  `skill_pack_import` / `memory_evolve` / `memory_evolution_history` /
  `memory_learn_outcome` / `passport_export` / `passport_import` / `passport_revoke` /
  `forget_explain` / `forget_run` / `follow_up_create` / `follow_up_due` /
  `follow_up_resolve`）。

### 多 Agent 记忆空间正式化

- **能力定级**：`multi_agent.py` 由实验性模块升级为正式支持能力，
  `EXPERIMENTAL` 置为 `False`，`TARGET_VERSION` 定为 `6.0.0`；模块文档字符串同步移除
  「API 在全量发布前可能发生变化」的实验性声明。
- **v6 端口正式发布**：`MultiAgentAdapterPort` 将既有 `MultiAgentMemoryManager`
  （三级角色 owner / editor / reader、last-write-wins 冲突仲裁、PRIVATE / STRICT
  隐私护栏）挂载至 `v6_status()["ports"]`，状态由 `PLANNED` 变为 `AVAILABLE`。
- **门面接口**：facade 新增 `v6_status()`（v6 端口总览）与 `v6_port(capability)`
  （按能力注入就绪实例），调用方可依赖端口抽象而非具体模块。
- **审计埋点**：审计动作白名单补齐 `space_create` / `space_delete` / `space_join` /
  `space_leave` / `space_share` / `space_unshare`，相关操作不再被降级记录为 `other`。
- **接口补齐**：MCP 新增 7 个工具（`space_create` / `space_list` / `space_join` /
  `space_add_member` / `space_share` / `space_memories` / `space_stats`）；
  CLI 新增 `v6-status` 命令，展示双端口的就绪状态。
- **已知遗留**：CLI 的 7 条 `space-*` 命令所用辅助函数名为
  `_print_experimental_banner`，其 docstring 与 `--help` 文本也仍标注
  「实验性 v6.0.0 预览」；而实际打印的横幅文案已是「多 Agent 记忆空间（v6.0.0 正式版）」。
  底层能力已正式化（`EXPERIMENTAL=False`），但 CLI 层的命名与文案尚未同步，
  已在 v6.1.0 清理（函数改名 `_print_multi_agent_banner`，并移除「实验性」措辞）。

### 兼容性说明

- **`space_stats()` 响应字段变更（唯一破坏性调整）**：移除 `experimental` 与
  `target_version` 两个字段，改为返回 `version`（值为 `"6.0.0"`）。
  该字段此前仅用于标注实验状态，能力正式化后已无意义。
  影响面：仓库内除测试外无其他消费方；官网、插件与文档均未读取这两个字段。
  如外部代码断言了 `stats["experimental"]`，请改读 `stats["version"]`。
- 数据库 schema、加密格式、既有 CLI / REST / MCP 接口签名均未变更，无需数据迁移。

### 6G AI 记忆预览完整实现

`MemoryPreviewPort` 的四项能力全部由占位实现（`NotImplementedError`）补全为可用功能，
预览库与稳定库物理隔离：

- **Preview Channel**：`open_preview_channel` / `close_preview_channel` /
  `list_preview_channels` / `channel_stats` / `snapshot_memory`。
  每个通道使用独立的 SQLite 预览库，与主库互不污染；关闭通道即清理其预览库文件。
- **上下文蒸馏**：`distill_context` 按重要度分层组织上下文
  （HIGH 保留全文、MEDIUM 保留摘要、LOW 仅保留标签与首句），
  并施加 Token 预算配额（HIGH 40% / MEDIUM 40% / LOW 20%）。
- **增量索引统计**：`incremental_index_stats` 提供写入即索引的近实时召回指标
  （记忆总量、近 24 小时、近 7 天、FTS 与嵌入覆盖率、最新写入延迟）。
- **记忆时间线**：`timeline` 输出单条记忆的版本历史、演变记录与审计足迹。

**接口接入**：CLI 新增 7 条命令（`v6-status`、`preview-open`、`preview-close`、
`preview-list`、`preview-distill`、`preview-index`、`preview-timeline`）；
REST 新增 8 个端点（GET `/api/v6/status`、`/api/preview/channels`、
`/api/preview/index`、`/api/preview/timeline`；POST `/api/preview/open`、
`/api/preview/close`、`/api/preview/snapshot`、`/api/preview/distill`）；
MCP 新增 8 个工具（`v6_status`、`preview_open`、`preview_close`、`preview_channels`、
`preview_snapshot`、`preview_distill`、`preview_index`、`preview_timeline`）。

### 修复

- **审计动作白名单补齐 v6 动作**：新增 `import_chat`、`outcome_learn`、
  `passport_import`、`passport_revoke`、`follow_up_create`、`follow_up_resolve`、
  `principled_forgetting`，以及 `space_create` / `space_delete` / `space_join` /
  `space_leave` / `space_share` / `space_unshare` 与 `preview_channel_open` /
  `preview_channel_close` / `preview_snapshot`。此前这些动作不在白名单内，
  审计记录会被统一降级为 `other`，导致无法按动作维度检索与取证。
- **测试断言同步工具数**：v5.7.6 / v5.7.7 / v5.7.9 / v5.8.0 四份回归测试中
  硬编码的 MCP 工具数断言由 56 更新为 86，避免工具数增长后回归测试误报。
- **版本同步**：版本唯一真值（`mindforge/core/version.py`）升至 6.0.0，
  MCP 工具数 56 → 86；README、README.zh-CN、RELEASE.md、dsh 插件文档与
  官网统计数字同步至 v6.0.0。

### 测试

- 新增 6 份测试模块覆盖本版能力：`test_v600_import_timeline`（9 项）、
  `test_v600_outcome_passport`（9 项）、`test_v600_skillpack_evolution`（8 项）、
  `test_v600_forgetting_followup`（8 项）、`test_v600_multi_agent_formal`（11 项），
  以及重写后的 `test_v6_ports`（22 项，由原 17 项扩展）。
- 全量 1032 项通过。本版测试规模经 `pytest tests/ --collect-only` 实测核对为
  1032 项，较 v5.9.5 的 982 项净增 50 项；官网四处测试数与该值一致。
- 文档一致性守卫 `scripts/check_docs_consistency.py` 51 项断言全部通过，
  含官网四处测试数与 CHANGELOG 声明值的交叉校验。

## [5.9.5] - 2026-10-14

### 稳定性（P0 数据完整性修复）
- **WAL 在线备份一致性**：`backup()` / `create_backup()` 此前直接
  `shutil.copy2` 主库文件。本库默认 WAL 模式运行，未 checkpoint 到主库
  的 -wal 事务会被丢失，恢复后数据回退。改用 SQLite 官方在线备份 API
  `Connection.backup()` 读取一致性快照，写完 `.tmp` 后 `os.replace`
  原子改名；备份落盘前对目标库跑 `PRAGMA integrity_check`，损坏备份
  自动丢弃不污染目录。

### 测试
- 新增 tests/test_v595_features.py（3 项：WAL 备份含全部已提交行、
  无 .tmp 残留、create/restore 往返数据完整）；全量 982 项通过。

## [5.9.3] - 2026-10-12

### 安全加固
- **知识图谱导出隐私过滤（fail-closed）**：`export_graph(max_privacy)`
  新增隐私过滤，默认 `INTERNAL`——STRICT/PRIVATE 来源的实体关系结构
  不随导出外泄；孤立节点一并裁剪。CLI `mf export-graph --privacy`、
  REST `GET /api/meta/graph?max_privacy=` 同步支持。
- **图谱导出 schema 修复**：边输出增加 `source_name`/`target_name`
  （此前仅实体 UUID，外部无法识别）；节点裁剪改为按实体 ID 匹配。
- **隐私报告未知等级归类**：`privacy_report()` 将未知/异常隐私等级
  （含 NULL）归入 `unknown_privacy_count`，不泄漏原始等级名、不污染
  四档分布，仍计入活跃记忆总数。

### 新功能
- 新增 REST 端点 `GET /api/meta/graph`（鉴权网关后，图谱结构化导出，
  不含明文）。

### 测试
- 新增 tests/test_v593_features.py（12 项：图谱隐私过滤 / schema /
  未知等级归类 / CLI --privacy / REST 端点与鉴权）；全量 979 项通过。

## [5.9.2] - 2026-10-12

### 新功能
- **隐私健康体检 `privacy_report()`**：隐私等级分布 / STRICT 保护 /
  回收站可擦除 / 审计事件概览（总量、近 7/30 天）/ 加密与密钥文件状态 /
  联邦共享面；不含任何明文内容（REST `GET /api/meta/privacy`，CLI
  `mf privacy-report`）。
- **知识图谱导出 `export_graph()`**：节点（实体）与边（关系）结构化
  JSON，schema `mindforge-knowledge-graph/1.0`，含关联记忆 ID，不含
  记忆明文（CLI `mf export-graph [--output file]`）。

### 安全加固
- `register_second_factor` 标记弃用（P3-1）：同值哈希为静态口令语义，
  新代码一律使用 RFC 6238 标准 TOTP（`register_totp_secret` +
  `verify_totp_code`）；旧入口保留兼容并发警告日志。

### 测试
- 新增 tests/test_v592_features.py（13 项：报告结构 / 无明文 / 加密态 /
  图谱导出 / REST 鉴权 / CLI / 弃用告警）；全量 967 项通过。

## [5.9.0] - 2026-10-08

### 新功能
- **记忆健康报告 `memory_report()`**：四层规模 / TTL 过期 / 回收站 / 冲突审计 /
  FTS 一致性 / 数据库健康（page_count / journal_mode / WAL）/ 加密状态，
  不含任何明文内容，可安全暴露给已认证端点（REST `GET /api/meta/report`）。
- **审计日志导出 `export_audit()`**：机器可读 JSON（limit / since / actor 过滤），
  用于 GDPR 取证与审计（REST `GET /api/audit`）。

### Bug 修复
- `get()` / `get_memory()` 传非 str memory_id 报友好 ValueError（替代
  unhashable TypeError 崩溃）。
- REST 超大 body：先有界 drain 再响应 413，修复客户端 Broken pipe（P3-3）。

### 安全加固
- memory_report / export_audit 均不含密钥与明文内容；新增端点位于鉴权网关之后。

### 测试
- 新增 tests/test_v590_features.py（16 项：类型校验 / 报告结构 / 过滤 / REST 端点）；
  全量 954 项通过。

## [5.8.16] - 2026-10-08

### 审计基线确认版：全面检查 bug / 安全 / 一致性后发布

- 全面审计（静态危险模式、SQL 注入面、硬编码凭证、路径遍历、SSRF、加密、并发、版本一致性）：全部通过，无新增问题
- 守卫 51 项 PASS；全量 938 项通过

## [5.8.15] - 2026-10-04

### 合成发布：v5.8.13 之后的未发版改动汇总

- **docs**：新增 `RELEASE.md`（PyPI 发布接口，发行名 `mindforge-memory`，
  Trusted Publisher 配置与验证步骤）。
- **feat(dsh)**：`mindforge-dsh-plugin` v0.1.1 → v0.3.0 → v0.5.0。
  适配 v5.8.13 命名空间重构：CLI 启动命令改为
  `python -m mindforge.cli.main --db-path <path> serve --api --port <port>`；
  DeepSeek Harness 依赖升级至 `@deepseek-ai/* 0.1.7-rc.2`。
- **perf(tests)**：`test_v568_fixes` 守卫用例对 `_code_text` 加 `lru_cache`，
  同环境耗时 42.56s → 24.18s（-43%）；AST 全仓扫描排除 `build/`。
- **docs**：官网新增 social preview card 与架构图；发布 v5.8.13 性能测试报告。
- 全量 938 项通过（938 passed）。

## [5.8.13] - 2026-10-02

### 重构：全部源码迁入 mindforge.* 命名空间 + 打包/文档一致性修复

- **命名空间重构**：`core` / `modules` / `mcp` / `api` / `cli` / `adapters`
  全部物理迁入 `mindforge/` 子包，不再以顶层包名安装进 site-packages，
  消除与官方 `mcp` SDK 等第三方库的顶层冲突；仓库根目录保留 `MindForge.py`
  作为向后兼容入口（`from MindForge import MindForge` 仍可用），新代码统一
  `from mindforge import ...`。
- **版本号唯一真值**：`pyproject.toml` 改为 `dynamic = ["version"]`，
  通过 `[tool.setuptools.dynamic]` 读取 `mindforge.core.version.__version__`，
  发版只需改一处；移除 CLI/MCP 旧的「三级回退」硬编码版本兜底。
- **打包配置收敛**：`setup.py` 收敛为薄壳；移除已失效的 package-dir 映射；
  `MindForge.py` 兼容模块随 wheel 发布（py-modules）。
- **PyPI 发行名改为 `mindforge-memory`**：`mindforge` 规范名已被
  mindforge.ai 的第三方客户端占用（最后发布 2024-10），PyPI 项目名大小写
  不敏感导致 `MindForge` 无法发布；改为 `mindforge-memory` 后 Python 模块
  名 `mindforge.*`、CLI 与 `MindForge.py` 兼容层均不变。
- **文档一致性**：README / README.zh-CN 导入示例统一为 `mindforge.*`；
  官网 index.html 版本号、更新日志、统计数字同步至 v5.8.13；修正
  `check_docs_consistency.py` 对 dynamic version 的校验，并仅在 tag
  触发时比对 git tag（避免 master 推送处于「版本已 bump、tag 未打」窗口期误报）。
- **CI 依赖升级**：`actions/checkout` v4/v5 → v7（所有工作流均未使用
  `pull_request_target`，不存在 fork PR 检出行为变更风险）。
- **Dependabot 冲突收敛**：关闭 #8（sentence-transformers ≥6.0.1，与 Python
  3.9 兼容性冲突），保留 #9（≥2.7.0）；#2（checkout 5→7）已关闭，本次直接
  在工作流中完成升级。
- 全量 938 项通过（938 passed）。

## [5.8.12] - 2026-10-02

### 修复：搜索/召回边界、API 更新语义与 LangGraph Store 协议

- **权限过滤后 top-k 漏召回**：不可见的高分记忆不再挤掉可访问结果；候选不足时自适应扩大窗口，且只更新最终可见结果的访问统计。拒绝负数、布尔值和非整数 `max_results`。
- **召回配置与会话隔离**：实际应用 `exclude_categories` / `min_importance`；会话相关召回保留当前会话上下文，不混入其他会话专属记忆。
- **REST / MCP**：PUT 未提供 `valid_from` / `valid_to` 时保持原有效期；冲突自动调和只接受 JSON 布尔值；嵌入状态异常不再把内部异常详情返回客户端。
- **LangGraph Store**：支持 namespace 前缀搜索及 `ListNamespacesOp`，按协议使用绝对 `max_depth`；精确区分斜杠分隔段不同的 namespace，并忽略非 Store 记忆；返回可按属性或映射访问的 Item，`PutOp(value=None)` 正确删除并遵循 `None` 返回协议。
- 新增 11 个回归用例；全量 938 项通过（938 passed）。

## [5.8.11] - 2026-09-28

### 修复：LangGraph batch() 未按 Op 类型分发，GetOp 覆盖数据（P1，鱼刃审计）

- `MindForgeStore.batch()` 旧实现把每个 item 都当 PutOp 解包并 `put()`，
  遇到 LangGraph 内部传入的 `GetOp(namespace, key, refresh_ttl=True)` 时，
  会把 `refresh_ttl=True` 当 value 写入，覆盖原有数据。
- 修复：按 `type(it).__name__` 分发——
  `GetOp → get()`、`SearchOp → search()`、`ListNamespacesOp → []`、
  `PutOp/tuple/dict → put()`。
- 补回归测试 `test_batch_getop_does_not_overwrite`：写入 `{"data":"secret"}`
  后经 `batch([GetOp(...)])` 调用，原数据不被覆盖。
- 全量 927 项通过（926 passed + 1 skipped）。

## [5.8.10] - 2026-09-27

### 修复：HTTPS 固定 IP 直连 context 回退 + 文档数字对齐

- `_FixedIPHTTPSConnection.connect()` 改用 `self._context or create_default_context()`，
  尊重调用方传入的 SSL context（此前硬编码新建，忽略自定义 context）。
- CHANGELOG v5.8.9 测试数对齐到 926（collected 口径）。
- 全量 926 项通过（925 passed + 1 skipped）。

## [5.8.9] - 2026-09-27

### 修复：BaseStore 抽象方法缺失 + URL 连接器 DNS rebinding TOCTOU

- **langgraph_store batch/abatch 缺失（P1）**：BaseStore 协议要求 `batch(items)` / `abatch(items)`，
  未实现时 langgraph 环境下实例化 MindForgeStore 即 TypeError。补 batch/abatch + aget/aput/asearch/adelete/alist
  异步镜像（asyncio.to_thread 包装同步版）。补 test_batch_put / test_abatch_async_put。
- **URL 连接器 DNS rebinding TOCTOU（P2）**：原流程先 `_is_private_ip(host)` 解析校验，opener 连接时
  再解析一次，两次解析之间 DNS 记录可切换（rebinding）。改为：解析一次、校验全部 A/AAAA 记录均为公网、
  用校验过的 IP 直连（自定义 HTTP/HTTPSConnection，TCP 连 IP，TLS SNI/证书校验仍用原域名，Host header 保留原 host）。
  重定向逐跳仍走同一套校验。
- 全量 926 项通过（925 passed + 1 skipped）。

## [5.8.8] - 2026-09-26

### 修复：审计观察项收尾

- **locomeval_eval 临时目录泄漏**：run_eval() 加 try/finally，跑完 rmtree 清理临时数据库目录（即使异常也清理）。
- **langgraph_store.get() 前缀误命中**：改为先 search_by_tag 精确定位 memory_id，再在 search().chunks 里按 id 过滤，
  避免同 namespace 下 key 前缀相似（如 `prefs` 与 `prefs_backup`）时误命中。
- 补 test_get_no_prefix_cross_hit 回归测试；全量 924 项通过（923 passed + 1 skipped）。

## [5.8.7] - 2026-09-26

### 修复：v5.8.4 适配器两个加密库下的 bug

- **langgraph_store.list/search(query=None)**：加密库下 list() 返回的 MemoryEntry.content 为空（解密只发生在 search().chunks），
  原实现直接读 r.content 导致 list 返回空 value。改为从 tags 反解 mf_key:{key} 后逐个走 get() 解密。
- **crewai_memory.reset()**：原实现 list(limit=500) 只删第一批，>500 条残留。改为循环删直到空（100 轮安全上限）。
- 补 test_list_decrypts_in_encrypted_mode 回归测试；全量 923 项通过（922 passed + 1 skipped）。

## [5.8.6] - 2026-09-26

### 新增：联邦共享 MCP Server（P1）

- mcp/server.py 新增 8 个联邦工具（48→56）：fed_peer_register/remove/list、
  fed_memory_share/revoke/list_shared、fed_search、fed_stats，
  把 modules/federated.py 的对等节点管理与跨节点共享/检索暴露给 MCP 客户端。
- schema/handler 一一对应，参数校验 fail-closed；未配置对端公钥时签名验签按既有安全模型拒绝。
- tests/test_v586_federated_mcp.py +7；全量 922 项通过（921 passed + 1 skipped）。

## [5.8.5] - 2026-09-26

### 新增：LoCoMo/LongMemEval 对话记忆评测脚手架（P0）

- **benchmarks/locomeval_eval.py**：长对话 → 多跳/时序问答的可复现评测管道。
  内置 12 条冒烟样本（singlehop/multihop/temporal 三类），keyword 确定性裁判，
  指标 Recall@K / MRR@K / latency p50/p95，输出 JSON 报告含环境与数据集版本声明。
- 当前基线：Recall@5 = 0.75（9/12），暴露 3 条检索差距（如"食物过敏"被"猫毛过敏"挤占 top-K）——
  后续扩充 500 条查询集与优化召回时以此为对照基线。
- tests/test_v585_benchmark.py +4；全量 915 项通过（914 passed + 1 skipped）。

## [5.8.4] - 2026-09-26

### 新增：LangGraph / CrewAI 框架适配器（P1，扩大接入面）

- **adapters/langgraph_store.py**：MindForgeStore 实现 LangGraph BaseStore 协议——
  put/get/search/delete/list 五方法；namespace tuple 映射为 category、key 映射为
  tag、value 序列化为 JSON；零硬依赖（未装 langgraph 时基类回退 object，安装后自动继承）。
- **adapters/crewai_memory.py**：CrewAIMemory 实现 CrewAI Memory 协议——
  save/search/reset；reset 仅清空本 namespace，不影响其他应用数据。
- 两个适配器统一走 `search().chunks`（唯一返回解密明文的 facade 路径），
  加密模式下读取语义正确。
- tests/test_v584_adapters.py +8 项；全量 911 项通过（910 passed + 1 skipped）。

## [5.8.3] - 2026-09-26

安全修复版：修复外部安全审计（7 项发现中的 6 项确认问题）。

### Security
- P1-1 SSRF 前缀黑名单绕过：`_is_private_ip` 改用 ipaddress 标准属性判定，
  拒绝十进制/八进制编码 IP、IPv4-mapped IPv6（解包）、CGNAT 100.64.0.0/10、
  0.0.0.0、IPv6 链路本地 fe80::/10 与 ULA fc00::/7（此前全部可稳定绕过，可打云元数据）。
- P1-2 开放重定向绕过 SSRF：URL 连接器新增 `_SafeRedirectHandler`，
  每个 3xx 跳转目标重新执行 scheme/host 校验（≤3 跳），302 到内网直接拒绝。
- P2-1 响应读取无上限：`_read_limited` 流式分块读取，累计超 5MB 中止（防内存放大）。
- P2-2 未签名链路无信封消息可重放：未签名旧链路（allow_unsigned_peers）也按内容哈希
  去重，同一消息无法无限重放入队（默认 fail-closed 语义不变）。
- P3-1 2FA 非标准 TOTP 语义：新增 RFC 6238 标准 TOTP（register_totp_secret /
  verify_totp_code，HMAC-SHA1、30s 步长、±1 窗口），密钥 AES-256-GCM 加密落库可恢复。
- P3-2 gdpr_report 泄露绝对路径：db_path 仅返回 basename。

### Changed
- 测试：新增 tests/test_v583_security.py 18 项回归（P1-1/P1-2/P2-1/P2-2/P3-1/P3-2），
  全量 903 项通过（902 passed + 1 skipped）。
- 已知限制：P3-3（超限 body 的 413 Broken pipe 客户端体验）审计方确认安全无害，保持现状。

## [5.8.2] - 2026-09-25

发布修复：测试端口动态化 + 版本号对齐（修复 v5.8.1/v5.8.2 挂 5.8.0 版本号的历史瑕疵）。

### Fixed

- tests/test_v576、test_v577、test_v578、test_v579、test_v580 写死端口 18876-18880 起真服务器，端口被占即假失败 → 改为 socket 动态分配空闲端口（与 v5.8.1 中 test_v546 同款修复）
- 版本号 5.8.0 → 5.8.2 全量对齐（core/version.py、pyproject.toml、CLI/MCP __version__、README/官网），守卫脚本新增「version.py == 最近 git tag」断言，杜绝再次挂错版本号
- 全量 885 项全部通过；一致性守卫 PASS

## [5.8.1] - 2026-09-25

P1 修复：跨版本 import 崩溃。

### Fixed

- core/mindforge.py `graph_related` 返回注解 `List[Tuple[str, str, float]]` 缺少 `Tuple` 导入，Python 3.9-3.13 急切注解求值下 `import core.mindforge` 即 NameError（3.14 惰性注解掩盖）；补 `Tuple` 导入
- 删除 v5.7.9 图谱方法重复块（81 行完全相同拷贝，后一份静默覆盖前一份）
- tests/test_v546_features.py 写死端口 18799 → socket 动态分配
- 验证：全库 35 模块 473 处注解急切求值扫描零 NameError；全量 885 项通过

## [5.8.0] - 2026-09-24


程序性记忆 / 经验蒸馏（Cases → Skills 自进化）：补齐「声明性事实记忆 + 程序性技能
记忆」双记忆的最后一块拼图。此前 skill_extractor 只能从记忆「抽取展示」技能模板，
本版本打通记录→蒸馏→落库→匹配→渲染的完整闭环，Agent 越用越强。

### Added

- **modules/experience.py（新文件）**：
  - `ExperienceCase`：一次任务经验（task/content/result/outcome/duration_seconds/
    tags/source_memory_ids/agent_id/created_at）
  - `SkillStore`：experience_cases + experience_skills 两表持久化；
    record_case / list_cases / delete_case / save_skills（按 name UPSERT 合并
    来源）/ distill / match_skills / render_skill / stats；重启自动恢复内存态
- **core/mindforge.py facade**：`record_experience`（审计 experience_record）/
  `distill_skills`（审计 experience_distill）/ `skill_match` / `skill_render` /
  `skill_stats` / `skill_list` / `skill_cases` / `skill_case_delete`
- **CLI**：`experience` 子命令（record / distill / match / render / stats / list /
  cases / delete），支持 --task/--content/--outcome/--tags/--param 等参数
- **REST**：`POST /api/experience`、`POST /api/skills/distill`、
  `GET /api/skills/stats`、`GET /api/skills/match?query=`、`GET /api/skills?limit=`、
  `GET /api/skills/render?name=&param=k:v`、`GET /api/experience/cases`
- **MCP**：`memory_experience_record` / `memory_skill_distill` /
  `memory_skill_match` / `memory_skill_render` / `memory_skill_stats`
  （工具数 43 → 48）
- **审计白名单**：`experience_record` / `experience_distill`

### Tests

- 新增 `tests/test_v580_experience.py`（12 项）：案例记录/校验/审计、删除、
  蒸馏落库、重启恢复、无成功案例不蒸馏、匹配/渲染、CLI、REST、MCP 48 工具、
  handler 冒烟。
- 全量 **885 项全部通过**（873 基线 + 12 新增）；文档一致性守卫 PASS。

## [5.7.9] - 2026-09-24


知识图谱自动管道：从「有结构没闭环」到「写入即建图、重启可恢复、接口可查询」。
此前图谱引擎仅存在内存态 + 手工调用；本版本补齐持久化加载、add 自动抽取、
STRICT 隐私隔离与三面查询接口。

### Added

- **自动抽取入图（core/mindforge.py + core/types.py）**：`MemoryConfig` 新增
  `auto_extract_graph`（默认 False）；开启后 `add()` 完成写入即自动调用
  `extract_graph(memory_id=...)`，失败不阻断主流程（try/except + warning）。
- **图谱持久化（modules/knowledge_graph.py）**：`__init__(storage, auto_load=True)`
  自动建表 + 从 knowledge_graph / graph_relations 表重建内存态（重启后实体/关系/
  邻接可用）；同进程 `_processed_memory_ids` 防抖，避免全库增量重复建关系；
  旧库缺表时 `_ensure_tables()` 容错升级。
- **中文实体模式**：technology 补充中文技术栈词，organization 补充中文组织后缀
  （公司/集团/大学/研究院/实验室/工作室/团队/中心），新增 product 类型
  （微信/支付宝/飞书/钉钉/抖音/浏览器/编辑器 等）。
- **STRICT 隐私隔离**：`extract_graph` 对 STRICT 记忆直接跳过（返回
  `skipped: strict_privacy`），隐私记忆永不入图。
- **查询接口**：
  - facade：`graph_stats` / `graph_related`（BFS）/ `graph_path` / `graph_entities`
  - CLI：`graph path --from-name X --to-name Y` 新子命令；`graph extract --memory-id`；
    统一走 facade（此前每次新建空实例导致重启即失）
  - REST：`GET /api/graph/stats`、`GET /api/graph/related?entity=&depth=`、
    `GET /api/graph/path?from=&to=`、`POST /api/graph/extract`
  - MCP：`memory_graph_stats` / `memory_graph_related` / `memory_graph_extract`
    （工具数 40 → 43）
- **审计**：`graph_extract` 加入 ACTION_WHITELIST（不再降级 other），
  单条与批量抽取均写审计。

### Tests

- 新增 `tests/test_v579_graph.py`（15 项）：自动抽取开关/审计、重启持久化恢复、
  防抖、显式抽取、STRICT 跳过、全库增量、BFS 相关与路径、CLI、API、MCP 43 工具、
  handler 冒烟。
- 全量 **873 项全部通过**（858 基线 + 15 新增）；文档一致性守卫 PASS。

## [5.7.8] - 2026-09-24


向量语义检索点亮：可复现评测基线 + 确定性伪向量后端。此前 README 宣称混合检索
但无外部可复现证据，本版本把「宣称」变成「可验证」——固定数据集、固定种子、
四路口径与指标全部落盘。

### Added

- **可复现评测基线（benchmarks/embedding_eval.py，新文件）**：内置 20 条
  中英双语标注查询（锁定，勿改）；四路对比 hybrid（0.6 文本 + 0.4 向量融合）/
  vector / FTS5 / TF-IDF；指标 Recall@5 / MRR@10 / NDCG@10；`--backend` /
  `--seed` / `--limit` / `--json`；同 backend + 同 seed 输出确定一致。
- **确定性伪向量后端（core/embedding.py）**：`FakeBackend`——字符 bigram
  哈希桶 + L2 归一化，同文本同向量、共享词面者相似度高；注册进
  `_BACKEND_REGISTRY`（`create_backend("fake")` 或
  `MINDFORGE_EMBEDDING_BACKEND=fake`），CI/无模型环境可确定性跑通完整
  向量链路；评测基线人人可复现。
- **引擎模型名真实化（core/embedding.py）**：`EmbeddingEngine._try_load`
  成功后以实际后端模型名同步 `_model_name`，`get_embedding_status()`
  返回真实模型（此前固定显示默认模型）。
- **REST API**：新增 `GET /api/embedding/status`（available / model_name /
  dimension / embedding_count）。

### Tests

- 新增 `tests/test_v578_embedding.py`（11 项）：FakeBackend 确定性 / 归一化 /
  维度 / 注册表 / 未知后端报错列可用名；评测基线同 seed 两次结果一致 +
  指标结构合法；FakeBackend 注入后 search 走 vector 融合路由；rebuild 链路；
  无后端降级；API 状态端点；CLI embedding-status 冒烟。
- 全量 **858 项全部通过**（847 基线 + 11 新增）；文档一致性守卫 PASS。

## [5.7.7] - 2026-09-23


Agent 记忆治理 + 冲突自动调和 + 多源连接器框架：Agent 可自主 pin / forget /
加速衰减并显式关闭事实窗口；冲突按重要度与时效自动失效旧一方；连接器框架
统一 json / csv / markdown / file / url 摄取入口，MCP 工具 35 → 40。

### Added

- **Agent 记忆治理（core/storage.py、core/mindforge.py）**：新增 `agent_pin()`
  （pinned=1 + forgetting_score=0 + 可选提升重要度，冻结衰减引擎豁免）、
  `agent_forget()`（软删除移入回收站并记录原因，可 restore 恢复）、
  `boost_forgetting()`（forgetting_score 增量封顶 10，联动遗忘曲线）、
  `expire_memory()`（关闭 valid_to 开放窗口，Bi-temporal 显式失效）。
  四者均经 facade 隐私引擎检查并写入独立审计动作。
- **冲突自动调和（Bi-temporal 版）**：`reconcile_conflicts(memory_ids, auto)`——
  `keep_newer` 自动失效较旧一方、`keep_higher_importance` 自动失效低重要度
  一方（均为关闭有效窗口而非删除），`merge` / `review_needed` 归入
  needs_review 人工确认；`auto=False` 仅报告不执行；写 `conflict_reconcile`
  总账审计。
- **多源连接器框架（modules/connectors.py，新模块）**：`BaseConnector` 契约 +
  `register_connector` / `get_connector` / `list_connectors` 注册表；
  内置 json（复用 import_json）、csv（复用 import_csv）、markdown（按段落摄取）、
  file（按扩展名分派）、url（抓取文本，内置 SSRF 防护拒绝内网/回环地址）五类；
  facade `connector_ingest()` 统一入口并写 `connector_ingest` 审计。
- **CLI 新命令**：`agent-pin`（--importance）、`memory-forget`（--reason）、
  `memory-decay-boost`（增量）、`connector-list`、`connector-ingest`
  （--category/--source-agent）、`conflict-reconcile`（--dry-run/--id/--json）。
- **REST API**：新增 `GET /api/connectors`、`POST /api/agent/forget`
  （id/reason）、`POST /api/conflicts/reconcile`（auto/memory_ids）。
- **MCP**：新增 `memory_agent_pin`、`memory_agent_forget`、
  `memory_agent_decay_boost`、`memory_connector_ingest`、`conflict_reconcile`，
  工具总数 35 → 40（ci.yml 断言同步）。

### Fixed

- **审计动作白名单（core/storage.py）**：补入 `agent_pin` / `agent_forget` /
  `agent_decay_boost` / `conflict_expire` / `conflict_reconcile` /
  `connector_ingest` 六个动作，避免治理与连接器操作被降级为 `other`。

### Tests

- 新增 `tests/test_v577_agent_governance.py`（20 项）：Agent 治理语义
  （pin 冻结衰减 / forget 可恢复 / decay 封顶 / expire 幂等 / 隐私访问控制）、
  冲突调和（keep_higher_importance / keep_newer 自动失效、review_needed、
  auto=False）、连接器（注册表 / json 摄取 / file 分派 / URL SSRF / 未知报错）、
  CLI / MCP / API 三面接通。
- 全量 **847 项全部通过**（827 基线 + 20 新增）；文档一致性守卫 PASS。

## [5.7.6] - 2026-09-22


Bi-temporal 事实时序 + GDPR 合规工具包：事实取代自动失效（而非删除）、
按有效时间 as-of 查询、数据可携 / 被遗忘权三件套，MCP 工具 33 → 35。

### Added

- **Bi-temporal 事实时序（core/storage.py、core/mindforge.py）**：memories 表
  新增 `valid_from` / `valid_to` 列（含旧库自动迁移与 `idx_valid_to` 索引）；
  `add` / `update` 支持有效窗口参数；新增 `valid_at(timestamp)` as-of 查询
  （排除回收站，支持分类与上限）；新增 `supersede()`——关闭旧事实开放窗口
  并保留版本历史，以新事实继承旧字段并建立 `supersedes` 关联，写入审计
  （对齐 Zep/Graphiti 的「事实矛盾自动失效而非删除」实践）。
- **GDPR 合规工具包**：`gdpr_report()`（数据类别/数量/加密状态/可行使权利）、
  `gdpr_export_all()`（memories/versions/links/audit/archived 全量可携导出，
  tags/metadata 反序列化）、`gdpr_erase_all()`（先备份数据库与密钥文件，再
  按外键顺序永久删除全部数据并清理 FTS 与缓存，写入 `gdpr_erase` 审计）。
- **CLI 新命令**：`supersede`、`valid-at`（--ts/--category/--limit）、
  `gdpr-report`（--json）、`gdpr-export-all`、`gdpr-erase`
  （--force/--no-backup）；`add` / `update` / `supersede` 支持
  --valid-from / --valid-to。
- **REST API**：`POST / PUT /api/memories` 支持 valid_from / valid_to；
  新增 `GET /api/valid-at`（ts/limit/category/actor/session），
  非法时间戳返回 400。
- **MCP**：新增 `memory_supersede`、`memory_valid_at`，工具总数 33 → 35。

### Fixed

- **审计动作白名单（core/storage.py）**：补入 `supersede` / `gdpr_erase`，
  此前会因白名单缺失被降级为 `other`，导致取代与擦除操作无精确审计记录。

### Tests

- 新增 `tests/test_v576_bitemporal.py`（18 项）与 `tests/test_v576_gdpr.py`
  （8 项）：schema 迁移 / 旧库补列、as-of 查询、supersede 语义（窗口关闭 /
  继承 / 关联 / 审计 / 加密库）、CLI / MCP / API 三面接通、GDPR 报告 / 导出 /
  擦除（含备份与密钥副本）。
- 全量 **827 项全部通过**（801 基线 + 26 新增）；文档一致性守卫 PASS。

## [5.7.5] - 2026-09-22


发布治理修复：修复 README 重写导致的回归测试失败与官网版本漂移，
版本号真值统一到 5.7.5，文档一致性守卫恢复全绿。

### Fixed

- **README HMAC_XOR 迁移提示回归（README.md）**：v5.7.3 发布前 README 重写
  丢失 `EXPERIMENTAL_HMAC_XOR` 精确标志名与「降级加密」说明，导致
  `tests/test_v557_webhook_sig_export.py::test_readme_has_hmac_xor_migration_notice`
  失败——v5.7.3 实际未全绿。已恢复完整提示（含精确配置标志名与中文说明）。
- **官网版本漂移（website/index.html）**：v5.7.3 发版时官网仍停留在
  v5.7.2 / 751 测试，文档一致性守卫 8 项不一致。现已全部对齐 v5.7.5 与
  最新测试数（JSON-LD、顶栏、hero 徽标、安装示例、开发者板块、更新日志）。
- **README 架构图版本标题缺失（README.md）**：架构图重写后丢失版本标题行，
  一致性守卫架构图断言失配；已恢复 `MindForge v5.7.5` 标题行。
- **版本号兜底同步（cli/main.py、mcp/server.py）**：兜底 `__version__`
  随 core/version.py 真值升到 5.7.5，消除兜底漂移风险。
- **pyproject.toml 版本同步**：`project.version` 升到 5.7.5，与唯一真值一致。

### Tests

- 新增 `tests/test_v575_release_consistency.py`（12 项）：版本真值唯一源、
  README 徽章/架构图/HMAC_XOR 提示、官网版本与测试数、CHANGELOG/官网条目对齐。
- 全量 **801 项全部通过**（789 基线 + 12 新增）；文档一致性守卫 PASS。

## [5.7.3] - 2026-09-20

隐私边界加固 + 加密导出发布：修复 API 与核心层的越权读改写路径，
新增 `export-json` / `import-json` 密码加密传输能力。

### Security（高危修复）

- **INTERNAL 记忆空值越权修复（modules/privacy.py）**：`check_access` 重构为
  「本机无身份调用（CLI/单用户）放行；显式身份（含远程 anonymous）必须与来源
  agent/session 精确匹配，空值不参与匹配」。此前空 `actor`/`session_id` 与
  INTERNAL 级来源恒等，任何调用者可越权读取 INTERNAL 记忆。
- **API 读改写路径 fail-closed（api/server.py）**：已配置 `MINDFORGE_API_KEY` 的
  部署中，未声明调用者回落为 `anonymous`（仅可访问 PUBLIC），不再回落为空身份
  放行隐私记忆；`GET/PUT/DELETE /api/memories/{id}`、`/api/search`、`/api/export`
  全部透传 `actor`/`session_id`，杜绝持 Key 越权改删他人 PRIVATE/STRICT 记忆。
- **2FA 在线穷举防护（modules/privacy.py）**：验证码校验新增失败计数与
  60 秒锁定期（5 次失败触发），防暴力破解；仅内存态、进程重启自动清零。
- **访问日志脱敏（api/server.py）**：`log_message` 剥离 query string 与路径中的
  记忆 ID，搜索词与记忆 ID 不再写入日志。
- **legacy 密钥错误密码锁死修复（core/encryption.py）**：旧版密钥文件（无
  `verify_blob`）输入错误密码不再静默放行并重写密钥文件，避免正确密码被永久
  锁死的可用性事故。
- **rekey 环境变量残留清理（cli/main.py）**：`cmd_rekey` 以 try/finally 包裹，
  确保明文旧密码从环境变量清理。

### Features

- **加密导出/导入（v5.7.3 新增）**：`mindforge export-json --password <pwd>`
  以 AES-256-GCM（PBKDF2-SHA256，600,000 次迭代）加密导出记忆备份；
  `mindforge import-json <file> --password <pwd>` 解密导入。密文不落明文，
  导出文件含版本化 KDF 参数，密码错误时拒绝导入并保留目标库原状。

### Fixed

- **`/api/import` 非 dict 条目崩溃（api/server.py）**：不再抛 AttributeError-500，
  计入 failed 列表继续处理其余条目。

### Tests

- 新增 `tests/test_v573_security.py`（15 项）：INTERNAL 越权、API 写路径身份
  透传、2FA 限速、非 dict 导入等回归覆盖。
- 新增 `tests/test_v573_encrypted_export.py`（6 项）：加密导出格式、密文不可读、
  正确/错误密码、无密码提示、端到端往返。
- 全量测试 **789 项全部通过**（768 基线 + 21 新增）。

## [5.7.2] - 2026-09-18

一轮**安全响应头审计与加固**发布：对 API 全部响应头做系统性审计并落地可执行项，
其余项给出明确结论与依据。不涉及新依赖、不改变对外数据契约（新增响应头属纯增量）。

### Security
- **统一安全响应头（api/server.py）**：所有 JSON 响应新增
  `X-Content-Type-Options: nosniff`（防 MIME 嗅探）、`X-Frame-Options: DENY`（防点击劫持）、
  `Referrer-Policy: no-referrer`（不泄漏来源 URL）。
- **`Cache-Control: no-store`（新增）**：敏感记忆 API 禁止缓存，防止记忆内容落入
  浏览器或中间缓存。
- **HSTS 条件下发（新增）**：服务端启用 TLS（`ssl_certfile`）时自动下发
  `Strict-Transport-Security: max-age=31536000`；纯 HTTP 本地部署不下发，避免浏览器
  强记策略后拒绝明文调试。HTTPS 反向代理部署时建议在代理层配置。
- **API Key 强度校验**：`MINDFORGE_API_KEY` 少于 16 字符时启动告警，并给出
  `secrets.token_urlsafe(32)` 生成建议。
- **SECURITY.md 合规说明**：新增「API Security Baseline」章节（认证/限流/响应头/
  CORS/错误脱敏/TLS 基线）。

### 安全响应头审计结论
| 响应头 | 审计前 | 结论 | 处理 |
|--------|--------|------|------|
| Strict-Transport-Security | 未设置 | HTTPS 部署可加 | TLS 启用时自动下发；反代部署在代理层加 |
| Content-Security-Policy | 未设置 | 纯 API 服务影响低，可选 | 暂不设置（结论记录于 SECURITY.md） |
| X-XSS-Protection | 未设置 | 已被现代浏览器废弃 | 不设置 |
| Cache-Control | 未设置 | 敏感 API 可加 no-store | 已全局下发 `no-store` |

### Tests
- 新增 `tests/test_v572_security.py`（4 项）：响应头齐全性、纯 HTTP 不下发 HSTS、
  TLS 启用时下发 HSTS、类默认开关为 False。
- 全量测试 **765 项全部通过**。

## [5.7.1] - 2026-09-17

### Fixed
- **P1 加密兜底性能去重（core/query.py）**：v5.7.0 引入的加密兜底在主路径 fuzzy_search
  已跑过时二次调用 `search_encrypted_fallback`，加密模式下每次搜索跑两遍全表+逐条解密。
  重构为：加密模式下路 2 fuzzy_search 必然执行，结果直接复用；兜底段只判断本次召回
  是否含加密条目来设置 `approximate` 标记，不再二次扫描。结果构建段对 fuzzy 已回填明文
  的条目跳过重复解密，消除每命中一条加密记忆就多一次 AES-GCM 解密。
- **P2 FTS5 多词召回（core/indexer.py）**：`_escape_fts5_query` 此前把整个 query 包成单短语，
  英文多词（如 "search bug"）必须按顺序出现，召回率低。改为按空白分词后各短语用 `OR` 连接；
  中文无空格仍为单短语查询，行为不变。
- **P2 限流空键死代码（api/server.py）**：`_RateLimiter.check()` 原在 append 后才判断空键
  （此时 times 必非空，清理逻辑永不执行）。改为过滤后立即清理空键——某 IP 历史全部过期时
  删除该键，避免冷 IP 永久驻留字典。
- **P2 请求线程 SQLite 连接泄漏（core/storage.py + api/server.py）**：ThreadingHTTPServer
  每请求新建线程，thread-local 连接靠 GC 回收。新增 `StorageEngine.close_thread_conn()`，
  在 `_process_request_thread` finally 中显式关闭本线程连接，避免长期高并发下连接对象堆积。
- **P3 向量维度不匹配静默跳过（core/storage.py）**：换 embedding 模型后旧嵌入维度不匹配被
  静默跳过，用户无感知。新增一次性 `logger.warning`，提示跳过条数与建议 `rebuild_embeddings()`。

## [5.7.0] - 2026-09-17

### Added
- **P1 加密搜索兜底（方案 A，core/storage.py + core/query.py）**：加密模式下 search 路径对
  `encrypted=1` 条目批量解密后在内存做关键词匹配，结果标记 `approximate: true`；
  CLI JSON 与 `/api/search` 响应同步透传。牺牲性能换正确性：启用加密后关键词/模糊搜索不再 0 命中。
- **记忆健康仪表盘（`StorageEngine.memory_health_dashboard` + `MindForge.memory_health_dashboard`）**：
  一站式健康视图——总记忆数、分类/层级分布、衰减桶、冲突数、加密比例、FTS 一致性、数据库完整性。
- **FTS 一致性自检（`check_fts_consistency`）**：扫描 memories 与 memory_fts 差异
  （孤儿条目/缺失条目），支持 `repair=True` 自动修复；加密模式返回 `fts_enabled=False` 由兜底负责。
- **批量导入进度回调（`MindForge.import_json` 新增 `progress_callback` / `progress_interval`）**：
  每 N 条回调一次 `callback(已处理, 总数)`，便于 CLI 进度条与 API 进度上报；回调异常不阻断导入。
- **`add_drama` 新增 `current_episode` 参数**：修复 `import_dramas_from_json` 因 kwargs 与
  `add_drama`/`add_scene`/`add_character` 签名不符导致导入 100% 失败（drama/scene/character 三条路径）。

### Fixed
- **search-history 端到端修复**：`get_search_history` SQL 引用不存在的 `audit_log.query` 列且全仓库无写入
  路径；新增 `record_search`（audit action='search'）+ ACTION_WHITELIST 扩展 + SQL 按查询词聚合，
  `mf.search()` 后 `mf.search_history()` 正常返回。
- **复习系统**：`complete_review` 更新后缓存失效（补 `_memory_cache.invalidate`）；
  `list_due_reviews` 排除 TTL 过期记忆；`integrator.py` 补 `logging` import。
- **静默异常审计（P2）**：storage.py 15 处、mindforge.py 10 处、modules 层 13 处
  `except...pass` 升级为 `logger.warning` 或加说明注释（缓存/OSError 类统一降级日志）。
- **docstring 版本漂移（P2）**：17 个模块头部与类 docstring 移除旧版本号引用，
  历史性逐函数注解（如 `# v5.6.2 安全修复`）保留。
- **`bulk_update_memory_fields` 白名单扩展（P2）**：6 → 16 字段
  （importance/privacy/layer/memory_type/starred/pinned/expires_at/access_count/source_agent/source_session），
  值归一化（枚举取 .value、starred/pinned 转 0/1、expires_at 转 float）；
  category/tags 仍走 batch_update/update_memory 的 FTS 同步路径（刻意设计，避免索引漂移）。

### Security
- **API 统一参数校验层**：`_sanitize_category`/`_validate_tags`/`_validate_importance`/
  `_validate_starred`/`_validate_source_agent`，接入 POST /api/memories、POST /api/import、PUT /api/memories/{id}。
- **分级限流**：读 100 req/60s、写 30 req/60s、批量导入 10 req/60s（per IP，IPv6 /64 归一化）。
- **审计完整性**：batch_update 审计记录完整 ID 列表（上限 100）+ total_ids/ids_audited + 超限 sha256。
- **错误信息脱敏**：全端点确认 500 走通用响应，异常路径不泄露文件路径/SQL/堆栈。

### Changed
- **API 路由文档（P2）**：server.py docstring 补充完整路由表（方法/路径/说明/分发位置/认证/限流）。
- **CHANGELOG 归档**：v5.6.7 及更早归入「历史版本」折叠区，首页仅展示最近 3 个版本。

### Maintenance
- **v6.py 占位实现审查**：保留（接口预留 + `NotImplementedError` 快速失败设计，不启用新行为）。
- **CI**：测试 job 增加 pytest-cov 覆盖率输出；新增实验性 type-check job（mypy，不阻断）。
- **benchmarks/generate_report.py**：`build()` 拆分（458 → 各 `_section_*` 渲染函数）。

### Tests
- 新增 `tests/test_v570_encrypted_fallback.py`（10 例）、`tests/test_v570_coverage_expansion.py`
  （42 例）、`tests/test_v570_drama_and_utils.py`（34 例）：短剧全生命周期、四模块冒烟、
  storage/mindforge 方法三态、多 Agent、FTS 一致性自检与修复、健康仪表盘、导入进度回调。
- 全量测试 751 项全部通过；行覆盖率总体 58% → 66%（core/storage 51%→66%、
  mindforge 49% 保持不变）。方法级"被测试引用"覆盖率 storage 112→191/224（85%）、
  mindforge 115→168/232（72%），核心模块未测公开方法 219→99（<100，达成计划目标）。

## [5.6.9] - 2026-09-16

一轮**全文检索（FTS）同步**缺陷修复：批量更新与自动过期两条路径此前会改写
`category` / `tags`（均为 FTS 索引列）却不同步 `memory_fts` 表，导致搜索结果
滞后；另对若干低风险项做了加固。不涉及新依赖、不改变对外数据契约。

### Fixed
- **P2 `batch_update()` 缺 FTS 同步（core/storage.py）**：批量更新可改写 `category` 与 `tags`
  （均为 `memory_fts` 索引列），但原实现只在 UPDATE 后 commit，未同步 FTS 索引。
  通过 `batch_update` 改分类/标签后，全文搜索结果不会立即反映变化。
  现于 UPDATE 之后、commit 之前，按与 `update()` 一致的「先 `delete` 旧条目、再以新值
  重新插入」逻辑同步 `memory_fts`；仅当涉及 FTS 列且未启用加密时触发。
- **P3 `get()` 自动过期路径缺 FTS 同步（core/storage.py）**：TTL 过期将 `category` 置为
  `'trash'` 时未同步 FTS。实际影响低（搜索经 `WHERE category != 'trash'` 过滤，过期记忆本
  就不会出现在结果里），但会在 FTS 索引中留下无用条目。现已在置 trash 后同步 `memory_fts`，
  与 `update()` 行为对齐。
- **低优先级加固：URL 导入器未做标准化 XSS 清洗（cli/main.py `cmd_import_url`）**：原实现仅做
  基础 HTML 标签剥离，未调用存储层统一的 `_sanitize_html`。现于标签剥离后再过一遍
  `_sanitize_html`，额外清掉 `<script>` 等标签内的残留脚本文本（纵深防御，风险低，内容仍截断至 5000 字符）。
- **低优先级加固：event_bus urllib 降级路径无重试/退避（modules/event_bus.py）**：`requests`
  不可用时降级到 urllib 仅单次尝试、无退避，而 `requests` 路径有 3 次指数退避。现已为 urllib
  路径补齐与 `requests` 一致的重试次数、指数退避，并对 `timeout` 元组做标量兜底。

### Tests
- `tests/test_v568_fixes.py` 的版本期望值由 `5.6.8` 升至 `5.6.9`，随本轮发版同步。

- **`tests/test_v547_fixes.py` 从「打印脚本」重写为可收集的测试用例（10 用例 / 8 子测试）**：
  该文件此前 0 个 `test_` 函数、0 个 `assert`、无 `__main__` 块，且 CI 从不调用它，
  导致 v5.4.7 的三处修复（`get_embedding_status()` 计数回退、FTS5 特殊字符转义、
  `vector_search(query_vector=...)` 回退路径）长期处于**零回归保护**状态。
  现改为标准 `unittest`，由 `pytest tests/` 正常收集执行，并已用变异测试验证其确实能捕获回归。
  全量测试数由 653 升至 **663**。

### Changed
- **CI 工具数断言由松阈值改为精确值（.github/workflows/ci.yml）**：原 `assert len(tools) >= 30`
  与官网/README 对外宣称的 33 个工具不符，误删 3 个工具 CI 也不会报警。现改为
  `assert len(tools) == 33`，让 MCP 工具数量回归可被守护。
- **官网测试数同步为实际值（website/index.html）**：对外展示的 650 更新为 663（5 处），
  与实际收集数一致。

### Removed
- **`.dsh_ref/`（15 个文件）从版本库移除并加入 `.gitignore`**：该目录为 DSH/Cordis 插件参考
  脚手架（`ref-events` / `ref-tool` / `ref-webui` 各含 README / `cordis.patch.yml` /
  `package.json` / `src/index.ts` / `tsconfig.json`），属临时产物，与已忽略的 `dsh-mindforge/`
  性质一致，不应随 Python 源码仓库分发。

## [5.6.8] - 2026-09-14

一轮**命令入口可用性**缺陷修复：3 个 CLI 命令（`init` / `rekey` / `backup-restore`）与 3 个适配器
此前因「越界相对导入」与「未定义名称」在调用时**必然崩溃**，本轮全部修复。另修复 POSIX 下恢复
加密备份的 NameError（兼具安全影响），并收敛若干残留的版本号硬编码。收尾阶段又清理了
`core/mindforge.py` 里 10 处「恒抛异常再兜底」的相对导入死代码，并把官网同步到 v5.6.8。
不涉及新依赖、不改变对外数据契约。

### Fixed
- **P0 `init` 加密模式必然 NameError（cli/main.py）**：`cmd_init` 读取 `os.environ["MINDFORGE_PASSWORD"]`
  但模块顶层从未 `import os`（仅个别函数内有局部导入），因此默认的加密初始化
  `MindForge init` 一进入密码分支就抛 `NameError: name 'os' is not defined`——新手第一步即失败。
  已补模块级 `import os`。
- **P0 `rekey` 命令三重崩溃（cli/main.py）**：该命令此前**任何情况下都不可用**，三个独立缺陷叠加：
  ① `from ..core.encryption import ...` 越界相对导入（`core` 已是顶层包）直接抛 `ImportError`；
  ② 调用从未定义的 `_build_config(args)` 抛 `NameError`；③ 函数体内 `import os` 使 `os` 成为
  本函数局部名，导致前面的 `os.environ.get(...)` 抛 `UnboundLocalError`。现改为绝对导入、
  复用与 `_get_memory` 一致的配置构造、移除局部导入。
- **P0 `backup-restore` 越界相对导入（cli/main.py）**：`from ..core.mindforge` / `from ..core.types`
  在函数被调用时才求值，导致灾备恢复命令完全不可用。`MindForge` / `MemoryConfig` 已在模块顶部导入，
  直接删除这两行重复且越界的导入。
- **P1 POSIX 恢复加密备份 NameError + 密钥权限未收紧（core/mindforge.py）**：`restore_backup()`
  在非 Windows 平台执行 `os.chmod(target_key, 0o600)` 时缺少 `import os`，既让恢复流程在 Linux/macOS
  必然失败，又使刚还原的密钥文件以默认（可能组/其他可读）权限落盘。已补齐导入，与
  `create_backup` 的 0600 收紧逻辑对齐。
- **P1 三个适配器全部方法不可用（adapters/）**：`claude_adapter` / `generic_api` / `openclaw_adapter`
  中的 `from ..core` / `from ..modules.*` 均为越界相对导入且**无 try/except 兜底**（`core/mindforge.py`
  的同名写法有兜底，故未暴露），任何调用都抛 `ImportError: attempted relative import beyond top-level package`。
  现统一改为与 `modules/*`、`core/*` 一致的绝对导入。
- **P2 混合检索大小写保留分支恒等（modules/hybrid_search.py）**：`new_parts[idx] = s if chunk.isupper() else s`
  两个分支相同，全大写原词被替换为小写同义词，大小写保留逻辑形同虚设。改为 `s.upper() if chunk.isupper() else s`。
- **P2 版本号硬编码漂移（modules/event_bus.py、cli/main.py、adapters/openclaw_adapter.py）**：
  webhook payload 与 `User-Agent` 长期硬编码 `5.4.9`、`export-json` 输出写死 `5.1.5`、
  OpenClaw 适配器上报 `5.0.1`、URL 导入器的 `User-Agent` 停在 `MindForge/5.4`。改为引用唯一真值
  `core/version.py`（adapter/event_bus 新增 `from core.version import __version__`）。
- **P3 `cmd_backup` 重复定义（cli/main.py）**：模块级存在两份 `cmd_backup`（旧简版被后定义的
  v5.6.0 版本静默遮蔽），删除已失效的旧定义；同时移除 `_main_dispatch` 分发表中重复的
  `"restore"` / `"backup"` 键。
- **P3 `cmd_agent_purge` 无效条件分支（cli/main.py）**：`c(..., "bold" if not dry_run else "bold")`
  两个分支取值相同，简化为 `"bold"`。
- **P3 死代码：`core/mindforge.py` 10 处「try 相对导入 → except 绝对导入」（core/mindforge.py）**：
  `from ..modules.*` 写在 `try` 首分支，因 `core` 已是顶层包而**恒抛** `ImportError`，于是 10 条
  懒加载路径（记忆演化、多 Agent、联邦 ACL、共享冲突、联邦网络、意图路由、冲突检测、技能抽取、
  混合检索、会话焦点）每次首次访问都要靠抛异常改走 `except` 兜底。功能虽被兜住，但属异常驱动的
  控制流，且会掩盖模块内部真实的 ImportError。现全部折叠为直接绝对导入，10 条路径对外行为不变。

### Docs
- **官网未随 v5.6.7 / v5.6.8 发版同步（website/index.html）**：品牌徽标、hero 徽标、JSON-LD 的
  `softwareVersion`、安装示例输出、开发者板块文案、首页统计数字与更新日志均仍停留在 v5.6.6，
  测试用例数也还是 608。现同步至 v5.6.8，补齐 v5.6.7 / v5.6.8 两条更新日志，测试用例数更新为 650。

### Tests
- 新增 `tests/test_v568_fixes.py`（27 项）：`init`/`rekey`/`backup-restore` 三条命令的**真实子进程端到端**回归
  （这 3 条命令此前 100% 崩溃，纯静态扫描抓不到）、`restore_backup` 作用域内 `import os` 校验、
  适配器导入、event_bus / openclaw 版本号取自真值、**全仓库 AST 越界相对导入扫描**、
  CLI 分发表重复键与「引用了未定义命令函数」AST 校验、模块级重复定义校验、
  以及 hybrid_search 大小写保留的行为断言。测试套件由 623 项增至 **650 项，全部通过**。
  注：越界相对导入扫描早前只覆盖 4 个显式列出的文件，因此漏掉了 `core/mindforge.py` 的 10 处
  兜底写法；本轮改为遍历全仓库 `.py` 并按语法树（`ImportFrom.level >= 2`）判定，避免再次漏检。


<details>
<summary><b>历史版本（v5.6.7 及更早）</b></summary>

## [5.6.7] - 2026-09-14

一轮针对公开审查发现（P1×2 / P2×5 / P3×4，共 11 项）的安全与健壮性加固，不涉及新依赖、不改变对外数据契约。

### Security
- **P2-02 `/api/health` 未认证信息泄露（api/server.py）**：该端点在 `do_GET` 分发时被排除在鉴权之外，此前一旦配置了 `MINDFORGE_API_KEY` 反而会把 `health_check()` 的完整负载（`total_memories`、`db_size_bytes`、缺失索引名、`recommendations` 等）返回给任意未认证调用者。现无论是否配置 API Key，公开健康端点一律只回最小化 `status`，详细诊断走已认证端点。
- **P2-04 `/api/tags` 标签未消毒（api/server.py）**：逗号分隔 fallback 与 JSON 两条解析路径都可能带回非字符串 / 含控制字符 / 超长的标签。新增 `_sanitize_tag()`：统一转字符串、去除首尾空白、剥离 ASCII 控制字符、截断到 64 字符后再计数聚合，异常标签不再进入 JSON 响应。
- **P3-03 未捕获异常回溯泄露内部路径（api/server.py）**：四处 `logger.exception("API error")` 会把含绝对路径的完整回溯写入常规日志。改为 `_log_unhandled_api_error(e)`：常规级别仅记异常类型名，完整回溯降级到 DEBUG 级按需输出；HTTP 响应始终是通用 `Internal server error`。
- **P3-07 MCP 工具错误响应含异常详情（mcp/server.py）**：`h_memory_add` 的 `ValueError` 处理直接把 `str(e)` 回给客户端，可能夹带存储层绝对路径。新增 `_safe_error_msg()`：抹平 Windows/POSIX 路径为 `<path>` 并截断到 200 字符。
- **P2-09 MCP 认证信任模型加固（mcp/server.py）**：MCP 走 stdio、传输层不认证对端，此前无密钥时只告警放行。新增受管/CI fail-closed 开关 `MINDFORGE_MCP_REQUIRE_AUTH`：置真且无密钥时拒绝启动（退出码 2）；并把信任模型与安全建议写清在告警文本里。
- **P2-11 cryptography 依赖 CVE 核查（requirements.txt）**：核对 2026 公告——`cryptography==50.0.1` 为当前最新版且高于 `CVE-2026-69249`（区间止于 48.0.0，49.0.0 修复）等公告的修复版本线，不受未修复 CVE 影响；已在锁定文件中记录核查结论与下次 `pip-audit` 复核要求。

### Fixed
- **P1-01 版本号兜底漂移（cli/main.py、mcp/server.py）**：两处最后兜底 `__version__` 仍硬编码过期的 `5.6.1`（真值为 `core/version.py`）。随本轮发版同步为 `5.6.7`，并注明必须与 `core/version.py` 一起更新。
- **P1-08 2FA 会话计时语义不清（modules/privacy.py）**：澄清并注释 `time.monotonic()` 的选择——monotonic 不受墙上时钟回拨/NTP 校正影响，可防止通过调慢系统时间延长已授予的验证窗口；会话表仅存内存、进程重启即失效，缺省 `0` 在 monotonic 基准下恒判过期。行为不变，仅补注释消除歧义。
- **P2-13 `_detect_disk_type` 类变量竞态（core/storage.py）**：读-改-写缓存未加锁，多线程下会重复探测并竞争回写。改为双检锁定（新增类级 `_disk_type_lock`），探测逻辑抽入 `_measure_disk_type()` 保持临界区精简，磁盘探测只做一次。
- **P3-05 联邦队列操作缺锁（modules/federated.py）**：`receive_memory` 入队、`accept_incoming` 出队与 `federated_search` 出队未与 `_fed_lock` 协同，并发可越过容量上限或触发越界。将容量检查+入队、空队列检查+出队统一收敛到 `_fed_lock` 临界区原子完成（出队越界返回 None）。
- **P3-10 `accept_incoming` 空内容静默丢弃（modules/federated.py）**：空 / 非字符串内容与入库异常此前被 `return None` 静默吞掉，条目无声消失。现显式 `logger.warning` 记录丢弃/失败原因，并把对端传来的非列表 `tags` 归一为列表，避免 `TypeError` 掩盖问题。


## [5.6.6] - 2026-09-13

修复一轮针对加密库与联邦并发的遗留问题（P2×1 / P3×2），其中加密跨进程搜索为 v5.5.7 起的遗留缺陷。

### Fixed
- **P2 加密记忆跨进程搜索 0 命中（v5.5.7 遗留，core/storage.py、core/query.py）**：加密库磁盘 `content` 列为空，且 FTS5 刻意不落明文以保持静态加密，导致进程重启后 TF-IDF 水合（`get_indexable_documents` 用 `WHERE encrypted=0` 排除了加密条目）与 fuzzy 逐行比对全部对加密记忆失效，`query.py` 结果构建处的解密因此成为永不触发的死路径。现新增 `_plaintext_for_index()`：水合与 `fuzzy_search`/`find_similar`/`check_duplicates` 在内存中逐条解密后再参与索引与打分，单条密文损坏只跳过该条、不中断整体检索。**安全边界不变**：解密明文仅驻留进程内存（运行期本就持有密钥与明文），绝不写回磁盘或 FTS5，磁盘 `content` 列仍为空，静态加密不被削弱。
- **P3 联邦共享字典并发竞态（modules/federated.py）**：`purge_expired_shared_memories()` 此前遍历并 pop `shared_memories` 未持锁，与重放校验/`share_memory`/`get_shared_memories`/`revoke_share` 并发时可能触发 `dictionary changed size during iteration` 或读写互相覆盖。现上述四个方法对共享字典的访问统一在既有 `_fed_lock` 临界区内完成（purge 快照+删除、get 快照、share 写入、revoke 检查+删除原子化）；非重入锁，节流清理均在加锁前调用，无嵌套死锁。新增 8 线程并发回归。
- **P3 版本号 docstring 漂移（core/storage.py）**：文件头版本由过期的 v5.6.1 同步为 v5.6.6（运行时版本真值仍以 `core/version.py` 为准）。

### Tests
- 新增 `tests/test_v566_encrypted_search.py`（7 项）：加密库“重启”后 `get_indexable_documents` 内存解密且磁盘明文为空、全新 QueryEngine 关键词（TF-IDF 水合）命中、fuzzy 命中、`find_similar`/`check_duplicates` 可见加密记忆、坏密文跳过不炸、联邦共享字典 8 线程并发无竞态且数据一致。


## [5.6.5] - 2026-09-13

第三轮安全与健壮性加固（共 24 项：P0×3 / P1×7 / P2×8 / P3×6）。本轮在不引入新依赖的前提下，把联邦跨节点信任从对称 HMAC 升级为真正的非对称签名，并补齐重放防护、计数落库持久性、内存结构上限与入口层一致性。

### Security (P0 — 必修)
- **#1 联邦签名升级为 Ed25519 非对称签名（modules/federated.py）**：此前 HMAC-SHA256 要求双方共享同一对称密钥，任一方泄露即可伪造对方全部消息。新增模块级 `generate_keypair()`（Ed25519，urlsafe-base64 无填充 seed/public key）；`FederatedMemory` 支持 `local_private_key`/`local_public_key`（未给则生成一次性密钥对）并暴露 `local_public_key`；`register_peer` 推荐传对端 `public_key`。配了公钥即走 Ed25519 验签（捕获 InvalidSignature/ValueError），仅有 shared_secret 时回退 HMAC 以向后兼容，两者皆无 fail-closed。`FederatedPeer.to_dict()` 导出公钥但永不导出 shared_secret。
- **#2 联邦通信增加重放攻击防护（modules/federated.py）**：新增 `sign_payload()`，在被签名载荷中注入 `_ts`（墙上时钟，跨节点必须用绝对时间）与 `_mid`（nonce）。`receive_memory` 增加 `_replay_check`：签名通道强制时间戳有效（偏差窗口 `federated_allowed_skew_seconds` 默认 300s）、nonce 去重（`_seen_nonces`，容量上限 `federated_replay_max_nonces` 默认 100000，满则拒收防止内存打满，加锁并按窗口清理），截获的合法消息无法二次重放。
- **#3 访问计数先 commit 成功后才扣减挂账（core/storage.py `_flush_access_locked`）**：此前先从 `_access_pending` pop 再 `commit()`，commit 失败（磁盘满/锁超时）这批计数永久丢失。改为 UPDATE+commit 成功后才做差额扣减；失败记录 error 并完整保留挂账等下轮重试。

### Security (P1)
- **#4 `_access_last_flush` 定期回收（core/storage.py）**：新增 `_maybe_prune_access_locked()`，在挂账更新/全量刷盘成功后按阈值回收久未访问且无挂账的 id（间隔 1h），删除/过期路径同步清理，字典不再随记忆总量线性增长。
- **#5 IndexEngine 内存结构加上限（core/indexer.py）**：`_doc_texts` / 稀疏 `vectors` / 倒排链三者默认上限 `DEFAULT_MAX_DOCS=100000`（构造参数 `max_docs`，可用 `MINDFORGE_INDEX_MAX_DOCS` 覆盖，<=0 不限），超限按插入顺序近似 LRU 从三处一致淘汰（`evicted_count` 可观测）。多路召回中被淘汰文档仍由 SQLite FTS5/fuzzy 覆盖，最终召回不损失。
- **#6 auto_archive 失败不再静默吞掉（core/storage.py，用户原标 modules/evolution.py，实际实现位于 StorageEngine.auto_archive）**：循环异常改为收集 `failed`/`failed_ids` 并 `logger.error`，返回值暴露失败计数，磁盘满/锁超时不再被掩盖。
- **#7 过期 Privacy grants 定期清理（modules/privacy.py）**：新增 `purge_expired_grants()`（内存字典 + `DELETE FROM access_grants`）与节流 `_maybe_purge_expired_grants()`；grant/revoke/check 全部在 `_grants_lock` 内执行，check 遍历前 copy。
- **#8 Web UI 非法 Content-Length 不再崩溃（cli/main.py）**：非数值或负值返回 400 而非抛 ValueError 导致裸 500/线程退出。
- **#9 X-Agent-Id 默认不可伪造（api/server.py）**：新增 `_client_identity_trusted()`——无 `MINDFORGE_API_KEY` 时绝不信任客户端自报身份；还需显式 `MINDFORGE_TRUST_AGENT_HEADER=1` 才接受 `X-Agent-Id`/`agent`（适用于可信网关注入）。默认忽略自报身份、回落到服务端固定 `MINDFORGE_AGENT_ID`，杜绝冒充其他 Agent 绕过隐私隔离。完整端到端身份联邦仍属 v6.0。
- **#10 过期共享记录自动清理（modules/federated.py）**：新增 `purge_expired_shared_memories()` 与节流 `_maybe_purge_shared()`（`shared_purge_interval` 默认 300s），share/get/stats 路径触发；get_shared_memories 同步过滤过期。

### Robustness (P2)
- **#11 fuzzy_search 改游标惰性反序列化（core/storage.py）**：不再 `fetchall()` 后对全表构造完整对象列表，逐条游标打分，降低万条以上内存峰值。
- **#12 vector_search 分块流式 + 全局有界最小堆（core/storage.py）**：按 2048 行分块读取/反序列化，heapq 只保留 top_k*2 候选，消除约 10 万条 ~150MB 的瞬时峰值；有引擎走批量余弦，无引擎走 float32 fallback，排序语义不变（scan_limit=100000）。
- **#13 MemoryCache 锁（核验项）**：v5.6.2 已为 MemoryCache 配置 `threading.Lock`，get/set/invalidate/clear/stats 全部持锁，临界区为 O(1) 字典操作，不构成实质瓶颈；保留单一锁以确保正确性，8 线程并发正确性用例持续守护，故本轮不强行分片。
- **#14 备份文件自动轮转（core/storage.py）**：`create_backup(..., auto_rotate=True, keep_count=10)` 在备份成功后自动调用 `delete_old_backups`，返回新增 `rotated`；Path 版 `backup()` 同样自动轮转。
- **#15 CORS 头条件下发（api/server.py）**：`Access-Control-Allow-Methods/Allow-Headers` 仅在配置了 `Access-Control-Allow-Origin` 时才下发。
- **#16 根路径不再枚举端点（api/server.py）**：`/` 仅返回 name/version/health，未认证时不泄露完整 API 列表。
- **#17 MCP 认证状态线程安全（mcp/server.py）**：删除裸全局 bool，新增加锁的 `_AuthState`（reset/login/is_authed/authorize），读改写在锁内原子完成；空闲计时改用 `time.monotonic()`。
- **#18 入口默认数据库路径统一（新增 core/paths.py）**：CLI 与 MCP 默认库统一为 `~/.MindForge/data/store/memory.db`（可被 `MINDFORGE_DB_PATH` 覆盖），消除此前 CLI 用 cwd 相对 `./data/memory.db`、MCP 用用户目录导致的“不同入口看不到同一数据”。库级 StorageEngine/MemoryConfig 默认保持 `./data/memory.db` 不变。

### Code Quality (P3)
- **#19 `_safe_path` 单点实现（核验项）**：`core/mindforge.py` 的 `_safe_path` 已是对 `core.storage._safe_path` 的委托封装，不存在两份重复实现，新增回归锁定该委托关系。
- **#20 磁盘探测降量并缓存（核验项）**：探测写入已由 5MB 降至 `_probe_bytes = 1024*1024`（1MB），且有 `HardwareProfiler._cached_disk_type` 进程级缓存，仅每进程探测一次；新增回归锁定。
- **#21 Web UI 线程化优雅关闭（cli/main.py）**：改用 `ThreadingMixIn + HTTPServer`（`daemon_threads=True`、`allow_reuse_address=True`），KeyboardInterrupt 走优雅关闭，限流表加锁。
- **#22 /api/health 存储异常返回 503（api/server.py）**：区分“服务不可用（下游存储故障）”与通用 500。
- **#23 进程内间隔计时改用 monotonic**：`_RateLimiter`、MemoryCache TTL、Web 限流窗口、MCP 空闲计时、2FA 内存会话窗口改用 `time.monotonic()`，避免系统时钟回拨导致 TTL 逻辑异常；跨节点/持久化的绝对时间戳（created_at/expires_at/last_accessed_at、联邦 `_ts`、持久 grant/token 时间）保持 `time.time()` 不变。
- **#24 依赖策略（核验项）**：`requirements.txt` 精确锁定（供确定性安装/pip-audit）与 `pyproject.toml` 范围约束（含上界供应链护栏）是刻意分层；新增回归自动校验锁定版本落在声明范围内，防止二者漂移。

### Tests
- 新增 `tests/test_v565_security.py`（31 用例）：Ed25519 往返/篡改与乱签名拒绝/nonce 去重/不同消息可各过/超窗时间戳拒绝/签名通道强制信封/HMAC 旧链路兼容；访问计数 commit 失败保留挂账并补刷；last_flush 回收；IndexEngine LRU 三处一致淘汰与 0 不限；auto_archive 成功/失败计数；过期授权内存+DB 双清；共享过期清理；X-Agent-Id 三态信任；向量分块召回最佳匹配；备份轮转；CORS 条件下发；MCP `_AuthState` 状态机；默认路径统一（env/home/MCP 委托）；`_safe_path` 单点委托、磁盘探测 1MB+缓存、依赖锁与范围一致。
- 适配 2 个既有测试到加固后的时间基/认证持有者：`tests/test_v562_p2_fixes.py`（限流清理用 monotonic 种子）、`tests/test_v563_entry_coverage.py`（MCP 过期用负阈值触发，不再依赖已删除的全局时间戳）。

## [5.6.4] - 2026-09-13

### Performance
- **向量索引稀疏化 + 倒排链**：`core/indexer.py` 的 `VectorIndex` 此前把每篇文档向量稠密化到词表大小（中文 bigram 词表随语料涨到上万维），单次搜索退化为 O(N×V) 全表稠密点积（N=文档数、V=词表大小，二者随语料同时增长），3,000 条记忆的混合搜索延迟达 ~0.9s。改为向量稀疏 dict 存储，并维护维度 → {doc_id: 权重} 的倒排链 `_postings`，查询只累加共享非零维候选；覆盖写入先清旧链，稠密 list/tuple 输入继续兼容。优化前/后同机各 3 次独立运行取中位数（N=3,000）：混合检索 654ms→11ms（约 59×），1,000 条后延迟基本不随数据量增长。
- **fuzzy_search difflib 剪枝**：`core/storage.py` 模糊搜索此前全表 `SELECT *` 后对每条记忆的完整内容运行 `difflib.SequenceMatcher`。新增零成本字符门槛剪枝：长文本（n > max(2m,12)）与查询无共享 bigram 且共享单字不足 4 个时跳过 SequenceMatcher（数学上相似度不可能超过 0.4 阈值）；短文本与标签路径保留原逻辑，打分、高亮与阈值语义不变。3,000 条模糊检索中位数 514ms→432ms。
- **读路径缓存真正接入（修复 v5.5.5 死代码）**：`MemoryCache`（v5.5.5 建立、v5.6.2 加锁）此前从未被任何读路径使用，`get_memory` 每次都 SQL 查询 + 行反序列化。现读请求先查缓存（带 30s TTL 兜底），命中跳过 SQL；update/delete/restore/bulk_update/merge 等写路径主动失效。
- **访问计数写库节流**：此前每次 `get` 都执行 `UPDATE memories SET access_count=access_count+1 ... COMMIT`（读路径写放大、闪存磨损、与写事务互斥）。改为进程内挂账，距上次落库超过 60s 才单事务批量累加；most_accessed/recently_accessed/merge/衰减评分/自动分层/reinforce/去重等消费访问统计的入口在读取前主动刷盘，close 兜底刷盘；崩溃最多丢失一个窗口的启发式计数，语义契约（排序、合并相加、阈值筛选）保持不变；挂账与刷盘由 RLock 保护并采用 swap 字典刷盘，杜绝并发计数丢失与双写。热读（缓存命中）p50 0.71ms→0.0044ms（约 160×），冷读/写入/更新/删除在噪声范围内无回归。

### Tests
- 新增 `tests/test_v563_perf_fixes.py`（16 用例）：覆盖稀疏向量打分与稠密数学一致、覆盖写不残留旧倒排链、删除链维护、稠密输入兼容、IndexEngine 端到端排序、fuzzy 长文本剪枝不丢精确/近似命中、读缓存命中与写后失效、访问计数节流与 close 精确刷盘、并发 get 与批量刷盘交错下计数精确无丢失。全部 570 项测试通过。

### Tooling
- 新增 `benchmarks/perf_benchmark.py`：12 阶段可复跑性能基准（增删改查/分页/搜索延迟曲线/加密/AES-GCM 原语吞吐/备份恢复/8 线程并发正确性/RSS），结果写入 `benchmarks/results/perf_results.json`，支持 `MF_BENCH_N` 缩放规模。
- 新增 `benchmarks/generate_report.py`：汇总基准、pytest JUnit 与覆盖率数据，自动生成含图表的中文 PDF 测试与性能报告。
## [5.6.3] - 2026-09-13

### Security (P0 — 必修)
- **联邦签名密钥模型修复（#1）**：HMAC 密钥从 `public_key` 改为 `shared_secret`（公钥公开，用它做 HMAC 任何人可伪造签名）。`register_peer()` 新增 `shared_secret` / `public_key` 参数；无密钥节点 fail-closed 拒绝签名与验签并记录 WARNING。
- **共享冲突 LWW 数据丢失修复（#2）**：v5.4.4 回归——200 字符 `content_preview` 覆盖完整内容导致永久丢数据。现在快照缺完整 `content`（仅 preview）时拒绝自动解决，保持冲突 open 交由人工/重新同步。
- **rekey 全局引擎切换原子化（#3）**：`rekey_engine()` 在 `_init_lock` 内原子更新 key 文件与 `_global_engine`，消除多线程 rekey 的不一致窗口；`get_engine()` 改为锁内读取。
- **存储层限流器线程安全（#4）**：`_RateLimiter` 增加 `threading.Lock()`，修复多线程并发 `RuntimeError: dictionary changed size during iteration`。

### Security (P1)
- **backup() key_file 路径包含性校验（#5）**：除 `_safe_path` 外，追加「key_file 必须在项目根目录内」校验（默认拒绝打包 `~/.ssh/id_rsa` 等系统文件），可用 `MINDFORGE_ALLOW_EXTERNAL_KEY_FILE=1` 显式放行。
- **decrypt_content 绑定加密参数（#6）**：重建 `EncryptedBlob` 时补齐 `kdf_params`，保留密文级 KDF 参数版本化能力，rekey 中途失败回滚不完整时旧密文仍可按旧参数解密。
- **EmbeddingEngine 单例失败重试（#7）**：初始化失败时重置 `_instance`，后续实例化可重试，不再静默复用半初始化实例。
- **内容长度限制统一（#8）**：删除 `update_memory` 本地 50000 字符影子常量，统一走模块级 `MAX_CONTENT_LEN`（1MB），消除「能创建却永远无法更新」的不一致。
- **Webhook SSRF 深度防护（#9）**：注册与投递双阶段校验；支持非规范 IPv4 写法（127.1 / 0x7f000001 等）、DNS 全量解析（防 rebinding）、拒绝内网/链路本地/回环/组播；投递禁止跟随 3xx 跳转（防 302 → 169.254.169.254）。
- **grant_access 权限校验（#10）**：`granted_by` 必须是记忆所有者，非所有者拒绝授权 PRIVATE/STRICT 记忆。
- **evolution.consolidate 原子化（#11）**：双次 `update_memory` 合并为单次调用，消除中途崩溃导致的 layer/consolidation_count 不一致。
- **API 默认 fail-closed（#12）**：`MINDFORGE_ALLOW_NOAUTH` 默认 `"0"`；未设 `MINDFORGE_API_KEY` 时非 localhost 绑定直接拒绝启动（`SecurityError`）。
- **Web UI 模式安全加固（#13）**：Basic Auth（`MINDFORGE_API_KEY`）、请求体上限 10MB、速率限制 60 req/min、路径穿越拦截，且不再改变全局 cwd。

### Security (P2)
- **404 响应脱敏（#14）**：不再回显请求路径，统一返回 `{"error": "Not found"}`。
- **IPv6 限流 key 归一化（#15）**：IPv6 按 /64 子网前缀计数，堵住临时地址绕过。
- **MCP 认证过期（#16）**：30 分钟无活动自动登出（`_AUTH_IDLE_TIMEOUT`），不再永久 `_authenticated=True`。
- **MCP Content-Length 强校验（#17）**：缺失/≤0/非数值/超 10MB 一律拒绝；stdin EOF 直接退出，不再空转（修复此前 EOF 触发 100% CPU 死循环）。
- **CLI 全局 cwd 修复（#18）**：Web UI 通过 `directory=` 参数定位静态目录，不再 `os.chdir(web_dir)`。
- **generic_api 必需字段校验 + 异常脱敏（#19）**：`_require` 统一校验必需字段（`memory.add/get/update/delete`、`graph.related`），未预期异常返回脱敏 `Internal error`。
- **凭据防进程列表泄露（#20）**：`baidu_push.py` 与 `rekey` 命令支持环境变量/交互式不回显输入，CLI 参数使用时打印明确告警。
- **MemoryCache 线程安全（#21）**：LRU 缓存增 `threading.Lock()`。
- **_safe_json_loads 签名统一（#22）**：模块级函数新增 `default` 参数，与 `StorageEngine._safe_json_loads` 语义对齐，消除 `[]` 被当 `max_depth` 的 TypeError。
- **外部输入 JSON 解析统一走安全包装（#23）**：REST body / MCP 消息 / CLI import 与备份恢复 manifest（含核心层 `backup-restore`）/ personality 均改用 `_safe_json_loads`（深度+大小限制）。

### Quality (P3)
- **磁盘探测载荷降量（#24）**：`_detect_disk_type` 探测文件由 5MB 降至 1MB，结果缓存。
- **_safe_path 单点实现（#25）**：删除 mindforge.py 与 storage.py 的重复实现，统一委托 storage 层权威实现。
- **全局加密引擎读取加锁（#26）**：`get_engine()` 在 `_init_lock` 内读取 `_global_engine`。
- **F1 列表隐私过滤（#27）**：REST `/api/memories`、`/api/export`、MCP `memory_list`、GenericAPIAdapter 列表入口支持 `actor`/`session_id` 隐私过滤；`list_archived` 同步接入。设计见 `docs/F1_list_privacy_filtering.md`。
- **SQL 拼接白名单固化（#28）**：f-string SQL 全部走硬编码列名或 `ALLOWED_FIELDS` 白名单校验，值一律参数绑定。
- **personality.py 安全 JSON（#29）**：用户画像解析改用 `_safe_json_loads`。
- **入口层覆盖率提升（#30）**：新增 `tests/test_v563_entry_coverage.py`（30 用例），覆盖 GenericAPIAdapter 分发/脱敏/F1、MCP 帧协议与认证过期、REST 认证/限流/404/体积上限、CLI 入口分发。整体覆盖率 36% → 41%；入口层：adapters 0% → 80%、api 45% → 56%、mcp 20% → 36%、cli 4% → 16%。

### Fixed
- `modules/federated.py`：`register_peer` 引用未定义的 `logger`（模块级缺 `import logging`），签名/验签路径修复。
- `adapters/generic_api.py`：`_handle_search` 向核心层传了不存在的 `actor` 关键字（应为 `agent_id`），搜索接口实际不可用——已修复。

## [5.6.1] - 2026-09-11

### Security (P1)
- **审计事务竞态修复**：`delete_memory` / `purge_trash` 等写操作的审计日志并入同一事务（`commit=False` + `@_with_rollback`），堵住"数据已提交但审计失败"的竞态窗口
- **备份路径校验**：`backup()` 写入路径加 `_safe_path` 校验（目录校验 + 最终文件校验），防路径遍历写敏感目录
- **API TLS 支持**：`start_api_server` 新增 `ssl_certfile` / `ssl_keyfile` 参数，强制 TLSv1.2+；CLI 加 `--ssl-cert` / `--ssl-key` 参数

### Security (P2)
- **XSS 未闭合标签绕过**：`_XSS_RE` 正则从 `<[^>]*>` 改为 `<[a-zA-Z!/?][^>\s]*[^>]*>?`，匹配无 `>` 的不完整标签（如 `<img onerror=alert(1)`）
- **API fail-closed 启动**：非 localhost 绑定且未设 `MINDFORGE_API_KEY` 时直接 `raise SecurityError` 拒绝启动
- **写操作限流**：POST/PUT/DELETE 全部过 `_check_rate_limit()`，此前仅 GET 限流
- **storage.py docstring 版本**：v5.5.8 → v5.6.1

### Performance (P2)
- **N+1 写入优化**：新增 `StorageEngine.bulk_update_memory_fields()` 单事务批量更新标量字段（strength/forgetting_score/metadata），字段白名单安全校验。`evolution.update_forgetting_scores` 和 `memory_decay.compute_decay_scores` 从 N 次事务降为 1 次

## [5.6.0] - 2026-09-09

### Security
- **PBKDF2 版本化 KDF 参数（P0 安全债偿还）**：60k → 600k 迭代次数可平滑迁移。密文头存储 `iterations`，解密时按头参数走，新加密使用 600k。提供 `mindforge rekey` 命令一键升级（支持 `--upgrade-only` 仅升级参数不改密码），旧密文自动兼容。密码验证使用 key 文件内存储的加密 token，防止误输密码后批量重加密
- **rekey 失败恢复链完整化**：`rekey_memories` 抛异常时自动恢复 `.key.bak` 到 `.key`，同步恢复新旧引擎和全局引擎引用，确保旧密文 + 旧密钥一致（此前仅回滚数据库事务但密钥文件已换成新的，会导致全部解密失败）

### Added
- **记忆衰减/遗忘引擎（P2 特性）**：`modules/memory_decay.py` 实现基于 Ebbinghaus 遗忘曲线的记忆生命周期管理。三套预设策略（conservative/balanced/aggressive），支持衰减评分 → 强度归档 → 过期清除的完整 GC 周期。`mindforge gc` 命令支持 `--dry-run` 预览、`--status` 统计、`--skip-purge` 保守模式
- **记忆库备份/恢复（P1）**：`mindforge backup` 创建 ZIP 完整快照（数据库+密钥+配置+清单），`mindforge backup-restore` 从 ZIP 恢复，支持加密模式、force 覆盖。加密模式下 CLI 明确警告备份包含密钥文件
- **按 ID 批量归档**：`StorageEngine.archive_memories_by_ids()` 支持按强度阈值选择性归档（原有 `auto_archive` 仅支持按时间）
- **CI sitemap lastmod 自动更新**：部署流程中自动将 sitemap.xml 的 lastmod 更新为当天日期
- **woff2 字体自托管**：Sora/Inter/JetBrains Mono 的 14 个 woff2 文件本地托管（315KB），Google Fonts 仅保留 Noto Sans SC
- **测试补盲（P1）**：新增 34 个测试覆盖 skill_extractor（模板渲染/序列化/聚类）、share_conflict（detect_incoming/dismiss/stats/cleanup）、federated_acl（通配符/多操作/filter_peers/规则管理）
- **衰减/GC 测试**：24 个测试覆盖 DecayConfig 策略、compute_strength 衰减计算、保护规则、归档/删除流程、完整 GC 周期

### Changed
- CLI 命名修正：备份恢复命令从 `restore`（与回收站恢复冲突）改为 `backup-restore`，保持 `restore` 专用于回收站

## [5.5.10] - 2026-09-08

### Fixed
- **XML ParseError not caught**: `import-xml` only caught `(ValueError, TypeError)` but `ET.ParseError` inherits from `SyntaxError`; malformed XML now shows friendly error instead of traceback
- **serve command bind host**: Web UI mode ignored `--host` and always bound `0.0.0.0`; now respects `--host` (default `127.0.0.1`), matching API mode behavior
- **pip-audit CI red**: cryptography 49.0.0 had CVE-2026-69247; bumped minimum to cryptography>=50.0.1 (0 known vulnerabilities). Also narrowed audit scope to project direct dependencies only (`-r requirements` mode) to eliminate runner pre-installed package CVE noise and the `--strict --skip-editable` interaction bug

### Added
- **XXE protection in import-xml**: DOCTYPE/ENTITY declarations are rejected before XML parsing, preventing billion-laughs and external entity attacks
- **Dynamic version assertion**: website version numbers injected from JSON-LD `softwareVersion` single source; no more hardcoded version drift

### Changed
- **PBKDF2 comment corrected**: 60,000 iterations is below OWASP 2023 recommendation of 600,000; comment now accurately reflects the performance tradeoff
- **setup.py classifiers**: added Python 3.13 (was only in pyproject.toml)
- **Removed deprecated `MindForge_combined.py`**: 90KB dead code that was marked DEPRECATED; also eliminates bandit scan noise
- **CI security job**: setuptools and wheel upgraded to latest before pip-audit to clear runner-bundled CVE versions

### Security
- **CI security gate is now real**: removed `pytest || test_core.py` and `|| true` fallbacks in v5.5.9; CI now genuinely fails red on breakage. All 5 Python versions + security job pass green as of this release

## [5.5.9] - 2026-09-04

### Fixed
- **CI fallback removed (P0)**: `pytest || test_core.py` and `|| true` on smoke test were masking failures; CI now fails red when tests actually break
- **CLI main() signature (P0)**: `main()` did not accept `argv` parameter, causing `main(['--help'])` TypeError in CI smoke test; fixed to `main(argv=None)` with `parse_args(argv)`
- **CHANGELOG typo**: lowercase `mindforge export` → `MindForge export` (Linux command-not-found)

### Changed
- **License unified**: README and MindForge.py changed from "MIT + Privacy Addendum" to pure MIT, matching LICENSE file
- **Dynamic version injection**: website version numbers read from JSON-LD `softwareVersion` via JS, no longer hardcoded in 6 places
- **Dynamic number injection**: toolCount/moduleCount/testCount in JSON-LD as single source; inline text uses `data-num` attrs
- **Number fuzzing**: inline mentions use approximate display (30+ tools, 370+ tests) via JS injection
- **Async font loading**: Google Fonts loaded asynchronously with `media="print" onload` pattern + local fallback CSS
- **robots.txt**: merged duplicate User-agent blocks; removed Disallow (page-level noindex is canonical)
- **Action versions upgraded**: checkout@v5, setup-python@v6, upload-pages-artifact@v4 (Node.js 20 deprecation)

### Added
- **SECURITY.md**: vulnerability reporting policy (email, response timeline, scope)
- **LICENSE file**: standard MIT text, GitHub now recognizes and displays badge
- **CI security job**: `bandit` (AST security scan) + `pip-audit` (dependency vulnerability check)
- **Python 3.13**: added to CI matrix and pyproject classifiers
- **v5.5.8 GitHub Release**: first official release with release notes

## [5.5.8] - 2026-09-01

### Added
- **Memory Version Diff (记忆版本差异对比)**: `memory_diff(version_a, version_b)` — compare two historical versions of a memory, returning structured diff for content (unified diff), category, tags (added/removed), and importance changes
  - API: `mf.memory_diff(version_id_a, version_id_b)`
  - CLI: `MindForge memory-diff <version_a> <version_b> [--json]`
  - MCP: `memory_diff` tool with `version_a` / `version_b` parameters
- **MCP Parameter Validation**: All 33 MCP tool handlers now validate required parameters before execution, returning clear `{"ok": false, "error": "Missing required parameter(s): ..."}` instead of crashing with `KeyError`

### Fixed
- **P0: storage.py `__version__` NameError**: `export_agent_memories()` referenced undefined `__version__` variable, causing crash when exporting agent memories. Added `__version__` import with fallback.
- **P1: Falsy enum values silently overridden in `add()`**: `privacy or default` pattern caused valid falsy values like `PrivacyLevel.NONE` to be replaced by config defaults. Changed to explicit `is not None` checks for `privacy`, `importance`, `layer`, and `memory_type` parameters.
- **P1: CLI error message string concatenation**: Multi-line password error message was concatenated without spaces, producing mangled output. Fixed with proper string formatting.
- **P1: `cmd_list` showed global total instead of filtered count**: When using category/layer/starred/date filters, the displayed total was always the global database count instead of the filtered result count.
- **P2: REST API JSON body type validation**: `POST /api/memories`, `POST /api/import`, and `PUT /api/memories/{id}` now validate that the request body is a JSON object (dict), returning 400 error for arrays/strings/numbers instead of crashing with `AttributeError`.
- **P2: Encryption engine input validation**: `encrypt()`, `decrypt()`, and `hash()` now validate input types, raising `SecurityError` for non-string / non-EncryptedBlob inputs instead of bare `AttributeError`.
- **P2: MCP `_handle_tools_call` params type validation**: JSON-RPC `params` and `arguments` fields are now validated as dicts before accessing nested keys, preventing `AttributeError` on malformed requests.
- **P2: Stale docstrings**: Updated version strings in `core/storage.py`, `core/mindforge.py`, `core/encryption.py`, `cli/main.py`, `api/server.py` docstrings from stale versions to v5.5.8.

### Fixed (Comprehensive Audit, 2026-09-01)
- **P0: `storage.py` character network NameError**: `get_character_network()` referenced undefined `a` / `b` variables (should be loop variables `primary_char` / `partner_char`) when building the co-occurrence edge list, crashing the character relationship network feature with `NameError`. Fixed variable references.
- **P1: CLI `sqlite3` not imported**: Several `except sqlite3.Error` branches referenced the unimported `sqlite3` module, so real database errors were masked by a secondary `NameError`. Added `import sqlite3` to `cli/main.py`.
- **P1: CLI crash on unknown command**: `_main_dispatch()` called `parser`, a local variable of `main()`, when the command was not found, raising `NameError`. Replaced with `commands`-dict lookup and a clean exit code 1.
- **P2: CLI missing typing imports**: `Dict` / `List` / `Any` used in local function annotations without `from typing import ...`, failing static checks. Added `from typing import Any, Dict, List`.
- **P1: Intent router level broken**: `IntentResult.level` used `2 if self.fallback else 2` (both branches identical), so fallback routing was indistinguishable from normal LLM routing. Changed to `3 if self.fallback else 2` (0=rule / 1=keyword / 2=LLM / 3=fallback).
- **P1: Recall engine mutated original memory**: Context trimming did `truncated = chunk` (alias, not copy), so truncating `truncated.content` mutated the caller's `MemoryChunk` in place, permanently truncating stored memory content. Changed to `copy.copy(chunk)`.
- **P1: REST API concurrency slot leak**: When a worker thread `t.start()` failed, the concurrency counter was not decremented, leaking slots until the server permanently returned 503. Added `try/except` rollback with a proper 503 response.

### Tests
- Added `tests/test_v558_features.py` with test cases covering:
  - `memory_diff` basic diff, identical versions, nonexistent version, content/category/tags/importance changes
  - MCP parameter validation: missing required params for memory_add, memory_search, memory_context
  - Falsy enum fix: `PrivacyLevel.NONE` preserved through `add()`
  - CLI `cmd_list` filtered total count
  - Version verification: `__version__` and `pyproject.toml` consistency

## [5.5.7] - 2026-08-30

### Added
- **Single-file combined CLI**: `MindForge_combined.py` — all-in-one build bundling core, modules, adapters and CLI with AI drama features
- **REST API concurrency limit**: configurable cap on in-flight requests, returning 503 when exceeded to prevent resource exhaustion

### Security
- **Encryption fail-closed (P1-008)**: Removed the HMAC-XOR fallback encryption path. If `cryptography` was unavailable in an earlier version and encrypted memories were created, those `EXPERIMENTAL_HMAC_XOR` blobs are now **permanently undecryptable**. Back up with `MindForge export --json > backup.json` before upgrading.
- **WAL network-filesystem downgrade**: `_get_conn()` now detects network filesystems (including `fuseblk` / `fuse.*`) and falls back to `journal_mode=DELETE`, avoiding SIGBUS crashes on network-mounted databases.
- **Webhook signature consistency**: unified HMAC signature computation; request timeout now honours `config.timeout`
- **`add_tags_to_ids` XSS sanitization**: tag values sanitized before being persisted and rendered

### Fixed
- **P0/P1 security hardening batch**: fail-closed encryption, concurrency limiting, and audit coverage gaps
- **P2: `agent-insight` crash**: fixed case-sensitivity mismatch that raised on some agent identifiers
- **P2: banner pollution**: CLI banner no longer leaks into `--json` output; password errors emit valid JSON on stdout in JSON mode
- **P2: `purge_trash` FK constraint**: purge order corrected to satisfy foreign key constraints
- **P3: 4xx logging**: failed webhook attempts now log `actual_attempts`
- **P3: JSON password error**: `--json` mode emits a well-formed JSON error object instead of raw text

### Integration Notes
- When using the `dsh-mindforge` bridge, `MINDFORGE_PASSWORD` must be exported (`export MINDFORGE_PASSWORD="your-password"`), otherwise the CLI exits with an error on encrypted databases.

## [5.5.6] - 2026-08-26

### Added
- **Memory Pinning (置顶)**: Full pin/unpin lifecycle with priority sorting
  - `add(..., pinned=True)` — create memory already pinned
  - `pin(memory_id)` / `unpin(memory_id)` — toggle pin status with audit logging
  - `list(pinned=True/False)` — filter by pin status
  - `list_pinned(limit)` — list all pinned memories
  - Pinned memories always appear first in `list()` results (`ORDER BY pinned DESC`)
  - `update(memory_id, pinned=True/False)` — update pin status
- **Batch Get Memories**: `batch_get(memory_ids)` — fetch multiple memories in a single SQL query, preserving input order, with automatic dedup and expired-memory filtering
- **Memory Timeline View**: `timeline(category, layer, limit)` — group memories by time period (today / yesterday / this_week / this_month / earlier)
- **Search Suggestions**: `search_suggestions(prefix, limit, category)` — autocomplete suggestions based on existing tags and categories (case-insensitive prefix matching)
- **Duplicate Detection on Add**: `check_duplicates(content, threshold, category, limit)` — detect near-duplicate memories before adding, using Jaccard + SequenceMatcher hybrid similarity
- **Batch Tag Operations by ID**: `add_tags_to_memories(ids, tags)` and `remove_tags_from_memories(ids, tags)` — bulk add/remove tags for specific memory IDs
- **Stats Enhancement**: `stats()` now includes `pinned_count`

### Fixed
- **fuzzy_search crash on None/empty query**: Added defensive checks for `None`, non-string, and whitespace-only queries; returns `[]` instead of raising `AttributeError`
- **rename_tag case-insensitive matching**: Tags now match case-insensitively (`"MyTag"` renamed via `"mytag"` works); post-rename deduplication prevents duplicate tags
- **rename_tag empty/None input**: Returns `0` instead of crashing on empty or `None` tag names
- **batch_add missing fields**: Now supports `pinned`, `expires_at`, and `metadata` fields (previously silently ignored)
- **Facade `list()` missing `pinned` filter**: Now passes `pinned` parameter through to storage layer
- **Facade `update()` missing `pinned` parameter**: Now supports updating pin status via `update()`
- **P1: Conflict decay methods missing**: Added `adjust_importance()` and `append_tags()` to `StorageEngine`, which were called by the conflict resolution module but never implemented, causing silent failures in conflict decay functionality.
- **P1: Package naming conflict in pytest**: Removed root-level `__init__.py` that caused pytest to load the `MindForge` package from two different paths, resulting in enum classes with different identities and `isinstance()` returning `False`. Updated `setup.py` to read version from `MindForge.py` instead.
- **P2: Version hardcoded test failure**: Changed `test_version_is_555` in v5.5.5 tests to `test_version_at_least_555` to avoid breaking on minor version bumps.

### Performance
- `batch_get()` reduces N+1 query pattern to a single `IN` query for bulk memory retrieval
- Timeline view uses single sorted query instead of multiple date-range queries
- Search suggestions use in-memory set aggregation after one DB scan

### Tests
- Added `tests/test_v556_features.py` with 60+ test cases covering:
  - Pinning (10 tests): basic pin/unpin, add-with-pin, list filter, priority sorting, delete/restore persistence, update pin
  - Batch get (5 tests): basic, empty, nonexistent, order preservation, dedup
  - Timeline (4 tests): basic, empty, category filter, total count
  - Search suggestions (6 tests): tags, categories, empty/None prefix, no match, limit
  - Duplicate detection (6 tests): exact, high similarity, no match, empty, category filter, threshold
  - Batch tag ops (6 tests): add, no-duplicate, empty, nonexistent, remove, case-insensitive remove
  - adjust_importance (5 tests): lower, raise, zero delta, nonexistent, range clamping
  - append_tags (4 tests): basic, duplicate no-change, empty list, nonexistent
  - Package naming fix (3 tests): no root __init__.py, import consistency, isinstance cross-import
  - Bug fixes (12 tests): fuzzy_search None/empty/whitespace, rename_tag case/empty/dedup, batch_add pinned/expires/metadata, stats pinned_count
  - Version verification (3 tests): semver format, exact 5.5.6 match, pyproject.toml consistency
- Full suite: **260+ passed**

## [5.5.5] - 2026-08-25

### Added
- **Four-tier memory layering**: Sensory / Short-term / Long-term / Permanent layers with independent capacity and retention policies, propagating upward via the Ebbinghaus forgetting curve
- **Hardware-adaptive tuning**: `HardwareProfiler` detects machine capability and dynamically sizes the memory cache and recommended retrieval limits
- **Conflict detection**: antonym, attribute-value, and timeline contradiction detection with automatic confidence decay
- **Query pre-filtering**: `QueryEngine` entry cache to avoid redundant fetches

### Fixed
- **FTS index sync defect (7 methods)**: soft-deleted memories remained searchable because the index was not pruned after deletion; all seven call sites now clean up the index
- **Enum double-import**: enum classes loaded from two module paths broke `isinstance()` checks
- **Vector threshold fusion**: similarity thresholds no longer double-applied across fusion stages
- **Audit parameter plumbing**: corrected misrouted audit arguments
- **Synonym expansion / soft-delete filtering**: 20+ P0/P1/P2 issues resolved in the hardening pass

## [5.5.4] - 2026-08-24

### Added
- **Memory merging**: `merge_memories()` consolidates several memories into one, preserving provenance
- **Access analytics**: `most_accessed()` and `recently_accessed()`
- **Bulk update by filter**: `bulk_update_by_filter()` pushes filtering down to SQL instead of loading the full table, fixing a large-dataset performance problem
- **Tag statistics**: `tag_stats()`
- **Index consistency check**: `check_index_consistency()` detects and repairs drift between the index and storage layers

## [5.5.3] - 2026-08-24

### Fixed
- **Expired memories stayed searchable**: `purge_expired()` did not prune the index
- **Stale index after batch delete**: `batch_delete_by_category()` and `batch_delete_by_tag()` now clean up the index so deleted memories cannot be returned by search
- **API double-write**: `api/server.py` returned `None` on error, causing the caller to write a second response body
- **Embedding parameter mismatch**: warn instead of silently overriding when parameters differ
- Removed a BOM accidentally introduced in v5.5.3 that broke `core/embedding.py` parsing

## [5.5.2] - 2026-08-23

### Added
- **Memory TTL/Expiration System**: New `expires_at` field on memories with full lifecycle management
  - `add(..., expires_at=timestamp)` — create memory with expiration
  - `set_ttl(memory_id, ttl_seconds)` — set or cancel TTL on existing memory
  - `list_expired()` — list all expired memories pending cleanup
  - `purge_expired()` — batch-move expired memories to trash
  - Auto-expiry: `get()` automatically moves expired memories to trash and returns None
  - Database migration: `ALTER TABLE memories ADD COLUMN expires_at REAL DEFAULT 0` with index
- **Multi-keyword Search Highlighting**: Enhanced `highlight()` method
  - Space-separated multi-keyword support (e.g., "hello world" highlights both)
  - Chinese keyword support
  - Case-insensitive matching with original case preservation in output
  - Custom highlight tags (before_tag / after_tag)
  - Nested-replacement safe: long keywords processed first, placeholder-based replacement
- **Batch Delete by Category/Tag**: New bulk operations
  - `batch_delete_by_category(category, permanent=False)` — soft or permanent delete by category
  - `batch_delete_by_tag(tag, permanent=False)` — soft or permanent delete by tag (exact tag match, no false positives)
  - Full audit logging for all batch operations
  - Cascade deletion for permanent mode (versions, links, notes, embeddings, FTS index)

### Fixed
- **Critical: UTF-8 BOM in pyproject.toml**: Removed BOM from `pyproject.toml` that caused `tomllib.TOMLDecodeError: Invalid statement`, breaking `pytest` collection and `pip install`. Also removed BOM from 7 other source files (`api/server.py`, `cli/main.py`, `core/mindforge.py`, `core/storage.py`, `MindForge.py`, `__init__.py`).
- **FTS5 bm25 score overflow**: Added clamping (`max(-50, min(50, score))`) before `math.exp()` in `fts_search()` to prevent `OverflowError` on anomalous large positive bm25 scores. Also added `None` score handling.
- **Query engine double-fetch**: Added entry cache in `QueryEngine.search()` to avoid redundant `get_memory()` calls between the pre-filter phase and result-building phase, reducing DB queries by up to 2x for filtered searches.
- **Version consistency**: Updated README version badge from stale 5.5.0 to 5.5.2; updated version test to match current release.

### Performance
- Query engine filtered searches now use a single fetch per memory entry instead of two
- FTS5 search no longer risks exception on edge-case scores

### Tests
- Added `tests/test_v552_features.py` with 33 test cases covering:
  - TTL expiration (12 tests): add with expires_at, set_ttl, cancel TTL, auto-expire on get, list_expired, purge_expired, expired exclusion from search
  - Multi-keyword highlight (10 tests): single/multi keyword, Chinese, case-insensitive, empty inputs, custom tags, no nested replacement
  - Batch delete (7 tests): by category soft/permanent/empty, by tag soft/permanent/no-match/partial-match-no-false-positive
  - FTS5 score fix (2 tests)
  - Query engine cache (2 tests): category filter, layer filter
  - Version verification (2 tests): __version__ and pyproject.toml consistency
- Full suite: **189 passed** (155 existing + 33 new + 1 updated)

### Migration
- Existing databases are automatically migrated on first connection: `expires_at` column added with `DEFAULT 0` (never expires), with an index for efficient expired-item queries. No data loss.

</details>
