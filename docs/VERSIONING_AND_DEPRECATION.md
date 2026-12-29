# 版本与弃用政策（Versioning & Deprecation Policy）

> 生效日期：2026-12-25（v6.9.29 起正式成文）。
> 适用对象：所有贡献者、维护者与评审者。本文规定软件版本号（`mindforge.core.version.__version__` / PyPI 包 `mindforge-memory`）的演进规则、公开接口弃用流程与备份兼容底线。
> 本文不替代 [CHANGELOG.md](../CHANGELOG.md) 的发版记录与 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md) 的迁移步骤；发生冲突时以本政策的流程约束为准。

> **⛳ 6.x 系列封版与 EOL 声明（2026-12-26，`v6.9.31` 生效）**：
> **6.9.31 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。** 自 `v6.9.31` 发布之时起，6.x 产品线进入生命周期终止（EOL）状态：不再规划 `6.10.0` 新功能版，也不再发布 `6.9.32` 或任何常规/安全补丁到 6.x 分支。`mindforge/core/version.py` 的 `NEXT_MAJOR_TARGET` 保持 `"7.0.0"`（`7.0.0` 为下一主线版本，留给未来规划）。历史 tag（含 `v6.9.29`、`v6.9.30`）永不移动或改写。
>
> 附则（封版历史）：`v6.9.30` 曾声明为 6.x 最终封版；经外部安全审计（本机实测 + ruff / bandit / pip-audit + 手工安全审查）确认存在 3 项应修问题（serve Web UI 静态目录未随发行包分发、CLI 枚举参数大小写敏感、加密库密钥误识别提示），按审计结论补发 `v6.9.31` 作为 6.x 最终封版，原 `v6.9.30` 封版声明同步废止。
>
> **历史事实补记（2026-12-28）**：上文 6.9.31 EOL 声明与「后续不再发布 6.9.x」为当时承诺，之后因评测修复与外部审计实际存在 `v6.9.35` / `v6.9.36` 两个 Git tag（二者 CI `lint` 因 F541 失败、Release 未产出，PyPI 与 GitHub Latest 实际停留在 `6.9.31`）。自 7.0 主线起严格执行不再重开 6.x、同 SHA CI 绿才推正式 tag 的纪律，历史 tag 永不移动。`7.0.1` 已于 2026-12-29 正式发布（PyPI 最新版）。

---

## 1. SemVer 承诺（MAJOR / MINOR / PATCH）

MindForge 遵循语义化版本的核心语义 `MAJOR.MINOR.PATCH`（结合本项目小步快跑的补丁序列实践）：

| 级别 | 允许包含的变更 | 典型例子 | 必备交付物 |
|---|---|---|---|
| **MAJOR**（如 `7.0.0`） | **破坏性（breaking）变更**：公开 API 签名/返回结构变更、删除公开导出符号或配置字段、破坏性默认行为变更、CLI 子命令/参数不兼容调整、最低安全兼容基线强制切换 | 统一 `search_multi` 默认融合策略；删除 `MemoryConfig` 已弃用的未接线字段并改 `kw_only` | 完整迁移指南（`docs/UPGRADE_AND_MIGRATION.md` 专节 + Release Notes Breaking 小节）、前置 minor 版本的弃用预告记录、回归测试 |
| **MINOR**（如 `6.10.0`，仅示意规则；6.x 已封版不再新增 MINOR） | **向后兼容的新功能**、非破坏的内部架构重构、新可选参数/新配置字段（追加默认值）、非默认能力的 opt-in 增强 | 新增可选导出格式；不改变旧调用行为的内部模块整理 | 功能与兼容性说明、对应契约测试；若预告未来 MAJOR 的破坏性变更，写入 CHANGELOG「弃用预告」小节 |
| **PATCH**（如 `6.9.30`，6.x 最终补丁版） | **向后兼容的 bug 修复、安全修复、数据正确性修复与运维加固**；不得混入新的大型默认行为切换 | 修复备份轮转误删边界、恢复密钥重置失败状态保护、导入时间戳保留原值 | 修复说明与回归测试 |

**非破坏内部重构的判定标准**：
- 纯粹的内部物理拆分（如 `storage.py` 拆为外观 + 领域 mixin）若满足**公开类与方法签名 100% 保留、返回类型与异常语义不变、行为可观察契约不变**，属于**非破坏性内部重构**（PATCH 或 MINOR 均可，视是否伴随新能力而定），**不单独构成 bump MAJOR 的理由**。
- 反之，即便内部代码未移动一行，只要**修改了公开入口的默认参数/默认策略**（例如让某入口默认从策略 A 切到策略 B），导致下游可观察行为改变，就属于行为变化；破坏旧默认预期的切换原则上应放入 **MAJOR**，或在有充分实测依据时明确写入当版 Breaking/行为变化说明并提供显式回切参数（不推荐在 PATCH 中无预告进行）。

---

## 2. 弃用（Deprecation）政策

### 2.1 标准弃用流程

