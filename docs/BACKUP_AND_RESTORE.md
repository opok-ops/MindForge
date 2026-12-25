# 备份与恢复操作手册（Backup & Restore）

> **核心建议**：跨机器灾备、定期归档、重装前保护，统一优先使用 **`backup` / `backup-restore`（ZIP 全量包，含数据库一致快照 + `.key` 密钥文件）**。它由 `MindForge.backup()` 与 `MindForge.restore_backup()` 负责，使用 SQLite 在线备份 API 与原子替换，避免「数据库快照和密钥文件不配对的恢复灾难」。

## 备份方式选型与对比

| 方式 | 命令 / Python 入口 | 产物 | 包含 `.key`？ | 一致性保障 | 适用场景 |
|---|---|---|---|---|---|
| **完整 ZIP 备份（首选）** | `MindForge ... backup` / `m.backup()` | 单个 `.zip`（含 `memory.db`、`.key`、`config.json`、`manifest.json`） | 加密库默认包含（`include_key=True`） | SQLite 在线备份 API 快照 + `PRAGMA integrity_check` + `.tmp` 原子替换 + ZIP 权限 `0600`（best-effort） | 灾备、迁移机器、长期归档 |
| 数据库在线快照 | `MindForge ... db-backup` / `m.create_backup()` | `memory_backup_YYYYMMDD_HHMMSS.db` 单个 SQLite 文件 | **不包含** | SQLite `Connection.backup()` 在线快照 + 默认轮转保留最新 10 份 | 本机快速快照（加密库须自行同步备份 `.key`） |
| 迁移前自动备份 | `migrate` / `migrate_down_to` 内部调用 | `<db目录>/backups/memory_backup_<时间>.db` | **不包含** | 同上；备份失败即 fail-closed 不执行迁移 | schema 迁移回滚兜底 |
| GDPR 擦除前备份 | `gdpr_erase_all` / `gdpr-erase` | 在线快照 `.db` + 同目录复制的 `memory_backup.key` | 复制 `.key` 到 `memory_backup.key` | 默认备份失败中止删除（v6.9.27） | 被遗忘权留痕恢复窗口 |
| 明文/加密 JSON 导出 | `export-json` / `import-json` | `.json` 文件 | 不适用（不是整库二进制快照） | 导出可读条目；不带 `--password` 在非加密参数下可能是明文 JSON | 跨版本逻辑迁移、可移植性 |

> **CLI 全局参数位置**：`--db-path`、`--key-file`、`--json` 必须在子命令**之前**：`MindForge --db-path /path/to/memory.db backup -o ...`（放在子命令后会报 `unrecognized arguments`）。

---

## 1. 备份前检查与前置条件

1. **确认真实 DB 路径**：
   - CLI / MCP 默认：`~/.MindForge/data/store/memory.db`；Python `MemoryConfig` 默认：`./data/memory.db`。
   - 密钥文件默认：`<db目录>/.key`（除非显式 `--key-file`）。可用 `MindForge --db-path <路径> config` 或 `stats` 确认库路径与条数。
2. **确认加密状态**：`encrypted=True` 的库：
   - `backup` 默认 `include_key=True` 会把 `.key` 打进 ZIP。CLI 会红字警告：**任何同时拿到备份 ZIP 和口令（或能暴破弱口令）的人都能还原加密记忆**。请把备份 ZIP 与口令分开保管（例如 ZIP 存异地加密盘，口令存密码管理器）。
   - 如果备份给第三方或上传到不完全信任的存储，Python 层可传 `m.backup(output_path=..., include_key=False)` 只备份数据库（此时恢复方必须自己持有**同一代** `.key` 与口令；注意 rekey 后旧 `.key` 不再匹配新库）。
