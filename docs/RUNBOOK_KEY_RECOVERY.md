# Runbook：密钥找回、换钥（rekey）与中断恢复

> **一句话前提**：MindForge 的加密密钥由口令经 KDF 派生，`.key` 文件**只存 salt、KDF 参数与 `verify_blob` 校验密文，不存明文密钥或口令**。因此：**口令本身如果彻底遗忘且没有任何已解锁会话或外部口令记录，在数学上无法恢复加密正文**。本 Runbook 覆盖的是：口令还在但文件/进程状态异常、rekey 中途崩溃残留、旧密钥文件误删有 `.key.bak` 备份、以及正常轮换口令/KDF 参数的场景。

## 何时使用本 Runbook

| 场景 | 跳转章节 | 是否可无损恢复 |
|---|---|---|
| 正常改密码、升级旧 KDF（PBKDF2 → scrypt） | [场景 A：正常换钥 / KDF 升级](#场景-a正常换钥--kdf-升级) | 是（需旧口令正确） |
| rekey 过程中断电/进程被杀，留下 `.key.rekey-tmp` | [场景 B：rekey 崩溃残留恢复](#场景-brekey-崩溃残留恢复) | 多数可自动恢复（见分支判定） |
| 误删正式 `.key`，但同目录还有 `.key.bak` | [场景 C：从 `.key.bak` 恢复密钥文件](#场景-c从-keybak-恢复密钥文件) | 取决于 `.key.bak` 是否对应当前库密文代际 |
| 只是想确认库能不能打开、密钥是否匹配 | [场景 D：只读诊断与验证](#场景-d只读诊断与验证) | 不修改数据 |
| 口令彻底丢失且无备份口令/已解锁会话 | 无技术破解路径；只能从**未加密导出物**或**外部明文备份**重建新库 | 否 |

**前置条件与权限**：
- 对数据库所在目录、`.key` 文件有读写权限的操作系统账号（Unix 下 `.key` 应为 `0600`）。
- 已安装 MindForge 的 Python 环境（CLI `MindForge` 或 `C:/.../python.exe -m` / 直接导入 `mindforge`）。
- **操作前铁律**：先停止所有指向同一数据库的 REST / MCP / daemon / 脚本写进程（避免并发写与 `key_generation` 冲突），并**对数据库文件和 `.key` 先复制一份冷拷贝到安全目录**（切勿移动原文件，用 `cp`/`Copy-Item`）。

## 关键文件与路径约定

先明确真实文件位置（`mindforge/core/paths.py` 与 `storage.py`）：

| 项 | 默认位置 / 解析规则 | 作用 |
|---|---|---|
| CLI / MCP 默认 DB | `~/.MindForge/data/store/memory.db` | Python SDK `MemoryConfig.db_path` 默认是 **`./data/memory.db`**，两者**不同**，务必显式传 `--db-path` 或 `db_path=` 指向同一文件 |
| 密钥文件 `.key` | 默认 `<db 所在目录>/.key`（是名为 `.key` 的隐藏文件，不是 `<库名>.key`）；若不存在且当前工作目录有 `data/.key` 则回退 `data/.key`；`--key-file` 或 `key_file=` 可显式指定 | JSON 含 `salt`、`kdf`、`iterations`、`kdf_params`、`verify_blob`；不存派生密钥 |
| rekey 临时密钥 | `<key_file>.rekey-tmp`（默认 `.key.rekey-tmp`） | 新密钥预写文件；commit 后原子替换正式 `.key` 前的桥梁 |
| rekey 旧密钥备份 | `<key_file>.bak`（默认 `.key.bak`） | 覆盖正式 `.key` 前复制出的旧密钥文件 |
| rekey 互斥锁 | `<key_file>.lock` | 文件排他锁（跨进程串行化 `init_with_password` / `rekey`） |

`.key` 文件典型 JSON 字段（值均为 base64 或元数据，**不含密钥本体**）：

```json
{
  "salt": "<base64 随机盐>",
  "kdf": "scrypt",
  "iterations": null,
  "kdf_params": {"algorithm": "scrypt", "n": 65536, "r": 8, "p": 1, "...": "..."},
  "verify_blob": {"ciphertext": "...", "nonce": "...", "salt": "...", "kdf_params": {"...": "..."}}
}
```

> 注意区分：SQLite `memories` 表每行只有 `ciphertext`/`nonce`/`salt` 列，不存 `kdf_params`；`MFENC1:` 文本列（`memory_evolutions` 预览/原因、`memory_notes.content`）存的是 `MFENC1:` + `EncryptedBlob.to_dict()` JSON（该字典内含 `kdf_params`）。因此整库解锁依赖的是 **`.key` 文件 + 口令**。

---

## 场景 A：正常换钥 / KDF 升级

### 原理与保护机制

- Python 门面：`m.rekey(old_password, new_password, new_iterations=None)`（需先解锁并初始化，即 `_pending_encryption == False`）。
- `rekey` 步骤：检查派生数据 fail-closed 条件 → 校验密钥代际 `_check_key_generation()` → 取 `<key_file>.lock` 排他锁 → 校验旧口令（对老的无 `verify_blob` 密钥文件还会试探解密库内真实密文）→ 预写 `<key_file>.rekey-tmp` → **数据库单事务批量重加密**（`memories`、`archived_memories`、`MFENC1` 文本列，并把历史明文 `MFENC1` 行一并收敛为密文）并递增 `mindforge_meta.key_generation` → 复制旧 `.key` 到 `.key.bak` → `os.replace` 原子替换正式 `.key`。
- **fail-closed 限制**：只要 `MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived` 开启、meta 标记为 1，或库中仍残留任意 v2 `MFv2` 向量 blob，`rekey()` 会直接抛 `SecurityError` 拒绝执行（早于校验旧口令和写密钥文件）。若之前开过向量加密开关又关掉了，残留的 v2 blob 仍会计入 fail-closed 判据——需先重建明文向量派生数据（删除 v2 向量记录、关开关后重新生成 v1 向量）再 rekey。

### CLI 操作步骤（推荐）

> **CLI 全局参数位置铁律**：`--db-path`、`--key-file`、`--json` 定义在顶层 parser 上（`argparse.parse_args`），**必须放在子命令名之前**（`MindForge --db-path ... --json stats` 正确；`MindForge stats --db-path ...` 会报 `unrecognized arguments: --db-path`）。少数子命令自己重复定义了 `--json`，但统一放在子命令前永远安全。

```bash
# 0) 停止占用同一 DB 的其他写进程，并做一份独立备份
MindForge --db-path /path/to/memory.db backup -o /safe/dir/pre_rekey_backup.zip

# 1) 使用环境变量传口令（避免 --old-password/--new-password 出现在 ps 进程列表）
export MINDFORGE_OLD_PASSWORD='旧口令'
export MINDFORGE_NEW_PASSWORD='新的强口令（建议≥16字符）'

# 2) 执行换钥（默认 scrypt N=65536 r=8 p=1；不加 --yes 会先交互确认）
MindForge --db-path /path/to/memory.db rekey --yes
# 若密钥文件不在默认位置，在子命令前显式加 --key-file /path/to/custom.key

# 3) 仅升级 KDF 参数（旧库为 PBKDF2，想保持密码不变只升级算法参数）：
MindForge --db-path /path/to/memory.db rekey --upgrade-only --yes

# 4) 用新口令验证能打开库并读到预期数据（--json 供脚本断言）
MINDFORGE_PASSWORD="$MINDFORGE_NEW_PASSWORD" MindForge --db-path /path/to/memory.db --json stats
```

CLI 参数真实清单（`mindforge/cli/main.py`）：`--old-password`（或环境变量 `MINDFORGE_OLD_PASSWORD`）、`--new-password`（或 `MINDFORGE_NEW_PASSWORD`）、`--iterations`（PBKDF2 迭代次数整数，仅传统模式用）、`--upgrade-only`、`--yes`。环境变量优先级高于对应 CLI 参数；rekey 结束后 CLI 会清理自身进程环境里的 `MINDFORGE_PASSWORD`。

> 若 `cmd_rekey` 在交互终端忘了 `--yes` 而标准输入不是 TTY（如 CI/cron），`input()` 会 EOF 取消并返回退出码 1。非交互脚本请显式加 `--yes`。

### Python 操作步骤

```python
import os
from mindforge import MindForge

key_file = "/path/to/.key"
m = MindForge(db_path="/path/to/memory.db", key_file=key_file, encrypted=True)
# init_with_password 可安全重入：首次解锁或重新初始化均走此入口
m.init_with_password(os.environ["MINDFORGE_OLD_PASSWORD"])

res = m.rekey(
    old_password=os.environ["MINDFORGE_OLD_PASSWORD"],
    new_password=os.environ["MINDFORGE_NEW_PASSWORD"],
)
print(res)  # 含 rekeyed_count、old_iterations、new_iterations、backup_path 等键
m.close()

# 验证新口令
m2 = MindForge(db_path="/path/to/memory.db", key_file=key_file, encrypted=True)
m2.init_with_password(os.environ["MINDFORGE_NEW_PASSWORD"])
print("active memories:", m2.stats().get("total", 0))
m2.close()
```

### 回滚与失败处理

- **重加密阶段抛异常（commit 前失败）**：数据库事务自动整体回滚，临时 `.key.rekey-tmp` 被删除，正式 `.key` 未动。CLI 会打印「密钥文件已从 .key.bak 恢复/数据库回滚到旧密文，数据未受影响」（若发生在 `.key.bak` 已写但 replace 失败的分支，代码还会用旧引擎把库重加密回旧密文）。处理后可直接用旧口令重试。
- **rekey 完成后忘了更新其他常驻进程**：其他进程写路径会触发 `_check_key_generation()` 比对 `mindforge_meta.key_generation` 与本实例缓存值——不一致时抛 `SecurityError("密钥已被其他进程轮换…")` 并拒绝写入/rekey（防止用旧密钥产生混合代际密文）。**处理**：重启该进程并在环境变量里设置新 `MINDFORGE_PASSWORD`（或 Python 实例调用 `init_with_password(新口令)`）。不要给老进程传旧口令反复重试写。

---

## 场景 B：rekey 崩溃残留恢复

### 何时发生

进程在「数据库事务已提交新密文，但 `.key.rekey-tmp` 还没原子 `os.replace` 成正式 `.key`」这一毫秒级窗口崩溃，下次打开库时 `.key.rekey-tmp` 仍存在。

### 自动恢复原理（`_maybe_recover_rekey`，由 `init_with_password` 自动调用）

只要走正常初始化（`MindForge(...).init_with_password(password)` 或 CLI 正常打开并输入口令），代码会在 `<key_file>.lock` 排他锁内自动检查 `.key.rekey-tmp`：

1. **密码能验证 tmp 的 `verify_blob` 且 tmp 能解开库中真实密文** → 说明库已是新密文：自动把 `.rekey-tmp` 原子替换为正式 `.key`，恢复完成，此后用**新口令**访问。
2. **密码能验证 tmp 的 `verify_blob`，但 tmp 解不开库中密文（确定性解密失败）** → 说明崩溃发生在事务 commit 之前，库仍是旧密文：自动删除垃圾 `.rekey-tmp`，用旧 `.key` 正常初始化，此后继续用**旧口令**访问。
3. **传入的密码不匹配 tmp 的 `verify_blob`** → 钩子视为「可能打错密码」，**保留 `.rekey-tmp` 不动并返回 False**，继续走当前密码的常规初始化流程（若当前密码也不匹配旧 `.key` 则报密码错误）。
4. **密码验证通过但试探解密遇到 DB 锁/IO 异常（非解密类异常）** → 库侧状态不明，**绝不删除 `.rekey-tmp`**（它是新密钥唯一副本），保留文件留待下次重试。

### 操作步骤（按顺序，切勿跳步）

```bash
# 1) 停掉所有读写该库的进程，把 DB、.key、.key.rekey-tmp、.key.bak 整目录复制到安全位置留档
mkdir -p /safe/key-recovery-snapshot
cp -a /path/to/.key* /safe/key-recovery-snapshot/
cp -a /path/to/memory.db* /safe/key-recovery-snapshot/
```

```python
# 2) 用 Python 分别尝试「新口令」和「旧口令」触发自动恢复，观察哪个成功
import os
from mindforge import MindForge

def try_open(pw: str, label: str):
    m = MindForge(db_path="/path/to/memory.db", key_file="/path/to/.key", encrypted=True)
    try:
        m.init_with_password(pw)
        n = m.list(limit=1)  # 真实触发一次读解密（list 返回 List[MemoryEntry]）
        print(f"[{label}] 解锁并读取成功，样例行数={len(n)}")
        m.close()
        return True
    except Exception as e:
        print(f"[{label}] 未成功：{type(e).__name__}: {e}")
        try:
            m.close()
        except Exception:
            pass
        return False

# 先假设你知道上次 rekey 想设置的新口令；不要猜口令暴力尝试（防锁/审计噪音），只试你确定使用过的 1~2 个候选口令
ok_new = try_open(os.environ["CANDIDATE_NEW_PASSWORD"], "候选新口令")
ok_old = False if ok_new else try_open(os.environ["CANDIDATE_OLD_PASSWORD"], "候选旧口令")
```

> 导入提示：`SecurityError` 在包内多处定义/导出，脚本中直接 `except Exception` 并按错误消息分类最稳妥，不必依赖特定 import 路径。

3. 成功打开后，确认 `.rekey-tmp` 是否已被消费（分支 1 或 2 会原子替换或删除 tmp）：
   - 若 tmp 仍在，但当前口令成功打开了库 → 说明本次 init 用旧 `.key` 初始化成功，或者密码不匹配 tmp；再次核对 `.key` 与 `.key.bak` 的修改时间与内容差异，必要时联系维护者附日志排查，**不要手工重命名覆盖 `.key`**。
4. 确认能读到预期条数与近期写入后，再恢复 MCP/REST/daemon 服务，并把环境变量 `MINDFORGE_PASSWORD` 更新为最终生效的那个口令。

---

## 场景 C：从 `.key.bak` 恢复密钥文件

适用：正式 `.key` 被误删、损坏或内容被错误覆盖，但 `<db_dir>/.key.bak` 还在。

**先判断 `.key.bak` 属于哪一代**：
- `.key.bak` 是**最近一次成功 `rekey` 前的旧口令密钥文件**。
  - 如果那次 rekey 已成功把库重加密为新密文 → `.key.bak` 打不开当前库（但 `.key.rekey-tmp` 若还在，里面可能是新密钥）。
  - 如果 rekey 在 commit 前回滚了，或者你在 rekey 之前手动备份了 `.key` → `.key.bak`（或你自己的冷备 `.key`）就是当前库对应的密钥文件。
- 如果当前库加密后**从未成功 rekey 过**，而你用冷备覆盖过 `.key` 以外的文件，则冷备的 `.key` 直接有效。

**操作步骤**：

```bash
# 1) 停进程；保留现场，绝不删除坏掉的 .key，改名留存
mv /path/to/.key /safe/key-recovery-snapshot/.key.broken

# 2) 先把 .key.bak 复制到一个测试目录做离线验证，不直接覆盖正式路径
#    （用当前目录下的 ./mf_keytest，Windows 与类 Unix 行为一致）
mkdir -p ./mf_keytest
cp /path/to/memory.db ./mf_keytest/memory.db
cp /path/to/.key.bak ./mf_keytest/.key
chmod 600 ./mf_keytest/.key ./mf_keytest/memory.db   # Windows 可忽略 chmod 报错，改用 icacls 限制
```

在 `./mf_keytest` 副本上用对应口令试解锁并读取几条数据：

```bash
python - <<'PY'
import os
from mindforge import MindForge
m = MindForge(db_path="./mf_keytest/memory.db", key_file="./mf_keytest/.key", encrypted=True)
m.init_with_password(os.environ["MINDFORGE_OLD_PASSWORD"])
rows = m.list(limit=3)
print("OK, sample rows:", len(rows))
m.close()
PY
```

- **测试副本验证通过** → 把 `./mf_keytest/.key` 复制回正式 DB 同目录为 `.key`（Unix 执行 `chmod 600`），再对正式库执行 `init_with_password` 验证，最后清理 `./mf_keytest` 临时副本目录。
- **测试副本验证失败（SecurityError 密码错误/无法解密）** → 说明当前库密文属于另一代密钥。立刻停止覆盖尝试，检查是否有 `mindforge_backup_*.zip` 完整备份（内含 `.key`）或更早日期的 `.key` 冷备，按 [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md) 恢复匹配的一套 DB + `.key`。

---

## 场景 D：只读诊断与验证

| 检查项 | 命令 | 期望结果 |
|---|---|---|
| 环境/加密/DB 基础健康自检 | `MindForge --db-path /path/to/memory.db --json doctor` | 输出检查项与状态；`doctor --fix` 只修孤儿索引/引用类问题，不解密密钥 |
| 密钥文件 JSON 结构 | `python -c "import json; d=json.load(open('/path/to/.key')); print(sorted(d.keys()), d.get('kdf'))"` | 含 `salt` / `verify_blob` / `kdf`；**不要把打印出的 salt 或文件内容贴到公网 issue** |
| 权限检查（Unix） | `stat -c '%a %U:%G %n' /path/to/.key /path/to/memory.db` | `.key` 为 `600`；Windows 下代码用 `icacls` best-effort 加固失败仅告警，需手工核对 ACL |
| 正确口令试解锁 | `MINDFORGE_PASSWORD=... MindForge --db-path ... --json search "test"` | 返回正常结果（JSON 结构）且退出码 0，而不是 `SecurityError` / 非零退出 |

## 升级路径与求助信息收集

如果自动恢复分支未能解决（例如 `.rekey-tmp` 与 `.key` 均无法解开现有库），升级给维护者时收集（**脱敏**：只提供文件名、大小、错误类型与栈摘要，绝不提供口令或 `.key` 内容）：

- MindForge 版本（`pip show mindforge-memory`）与 OS / Python 版本。
- 错误发生前执行的完整命令（隐去口令参数）、退出码。
- 目录文件列表：`memory.db` / `memory.db-wal` / `.key` / `.key.bak` / `.key.rekey-tmp` 是否存在及字节大小、修改时间。
- 是否开启过 `MINDFORGE_ENCRYPT_DERIVED`（若有，rekey 前需先按 ADR-001 处理 v2 向量残留）。

相关文档：[BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md) · [TROUBLESHOOTING.md](TROUBLESHOOTING.md) · [../SECURITY.md](../SECURITY.md) · [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)
