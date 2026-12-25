# MindForge v6.9.29 发布说明（GitHub Release 参考稿）

- **版本**：`v6.9.29`（PyPI 包 `mindforge-memory` / Python 包 `mindforge`）
- **发布日期**：`2026-12-25`
- **主题**：安全与数据正确性热修版——恢复密钥托管故障安全、盲索引与跨进程一致性、备份轮转防误删、检索去重/导入时间戳保真、知识图谱持久化与接口边界加固
- **版本性质**：向后兼容补丁版（无 schema_version 变更，仍为 2）

> 本文件供主理人创建 GitHub Release 时参考；完整逐条变更以发版收口后的 [CHANGELOG.md](../CHANGELOG.md) `v6.9.29` 小节为准。版本与弃用规则见 [VERSIONING_AND_DEPRECATION.md](VERSIONING_AND_DEPRECATION.md)。

---

## 1. 核心修复与改进（分领域汇总）

### 1.1 恢复密钥托管故障安全（`key-recovery` / escrow）

- **`create` 防误覆盖（新增 `--force` 确认）**：当默认或 `--escrow-path` 指定的 escrow 文件已存在时，`MindForge key-recovery create` 默认拒绝覆盖并以非零返回码退出，提示旧恢复密钥将作废；确认已备份旧托管文件后加 **`--force`**（或 `--yes`）方可重建。覆盖后旧恢复密钥立即失效，需离线更新保管记录。
- **`reset-password` 跨进程排他锁**：执行期间获取 `<key_file>.lock` 跨进程排他锁，防止并发重置/重加密互相踩踏（运维上仍建议先停掉 daemon/MCP/REST 等写进程）。
- **派生向量加密前置拒绝**：与正常 `rekey` 对齐，若库开启派生加密（`MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived`）或仍存在 v2 `MFv2` sealed 加密派生向量，会在改库前拒绝执行，避免重加密后派生索引与正文密钥不一致。
- **`.rekey-tmp` 失败恢复状态机（核心安全修复）**：修复了 6.9.28 极端失败分支误删 `.rekey-tmp` 预写密钥文件的风险。6.9.29 起**绝不在状态不确定时删除 `.rekey-tmp`**，并按三种真实落盘状态给出明确指引：
  - **数据库已回滚到原密钥**：直接用原口令继续使用；
  - **回滚未完成 / 状态不确定**：报错给出 `.rekey-tmp` 路径，**严禁删除**；先备份 `.db` / `.key` / `.rekey-tmp`，重启 init 时 `_maybe_recover_rekey` 可协助完成未完成替换，或联系支持处理；
  - **数据库与密钥已切到新口令、仅托管更新失败**：直接用新口令正常登录，再运行 `MindForge key-recovery create --force` 为新 DEK 重建托管。
- **CLI 凭据内存卫生**：CLI 读取 `MINDFORGE_PASSWORD` / `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD` 后立即从进程 `os.environ` 清除，减少子进程继承泄露面（shell history 与 `ps` 防护要求不变，优先用 TTY `getpass` 输入）。

### 1.2 盲索引、跨进程一致性与备份轮转防误删

- **盲索引一致性加固**：加强加密库盲索引 `memory_blind_index` 在重加密/换钥与跨进程访问场景下的代际一致性维护，避免陈旧进程在密钥轮换后写入失配索引项（重加密后按新 `key_generation` 正确重建）。
- **备份轮转防误删加固**：进一步强化备份自动轮转（`--keep` / `rotate_backups`）的边界防护，严格限定文件名白名单与真实普通文件，继续防范误删符号链接、子目录、冷备份目录与非备份文件。

### 1.3 检索去重/压缩掩蔽与导入时间戳保真

- **搜索 `compressed_into` 去重顺序修复**：修正压缩/去重结果排序，避免存活副本被同组已压缩条目错误掩蔽；此前被误隐藏的存活记忆恢复正常召回（检索返回条数可能因此恢复为正确值）。
- **对话导入时间戳保真**：ChatGPT / Claude 对话导入器现在保留原始消息时间戳（包括合法的 epoch `0.0`）写入 `created_at`，不再把原始时间误替换为导入时刻。
- **`MindForge.add` 新增可选参数 `created_at`**：允许 Python SDK 调用方在写入单条记忆时显式指定创建时间（缺省保持原行为，完全向后兼容）。

### 1.4 知识图谱持久化与实体匹配

- **知识图谱持久化修复**：修复知识图谱抽取实体/关系在部分写入或重载路径下未可靠落库的问题，重启后图谱数据保持完整。
- **实体匹配准确性改进**：改进实体名匹配与归一化边界，减少相近字符串误合并或漏匹配，提升图谱路检索与实体查询质量。

### 1.5 接口安全与隐私边界

- **REST 慢连接超时防护**：为 REST 服务连接读取增加超时保护，降低慢速客户端占用工作线程（slowloris 类慢连接耗尽）的风险。
- **审计只读检查修正**：修正审计相关操作在只读模式（`MINDFORGE_READONLY=1`）下的权限检查行为，确保只读实例不被审计写路径绕过只读约束。
- **明文库 TOTP 告警**：在未加密库上调用 `register_totp_secret` 时，明确打印告警说明 TOTP 密钥仅保存在内存会话中、进程重启后即失效，消除此前「静默跳过持久化」的盲区（注：重启后 TOTP 校验为 fail-closed 拒绝，不会放行未验证访问）。
- **隐私脱敏/边界正则改进**：改进隐私检测相关正则的边界匹配，减少词内子串误命中与漏识别。

