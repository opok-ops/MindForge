# 升级与数据库迁移指南（Upgrade & Migration）

MindForge 有两类「版本」概念，升级时**千万不要混淆**：

| 概念 | 存放位置 | 当前取值（以代码为准） | 说明 |
|---|---|---|---|
| 软件版本 | `mindforge/core/version.py` 的 `__version__`（`pyproject.toml` dynamic version 读取） | 当前版本 `6.9.30` | PyPI 包版本（包名 `mindforge-memory`），如 `6.9.30`（**6.9.30 为 6.x 系列最终封版版本**） |
| Schema 迁移版本 | SQLite `schema_version` 表（`id=1` 的 `value`） | `StorageEngine._LATEST_DB_VERSION = 2`（SQL 脚本 `0001_baseline`、`0002_v676`） | SQL 迁移脚本编号（1 → 2），**不是 6.x 软件版本号** |

此外，除了 `0001`/`0002` 这类带版本号 SQL 迁移，MindForge 在打开旧库时还会执行幂等的结构兼容补列（例如历史版本的 `valid_from`/`valid_to` 等 `ALTER TABLE ... ADD COLUMN` 与 `CREATE INDEX IF NOT EXISTS`）。因此「从很老的版本升级」既包含软件包替换，也包含首次打开时的自动补列与显式 SQL 版本迁移。

## 升级前必读（硬性约束）

1. **先备份，再升级**：
   - 升级前用 `backup` 做一份**完整 ZIP 备份**（含 DB 快照与 `.key`）：
     ```bash
     export MINDFORGE_PASSWORD='你的加密库口令'   # 加密库必设
     MindForge --db-path /path/to/memory.db backup -o /safe/path/pre_upgrade_$(date +%Y%m%d).zip
     ```
   - 原因：迁移内部自动备份只写 `.db` 快照（不含 `.key`），且旧版本代码**不保证能读新版本写入的新格式**（回滚软件包版本需要同时回滚数据库与 `.key`）。
2. **单库单写进程**：升级与迁移期间必须停掉所有访问该 DB 的 MCP、REST、daemon 和其他 Python 脚本。并发写不仅可能锁库，v6.9.27 的 `key_generation` 校验还会让持有旧密钥缓存的进程在写入/rekey 时 fail-closed 抛 `SecurityError`。
3. **特别注意 v5.5.7 及更早的实验性 HMAC-XOR 库**：实验性降级加密（`EXPERIMENTAL_HMAC_XOR`）自 v5.5.7 已移除且不再可解。若极老库曾开启过它，必须在能读它的老版本环境里先导出明文 JSON 再用新版本导入。
4. **注意 Python 依赖版本**：`pyproject.toml` 要求 Python ≥3.10、`cryptography>=50.0.2,<52`；要语义向量检索需额外装 `pip install "mindforge-memory[embedding]"`。
5. **区分默认 DB 路径**：CLI/MCP 默认 `~/.MindForge/data/store/memory.db`；Python `MemoryConfig` 默认 `./data/memory.db`。升级命令务必显式传 `--db-path`（放在子命令之前）或 `db_path=`。
6. **v6.9.28 特有升级注意事项**：
   - **RRF 默认切换**：`search_broad` / `search_enhanced` 默认改为标准 RRF（`rrf_k=60.0`），其 `relevance_score` 量纲为约 `0.016–0.05` 而非原始相似度。若业务层按固定相似度阈值二次过滤，请传 `fusion_strategy='legacy'` 或设 `MINDFORGE_FUSION_STRATEGY=legacy`，或改用前 K 名次筛选。`mf.search` 与 `search_multi` 默认不变。
   - **`storage.py` 物理拆包**：`StorageEngine` 外观签名与模块级导出完全不变，但内部实现拆在 `mindforge/core/storage_engines/` 11 个 mixin 文件中；外部若用私有路径 `mindforge.core.storage.<私有符号>` 请优先改用公开导入面，升级前务必做完整 ZIP 备份。
   - **盲索引磁盘与 rekey**：加密库会自动建 `memory_blind_index`（派生 keyed-hash 索引，明文词项不落盘），占用额外磁盘；`rekey` 会自动按新密钥代际重建。不需要时设 `MINDFORGE_BLIND_INDEX=0`。
   - **可选密钥托管**：如需遗忘口令找回能力，可在升级后执行 `MindForge key-recovery create` 生成 escrow 与 `MFREC1-` 恢复密钥（详见 `RUNBOOK_RECOVERY_KEY.md`）；不开启则保持纯口令派生模型不变。

## 升级到 7.0.0（MAJOR · Breaking 迁移专节）

