# MindForge 恢复密钥（Escrow）应急运维手册

> 自 **v6.9.28** 起支持：`mindforge key-recovery` 子命令提供加密恢复密钥托管（escrow）创建与遗忘旧口令后的口令重置。
> 相关底层能力由 `mindforge.core.encryption.create_key_escrow` 与 `reset_password_with_recovery_key` 提供。

---

## 1. 适用场景与威胁模型

普通加密库的 DEK（数据加密密钥）由口令经 KDF（默认 scrypt `N=2^16, r=8, p=1`）派生保护；一旦口令遗忘且没有托管材料，密文**在数学上不可恢复**。

`key-recovery` 引入一份独立的「恢复托管文件（escrow）」与一把「恢复密钥（`MFREC1-...`）」，用于在遗忘旧口令但**事先创建了 escrow 且保管了恢复密钥**的前提下，无需旧口令即可事务重加密到新口令。

### 1.1 四要素安全矩阵

| 要素 | 单独泄漏/丢失的影响 | 作用 |
| --- | --- | --- |
| 当前口令 `MINDFORGE_PASSWORD` | 单独口令（无 `.key` 文件）不足以离线解库；口令 + `.key` 可正常打开库 | 日常解锁；`create` 创建托管时必须验证当前口令 |
| 密钥文件 `.key`（含 salt / KDF 参数 / `verify_blob`） | 单独 `.key`（无口令）不可直接解密 | 口令解锁与重加密的参数载体 |
| Escrow 托管文件（默认 `<key_file>.recovery.json`，权限 0600） | **只有 escrow 文件而没有恢复密钥：无法解库** | 封装了用恢复密钥保护的恢复材料 |
| 恢复密钥 `MFREC1-...` | **只有恢复密钥而没有 escrow 文件：无法解库** | 解密 escrow、证明持有者有权重置口令 |

### 1.2 核心安全结论

1. **escrow 文件与恢复密钥缺一不可**：攻击者只偷到服务器上的 `.recovery.json` 或只拿到恢复密钥字符串，均无法解密数据库。
2. **口令与恢复密钥同时丢失仍不可逆**：若用户同时忘记当前口令、又丢失恢复密钥或 escrow 文件，数据仍然无法恢复。本工具不是绕过加密的「万能后门」。
3. **托管不降低暴力破解门槛**：攻击者若拿到 `escrow` 文件和恢复密钥，即可离线重置口令，因此二者必须**离线、分地**保管，不能都留在应用服务器同一目录下。
4. **恢复密钥不会自动上传或记录日志**：CLI 仅在 `create` 成功时把恢复密钥打印到 stdout **一次**，绝不写入日志文件或 stderr。

---

## 2. 路径解析约定（与 `rekey` 一致）

- `--db-path`：可放在顶层子命令之前（`mindforge --db-path /data/memory.db key-recovery ...`），也可放在 `key-recovery` 之后；均省略时使用 CLI 默认库路径（`MINDFORGE_DB_PATH` 或 `~/.MindForge/data/store/memory.db`）。
- `--key-file`：省略时调用项目统一 `resolve_key_file(db_path, None)`，默认解析为**数据库同目录 `.key`**（并兼容 legacy `./data/.key`），不会抛出 `TypeError`。
- `--escrow-path`：省略时默认为 **`<解析后的 key_file>.recovery.json`**，例如：
  - `key_file = /data/.key` → `escrow_path = /data/.key.recovery.json`。

---

## 3. 创建恢复托管：`key-recovery create`

前提：当前库已启用加密且存在 `.key` 密钥文件；操作者**知道当前正确口令**。

### 3.1 推荐方式 A：环境变量（适合自动化 / Secret 注入）

```bash
# Linux / macOS / 容器环境（建议通过 secret 管理器或受控 shell 注入）
export MINDFORGE_PASSWORD='你的当前口令'
mindforge --db-path /data/memory.db key-recovery create

# 自定义 escrow 存放位置（例如离线挂载点）
mindforge --db-path /data/memory.db key-recovery create \
  --escrow-path /mnt/offline-escrow/prod.recovery.json
```

### 3.2 推荐方式 B：交互终端隐藏输入（不进入 shell history）

