# 部署安全配置指南

本指南覆盖生产/多用户环境下的 MindForge 安全加固配置。**单用户本地使用可跳过**，但需理解默认认证与默认数据库路径口径。

相关文档：[SECURITY.md](../SECURITY.md)（含威胁模型与静态加密边界）· [REST_API.md](REST_API.md)（67 分发点与错误码）· [MCP_TOOLS.md](MCP_TOOLS.md)（90 工具、权限与禁用列表）· [RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)。

## 核心原则

- **Fail-Closed**：认证未配置时拒绝请求/拒绝启动，而非默认开放
- **最小权限**：仅绑定必要的网络接口；对外给不可信 Agent 发令牌时用 `MINDFORGE_READONLY=1` 或 `MINDFORGE_MCP_DISABLED_TOOLS`
- **纵深防御**：正文加密 + 认证 + 限流 + Host/Origin 校验 + 审计多层防护

## 环境变量速查

| 变量 | 作用 | 生产推荐 | 说明 |
|------|------|----------|------|
| `MINDFORGE_API_KEY` | REST API 认证密钥（`Authorization: Bearer <key>`） | **必须设置** | 非 localhost 绑定时强制要求；默认 `MINDFORGE_ALLOW_NOAUTH=0` 时未设置它本机请求也返回 401。普通读取通过鉴权门后 `_extract_actor()` 身份为 `anonymous`（仅可访问 PUBLIC 记忆） |
| `MINDFORGE_ADMIN_KEY` | 全局元数据报表管理员密钥 | 对外暴露管理报表时**必须设置** | 用于 `GET /api/meta/report` 与 `GET /api/meta/privacy`（`_meta_admin_allowed()`）：请求须带 `X-Admin-Key: <key>` 或 `Authorization: Bearer <admin-key>`；普通 `MINDFORGE_API_KEY` 不能替代。未设置时仅允许显式 `MINDFORGE_ALLOW_NOAUTH=1` 且无 API key/无第三方 actor 的本机上下文 |
| `MINDFORGE_MCP_SECRET` | MCP Server 共享密钥（亦可用 `--auth-secret`） | 多宿主/不可信宿主环境**必须设置** | 启用后 initialize 握手须在 `params._meta.authSecret` 携带该值，不符返回 `-32001` |
| `MINDFORGE_MCP_REQUIRE_AUTH` | 强制要求 MCP 认证 | 推荐 `1`（配合 Secret） | 置 `1` 但未配置任何 secret 时，MCP **拒绝启动并以退出码 2 退出** |
| `MINDFORGE_PASSWORD` | 加密库解锁口令 | 加密库的守护/MCP/REST 进程**必须设置** | CLI、MCP、`MindForge daemon`、REST 进程解锁加密库。v6.9.27 起 MCP 与 daemon 在加密库缺少密码时 **fail-closed 非零退出**，绝不按明文打开 |
| `MINDFORGE_ALLOW_NOAUTH` | 是否允许无认证访问 API | **`0`**（默认即 `0`） | 默认 `0` 即 fail-closed：即使绑定 `127.0.0.1`，无 `MINDFORGE_API_KEY` 也返回 `401`。仅单用户本机才可显式设为 `1` |
| `MINDFORGE_CORS_ORIGIN` | 允许的跨域 Origin / Host-Origin 同源校验白名单 | 反代或前端跨域时显式设置 | 浏览器 `Origin` 头必须与请求 `Host` 同源或等于该值，否则 403 |
| `MINDFORGE_TRUST_PROXY` | 是否信任 HTTPS 反向代理的 `X-Forwarded-Proto` | `0`（仅反代终止 TLS 时设 `1`） | 置 `1` 且请求带 `X-Forwarded-Proto: https` 时 API 下发 HSTS。**它不控制限流 IP 提取，MindForge 也不会按 `X-Forwarded-For` 分桶限流** |
| `MINDFORGE_READONLY` | 只读最小权限模式 | 给不可信 Agent 的实例设 `1` | REST 拒绝一切写（403）；MCP 仅放行 48 个只读白名单工具，其余返回工具错误（`isError: True`） |
| `MINDFORGE_MCP_DISABLED_TOOLS` | MCP 禁用工具名单（v6.9.27，逗号分隔工具名） | 按需裁剪危险工具 | 无论 `MINDFORGE_READONLY` 是否开启，命中名单的工具一律拦截并写审计日志 |
| `MINDFORGE_ENCRYPT_DERIVED` | 向量派生数据加密开关 | 按需开启 | **仅加密向量 embedding（v2 `MFv2` blob）**，不加密 KG 实体、审计明细、时间字段；开启后或库内存在 v2 blob 时 `rekey()` fail-closed |