> **状态说明（2026-12-29 回填）**：`7.0.0` 未单独打 tag 或发 PyPI，其全部变更已包含在已正式发布的 **`7.0.1`**（tag `v7.0.1`、GitHub Release、PyPI `mindforge-memory==7.0.1`）中。安装请使用 `pip install -U mindforge-memory==7.0.1`（或 `pip install -U mindforge-memory`；已发布版本以 `pip index versions mindforge-memory` 查询为准）。数据库 `schema_version` 保持 `2` 不变。

### Breaking 清单

1. **`MemoryConfig` 10 个未接线字段已删除**：`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled` 不再存在于 dataclass 字段或实例属性上。代码中直接 `MemoryConfig(auto_consolidate=...)` 会抛 `TypeError`（这些字段此前从未接入运行时读取，删掉它们不改变实际调度/向量/事件行为）。
2. **`MemoryConfig` 全面 `kw_only=True`**：禁止一切位置参数构造，防止删除中间字段后原有位置参数错位绑定。

### 代码与配置迁移对照

| 6.9.x 写法 | 7.0.0 写法 |
|---|---|
| `MemoryConfig("./x.db", None, False)` | `MemoryConfig(db_path="./x.db", key_file=None, encrypted=False)` |
| `MemoryConfig(..., auto_consolidate=True)` 期望定时巩固 | 移除该参数；显式调用 `m.consolidate()` 或用 cron/systemd 触发 CLI `MindForge consolidate` |
| `MemoryConfig(..., webhooks=..., webhook_secret=..., event_bus_enabled=...)` | 移除参数；改用 `EventBus.configure_from_dict({...})` 或对应 `EventBus` 方法 |
| `MemoryConfig(..., vector_dim=512)` | 移除参数；嵌入维度由实际嵌入后端模型输出决定 |
| 旧字典 `cfg_dict` 含 10 个已删字段或未知键 | `MemoryConfig.from_dict(cfg_dict)`：忽略未知/已删键并打 warning 日志，不抛错 |
| 6.9.x 风格参数字典直接 `MindForge(**d)` | 继续可用（内部走 `MemoryConfig.from_dict`），日志提示忽略的旧键 |
| 6.9.x 完整备份 ZIP | `MindForge.restore_backup(zip_path, db_path, ...)` 直接恢复（不读取旧字段构造 `MemoryConfig`）；`MindForge.from_config` 读旧 `config.json` 也兼容 |

### 升级操作步骤

1. 在仍运行 6.9.x 的环境里执行完整 ZIP 备份（含 DB 与 `.key`，见下方命令）并停掉所有写进程（MCP / REST / daemon / 脚本）。
2. 安装目标 7.0.0 包（正式发布后 `python -m pip install --upgrade "mindforge-memory==7.0.0"`；本地验证可 `pip install .`），按上表清理代码中的位置参数与已删字段传参。
3. 重启后用 `MindForge --db-path /path/to/memory.db stats` 与 `doctor` 检查库完整性，并观察日志中 `MemoryConfig: ignoring ...` warning 确认被忽略的旧配置键符合预期（若出现非预期的未知键，检查是否拼写错误）。
4. 回滚方式：软件包降回 6.9.x 并恢复升级前的完整 ZIP 与 `.key`（7.0.0 未改数据库 schema，但跨大版本回滚仍建议连同备份一起回退）。

## 升级到 6.9.31（6.x 系列最终封版·外部审计补丁）

> **6.x 最终版声明（本版生效）**：**6.9.31 是 6.x 系列最后一个版本，此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。**（`v6.9.30` 曾声明最终封版；经外部安全审计确认存在应修问题，该声明废止，由本版重新封版。历史 tag 永不移动或改写。）

6.9.31 是**向后兼容的审计补丁**：无 `schema_version` 变更（仍为 `_LATEST_DB_VERSION = 2`），公开 API 签名不变。修复内容见 [CHANGELOG.md](../CHANGELOG.md)：`serve` Web UI 静态目录 fail-closed（引导改用 `dashboard` / `serve --api`）、CLI 枚举参数大小写归一（`--importance` / `--privacy` / `--layer` 等）、加密库密钥误识别提示（报错补充 db/key 路径与 `--key-file` 建议）。

**升级步骤与 6.9.30 完全相同**：照常先用 `MindForge backup` 生成包含 DB 与 `.key` 的完整 ZIP 备份并停掉旧版本进程 → `python -m pip install --upgrade "mindforge-memory==6.9.31"` → 重启服务，并用 `MindForge --db-path /path/to/memory.db stats` 与 `doctor` 验证。

