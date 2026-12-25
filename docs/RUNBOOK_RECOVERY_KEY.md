# MindForge 恢复密钥（Escrow）应急运维手册

> 自 **v6.9.28** 起支持：`MindForge key-recovery` 子命令提供加密恢复密钥托管（escrow）创建与遗忘旧口令后的口令重置。
> 相关底层能力由 `mindforge.core.encryption.create_key_escrow` 与 `reset_password_with_recovery_key` 提供。
> **v6.9.29 故障安全增强**：`create` 覆盖已存在 escrow 需显式 `--force`（或 `--yes`）确认；`reset-password` 增加 `<key_file>.lock` 跨进程排他锁与派生加密向量前置拒绝，并修复了旧版失败路径可能误删 `.rekey-tmp` 预写密钥文件导致恢复材料丢失的风险（详见 §5 失败恢复状态机）。

> **凭据输入安全提醒（v6.9.29）**：CLI 在 `create` 成功读入口令后清除进程 env 中的 `MINDFORGE_PASSWORD` / `MINDFORGE_OLD_PASSWORD`，在 `reset-password` 读取后立即清除 `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD`（并清除残留的旧口令 env），以减少子进程继承；但 **shell 启动前的历史记录与外部进程仍可能看到它们**——尤其 **`VAR=值 cmd` 行内环境变量前缀同样会被 bash/zsh 记入 history**。优先使用 TTY 交互隐藏输入，或在 shell 中用 `read -s VAR` 后 `export VAR` 再执行命令。`--password` / `--recovery-key` 参数在 `ps` 进程列表中可见。`--yes`（非 TTY 确认）只是防误触确认，**不是身份权限校验**。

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

- `--db-path`：可放在顶层子命令之前（`MindForge --db-path /data/memory.db key-recovery ...`），也可放在 `key-recovery` 之后；均省略时使用 CLI 默认库路径（`MINDFORGE_DB_PATH` 或 `~/.MindForge/data/store/memory.db`）。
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
MindForge --db-path /data/memory.db key-recovery create

# 自定义 escrow 存放位置（例如离线挂载点）
MindForge --db-path /data/memory.db key-recovery create \
  --escrow-path /mnt/offline-escrow/prod.recovery.json
```

### 3.2 推荐方式 B：交互终端隐藏输入（不进入 shell history）

```bash
MindForge --db-path /data/memory.db key-recovery create
# 终端提示：请输入当前加密口令:  （输入时不回显，仅 TTY 下生效）
```

### 3.3 不推荐：命令行 `--password` / `--recovery-key`

`--password` 会暴露在进程列表与 shell history 中，CLI 会打印 stderr 警告；仅在临时、受控的测试环境使用：

```bash
MindForge --db-path /data/memory.db key-recovery create --password '当前口令'
```

如需使用外部生成的高强度自定义恢复密钥，可传 `--recovery-key '...'`（省略则由底层自动生成随机 `MFREC1-...`）。自定义密钥必须有足够熵，否则离线猜测风险由使用者承担。

### 3.4 成功输出

CLI 在 stdout 输出：
- `Escrow 文件路径`
- 醒目警告（仅此一次显示，立即离线分地抄写/保存，勿存网盘或聊天工具）
- **恢复密钥原文（单独一行，仅出现一次）**

非 TTY 且未提供 `MINDFORGE_PASSWORD`/`--password` 时：不会卡 `input()` 或 `getpass`，直接输出中文错误到 stderr 并以非 0 退出。

### 3.5 目标 escrow 文件已存在时的覆盖保护（v6.9.29 新增）

自 v6.9.29 起，若默认路径（`<key_file>.recovery.json`）或 `--escrow-path` 指定的 **escrow 文件已存在**，`create` 默认**拒绝覆盖并以非 0 返回码退出**，错误信息会明确提示继续执行将使旧恢复密钥作废：

- **确认要重建/刷新托管**（例如普通 `rekey` 换 DEK 后旧 escrow 失效需重建，见 §5.2）：**先手动复制备份旧 escrow 文件**到安全位置，再显式加 **`--force`**（或 `--yes`）执行：
  ```bash
  MindForge --db-path /data/memory.db key-recovery create --force
  ```
- **旧恢复密钥覆盖即作废**：`--force` 成功生成并覆盖 escrow 后，若本次使用了新生成的随机恢复密钥，**旧恢复密钥立即无法再解开新的 escrow 文件**；请立即用 stdout 新输出的 `MFREC1-...` 替换离线保管记录并安全销毁旧纸条/旧密码管理器条目。若覆盖中途失败，请以你事先备份的旧 escrow 副本为准恢复。

---

## 4. 口令重置：`key-recovery reset-password`

适用：已经创建过 escrow 并持有对应恢复密钥，但**忘记了当前口令**。无需提供旧口令。

> **v6.9.29 执行前提与并发约束**：
> - **跨进程排他锁**：`reset-password` 会获取 `<key_file>.lock` 跨进程排他锁，防止两个重置/重加密流程并发改同一密钥文件。该锁只约束同样遵守该锁协议的进程；**运维最佳实践仍是先停止所有访问同一库的 daemon / MCP / REST 等写进程**再执行，避免业务并发写与 `key_generation` 代际保护相互干扰。
> - **派生向量加密前置拒绝**：与正常 `rekey` 一致，**若库开启了派生加密（`MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived`）或仍存在 v2 `MFv2` sealed 加密派生向量，`reset-password` 会在修改数据库前拒绝执行**。需先关闭派生加密开关并清理/重建 v2 向量后重试（详见 [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)）。

### 4.1 推荐方式 A：环境变量 + `--yes`（脚本 / 非交互运维）

非交互环境（stdin 非 TTY，如 SSH 非交互命令、CI、管道）**必须显式加 `--yes`**，否则一律拒绝执行、绝不阻塞等待输入：

```bash
export MINDFORGE_RECOVERY_KEY='MFREC1-...粘贴你的恢复密钥...'
export MINDFORGE_NEW_PASSWORD='你的高强度新口令'
MindForge --db-path /data/memory.db key-recovery reset-password --yes
unset MINDFORGE_RECOVERY_KEY MINDFORGE_NEW_PASSWORD
```

默认路径推导省略写法（key 默认解析为 `/data/.key`，escrow 默认 `/data/.key.recovery.json`）：

> ⚠️ **不要用 `VAR=值 MindForge ...` 行内前缀传密钥**：bash/zsh 会把整条命令（含恢复密钥明文）记入 `~/.bash_history` / `~/.zsh_history`。推荐用 `read -s` 无回显读入再导出：

```bash
read -rsp "Recovery key: " MINDFORGE_RECOVERY_KEY && echo
read -rsp "New password: " MINDFORGE_NEW_PASSWORD && echo
export MINDFORGE_RECOVERY_KEY MINDFORGE_NEW_PASSWORD
MindForge --db-path /data/memory.db key-recovery reset-password --yes
unset MINDFORGE_RECOVERY_KEY MINDFORGE_NEW_PASSWORD
```

### 4.2 推荐方式 B：交互终端（全部隐藏提示输入）

```bash
MindForge --db-path /data/memory.db key-recovery reset-password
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

