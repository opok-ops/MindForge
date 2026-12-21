# 部署安全配置指南

本指南覆盖生产/多用户环境下的 MindForge 安全加固配置。**单用户本地使用可跳过**。

## 核心原则

- **Fail-Closed**：认证未配置时拒绝启动，而非默认开放
- **最小权限**：仅绑定必要的网络接口
- **纵深防御**：加密 + 认证 + 限流 + 审计多层防护

## 环境变量速查

| 变量 | 作用 | 生产推荐 | 说明 |
|------|------|----------|------|
| `MINDFORGE_API_KEY` | REST API 认证密钥 | **必须设置** | 非 localhost 绑定时强制要求 |
| `MINDFORGE_MCP_SECRET` | MCP Server 共享密钥 | **必须设置** | 启用后 initialize 握手须携带 `_meta.authSecret` |
| `MINDFORGE_ALLOW_NOAUTH` | 是否允许无认证启动 | `0` | 设为 `0` 强制 fail-closed，即使绑定 localhost 也须配密钥 |
| `MINDFORGE_TRUST_PROXY` | 是否信任 HTTPS 反向代理 | `0` | 置 `1` 且请求带 `X-Forwarded-Proto: https` 时，API 下发 `Strict-Transport-Security` 响应头 |

> 限流不由 MindForge 环境变量配置：对外部署请在反向代理层设置速率限制；Web UI 使用硬编码 60 req/min，REST 内部分层常量仅作本地自保护，不应视为对外限流承诺。

## 生产部署 Checklist

- [ ] 设置 `MINDFORGE_API_KEY`（强随机，≥32 字节）
- [ ] 设置 `MINDFORGE_MCP_SECRET`（强随机，≥32 字节）
- [ ] 设置 `MINDFORGE_ALLOW_NOAUTH=0`
- [ ] API 服务绑定 `127.0.0.1`，通过反向代理（Nginx/Caddy）对外暴露
- [ ] 反向代理启用 TLS（Let's Encrypt 或自建证书）
- [ ] 反向代理透传 `X-Forwarded-For`（限流用）与 `X-Forwarded-Proto: https`（HSTS 判定用），并设 `MINDFORGE_TRUST_PROXY=1` 让 API 下发 HSTS
- [ ] 数据库文件和密钥文件权限 `600`，属主仅运行用户
- [ ] 备份文件存储到独立加密卷
- [ ] 启用 SQLite `audit_log` 表审计，定期运行 `audit-prune` 裁剪，并将审计表纳入备份
- [ ] Webhook 接收端部署验签：校验 `X-MindForge-Signature`（HMAC-SHA256，见下方「Webhook 接收端义务」）与负载 `timestamp`，拒绝重放
- [ ] Webhook 仅配置可信地址：MindForge 出站投递已有 SSRF 拦截 + 解析钉住（防 DNS rebinding），但不应把不可信第三方域名配置为接收端

## 密钥生成建议

```bash
# 32 字节 base64 随机密钥
python -c "import secrets; print(secrets.token_urlsafe(32))"

# 或 openssl
openssl rand -base64 32
```

## 密钥派生

新密钥文件与密文默认使用 scrypt（N=2^16, r=8, p=1）；PBKDF2-HMAC-SHA256（60,000 / 600,000 次迭代）仅用于历史密钥与历史密文兼容，不应用于新部署配置。KDF 参数随密钥文件/密文头版本化保存，`rekey` 可把存量库迁移到当前默认值。

## Docker / 容器部署

```dockerfile
ENV MINDFORGE_ALLOW_NOAUTH=0
ENV MINDFORGE_API_KEY=your-api-key
ENV MINDFORGE_MCP_SECRET=your-mcp-secret
```

⚠️ **不要**将密钥硬编码在 Dockerfile 中，使用 secrets 管理或运行时注入。

## systemd 服务示例

```ini
[Service]
Environment="MINDFORGE_ALLOW_NOAUTH=0"
Environment="MINDFORGE_API_KEY=..."
Environment="MINDFORGE_MCP_SECRET=..."
User=mindforge
Group=mindforge
ReadWritePaths=/var/lib/mindforge
NoNewPrivileges=true
PrivateTmp=true
```

## 验证部署

启动后检查日志确认：

1. 无 "Authentication disabled" 警告
2. API 未带密钥请求返回 `401`
3. MCP 未带 authSecret 的 initialize 返回 `-32001`
4. `health_dashboard` 接口正常返回

```bash
# API 认证测试（应返回 401）
curl -s -o /dev/null -w "%{http_code}" http://localhost:8080/api/memories
```

## 安全边界说明

| 场景 | 认证要求 |
|------|----------|
| 本地 CLI 直接操作 | 无需（本地用户已有文件访问权） |
| REST API 绑定 127.0.0.1 | 默认允许，设 `ALLOW_NOAUTH=0` 则强制 |
| REST API 绑定 0.0.0.0 | **强制**要求 `MINDFORGE_API_KEY` |
| `MINDFORGE_ALLOW_NOAUTH=1` 无认证模式 | **仅限单用户本地主机**：对本机所有进程开放，不得用于共享主机、不得把端口桥接/转发到网络。跨网络或共享主机部署必须设置 `MINDFORGE_API_KEY` |
| MCP stdio 传输 | 当前仅支持 stdio：默认允许——信任模型是「能向 stdio 写入的宿主进程可信」。**不得把 stdio 桥接到网络、套接字或转发给不可信进程**；任何网络化/共享主机部署必须设置 `MINDFORGE_MCP_SECRET`，由 secret 保护 initialize 握手 |

## Webhook 接收端义务

MindForge 仅负责**出站签名**（配置了 secret 时，投递头携带
`X-MindForge-Signature: sha256=<hex>`，对 `body` 做 HMAC-SHA256，负载含
`timestamp`）。入站验签由接收方负责：

1. 用共享 secret 重算 HMAC-SHA256 并与 `X-MindForge-Signature` 比较（常量时间比较）；
2. 校验负载 `timestamp` 与本地时钟的偏差在可接受窗口内（如 ±5 分钟），拒绝重放；
3. 未配置 secret 时 MindForge 不签名——此时接收端不应信任来源，仅应处理可信内网来源的事件。

## 故障排查

**启动报 "非本地绑定时必须启用 API 认证"**
→ 设置 `MINDFORGE_API_KEY`，或仅绑定 `127.0.0.1`

**启动报 "ALLOW_NOAUTH=0 but no API key configured"**
→ 设置 `MINDFORGE_API_KEY`，或确认是否真的需要 `ALLOW_NOAUTH=0`

**MCP 客户端报 "Authentication failed" (-32001)**
→ 检查 `_meta.authSecret` 是否与 `MINDFORGE_MCP_SECRET` 一致