3. **磁盘空间与权限**：备份目录所在文件系统剩余空间建议 ≥ 2 倍数据库文件大小。Unix 下备份 ZIP 代码会尝试 `os.chmod(..., 0o600)`；Windows 下 `os.chmod` 容错跳过，需自行用 NTFS ACL 限制目录访问。
4. **单库单写进程原则**：虽然在线备份 API 支持在 WAL 运行期拍出一致快照，恢复（覆盖 DB）前必须停掉所有指向目标库的服务进程（REST、MCP、daemon、其他脚本），防止恢复后旧连接继续往已替换的 inode/句柄写数据。

---

## 2. 创建备份

### 2.1 完整 ZIP 备份（推荐）

```bash
# 明文或加密库通用；加密库先在环境变量里提供解锁口令
export MINDFORGE_PASSWORD='你的库口令'

MindForge --db-path /path/to/memory.db backup -o /backups/mindforge_$(date +%Y%m%d).zip

# 加 --json（全局位置）输出机器可读结果
MindForge --db-path /path/to/memory.db --json backup -o /backups/mindforge_daily.zip

# 可选：备份成功后按保留策略只保留最新 3 份同名 ZIP（v6.9.28 Y5）
MindForge --db-path /path/to/memory.db backup -o /backups/mindforge_daily.zip --keep 3
```

**自动轮转规则（v6.9.28，`rotate_backups`）**：
- 触发条件：显式传 `--keep N` 或环境变量 `MINDFORGE_BACKUP_KEEP` 为非 0 整数；**未传且 env 未设/为 `0` 时不自动删除任何旧 ZIP**（保持向后兼容）。
- 安全边界：只匹配当前备份类型白名单文件名（`backup` 轮转 `mindforge_backup_*.zip`，`db-backup` 额外轮转 `memory_backup_*.db`），拒绝 `keep<1`（绝不删光备份），跳过并保护 symlink、子目录、`.pre-restore-cold-*` 冷备份目录与隐藏文件；底层 `rotate_backups(..., dry_run=True)` 支持预演。
- 返回码与失败保护：显式 `--keep < 1` 或实际删除失败时命令返回 **rc=2**，但**本次已生成的新备份完整保留**并在 stderr 明确告警（`--json` 输出额外带 `rotation` 详情）；`MINDFORGE_BACKUP_KEEP` 非法字符串或负数只打告警、不删任何文件、保持 rc=0。
- 注意：`db-backup` 底层 `create_backup` 本身仍带旧的 `keep_count=10` 自动轮转，显式 `--keep N` 会在其之后再按白名单规则保留 N 份；手工清理仍可用 `db-clean-backups --keep 5`。

Python：

```python
import os
from mindforge import MindForge

m = MindForge(db_path="/path/to/memory.db", encrypted=True, key_file="/path/to/.key")
m.init_with_password(os.environ["MINDFORGE_PASSWORD"])

res = m.backup(output_path="/backups/mindforge_manual.zip")   # include_key=True 默认
print(res)
# res 键：path, size_bytes, size_mb, memory_count, encrypted, created_at, version
m.close()
```

**ZIP 内部结构（v6.9.27 `MindForge.backup`）**：

```text
mindforge_YYYYMMDD.zip
├── memory.db        # SQLite 在线备份一致快照（已含 WAL 中已提交数据）
├── .key             # 密钥文件（加密库且 include_key=True 时存在）
├── config.json      # 配置快照（不含明文口令）
└── manifest.json    # 备份元数据（memory_count、encrypted、mindforge_version、created_at_iso 等）
```

备份实现细节（`mindforge/core/mindforge.py` `MindForge.backup`）：先在临时目录通过 `_online_backup_to`（SQLite `Connection.backup`）生成一致快照并跑 `PRAGMA integrity_check`，然后写入目标同目录的 `.<name>.<uuid>.tmp` 再 `os.replace` 原子落到目标 ZIP。默认不传 `-o` 时，输出到数据库所在目录下的 `mindforge_backup_YYYYMMDD_HHMMSS.zip`。

### 2.2 数据库在线快照（不含密钥）