1. **预告窗口**：任何公开 API 方法/参数、配置字段、CLI 命令/旗标、环境变量或导出符号的**删除或破坏性默认变更**，原则上**至少提前 1 个 minor 版本**在以下位置同步公布：
   - `CHANGELOG.md` 当版小节的「**弃用预告（Deprecation Notices）**」小节（列明：受影响名称、最后支持版本、替代接口、迁移步骤）；
   - 对应参考文档（如 `README`、接口参考或配置说明）。
2. **运行时提示**：在可被程序感知的场景下，同时发出运行时预告：
   - **Python 层**：使用 `warnings.warn(..., DeprecationWarning, stacklevel=2)`。注意 Python 默认配置下 `DeprecationWarning` **对终端用户默认静默**，开发者可用 `python -Wd` / `pytest -Wd` 或过滤器开启查看——因此文档与 CHANGELOG 预告不可省略，不能只靠 warning。
   - **CLI 层**：向 **stderr** 输出一次性清晰中文/英文弃用提示（不污染 stdout 的 `--json` 或协议输出）。
3. **替代方案与迁移路径**：在移除前必须提供可用的替代接口或迁移工具，并在文档中给出最小改动示例。
4. **移除版本**：只有在完成上述预告窗口后，才可在下一个 **MAJOR** 版本中执行移除/破坏性切换；不在 PATCH 中移除已弃用公开接口。

### 2.2 `MemoryConfig` 历史未接线字段的过渡约定（O21 专项）

`mindforge/core/types.py` 中当前标记为未接线的 **10 个 `MemoryConfig` 字段**（`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled`）在 v6.9.27–v6.9.x 期间的 docstring 曾承诺「保留默认值、不删除、不发 warning」。

为在兑现清理的同时遵守诚实预告原则，这些字段进入 7.0.0 移除的**硬性前置条件**为：
1. **先发布正式弃用预告并修订旧承诺**：在一份正式发布的 `6.9.x` 版本文档与 CHANGELOG「弃用预告」中明文废止「不删不发 warning」的旧表述，列明全部 10 个字段名、替代方式（如显式 `m.consolidate()`、`EventBus.configure_from_dict` 等）与计划移除版本 `7.0.0`；
2. **代码级 `DeprecationWarning` 落地**：在 `7.0.0` 前的预备 minor 版本（或 `7.0` 主线开发早期，见下方进度说明）中，于 `MemoryConfig` 识别到调用方显式传入这些字段时发出 `DeprecationWarning`（避免仅默认实例化时空发噪音，可用自定义 `__init__` 或 `__post_init__` 对非默认值传入做可识别提示，具体实现以代码评审为准）；
3. **`7.0.0` 移除时的配套强约束**（缺一不可）：
   - 移除字段的同时将 `MemoryConfig` 设为 **`kw_only=True`**（消除类中间删字段导致的位置参数顺序错位）；
   - 备份恢复与配置反序列化读取旧 `config.json`（或旧配置 dict）时，对**已删除的未知键必须忽略并发出 warning 日志**，不得抛出 `TypeError`，确保 **6.9.x 时代的备份 ZIP 仍能正常恢复到 7.0.0**。

> **进度与封版窗口说明（2026-12-28 更新）**：第 1 步已于 **`v6.9.30`** 落地（见 `CHANGELOG.md` `## [6.9.30]`「弃用预告」与 `RELEASE_NOTES_v6.9.30.md` 第 2 节）。第 2 步代码级 `DeprecationWarning` 曾在 7.0 主线早期本地开发中实现，随后开发版本号直接定为 `7.0.0`；按「第 3 步在 `7.0.0` 执行」的本条约定，**第 3 步已在 `7.0.0` 落地并随 `7.0.1` 正式发布**：10 个未接线字段物理删除、`@dataclass(kw_only=True)`、直接传已删字段抛 `TypeError`、新增 `MemoryConfig.from_dict` 与 `MindForge(**kwargs)` 宽容路径对未知/已删键忽略并输出 warning 日志，6.9.x 备份 ZIP 恢复兼容由契约测试钉住。第 2 步的临时告警不再保留（字段既已删除，直接构造告警由 `TypeError` 承担，字典恢复路径由 warning 日志承担）。

---

## 3. 版本号格式与发版工具链约束（贡献者必看）

### 3.1 当前工具链只支持纯 `X.Y.Z`

当前发版工具链包括 `scripts/release.py`、`scripts/check_docs_consistency.py`、`.github/workflows/release.yml` 与 `.github/workflows/publish-pypi.yml`，四处均以纯三位数字版本 **`X.Y.Z`** 为假设编写（例如正则 `([\d.]+)` 或 `fullmatch(r"(\d+)\.(\d+)\.(\d+)")`）。

