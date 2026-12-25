# GDPR 合规工具包（v5.7.6 引入，v6.9.27 安全口径更新）

MindForge 是本地优先的 Agent 记忆系统。自 v5.7.6 起提供三件套 GDPR 工具，
面向「数据可携权」「知情权盘点」与「被遗忘权」，配合 Bi-temporal 事实时序
（`valid_from` / `valid_to`），使事实可以随时间正确演化、被取代或永久删除。

> 说明：本工具包是**工程能力**，帮助应用层满足 GDPR 的数据主体权利流程；
> 不构成法律意见。部署方仍需自行完成合规评估与留痕。
>
> **v6.9.27 重要变更摘要**：
> 1. `gdpr_erase_all` **默认备份失败即中止删除（fail-closed）**（此前仅告警仍继续删除）；需显式 `force=True`（Python 门面与 Storage 层均支持）或 `backup=False`（`backup=False` 为显式跳过备份；`force=True` 为容忍备份过程失败后继续）才能跳过/容忍备份失败继续删除。密钥文件副本备份失败同样视为备份失败。
> 2. `gdpr_report` 在保留原有 `data_categories` 5 个键的基础上，新增 **`table_counts`（覆盖与实际擦除范围一致的 17 张表）** 与 `tables_tracked`（=17）。
> 3. 加密库中 `memory_evolutions.from_preview`/`to_preview`/`reason` 与 `memory_notes.content` 自 v6.9.27 起**默认加密存储**（`"MFENC1:"` 前缀，读取透明解密，兼容历史明文行；`rekey` 同步重加密并收敛历史明文行）。

---

## 1. 数据报告：`gdpr-report`

盘点当前库内保存了哪些数据类别、各多少条、是否加密、本地存储状态，
以及本工具包可行使哪些权利。

```bash
MindForge gdpr-report --json
```

Python：

```python
from mindforge import MindForge
m = MindForge(db_path="./data/memory.db", encrypted=True)  # 加密库按环境变量 MINDFORGE_PASSWORD 解锁
print(m.gdpr_report())
```

返回字段：

| 字段 | 含义 |
|---|---|
| `generated_at` | 报告生成时间戳（Unix 秒） |
| `db_path` | 数据库文件名（`os.path.basename`，不暴露完整目录路径） |
| `local_only` | 是否仅本地存储（`True`） |
| `encrypted_at_rest` | 是否启用 AES-256-GCM 正文静态加密 |
| `data_categories` | 兼容既有消费方的 **5 个统计键**：`memories`（记忆条目数）、`memory_versions`（版本历史）、`memory_links`（关联关系）、`audit_log`（审计日志）、`archived_memories`（归档条目） |
| `table_counts`（v6.9.27 新增） | **覆盖全部 17 张受管表的精确行数统计**，键名即下方 17 张表的表名（与擦除范围一一对应） |
| `tables_tracked`（v6.9.27 新增） | 受管表数量，固定为 `17` |
| `retention_mechanisms` | 保留机制（`trash` 回收站、`ttl_expires_at` TTL 过期、`bi_temporal_valid_to` Bi-temporal 失效窗口） |
| `rights_exercisable` | 可行使权利（`export_all` / `erase` / `delete_memory` / `purge_trash`） |

> **口径区分**：`data_categories` 为了向后兼容只保留 5 个键；查看「库里究竟哪些个人数据表还有多少行」请以 17 表齐全的 `table_counts` 为准。另：`data_categories`/`table_counts` 只统计行数，不展示正文明文。

## 2. 数据可携权：`gdpr-export-all`

```bash
MindForge gdpr-export-all ./gdpr_export.json
```

Python：

```python
data = m.gdpr_export_all()
# data["format"] == "mindforge-gdpr-export"
# data["memories"], data["memory_versions"], data["memory_links"],
# data["audit_log"], data["archived_memories"]
```

