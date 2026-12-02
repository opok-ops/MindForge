# Security Policy

## Reporting a Vulnerability

MindForge is a local-first encrypted memory system — security is core to the project.

If you discover a security vulnerability, please report it responsibly:

1. **Email**: 2638895480@qq.com
2. **Subject line**: `[SECURITY] MindForge — <brief description>`
3. **Include**: steps to reproduce, affected version, potential impact

## Response Timeline

| Stage | Target |
|-------|--------|
| Acknowledgment | 48 hours |
| Initial assessment | 7 days |
| Fix or mitigation | 30 days (severity-dependent) |

## Data Processing Boundary (合规边界)

MindForge is a **local-only** library. It does not:

- Send any memory content, queries, or telemetry to any remote server.
- Require an internet connection for normal operation.
- Bundle analytics, crash reporters, or phone-home mechanisms.

All data (SQLite database, keys, logs) stays on the user's machine under the user's control. The optional REST API binds to `127.0.0.1` by default; binding to a non-loopback interface requires `MINDFORGE_API_KEY` and is refused without it.

## Cryptography

- **Encryption**: AES-256-GCM (authenticated encryption, provides confidentiality + integrity).
- **Key derivation**: scrypt (N=2^16, r=8, p=1) is the default for new key files and ciphertexts; PBKDF2-HMAC-SHA256 (60,000 / 600,000 iterations) is retained only for historical keys and ciphertext compatibility. Versioned KDF params are stored in the ciphertext header.
- **Fail-closed**: if the `cryptography` library is unavailable, encryption initialization raises `SecurityError` rather than silently falling back to a weaker algorithm (HMAC-XOR fallback removed in v5.5.7).
- **Key file permissions**: written with mode `0600` (owner read/write only).
- **Webhook delivery**: `requests` is an optional extra (`pip install mindforge-memory[webhook]`). Without it, webhook delivery falls back to `urllib` and logs one explicit warning instead of degrading silently.

## 静态加密边界（Encryption-at-Rest Boundary）

v6.7.6 起本项目的准确表述是**正文静态加密（派生索引除外）**；此前覆盖
全部分数据的全链路加密承诺性说法已停止使用。

| 数据 | 存储位置 | 状态 | 说明 |
|---|---|---|---|
| 记忆正文 | `memories.content` / `memories.ciphertext` | **加密** | AES-256-GCM；scrypt N=2^16,r=8,p=1 为默认 KDF，PBKDF2 仅用于历史密钥/密文兼容 |
| 向量 | `memory_embeddings.embedding` | 默认**明文派生**；v6.7.6 起可选加密 | 默认 v1 blob = float32 小端序；加密库显式 opt-in 后新写入为 v2 blob（`MFv2` + nonce + salt + AES-GCM 密文，float32 先 base64），读路径按魔数自判别 |
| 知识图谱实体与描述 | `knowledge_graph.entity` / `.description` | **明文派生** | 由正文抽取，不随正文加密 |
| 审计明细 | `audit_log.details` | **明文派生** | 含操作上下文，备份/同步时按同敏感级处理 |
| 全文索引 | `memory_fts`（contentless FTS5） | 加密库中**为空** | 加密正文无法建明文索引；检索走其他路径 |
| 时间有效性 | `memories.valid_from/valid_to` | **明文元数据** | bi-temporal 查询字段；加密库下相关检索跳过 |

**功能代价**：加密库下 FTS5 为空、temporal 检索跳过；向量检索需额外安装
embedding 依赖（实际启用 3~4 路而非全部 6 路）。

**处理要求**：上述派生数据虽不随正文加密，仍属于派生个人数据（GDPR 视角），
必须在备份、同步、共享与泄露处置中按**与正文同等敏感级别**处理。派生加密
开关 `MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived` 默认关闭，仅对加密库
生效；存在加密派生数据时 `rekey()` 会 fail-closed，详见
`docs/ADR-001-derived-data-encryption.md`。

## API Security Baseline

- Authentication via `Authorization: Bearer <token>` using `hmac.compare_digest` (constant-time comparison).
- Rate limiting: 100 req/60s read, 30 req/60s write, 10 req/60s bulk import, per client IP.
- Security response headers on all JSON responses: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` (sensitive memory content is never cached by browsers or proxies).
- `Strict-Transport-Security: max-age=31536000` is sent automatically **only when the server's own TLS is enabled** (`ssl_certfile`); not sent on plain-HTTP local deployments. For HTTPS reverse-proxy deployments, configure HSTS at the proxy layer.
- Header audit conclusions (v5.7.2): `Content-Security-Policy` not set — API-only service, low impact, optional; `X-XSS-Protection` not set — deprecated by modern browsers.
- CORS restricted to explicitly configured origin (same-origin by default).
- All unhandled exceptions return a generic `{"error": "Internal server error"}`; tracebacks go to debug logs only, never to the HTTP response.
- TLS optional (TLS 1.2+ minimum) when cert/key files are provided.

### Least-privilege / read-only deployments (v6.7.11)

- Set `MINDFORGE_READONLY=1` to run a **read-only instance**: the REST API rejects all `POST`/`PUT`/`DELETE` with `403` (GET search/stats remain), and the MCP server only executes whitelisted read-only tools (fail-closed: anything not on the whitelist returns a tool error without side effects).
- Use this to issue **least-privilege tokens** to untrusted or third-party agents: point them at a read-only instance so they can recall/query but never add, update, or delete. Destructive tools such as `memory_delete` (dsh plugin) / `gdpr_erase` are intentional capabilities, not defects — scope them away for callers that don't need them.
- Default is `MINDFORGE_READONLY=0` (full access for authenticated callers); existing deployments are unchanged.
- The dsh plugin pins exact dependency versions and ships a committed `package-lock.json` (lockfileVersion 3) so `npm ci` reproduces the audited tree.

## Supply Chain

- Runtime dependency pinned: `cryptography>=50.0.2,<52` (above the line affected by CVE-2026-69249).
- CI runs `bandit -lll` (HIGH severity only) and `pip-audit --strict` on every push to master.
- Dependabot opens weekly update PRs; human review required before merge.

## Scope

- Encryption implementation (AES-256-GCM, scrypt default / PBKDF2 historical compatibility)
- API authentication and rate limiting
- MCP tool parameter validation
- Local storage and database access

## Out of Scope

- Third-party dependencies (report upstream)
- Social engineering attacks
- Attacks requiring physical access to the user's machine or root/Administrator privileges

## Disclosure

We follow coordinated disclosure. Please do not publish details publicly until a fix is released.