```bash
MindForge --db-path /path/to/memory.db db-backup --dir ./data/backups
MindForge --db-path /path/to/memory.db db-backups --dir ./data/backups   # 列出已有快照
MindForge --db-path /path/to/memory.db db-clean-backups --keep 5        # 清理旧快照（--keep 默认 10，以 --help 为准）
```

Python：`m.create_backup(backup_dir="./data/backups")` → 返回 `{"success": True, "path": ..., "size_mb": ..., "rotated": ...}`（底层 `StorageEngine.create_backup` 默认 `auto_rotate=True, keep_count=10`）。

> 加密库警告：`db-backup` 只生成 `.db` 快照文件，**不会**把 `.key` 放进 `--dir`。如果你稍后要恢复这个 `.db` 快照，必须另外安全保存与快照同时代的 `.key`。否则加密库恢复出来也解不开。

---

## 3. 恢复操作

### 前置条件

- **停止所有访问目标 DB 的进程**（CLI 恢复前如本机有 MCP/REST 常驻进程在跑，先关掉）。
- 对目标目录有写权限；恢复路径所在的磁盘卷与临时解压目录同卷（代码在同目录/同卷暂存后 `os.replace`）。
- 确认你拿的是**成对的 DB 与 `.key`**（ZIP 包天然成对；散文件快照需自己配对）。

### 3.1 从完整 ZIP 恢复（推荐：`backup-restore`）

```bash
# 恢复到新位置（目标不存在，最安全，先验证再切换）
MindForge backup-restore /backups/mindforge_daily.zip \
  --db-path ./restored/memory.db --key-file ./restored/.key --yes

# 覆盖已有目标（会触发冷备份与原子替换；不加 --yes 需交互输入大写 YES）
MindForge backup-restore /backups/mindforge_daily.zip \
  --db-path /path/to/memory.db --key-file /path/to/.key --force --yes
```

真实参数（`mindforge/cli/main.py`）：
- 位置参数：`backup_file`（备份 ZIP 路径，须存在）
- `--db-path`：恢复目标数据库路径（`backup-restore` 子命令自己的参数；默认取当前配置）
- `--key-file`：恢复目标密钥文件路径（默认取 `Path(args.db_path).parent / ".key"`；若备份 manifest 标记 `encrypted=False` 则不传 `key_file`）
- `--force` / `-f`：强制标志（解析层接收；恢复前覆盖确认主要由 `--yes` 控制）
- `--yes`：跳过交互确认（不加 `--yes` 时必须交互输入精确字符串 `YES`，非 TTY 直接取消退出码 1）

**`MindForge.restore_backup()` 的安全流程（v6.9.27 R7）**：

1. 路径与体积校验（仅 `.zip`，上限 2 GB）与 manifest 校验；若目标 DB 或目标 `.key` 已存在且 `force=False`，抛 `FileExistsError`。
2. 解压到目标同卷临时目录（不直接往在线库写），对解压出的 `memory.db` 执行 `PRAGMA integrity_check`，并校验 `.key` JSON 与 `verify_blob` 结构合法性。
3. 覆盖前把现库（含 WAL 已提交数据）与现 `.key` **冷备份到独立目录 `cold_backup_dir`**；关闭本进程内指向目标库的实例连接并清理 `-wal`/`-shm`。
4. `os.replace` 原子替换 DB 并立即就位 `.key`（`0600` best-effort），随即复核 `.key` 与备份字节一致、`verify_blob` 可解析、DB `integrity_check` 通过。
5. 任一步失败自动回滚原库与原 `.key`、清理残留并恢复受影响实例引擎。

返回字典键：`memory_count`、`encrypted`、`backup_version`、`mindforge_version`、`restored_db`、`restored_key`、`restored_at`、`cold_backup_dir`。

Python 静态方法调用（注意签名与 `StorageEngine.restore_backup` 不同）：

