# v6.9.27 更新日志草稿（已合并归档）

> **状态：已合并入根目录 [CHANGELOG.md](../../CHANGELOG.md) `v6.9.27`（2026-12-25），本文件移入 `docs/archive/` 存档备查。**

> **状态：草稿（未并入根目录 `CHANGELOG.md`）**。Wave 1 严格遵守纯文档纪律，未修改 `CHANGELOG.md`、未修改 `version.py`/`pyproject.toml`。Wave 2 版本收口时请由主理人合并正式小节（含日期与最终版本号），并校准所有测试总数。
>
> 下列条目综合了 v6.9.27 设计契约、Wave 1 期间已落地代码的实时核验，以及文档修复记录；若与 Wave 2 最终代码存在差异，**以最终代码与测试为准**。

## Security（安全加固）

- **REST 默认 fail-closed 与多层防护核验**：未设 `MINDFORGE_API_KEY` 时默认 `MINDFORGE_ALLOW_NOAUTH=0`，所有非豁免端点（含 `127.0.0.1`）一律 401；`anonymous` 明确为认证通过后的受限身份（只能看 PUBLIC 记忆）。
- **Host / Origin 校验**：非回环或绑定地址外的 `Host` 头返回 403；非本机同源且非 `MINDFORGE_CORS_ORIGIN` 的 `Origin` 返回 403（含 OPTIONS 预检）。
- **CSRF Content-Type 防护**：无有效 Bearer 时，非 `application/json` 的显式 Content-Type 返回 415（有效 Bearer 直接放行）。
- **管理员端点分层**：`MINDFORGE_ADMIN_KEY` 精确作用于 `GET /api/meta/report` 与 `GET /api/meta/privacy`（支持 `X-Admin-Key` 或 Bearer admin key）；`/api/stats`、`/api/gdpr/report`、`/api/gdpr/export`、`/api/gdpr/erase`、`/api/skill-pack/import`（`mode=replace`）由 `_global_admin_allowed` 限制为无 API key 的本机管理员上下文。
- **`/api/health` 最小指纹与探针语义**：免认证仅返回 `{status, healthy}`；`critical` 状态返回 HTTP 503 供负载均衡摘流。
- **限流口径固定**：按 TCP socket 对端 IP（不信任 `X-Forwarded-For`）执行读 100 / 写 30 / 批量导入 10 每 60s 限流；`MINDFORGE_TRUST_PROXY` 仅用于 HSTS 判定。
- **MCP 最小权限治理**：
  - `MINDFORGE_MCP_DISABLED_TOOLS`（逗号分隔工具名）在只读检查之前拦截，写 stderr 审计日志（不记参数明文），抛 JSON-RPC `-32601`；
  - `MINDFORGE_READONLY=1` 对非 48 个只读白名单工具返回工具层 `isError: true` 失败 envelope（不执行副作用）；
  - 对外 `TOOL_SCHEMAS` / `HANDLERS` 始终保持 90 个工具不变；MCP stdio 为 `Content-Length` 头帧（10 MB 上限），非换行 JSON。

## Added（新增能力）

- **加密库 MCP / daemon 口令解锁**：支持 `MINDFORGE_PASSWORD`（MCP 优先级高于 `--password`；MCP 另支持 `--password` 启动参数）与 daemon 口令注入；加密库无口令或口令错误 fail-closed 拒绝启动，**退出码 2**。
- **派生文本列默认加密（`MFENC1:`）**：加密库中 `memory_evolutions.from_preview / to_preview / reason` 与 `memory_notes.content` 默认以 `"MFENC1:" + JSON(EncryptedBlob.to_dict())` 密文存储；读路径按前缀透明解密、兼容历史明文行；空串与 NULL 不膨胀。该保护独立于 `MINDFORGE_ENCRYPT_DERIVED`（该开关仍只控制向量 v2 `MFv2` blob）。
- **在线 ZIP 备份与原子恢复**：
  - `MindForge.backup(output_path=None, include_key=True)`：在线一致性快照（含已提交 WAL）+ `integrity_check` → 原子写入 ZIP（成员 `memory.db`、`.key`（可选）、`config.json`、`manifest.json`）→ 0600 权限 best-effort。
  - `MindForge.restore_backup`（静态方法）：包结构/大小/DB 完整性/密钥结构预检 → 现库与现密钥冷备份到独立 `cold_backup_dir` → 原子替换 DB 与 `.key` → 失败自动回滚。CLI `MindForge backup-restore` 支持交互确认 `YES`。
- **rekey 跨进程保护与崩溃恢复**：`rekey` 单事务重加密正文、归档及 `MFENC1` 目标列并递增 `mindforge_meta.key_generation`；写操作/rekey 前校验代数（不一致抛 `SecurityError`）；`.key.rekey-tmp` 崩溃恢复四分支在打开/解锁与 rekey 时自动处理。
- **GDPR 备份防呆与 17 表报告**：`StorageEngine.gdpr_erase_all` 新增 `force=False`（默认备份或密钥副本失败即中止删除）与 `key_file` 参数；`gdpr_report` 新增 `table_counts`（17 表精确计数）与 `tables_tracked`（17），保留原 `data_categories` 5 键兼容旧消费方。
- **插件加载与安全契约（O7 / O22）**：
  - 插件改为初始化阶段自动加载一次（`MindForge` 构造或加密库 `init_with_password` 解锁后，受 `MINDFORGE_PLUGIN_AUTOLOAD` 环境变量与 `config.auto_load_plugins`（默认 True）控制）或显式 `m.load_plugins(force=True)`；检索热路径只读缓存词表，不再隐式 `exec_module`。
  - `install_plugin` 安装前显式拒绝源目录或内部任何符号链接（含目录 symlink）、拒绝非普通文件，限制包体积默认 **≤ 20 MB**（`max_bytes`）与文件数默认 **≤ 200**（`max_files`）。
