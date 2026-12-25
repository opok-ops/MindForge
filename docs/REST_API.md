# MindForge REST API 参考（67 个分发点）

> 与 `mindforge/api/server.py` 当前路由分发逐一对应：**GET 41 · POST 24 · PUT 1 · DELETE 1 = 67 个 `/api` 分发点**（与 `scripts/check_docs_consistency.py` 的 AST 计数口径完全一致）。
> `server.py` 顶部 docstring 中内嵌的「路由表（摘选）」已自标「本表是摘选，不是权威清单」（其声明的分发点总数 67 与方法分布 41/24/1/1 已由 CI 守卫核对一致）；**完整精确的 67 条路由与参数清单以本文为准**。
>
> 路由匹配前服务端会执行 `path = urlparse(self.path).path.rstrip("/") or "/"`：**URL 末尾斜杠会被剥掉**。因此本文将单条记忆路径统一写作 `/api/memories/{id}`（代码中分发条件为 `path.startswith("/api/memories/")`）。

---

## 1. 启动与基础约定

### 1.1 启动 HTTP 服务

```bash
# 全局参数（--db-path / --key-file / --json）必须放在子命令名之前
MindForge --db-path ~/.MindForge/data/store/memory.db serve --api --host 127.0.0.1 --port 8080
```

- Python 启动函数：`mindforge.api.server.start_api_server(port=8080, host="127.0.0.1", ..., ssl_certfile=None, ssl_keyfile=None)`。
- 加密库需要口令解锁：daemon/serve 进程支持 `MINDFORGE_PASSWORD` 环境变量注入；加密库未提供有效口令时 fail-closed，拒绝以明文打开。
- 非回环绑定（非 `127.0.0.1` / `localhost` / `::1`）且未设置 `MINDFORGE_API_KEY`：**进程拒绝启动（退出码 1）**。
- 明文 HTTP 默认无 TLS；跨机器访问务必置于 TLS 反向代理之后或配置 `--ssl-cert` / `--ssl-key`。

### 1.2 请求格式与通用响应