```bash
mindforge --db-path /data/memory.db key-recovery create
# 终端提示：请输入当前加密口令:  （输入时不回显，仅 TTY 下生效）
```

### 3.3 不推荐：命令行 `--password` / `--recovery-key`

`--password` 会暴露在进程列表与 shell history 中，CLI 会打印 stderr 警告；仅在临时、受控的测试环境使用：

```bash
mindforge --db-path /data/memory.db key-recovery create --password '当前口令'
```

如需使用外部生成的高强度自定义恢复密钥，可传 `--recovery-key '...'`（省略则由底层自动生成随机 `MFREC1-...`）。自定义密钥必须有足够熵，否则离线猜测风险由使用者承担。

### 3.4 成功输出

CLI 在 stdout 输出：
- `Escrow 文件路径`
- 醒目警告（仅此一次显示，立即离线分地抄写/保存，勿存网盘或聊天工具）
- **恢复密钥原文（单独一行，仅出现一次）**

非 TTY 且未提供 `MINDFORGE_PASSWORD`/`--password` 时：不会卡 `input()` 或 `getpass`，直接输出中文错误到 stderr 并以非 0 退出。

---

## 4. 口令重置：`key-recovery reset-password`

适用：已经创建过 escrow 并持有对应恢复密钥，但**忘记了当前口令**。无需提供旧口令。

### 4.1 推荐方式 A：环境变量 + `--yes`（脚本 / 非交互运维）

非交互环境（stdin 非 TTY，如 SSH 非交互命令、CI、管道）**必须显式加 `--yes`**，否则一律拒绝执行、绝不阻塞等待输入：

```bash
export MINDFORGE_RECOVERY_KEY='MFREC1-...粘贴你的恢复密钥...'
export MINDFORGE_NEW_PASSWORD='你的高强度新口令'
mindforge --db-path /data/memory.db key-recovery reset-password --yes
unset MINDFORGE_RECOVERY_KEY MINDFORGE_NEW_PASSWORD
```

默认路径推导省略写法（key 默认解析为 `/data/.key`，escrow 默认 `/data/.key.recovery.json`）：

```bash
MINDFORGE_RECOVERY_KEY='...' MINDFORGE_NEW_PASSWORD='...' \
  mindforge --db-path /data/memory.db key-recovery reset-password --yes
```

### 4.2 推荐方式 B：交互终端（全部隐藏提示输入）

```bash
mindforge --db-path /data/memory.db key-recovery reset-password
# 1) Recovery key: ...        （TTY 隐藏输入）
# 2) 请输入新口令: ...         （隐藏输入）
# 3) 请再次输入新口令: ...     （二次确认一致才继续）
# 4) 确认使用恢复密钥重置加密口令并事务重加密数据？[y/N]: y
```

### 4.3 关于 `--recovery-key` 可选参数

`key-recovery` 解析器保留可选 `--recovery-key` 参数：
- 对 `create`：表示「自定义恢复密钥材料」。
- 对 `reset-password`：支持作为回退输入，但**不推荐**（容易留在 shell history，CLI 会打印 stderr 警告）。恢复密钥输入优先级为：
  `MINDFORGE_RECOVERY_KEY` 环境变量 → 可选 `--recovery-key`（带警告） → TTY `getpass` 输入。
- **本命令刻意不提供把恢复密钥放在位置参数里的用法。**

### 4.4 新口令强度与确认规则

- 新口令获取：`MINDFORGE_NEW_PASSWORD` → TTY 两次 `getpass`（不一致立即报错，不回显）。
- 最小长度/强度：与 `mindforge/core/encryption.py` 的 `from_password` / `init_engine` 保持一致——该层要求字符串口令、无额外最小位数硬编码限制，CLI 层要求**非空字符串**。生产环境强烈建议自行使用 ≥16 位随机口令。
- 非 TTY 无 `--yes`：直接报错返回非 0（不会调用 `input()`）。

---

## 5. 重置成功后的文件行为与收尾检查

底层 `reset_password_with_recovery_key` 成功返回 `success` / `rekeyed_count` / `key_file` / `escrow_path` / `escrow_updated` 等字段，CLI 会展示这些信息：

