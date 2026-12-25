# ADR-001：派生数据加密边界与可选开关

| 项目 | 内容 |
|---|---|
| 状态 | 边界澄清 **Accepted**（v6.7.6）；可选开关 + v2 blob **Accepted**（v6.7.6，默认关）；完整向量/KG/审计密文与 rekey 联动 **Deferred → M3** |
| 版本 | v6.7.6 |
| 关联需求 | F3（边界表）、F4（本 ADR）、F5（可选开关）、Q3/Q6/Q7 |

## 1. 上下文（Context）

1. 事实：v6.7.5 的加密边界只覆盖 `memories.content`（AES-256-GCM）。
   `memory_embeddings.embedding`（float32 BLOB）、`knowledge_graph.entity/description`、
   `audit_log.details` 均为明文派生数据；`memory_fts` 是 contentless FTS5，
   加密库中为空；bi-temporal 检索在加密库下跳过。
2. 矛盾：项目已在 GDPR 文档中承认向量属于派生个人数据，但对外又宣称
   "端到端加密"，边界承诺与实现不一致。
3. 约束：1610 项既有测试是行为安全网；公开 API 不得变化；历史密钥文件与
   存量库（含加密库）必须继续可读；本地无 pytest/build，验证交 CI。

## 2. 决策（Decision）

1. **术语**：统一改为"正文静态加密（派生索引除外）"，不再使用
   "端到端加密 / end-to-end encryption"承诺性表述；`SECURITY.md` 增加
   "静态加密边界"表，逐项列明加密/明文派生/功能代价/处理要求。
2. **v2 blob 格式**（仅向量，默认关闭）：
   ```
   [ MAGIC 4B = b"MFv2" ][ nonce 12B ][ salt 16B ][ ciphertext ]
   ciphertext = AES-GCM(key, base64(float32_bytes), aad=salt)
   ```
   复用 `EncryptionEngine.encrypt/decrypt` 的 KDF 版本化与 salt-as-AAD 语义；
   salt 逐条随机，nonce 逐条随机。读路径按魔数自判别：v1 原样返回，
   v2 解密 → base64 解码 → 交回 float32 bytes，检索接口不变。