## 升级到 6.9.30（6.x 系列最终封版）

> **6.x 最终版声明〔2026-12-26 修订〕**：`v6.9.30` 曾声明为 6.x 最终封版；经外部安全审计确认存在应修问题，该声明已废止——补发 `6.9.31` 作为 6.x 最终封版（见上一节），此后不再发布 6.9.x 或任何 6.x 补丁版本，后续演进进入 7.0 主线。版本与 EOL 政策详见 [VERSIONING_AND_DEPRECATION.md](VERSIONING_AND_DEPRECATION.md) 顶部 EOL 声明与附则。

6.9.30 是**向后兼容的安全与数据正确性封版补丁**：**无 `schema_version` 变更**（仍为 `_LATEST_DB_VERSION = 2`），既有公开 API 签名不变。

**升级步骤**：
1. 照常先用 `MindForge backup` 生成包含 DB 与 `.key` 的完整 ZIP 备份，并**停掉旧版本进程**（MCP / REST / daemon / 脚本写者）。升级到 6.9.30 后请**妥善保留该份含 `.key` 的完整备份**，便于未来跨大版本升级到 7.0 前做校验。
2. 在目标虚拟环境执行 `python -m pip install --upgrade "mindforge-memory==6.9.30"` 后重启服务，并用 `MindForge --db-path /path/to/memory.db stats` 与 `doctor` 验证。
3. 升级后建议检查：
   - **盲索引状态**：6.9.30 对增量盲索引同步异常改为 fail-closed（自动回滚半截盲写并把状态落为 `stale`）。若运维检查或日志发现 `blind_index_state='stale'`，检索会自动回退常规候选窗口扫描（结果正确），可在停止外部写事务后调用 `storage.rebuild_blind_index()` 重建恢复 `ready`（注意：6.9.30 起 `rebuild_blind_index` 在连接存在未提交写事务时会拒绝执行，请单独调用）。
   - **`agent_shared_memories` 调用方**：`categories` 仍最多取前 10 个分类；传入超过 10 个分类不再报错，但只会共享前 10 个分类，需要更多分类时请分批调用。
   - **REST 客户端**：413 响应在请求体 drain 未读满声明长度时会关闭 TCP 连接（属正常安全行为）；客户端收到 413 后应放弃该连接并重连，不要继续在同连接发送下一请求。
   - **`/api/audit` 可见性**：已认证调用方在存储/隐私依赖缺失或不完整时返回空列表（fail-closed），不会误泄露其他属主的审计记录（本机无认证单属主模式 `caller` 为空时保持原有全量可见语义）。

**后续升级至 7.0 主线的预告（本次不发布 7.0.0）**：
- 升级到 `7.0.0` 属于跨 MAJOR 大版本升级，务必等待 7.0.0 正式版发布并先阅读届时 CHANGELOG 的 Breaking 小节与本文件新增的 7.0.0 专节（特别是 `MemoryConfig` 10 个未接线字段计划移除并改为 `kw_only=True`、RRF 默认策略等约定），切勿直接跨大版本无备份升级。
- 备份兼容承诺：`7.0.0` 对 6.9.x 时代标准备份 ZIP 的恢复保持兼容（读取旧 `config.json` 时对已删除的未知配置键忽略并输出 warning 日志）。

## 升级到 6.9.29（补丁热修版，历史参考）

6.9.29 是**向后兼容的安全与数据正确性补丁版**：**无 `schema_version` 变更**（仍为 `_LATEST_DB_VERSION = 2`），新表/索引结构均为幂等兼容补建，既有公开 API 签名不变（`MindForge.add` 仅新增可选关键字参数 `created_at`，CLI `key-recovery create` 仅新增覆盖确认开关 `--force`/`--yes`）。

**升级步骤**：
1. 照常先用 `MindForge backup` 生成包含 DB 与 `.key` 的完整 ZIP 备份（见上方「先备份，再升级」命令），并**停掉旧版本进程**（MCP / REST / daemon / 脚本写者）——跨进程 `key_generation` 代际纪律不变。
2. 在目标虚拟环境执行 `python -m pip install --upgrade "mindforge-memory==6.9.29"` 后重启服务。
3. 升级后建议检查：
   - **托管用户**：重跑一次 `MindForge key-recovery create --force`（escrow 已存在时 `--force` 覆盖确认所需；若生成新恢复密钥请更新离线备份）确认 escrow 与当前库/密钥文件匹配，并在库副本上演练一次恢复流程。
   - **旧 `.bak` 文件**：`rekey` / `reset-password` 留下的 `<key_file>.bak` 仍能解开重置前的历史数据库备份，确认新口令可用后安全删除或离线妥善保管，勿长期堆积在工作目录（见 [SECURITY.md](../SECURITY.md) 与 [RUNBOOK_RECOVERY_KEY.md](RUNBOOK_RECOVERY_KEY.md)）。

