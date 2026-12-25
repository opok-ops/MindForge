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
- **CLI 凭据环境变量清除**：`key-recovery create` 在取得当前口令后清除进程 env 中的 `MINDFORGE_PASSWORD` / `MINDFORGE_OLD_PASSWORD`；`reset-password` 读取后立即清除 `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD`（并清除残留的旧口令 env `MINDFORGE_PASSWORD`），减少子进程继承泄露面。注意：清除只作用于 MindForge 进程自身环境，**不会撤回已写入的 shell history**，也不防 `ps` 对 `--password` / `--recovery-key` 参数抓取；仍优先推荐 TTY `getpass` 或先 `read -s` 再 export。

### 1.2 盲索引原子性、向量过滤与备份双轮转修复

- **盲索引重建根除丢写窗口与并发风暴**：`rebuild_blind_index` 使用独立锁文件 `<db_path>.blind-index.lock`（非阻塞获取，忙时立即返回 `success=False, error="rebuild lock busy"`，不跨进程排队全扫）与 `_write_gate` 写闸；所有清空、流式计算插入与置 `ready`/写 `key_generation` 均在**同一个 `BEGIN IMMEDIATE` 大事务**内完成，仅最后一次提交。外部写事务被 SQLite 写锁挡到提交后，并在自身业务事务内走增量同步，因此「清空→ready」之间没有任何写事务窗口能丢索引；异常整体回滚后另起小事务标 `stale`，绝不留下假 `ready`。
- **归档恢复同步盲索引与遥测如实化**：`restore_archived` 在同事务内调用 `_blind_index_sync_tx` 同步恢复行索引，恢复后盲索引保持 `ready` 且可立即盲查命中。`fuzzy_search` 返回元数据中 `blind_index`（是否真走盲索引）与 `candidate_coverage`（实际候选覆盖比例）如实计算，新增 `blind_fallback` 标记回退路径；非就绪回退且候选超限时输出一次不含明文的 warning。
- **向量检索过滤下推**：`vector_search` 的 `categories` / `layers` 过滤以参数化 `IN` 下推到 SQL `WHERE`（过滤先于候选堆截断，空列表/`None` 仍为不过滤），修复高选择性过滤时返回条数不足的问题。
- **`db-backup` 双轮转修复**：此前底层 `create_backup` 默认 `auto_rotate=True` 先按 10 份删一次，外层 `_apply_backup_rotation` 再执行一次，导致未传 `--keep` 时也会静默删除第 11 份及更早的备份。现 CLI 备份阶段显式关闭内层轮转，仅由外层按 `--keep` / `MINDFORGE_BACKUP_KEEP` 执行一次（未指定时默认不删除旧备份）。
- **跨 Agent 共享记忆加密修复**：加密库下 `agent_shared_memories` 此前硬编码写入 `encrypted=0` 并向 FTS 写明文。现加密库写 `encrypted=1` 与密文列、绝不写明文 FTS，同步盲索引并在同一事务提交（审计也并入同事务）；去重按解密后明文比对，返回预览仍为明文，非加密库行为完全不变。

### 1.3 检索去重/压缩掩蔽与导入时间戳保真

- **搜索 `compressed_into` 掩蔽与去重键修复（B-11 / B-1）**：主检索与补盲路统一**先过滤 `compressed_into` 再登记去重集合**，避免已压缩源先占位把存活副本挤掉；去重键由主路 `hash(content_text)`（int）与补盲路 str 混用统一为字符串 `content_text`（消除哈希碰撞与类型不一致导致的去重失效或误掩蔽）。补盲路同样过滤压缩源。修复后 `mf.search` / `search_broad` / `QueryEngine.search` 不再因同组压缩条目标记不同而误隐藏存活副本（返回条数可能从偏少恢复为正确值）。
- **对话导入时间戳保真（B-2）**：ChatGPT / Claude 对话导入器现在保留原始消息时间戳（包括合法的 epoch `0.0`）写入 `created_at`，不再把原始时间误替换为导入时刻；非法/`NaN`/`inf` 时间回退当前时间。
- **`MindForge.add` 新增可选参数 `created_at`**：底层 `StorageEngine.add_memory` 同步在签名末尾新增 `created_at: Optional[float] = None`。`None` 取当前时间（原默认），`0.0` 精确保留；`bool`、非数值、`NaN`/`inf` 抛 `ValueError`。`updated_at` / `last_accessed_at` 仍为当前时间，既有位置与关键字调用完全兼容。

### 1.4 知识图谱与检索元数据真实性

