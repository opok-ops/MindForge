# MindForge v6.9.30 发布说明（6.x 系列最终版）

- **版本**：`v6.9.30`（PyPI 包 `mindforge-memory` / Python 包 `mindforge`）
- **发布日期**：`2026-12-26`
- **主题**：6.x 系列最终封版——盲索引增量同步异常安全、审计只读过滤 fail-closed、跨 Agent 共享分类参数修复、REST 413 连接回收与发布流水线串行防重
- **版本性质**：向后兼容补丁版（无 `schema_version` 变更，仍为 `2`），**也是 6.x 产品线的最终封版版本**

> ## ⛳ 6.x 系列最终版声明（EOL 封版）
>
> **6.9.30 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。**
>
> - 本项目**不会**再创建 `v6.9.31`、`v6.10.0` 或任何其他 6.x 新版本号与新 tag；`v6.9.29` 及更早历史 tag 保持原样不动。
> - `mindforge/core/version.py` 中的 `NEXT_MAJOR_TARGET` 保持 **`"7.0.0"`**；下一主线版本为 `7.0.0`（留给未来规划，本次发布不创建 `7.0.0`）。
> - 版本与弃用完整规则见 [VERSIONING_AND_DEPRECATION.md](VERSIONING_AND_DEPRECATION.md)，升级操作步骤见 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)。完整变更记录以 [CHANGELOG.md](../CHANGELOG.md) `## [6.9.30] - 2026-12-26` 小节为准。

---

## 1. 本次收编的修复与改进

### 1.1 盲索引增量同步异常安全（`search_vector.py`）

- **杜绝「ready + 残缺索引」**：基线 `_blind_index_sync_tx` 在同步失败时只捕获 `sqlite3.Error` 并在当前业务事务内调 `_blind_mark_stale(conn)` 后静默返回——若调用方继续 `commit()`，半截盲索引删除/插入会与业务数据一起落库且状态仍为 `ready`。
- **6.9.30 行为**：同步任一步骤抛错（包括 `sqlite3.Error` 与分词/HMAC 等非 sqlite 异常）时：
  1. 执行 `conn.rollback()` 回滚当前连接未提交事务（连同半截盲索引写入一并撤销）；
  2. 确认 `not conn.in_transaction` 后，用**独立小事务**写入并提交 `blind_index_state = 'stale'`（避免 `stale` 标记随业务回滚一起丢失）；
  3. **原样重新抛出异常**，不吞错、不伪装成功；若回滚本身抛 `sqlite3.Error`，直接向上抛出、绝不继续 `commit()`。
- **调用方事务边界核对与补强**：
  - `add_memory`、`batch_add`、`restore_archived` 均带 `@_with_rollback`，异常穿透后外层再次确保回滚并向上抛错；
  - `agent_shared_memories` **新增 `@_with_rollback` 装饰器**（方法签名不变），同步失败或写循环其他阶段异常均整体回滚，不会在连接上留下悬挂未提交插入被后续写夹带提交；
  - `update_memory` 修复 `save_version` 内部 `conn.commit()` 提前提交主事务的隐患：`save_version` 调用块移至 `conn.commit()` 与 `_add_audit("update")` **之后**（传入的仍是更新前 `old_entry` 内容）。现在盲索引同步失败时业务 UPDATE 真正回滚，记忆正文保持旧值、索引状态落为 `stale`、不写半截 update 审计；`save_version` 本身仍按「保存失败不影响主流程」容错。
- **`rebuild_blind_index` 不误回滚外层事务**：基线 `if conn.in_transaction: conn.rollback()` 会静默回滚调用方外层未提交业务写。现改为：若连接存在未提交事务，记录 warning 并返回 `{"success": False, "indexed": 0, "error": "active uncommitted transaction on connection"}`，不触碰外部事务。调用约束：请在独立事务上下文调用 `rebuild_blind_index()`，不要在外层未提交写事务内调用。自动触发重建的检索路径（`fuzzy_search`）只做过 SELECT，不受影响。

### 1.2 跨 Agent 共享分类参数绑定修复（`analytics_extra.py`）

- `agent_shared_memories(from_agent, to_agent, categories=...)` 此前 `placeholders` 按 `len(categories)` 生成，参数却只绑 `categories[:10]`，当传入超过 10 个分类时 SQLite 抛 `sqlite3.ProgrammingError`（绑定数不符）。
- 现先 `categories = categories[:10]` 截断，再按截断后的长度生成占位符并追加参数：传入 12 个分类可正常查询，只共享前 10 个分类，分类过滤本身按值正确生效。`categories=None` 或 `[]` 仍表示不过滤。

### 1.3 审计只读过滤 fail-closed（`server.py`）

- `_filter_audit_readable` 基线兜底是 fail-open：`not caller` 或 `storage`/`privacy` 缺失、缺少 `_get_conn`/`_row_to_entry` 方法时原样返回 `entries`。
- 现改为 **fail-closed**：`not caller` 一律返回 `[]`；`storage`/`privacy` 缺失或缺少上述方法返回 `[]`；`caller` 非空且 `entries` 为空时返回原空列表。
- `/api/audit` 路由处既有的 `if caller:` 分支判断**保持不变**（本地无认证单属主模式下 `caller == ""` 仍走本机全量可见语义），正常已认证调用者的只读可见性过滤（排除 trash/过期/无权限记忆、不改 `access_count`、不解密正文）完全不变。本次修改的是只读过滤兜底，**不涉及** `MINDFORGE_READONLY` 环境变量或只读模式开关的语义变化。