**非 breaking 但需知晓的语义修正（数据正确性修复）**：
- **对话导入时间戳保真**：导入 ChatGPT / Claude 对话现在保留原始消息时间戳（含合法 epoch `0.0`）写入 `created_at`；导入后历史时间线反映原始消息时间而非导入时刻。若你的外部脚本此前依赖「按导入时间过滤刚导入数据」，请改用导入批次 ID 或导入前后记录 ID 差集。Python API `MindForge.add` 新增可选参数 `created_at` 不影响既有调用。
- **加密库跨 Agent 共享（`agent_shared_memories`）**：修复了加密库上该接口此前写入异常数据的问题，现在写入正确密文与盲索引。**对 6.9.29 之前通过此接口在加密库写入过的异常共享数据，建议检查并清理/重建，或经标准共享接口重新共享一次**（先备份再处理）。
- **搜索 `compressed_into` 去重顺序修复**：修复了压缩/去重排序掩蔽存活副本的问题——原本被误隐藏的存活副本将重新可召回，因此部分检索查询的返回条数可能从偏少恢复为正确值。

## 标准升级步骤（PyPI 安装）

```bash
# 0) 记录当前版本（包名是 mindforge-memory，不是 MindForge）
pip show mindforge-memory

# 1) 备份（全局 --db-path 放在子命令前）
export MINDFORGE_PASSWORD='你的加密库口令'
MindForge --db-path /path/to/memory.db backup -o /safe/path/pre_upgrade.zip

# 2) 停掉 MCP / REST / daemon 常驻进程（见宿主 systemd / supervisor / 客户端配置）

# 3) 在目标虚拟环境中升级固定版本包
python -m pip install --upgrade "mindforge-memory==<目标版本>"
# 若需要向量扩展：
python -m pip install --upgrade "mindforge-memory[embedding]==<目标版本>"

# 4) 预览数据库 schema 迁移（Python API dry_run=True，纯读不改库、不建备份）
python - <<'PY'
import os
from mindforge import MindForge
m = MindForge(db_path="/path/to/memory.db", encrypted=True, key_file="/path/to/.key")
m.init_with_password(os.environ["MINDFORGE_PASSWORD"])
preview = m.storage.migrate_to_latest(dry_run=True)
print("current schema:", preview["from_version"], "target schema:", preview["to_version"])
for item in preview["applied"]:
    print("pending:", item["version"], item["script"])
m.close()
PY

# 5) 执行迁移（CLI：不加 --force 只打印版本并退出 1；加 --force 才真正执行）
MindForge --db-path /path/to/memory.db migrate
MindForge --db-path /path/to/memory.db migrate --force

# 6) 升级后验证
MindForge --db-path /path/to/memory.db --json stats
MindForge --db-path /path/to/memory.db doctor
```

### Python 迁移入口说明

- 预览：`m.storage.migrate_to_latest(dry_run=True)` → 返回 `from_version`、`to_version`、`final_version`（dry_run 时等于 `current`）、`applied`（含 `version`/`script`/`direction`/`ddl` 预览文本）、`scripts_applied`、`backup_path=None`、`dry_run=True`、`duration_ms`。
- 执行升级：`m.storage.migrate_to_latest(dry_run=False)`（或 `m.storage.migrate_to_latest()`）→ 返回同样的汇总结构，`final_version` 更新为目标 schema 版本，`backup_path` 记录迁移前自动备份的 `.db` 路径。
- 版本降级（仅回退 schema SQL 迁移，**不等于**软件包降级）：
  - Python：`m.storage.migrate_down_to(target_version)`（`target_version` 必须严格小于当前 schema 版本，否则抛 `ValueError`）。没有对应 CLI 子命令（`MindForge migrate` 只走 `migrate_to_latest`）。

## 迁移的事务与失败保护机制

`_apply_migration_batch`（`StorageEngine` 方法；v6.9.28 物理拆包后定义于 `mindforge/core/storage_engines/` 对应 mixin，经 `StorageEngine` 外观调用）行为：