- **实体类型持久化（B-3）**：知识图谱新建实体按抽取到的具体类型落库；已存在 `general` 实体升级为具体类型时在锁内执行参数化 `UPDATE knowledge_graph SET entity_type = ?` 持久化，关闭重开后类型不再回落为 `general`。
- **路径边权连乘（B-4）**：`KnowledgeGraph.find_path` 修复此前丢弃边权、`total_weight` 恒为 `1.0` 的问题，`GraphPath.total_weight` 现在返回该 BFS 最短跳数路径上各边权重的连乘值（单边 weight=2.0 返回 2.0；BFS 仍优先最少跳数，非全局最大乘积路径），返回字段与类型不变。
- **实体匹配防子串误配（B-8）**：匹配顺序改为 ①大小写归一精确相等 → ②含 ASCII 字母数字实体按 `(?<![A-Za-z0-9_])...(?![A-Za-z0-9_])` 词边界匹配（非 ASCII 中文名保留子串匹配）→ ③候选按名称长度最长优先。`AI` 不再误配 `OPENAI`、`alice` 不再误配 `Alicia`，减少写入共享 `graph_relations` 的脏关系边。
- **`search_broad` 融合元数据如实标注**：`retrieval_meta` 新增权威布尔字段 **`fusion_applied`**——只有真正经 `search_multi` RRF 合并返回时才为 `True`（`fusion_strategy="rrf"`）。非空但未走 RRF 直接回退单路 `search` 的结果标 `fusion_strategy="single"`、`fusion_applied=False`；空结果集为兼容既有默认策略断言保留请求策略名，但同样标 `fusion_applied=False`。判定结果是否真经过 RRF 请以 `retrieval_meta["fusion_applied"]` 为准。
- **加密标志同步**：存储 setter `_set_encryption(engine)` 在写闸内同步 `self.encrypted = (engine is not None)` 并清空记忆缓存，避免引擎置空后 `encrypted` 布尔残留不一致。

### 1.5 接口安全与隐私边界

- **REST 慢连接超时防护（S-4）**：`BoundedThreadingHTTPServer` 新增 `request_queue_size = 128` 与连接读超时 `request_timeout`（环境变量 **`MINDFORGE_HTTP_READ_TIMEOUT`**，默认 **15.0 秒**，非法/非有限/<=0 值回退 15.0）。handler `setup()` 即对 socket 设置超时，慢 header/body 连接不再无限占用 50 个并发槽位；413 请求体 drain 的 2 秒短超时结束后恢复 drain 前超时值（不再恢复成 `None` 无限阻塞）；请求体读取超时返回 HTTP **408** 并关闭连接（防二次发包哨兵保护）。超时/断连仅记简短 warning。
- **`/api/audit` 只读可见性过滤与参数校验（B-6 / B-5）**：带 `actor` 的审计查询此前逐条调用 `mf.get(...)` 做可见性过滤，导致每次查询都更新被引用记忆的 `access_count`/`last_accessed_at`、触发过期自动写库与审计写入并解密正文。现改为 `_filter_audit_readable` 批量只读检查（保留 trash/过期过滤、`privacy_engine.check_access` 与压缩摘要源所有权链路判定），零 `access_count` 副作用与零解密。`since` 参数与 `_safe_float` 增加 `math.isfinite` 校验，非法/`NaN`/`inf` 回退默认（`since` 回退 `0.0`）。
- **Webhook 4xx 停止重试**：事件总线 urllib 降级投递路径遇到 4xx（含 `urllib.error.HTTPError` 4xx）立即停止重试并返回失败结果，与 `requests` 路径一致；5xx 与网络异常仍按原指数退避重试。
- **`cmd_export` 死分支清理（B-10）**：删除导出函数中不可达/未校验路径的 `else` 死分支，不支持格式明确报错并返回退出码 1。
- **明文库 TOTP 告警（B-7）**：在未加密库或 `encrypt()` 失败退化为内存缓存时调用 `register_totp_secret`，明确 `logger.warning` 说明密钥仅保存在内存会话、进程重启后失效，消除「静默以为已持久化」的盲区（日志不含密钥明文；重启后 TOTP 校验仍 fail-closed）。
- **隐私数字正则边界（B-9）**：手机号/身份证/银行卡正则改用数字前后向断言 `(?<!\d)` / `(?!\d)`（未加 Luhn）：紧贴中文的数字串可正常命中，而 20 位长订单号内的子串不再误报手机号或银行卡。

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

## 4. 验证指标（本机 Windows 全量实测 + 远端 CI）

- **全量测试规模**：pytest 收集 `2385` 项，通过 `2368` 项、跳过 `17` 项（既有环境/平台条件跳过），**0 failed**（耗时约 6 分 12 秒，含 wheel 真构建对账 6/6 实跑）。
- **本机实测覆盖率**：总覆盖率 `79.36%`（门禁 ≥75%），`encryption.py` 行覆盖率 `93.96%`（门禁 ≥85%）；`fusion.py` `100.0%`、`backup_retention.py` `97.14%`（均 ≥85%）。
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