- **静态分层端口（O10）**：新增 `mindforge/core/ports.py`（`StoragePort` / `IndexPort` / `PluginRegistryPort` / `EventBusPort` 静态 `typing.Protocol` 契约，不做运行时强校验）与 `ModuleRegistry`（门面内模块懒加载统一注册与实例缓存）；详见 [ADR-002-layering-and-ports.md](../ADR-002-layering-and-ports.md)。

## Fixed / Clarified（检索与行为修正、文档勘误）

- **加密库检索确定性与边界透明化**：
  - fuzzy 候选优先新记忆（`created_at DESC`），超出候选上限时在结果中明确给出截断提示（`fuzzy_candidate_truncated` 等字段）；
  - 向量暴力扫描排序确定化；
  - 明确加密库检索边界：FTS5 索引为空、第 5 路 temporal 窗口混排跳过（第 6 路 graph 尾部补位仍可用，但 KG 为空时无结果）、TF-IDF 降级模式 100k 条进程内存约 ~700 MB（约为 98 MB 库文件 ~7 倍）。
- **性能口径澄清**：100k 条 `p50 3.0 ms` 明确为常驻进程且索引已水合后的稳态测量值；README「All reproducible」收敛为「Reproducible scripts and protocols」。
- **LoCoMo 口径区分**：区分 v6.8.8 差分协议最优 **75.83%**（1,506/1,986，冻结 preds 仅重生成 128 道非对抗拒答）与最新同管道全量独立复跑 **75.78%**（1,505/1,986，j3）；`77.14%` 仅为 101 题拒答池回收率外推估算，不作全量判分；明确 51.5% 首次全量双判官已跑，LongMemEval 未跑；`benchmarks/results/` 自 v6.9.21 起只保留 `.gitkeep`，历史原始结果需从 git tag（如 `v6.9.14`）检出。
- **文档全面勘误（O4 / O9 / O20 / O21 / Y9–Y13 / Y10）**：
  - 修正 README 中英文、SECURITY、DEPLOYMENT_SECURITY 的认证 `anonymous` 误述、派生开关范围夸大与 GDPR 5/17 表口径；
  - 修正 `ClaudeCodeAdapter` 导入路径为 `from mindforge.adapters import ClaudeCodeAdapter`；dashboard / `integrate` 落地版本统一为 **v6.8.0**；
  - 标注 `auto_consolidate` / `consolidate_interval_hours` 为**未接线的遗留配置旋钮**（无后台巩固调度器），统一引导显式调用 `m.consolidate()`；
  - 修正 `API_NAMING_CONVENTION.md`（`search()` 返回 `RecallResult` 而非 `List[Dict]`）与 `PLUGIN_SDK.md`（Memrizon → MindForge）；
  - 归档 `F1_list_privacy_filtering.md` 历史草案并保留原路径横幅防死链；归档 `RELEASE.md` / `REPO_EXPOSURE.md` 历史快照数字；`LAUNCH.md` 移除「18 岁中专生」身份反差营销叙事并修正「逐题判分记录开放可复现」表述；`CONTRIBUTING.md` 改 `pip show mindforge-memory`；`SECURITY.md` 移除对特定 CVE 编号的硬绑定、改为依赖地板 + `pip-audit` 守护；`2027_ROADMAP.md` 修正不存在的 `modules/adapters`（38 个模块）表述；
  - 新增并链接运维与安全参考文档：`RUNBOOK_KEY_RECOVERY.md`、`BACKUP_AND_RESTORE.md`、`UPGRADE_AND_MIGRATION.md`、`TROUBLESHOOTING.md`、`REST_API.md`（67 分发点）、`MCP_TOOLS.md`（90 工具）、`ADR-002-layering-and-ports.md`。

## 留待 Wave 2 核实的代码/集成事项（文档已按现状如实标注）

1. `MindForge.gdpr_erase_all` 门面当前签名仍为 `(self, backup=True, actor='gdpr_erase')`，**尚未暴露并转发 Storage 层的 `force` 参数**；需确认 Wave 2 是否补齐门面转发及 Python 示例。
2. `MindForge.restore_backup` 已改为 ZIP 恢复静态方法后，CLI `cmd_db_restore`（`db-restore` 路径）仍以实例方式调用并传入 `create_backup_before`，存在 `TypeError` 风险；需确认 CLI 修复或调整文档推荐命令。
3. `MindForge.create_backup` 仍是产出不带 `.key` 的 `.db` 快照实例方法，与 `MindForge.backup`（ZIP 含 `.key`）并存，Wave 2 发布说明需明确区分。
4. `auto_consolidate` 字段的代码级 `deprecated` 注释/标记是否已补齐（文档已按未接线旋钮如实描述）。
5. 版本号 bump 至 `6.9.27` 后：README 徽章与架构图方框、CITATION.cff、官网版本/测试数、全量测试总数需统一过 `scripts/check_docs_consistency.py`。`server.py` docstring 的路由总数（67 = 41/24/1/1）当前已与守卫一致（其正文自标「摘选」，完整清单由本文档新增的 `REST_API.md` 承担）。