> **限流统一口径**：REST 内置限流为硬编码的本地自保护（读 100 req/60s、写 30 req/60s、批量导入 10 req/60s），分桶键取自 socket 对端地址 `client_address[0]`，**不读取 `X-Forwarded-For`**。这意味着放在反向代理后时，所有请求在 MindForge 看来都来自反代 IP，既可能被集体误伤也可能被单个来源打满配额。**对外生产部署必须在反向代理层按真实客户端 IP 配置限流与连接数上限**（例如 Nginx `limit_req_zone $binary_remote_addr ...`），不要依赖 MindForge 内建限流作为对外限流承诺，也不要试图通过透传 XFF 让 MindForge 自动按客户端分桶。

## 生产部署 Checklist

- [ ] 设置 `MINDFORGE_API_KEY`（强随机，≥32 字节；代码对 <16 字符会告警，生产建议 ≥32 字节）
- [ ] 对外暴露 `/api/meta/report`、`/api/meta/privacy` 时设置 `MINDFORGE_ADMIN_KEY`（与普通 API key 分离）
- [ ] 使用 MCP 时设置 `MINDFORGE_MCP_SECRET`（≥32 字节），按需设置 `MINDFORGE_MCP_REQUIRE_AUTH=1`
- [ ] 确认 `MINDFORGE_ALLOW_NOAUTH=0`（默认值）
- [ ] API 服务绑定 `127.0.0.1`，通过反向代理（Nginx/Caddy）对外暴露 TLS；不要直接裸绑 `0.0.0.0` 到公网
- [ ] 反向代理配置按真实客户端 IP 的限流；如需让 API 判断客户端处于 HTTPS（下发 HSTS），反代透传 `X-Forwarded-Proto: https` 并设 `MINDFORGE_TRUST_PROXY=1`（**不要**为了限流透传 XFF——MindForge 限流不采信 XFF）
- [ ] 跨域前端访问显式设置 `MINDFORGE_CORS_ORIGIN` 为具体来源，不要填 `*` 或信任任意 Origin
- [ ] 加密库在 MCP / daemon / REST 中通过环境变量或 secret 挂载设置 `MINDFORGE_PASSWORD`（避免 `--password` 出现在进程列表；MCP 口令优先级为 `MINDFORGE_PASSWORD` > `--password`）
- [ ] 数据库文件和密钥文件属主仅为运行用户；Unix 权限 `0600`（代码对密钥文件强制 0600，Windows 为 `icacls` best-effort，需自行检查 ACL）
- [ ] 备份文件与含 `.key` 的归档存储到独立加密卷，并限制访问权限；注意库内 KG 实体、审计明细、时间字段即便开启派生加密也仍为明文，按同敏感级保护
- [ ] 启用 SQLite `audit_log` 表审计，定期运行 `audit-prune` 裁剪，并将审计表纳入备份
- [ ] Webhook 接收端部署验签：校验 `X-MindForge-Signature`（HMAC-SHA256，见下方「Webhook 接收端义务」）与负载 `timestamp`，拒绝重放
- [ ] Webhook 仅配置可信 HTTPS 地址：MindForge 出站投递已有 SSRF 拦截 + 解析钉住（防 DNS rebinding），但不应把不可信第三方域名配置为接收端；远程 OpenAI/自定义 HTTP embedding 若用 `http://` 会明文传输记忆正文与查询词，生产务必使用 `https://`
- [ ] 单库单写进程：不要让多个 REST/MCP/CLI 进程同时以写模式挂载同一 SQLite 文件（见 [ADR-002-layering-and-ports.md](ADR-002-layering-and-ports.md)）

