# MindForge v6.9.27 发布说明（GitHub Release 参考稿）

- **版本**：`v6.9.27`（PyPI 包 `mindforge-memory` / Python 包 `mindforge`）
- **发布日期**：`2026-12-25`
- **主题**：安全与可靠性加固 + 加密库全入口解锁

> 本文件供主理人创建 GitHub Release 时参考；正式完整变更记录以根目录 [CHANGELOG.md](../CHANGELOG.md) 的 `[6.9.27] - 2026-12-25` 小节为准。

---

## 1. 八大核心亮点

1. **rekey 与派生文本列加密收敛**：`rekey` 在单事务内同时重加密正文、`archived_memories` 归档密文以及 `memory_evolutions` 预览/原因列与 `memory_notes.content`（v6.9.27 起加密库默认以 `MFENC1:` 密文存储、读取透明解密、兼容历史明文）。`MINDFORGE_ENCRYPT_DERIVED` 仍只控制向量 v2 `MFv2` blob，边界不再混淆。
2. **加密库全入口解锁**：MCP 支持 `MINDFORGE_PASSWORD` 环境变量（优先）或 `--password` 参数，daemon 支持 `MINDFORGE_PASSWORD`；未提供口令或口令错误时仍 **fail-closed**（MCP 退出码 2），绝不按明文库打开。Python SDK 通过 `init_with_password(password)` 解锁。
3. **在线快照原子 ZIP 备份与原子回滚恢复**：`MindForge.backup()` 用 SQLite 在线备份 API 生成一致性快照并打包为原子写入的 ZIP（含 `memory.db` 与可选 `.key`）；`MindForge.restore_backup`（ZIP 静态恢复）与 `StorageEngine.restore_backup`（`.db` 快照恢复，CLI `db-restore` 已对齐调用它）均具备恢复前冷备份/自动备份、`integrity_check` 与失败自动回滚，并清理 `-wal/-shm`。
4. **`doctor --fix` 与 rekey 跨进程安全护栏**：`doctor --fix` 强制前置备份、坏库或加密不一致拒修、非 TTY 无 `--yes` 跳过破坏步骤；`rekey` 递增 `key_generation` 并校验代数，防止其它已打开进程用旧密钥写覆盖；KDF legacy 参数统一走 `from_dict` 下限校验，密钥文件原子写入。
5. **REST / MCP / HTTP embedding 安全边界加固**：REST 默认无 key 401 fail-closed 之上补齐 `Host`/`Origin` 白名单、无有效 Bearer 时非 JSON Content-Type 415 防护、`MINDFORGE_ADMIN_KEY` 精确守卫 `/api/meta/report` 与 `/api/meta/privacy`、`/api/health` `critical` 返回 HTTP 503；MCP 增加畸形 `params`/`_meta` 类型守卫与 `MINDFORGE_MCP_DISABLED_TOOLS` 工具级禁用（`-32601`），只读模式对非白名单写工具返回 `isError: true`；HTTP embedding 拦截云元数据/链路本地 SSRF（私网默认拦截、可 env 放行）并限制 16MB 响应。
6. **插件加载更安全、更可预测**：安装前显式拒绝一切符号链接（含目录 symlink）并限制体积 **≤ 20 MB**、文件数 **≤ 200**；插件移到初始化阶段（或 `init_with_password` 解锁后）加载一次并缓存词表，检索热路径只读缓存、不再隐式执行 `exec_module`。可用 `MINDFORGE_PLUGIN_AUTOLOAD` 或 `config.auto_load_plugins` 控制。
7. **检索与导入工程化改进**：加密库 fuzzy 候选优先新记忆（`created_at DESC`），默认候选预算 **50,000**（`candidate_limit` 或 `MINDFORGE_FUZZY_CANDIDATE_LIMIT` 可调），截断写入 `RecallResult` 的 `fuzzy_candidate_truncated` / `warnings` / `retrieval_meta` 显式提示；`vector_search` 排序确定化；`get_indexable_documents` 改流式读取；导入器落实 `MAX_IMPORT_MESSAGES=20000` 与 JSON 深度/大小护栏。
8. **质量门禁与文档体系升级**：CI 新增独立 `lint` job（ruff 0 豁免）与 Dockerfile 静态检查、总覆盖率门禁 55%、`encryption.py` 覆盖率门禁 60%，mypy 扩至 5 个核心文件（0 error）；补齐密钥恢复 Runbook、备份恢复、升级迁移、故障排查、REST 67 端点与 MCP 90 工具参考及分层端口 ADR。

