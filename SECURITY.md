# Security Policy

## Reporting a Vulnerability

MindForge is a local-first encrypted memory system — security is core to the project.

If you discover a security vulnerability, please report it responsibly (do **not** open a public issue, as public issues expose vulnerability details before a fix exists):

1. **Primary — GitHub Private Vulnerability Reporting**: https://github.com/opok-ops/MindForge/security/advisories/new (private reporting is enabled on this repository; details stay private to maintainers inside a GitHub Security Advisory).
2. **Backup — Email**: 2638895480@qq.com with subject line `[SECURITY] MindForge — <brief description>` (if you cannot access GitHub).
3. **Include**: steps to reproduce, affected version, potential impact, and any suggested mitigation. Please avoid sending plaintext secrets or real user data in reports.

## Supported Versions

Only the **latest released version** receives security fixes and dependency security updates — currently the `7.0.x` line (latest on PyPI: **`7.0.1`**). The `6.x` line (ending at `6.9.36`, last published on PyPI `6.9.31`) is **closed to further patches** and no longer receives backports; please upgrade to the latest release after following the upgrade runbook (`docs/UPGRADE_AND_MIGRATION.md`).

### PyPI available version sequence (avoid pinning non-existent PyPI versions)

A Git tag on GitHub is **not** a guarantee that the version was published to PyPI. As verified against the PyPI JSON API on 2026-12-29 (`pip index versions mindforge-memory`):

- In the `6.9` series, `6.9.0`–`6.9.23`, `6.9.25`, `6.9.26`, and `6.9.28`–`6.9.31` **were published to PyPI**. The last `6.x` release on PyPI is **`6.9.31`**.
- Versions **absent from PyPI**:
  - `6.9.24` — intentionally skipped version number.
  - `6.9.27` — tag exists, but no PyPI upload. Its security fixes **are included** in PyPI `6.9.28`–`6.9.31`; if you pinned `==6.9.27`, switch to `6.9.31` or newer rather than leaving the pin unresolvable.
  - `6.9.32`–`6.9.34` — never tagged or released.
  - `6.9.35` / `6.9.36` — tags exist, but CI failed before PyPI publish, so they never reached PyPI.
- `7.0.0` was **not** released as a separate tag or PyPI artifact; its changes ship in **`7.0.1`** (published 2026-12-29). Pin exact versions only from `pip index versions mindforge-memory`.

## Response Timeline

| Stage | Target |
|-------|--------|
| Acknowledgment | 48 hours |
| Initial assessment | 7 days |
| Fix or mitigation | 30 days (severity-dependent) |

## Data Processing Boundary (合规与出站边界)

MindForge is **local-first by default**: in its default configuration it initiates **no outbound network connections** for memory storage or retrieval, sends no telemetry, and requires no internet connection (in zero-dependency mode, no third-party ML packages are even imported). All data (SQLite database, key file, local backups) stays on the user's machine under the user's control.

**Opt-in outbound surfaces (only active when you explicitly configure or invoke them):**

| Outbound surface | Trigger | What leaves the machine | Risk / guard |
|---|---|---|---|
| URL connector | `MindForge import-url <url>` / `url` connector (`register_connector`) | Outbound HTTP request to the specified URL | Has an SSRF guard (blocks private/link-local/metadata ranges and checks DNS resolution), but still fetches external URLs you give it |
| Webhook delivery | Subscribing a webhook URL on EventBus / webhook notifier | Event payload (memory change metadata / content summary depending on publisher) sent via `requests` (optional `[webhook]` extra) or `urllib` fallback | Configured with a secret → `X-MindForge-Signature: sha256=<hex>` HMAC-SHA256 header. Use HTTPS receivers you trust |
| Remote OpenAI / custom HTTP embedding | Selecting an OpenAI-compatible or custom HTTP embedding backend | **Memory text and query text** in the embedding request body | **If the endpoint is `http://` (plain HTTP), memory/query plaintext crosses the network unencrypted.** Prefer `https://` and trusted endpoints |
| First-time model download | First vector search with `sentence-transformers` (`[embedding]` extra), or `mindforge-bench` `--embedding fastembed` | Download request to the model registry (e.g. Hugging Face); no memory content uploaded by the download itself | Model files are cached locally; subsequent runs work offline |
| Benchmark LLM answerer & judge | Running `MindForge-bench` / `benchmarks/locomo_ctxwin_eval.py` with `--answerer llm` / `--judge llm` and an API key | **Retrieved memory fragments / context passages, question text, and candidate answers** sent to the configured LLM API endpoint | Explicitly opt-in evaluation path; never use real private memories in cloud LLM benchmarks without reviewing data-sharing terms |

