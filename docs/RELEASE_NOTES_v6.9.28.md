# MindForge v6.9.28 发布说明（GitHub Release 参考稿）

- **版本**：`v6.9.28`（PyPI 包 `mindforge-memory` / Python 包 `mindforge`）
- **发布日期**：`2026-12-25`
- **主题**：存储物理拆包与分层解耦完成 + 标准 RRF 主路径融合 + 加密检索容量与密钥托管恢复闭环

> 本文件供主理人创建 GitHub Release 时参考；完整变更与实现细节以 [CHANGELOG.md](../CHANGELOG.md) 的 `[6.9.28] - 2026-12-25` 小节及 [ADR-002-layering-and-ports.md](ADR-002-layering-and-ports.md) 为准。

---

## 1. 八大核心亮点

1. **`storage.py` 物理拆包完成（O11）**：原约 2 万行的单文件 `mindforge/core/storage.py` 拆分为 **968 行外观类** + `mindforge/core/storage_engines/` 下 **11 个领域 mixin 模块**。拆分前 **304 个方法签名与 71 个模块级导出符号 100% 保留**，`inspect.getsource` 锚点测试全过；子包 `__init__.py` 已加入 `pyproject.toml` packages，真实 wheel 构建包含全部新模块。外观与公开 API 完全兼容。
2. **`core` → `modules` 依赖清零（O10 闭环）**：`mindforge/core/` 内（唯一白名单装配模块 `mindforge/core/module_defaults.py` 除外）对 `mindforge.modules` 的直接 import 从 **44 处降为 0**（`mindforge.py` 42 处 + `embedding.py` 2 处全部收口）。`module_defaults.default_module_factories()` 统一注册 **44 个**工厂键，`ModuleRegistry` 保持懒加载与实例缓存语义；`ports.py` 新增 `ModuleRegistryPort` / `ModuleDefaultsPort` / `RankedFusionPort`。永久 AST 守卫测试防止依赖回流。
3. **标准 RRF 融合进入主路径（O22）**：新增纯函数模块 `mindforge/core/fusion.py`（`reciprocal_rank_fusion(ranked_lists, k=60.0, weights=None)`，标准公式 `Σ w_i/(k+rank_i)`）。`MindForge.search_broad` 与 `MindForge.search_enhanced` 默认 `fusion_strategy="rrf"`、`rrf_k=60.0`（解析优先级：显式参数 > 环境变量 `MINDFORGE_FUSION_STRATEGY` / `MINDFORGE_RRF_K` > `MemoryConfig`）。多查询入口 `search_multi` 为保持 query-priority 契约默认仍为 `"legacy"`（可显式或经 env 切 `"rrf"`）；单路 `mf.search` / `QueryEngine.search` 的分数与排序完全不变。
4. **加密库模糊检索突破候选窗口（R3 盲索引）**：新增 keyed-hash 盲索引表 `memory_blind_index(token_hash, memory_id)`（HMAC 子密钥由 DEK 域分离派生，明文词项不落盘），在写入/更新/批量写事务内同步维护；`rekey` 同事务清空并标 `stale`，按新 `key_generation` 经 `rebuild_blind_index()` 透明流式重建。当候选窗口确实截断时优先按盲索引命中票数召回**超出候选窗口的老记忆**（50,050 条实测最老目标可命中），0 命中或窗口充足时回退原窗口路径。`MINDFORGE_BLIND_INDEX=0` 可禁用。
5. **加密向量检索取消默认 10 万条硬顶（R3）**：改为流式分块扫描 + 有界最小堆，内存复杂度 **O(top_k)**，100,050 条规模实测最老目标向量可正常召回；可选 `max_scan` 参数按需限量，排序保持确定。顺带修复硬删加密记忆时对 contentless FTS5 执行 delete 导致的 `database disk image is malformed` 错误。
6. **可选密钥托管与遗忘口令恢复（R8 闭环）**：`encryption.py` 新增 `generate_recovery_key` / `create_key_escrow` / `recover_key_from_escrow` / `recover_engine_from_escrow` / `reset_password_with_recovery_key`；CLI 新增 `key-recovery create` 与 `key-recovery reset-password`。Escrow 用恢复密钥（`MFREC1-...`）经 AES-256-GCM（AAD 固定 `MFRESCROW1`）加密保护 DEK，0600 原子写；重置走预写 `.rekey-tmp` → 全库/归档/`MFENC1` 事务重加密 → `.bak` 备份 → 原子替换 → **同一恢复密钥更新 escrow**（同一恢复密钥可多次找回）。**默认不开启托管**。详见 [RUNBOOK_RECOVERY_KEY.md](RUNBOOK_RECOVERY_KEY.md)。
7. **备份轮转可控（Y5）**：新增 `mindforge/core/backup_retention.py` 的 `rotate_backups`（`keep>=1` 校验、白名单文件名模式、防 symlink/子目录/冷备份/隐藏文件误删、支持 `dry_run`）。CLI `backup` 与 `db-backup` 支持 `--keep N` 与环境变量 `MINDFORGE_BACKUP_KEEP`；默认未设或为 `0` 不自动删保持兼容，显式 `--keep<1` 或轮转删除失败返回 **rc=2**（新备份保留不损）。详见 [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md)。
8. **CI、类型与发布门禁加固**：mypy 1.14.1 门禁从 5 个扩到 **10 个模块**（新增 `lang.py`、`ports.py`、`fusion.py`、`query.py`、`module_defaults.py`），0 error 且未加 `disable_error_code`；CI 新增真实 `docker` job（`docker (build & smoke)`）与 `release.yml` 的 `release_gate.py` 轮询门禁（修复同 SHA 同时推 master+tag 的 Release 误拒）；`requirements-dev.txt` 补齐 `build`/`setuptools`/`wheel` 固定版本使 wheel 对账测试不再 skip；CI 总覆盖率门禁上调至 ≥75%（`--cov-fail-under=75`）、`encryption.py` 行覆盖率门禁上调至 ≥85%，并新增 `fusion.py` 与 `backup_retention.py` 行覆盖率门禁均 ≥85%。详见 [ADR-002](ADR-002-layering-and-ports.md) 与 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)。