1. **事务重加密**：数据库内加密记忆在事务保护下重加密到新口令（`rekeyed_count` 为重加密条数）；失败不会留下半新半旧的混合口令状态。
2. **旧密钥自动备份为 `.bak`**：旧密钥文件被备份（默认 `<key_file>.bak` 命名），便于核对与紧急回滚参考。请在确认新口令完全可用后，妥善归档或安全删除 `.bak`，避免遗留混淆。
3. **Escrow 自动更新**：`escrow_updated` 表示 escrow 是否已用**同一恢复密钥**同步更新到新密钥文件状态。
   - 正常为 `True`（是）：同一个恢复密钥以后可再次执行 `reset-password`（二次重置），无需重新抄写新恢复密钥。
   - 若出现 `escrow_updated=False`：请立刻用**新口令**再执行一次 `key-recovery create --escrow-path <同一escrow路径>` 刷新托管文件（若换新恢复密钥，务必替换旧记录）。
4. **立即验证**：执行一次带 `MINDFORGE_PASSWORD=新口令` 的 `mindforge stats` 或 `search`，确认数据完整可读。

---

## 6. 离线分地保管建议

- **三地分离原则**：
  - 在线库与 `.key`：应用数据卷（正常运维位置）。
  - Escrow 文件：单独的离线介质或受控备份卷（不必与 `.key` 放同一位置，也可放在别处并在 `create`/`reset` 时用 `--escrow-path` 指向它）。注意：一旦把 escrow 复制/移到其他路径，后续 `create`/`reset-password` 若省略 `--escrow-path` 仍默认找 `<key_file>.recovery.json`，因此要么保留默认位置副本并定期轮换，要么每次显式传 `--escrow-path`。
  - 恢复密钥：纸质密封/保险箱或专用离线密码管理器，**异地**存放，与 escrow 介质不放在同一地点。
- **权限**：escrow 文件由底层以 0600 原子写入；Docker/宿主机挂载目录请确保属主为运行用户（如容器内 uid 10001 的 `mindforge`）。
- **禁止做法**：不要把恢复密钥写进代码仓库、CI 普通变量明文回显、聊天群、网盘便签或与 `.key` 同目录的未加密文本文件。
- **定期演练**：每季度在**库副本**上演练一次 `create` → `reset-password` → 新口令读库，验证保管记录确实可用。

---

## 7. 排错 FAQ

**Q1：`❌ 密钥文件不存在: ...`**
A：默认找数据库同目录 `.key`。若你的密钥文件在别处，显式加 `--key-file /路径/xxx.key`（放在 `key-recovery` 后面或顶层 `--key-file` 均可）。未加密库（`init --no-encrypt`）没有 `.key`，无法也不需要创建口令恢复托管。

**Q2：非交互环境报错「必须显式指定 --yes」或「未提供 MINDFORGE_RECOVERY_KEY / MINDFORGE_NEW_PASSWORD」**
A：非 TTY 环境不会弹交互提示，请检查三个环境变量是否已正确导出，并显式带 `--yes`。本命令不会用空密码静默重加密。

**Q3：`create` 报「当前口令验证失败或密钥文件不可用」**
A：说明输入的 `MINDFORGE_PASSWORD` 与该 `.key` 的 `verify_blob` 不匹配（口令错误或 `.key` 不是该库的密钥）。`create` 在口令验证失败时**不会创建 escrow**。

**Q4：`reset-password` 失败（恢复密钥错误 / escrow 损坏）会损坏现有数据库吗？**
A：不会以半完成状态提交——底层在事务保护下重加密，验证失败会报错并以非 0 退出；CLI 不会回显你输入的恢复密钥或新口令。若持有旧口令，仍可用原口令打开库；若旧口令已遗忘但 escrow 有副本，可换用备份的 escrow 重试。

**Q5：第一次 reset 成功后，又忘了刚设的新口令怎么办？**
A：只要 `escrow_updated=True` 且你仍持有**同一个恢复密钥**与对应 escrow 文件，直接再次执行 `reset-password` 设一个更新的口令即可（支持同一恢复密钥多次重置）。

**Q6：旧口令和恢复密钥、escrow 文件都丢了，能从 `.bak` 恢复吗？**
A：`.bak` 只是旧密钥参数文件备份，不包含口令本身；没有旧口令或恢复密钥仍无法解锁密文。请务必执行第 6 节的离线分地保管策略。