## 密钥生成建议

```bash
# 32 字节 base64 随机密钥
python -c "import secrets; print(secrets.token_urlsafe(32))"

# 或 openssl
openssl rand -base64 32
```

## 密钥派生

新密钥文件与密文默认使用 scrypt（N=2^16, r=8, p=1）；PBKDF2-HMAC-SHA256（60,000 / 600,000 次迭代）仅用于历史密钥与历史密文兼容，不应用于新部署配置。

KDF 参数存放位置（准确区分）：`EncryptedBlob.to_dict()` 字典序列化包含 `kdf_params`；而 SQLite `memories` 表每行只持久化 `ciphertext`/`nonce`/`salt` 列，整库解锁用的 KDF 参数（`salt`/`kdf`/`iterations`/`kdf_params`/`verify_blob`）保存在 `.key` 密钥文件中（不保存明文密钥）。`rekey` 可把存量库迁移到当前默认 KDF（注意：存在 v2 加密向量或开启派生向量加密开关时 `rekey` 会 fail-closed）。

## Docker / 容器部署

原则：**非 root 运行、锁定镜像与包版本、不把密钥写进镜像层、数据卷与密钥分离挂载**。

```dockerfile
# 锁定基础镜像具体版本（生产建议进一步固定 digest）
FROM python:3.12-slim

# 安装固定版本的 mindforge-memory（升级时显式修改版本号并走迁移流程）
ARG MINDFORGE_VERSION=6.9.28
RUN pip install --no-cache-dir "mindforge-memory==${MINDFORGE_VERSION}" \
    && groupadd -r mindforge && useradd -r -g mindforge -d /var/lib/mindforge mindforge

ENV MINDFORGE_ALLOW_NOAUTH=0
ENV MINDFORGE_API_KEY_FILE=/run/secrets/mindforge_api_key
# 若你的入口脚本只读环境变量而非 *_FILE，请通过编排层 secrets 注入环境变量，切勿写死在 Dockerfile
WORKDIR /var/lib/mindforge
USER mindforge
EXPOSE 8080

# 数据卷挂到 /var/lib/mindforge；显式指定 DB 路径避免与默认路径混淆
CMD ["MindForge", "--db-path", "/var/lib/mindforge/data/memory.db", "serve", "--api", "--host", "127.0.0.1", "--port", "8080"]
```

⚠️ **注意事项**：
- **不要**将 `MINDFORGE_API_KEY`、`MINDFORGE_PASSWORD` 等真实密钥硬编码在 `Dockerfile` 的 `ENV` 中（镜像层历史 `docker history` 可见）。上面的 `ENV MINDFORGE_API_KEY=...` 写法（旧版示例）仅作反例，请用 `docker run --env-file`（权限 0600）、Kubernetes Secret 或 Docker secrets 在运行时注入，并确认 `MINDFORGE_PASSWORD` / `MINDFORGE_API_KEY` 已出现在进程环境变量里。
- 容器内服务若需被宿主机反代访问，绑定地址用反代所在可达地址（同主机用宿主机 loopback 映射或同 docker network 内指定 IP），但非回环绑定仍强制要求 `MINDFORGE_API_KEY`；同时注意 v6.9.27 的 Host 头白名单包含绑定主机名/IP 与 loopback，经域名反代访问时需确认反代传递的 `Host` 能通过校验或按部署文档设置。
- 建议加 `--read-only`（根文件系统只读，仅挂数据卷可写）、`--cap-drop=ALL`、`--no-new-privileges` 等容器运行时约束，并在编排层固定镜像 digest。
- **构建验证口径（v6.9.28）**：仓库根目录 Dockerfile（非上述教学精简示例）采用本地源码锁定安装 + 非 root `USER mindforge` + `VOLUME /data` + `HEALTHCHECK`。Docker 真实构建与容器冒烟由 CI `docker` job 执行验证（本机无 docker daemon，以 GitHub Actions 该 job 通过结果为准）：冒烟覆盖非 root 下无挂载与 named volume 两种 `/data` 可写、`MindForge-mcp --help`、Content-Length 帧 MCP stdio `initialize`/`tools/list`（90 工具）以及 Healthcheck/User 元数据检查。