### 1.6 发布与 CI 工作流修复

- **`publish-pypi.yml` 发布门禁与 PyPI 幂等检查对齐**：PyPI 发布 job 的 CI 门禁改为与 `release.yml` 同源调用 `scripts/release_gate.py` 轮询同 SHA 的 CI 结论（修复只取最新已完成结论导致的竞态误判）；PyPI 跳过逻辑改为精确查询 `https://pypi.org/pypi/mindforge-memory/${VERSION}/json` 的 HTTP 状态码，避免顶层 `info.version` 在补发旧版时误判。

## 2. 兼容性与升级注意事项（无 breaking）

- **向后兼容**：补丁版，不改变既有公开 API 调用签名与默认融合策略；`schema_version` 保持 `2` 不变，仅含幂等结构兼容。
- **升级前备份与停写**：先用 `MindForge backup` 做含 DB 与 `.key` 的完整 ZIP 备份，并停掉旧版本常驻进程（`key_generation` 代际纪律）。
- **语义修正提醒**：
  - 导入时间线现在反映原始消息时间而非导入时刻，依赖「按导入时间筛选刚导入记录」的外部脚本需调整过滤口径；
  - `compressed_into` 去重顺序修复后，部分搜索返回数量可能从偏少恢复为正确值；
  - 6.9.29 之前在**加密库**上经 `agent_shared_memories` 写入的异常共享数据，建议检查后清理/重建或经标准接口重新共享。
- **托管与 `.bak` 收尾**：有托管需求的用户建议升级后重跑一次 `MindForge key-recovery create --force` 并演练恢复；普通 `rekey` 后旧 escrow 会失效，需手动重跑 `create --force` 刷新。确认新口令可用后及时清理或离线保管旧 `<key_file>.bak`（旧 `.bak` 配旧口令仍能解开历史备份）。

## 3. 安装与升级命令

```bash
# 1) 升级前先备份（加密库设置口令环境变量）并停止写进程
export MINDFORGE_PASSWORD='你的加密库口令'
MindForge --db-path ~/.MindForge/data/store/memory.db backup -o /safe/path/pre_6929.zip

# 2) 安装固定版本（PyPI 包名为 mindforge-memory）
pip install -U mindforge-memory==6.9.29
# 需要语义向量检索扩展时：
# pip install -U "mindforge-memory[embedding]==6.9.29"

# 3) 重启服务后做健康与数据校验
MindForge --db-path ~/.MindForge/data/store/memory.db doctor
MindForge --db-path ~/.MindForge/data/store/memory.db --json stats
```

- 详细升级与回滚步骤见 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)；托管恢复详细手册见 [RUNBOOK_RECOVERY_KEY.md](RUNBOOK_RECOVERY_KEY.md) 与 [RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)。

## 4. 验证指标（待全量实测后填入）

> 以下占位符由主理人跑完最终全量测试与覆盖率统计后统一替换为实测值。

- **全量测试规模**：pytest 收集 `__PYTEST_COLLECTED__` 项，通过 `__PYTEST_PASSED__` 项、跳过 `__PYTEST_SKIPPED__` 项（0 failed 目标以实测为准）。
- **本机实测覆盖率**：总覆盖率 `__COVERAGE_TOTAL__%`，`encryption.py` 行覆盖率 `__ENCRYPTION_COVERAGE__%`。
- **CI / 发版门禁项**（以 GitHub Actions 与本机发版流水线实测通过结果为准保留）：
  - Ruff 静态检查 0 豁免通过；
  - mypy 1.14.1 门禁覆盖 10 个核心模块、0 error（无 `disable_error_code`）；
  - SQL f-string AST 守卫通过；`bandit` 高危扫描 0 高危；`pip-audit` 依赖漏洞审计通过；
  - wheel 真构建与打包对账测试实跑通过（不 skip）；
  - 干净虚拟环境 wheel 安装冒烟测试通过（含公开导入面与 CLI 可执行入口冒烟）。

## 5. 已知边界（未纳入本补丁版，留待后续版本演进）

本补丁版专注故障安全与数据正确性，以下架构与契约大项**刻意不在 6.9.29 中变更**，避免在热修版引入迁移风险：

1. **KEK / DEK 信封加密（Envelope Encryption）**：当前改口令/重置口令仍需用新 DEK 重加密全库数据；改为 KEK 包裹 DEK（改口令只重包密钥头、不再全库重加密）属于密钥架构大改，留待后续大版本。
2. **普通 `rekey` 自动重写/代际绑定 escrow**：当前普通 `rekey` 后需用户手动重跑 `key-recovery create --force` 刷新托管文件；自动感知并重封装 escrow 属后续演进。
3. **完整 Webhook 持久化 Outbox 队列**：当前 Webhook 投递仍是尽力而为的同步/即时投递路径，完整持久化 outbox、断点重投与死信队列留待后续版本。
4. **`search_multi` 默认融合策略**：为保持首查优先（query-priority）与 `strategy_used` 契约，`search_multi` 默认仍 `"legacy"`（可显式传 `fusion_strategy="rrf"` 或设环境变量切换），统一默认策略留待大版本裁决。
5. **`MemoryConfig` 死字段代码级移除**：历史未接线的 10 个配置字段本版仅保留文档说明，尚未做代码级删除；按 [VERSIONING_AND_DEPRECATION.md](VERSIONING_AND_DEPRECATION.md) 的弃用预告流程，将在充分预告后于 `7.0.0` 移除。
