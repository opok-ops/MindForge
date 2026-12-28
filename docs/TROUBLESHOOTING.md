# 故障排查手册（Troubleshooting）

按症状快速定位。**排障第一原则**：先确认你操作的究竟是哪个数据库文件、哪个密钥文件，以及进程环境变量实际生效的值。

快速自检三件套（注意全局参数 `--db-path` / `--key-file` / `--json` **放在子命令前**）：

```bash
pip show mindforge-memory
MindForge --db-path /path/to/memory.db --json doctor
MindForge --db-path /path/to/memory.db config
```

---

## 目录速查

1. [库是空的 / CLI、MCP、Python 看到的条数不一致](#1-库是空的--climcppython-看到的条数不一致)
2. [加密库解锁失败与密钥错误](#2-加密库解锁失败与密钥错误)
3. [REST API 返回 401 / 403 / 415 / 413 / 429 / 503](#3-rest-api-错误码对照与排查)
4. [MCP Server 启动失败、-32001、工具被拦截](#4-mcp-server-启动失败与工具拦截)
5. [检索召回不到 / 加密库检索路数少](#5-检索召回不到--加密库行为差异)
6. [性能慢、内存占用高、database is locked](#6-性能慢内存占用高与锁库)
7. [插件未生效或加载失败](#7-插件未生效或加载失败)
8. [导入导出与 GDPR 问题](#8-导入导出与-gdpr-问题)

---

## 1. 库是空的 / CLI、MCP、Python 看到的条数不一致

**最常见原因：默认数据库路径不同。**

| 入口 | 默认 DB 路径（未显式传参时） |
|---|---|
| CLI（`MindForge`） | `~/.MindForge/data/store/memory.db`（由 `mindforge/core/paths.py` 决定） |
| MCP（`MindForge-mcp`） | `~/.MindForge/data/store/memory.db` |
| Python SDK（`MemoryConfig.db_path`） | `./data/memory.db`（相对你启动 Python 时的**当前工作目录**） |

另外注意密钥文件解析 `resolve_key_file(db_path, key_file)`：默认取 `<db目录>/.key`；若该位置不存在且当前工作目录存在 `data/.key`，会回退用 `./data/.key`——不同工作目录下可能意外捡到另一个 `.key`。

**解决步骤**：

1. 显式指定同一个绝对路径：
   ```bash
   MindForge --db-path /abs/path/to/memory.db --json stats
   MindForge-mcp --db-path /abs/path/to/memory.db   # 由宿主 MCP 配置在 args 中传
   ```
   ```python
   m = MindForge(db_path="/abs/path/to/memory.db", key_file="/abs/path/to/.key", encrypted=True)
   ```
2. **全局 flag 位置错误**：`MindForge stats --db-path ...` 会报 `unrecognized arguments: --db-path`（退出码 2），因为 `--db-path`/`--key-file` 定义在顶层 parser。改成 `MindForge --db-path ... stats`。
3. 检查是否误在多个 cwd 下运行 Python 脚本导致写进了多个 `./data/memory.db`。

---

## 2. 加密库解锁失败与密钥错误

### 症状 A：Python 调 `search`/`add` 报 `SecurityError`（提示 deferred / init_with_password）

原因：`MindForge(db_path=..., encrypted=True)` 在构造函数里不会自动读 `MINDFORGE_PASSWORD` 环境变量；没有可用密钥时存储初始化被延迟（`_pending_encryption=True`），公开方法被守卫拦截并抛 `SecurityError`（防止裸 `NoneType` AttributeError，也**不会**悄悄退化成明文库）。

解决：

```python
import os
from mindforge import MindForge
m = MindForge(db_path="/abs/path/to/memory.db", key_file="/abs/path/to/.key", encrypted=True)
m.init_with_password(os.environ["MINDFORGE_PASSWORD"])  # init_with_password 可安全重入
```

CLI / REST / daemon / MCP 则由进程启动代码读取环境变量 `MINDFORGE_PASSWORD` 并调 `init_with_password`（MCP 也支持可选 `--password` 参数，但优先级 **环境变量 `MINDFORGE_PASSWORD` > `--password`**）。

### 症状 B：MCP 或 `MindForge daemon` 一启动就退出（退出码非 0）

v6.9.27 起这是**预期的 fail-closed 行为**：目标 DB 是加密库而进程未拿到密码时，拒绝启动，绝不把加密库当明文打开。

解决：在 MCP 宿主配置（`env` 字段）或 daemon 启动环境中设置 `MINDFORGE_PASSWORD` 后重启进程。检查你改的是**宿主实际传给子进程的环境变量**，而不只是你自己终端里 `export` 的变量（GUI 启动的桌面 Agent 客户端往往不继承你 shell 里的 `export`！）。

### 症状 C：提示密码错误 / `SecurityError` 解密失败

- 确认口令没有首尾多余空格、换行或错误的引号（在 shell 里 `export MINDFORGE_PASSWORD="..."` 后可用 `python -c "import os; print(len(os.environ['MINDFORGE_PASSWORD']))"` 核对长度，别打印口令本体）。
- 确认 `--key-file` 指向的是这个库的 `.key`（默认 `<db目录>/.key`，同名隐藏文件，不是 `memory.db.key`）。
- 确认库是否刚被**另一个进程 rekey 过**：如果你看到「密钥已被其他进程轮换（DB key_generation=...）」的 `SecurityError`，这是 O12 保护在阻止你用旧密钥写出混合代际密文——**重启进程并用新口令重新 `init_with_password`**，不要反复重试旧口令。
- 若存在 `.key.rekey-tmp` 残留或怀疑 rekey 中途断电，**不要删 tmp、不要覆盖 `.key`**，按 [RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md) 场景 B 处理。
- 口令彻底丢失：若**未开启**可选恢复密钥托管（默认纯口令派生不托管），密码学上无法恢复，只能从外部明文导出/备份重建；若**事先已用 `key-recovery create` 创建 escrow 且保管了 `MFREC1-` 恢复密钥**，按 [RUNBOOK_RECOVERY_KEY.md](RUNBOOK_RECOVERY_KEY.md) 执行 `MindForge key-recovery reset-password` 重置新口令（无需旧口令，重置后同一恢复密钥仍有效）。若口令与恢复密钥/escrow 同时丢失，仍不可逆。

### 症状 D：`rekey` 报派生数据相关 `SecurityError`

只要开启过 `MINDFORGE_ENCRYPT_DERIVED`（或库内还有 v2 `MFv2` 加密向量），`rekey` 会 fail-closed 拒绝执行，防止换钥后 v2 向量无法解密。按 [ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md) 先处理 v2 派生向量（关开关并重建为明文 v1 向量）后再 rekey。

### 症状 E：密钥文件权限报错或担心泄露

- Unix 下代码用 `os.open`/`fchmod` 强制写 `0600`；如果文件是手动拷贝过来的，权限可能变成 `0644`，请执行 `chmod 600 <db目录>/.key` 并确认属主是运行用户。
- Windows 下代码用 `icacls` best-effort 加固，失败只打 `logging.warning` 不阻断。请用 `icacls <key路径>` 检查 ACL，移除其他普通用户的读取权限。

---

## 3. REST API 错误码对照与排查

启动方式：`MindForge --db-path /path/to/memory.db serve --api --host 127.0.0.1 --port 8080`（`serve` 默认 `--host 127.0.0.1`、`--port 8080`；TLS 用 `--ssl-cert` 和 `--ssl-key`）。完整端点与参数见 [REST_API.md](REST_API.md)。

### `401 Unauthorized`

- **未配置 `MINDFORGE_API_KEY` 且未显式设 `MINDFORGE_ALLOW_NOAUTH=1`**：v6.9.27 及当前版本默认 `MINDFORGE_ALLOW_NOAUTH=0`，**绑定在 `127.0.0.1` 也一样 401**。这是设计，不是 bug。
- **Bearer 不匹配**：请求头必须是精确格式 `Authorization: Bearer <MINDFORGE_API_KEY>`（注意 `Bearer ` 后一个空格，Token 用常量时间比较）。
- 非回环地址绑定（如 `--host 0.0.0.0`）若没有设 `MINDFORGE_API_KEY` 会在**启动时直接报错拒绝启动**（退出码 1），而不是等请求再 401。

### `403 Forbidden`（多种来源，按错误消息区分）

| 错误消息特征 | 原因 | 处理 |
|---|---|---|
| `Invalid Host header` | v6.9.27 Host 白名单校验失败：Host 不是 loopback 名（`127.0.0.1`/`localhost`/`::1`）也不是服务绑定的地址 | 修正反代 `proxy_set_header Host` 为合法绑定主机/IP/loopback；不要用任意域名直连 IP |
| Origin 相关 403 | 请求带了 `Origin` 头，但与请求 `Host` 不同源且不等于 `MINDFORGE_CORS_ORIGIN` | 浏览器跨域部署时把前端 Origin 配到服务端 `MINDFORGE_CORS_ORIGIN` |
| 写请求被只读模式拒绝 | 进程设了 `MINDFORGE_READONLY=1` | 只读实例预期行为；如需写入请换写实例 |
| `Global report requires MINDFORGE_ADMIN_KEY...` / `Global privacy report requires...` | 访问 `GET /api/meta/report` 或 `/api/meta/privacy` 未过 `_meta_admin_allowed()` | 配置 `MINDFORGE_ADMIN_KEY` 并携带 `X-Admin-Key: <key>` 或 `Authorization: Bearer <admin-key>`（仅普通 `MINDFORGE_API_KEY` 不够）；或在无 API key 且 `MINDFORGE_ALLOW_NOAUTH=1` 的本机模式下访问 |
| `Global statistics require a trusted local administrator` / `Global GDPR ...` / `Global export/erase ...`（或 skill-pack `replace` 403） | 访问 `/api/stats`、`/api/gdpr/report`、`/api/gdpr/export`、`/api/gdpr/erase` 或 skill-pack replace 时未过 `_global_admin_allowed()` | 该守卫当前只放行「无 `MINDFORGE_API_KEY`、无第三方 actor（即无 `MINDFORGE_AGENT_ID`）的本机上下文」。**只要配了 `MINDFORGE_API_KEY` 就会返回 403**——请在无 API key 的 `MINDFORGE_ALLOW_NOAUTH=1` 本机实例上执行这类全局管理操作，或使用 CLI（CLI 不走 HTTP） |

### `415 Unsupported Media Type`

**典型翻车场景**：在 `MINDFORGE_ALLOW_NOAUTH=1` 无认证模式下用 `curl -d '{"content":"hi"}' http://127.0.0.1:8080/api/memories`——`curl -d` 默认发送 `Content-Type: application/x-www-form-urlencoded`，被 CSRF 简单请求防护拦截返回 415。

处理：显式加 `-H "Content-Type: application/json"`（未带 `Content-Type` 的 `http.client` 请求也放行），或者使用有效的 `Authorization: Bearer <MINDFORGE_API_KEY>`（有效 Bearer 请求不受此 415 限制）。

### `413 Request Entity Too Large`

请求体超过 10 MB（`MAX_BODY_SIZE = 10 * 1024 * 1024`）。分批导入（如 `/api/import` 拆成更小批次）。服务超限只回一次 413（v6.6.3 已修复双 HTTP 响应问题）。

### `429 Rate limit exceeded`

内置分级限流：读 100 req/60s/IP、写 30 req/60s/IP、批量导入 10 req/60s/IP，按 socket `client_address[0]` 分桶（**不看 XFF**）。

- 若请求都经过同一个 Nginx/反代，所有用户共享反代 IP 的配额容易集体触发 429 → 在反代层按真实客户端 IP 做分流/限流，并适当调大反代到后端的连接池复用或直接降低触发频率。
- 没有绕过环境变量；限流是硬编码常量，等待 60 秒窗口滑动后再试。

### `503 Service Unavailable` 与 5xx 兜底

- 服务对并发处理线程数有上限保护，超过并发上限或线程创建失败时直接返回 503 → 客户端退避重试，降低并发连接数。
- 未捕获异常统一返回通用 `{"error": "Internal server error"}`（500），堆栈只写 debug 日志。排障时在服务进程开 debug 日志查看真实异常。

### 认证通过了，但 PRIVATE / STRICT 记忆在 list/search 里查不到

这是隐私身份过滤在起作用，而不是数据丢了（`_extract_actor` 规则）：

1. 若请求携带受信任的客户端身份（仅当服务端同时设了 `MINDFORGE_API_KEY` 和 **`MINDFORGE_TRUST_AGENT_HEADER=1`**）：取 `X-Agent-Id` 请求头或 `?agent=` 查询参数（截断到 128 字符）。
2. 否则若服务端设了 `MINDFORGE_AGENT_ID`：所有请求使用该固定服务端身份。
3. 否则若配置了 `MINDFORGE_API_KEY`：身份回落为 **`anonymous`**，按 fail-closed 规则**只能访问 PUBLIC 记忆**（防止用同一个 API key 冒充任意 Agent 读 PRIVATE/STRICT）。
4. 只有在无 API key 且显式 `MINDFORGE_ALLOW_NOAUTH=1` 的本机模式下，空 actor（`""`）才走本地单属主不过滤语义。

**排查/处理**：单用户本地想读全部隐私级数据，优先用 CLI（本地文件权限模型）；远程 API 请设置服务端固定 `MINDFORGE_AGENT_ID`（单身份属主）或在可信网关后配置 `MINDFORGE_TRUST_AGENT_HEADER=1` 并由网关负责校验/透传真实 `X-Agent-Id`（切勿在裸暴露端口上直接信任客户端自报头）。

---

## 4. MCP Server 启动失败与工具拦截

MCP 启动命令：`MindForge-mcp --db-path /path/to/memory.db`（可另加 `--key-file`、`--auth-secret`、`--password`）。

| 症状 | 原因 | 解决 |
|---|---|---|
| `initialize` 返回 `-32001` | 配置了 `MINDFORGE_MCP_SECRET`（或 `--auth-secret`），客户端 `initialize` 的 `params._meta.authSecret` 缺失或不匹配 | 核对客户端 MCP 配置与服务器环境变量 secret 完全一致 |
| MCP 进程退出码 **2** | 设了 `MINDFORGE_MCP_REQUIRE_AUTH=1` 但未配置任何 secret（fail-closed 防误开放） | 配上 `MINDFORGE_MCP_SECRET` 后再启动，或去掉强制认证开关 |
| 进程退出码 **2**，stderr 提示需要 password 或 `failed to unlock` | 加密库未提供口令或口令/密钥文件错误（v6.9.27 fail-closed） | 配置正确的 `MINDFORGE_PASSWORD`（推荐）或 `--password`；检查 `--key-file` |
| 工具返回 `isError: True`（内容 JSON 里 `ok: false`，含 `Read-only mode`） | `MINDFORGE_READONLY=1` 下工具不在 48 个只读白名单内（工具层拦截，不执行副作用） | 检查服务端 `MINDFORGE_READONLY`；只读工具见 [MCP_TOOLS.md](MCP_TOOLS.md) 白名单 |
| 工具调用返回 JSON-RPC 错误 **`-32601`**（`Method not found / disabled`） | 工具名命中 `MINDFORGE_MCP_DISABLED_TOOLS` 禁用名单（策略禁用走协议层错误，不是 `isError` envelope） | 从服务端环境变量 `MINDFORGE_MCP_DISABLED_TOOLS` 中移除该工具名并重启 MCP |
| 工具返回 `-32602` 或参数错误提示 | 工具参数不符合 `inputSchema` 的 `required` 或类型约束 | 按 `MCP_TOOLS.md` 对应工具的参数表传参；用 `explain=True` 等参数名注意类型为布尔 |

> 完整信任模型见 [DEPLOYMENT_SECURITY.md#mcp-stdio-信任模型](DEPLOYMENT_SECURITY.md#mcp-stdio-信任模型)：**切勿把 MCP stdio 桥接到网络端口**。

---

## 5. 检索召回不到 / 加密库行为差异

1. **零依赖模式没有向量语义路**：只装 `pip install mindforge-memory`（不带 `[embedding]`）时只有 TF-IDF + FTS5 + fuzzy 三条核心词法路，换说法/跨语言同义词容易漏召（内置 110 组中文同义词只覆盖词表内词）。需要语义召回请安装 `pip install "mindforge-memory[embedding]"`。
2. **加密库检索边界（设计事实，不是 bug）**：
   - `memory_fts` 在加密库中为空 → FTS5 明文索引路不可用。
   - 第 5 路 **temporal 跳过**（`not self.storage.encrypted` 条件不满足）→ 时间窗口类补盲在加密库不生效；但 `valid_at` / `search_temporal` 等显式按双时态字段或元数据接口仍可查时间元数据。
   - 第 6 路 **graph 只做尾部补位**（四路结果不足 `max_results` 时才追加，不挤占前四路名额），KG 为空或未匹配到实体时返回空。
   - fuzzy 候选在加密库优先取新记忆（`created_at DESC`），触及候选预算上限时会返回截断提示；v6.9.28 起候选窗口确实截断时还会优先用 HMAC 盲索引（`memory_blind_index`）召回窗口外老记忆（可用 `MINDFORGE_BLIND_INDEX=0` 对比禁用前后结果排查）。向量扫描排序确定化，v6.9.28 起为流式分块 + O(top_k) 堆（无默认 10 万条硬顶）。
3. **融合分数与阈值（区分入口）**：单路 `MindForge.search` / `QueryEngine.search` 内部仍是逐路 max-score 融合，默认 `min_relevance=0.3` 可能过滤低分弱相关候选（有放宽兜底）。**`search_broad` / `search_enhanced` 自 v6.9.28 起默认标准 RRF（`rrf_k=60.0`）**：RRF 模式下 `relevance_score` 量纲约 `0.016–0.05`，若你的二次过滤或业务代码按 `>0.3` 旧相似度阈值筛结果会筛空——改用前 K/名次筛选或传 `fusion_strategy='legacy'`。用 **`search --explain`** 或 `retrieval_meta`（`fusion_strategy`/`fusion_details`）查看逐路得分与融合明细。
4. **已过期或被取代的事实搜不到**：v6.7.9 起 `_fact_current` 过滤让 `search` 只召回当前有效事实（`valid_to` 已过期或已被 supersede 的不进主搜索结果）。查历史时点请用 `valid_at(ts)` / `MindForge valid-at --ts <ts>` / MCP `memory_valid_at` / REST `GET /api/valid-at?ts=<ts>`。
5. **四/五/六路权重与加固层**：`auto_consolidate` 配置不生效不代表 bug——它是未接线旋钮（见第 6 节）。

---

## 6. 性能慢、内存占用高与锁库

| 现象 | 原因与事实 | 处理 |
|---|---|---|
| 第一条查询很慢，后续 p50 才几毫秒 | 100k 条规模下 TF-IDF 内存索引首次需从磁盘水合；README 的 3.0 ms 是**常驻进程索引已完成水合后**的稳态 p50 | 启动后做一次预热查询再对外提供服务指标；用常驻 daemon / MCP / 长生命周期 Python 实例而非每条命令冷启子进程 |
| 进程内存 RSS 接近 700 MB（10 万条） | TF-IDF 内存索引在 100k 条（千万字符）下约 ~700 MB（约为 98 MB SQLite 文件的 ~7 倍），索引 LRU 上限 `MINDFORGE_INDEX_MAX_DOCS=100000` | 这是单机内存索引的已知边界；容器内存限制要留足余量，>100k 条需另行评估 |
| `sqlite3.OperationalError: database is locked` | 多个进程同时以写模式打开同一个 SQLite 文件（如 REST + 独立 Python 脚本同时写） | 遵守**单库单写进程**部署契约：把写集中到 REST 或 MCP 一个写入口，其他客户端走只读实例或查询接口；不要多写进程共库 |
| `auto_consolidate` / `consolidate_interval_hours` 配了没反应 | 这两个历史 `MemoryConfig` 字段从未接线（MindForge 没有后台自动巩固守护调度器），并已在 **v7.0.0 物理移除**（7.0.0 直接传给 `MemoryConfig(...)` 会抛 `TypeError`，经 `MemoryConfig.from_dict` 读旧配置则忽略并打 warning 日志） | 显式调用 `m.consolidate()` 或 `MindForge consolidate` CLI / 对应 MCP 入口执行巩固；定时需求用外部 cron/systemd timer 触发 |

---

## 7. 插件未生效或加载失败

详见 [PLUGIN_SDK.md](PLUGIN_SDK.md)。

- **装完插件检索词没变化**：插件在 `MindForge` 初始化（或加密库 `init_with_password` 首次解锁完成）阶段加载一次并缓存词表；**检索热路径只读缓存词表，不再隐式执行插件代码**。安装或修改插件后，必须**重启正在运行的 MCP/REST/daemon/Python 宿主进程**（或在 Python 里显式重新加载插件接口）才会生效。
- **`MindForge plugin list` 里某插件标了错误原因**：
  - manifest 缺必填字段（`name`/`version`/`api_version`/`description`/`entry`）、`api_version != 1`、`entry != "plugin.py"`、`name` 不匹配 `^[a-z0-9][a-z0-9_-]{1,63}$` → 按 manifest 契约修正。
  - **symlink / 体积 / 条目超限**：v6.9.27 起 `install_plugin` 安装阶段**严格拒绝一切符号链接**（含源目录本身是 symlink、包内目录/文件 symlink）与非普通文件，默认限制包总体积 **≤ 20 MB**、文件数 **≤ 200**（超出抛 `ValueError` 拒绝安装）。移除软链接与无关大文件后重新 install，并用 `m.load_plugins(force=True)` 或重启宿主加载。自动加载开关为 `MINDFORGE_PLUGIN_AUTOLOAD`（优先于 `config.auto_load_plugins`，默认开）。
  - `plugin.py` 缺少 `def setup(ctx):` 或执行抛异常 → 单个插件失败被有界隔离记录进 `registry.errors`，不会拖垮主进程。
- 插件目录位置：内置 `mindforge/plugins/builtin/`，用户目录默认 `~/.mindforge/plugins/`（可用 `MINDFORGE_PLUGINS_DIR` 覆盖）。注意 Windows/Unix 家目录大小写是 `.mindforge`（与数据库目录 `.MindForge` 的大小写不同，别混淆）。

---

## 8. 导入导出与 GDPR 问题

- `import-json` 报格式错误：文件必须是 JSON 对象且包含数组类型的 `memories` 字段（非对象 JSON、缺 `memories`、损坏 JSON 会显式报错，不会静默导 0 条）。可用 `--force`（跳过部分确认）与 `--dedup-threshold` 控制导入行为。
- `import-chat` 重复导入产生重复数据：`import-chat` 导入语义是**追加不去重**；第一次先导 `--dry-run` 预览，用源 ZIP 哈希或导入批次管理避免重复执行。另注意 ZIP 成员有 200 MB 体积护栏与路径逃逸拒绝。
- 明文导出文件权限：CSV/Markdown/Obsidian/JSON 导出内容是**未加密明文**（历史版本已把 6 类导出路径收紧到 `0600` 权限）；分享前自行确认文件权限，导出文件不享受数据库静态加密保护。
- **`gdpr-erase` 报错「GDPR 擦除已中止：删除前备份失败」**：v6.9.27 起默认备份失败即中止删除（保护数据可恢复性）。先检查磁盘空间、备份目录权限或 `--db-path` 目录可写性；确需在无备份下删除，CLI 用 `MindForge --db-path ... gdpr-erase --force --no-backup`（显式跳过备份），Python 层可用 `m.gdpr_erase_all(backup=False)`（显式跳过备份）或 `m.gdpr_erase_all(force=True)`（门面已透传 `force`：先尝试备份，备份失败时告警继续）——详见 [GDPR.md](GDPR.md)。
- **用 API 调 `/api/gdpr/export` 没拿到全部导出数据**：该 HTTP 端点底层调用 `gdpr_export_all()` 后只返回 `{"count": ..., "exported_at": ...}` 摘要，且受 `_global_admin_allowed` 限制（见第 3 节表格）。要拿完整导出文件请用 CLI `MindForge gdpr-export-all ./out.json` 或 Python `m.gdpr_export_all()` 自行写盘并妥善保护。

---

## 仍未解决：向维护者提交问题

提交 GitHub Issue 前（**安全问题请按 [../SECURITY.md](../SECURITY.md) 发邮件私密披露，不要发公开 Issue**）：

1. 提供 `pip show mindforge-memory` 版本、Python 版本、OS、安装 extras（`[embedding]` 等）。
2. 隐去口令、API key、`.key` 内容后贴完整命令、退出码与错误栈。
3. 附上 `MindForge --db-path <路径> --json doctor` 和 `MindForge --db-path <路径> --json stats` 输出（不含明文记忆正文）。
4. 本地最小复现步骤（最好基于新建临时测试库复现，而非上传真实个人数据库）。