## systemd 服务示例

推荐使用 `LoadCredential` 或权限为 `0600` 的 `EnvironmentFile`，避免把密码写进全局可读的 unit 文件：

```ini
[Unit]
Description=MindForge REST API
After=network.target

[Service]
Type=simple
User=mindforge
Group=mindforge
EnvironmentFile=/etc/mindforge/mindforge.env
LoadCredential=mf_password:/etc/mindforge/secrets/password
ExecStart=/opt/mindforge/venv/bin/MindForge --db-path /var/lib/mindforge/memory.db serve --api --host 127.0.0.1 --port 8080
WorkingDirectory=/var/lib/mindforge
ReadWritePaths=/var/lib/mindforge
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict

[Install]
WantedBy=multi-user.target
```

`/etc/mindforge/mindforge.env`（权限 `chown root:mindforge` + `chmod 0640`，或 `0600`）示例：

```bash
MINDFORGE_ALLOW_NOAUTH=0
MINDFORGE_API_KEY=<强随机 API key>
MINDFORGE_ADMIN_KEY=<独立管理员 key>
# 若用 systemd ExecStartPre/脚本把 LoadCredential 读入环境，或直接在此安全文件中写：
MINDFORGE_PASSWORD=<加密库口令>
```

## 验证部署

启动后检查日志与端点：

1. 无 `"Authentication disabled"` 类告警；`MINDFORGE_ALLOW_NOAUTH=0` 且无 API key 时服务直接拒绝启动（非回环绑定）或所有请求返回 401
2. 未带 `Authorization` 的请求返回 `401`：
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/api/memories   # 若服务以非默认端口启动请替换端口（serve 默认 8080）
   # 期望输出: 401
   ```
3. 伪造非绑定 Host 头应返回 `403`（Host 白名单校验）：
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" -H "Host: evil.example.com" http://127.0.0.1:8080/api/health
   ```
4. 未带有效 `X-Admin-Key` 访问 `/api/meta/report` 返回 `403`；带正确管理员头返回 `200`
5. 正确 Bearer Token 请求 `/api/health` 正常返回 `200`

## 安全边界说明

| 场景 | 认证要求 |
|------|----------|
| 本地 CLI 直接操作 | 无需 API key（本地用户已有文件访问权）；加密库需 `MINDFORGE_PASSWORD` 或交互输入密码 |
| REST API 绑定 `127.0.0.1`（默认） | **默认 401 fail-closed**：`MINDFORGE_ALLOW_NOAUTH` 默认 `0`，必须设置 `MINDFORGE_API_KEY` 并携带 Bearer Token，或显式设 `MINDFORGE_ALLOW_NOAUTH=1` 才放行无认证本机调用 |
| REST API 绑定 `0.0.0.0` 或其他非回环地址 | **强制**要求 `MINDFORGE_API_KEY`，否则拒绝启动（`MindForge dashboard` / `MindForge serve --api` 均执行该检查） |
| `MINDFORGE_ALLOW_NOAUTH=1` 无认证模式 | **仅限单用户本地主机**：对本机所有进程开放（所有通过认证门的调用方在无 API key 时身份为空或 `anonymous`，无第三方 actor 时可访问非 PUBLIC 数据，视 `_extract_actor` 分支而定——切勿在多用户主机依赖此模式）。不得用于共享主机、不得把端口桥接/转发到网络 |
| MCP stdio 传输 | 当前仅支持 stdio。默认信任模型是「能向该进程 stdio 写入的宿主进程可信」。**不得把 stdio 桥接到网络、套接字或转发给不可信进程**；任何需要验证调用方身份或防止同机误连的场景必须设置 `MINDFORGE_MCP_SECRET`，由 secret 保护 `initialize` 握手 |