1. 若当前连接存在未提交事务（`conn.in_transaction`），直接抛 `RuntimeError` 拒绝迁移，避免半提交状态。
2. 建表幂等保护：`CREATE TABLE IF NOT EXISTS schema_version`（v0 老库没有该表时先建表，但真实版本值仍记 0）。
3. **迁移前强制备份**：调用 `self.backup(<db目录>/backups)` 生成在线备份 `.db` 快照（并自动轮转保留 10 份）。备份阶段若抛异常，直接中止迁移（fail-closed），不执行任何 SQL 脚本。注意备份失败但 `self.backup` 内部返回 `Path` 的情况：只要 `_online_backup_to` 或路径校验抛错即中止。
4. `BEGIN` 开启单事务，按版本顺序（降级时按降序）执行 `.up.sql` / `.down.sql`，每个脚本完成后把 `schema_version` 盖章为对应版本（down 为 `script_version - 1`）。
5. **迁移审计与迁移同事务**：写入 `action="schema_migration"` 的审计行（`commit=False`）。若审计写入失败或任一 SQL 脚本失败，整批 `conn.rollback()`，数据库内容与 `schema_version` 一起回到起点。
6. 提交后返回 `applied` 列表与实际耗时 `duration_ms`。

SQL 脚本文件位置：`mindforge/core/migrations/`（当前随包包含 `0001_baseline.up.sql`/`down.sql` 与 `0002_v676.up.sql`/`down.sql`）。可用 `--no-deps`/离线环境检查时确认 `importlib.resources` 能读取这些包内资源（正常 pip wheel 安装均已打包）。

## 跨版本回滚步骤（Rollback）

升级后若新版本出现严重问题需要回退：

**场景 1：schema 未变或仅执行过向下兼容的幂等补列，需要回退软件包**

1. 停掉所有访问该库的进程。
2. 安装旧版包：`python -m pip install "mindforge-memory==<旧版本>"`。
3. 用旧版本打开库并跑 `stats` 和抽样 `search` 验证（旧代码一般能容忍新增的 nullable 列/新表）。
4. 若旧版本启动报缺列/表结构错误（no such column / no such table），说明 schema 不兼容旧代码 → 转场景 2。

**场景 2：schema 迁移已执行且与旧版本不兼容，或需彻底还原升级前状态**

优先用升级前 ZIP 完整恢复（能把 DB 与 `.key` 成对还原）：

```bash
# 确保恢复目标无其他进程占用
MindForge backup-restore /safe/path/pre_upgrade.zip \
  --db-path /path/to/memory.db --key-file /path/to/.key --force --yes

# 然后在干净虚拟环境装回旧包并验证
python -m pip install "mindforge-memory==<升级前旧版本>"
MindForge --db-path /path/to/memory.db --json stats
```

> 如果只有迁移自动备份出的 `.db` 文件（`<db目录>/backups/memory_backup_*.db`），恢复时要注意它与当前 `.key` 是否同代：升级过程中若没做 rekey，`.key` 一般仍匹配；但若中间做了 rekey，必须连当时的 `.key` 一起还原（见 [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md)）。

**不建议把 `migrate_down_to()` 当作跨大版本软件降级的主要手段**：down 迁移只回退 `0002_v676` 等显式脚本定义的 DDL，不会撤销历史代码运行期补上的兼容列，也可能丢失仅由新 schema 表达的数据。生产回滚请以「完整备份恢复」为准，`migrate_down_to` 仅用于受控测试或明确评估过 DDL 差异的场景。

## 加密库的 KDF 升级（与 schema 迁移区分）

- 从 PBKDF2 历史库升级到默认 scrypt（N=2^16, r=8, p=1）属于**密钥派生参数升级**，不是 SQL schema 迁移：
  ```bash
  export MINDFORGE_OLD_PASSWORD='旧口令'
  export MINDFORGE_NEW_PASSWORD='新口令（或同口令配合 --upgrade-only）'
  MindForge --db-path /path/to/memory.db rekey --upgrade-only --yes
  ```
- 前提：`rekey` 的派生向量 fail-closed 检查通过（`MINDFORGE_ENCRYPT_DERIVED` 开启或存在 v2 `MFv2` blob 时拒绝 rekey）。详见 [RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md) 与 [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)。

## 升级失败如何求助

收集以下信息（**脱敏**，不要贴口令或 `.key` 原文）给维护者：

- `pip show mindforge-memory` 的版本、Python 版本（`python --version`）、操作系统。
- `m.storage.get_db_version()` 与 `m.storage.get_latest_db_version()` 数值。
- 迁移错误完整异常类型与消息（如 `OperationalError`、`ValueError`、审计写入异常）。
- 迁移前自动备份路径是否生成（`<db目录>/backups/` 下最新 `memory_backup_*.db`）。
- 完整复现步骤与自定义 `--key-file` 配置。