## 2. Breaking 与行为变化及迁移建议

- **【行为变化】`search_broad` / `search_enhanced` 默认融合策略改为 RRF**：
  - 默认 `fusion_strategy="rrf"`、`rrf_k=60.0`。如需恢复旧合并行为，传 `fusion_strategy="legacy"` 或设置环境变量 `MINDFORGE_FUSION_STRATEGY=legacy`。
  - **分数尺度变化（重点）**：RRF 模式下返回项的 `relevance_score` 是 **RRF 量纲（约 0.016–0.05）**，不再是原始相似度分数。**如果你的业务代码依赖 `relevance_score` 做固定阈值（如 `> 0.3`）二次过滤，请改用 `retrieval_meta` 判断融合策略或回切 `"legacy"`，并改用 RRF 名次/前 K 截断筛选**。`recall_result.retrieval_meta` 会记录 `fusion_strategy` / `rrf_k` / `fusion_details`；`search_enhanced` 返回 dict 新增顶层 `retrieval_meta` 键。
  - **不受影响**：单路 `mf.search(query)` / `QueryEngine.search` 的分数、排序与 `min_relevance` 语义完全不变；`search_multi` 默认仍为 `"legacy"` 且保留 `strategy_used == "multi:Nqueries"`（显式切 RRF 时为 `"multi:Nqueries+rrf"`）。
- **本地 A/B 实测（无外部 LLM judge，如实披露收益与回退）**：
  - 中文换说法 24 问：Recall@10 两者均 `1.0000`，MRR legacy `0.9583` → RRF `0.9792`（**+0.0209**）；
  - 10 个多视角实体查询：Recall@10 / MRR 均 `1.0`；
  - 合成 3 路异尺度 200 问：Recall@10 `0.4575` → `0.7362`（**+0.2787**），MRR `0.8499` vs `0.8368`（**-0.0131**，小幅回落）。
  - **未重跑 LoCoMo 外部 LLM judge**，因此不把上述本地指标宣称为 LoCoMo 判分提升。