**导出范围（诚实边界，勿与 17 表擦除/统计混淆）**：
- 当前 `gdpr_export_all()` 的返回字典固定导出 **5 张表**：`memories`、`memory_versions`、`memory_links`、`audit_log`、`archived_memories`（`tags` / `metadata` / `details` 等 JSON 字符串字段已反序列化为对象/数组）。`gdpr-report` 的 17 表 `table_counts` 或 17 表擦除**不等于**导出函数已导出全部 17 张表——`memory_notes`、`knowledge_graph` 等其余派生表如需交付给数据主体，需另行调用对应导出接口（如 `export-graph`、`export-json`、审计导出等）补齐（v6.9.27 最终代码中 `gdpr_export_all` 仍保持导出原 5 表）。
- **加密库导出物仍是敏感数据**：
  - 对 `memories` 等表，底层 `_all()` 直接 `SELECT *` 返回数据库行原始列值（含 `ciphertext`/`nonce`/`salt` 等密文列，以及未加密的元数据列）；`memory_notes.content` 与 `memory_evolutions` 预览字段若走底层裸行读取，带 `"MFENC1:"` 前缀的密文行在原始字典里同样呈密文形态，但**历史明文兼容行或明文库行可能是明文**，KG 实体与审计明细本身即为明文。
  - 该 JSON 文件落盘后**不再受 SQLite 静态加密保护**，必须按与记忆正文**同等敏感级别**处理：限制文件权限（建议 `0600`）、加密传输、在交付确认后安全销毁。

## 3. 被遗忘权：`gdpr-erase`

永久删除当前库中的**全部个人数据**，不可逆。默认（`backup=True`）先创建完整数据库在线备份并复制密钥文件副本，再执行删除。

### CLI

CLI 的 `--force` 是「确认执行不可逆删除」的确认开关（不带 `--force` 命令直接退出码 1 拒绝执行）；`--no-backup` 是显式跳过擦除前备份的开关（传给底层 `backup=False`）。

```bash
# 不带 --force 会拒绝执行（退出码 1）
MindForge gdpr-erase
# 确认执行（默认先自动创建备份；备份失败则中止删除）
MindForge gdpr-erase --force
# 显式不创建擦除前备份（确认数据可丢弃或已有外部备份的极端场景）
MindForge gdpr-erase --force --no-backup

# 加密库非交互环境先提供解锁口令：
MINDFORGE_PASSWORD='你的强口令' MindForge --db-path /path/to/memory.db gdpr-erase --force
```

### Python

```python
# 1) 默认路径：先备份（含 .key 副本到备份同目录 memory_backup.key），备份或密钥副本失败即抛 RuntimeError 中止删除
result = m.gdpr_erase_all(backup=True)

# 2) 显式跳过备份（调用方自负后果，不创建新备份直接删）
result = m.gdpr_erase_all(backup=False)
```

关于 `force=True` 参数（准确签名边界）：
- 底层 `StorageEngine.gdpr_erase_all(backup=True, actor=..., key_file=None, force=False)` 自 v6.9.27 起支持 `force`：**当 `backup=True` 且备份过程失败（含 `create_backup` 失败、密钥副本拷贝失败）时，默认 `force=False` 抛 `RuntimeError("GDPR 擦除已中止：...")`；只有显式 `force=True` 才会记录告警并继续执行删除**。
- Python 门面 `MindForge.gdpr_erase_all(backup=True, actor='gdpr_erase', force=False)` 已完整透传 `force` 至 Storage 层。即：备份失败但仍需继续擦除时，可直接调用 `m.gdpr_erase_all(force=True)`（默认仍先尝试备份，失败则告警继续）；完全不想尝试备份则调用 `m.gdpr_erase_all(backup=False)`。

返回结构与结果说明：