- 除静态 HTML 壳端点外，响应均为 `application/json; charset=utf-8`。
- 带请求体的写接口默认使用 `Content-Type: application/json`。
- 安全响应头：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Cache-Control: no-store`；HTTPS（直连或 `MINDFORGE_TRUST_PROXY=1` 且 `X-Forwarded-Proto: https`）附带 HSTS。
- 请求体上限 `MAX_BODY_SIZE = 10 MB`（超限 **413**）。
- 并发处理线程数超限或线程创建失败返回 **503**。

---

## 2. 认证、身份、权限与错误码（务必先读）

### 2.1 认证门（`_check_auth`）

| 配置 | 行为 |
|---|---|
| 已设置 `MINDFORGE_API_KEY` | 除豁免路径（`GET /api/health`、`GET /`、`GET /dashboard`、`GET /dashboard/3d`）外，所有端点必须带精确请求头 `Authorization: Bearer <MINDFORGE_API_KEY>`（`hmac.compare_digest` 比较），否则 **401** `{"error": "Unauthorized"}` |
| 未设置 `MINDFORGE_API_KEY` | 默认 `MINDFORGE_ALLOW_NOAUTH=0`：**一律 401 fail-closed（包括 `127.0.0.1`）**。只有显式设置 `MINDFORGE_ALLOW_NOAUTH=1`（或 `true/yes/on`）才放行，并打一次性告警日志 |

> `anonymous` 不是绕过 401 的身份！它只在**已经通过认证门**之后由 `_extract_actor` 产生。

### 2.2 身份提取（`_extract_actor`）与隐私过滤

请求通过认证门后，服务端按以下严格顺序决定 actor 身份（用于 PRIVATE / CONFIDENTIAL / STRICT 隐私过滤）：

1. **受信客户端身份头**：仅当**同时满足**设置了 `MINDFORGE_API_KEY` 且 `MINDFORGE_TRUST_AGENT_HEADER` ∈ `1/true/yes/on` 时，取请求头 `X-Agent-Id` 或查询参数 `?agent=`（截断至 128 字符）。
2. **服务端固定 Agent**：否则若设置了非空 `MINDFORGE_AGENT_ID`，使用它。
3. **API Key 认证但无身份配置**：返回字符串 `"anonymous"`（在隐私过滤下只能看到 PUBLIC 记忆，看不到他人 PRIVATE/STRICT 内容）。
4. **无 API Key 的显式 noauth 模式**：返回空字符串 `""`（本机单属主上下文，可见全量）。无网关认证的裸 noauth 模式**绝不信任** `X-Agent-Id`。

### 2.3 管理员级守卫（两种不同机制，勿混淆）

| 守卫函数 | 守卫端点 | 精确判定规则 |
|---|---|---|
| `_meta_admin_allowed` | `GET /api/meta/report`、`GET /api/meta/privacy` | 设置了 `MINDFORGE_ADMIN_KEY` 时：必须携带 `X-Admin-Key: <key>` 或 `Authorization: Bearer <admin-key>`（普通 `MINDFORGE_API_KEY` 不够）。未设置时：仅显式 `MINDFORGE_ALLOW_NOAUTH=1` + 无 API key + 无第三方 actor 才放行 |
| `_global_admin_allowed` | `GET /api/stats`、`GET /api/gdpr/report`、`POST /api/gdpr/export`、`POST /api/gdpr/erase`、`POST /api/skill-pack/import`（仅 `mode="replace"`） | 代码判定为「无提取出的第三方 actor 且**未设置** `MINDFORGE_API_KEY`」。**只要配置了 `MINDFORGE_API_KEY`（或 `MINDFORGE_AGENT_ID` 非空）就返回 403**——当前只放行无 API key 的本机管理员上下文 |

### 2.4 Host / Origin 校验（`_check_host_and_origin`）

- `Host` 头非空时，其 hostname 必须属于 `{127.0.0.1, localhost, ::1, 0:0:0:0:0:0:0:1}` ∪ 服务端绑定 host/address；否则 **403**（`Invalid Host header`）。
- `Origin` 头非空时，必须与 Host 同源，或等于 `MINDFORGE_CORS_ORIGIN`；否则 **403**。`do_OPTIONS` 预检同样执行 Host/Origin 与限流检查。

### 2.5 写请求 CSRF Content-Type 检查（`_check_csrf_content_type`）

- 携带**有效 Bearer `MINDFORGE_API_KEY`**：直接放行。
- 无有效 Bearer（典型为显式 `MINDFORGE_ALLOW_NOAUTH=1` 模式）：若请求显式带了**非 `application/json`** 的 `Content-Type`（例如 `curl -d` 默认的 `application/x-www-form-urlencoded`），返回 **415**；不带 `Content-Type` 头兼容放行。
- **排查建议**：对 REST 写接口一律显式加 `-H "Content-Type: application/json"`，不要依赖 `curl -d` 默认值。

### 2.6 限流、只读模式与 HTTP 错误码总表

限流基于 **TCP socket 对端 IP**（`self.client_address[0]`，经 `_normalize_ip`），**不读取 `X-Forwarded-For`**：读 **100 次/60s/IP**，写 **30 次/60s/IP**，批量导入端点额外 **10 次/60s/IP**。经反向代理部署时所有外部请求在应用层共享反代 IP 配额——必须在反代层按真实客户端 IP 限流。

| HTTP 状态码 | 典型触发条件 |
|---|---|
| **200** | 成功（注意：`/api/health` 在 `critical` 时返回 503，其余健康/警告态返回 200） |
| **400 / 404** | 参数缺失或格式错误（400）；资源不存在或路由未命中（404） |
| **401** | 缺少或错误的 `Authorization: Bearer`；或未设 API key 且未开启 `MINDFORGE_ALLOW_NOAUTH` |
| **403** | Host/Origin 校验失败；`MINDFORGE_READONLY=1` 下调用任何 POST/PUT/DELETE（`_check_readonly` 拒绝一切写方法）；`_meta_admin_allowed` 或 `_global_admin_allowed` 未通过；禁止的库操作 |
| **413** | 请求体超过 10 MB |
| **415** | 无有效 Bearer 且 `Content-Type` 非 `application/json`（CSRF 防护） |
| **429** | 命中 socket IP 限流（读 100 / 写 30 / 批量导入 10 每 60s） |
| **503** | 并发线程饱和；存储暂不可用；`/api/health` 检测到 `critical` 状态（供 LB 摘流） |

### 2.7 参数与约定记号

- 下文表格中查询参数（Query）在 URL `?key=value` 传递；列表参数如 `categories` 可逗号分隔或重复传值（具体以分支处理为准）。
- 请求体（Body）均为 JSON 对象字段。
- `*` 标记的字段为必填或条件必填；`param`（在 `/api/skills/render` 中）为可重复的 `param=key:value` 查询参数。

---

## 3. GET 端点（41 个）

| 方法 | 路径 | 认证 / 特殊守卫 | Query 参数 | 说明 |
|---|---|---|---|---|
| GET | `/api/health` | **免认证** | 无 | 最小健康状态 `{status, healthy}`；`critical` → HTTP 503，存储异常 → 503。绝不泄露记忆数/库体积等指纹 |
| GET | `/api/dashboard` | Bearer（配置 API key 时） | `session`, `recent_limit`(1–50，默认10), `preview_chars`(1–1000，默认240) | 本地控制台聚合数据（按 `_extract_actor` 过滤隐私） |
| GET | `/api/dashboard3d` | Bearer | `session`, `node_limit`(1–5000，默认800), `link_limit`(1–5000，默认500), `event_limit`(1–200，默认40), `event_since`(时间戳), `preview_chars`(1–200，默认60) | 3D 星图 JSON 快照（注意与 HTML 页面 `/dashboard/3d` 区分） |
| GET | `/api/stats` | **`_global_admin_allowed`** | 无 | 库统计（返回含 `total` 等字段） |
| GET | `/api/meta/report` | **`_meta_admin_allowed`**（`MINDFORGE_ADMIN_KEY`） | 无 | 元隐私 / 元信息审计报告 |
| GET | `/api/meta/privacy` | **`_meta_admin_allowed`**（`MINDFORGE_ADMIN_KEY`） | 无 | 隐私元数据报告 |
| GET | `/api/meta/graph` | Bearer | `session`, `max_privacy` | 元关系图谱视图 |
| GET | `/api/audit` | Bearer | `limit`, `since`, `session` | 审计日志查询（注意：审计 `details` 在加密库中可能含明文摘要，按敏感数据对待） |
| GET | `/api/tags` | Bearer | `session` | 标签列表与计数 |
| GET | `/api/search` | Bearer | `q`（查询词）, `limit`, `min_relevance`, `categories`, `explain`, `session` | 检索接口；`explain=true` 返回逐路得分解释 |
| GET | `/api/memories` | Bearer | `category`, `limit`, `offset`, `session` | 列表（经 `_extract_actor` 隐私过滤；F1 已落地） |
| GET | `/api/memories/{id}` | Bearer | `session` | 读取单条记忆（代码按 `/api/memories/` 前缀解析 ID；不存在返回 404） |
| GET | `/api/export` | Bearer | `session` | 导出记忆 JSON（上限 5000 条；按 actor 过滤） |
| GET | `/api/gdpr/report` | **`_global_admin_allowed`** | 无 | GDPR 统计报告：`data_categories`（5 兼容键）+ `table_counts`（17 表精确行数）+ `tables_tracked=17` |
| GET | `/api/compressions` | Bearer | `session` | 已生成的压缩/摘要记录 |
| GET | `/api/valid-at` | Bearer | `ts`, `category`, `limit`, `session` | 双时态：指定时间戳有效的事实（缺省按当前时间） |
| GET | `/api/embedding/status` | Bearer | 无 | embedding 后端状态（本地/远程、维度等） |
| GET | `/api/skills/stats` | Bearer | 无 | 技能库统计 |
| GET | `/api/skills/match` | Bearer | `query`（必填，非 `q`）, `limit` | 按任务描述匹配技能 |
| GET | `/api/skills` | Bearer | `limit` | 列出已沉淀技能 |
| GET | `/api/skills/render` | Bearer | `name`, 可重复 `param=key:value` | 用给定参数渲染技能模板 |
| GET | `/api/experience/cases` | Bearer | `outcome`, `limit` | 经验案例列表 |
| GET | `/api/graph/stats` | Bearer | `session` | 知识图谱节点/边统计 |
| GET | `/api/graph/related` | Bearer | `entity`（实体名）, `depth`, `session` | 查询与实体关联的记忆/关系 |
| GET | `/api/graph/path` | Bearer | `from`（起点）, `to`（终点）, `session` | 两实体间最短路径 |
| GET | `/api/connectors` | Bearer | 无 | 已配置连接器列表（状态元数据） |
| GET | `/api/timeline` | Bearer | `days`, `category`, `session` | 时间线聚合视图 |
| GET | `/api/skill-pack/export` | Bearer | 无 | 导出技能包 JSON |
| GET | `/api/passport/export` | Bearer | 无 | 导出记忆护照（跨模型迁移包） |
| GET | `/api/passport/status` | Bearer | `session` | 护照签发/吊销状态 |
| GET | `/api/evolution/stats` | Bearer | `session` | 记忆演化统计 |
| GET | `/api/evolution/history` | Bearer | `memory_id`, `limit`, `session` | 指定记忆的演化历史（v6.9.27 起加密库预览/原因列以 `MFENC1:` 加密存储、读取透明解密） |
| GET | `/api/outcome/stats` | Bearer | `session` | 结果学习（outcome learning）统计 |
| GET | `/api/forget/stats` | Bearer | `session` | 遗忘机制统计 |
| GET | `/api/forget/explain` | Bearer | `memory_id`（指定待解释记忆）, `session` | 可解释遗忘评分拆解 |
| GET | `/api/follow-ups/due` | Bearer | `limit`, `session` | 到期需跟进的 follow-up |
| GET | `/api/follow-ups` | Bearer | `include_resolved`, `limit`, `session` | follow-up 列表 |
| GET | `/api/v6/status` | Bearer | 无 | v6 端口/能力就绪状态（端口注册表） |
| GET | `/api/preview/channels` | Bearer | `include_closed`, `session` | Preview Channel（实验预览通道）列表 |
| GET | `/api/preview/index` | Bearer | `session` | 预览通道聚合索引 |
| GET | `/api/preview/timeline` | Bearer | `memory_id`, `session` | 预览通道内记忆时间线 |

## 4. POST 端点（24 个）

> 所有 POST/PUT/DELETE 均受 `MINDFORGE_READONLY=1` 写保护（403）与写限流（30 次/60s/IP）约束；无有效 Bearer 时非 `application/json` Content-Type 会触发 415。

| 方法 | 路径 | 特殊守卫 | Body JSON 字段（`*` 必填） | 说明 |
|---|---|---|---|---|
| POST | `/api/memories` | Bearer | `content*`, `category`, `tags`, `importance`, `starred`, `valid_from`, `valid_to`, `source_agent` | 新增记忆（注意接口不接受客户端任意指定 STRICT 绕过检查，具体字段过滤以 handler 为准） |
| POST | `/api/gdpr/export` | **`_global_admin_allowed`** | 无 | 调 `gdpr_export_all()`，但 HTTP 响应**只返回摘要** `{count, exported_at}`，**不返回记忆明细**（防 HTTP 批量泄露） |
| POST | `/api/gdpr/erase` | **`_global_admin_allowed`** | `confirm*`（必须为布尔 `true`），`backup`（默认 true） | GDPR 全量擦除。`backup=true` 且备份失败时中止删除。HTTP 请求体只传 `confirm` 与 `backup`（不传 `force`）；Python 门面 `MindForge.gdpr_erase_all(backup=..., actor=..., force=...)` 已支持 `force=True` 容忍备份失败继续删除 |
| POST | `/api/compress` | Bearer | `categories`, `min_cluster_size`, `threshold`, `dry_run`, `session_id` | 运行相似记忆聚类压缩 |
| POST | `/api/agent/forget` | Bearer | `id`（或目标标识，以 handler 为准）, `reason`, `session_id` | 按 Agent 遗忘指令删除/降级指定记忆 |
| POST | `/api/conflicts/reconcile` | Bearer | `memory_ids`, `auto`, `session_id` | 冲突记忆对账（`auto` 控制是否自动合并） |
| POST | `/api/experience` | Bearer | `task`, `result`, `outcome`, `content`, `tags`, `source_memory_ids`, `duration_seconds`, `agent_id`, `session_id` | 记录一条带结果标签的经验案例 |
| POST | `/api/skills/distill` | Bearer | `min_cluster_size`, `session_id` | 从高价值经验中蒸馏新技能 |
| POST | `/api/graph/extract` | Bearer | `memory_id`, `session_id` | 从指定记忆抽取知识图谱三元组 |
| POST | `/api/import` | Bearer（批量限流 10/60s） | `memories*`（记忆对象数组）, `session_id` | 批量导入 JSON 记忆（逐条走隐私/字段校验） |
| POST | `/api/import-chat` | Bearer（批量限流 10/60s） | `data*`（ChatGPT/Claude 导出对象）, `dry_run`, `session_id` | 导入第三方聊天记录（先 `dry_run=true` 预览） |
| POST | `/api/skill-pack/import` | `mode="replace"` 时走 **`_global_admin_allowed`** | `pack*`, `mode`（如 `merge`/`replace`） | 导入技能包；覆盖式 `replace` 仅本机无 key 管理员上下文可用 |
| POST | `/api/passport/import` | Bearer | `passport*`, `mode`, `session_id` | 导入记忆护照 |
| POST | `/api/passport/revoke` | Bearer | `passport_id`, `session_id` | 吊销护照 |
| POST | `/api/evolve` | Bearer | `memory_id`, `content`, `reason`, `session_id` | 记录记忆内容演化（新旧版本与原因） |
| POST | `/api/learn-outcome` | Bearer | `memory_id`, `outcome`, `note`, `session_id` | 记录某条记忆在任务中的结果反馈 |
| POST | `/api/forget/run` | Bearer | `days`, `dry_run`, `session_id` | 执行遗忘/衰减扫描（`dry_run=true` 只预览） |
| POST | `/api/follow-ups` | Bearer | `memory_id`, `note`, `due_at`, `session_id` | 为记忆创建后续跟进项 |
| POST | `/api/follow-ups/resolve` | Bearer | `follow_up_id`, `session_id` | 标记跟进项已完成 |
| POST | `/api/follow-ups/nag` | Bearer | `max_nags`, `interval_hours`, `session_id` | 触发到期未跟进提醒扫描 |
| POST | `/api/preview/open` | Bearer | `config*`（预览通道配置对象）, `session_id` | 开启独立 Preview Channel（注意：它有独立 SQLite 库，不在主库 `gdpr_erase_all` 17 表擦除范围内） |
| POST | `/api/preview/close` | Bearer | `channel_id`, `purge`, `session_id` | 关闭预览通道；`purge=true` 并配合删除其独立库文件才能彻底清除预览数据 |
| POST | `/api/preview/snapshot` | Bearer | `channel_id`, `memory_id`, `session_id` | 将记忆纳入预览通道快照 |
| POST | `/api/preview/distill` | Bearer | `memory_ids`, `max_tokens`, `session_id` | 从预览通道记忆蒸馏结论 |

## 5. PUT 与 DELETE 端点（各 1 个）

| 方法 | 路径 | 认证 / 守卫 | Query / Body | 说明 |
|---|---|---|---|---|
| PUT | `/api/memories/{id}` | Bearer；readonly 模式 403 | Query: `session`；Body: `content`（更新文本需显式提供）、`category`, `tags`, `importance`, `starred`, `valid_from`, `valid_to` | 更新单条记忆（经隐私与属主检查） |
| DELETE | `/api/memories/{id}` | Bearer；readonly 模式 403 | Query: `session` | 删除单条记忆（软删除进回收站；不是 GDPR 物理擦除） |

---

## 6. 非 `/api` 路径与 OPTIONS（不计入 67 个分发点）

| 路径 | 方法 | 认证 | 说明 |
|---|---|---|---|
| `/` | GET | 免认证豁免（重定向或跳转壳） | 首页入口 |
| `/dashboard` | GET | **免认证豁免**（仅静态 HTML/CSS/JS 壳与版本号，无记忆数据） | 浏览器控制台壳；页面内的 `/api/dashboard`、`/api/search` 请求仍需认证 |
| `/dashboard/3d` | GET | **免认证豁免**（静态自包含 HTML 壳，带严格 CSP） | 3D 页面壳；数据请求 `/api/dashboard3d` 仍需认证 |

> **安全提醒**：`/dashboard` 与 `/dashboard/3d` 免认证只是静态页面壳免认证，数据 API 从不豁免。切勿在公开网络直接暴露未设 API key 的端口。

## 7. 完整请求示例（可直接照抄）

```bash
export MINDFORGE_API_KEY='请换成强随机值'
# 启动（另开终端）
MindForge --db-path ./data/memory.db serve --api --host 127.0.0.1 --port 8080