The optional REST API binds to `127.0.0.1` by default and **defaults to fail-closed authentication**: `MINDFORGE_ALLOW_NOAUTH` defaults to `0`, so requests without a configured `MINDFORGE_API_KEY` (or explicit `MINDFORGE_ALLOW_NOAUTH=1`) get `401`. Binding to a non-loopback interface requires `MINDFORGE_API_KEY`.

## Cryptography

- **Encryption**: AES-256-GCM (authenticated encryption, provides confidentiality + integrity; 12-byte random nonce, salt bound as AAD).
- **Key derivation**: scrypt (N=2^16, r=8, p=1; 64 MiB memory cost) is the default for new key files and ciphertexts; PBKDF2-HMAC-SHA256 (60,000 / 600,000 iterations) is retained only for historical keys and ciphertext compatibility. `KDFParams.from_dict` enforces minimum cost floors (scrypt N ≥ 4096, PBKDF2 ≥ 60,000) against tampered parameters.
- **Where KDF parameters actually live (precise distinction):**
  - `EncryptedBlob.to_dict()` **dictionary serialization** includes `kdf` / `kdf_params` metadata alongside ciphertext/nonce/salt.
  - The **SQLite `memories` table** persists only `ciphertext`, `nonce`, and `salt` columns (plus metadata columns such as timestamps/privacy/category) — it does **not** store `kdf_params` per row.
  - The **key file (`<db>.key` or configured key path)** stores `salt`, `kdf`, `iterations`, `kdf_params`, and `verify_blob` (a key-confirmation ciphertext), **never the derived encryption key or password**. Key derivation parameters for unlocking a database are therefore read from the `.key` file (and/or key-confirmation blob), and historical ciphertexts rely on stored per-key parameters.
- **Fail-closed**: if the `cryptography` library is unavailable, encryption initialization raises `SecurityError` rather than silently falling back to a weaker algorithm (HMAC-XOR fallback removed in v5.5.7).
- **Key file permissions (platform-dependent)**: on **Unix/POSIX** systems, key files are created and chmod'd with mode **`0600`** (owner read/write only) enforced in code. On **Windows**, permission hardening uses **`icacls` on a best-effort basis** — if `icacls` fails, MindForge logs a warning and continues rather than aborting; protect key files with appropriate Windows ACLs and keep them in a private user profile directory.
- **Webhook delivery**: `requests` is an optional extra (`pip install mindforge-memory[webhook]`). Without it, webhook delivery falls back to `urllib` and logs one explicit warning instead of degrading silently.

## 静态加密边界（Encryption-at-Rest Boundary）

本项目的准确表述是**正文静态加密（派生索引默认除外）**；不使用「端到端加密」「全量数据密文化」等超出实现的说法。