| 返回键 / 行为 | 说明 |
|---|---|
| `result["deleted"]` | 字典：17 张表各自的删除行数（若表不存在等 `OperationalError` 记 0） |
| `result["backup"]` | 成功创建擦除前备份时的路径；`backup=False` 或 `force=True` 容忍失败后为空字符串 `""` |
| FTS5 索引 | 执行 `INSERT INTO memory_fts(memory_fts) VALUES('delete-all')` 清空全文索引（加密库该表本就为空） |
| 缓存与访问挂账 | 清空进程内记忆缓存 `_memory_cache` 与待落库访问计数 `_access_pending` / `_access_last_flush` |
| 审计记录 | `audit_log` 表在擦除循环中被清空；随后当前连接会写入一条 `gdpr_erase` 动作的新审计行（含删除计数与备份路径），作为擦除执行留痕 |

### 擦除的 17 张表完整清单（按外键依赖顺序，子表在前）

1. `memory_links` — 记忆间关联
2. `memory_versions` — 历史版本快照
3. `memory_notes` — 记忆笔记（含 v6.9.27 `MFENC1` 加密正文列）
4. `review_schedules` — 复习排期
5. `memory_evolutions` — 演变历史（含 `from_preview`/`to_preview`/`reason`）
6. `memory_embeddings` — 向量嵌入（无论 v1 明文 float32 还是 v2 `MFv2` 加密向量）
7. `graph_relations` — 图谱关系边
8. `knowledge_graph` — 知识图谱实体（明文派生实体与描述）
9. `memory_snapshots` — 记忆快照
10. `memory_templates` — 记忆模板
11. `drama_series` — 剧作系列
12. `drama_scenes` — 剧作场景
13. `drama_characters` — 剧作角色
14. `drama_lines` — 剧作台词
15. `audit_log` — 审计日志（擦除后会写入一条新的 `gdpr_erase` 留痕记录）
16. `archived_memories` — 归档记忆
17. `memories` — 记忆主表（含回收站条目）

表名写入 SQL 前均经过 `_GDPR_TABLES` 白名单校验（v6.9.21 起），防止标识符注入。

> **v6.9.28 补充：派生盲索引表 `memory_blind_index` 的清理与计数口径**
> - `memory_blind_index` 是 v6.9.28 为加密库模糊检索新增的**第 18 类派生加密检索结构**（只存由 DEK 域分离派生子密钥计算的 HMAC token 哈希与 `memory_id`，不存明文词项）。
> - **擦除**：`gdpr_erase_all` / `gdpr-erase` 在擦除上述 17 张主业务/元数据表之外，会对该表额外执行 `DELETE FROM memory_blind_index` 整体清空（见 `mindforge/core/storage_engines/privacy_gdpr.py`），避免检索词项哈希残留；其删除行数**不计入** `result["deleted"]` 的 17 表字典。
> - **rekey 联动**：`rekey` 在换钥事务内同步清空 `memory_blind_index` 并将状态标记为 `stale`（旧 DEK 派生的 HMAC 立即失效），随后按新密钥代际（`key_generation`）流式透明重建（`rebuild_blind_index()`，重建期间状态为 `building`）。
> - **`table_counts` 口径不变**：`gdpr_report.table_counts` 仍按对外契约返回上述 17 张表的行数与 `tables_tracked = 17`（不含派生索引表 `memory_blind_index`），与 `tests/test_v6927_core_security_storage.py` 中 `test_gdpr_report_17_tables_and_legacy_categories` 契约一致。

## 4. 派生数据与静态加密边界（与 GDPR 相关的同等敏感级要求）

加密库的正文加密（含 v6.9.27 新增的 `MFENC1:` 文本列加密）**不改变其余派生数据的敏感级别**：