1. **事务重加密与原子替换**：数据库内加密记忆（含归档与 `MFENC1:` 派生文本列）在事务保护下重加密到新口令对应的新 DEK（`rekeyed_count` 为重加密条数），随后经预写 `.rekey-tmp` → 备份旧 `.key` 为 `.bak` → 原子替换正式 `.key` 的顺序完成切换，并用同一恢复密钥重新封装 escrow。
2. **旧密钥自动备份为 `.bak`（重要安全提醒）**：旧密钥文件备份为 `<key_file>.bak`（0600/权限收紧），用于回滚与救援。**旧 `.bak` 配合旧口令仍能解开重置前生成的历史数据库备份**——它不是无用的废文件。请在确认新口令完全可用、确认无需回滚到重置前快照后，安全删除 `.bak` 或离线妥善保管，不要长期留在默认工作目录中。
3. **Escrow 自动更新**：`escrow_updated` 表示 escrow 是否已用**同一恢复密钥**同步更新到新密钥文件状态。
   - 正常为 `True`：同一个恢复密钥以后可再次执行 `reset-password`，无需重新抄写新恢复密钥。
   - 若 `escrow_updated=False` 或报错「数据库与密钥文件已切换到新口令，但恢复托管文件更新失败」：按下方 **§5.1 情形 c** 处理（直接用新口令验证登录，再 `create --force` 重建 escrow）。
4. **立即验证**：执行一次带 `MINDFORGE_PASSWORD=新口令` 的 `MindForge stats` 或 `search`（验证完建议清理会话内变量），确认数据完整可读。

### 5.1 失败恢复状态机（v6.9.29 核心故障安全承诺）

> **背景与修复说明**：6.9.28 版本在极端失败分支下曾因清理预写临时文件而误删 `.rekey-tmp`，若当时数据库文件已切换而新正式密钥文件未就位，会导致仅凭内存新口令难以直接恢复的问题；**该风险已在 6.9.29 修复**。6.9.29 起 `.rekey-tmp`（重加密期间预写的新口令密钥文件副本）遵循**「绝不在状态不确定时删除」**原则，CLI 会按真实落盘状态给出明确错误指引：