- **暂不支持** `7.0.0.dev0`、`7.0.0a1`、`7.0.0rc1` 等 PEP 440 预发布版本号写入 `version.py`。强行使用会导致版本解析正则截断、`VERSION_INFO` 三元组不一致、CITATION/官网徽章比对失败或发版校验拒绝。
- 若未来需要启用 PyPI 预发布通道（alpha/beta/rc），**必须先单独立项统一升级上述 4 处工具链/工作流的 PEP 440 解析与测试钉**，再启用预发布版本号；不得直接在 `master` 上试写预发布版本。

### 3.2 Git Tag 安全纪律

- **`v*` tag 会触发 `release.yml` 自动 Release 工作流**，并进一步通过 `workflow_run` / `release` 链路触发 `publish-pypi.yml` 向 PyPI 真实发布。
- **严禁在远程仓库推送用于测试的 `v` 开头 tag**（如 `v7.0.0-test`、`vtest`）。发布前测试请使用 `python scripts/release.py bump X.Y.Z --dry` 本地干跑验证；如确需在隔离环境测试 tag 触发，使用不以 `v` 开头的命名并在测试后立即清理。
- 正式版本 tag 命名严格为 **`vX.Y.Z`**（如 `v6.9.30`），且必须与 `version.py` 的 `__version__` 完全一致；发版前确认同 SHA 的 CI 已绿（发布门禁由 `scripts/release_gate.py` 轮询保护）。
- **6.x 封版后 tag 纪律**：严禁再创建或推送任何 `v6.*` 新 tag（包括 `v6.9.31`、`v6.10.0` 等），也不得删除、强推或移动已存在的 `v6.9.29`、`v6.9.30` 等历史 tag。后续版本演进只进入 `7.0` 主线（`7.0.0` 及后续版本）。

## 附则：6.x EOL 支持与升级路径政策

- **支持终线**：6.x 最后一个 Git tag 为 `v6.9.36`（因 CI lint 失败未发布到 PyPI），PyPI 上最后一个 6.x 版本为 **`6.9.31`**。自 6.x EOL 起，缺陷修复、安全加固与新能力只在 **7.x 主线**进行，不再为 6.x 提供回移补丁版；如用户因安全或合规原因必须停留在 6.x 代码线，请通过私有 fork 自行维护补丁，官方发布渠道不再接收 6.x 发布。
- **推荐升级路径**：仍在运行 `<=6.9.29` 的用户建议直接升级到已正式发布的 **`7.0.1` 或更新 7.x 版本**（升级前先阅读 `UPGRADE_AND_MIGRATION.md` 的 7.0 Breaking 迁移说明，保留一份包含 `.key` 的完整备份 ZIP）。后续主线版本规划见 `docs/V7_ROADMAP.md`。

---

## 4. 配置与备份的向后兼容底线

1. **跨版本备份格式读取底线**：备份 ZIP（含 `manifest.json`、`memory.db`、`config.json` 与可选 `.key`）的读取应保持向后兼容——**更高大版本必须能恢复旧大版本生成的标准 ZIP 备份**（或在 manifest 版本不受支持时给出明确报错，绝不静默解出损坏库）。旧 manifest 字段只增不随意改语义。
2. **未知/已删配置键宽容读取**：从 `config.json`、旧备份或旧 dict 构造配置对象时，对**已删除或未知的配置键一律忽略并记录 warning 日志**，禁止因 `unexpected keyword argument` 直接崩溃；反之，缺失的新配置键使用新默认值补齐。
3. **默认参数变更纪律**：公开函数/CLI 命令的默认参数值（如轮转保留份数、融合策略、认证默认开关）只有在 **MAJOR** 版本（或经明确评审并在 CHANGELOG 醒目标注 Breaking 的行为修正，且必须可一键回切）中才可改变；调用方显式传参的语义不得被暗改。
4. **数据库 `schema_version` 高版本拒开原则**：软件版本号与数据库 `schema_version` 相互独立。当前 `schema_version` 为 `2`（`StorageEngine._LATEST_DB_VERSION = 2`）。未来任何提升 `schema_version` 的 MAJOR/MINOR 版本，**必须同时确保带有「高版本数据库拒开守卫」**：低版本软件打开更高 `schema_version` 的库时必须在写操作前 fail-closed 拒绝并提示升级软件，防止旧代码误写新结构导致数据损坏。

---

## 5. 相关文档与守卫索引

- 升级与迁移操作步骤：[UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)
- 各版本变更与弃用预告记录：[CHANGELOG.md](../CHANGELOG.md)
- 贡献流程入口：[CONTRIBUTING.md](../CONTRIBUTING.md)
- 安全支持与披露政策：[SECURITY.md](../SECURITY.md)
- 文档一致性守卫脚本：`scripts/check_docs_consistency.py`（PR 到 `master` 时由 CI 自动执行）
- 发版 bump 辅助脚本：`scripts/release.py`（`--dry` 干跑预览）与同源 CI 门禁脚本 `scripts/release_gate.py`

以上索引用于帮助贡献者在提交涉及公开接口、配置项或版本号变更的 PR 前自查流程合规性；如有流程调整，应先修订本文并同步更新 `CONTRIBUTING.md` 的引用说明。