| 数据 | 存储位置 | 默认状态 | 说明 |
|---|---|---|---|
| 记忆正文 | `memories.content` / `memories.ciphertext` | **加密**（`encrypted=True` 时） | AES-256-GCM；scrypt N=2^16,r=8,p=1 为默认 KDF，PBKDF2 仅用于历史密钥/密文兼容 |
| 向量 | `memory_embeddings.embedding` | 默认**明文派生**（v1 float32 blob）；开启 `MINDFORGE_ENCRYPT_DERIVED` 后新写入为**加密 v2 blob** | **`MINDFORGE_ENCRYPT_DERIVED` 只加密向量，不加密其他派生字段**。v2 blob = `MFv2` 魔数 + nonce + salt + AES-GCM(base64(float32))；读路径按魔数自判别 v1/v2。开启该开关或库中存在 v2 blob 时 `rekey()` fail-closed |
| 演变历史预览与理由 | `memory_evolutions.from_preview` / `to_preview` / `reason` | v6.9.27 起加密库中**默认加密** | 密文带 `"MFENC1:"` 前缀；读取时透明解密；兼容历史明文行。**该保护独立于 `MINDFORGE_ENCRYPT_DERIVED` 开关**（该开关仍只控制向量） |
| 记忆笔记正文 | `memory_notes.content` | v6.9.27 起加密库中**默认加密** | 同上：带 `"MFENC1:"` 前缀、透明解密、兼容历史明文行，不依赖 `MINDFORGE_ENCRYPT_DERIVED` |
| 知识图谱实体与描述 | `knowledge_graph.entity` / `.description` | **明文派生** | 由正文抽取，**不随 `MINDFORGE_ENCRYPT_DERIVED` 加密** |
| 知识图谱关系两端实体名 | `graph_relations.from_entity` / `graph_relations.to_entity`（另有 `relation_type`） | **明文派生** | 关系边两端实体名称与关系类型明文保存，**不随 `MINDFORGE_ENCRYPT_DERIVED` 加密** |
| 记忆标签 | `memories.tags`（JSON 数组） | **明文元数据/派生** | 标签常含主题关键词，明文存储且用于检索过滤，**不随 `MINDFORGE_ENCRYPT_DERIVED` 加密** |
| 审计明细 | `audit_log.details` | **明文派生** | 含操作上下文，**不随 `MINDFORGE_ENCRYPT_DERIVED` 加密**；备份/同步时按同敏感级处理 |
| 全文索引 | `memory_fts`（contentless FTS5） | 加密库中**为空** | 加密正文无法建明文 FTS5 索引；检索走其他路径 |
| 时间有效性元数据 | `memories.valid_from/valid_to`（以及 `created_at` 等时间列） | **明文元数据** | bi-temporal 查询字段与时间列不加密；**加密库下 temporal（第 5 路）检索直接跳过** |

**加密库功能代价与边界事实**：
- 加密库中 FTS5 表为空、第 5 路 temporal 检索跳过；若未安装 `[embedding]` 向量扩展，实际启用的检索路为 3 路（TF-IDF + fuzzy + 部分场景 graph），安装向量扩展后为 3~4 路而非完整 6 路。
- 加密库 fuzzy 候选在 SQL 预算内**优先取新记忆（`created_at DESC`）**并透传截断提示；v6.9.28 起新增 DEK 域分离派生 HMAC 子密钥的 **keyed-hash 盲索引 `memory_blind_index`**（明文词项不落盘，事务内同步维护）：当候选窗口确实截断时优先按盲索引命中票数召回**窗口外老记忆**（`MINDFORGE_BLIND_INDEX=0` 可禁用；0 命中回退原窗口路径）。`rekey` 同事务清空盲索引并按新 `key_generation` 流式重建；GDPR 擦除会额外表清理该索引（不计入 17 表 `table_counts` 口径）。盲索引哈希仍属派生元数据，应按敏感派生数据对待（泄露面细节见下条）。向量暴力扫描排序确定化，且改为**流式分块 + 有界 O(top_k) 最小堆**，取消默认 10 万条扫描硬顶（可用 `max_scan` 显式限量）。单路 `search` 内部仍是 max-score 融合；多视角入口 `search_broad`/`search_enhanced` 默认标准 RRF（`rrf_k=60.0`）。
- **盲索引泄露面精确说明（`memory_blind_index`）**：`token_hash` 为 HMAC-SHA256 截断前 **16 字节**（32 hex 字符），HMAC 子密钥由当前 DEK 经域分离（`HMAC-SHA256(DEK, "mindforge-blind-index-v1")`）派生。攻击者**只有数据库文件而没有 DEK** 时无法直接反推出明文词项；但哈希是确定性的——**相同 token 的哈希相等性、词项文档频率与跨记忆共现分布会暴露**，存在频率分析或对有限候选关键词做关联比对的残余风险，因此库文件（含盲索引表）必须按敏感派生数据整体保护。`rekey` 更换 DEK 会派生新 HMAC 子密钥并清空重建旧代际索引（前向隔离）。**碰撞不会导致越权泄露**：16 字节截断仅用于候选命中预筛，盲索引召回的候选行仍会进入正文内存解密（`_plaintext_for_index`）与真实相似度比对，理论碰撞最多多带入一个候选行并被后续正文比对过滤。
- 10 万条规模 TF-IDF 内存索引水合后进程内存约 **~700 MB**（约为 98 MB 库文件的 ~7 倍），无横向扩展能力。