- **加密库新增派生结构**：
  - 启用盲索引的加密库会多出 `memory_blind_index` 表（占用额外磁盘，不存明文词项）；`rekey` 后按新密钥代际重建。它**不计入** `gdpr_report` 的 17 表 `table_counts` 口径（GDPR 擦除会额外表清理盲索引），数据主体统计口径保持向后兼容。
  - 盲索引定位为「解决候选窗口截断时老记忆 fuzzy 召回丢失」的加密检索补盲结构，不是全文语义向量索引，也不消除加密库无 FTS5 明文全文索引、第 5 路 temporal 跳过的既有边界。
- **可选托管的密钥材料保管纪律**：`key-recovery create` 生成的恢复密钥只在 stdout 显示一次，请离线、分地保存恢复密钥与 escrow 文件（默认 `<key_file>.recovery.json`）。二者缺一不可解密；同一恢复密钥可多次重置口令（重置后 escrow 自动用同一恢复密钥更新）。**口令与恢复密钥（或 escrow 文件）同时丢失仍数学不可逆**，MindForge 没有万能后门。

## 3. 升级前先备份

```bash
export MINDFORGE_PASSWORD='你的加密库口令'

# 1) 生成含 DB 在线一致快照与 .key 的完整 ZIP 备份（可选 --keep 3 保留最近 3 份自动轮转）
MindForge --db-path ~/.MindForge/data/store/memory.db backup --keep 3

# 2) 停掉所有指向该库的 MCP / REST / daemon / 脚本写进程后升级
pip install -U mindforge-memory==6.9.28

# 3) 校验库与密钥状态
MindForge --db-path ~/.MindForge/data/store/memory.db doctor
MindForge --db-path ~/.MindForge/data/store/memory.db --json stats
```

- 若要开启可选口令托管，在升级解锁状态下执行 `MindForge key-recovery create --db-path ~/.MindForge/data/store/memory.db` 并妥善离线保存输出的 `MFREC1-...` 恢复密钥。
- 详细升级与 schema 迁移步骤见 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)；密钥/口令问题分别见 [RUNBOOK_RECOVERY_KEY.md](RUNBOOK_RECOVERY_KEY.md)（恢复密钥托管找回）与 [RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)（rekey/`.rekey-tmp`/`.bak` 恢复）。

## 4. 验证数据

- **测试规模**：全量收集 **2317** 项（pytest 2317 collected：**2300 passed / 17 skipped / 0 failed**，含 wheel 真构建对账 6/6 实跑；本机 Windows 实测）。
- **静态检查与类型门禁**：Ruff 0 豁免通过；mypy 1.14.1 覆盖 **10 个核心模块**、0 error（无 `disable_error_code`）。
- **本机全量实测覆盖率（Windows）**：总覆盖率 **79.01%**，`encryption.py` 行覆盖率 **93.33%**，`fusion.py` **100%**，`backup_retention.py` **97.14%**。
- **CI 覆盖率门禁（`.github/workflows/ci.yml` 强制）**：总覆盖率 `--cov-fail-under=75`（**≥75%**）；`encryption.py` 行覆盖率门禁 **≥85%**（`85.0`）；新增 `fusion.py` 与 `backup_retention.py` 行覆盖率门禁均 **≥85%**（Linux 无 `icacls` 分支略低，以 GitHub Actions CI 实测通过为准）。
- **Docker 验证口径**：Docker 真实构建与容器冒烟由 CI `docker` job 执行验证（本机无 docker daemon，以 GitHub Actions 该 job 通过结果为准）——冒烟覆盖非 root 运行（无挂载与 named volume 两种 `/data` 可写）、`MindForge-mcp --help`、Content-Length 帧 MCP stdio `initialize` / `tools/list`（90 工具）及 Healthcheck / User 元数据。
- **LoCoMo 判分**：本版未重跑外部 LLM judge；最新全量独立复跑判分仍为 **75.78%**（1,505/1,986，j3），v6.8.8 差分协议最优基线为 **75.83%**（1,506/1,986）。