3. **开关**：`MINDFORGE_ENCRYPT_DERIVED=1/true/yes/on` 或门面构造参数
   `encrypt_derived=True`，默认 `False`。仅 `encrypted=True` 且加密引擎就绪
   时生效；明文库强制不生效（fail-safe）。存量库默认关闭、不被改写。
   - **v6.9.27 边界同步注记（仅同步范围口径）**：本开关的作用域仍严格限定为
     **向量 embedding（v2 `MFv2` blob）**，不加密 KG 实体/描述、审计 `details`、
     `valid_from/valid_to` 或时间字段。v6.9.27 另在加密库中默认加密
     `memory_evolutions.from_preview`/`to_preview`/`reason` 与
     `memory_notes.content`（`"MFENC1:" + JSON(EncryptedBlob.to_dict())`
     前缀格式，透明解密、兼容历史明文行，`rekey` 一并重加密）；该 `MFENC1`
     文本列保护独立于本开关、不受本开关关闭影响。最新完整边界表见
     [SECURITY.md](../SECURITY.md#静态加密边界encryption-at-rest-boundary)。
4. **持久化**：开关状态写入 `mindforge_meta(key='encrypt_derived')`（由
   `0002_v676.up.sql` 建表）；关闭开关后旧 v2 blob 仍按魔数可读（Q7）。
5. **rekey fail-closed**：只要开关为 1、meta 为 1 或库中存在任一 v2 blob，
   `rekey()` 拒绝执行；必须在验证旧密码/写密钥前检查。
6. **候选记为 Deferred**：KG 实体 keyed-hash、审计 details 加密、全量
   rekey 联动均不在 v6.7.6 实现，列为 M3。

## 3. 后果（Consequences）

**正面**

- 对外承诺与代码事实一致，派生数据按同等敏感级处理的要求可审计。
- 默认路径字节级兼容 v6.7.5；存量库打开—关闭—再打开零变化。
- 加密库用户可显式为新增向量增加一层静态保护，且关开关后数据仍可读。

**负面 / 代价**

- 开启态向量写入/水化/检索增加一次 AES-GCM 与 base64 开销（微秒级/条）。
- 开启态无法直接 rekey，需先关闭开关并重建派生数据（删除 v2 向量、
  重新生成 v1 向量）后才能切钥。
- 仍有 KG/审计明文派生数据未按同等强度保护，故本 ADR 只解决边界诚实性与
  向量的可选保护，不宣称"全量密文"。

## 4. 备选方案与否决理由（Alternatives）

| 备选 | 否决理由 |
|---|---|
| 立即把向量/KG/审计全部改成密文并联动 rekey | 需改 19k 行 storage 与多个写路径，风险超出本版；rekey 失败会产生不可解数据；记为 M3 |
| 关开关后读取 v2 blob 直接报错 | 违反 Q7（不得产出不可解数据）且用户体验差；本方案按魔数自判别，选"可解" |
| 只检查开关状态就允许 rekey | 覆盖不了"开→写→关→rekey"漏洞（R-C1）；必须同时检查 sealed_count |
| 自研 HMAC-XOR 等轻量加密 | 项目已废弃自研 fallback；必须用已验证的 AES-GCM 原语 |
| 引入 alembic 做迁移 | 引入 SQLAlchemy 依赖，超出零依赖定位；本版用纯 SQL + importlib.resources |

## 5. 兼容性（Compatibility）

- 历史密钥文件（scrypt / PBKDF2-600k / PBKDF2-60k）与 KDF 分派不变。
- v1 blob 读路径原样保留；v1/v2 混合库可共存读取。
- 明文库强制关闭派生加密，即使误配环境变量也不会产生密文向量。
- DDL 由 `0002_v676.up.sql` 一次性写全（meta 表、复合索引、归档密文列），
  均为 `IF NOT EXISTS` / `ADD COLUMN ... DEFAULT` 语义，旧二进制可打开新库。

## 6. rekey 联动（Rekey Coupling）

- 检查点：`MindForge._rekey_locked()` 最开头，早于 `get_key_params()` 与
  旧密码验证；抛 `SecurityError`，返回结构与字段不变。
- 判据：`storage.encrypt_derived or storage._get_encrypt_derived_meta()
  or storage._count_sealed_embeddings() > 0`。
- 成功 rekey 后库中不得残留 v2 blob，meta 应为 0；完整自动重加密联动
  属于 M3，本版以 fail-closed 保证"不产生不可解数据"这一底线。

## 7. 验证（Validation）

- 本地静态：`python -m py_compile` 逐个编译改动的 .py；grep 断言魔数、
  开关、环境变量、fail-closed 均存在；`git diff` 审公开面。
- CI 动态（交 QA/CI）：默认关闭时 1610 项测试全绿且向量表字节级一致；
  开启态写入无明文 float32 且检索命中；开→关后旧 blob 可读；
  开启态/存在 v2 blob 时 rekey 抛 SecurityError；升级往返可读。
- 迁移：`migrate_to_latest(dry_run=True)` 不改库；正常迁移有备份与审计；
  脚本失败整批回滚且版本保持起点。

## 8. 未决（Open Questions / Deferred）

- M3：KG 实体 keyed-hash、审计 details 加密、切钥时派生数据自动重加密。
- M3：RRF 权重校准与检索魔数配置化（与加密边界无关，另行 ADR）。
- 待 CI 验证：`--cov-fail-under` 收紧值、wheel 内迁移脚本可发现性
  （R-A4，已配 `package-data`）、`category != 'trash'` 对复合索引的
  EXPLAIN 命中情况（R-D2）。