**处理要求**：上述派生数据与明文元数据仍属于派生个人数据（GDPR 视角），必须在备份、同步、共享与泄露处置中按**与正文同等敏感级别**处理。向量派生加密开关 `MINDFORGE_ENCRYPT_DERIVED` / `encrypt_derived` 默认关闭，仅对加密库生效；存在加密派生向量时 `rekey()` 会 fail-closed，详见 [docs/ADR-001-derived-data-encryption.md](docs/ADR-001-derived-data-encryption.md)。备份、迁移与换钥操作手册见 [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md) 与 [docs/RUNBOOK_KEY_RECOVERY.md](docs/RUNBOOK_KEY_RECOVERY.md)。

## Encrypted Store Unlock in Non-Interactive Processes (MCP / daemon / REST)

- Set `MINDFORGE_PASSWORD` in the process environment to unlock an encrypted store without an interactive TTY. This is required for non-interactive CLI invocations, REST API (`MindForge serve --api`), and the `dsh-mindforge` bridge.
- **MCP server (`MindForge-mcp`)** (v6.9.27): supports `MINDFORGE_PASSWORD` and an optional `--password` CLI flag. **Priority: environment `MINDFORGE_PASSWORD` > `--password` flag.** Prefer the environment variable (or a process supervisor's secret store), since CLI arguments are visible in `ps` on multi-user hosts.
- **Daemon (`MindForge daemon`)** (v6.9.27): reads `MINDFORGE_PASSWORD` from its environment to unlock an encrypted store at startup.
- **Fail-closed on missing password** (v6.9.27): when the target database is encrypted and no password (or key file) is available, MCP and daemon **refuse to start with a non-zero exit code** rather than opening the database in plaintext or silently misreading it.
- **Password loss & optional key escrow (v6.9.28)**: By default (pure password-derived DEK, escrow not created), MindForge does **not** hold a master key or backdoor — if you forget the password with no unlocked session or external backup, content is mathematically unrecoverable. **Optional opt-in escrow** (`create_key_escrow` / `key-recovery create` CLI) creates a `.recovery.json` escrow encrypted with a separate `MFREC1-...` recovery key, allowing password reset via `key-recovery reset-password` (same recovery key reusable because escrow is re-sealed to it after reset). Even with escrow, **losing both the password and the recovery key (or the escrow file) remains mathematically unrecoverable**; keep the recovery key offline and separate from the escrow file. Runbooks: [docs/RUNBOOK_RECOVERY_KEY.md](docs/RUNBOOK_RECOVERY_KEY.md) (escrow recovery) and [docs/RUNBOOK_KEY_RECOVERY.md](docs/RUNBOOK_KEY_RECOVERY.md) (rekey/.bak recovery).

### Key Recovery CLI Credential & `.bak` Handling（v6.9.29 补充）

- **命令行参数暴露（`ps` / shell history）**：`MindForge key-recovery ... --password '...'` 或 `--recovery-key '...'` 会把明文口令/恢复密钥暴露在多用户主机的进程列表（`ps`）与 shell history 文件中；CLI 会打印 stderr 警告，仅限临时受控测试使用。
- **环境变量暴露与行内前缀陷阱**：`MINDFORGE_PASSWORD` / `MINDFORGE_RECOVERY_KEY` / `MINDFORGE_NEW_PASSWORD` 在设置期间可被同机高权限（或同用户特定场景下的进程枚举）读取。**自 6.9.29 起 CLI 读取后会立即从进程 `os.environ` 清除这些变量以减少子进程继承**，但这**无法清除父 shell 的环境、外部启动器记录或 shell 历史**；尤其 **`VAR=值 cmd` 行内环境变量前缀同样会被 bash/zsh 原样记入 history**。优先使用 TTY `getpass` 隐藏交互输入，或 `read -s VAR` 后 `export VAR` 分步执行并在完成后 `unset VAR`。`key-recovery` 非 TTY 下的 `--yes` **只是防误触确认，不是身份或权限校验**。
- **`.bak` 密钥备份处理纪律**：`rekey` 与 `key-recovery reset-password` 会在密钥文件旁生成旧密钥文件备份（`<key_file>.bak`，POSIX 下权限收紧为 `0600`，Windows 为 best-effort ACL 收紧），用于回滚与救援。**旧 `.bak`（配合旧口令）仍能解开重置前生成的历史数据库备份**；确认新口令与恢复流程验证正常、不再需要回滚到重置前快照后，应安全删除或离线妥善保管 `.bak`，不要长期堆积在默认数据目录中。

## API Security Baseline

- Authentication via `Authorization: Bearer <token>` against `MINDFORGE_API_KEY` using `hmac.compare_digest` (constant-time comparison).
- **Fail-closed default**: `MINDFORGE_ALLOW_NOAUTH` defaults to `0` — with no `MINDFORGE_API_KEY` configured, requests are rejected with `401` even on `127.0.0.1` unless you explicitly opt into `MINDFORGE_ALLOW_NOAUTH=1`. Binding a non-loopback host refuses to start without `MINDFORGE_API_KEY`.
- **`anonymous` identity semantics**: `anonymous` is a *post-authentication-gate* identity assigned by `_extract_actor()` when an API key is configured (or in trusted local contexts); it is **not** an unauthenticated caller bypassing 401. Callers carrying `anonymous` identity can only read PUBLIC memories.
- **Host / Origin validation (v6.9.27)**: the server checks the `Host` header against loopback names (`127.0.0.1`, `localhost`, `::1`) and the server's bound host/address — unexpected Host headers are rejected with `403` to mitigate DNS rebinding. If an `Origin` header is present, it must match the request's Host or `MINDFORGE_CORS_ORIGIN`, otherwise `403`.
- **CSRF simple-request guard on writes (v6.9.27)**: write requests without a valid Bearer API key (`MINDFORGE_ALLOW_NOAUTH=1` local mode) that carry an explicit non-`application/json` `Content-Type` (e.g. `text/plain`, form encoding) are rejected with **415 Unsupported Media Type**. Requests without a `Content-Type` header remain allowed for `http.client` compatibility. With a valid Bearer API key, normal JSON Content-Type handling applies.
- **Admin / global-report endpoints**:
  - `GET /api/meta/report` and `GET /api/meta/privacy` check `_meta_admin_allowed()`: when `MINDFORGE_ADMIN_KEY` is set, callers must present `X-Admin-Key: <key>` or `Authorization: Bearer <admin-key>` (constant-time compared; the regular `MINDFORGE_API_KEY` alone is not sufficient). When `MINDFORGE_ADMIN_KEY` is not set, access is allowed only in explicit `MINDFORGE_ALLOW_NOAUTH=1` local mode with no API key and no third-party actor.
  - `GET /api/stats`, `GET /api/gdpr/report`, `POST /api/gdpr/export`, `POST /api/gdpr/erase`, and `/api/skill-pack/import` with `mode == "replace"` use `_global_admin_allowed()`, which currently permits only a **local administrator context with no API key configured and empty actor** (requests authenticated under `MINDFORGE_API_KEY` receive `403`). Plan operations on those endpoints accordingly (see [docs/REST_API.md](docs/REST_API.md)).
- Rate limiting: 100 req/60s read, 30 req/60s write, 10 req/60s bulk import, **per socket client IP** (`client_address[0]`). The server does **not** use `X-Forwarded-For` to build rate-limit buckets — when deployed behind a reverse proxy, all clients appear from the proxy's IP, so **enforce real per-client rate limits at the reverse proxy** (and/or firewall), not via XFF trust. `MINDFORGE_TRUST_PROXY` only affects the HSTS header decision.
- Request body limit: 10 MB (`MAX_BODY_SIZE`), oversized bodies rejected with `413`.
- Least privilege: `MINDFORGE_READONLY=1` rejects all write requests with `403` (and restricts MCP tools to the read-only whitelist / disabled list).
- Security response headers on all JSON responses: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`. The `/dashboard` and `/dashboard/3d` HTML shells are served without memory data and carry a strict `Content-Security-Policy` (`default-src 'none'` on the dashboard shell); data endpoints sit behind `_check_auth`.
- `Strict-Transport-Security: max-age=31536000` is sent automatically **only when the server's own TLS is enabled** (`--ssl-certfile`/`--ssl-keyfile` via `start_api_server`, or `MindForge serve --api --ssl-cert ... --ssl-key ...`); for HTTPS reverse-proxy deployments with `MINDFORGE_TRUST_PROXY=1` and `X-Forwarded-Proto: https`, configure HSTS at the proxy as well.
- CORS restricted to explicitly configured origin (`MINDFORGE_CORS_ORIGIN`), same-origin by default.
- All unhandled exceptions return a generic `{"error": "Internal server error"}`; tracebacks go to debug logs only, never to the HTTP response.
- TLS optional (TLS 1.2+ minimum) when cert/key files are provided.

Deployment hardening checklists (including **MCP stdio trust model**) are maintained in [docs/DEPLOYMENT_SECURITY.md](docs/DEPLOYMENT_SECURITY.md).

### MCP stdio trust model & least-privilege modes

- MCP uses **stdio** transport: the trust boundary is the host process connected to stdin/stdout. **Anyone who can write to the MCP process's stdin is trusted as a local client** — never bridge MCP stdio to a TCP socket, WebSocket, or public pipe. Deployment details: [docs/DEPLOYMENT_SECURITY.md](docs/DEPLOYMENT_SECURITY.md#mcp-stdio-信任模型).
- If you set `MINDFORGE_MCP_SECRET` (or `--auth-secret`) / `MINDFORGE_MCP_REQUIRE_AUTH=1`, clients must pass a matching `authSecret` in the `initialize` params `_meta.authSecret` (mismatch/missing → `-32001`). If auth is required but no secret is configured, the server refuses to start (exit code 2).
- `MINDFORGE_READONLY=1` runs a **read-only instance**: REST rejects all `POST`/`PUT`/`DELETE` with `403` (GET search/stats remain subject to auth/actor rules), and MCP only executes whitelisted read-only tools (48 tools; non-whitelisted tools return `isError: True` without executing). `MINDFORGE_MCP_DISABLED_TOOLS` (comma-separated tool names, v6.9.27) further blocks specific MCP tools regardless of read-only mode. See [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md).
- Default is `MINDFORGE_READONLY=0`; scope least-privilege instances to untrusted or third-party agents.

## 威胁模型（Threat Model）

### 1. 保护的资产（Assets）

- 记忆正文（`memories` 正文、版本历史、笔记正文、演变预览）的机密性与完整性。
- 加密口令与派生密钥（AES-256 密钥永不落盘明文，仅存在于解锁后的进程内存）。
- 密钥文件 `.key`（含 salt / `kdf_params` / `verify_blob`）——虽不含明文密钥，但它是**离线口令暴破**的直接输入，必须保密与限制权限。
- **恢复托管材料（v6.9.28 起可选）**：escrow 托管文件（默认 `<key_file>.recovery.json`）与恢复密钥（`MFREC1-...`）——前者是恢复密钥加密保护的 DEK 副本，后者是解开它的凭据，二者组合构成 `.key` 口令通道之外的**第二条解库/重置口令通道**。
- 访问凭据：`MINDFORGE_API_KEY`、`MINDFORGE_ADMIN_KEY`、`MINDFORGE_MCP_SECRET`、Webhook 签名 secret、外部 LLM/Embedding API key。
- 备份与导出物（ZIP 备份、数据库在线快照、JSON/CSV/Markdown 明文导出、GDPR 导出文件）及审计日志的完整性。

### 2. 信任边界（Trust Boundaries）

1. **本机 OS 用户边界**：同一操作系统用户（以及 root/Administrator）可以读取进程内存、环境变量和文件。MindForge 的加密与权限防护针对**磁盘文件与跨网络访问**，无法防御已取得同机用户/root 权限的攻击者。
2. **进程 ↔ 磁盘文件**：落盘静态加密只保护标为「加密」的列；元数据（时间戳、category、privacy 标记、`memories.tags` 标签 JSON）、KG 实体与关系实体名（`graph_relations`）、审计明细仍为明文。
3. **HTTP 客户端 ↔ REST 服务**：经 `_check_auth`、Host/Origin 校验、CSRF Content-Type 检查、请求体 10 MB 上限与分级限流。默认 `127.0.0.1` + `MINDFORGE_ALLOW_NOAUTH=0`。
4. **MCP 宿主进程 ↔ stdio MCP Server**：stdin 写入方默认可信；`MINDFORGE_MCP_SECRET` 仅加固 `initialize` 握手，不改变「能写 stdio 即可信」的模型。严禁把 stdio 桥接到网络。
5. **MindForge ↔ 外部服务（仅 opt-in）**：URL 连接器、Webhook、远程 Embedding、benchmark LLM answerer/judge、首次模型下载。一旦启用，相应正文/上下文会离开本机信任域。
6. **宿主 ↔ 插件**：插件是**无沙箱的可信 Python 代码**。`setup(ctx)` 在宿主进程内执行，拥有宿主 Python 进程的全部权限；安装第三方插件等同于运行其代码。

### 3. 攻击者模型（Attacker Model）

**在防护范围内（Mitigated）**：
- **离线窃贼**：偷走硬盘、拷贝了 `memory.db` 或备份 ZIP，但没有强口令。scrypt（N=2^16）提高离线口令暴破成本，AES-GCM 提供篡改检测。
- **本机低权限进程 / 恶意网页**：试图在未授权情况下调用 `127.0.0.1` 的 REST API，或通过浏览器跨站表单 / DNS rebinding 发起请求。缓解：默认 401 fail-closed、Bearer 校验、Host/Origin 校验、无 Bearer 写请求 415 限制。
- **远程未认证网络调用方**：服务被绑定到非回环地址或暴露到反代后，未持 `MINDFORGE_API_KEY` 的调用方。缓解：强制 API key、分级限流（socket IP）、安全响应头、TLS 选项。
- **不可信或出错的 MCP 客户端 / 第三方 Agent**：发送异常工具参数，或尝试执行写入/删除。缓解：schema 参数校验、`MINDFORGE_READONLY` 只读白名单 fail-closed、`MINDFORGE_MCP_DISABLED_TOOLS` 禁用指定工具、`MINDFORGE_MCP_SECRET` 握手认证。
- **损坏或恶意篡改的迁移/导入输入**：非法 JSON、路径逃逸 ZIP 成员、降级 KDF 参数。缓解：导入结构校验、ZIP 200 MB 与路径校验、KDF 参数下限拒绝。

**明确不在防护范围内（Out of scope / Residual risk）**：
- 已取得宿主同 OS 用户或 root/Administrator 权限的攻击者（可读取进程内存中已解密的密钥与正文）；物理接触未锁定终端。
- 弱口令字典攻击：scrypt 只提高成本、不消除低熵口令风险；口令必须由用户保证强度（建议 ≥16 字符高熵口令）。
- 未加密的明文元数据泄露（时间戳、KG 实体名与 `graph_relations` 关系实体名、`memories.tags` 标签、审计 details、类目、隐私级别）与派生 v2 加密开启前的历史明文向量。
- **Escrow 材料组合泄露（若开启可选托管）**：攻击者若**同时获得 escrow 文件与对应恢复密钥（`MFREC1-...`）**，即可在**不知道旧口令**的情况下解出 DEK 并重置数据库口令——两者必须离线分地存放。普通 `rekey` 更换 DEK 后旧 escrow 不会自动重写而会失效，需重新执行 `key-recovery create --force`。
- **恢复密钥 stdout/日志泄露**：`key-recovery create` 生成的随机恢复密钥只在终端 stdout 显示一次、不落盘明文；若终端开启会话录制/回滚缓冲被他人读取或命令在 CI 输出采集中运行，恢复密钥可能被日志记录。请在干净交互终端运行并立即离线转存。
- **托管文件脱离备份副本**：escrow 文件默认独立存放、**不随备份 ZIP 自动打包**；换机或恢复旧库备份后若未人工同步最新 escrow 文件，托管找回可能失效（详见 [docs/RUNBOOK_RECOVERY_KEY.md](docs/RUNBOOK_RECOVERY_KEY.md)）。
- 未使用 TLS 的远程/HTTP embedding 或 HTTP 反代链路被中间人嗅探。
- 用户主动安装并加载的恶意插件（无沙箱）。
- 误用配置：`MINDFORGE_ALLOW_NOAUTH=1` 开放给不可信本机其他用户；把 stdio MCP 桥接到网络；把含 `.key` 的备份公开分享。
- 社会工程学攻击与第三方依赖自身漏洞（第三方漏洞请同时报告上游，参见 Supply Chain）。

## Supply Chain

- Runtime dependency floor: `cryptography>=50.0.2,<52` (declared in `pyproject.toml`). We maintain a conservative supported version floor rather than tying security to a single CVE identifier; whether a specific advisory affects MindForge depends on the resolved installed version and usage surface.
- CI runs `bandit -lll` (HIGH severity only) and `pip-audit --strict` on every push to master to catch known vulnerable dependency versions; dependency advisories should be checked with `pip-audit` against your actual lock/install environment before deployment.
- Dependabot opens weekly update PRs; human review required before merge. For reproducible deployments, pin resolved versions with a lockfile/hashes in your own environment.

## Related Documentation

- Deployment & reverse proxy / Docker / MCP hardening: [docs/DEPLOYMENT_SECURITY.md](docs/DEPLOYMENT_SECURITY.md)
- REST API endpoints & error codes: [docs/REST_API.md](docs/REST_API.md) · MCP tools & permissions: [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md)
- Key recovery & rekey runbook: [docs/RUNBOOK_KEY_RECOVERY.md](docs/RUNBOOK_KEY_RECOVERY.md)
- Backup & restore: [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md) · Upgrade & migration: [docs/UPGRADE_AND_MIGRATION.md](docs/UPGRADE_AND_MIGRATION.md) · Troubleshooting: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)
- Derived-data encryption decision: [docs/ADR-001-derived-data-encryption.md](docs/ADR-001-derived-data-encryption.md) · GDPR operations: [docs/GDPR.md](docs/GDPR.md)

## Scope

- Encryption implementation (AES-256-GCM, scrypt default / PBKDF2 historical compatibility)
- API authentication, Host/Origin validation, CSRF Content-Type checks, and rate limiting
- MCP tool parameter validation and read-only / disabled-tool enforcement
- Local storage and database access

## Out of Scope

- Third-party dependencies themselves (report upstream; still report MindForge's dependency floor issues to us)
- Social engineering attacks
- Attacks requiring physical access to an unlocked user's machine or root/Administrator privileges (see Threat Model for residual metadata exposure)

## Disclosure

We follow coordinated disclosure (协调披露):

- **Embargo window**: we coordinate a default **90-day** embargo period with the reporter (adjustable by mutual agreement according to severity and remediation complexity; actively exploited critical issues may be handled on an expedited timeline). Please do not publish vulnerability details or proof-of-concept exploits publicly before the fix release and advisory publication.
- **Fix release & advisory**: once a fix is released (typically as a patch release for the latest supported version), we publish a **GitHub Security Advisory** (https://github.com/opok-ops/MindForge/security/advisories) detailing affected versions, impact, and upgrade guidance, together with release notes.
- **CVE identifiers**: we request a **CVE identifier through GitHub's GHSA / CNA flow** as appropriate based on severity and public impact.
- **Reporter credit**: with your permission, we credit reporters in the advisory and release notes (tell us if you prefer to remain anonymous).
- **Repository protections**: GitHub **Secret scanning** and **push protection** are enabled to prevent accidental credential commits, and **Dependabot security updates** are enabled (in addition to weekly update PRs). These reduce exposure but do not replace private vulnerability reporting.