# 1) 健康探针（免认证，无敏感指纹）
curl -s http://127.0.0.1:8080/api/health

# 2) 写入记忆（显式 JSON Content-Type，避免 415）
curl -s -X POST http://127.0.0.1:8080/api/memories \
  -H "Authorization: Bearer $MINDFORGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"content":"客户 ACME 合同续签窗口在 2027-03-31","category":"business","tags":["contract","acme"]}'

# 3) 检索（explain=true 查看六路得分）
curl -s "http://127.0.0.1:8080/api/search?q=%E7%BB%AD%E7%BA%A6&limit=5&explain=true" \
  -H "Authorization: Bearer $MINDFORGE_API_KEY"

# 4) 读取 meta 报告（需要 MINDFORGE_ADMIN_KEY，而非普通 API key）
curl -s http://127.0.0.1:8080/api/meta/report \
  -H "X-Admin-Key: $MINDFORGE_ADMIN_KEY"
```

## 8. 相关文档

- 部署加固（反向代理、Docker、systemd、限流与 Host/Origin 细节）：[DEPLOYMENT_SECURITY.md](DEPLOYMENT_SECURITY.md)
- 威胁模型与静态加密边界：[SECURITY.md](../SECURITY.md)
- GDPR 17 表擦除、导出范围与外部残留边界：[GDPR.md](GDPR.md)
- MCP 90 工具与 stdio 安全模型：[MCP_TOOLS.md](MCP_TOOLS.md)
- 常见 401/403/415/429/退出码 2 排查：[TROUBLESHOOTING.md](TROUBLESHOOTING.md)