## 2. Breaking / 行为变化说明

- **插件加载时机变化**：`MemoryConfig` 新增 `auto_load_plugins=True`（默认仍自动加载插件，但时机从首次检索热路径移到引擎初始化 / `init_with_password` 解锁后）。新增或修改插件后请重启宿主或显式调用 `m.load_plugins(force=True)`。
- **GDPR 擦除更保守**：`gdpr_erase_all` 在 `backup=True` 时若备份（含 `.key` 副本）失败会**中止删除**而不是仅告警继续；确需容忍失败继续请在 Python 调用 `m.gdpr_erase_all(force=True)`（门面已透传 `force`），完全跳过备份用 `backup=False`。CLI 的 `--force` 仍是删除确认开关，`--no-backup` 对应跳过备份。
- **`restore_backup` 冷备份保留**：恢复完成后会在原目录保留 `.pre-restore-cold-*` 冷备份目录供人工回滚（返回字典新增 `cold_backup_dir`），不会自动删除，请确认系统正常后自行清理。
- **未接线旋钮标记 deprecated**：`auto_consolidate` / `consolidate_interval_hours` 从未接入后台调度器，本版正式标记 deprecated，请显式调用 `m.consolidate()`。
- **GDPR 范围口径**：`gdpr_report` 现提供全部 17 张表 `table_counts`，`gdpr_erase_all` 擦除 17 张表；但 `gdpr_export_all` 仍只导出原 5 张表原始行，外部导出文件、备份卷与独立 Preview Channel 库不在主库擦除范围内（详见 `docs/GDPR.md`）。

## 3. 升级前必读（备份提醒）

```bash
# 1) 先备份：加密库强烈建议生成包含 .key 的 ZIP 全量备份（注意保管含密钥 ZIP）
MindForge --db-path ~/.MindForge/data/store/memory.db backup

# 2) 升级安装（PyPI 包名是 mindforge-memory）
pip install -U mindforge-memory==6.9.27

# 3) 预览 schema 迁移（SQL schema 版本与 6.9.x 软件版本不同，当前 schema 最新为 2）
python -c "from mindforge.core.mindforge import MindForge; m=MindForge(encrypted=False); print(m.storage.migrate_to_latest(dry_run=True)); m.close()"

# 4) 如需执行迁移（默认会先自动做 .db 快照备份）
MindForge --db-path ~/.MindForge/data/store/memory.db migrate --force
```

- 若数据库已做 `rekey`，旧备份里的 `.db` 必须与**同一代** `.key` 配对才能解密；跨 rekey 恢复优先使用完整 ZIP 备份恢复。
- 同一数据库文件保持**单写进程**原则；rekey 后其它仍打开旧库的进程会收到 `SecurityError`（`key_generation` 不一致），请关闭并重新打开/重新解锁。

## 4. 验证数据与诚实边界

- **测试规模**：`pytest --collect-only` 收集 **2,145** 项测试（v6.9.26 为 2,048，净增 97 项）。发版前全量实测结果为 **2,128 passed + 17 skipped（0 failed）= 2,145**（Windows 3.13 环境，17 skipped 为可选依赖/平台权限条件跳过项）。
- **静态检查与覆盖率**：Ruff 0.17.6（0 豁免）0 error；mypy 1.14.1（5 个核心文件范围）0 error；实测总覆盖率 **63.27%**（21,800/34,458 行，`core/encryption.py` **88.13%**），CI 门禁为总覆盖率 ≥55%、`encryption.py` ≥60%。
- **LoCoMo 评测**：本版**未重跑** LLM 判分。最新同管道全量独立复跑判分为 **75.78%**（1,505/1,986，j3 判官）；**75.83%**（1,506/1,986）是 v6.8.8 差分协议最优基线（冻结其余 preds，仅重生成 128 道非对抗拒答）。原始逐题 JSONL 自 v6.9.21 起不随主干入库，需从历史 git tag（如 `v6.9.14`）检出或按 `docs/BENCHMARKS.md` 本地重跑。
- **架构演进边界**：物理拆分约 1.9 万行 `storage.py`、标准 RRF 替换融合权重、ANN 向量索引已在 `ADR-002` 记录路线，**留待 v7.x 演进，本版未宣称完成重构**。
- **Docker 验证边界**：Dockerfile 已做本地源码锁定安装 + 非 root `USER mindforge` + `VOLUME` + `HEALTHCHECK` 改造并通过静态检查，但本机未实际执行 `docker build`，容器构建以 CI/目标环境实测为准。