- `MFENC1:` 格式为 `"MFENC1:" + JSON(EncryptedBlob.to_dict())`（其中 `EncryptedBlob.to_dict()` 含密文、nonce、salt 与 `kdf_params`），仅作用于**加密库**中的 `memory_evolutions.from_preview`/`to_preview`/`reason` 与 `memory_notes.content`；明文库或空串/None 保持原值。非加密库不会对这些列加密。
- 开启 `MINDFORGE_ENCRYPT_DERIVED=1` **只额外加密向量 embedding**（v2 `MFv2` blob），**不会**加密 `knowledge_graph.entity/description`、`audit_log.details`、`valid_from/valid_to` 与 `created_at` 等时间元数据。
- 因此 `gdpr-report` 返回的加密状态、`table_counts` 中的明文派生表，以及擦除前生成的备份文件（数据库快照 + `memory_backup.key`）都**包含明文派生数据**。备份与密钥副本同等敏感，须加密存放、限制访问并在合规确认期结束后及时销毁。
- 若已开启向量派生加密或库内存在 v2 向量，`rekey()` 会 fail-closed（见 [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)）；这不影响 `gdpr-erase` 本身（擦除前备份由 `create_backup` 在线快照完成）。

## 5. Bi-temporal 事实时序

配合 GDPR 的生命周期治理，v5.7.6 为记忆条目增加两个时间维度：

| 字段 | 含义 |
|---|---|
| `valid_from` | 事实生效时间（0 = 始终生效） |
| `valid_to` | 事实失效时间（0 = 尚未失效） |

- `add(..., valid_from=ts, valid_to=ts)` / `update(..., valid_from=..., valid_to=...)`：写入时指定有效窗口；
- `valid_at(timestamp)`：as-of 查询，返回该时刻仍有效的事实（CLI `MindForge valid-at --ts <ts>`，API `GET /api/valid-at?ts=<ts>`，MCP `memory_valid_at`）。注意加密库检索主路径的 temporal 第 5 路跳过与 `valid_at` 显式按窗口查询是两回事；
- `supersede(old_id, new_content)`：**事实取代而非删除**——关闭旧事实的开放窗口（`valid_to = now`），创建继承旧字段的新事实，建立 `supersedes` 关联，旧版本历史完整保留（CLI `MindForge supersede <id> <内容>`，MCP `memory_supersede`）。被取代的旧事实与历史版本仍保存在库中（并计入 `table_counts`），数据主体行使删除权时需用 `gdpr-erase` 或单条硬删除清理，不能仅靠 supersede 替代删除权。

## 6. 限制与合规建议（数据地图之外必须人工清理的部分）

`gdpr-erase` 只作用于**当前指定的这一个 SQLite 数据库文件**（清空上述 17 张表，并额外清空 v6.9.28 派生盲索引表 `memory_blind_index`）。以下数据**不在单次 `gdpr-erase` 自动覆盖范围内**，部署方必须纳入自己的数据地图逐一清理：

1. **擦除前自动备份与历史备份**：`create_backup` 生成的快照、复制出的 `memory_backup.key`、CLI `backup`/`db-backup` 产生的 ZIP 或数据库副本、`export-json` 导出的加密/明文 JSON、Markdown/CSV/Obsidian 明文导出。删除源库不会让备份自动消失；若备份里仍有同一数据主体数据，必须在备份保留期届满时销毁。
2. **Preview Channel 独立预览库**：`preview-open` 打开的并行 Preview Channel 使用**独立 SQLite 预览库**（不写入稳定主库）。若预览库中存放过相关个人数据，需对相应预览通道执行 `preview-close`（`purge=True`）并删除其独立库文件。
3. **外部派生数据与外发内容**：导出的技能包、记忆护照文件、Webhook 已推送给第三方的负载、导入前留在原平台（ChatGPT/Claude 等）的原始数据，以及宿主机文件工作区同步出去的 `.md` 文件。本地擦除不能撤回已外发的数据，需通知接收方删除或按其删除流程处理。
4. **日志文件**：应用运行日志默认剥离搜索词与记忆 ID，但若此前开启 debug 日志或自定义日志，请检查日志目录中的残留。
5. 建议将 `gdpr-report`（含 17 表 `table_counts`）结果与删除凭证（备份文件名、时间戳、`gdpr_erase` 审计行）一并归档，作为权利请求处理留痕，并记录外部副本的清理工单号。