```python
from mindforge import MindForge
res = MindForge.restore_backup(
    "/backups/mindforge_daily.zip",
    db_path="/path/to/memory.db",
    key_file="/path/to/.key",   # 明文备份可省略
    force=True,                  # 覆盖已存在目标必须 True
)
print(res["restored_db"], res.get("cold_backup_dir"))
```

### 3.2 从数据库 `.db` 快照恢复（`db-restore` / `StorageEngine.restore_backup`）

> **接口职责已厘清（v6.9.27 最终代码）**：`db-restore`（`cmd_db_restore`）调用存储层 `cm.storage.restore_backup(backup_path=..., create_backup_before=...)` 恢复 `.db` 快照并返回 `success` / `backup_created`（已端到端验证）；`backup-restore`（`cmd_backup_restore`）调用静态方法 `MindForge.restore_backup` 恢复完整 ZIP（含 `.key`）。门面静态 `MindForge.restore_backup` 不再与实例 `.db` 恢复混用，Python 层若持有 `.db` 快照请调 `m.storage.restore_backup(...)`。

底层 `StorageEngine.restore_backup(backup_path, create_backup_before=True)`（在 Python 门面实例上通过 `m.storage.restore_backup(...)` 调用）的行为：
- 校验备份文件存在与 SQLite 文件头（CLI 层还检查前 16 字节 `b"SQLite format 3"`）。
- 默认 `create_backup_before=True` 先对当前库做一次恢复前备份；覆盖后执行 `PRAGMA integrity_check`，校验失败回滚到原库。
- **它不替换 `.key`**：如果你恢复的 `.db` 快照对应的加密密钥与当前目录 `.key` 不同（例如中间做过 rekey），恢复后必须用匹配的 `.key` 替换——否则会出现「库能打开但所有行解密失败」。

手动配对恢复散文件 `.db` 快照的安全做法：

```bash
# 1) 停进程，备份现有 .key 和 DB 到安全目录
# 2) 将快照 .db 与同时代的 .key 一起放入隔离目录先验证
export MINDFORGE_PASSWORD='该快照时代的口令'
MindForge --db-path /path/to/restored.db --key-file /path/to/matching.key --json stats
# 3) 验证条数与抽样读取正常后，再停服替换正式 DB 与 .key
```

---

## 4. 恢复后验证清单

1. **进程状态与行数**：`MindForge --db-path <path> --json stats`（加密库先设 `MINDFORGE_PASSWORD`），核对 `total` 是否接近 `manifest.json` 的 `memory_count`。
2. **抽样解密**：`MindForge --db-path <path> search "<你记得的关键词>" --json`（或 Python `m.get(<id>)`）确认能真正解密出正文，而不只是 SQLite 能 SELECT。
3. **完整性自检**：`MindForge --db-path <path> --json doctor`（若有孤儿索引报告，评估后再跑 `doctor --fix`）。
4. **权限检查**：确认 `.key` 权限为 `0600`（Windows 检查 ACL）。
5. **恢复常驻服务**：先启动一个 MCP 或 REST 实例做冒烟，再恢复全部宿主接入。

## 5. 定期备份建议与保留策略

- 加密库优先跑**带 `.key` 的 ZIP 备份**，离线/异地保存（3-2-1 原则：3 份副本、2 种介质、1 份异地）。
- 本机 `db-backup` 自动轮转默认只保留最新 10 份（`keep_count=10`），不能替代异地归档。
- **跨 rekey 备份陷阱**：rekey 之后生成的旧 `.db` 快照（以及旧 ZIP）只对应 rekey 前的 `.key`。如果 rekey 前做了 `db-backup`、rekey 后用 `.key.bak` 之外的新 `.key` 去配旧快照，解密必失败。建议在 rekey 前后各做一份完整 ZIP 备份并标注日期。
- 定期做「恢复演练」：每月挑一份备份恢复到隔离目录，跑通 `init_with_password` + `list` 才算备份真正有效。