| 情形 | 报错/状态特征 | 数据库与正式 `.key` 当前状态 | 正确处置步骤（照此操作，切勿乱删文件） |
| --- | --- | --- | --- |
| **a) 已明确回滚** | 错误明确写明**「数据库已回滚到原密钥」**（rollback completed） | 数据库与正式 `.key` 均保持原状，未切到新口令 | **无需任何修复**，直接用**原口令**正常解锁使用即可；排查失败原因（如磁盘空间不足）后再重试 |
| **b) 回滚未完成 / 状态不确定** | 报错给出 `.rekey-tmp` 的具体路径（如「数据库密钥回滚失败，新口令对应的密钥文件已保留在 …」或「数据库重加密未完成，库侧回滚状态未确认…」） | 正式 `.key` 仍为旧密钥；库内数据处于「已切新 DEK 但回滚失败」或「重加密事务未确认」状态；`.rekey-tmp` 保存着**新口令派生的密钥副本** | **绝对不要手动删除 `.rekey-tmp`！** 先立即停止所有读写该库的进程，将 `.db`（连同 `-wal`/`-shm`）、正式 `.key`、`.bak` 与 `.rekey-tmp` **整体复制备份到独立目录**。随后用**新口令**触发恢复：Python 调用 `MindForge.init_with_password(新口令)`（或 CLI 以新口令初始化）——其内部在 `<key_file>.lock` 锁内执行 `_maybe_recover_rekey`：若 tmp 能解开库中样本密文（库已切新 DEK），会把 tmp 原子替换为正式 `.key` 完成恢复；若 tmp 确定性解不开（`SecurityError`，说明库仍是旧密文），会安全清理这份多余 tmp（正式 `.key` 与库均未动），随后本次 `init_with_password(新口令)` 会因新口令与旧 `.key` 不符而报口令校验失败——此时直接**改用原旧口令正常初始化即可**（库与 `.key` 一直是旧密钥，数据完好）。若遇 DB 被锁/IO 异常等不确定状态，tmp 会继续保留供下次重试；上述操作仍失败时请联系维护者并提供脱敏错误信息。另：用原旧口令初始化不会误删 tmp（密码与 tmp 的 `verify_blob` 不匹配时直接保留 tmp 返回） |
| **c) 库已切到新口令、仅托管更新失败** | 错误明确说明**「数据库与密钥文件已切换到新口令，但恢复托管文件更新失败」** | 数据已完整加密在新 DEK 下，正式 `.key` 已是新口令对应版本 | **直接用新口令正常登录库**（先备份当前库与 `.key`）验证数据完好；然后用原恢复密钥重新执行 `MindForge key-recovery create --force`（或 `--escrow-path` 指定原路径）**为新 DEK 重建托管文件**。注意：此时若生成新随机恢复密钥，必须替换离线保存的旧恢复密钥；也可在 create 时显式传 `--recovery-key` 使用原恢复密钥材料以保持不变 |

### 5.2 普通 `rekey` 与托管 escrow 的关系（重要）

- **普通 `rekey` 不会自动重写或绑定代际更新 escrow**（属于后续大版本演进能力）：执行普通 `rekey`（换口令或 `--upgrade-only`）会改变库 DEK 或密钥派生参数，旧 escrow 封装的仍是旧 DEK，**普通 rekey 后旧 escrow 将失效**。
- 若你希望 `rekey` 后继续保留遗忘口令找回能力，请在 `rekey` 完成后执行一次 `MindForge key-recovery create --force` 刷新托管，并按提示妥善保存恢复密钥（若使用 `--force` 生成了新随机恢复密钥，务必更新离线备份）。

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

**Q4：`reset-password` 失败（恢复密钥错误 / escrow 损坏 / 磁盘写入异常）会损坏现有数据库吗？**
A：恢复密钥错误或 escrow 解密失败会在动库前直接拒绝。若在写入阶段发生系统级异常，6.9.29 不会留下不可辨别的静默状态，也不会在状态不确定时删除 `.rekey-tmp`——请**严格按错误消息对照 §5.1 失败恢复状态机 a/b/c 处置**（尤其是情形 b 下切勿删除 `.rekey-tmp`，先整体备份 `.db`/`.key`/`.rekey-tmp`）。CLI 不会回显你输入的恢复密钥或新口令。

**Q5：第一次 reset 成功后，又忘了刚设的新口令怎么办？**
A：只要 `escrow_updated=True` 且你仍持有**同一个恢复密钥**与对应 escrow 文件，直接再次执行 `reset-password` 设一个更新的口令即可（支持同一恢复密钥多次重置）。

**Q6：旧口令和恢复密钥、escrow 文件都丢了，能从 `.bak` 恢复吗？**
A：`.bak` 只是旧密钥参数文件备份，不包含口令本身；没有旧口令或恢复密钥仍无法解锁密文。请务必执行第 6 节的离线分地保管策略。