### MCP stdio 信任模型

MCP Server（`MindForge-mcp`）通过标准输入/输出交换 JSON-RPC 报文，不监听 TCP 端口。其安全模型包含三条硬边界：

1. **stdin 写入方即受信本地进程**：任何能向 MCP 子进程 stdin 写入数据的进程/用户都等同于拿到了 MCP 客户端身份。把 stdio 用 `socat`、SSH 反向转发或自建 WebSocket 网关暴露到网络，等同于绕过一切网络认证边界，明确禁止。确需远程调用请使用 REST API（HTTPS + `MINDFORGE_API_KEY`）。
2. **可选握手密钥加固**：设置 `MINDFORGE_MCP_SECRET`（或 `--auth-secret`）后，`initialize` 请求的 `params._meta.authSecret` 必须匹配，否则返回 JSON-RPC 错误 `-32001`。设置 `MINDFORGE_MCP_REQUIRE_AUTH=1` 而忘记配 secret 时，进程会**拒绝启动（退出码 2）**，不会静默开放。注意：即便启用 secret，它只保护初始化握手，不改变「stdin 可写即可信」的本地边界。
3. **加密库解锁 fail-closed（v6.9.27）**：加密库在 MCP 中通过 `MINDFORGE_PASSWORD`（优先）或可选 `--password` 参数传入口令。加密库**未提供密码时进程 fail-closed 拒绝启动、退出码非 0**，绝不会把加密库当作明文库打开。另可用 `MINDFORGE_READONLY=1` 和 `MINDFORGE_MCP_DISABLED_TOOLS` 限制工具面（完整列表见 [MCP_TOOLS.md](MCP_TOOLS.md)）。

## Webhook 接收端义务

MindForge 仅负责**出站签名**（配置了 secret 时，投递头携带
`X-MindForge-Signature: sha256=<hex>`，对 `body` 做 HMAC-SHA256，负载含
`timestamp`）。入站验签由接收方负责：

1. 用共享 secret 重算 HMAC-SHA256 并与 `X-MindForge-Signature` 比较（常量时间比较）；
2. 校验负载 `timestamp` 与本地时钟的偏差在可接受窗口内（如 ±5 分钟），拒绝重放；
3. 未配置 secret 时 MindForge 不签名——此时接收端不应信任来源，仅应处理可信内网来源的事件。

## 故障排查

更多症状（密码错误、迁移失败、401/403/415、MCP 无输出）见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

**启动报 "非本地绑定（host=...）必须设置 MINDFORGE_API_KEY" / "非本地绑定时必须启用 API 认证"**
→ 设置强随机 `MINDFORGE_API_KEY`，或仅绑定 `127.0.0.1` / `localhost`。

**本机请求一直返回 401**
→ 这是 `MINDFORGE_ALLOW_NOAUTH=0`（默认）的预期行为。设置 `MINDFORGE_API_KEY` 并在请求头携带 `Authorization: Bearer <key>`；仅单用户本机调试才显式设 `MINDFORGE_ALLOW_NOAUTH=1`（注意：服务进程环境里的 `MINDFORGE_ALLOW_NOAUTH` 改了之后必须重启服务进程才生效）。

**启动报 "ALLOW_NOAUTH=0 but no API key configured"**
→ 设置 `MINDFORGE_API_KEY`；若确为本机单用户使用，确认后将 `MINDFORGE_ALLOW_NOAUTH` 设为 `1`。

**MCP 客户端报 "Authentication failed" (-32001)**
→ 检查客户端 `initialize` 的 `params._meta.authSecret` 是否与 MCP 进程的 `MINDFORGE_MCP_SECRET` / `--auth-secret` 一致。

**MCP / daemon 启动即退出（退出码非 0），日志提示需要密码**
→ 目标数据库是加密库，未提供口令。在进程环境中设置正确的 `MINDFORGE_PASSWORD`（MCP 也可传 `--password`，但环境变量优先级更高），不要绕过校验。