### 1.4 REST 413 drain 不完整时关闭 keep-alive 连接（`server.py`）

- 413 分支在 2 秒短超时内排空超大请求体后，若 `drained < content_length`（未读满客户端声明的请求体长度：drain 超时、客户端提前 EOF 或超出 drain 上限），设置 `self.close_connection = True`，发送单次 413 响应后关闭 TCP 连接，防止残留请求体字节被当作下一请求解析而污染 keep-alive 连接。
- 若客户端在 drain 内发齐了全部声明字节（`drained == content_length`），连接保持可用；drain 前 socket 超时值照常恢复，二次发包哨兵 `_BODY_RESPONSE_SENT` 不变。

### 1.5 发布工作流并发收敛（`publish-pypi.yml` / `release.yml`）

- 两个工作流均新增顶层 `concurrency`，且统一设置 `cancel-in-progress: false`（绝不中途取消正在进行的发布）：
  - `publish-pypi.yml`：`group: release-publish-${{ github.workflow }}-${{ github.event.release.tag_name || github.event.workflow_run.head_branch || github.event.inputs.ref || github.ref_name }}`——`release: published` 与标签触发的 `workflow_run` 路径的规范化目标 tag 一致，归入同一组串行排队；不同 tag 组名不同，互不取消。后执行的 run 通过既有的 PyPI 目标版本 JSON HTTP 200 检查命中 `skip=true` 幂等跳过上传，消除 TOCTOU 并发双传 409。
  - `release.yml`：`group: release-publish-${{ github.workflow }}-${{ github.event.inputs.tag || github.ref_name }}`——同一标签的 push / 手动 dispatch 串行排队，避免并发 `gh release create` 产生 422 红色记录。
- `publish-pypi.yml` 中 `release_gate.py` 前的 `GH_TOKEN: ${{ github.token }}`、CI 门禁与 PyPI JSON HTTP 200 幂等检查逻辑均原样保留。

## 2. 弃用预告（面向 7.0.0 正式公告）

本次借 6.x 最后窗口履行 `VERSIONING_AND_DEPRECATION.md` §2.2 的正式预告义务：**废止** `MemoryConfig` 文档中此前「上述字段保留原默认值、不删除、不发 deprecation warning」的承诺。计划于 `7.0.0` 移除以下 **10 个**未接线字段：

`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled`。

- **替代方式**：手动巩固显式调用 `m.consolidate()`；向量维度由嵌入后端决定；事件与 Webhook 用 `EventBus.configure_from_dict` / `EventBus` 方法配置。
- **7.0.0 配套约束**：`MemoryConfig` 改为 `kw_only=True`；读取旧配置/旧备份 `config.json` 时对未知或已删键忽略并记录 warning 日志；6.9.x 备份 ZIP 跨大版本恢复兼容底线保持。
- **代码行为如实说明**：`6.9.30` 运行时**尚未**加入 `DeprecationWarning` 代码（默认值、保留字段、不告警行为与 6.9.29 一致）；代码级 `DeprecationWarning` 与字段移除在 `7.0` 主线实现。

## 3. 兼容性与升级要点

- **无 Breaking 变更、无 schema 迁移**：`schema_version` 仍为 `2`（`StorageEngine._LATEST_DB_VERSION = 2`）；公开类与方法签名 100% 不变（`test_v6928_storage_split.py` 签名快照通过）。
- **升级命令**：先完整 ZIP 备份并停写进程，再执行：
  ```bash
  python -m pip install --upgrade "mindforge-memory==6.9.30"
  ```
- **盲索引 `stale` 恢复**：若因历史异常或本次故障注入保护导致索引状态为 `stale`，检索会自动回退窗口扫描（结果仍正确，仅候选窗口受限），可在方便时显式调用 `storage.rebuild_blind_index()` 恢复 `ready`（注意不要在已有未提交写事务时调用）。

## 4. 质量与验证实测数据

- **全量测试**：pytest 收集 **2401** 项，结果 **2384 passed / 17 skipped / 0 failed**（17 项跳过均为本机 Windows 预期的 POSIX 权限/symlink、数据集与可选向量模型环境跳过；净增 16 项回归契约，全部位于 `tests/test_v6930_final_patch_fixes.py`，并同步更新 `tests/test_v6927_api_security.py` 中 413 后连接关闭兼容断言）。
- **覆盖率**：总覆盖率 **79.37%**（门禁 ≥75%）；`encryption.py` **93.96%**、`fusion.py` **100.00%**、`backup_retention.py` **97.14%**（门禁均 ≥85%）。
- **静态与安全门禁**：`ruff check mindforge tests scripts` 全过；`mypy --config-file mypy.ini`（10 模块）0 问题；`bandit -r . -x tests,.venv,venv,website,examples -lll` High 0；`scripts/check_sql_fstring.py` PASS（0 unsafe SQL 表达式）；`scripts/check_docs_consistency.py` PASS。
