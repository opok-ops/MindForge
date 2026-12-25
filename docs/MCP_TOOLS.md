# MCP Server 工具参考（90 个工具）

> 本文与 v6.9.27 `mindforge/mcp/server.py` 的 `TOOL_SCHEMAS`（90 个）、`HANDLERS`（90 个）与 `_READONLY_TOOLS`（48 个只读白名单工具）逐一对应生成。
> 即便配置了 `MINDFORGE_MCP_DISABLED_TOOLS` 或 `MINDFORGE_READONLY=1`，对外工具清单仍是 90 个 schema；拦截发生在 `tools/call` 执行阶段。

## 启动方式、传输协议与参数

- **可执行入口**：`MindForge-mcp`（`pyproject.toml` console script，指向 `mindforge.mcp.server:main`）。
- **模块方式启动**：`python -m mindforge.mcp.server`（包名全小写 `mindforge`；`server.py` 末尾含 `if __name__ == "__main__"` 入口）。
- **传输协议**：标准 MCP（`2024-11-05`）stdio JSON-RPC，使用 **`Content-Length: <字节数>` 头帧格式**（不是换行分隔 JSON；换行分隔 JSON 的是 `MindForge daemon`，两者勿混淆）。单帧 `Content-Length` 上限 **10 MB**（`MAX_CONTENT_LENGTH = 10 * 1024 * 1024`），超限拒绝。stdin EOF 时正常退出循环（不会空转死循环）。
- **默认数据库路径**：`--db-path` 未传时使用 `mindforge/core/paths.py:get_default_db_path()`（默认 `~/.MindForge/data/store/memory.db`）。Python SDK `MemoryConfig` 默认路径 `./data/memory.db` 与此不同。

命令行参数（`_parse_args` 手写解析，**同时支持 `--flag value` 与 `--flag=value` 两种写法**；未识别参数被跳过）：

| 参数 | 环境变量等价物 / 优先级 | 说明 |
|---|---|---|
| `--db-path` | 无（默认 `~/.MindForge/data/store/memory.db`） | SQLite 数据库文件路径 |
| `--key-file` | 无（由 `encryption_config(db_path, key_file)` 解析，默认 `<db目录>/.key`） | 密钥文件路径 |
| `--auth-secret` | `MINDFORGE_MCP_SECRET` | 配置后 `initialize` 握手须携带匹配 `_meta.authSecret` |
| `--password` | **`MINDFORGE_PASSWORD` 优先级高于 `--password`** | 加密库解锁口令。共享主机慎用命令行明文口令（`ps` 可见），推荐环境变量或 secret 注入 |

## 加密库解锁与认证规则

### 1. 加密库解锁（v6.9.27 fail-closed）

1. 启动时通过 `encryption_config` 判定目标库是否加密。
2. 加密库读取口令顺序：`MINDFORGE_PASSWORD` 环境变量 → `--password` 参数。
3. **无口令**：打印脱敏错误日志到 stderr 并以 **退出码 2** 拒绝启动（不会按明文库打开）。
4. **口令错误 / 密钥文件不匹配 / 解锁引擎未就绪**：走 `mf.init_with_password(pwd)`（内部会自动执行 `.rekey-tmp` 崩溃恢复检查与文件锁），任一步异常均捕获后关闭实例并以 **退出码 2** 退出，日志只记录异常类型名、不记录口令。
5. 解锁成功后清空局部 `pwd` 变量并正常启动 MCP 服务。

### 2. 认证握手与 JSON-RPC 错误码

- 配置了 `MINDFORGE_MCP_SECRET`（或 `--auth-secret`）时：客户端必须在 `initialize` 的 `params._meta.authSecret` 传匹配字符串。
- `MINDFORGE_MCP_REQUIRE_AUTH=1` 且未配置任何 secret：进程**拒绝启动，退出码 2**。
- `authSecret` 字段类型错误（非字符串 / `_meta` 非对象）→ `-32602`；认证凭证错误、未认证调用受保护方法、会话过期 → **`-32001`**（消息分别为 `Authentication failed` / `Not authenticated` / `Session expired`）。

| JSON-RPC 层错误码 | 含义 |
|---|---|
| `-32600` | Invalid Request（非法 JSON-RPC 请求结构，返回错误后连接继续存活） |
| `-32601` | Method not found；或工具命中 `MINDFORGE_MCP_DISABLED_TOOLS` 被策略禁用（见下） |
| `-32602` | Invalid params（`params` 非对象、未知工具名 `Unknown tool` 等） |
| `-32001` | 认证失败 / 未认证 / 会话过期 |
| `-32000` | 服务端未预期内部异常（兜底，不回显明文堆栈） |

> 区分两层失败：**协议/路由层错误**走 JSON-RPC `error`；**工具业务层执行失败** JSON-RPC 正常返回 `result`，但 envelope 带 `isError: true`，`content[0].text` 为 JSON 字符串（含 `"ok": false` 与错误说明）。

### 3. 最小权限治理：`MINDFORGE_READONLY` 与 `MINDFORGE_MCP_DISABLED_TOOLS`

| 环境变量 | 判定时机与顺序 | 拦截行为 |
|---|---|---|
| `MINDFORGE_MCP_DISABLED_TOOLS`（逗号分隔工具名，v6.9.27 新增） | **在只读检查之前**检查 | 命中名单的工具：写 stderr 审计日志（含工具名与 actor，**不记录参数明文**），并抛出 JSON-RPC **`-32601`**（`Method not found / disabled: tool '<name>' disabled by server policy`） |
| `MINDFORGE_READONLY=1` | 在禁用名单检查之后 | 工具不在下方 **48 个只读白名单**内：不执行任何副作用，返回 MCP 工具层失败 envelope（`isError: true`，`text` 内 JSON `{"ok": false, "error": "Read-only mode (MINDFORGE_READONLY=1): tool '<name>' disabled"}`） |

- 环境变量真值判定兼容 `1/true/yes/on`（大小写不敏感）。
- 工具参数中的身份注入：对联邦类工具（`_FEDERATED_TOOL_NAMES`），客户端自报的 `actor`/`agent_id` 会被强制剥离以防伪造；若服务端已有非空 `actor`（认证会话绑定的身份），服务端会注入 `actor`/`agent_id` 覆盖参数。
- 两个开关相互独立：只读模式放行但列入 `MINDFORGE_MCP_DISABLED_TOOLS` 的工具仍会被 `-32601` 拦截。

**48 个只读白名单工具（`MINDFORGE_READONLY=1` 时允许执行）：**

`agent_emotion` `capabilities` `char_relationship` `conflict_scan` `drama_binge_score` `drama_episode_curve`
`drama_genre_trend` `drama_plot_thread` `drama_screen_time` `embedding_status` `fed_acl_check` `fed_acl_list`
`fed_acl_stats` `fed_memory_list_shared` `fed_peer_list` `fed_search` `fed_stats` `follow_up_due`
`forget_explain` `gdpr_report` `intent_router` `memory_context` `memory_diff` `memory_evolution_history`
`memory_graph_related` `memory_graph_stats` `memory_importance` `memory_lineage` `memory_list` `memory_reflection`
`memory_reinforce` `memory_search` `memory_skill_match` `memory_skill_render` `memory_skill_stats` `memory_stats`
`memory_valid_at` `preview_channels` `preview_snapshot` `preview_timeline` `rerank_search` `share_conflict_list`
`share_conflict_stats` `space_list` `space_memories` `space_stats` `timeline_viz` `v6_status`

---

## 90 个工具完整参数表

> 表中 `*` 表示 `inputSchema.required` 中的必填参数；`array` 类型元素的 `items` 类型在参数括号内用 `array<string>` 等简写标出。工具按名字前缀分组，组内按字母序排列。

### Agent 自治与治理（agent_*）（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `agent_emotion` | 是 | Agent 情感追踪：每日情感、转换序列、波动性评分。 | `agent_id*` (string)<br>`days` (integer) |

### char_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `char_relationship` | 是 | 短剧角色关系分析：六型分类（ally/rival/romance/family/mentor/stranger）+ 情感弧线 + 强度。需同时提供 char1_id 和 char2_id。 | `drama_id*` (string)<br>`char1_id` (string)：角色 1 ID（可选，用于特定角色关系分析）<br>`char2_id` (string)：角色 2 ID（可选，用于特定角色关系分析） |

### chat_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `chat_import` | 否 | 功能 1：一键导入记忆（ChatGPT/Claude 对话导出，v6.0.0）。 | `data*` (object)：ChatGPT/Claude 导出 JSON<br>`dry_run` (boolean) |

### conflict_* 工具（2 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `conflict_reconcile` | 否 | 冲突自动调和（Bi-temporal，v5.7.7）：keep_newer / keep_higher_importance 自动失效旧事实，其余待人工。 | `auto` (boolean)：false 时仅报告不执行<br>`memory_ids` (array<string>)：限定记忆 ID 列表（可选） |
| `conflict_scan` | 是 | 记忆矛盾扫描：反义词对 / 属性值不一致 / 时间线冲突，并可自动衰减（降重要性 + 打标签）。 | `category` (string)：只扫描指定分类<br>`limit` (integer)<br>`apply_decay` (boolean)：若 true，直接写入衰减动作 |

### drama_* 工具（5 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `drama_binge_score` | 是 | 短剧追剧粘性评分（节奏/张力/互动/经典/完成率）。 | `drama_id*` (string) |
| `drama_episode_curve` | 是 | 分集张力曲线：按集聚合张力指标，输出全剧曲线、高潮集、波动率与形态分类。 | `drama_id*` (string) |
| `drama_genre_trend` | 是 | 短剧类型趋势：rising / declining / stable + 平均评分。 | （无参数） |
| `drama_plot_thread` | 是 | 剧情伏笔线索追踪：识别伏笔埋设与回收，输出线索列表、未回收线索与回收率。 | `drama_id*` (string) |
| `drama_screen_time` | 是 | 角色戏份平衡：角色台词量/字数/出场占比 + 基尼系数 + 独角戏/双核/群像结构判定。 | `drama_id*` (string) |

### embedding_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `embedding_status` | 是 | 查看嵌入向量引擎状态：是否可用、模型名、维度、向量数量。 | （无参数） |

### fed_* 工具（13 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `fed_acl_add` | 否 | 联邦记忆细粒度 ACL：添加规则（主体×资源×操作×allow/deny，支持优先级/信任阈值/过期）。 | `principal*` (string)：peer ID 或 * 表示任意节点<br>`resource*` (string)：all / memory:<id> / category:<名> / tag:<名><br>`operations` (string)：read/write/reshare/*，逗号分隔<br>`effect` (string)：可选 allow/deny<br>`priority` (integer)<br>`trust_min` (number)<br>`expires_hours` (number)：规则有效时长（小时），缺省永久<br>`note` (string) |
| `fed_acl_check` | 是 | 联邦记忆细粒度 ACL：访问评估（默认拒绝；返回 allowed/effect/reason/matched_rule）。 | `peer_id*` (string)<br>`memory_id*` (string)<br>`operation` (string)：可选 read/write/reshare |
| `fed_acl_list` | 是 | 联邦记忆细粒度 ACL：规则列表（可按主体/效果过滤）。 | `principal` (string)<br>`effect` (string)：可选 allow/deny<br>`limit` (integer) |
| `fed_acl_remove` | 否 | 联邦记忆细粒度 ACL：删除规则。 | `rule_id*` (string) |
| `fed_acl_stats` | 是 | 联邦记忆细粒度 ACL：规则分布与拒绝审计统计。 | （无参数） |
| `fed_memory_list_shared` | 是 | 列出已共享的记忆（v5.8.6）。 | `peer_id` (string) |
| `fed_memory_revoke` | 否 | 撤销记忆的联邦共享（v5.8.6）。 | `memory_id*` (string)<br>`peer_ids` (array<string>) |
| `fed_memory_share` | 否 | 把记忆共享给一组对等节点（v5.8.6）。 | `memory_id*` (string)<br>`peer_ids*` (array<string>)<br>`access_policy` (string)<br>`expires_hours` (number) |
| `fed_peer_list` | 是 | 列出联邦对等节点及状态（v5.8.6）。 | （无参数） |
| `fed_peer_register` | 否 | 注册联邦对等节点（v5.8.6）。Ed25519 签名+防重放。 | `peer_id*` (string)<br>`name*` (string)<br>`trust_level` (number)<br>`shared_categories` (array<string>) |
| `fed_peer_remove` | 否 | 移除联邦对等节点（v5.8.6）。 | `peer_id*` (string) |
| `fed_search` | 是 | 跨联邦节点检索记忆（v5.8.6）。 | `query*` (string)<br>`peer_ids` (array<string>)<br>`max_per_peer` (integer) |
| `fed_stats` | 是 | 联邦共享统计（v5.8.6）。 | （无参数） |

### follow_* 工具（4 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `follow_up_create` | 否 | 功能 8：登记跟进事项（主动收尾，v6.0.0）。 | `memory_id*` (string)<br>`note` (string)<br>`due_at` (number) |
| `follow_up_due` | 是 | 功能 8：查询到期未办结跟进（v6.0.0）。 | `limit` (integer) |
| `follow_up_nag` | 否 | 功能 8：主动催办到期未办结跟进并生成回执（v6.1.1）。 | `interval_hours` (number)<br>`max_nags` (integer) |
| `follow_up_resolve` | 否 | 功能 8：办结跟进事项（v6.0.0）。 | `follow_up_id*` (string) |

### forget_* 工具（2 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `forget_explain` | 是 | 功能 7：解释记忆的遗忘原因（v6.0.0）。 | `memory_id*` (string) |
| `forget_run` | 否 | 功能 7：执行有原则遗忘 GC（v6.0.0）。v6.1.2：days 为冷却窗口，创建不足 days 天的记忆不归档，0 表示关闭冷却。 | `dry_run` (boolean)<br>`days` (integer)：冷却天数（默认 30，0 = 不过滤新记忆） |

### GDPR 合规（gdpr_*）（2 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `gdpr_erase` | 否 | 行使被遗忘权：永久删除全部个人数据（含知识图谱实体/快照/剧作内容，不可逆）。必须显式传 confirm=true。 | `confirm*` (boolean)：必须为 true 才执行（不可逆删除）<br>`backup` (boolean)：删除前自动备份，默认 true |
| `gdpr_report` | 是 | GDPR 合规报告：数据地图与各表行数统计（v6.5.6 对齐 CLI/REST）。 | （无参数） |

### intent_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `intent_router` | 是 | 意图分类路由（规则正则→关键词加权→LLM 兜底）。返回 intent / label / confidence / routing_target。 | `text*` (string)：要分类的文本<br>`force` (string)：强制指定意图 ID（debug 用） |

### 记忆核心操作（memory_*）（28 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `memory_add` | 否 | Add a new memory entry to MindForge lifelong memory system. | `content*` (string)：记忆正文内容<br>`category` (string)：分类，默认 general<br>`tags` (array<string>)：标签列表<br>`importance` (string)：重要性级别，默认 medium；可选 critical/high/medium/low<br>`layer` (string)：记忆层级，默认 short_term；可选 sensory/short_term/long_term/permanent<br>`agent_id` (string)：关联 Agent ID（可选）<br>`valid_from` (number)：事实有效起始时间（Unix 秒，v5.7.6；0=无边界）<br>`valid_to` (number)：事实有效截止时间（Unix 秒，v5.7.6；0=仍有效） |
| `memory_agent_decay_boost` | 否 | Agent 标记「这条不再重要」（v5.7.7）：提升 forgetting_score 加速遗忘（封顶 10）。 | `id*` (string)：记忆 ID<br>`amount` (number)：遗忘分增量（默认 1.0）<br>`agent_id` (string)：调用者 Agent ID |
| `memory_agent_forget` | 否 | Agent 自主遗忘（v5.7.7）：软删除移入回收站（可 restore 恢复），记录原因。 | `id*` (string)：记忆 ID<br>`reason` (string)：遗忘原因（写入审计）<br>`agent_id` (string)：调用者 Agent ID |
| `memory_agent_pin` | 否 | Agent 自主标记关键记忆（v5.7.7）：置顶冻结衰减 + 重置遗忘分，可提升重要度。 | `id*` (string)：记忆 ID<br>`importance` (string)：提升重要度（可选）；可选 low/medium/high/critical<br>`agent_id` (string)：调用者 Agent ID |
| `memory_compress` | 否 | 记忆压缩：聚类相似记忆生成摘要（v6.5.6 起支持加密库，明文仅驻内存）。dry_run 只报告不写入。 | `threshold` (number)：相似度阈值 0-1，默认 0.75<br>`dry_run` (boolean)：只报告将压缩的簇<br>`categories` (array<string>)<br>`min_cluster_size` (integer)：最小簇大小，默认 3<br>`actor` (string)：调用者身份（Agent ID），压缩与摘要所有权过滤必填<br>`session_id` (string)：调用者会话 ID |
| `memory_connector_ingest` | 否 | 通过连接器导入数据（v5.7.7）：json / csv / markdown / file / url。 | `connector*` (string)：连接器名称（json/csv/markdown/file/url）<br>`source*` (string)：数据源（文件路径或 URL）<br>`category` (string)：导入分类<br>`source_agent` (string)：来源 Agent 标记 |
| `memory_context` | 是 | 为 LLM Prompt 格式化上下文注入（Token 预算感知）。 | `agent_id*` (string)<br>`query*` (string)<br>`token_budget` (integer) |
| `memory_diff` | 是 | 对比两个记忆版本的差异（v5.5.8 新增）。返回内容、分类、标签和重要度的结构化差异报告。 | `version_a*` (string)：版本 A 的 ID<br>`version_b*` (string)：版本 B 的 ID |
| `memory_evolution_history` | 是 | 功能 4：记忆演变历史（v6.0.0）。 | `memory_id*` (string)<br>`limit` (integer) |
| `memory_evolve` | 否 | 功能 4：记忆演变（保留旧版本 + 记录原因，v6.0.0）。 | `memory_id*` (string)<br>`content` (string)<br>`category` (string)<br>`reason` (string) |
| `memory_experience_record` | 否 | 记录一次任务经验（v5.8.0）：Agent 把成功任务存为 Case，供后续蒸馏为可复用技能。 | `task*` (string)：任务描述<br>`content` (string)：过程/步骤内容<br>`result` (string)：结果<br>`outcome` (string)：可选 success/partial/failure<br>`duration_seconds` (number)：耗时秒<br>`tags` (array<string>)：标签<br>`source_memory_ids` (array<string>)：来源记忆 ID<br>`agent_id` (string)：Agent ID（写入审计） |
| `memory_graph_extract` | 否 | 触发知识图谱抽取（v5.7.9）：指定记忆 ID 或全库增量（同进程防抖，STRICT 隐私跳过）。 | `memory_id` (string)：指定记忆 ID（缺省=全库增量） |
| `memory_graph_related` | 是 | 查询与指定实体相关的实体（BFS，v5.7.9）。 | `entity*` (string)：实体名称<br>`depth` (integer)：BFS 深度<br>`max_results` (integer)：返回上限 |
| `memory_graph_stats` | 是 | 知识图谱统计（v5.7.9）：实体/关系总数与类型分布。 | （无参数） |
| `memory_importance` | 是 | Agent 记忆重要度分析：分布、漂移、低估/高估与重评估建议。 | `agent_id*` (string) |
| `memory_learn_outcome` | 否 | 功能 5：按结果学习的记忆（v6.0.0）。 | `memory_id*` (string)<br>`outcome` (string)：可选 success/partial/failure<br>`note` (string) |
| `memory_lineage` | 是 | 记忆血缘溯源：单条记忆的版本历史、关联链接、审计事件与生命周期时间线。 | `memory_id*` (string) |
| `memory_list` | 是 | 分页列出记忆条目，支持按分类/层级/重要性过滤和排序。必须传入 actor（或由服务端 MINDFORGE_AGENT_ID 绑定），仅返回该调用者有权访问的记忆。 | `category` (string)<br>`layer` (string)：可选 sensory/short_term/long_term/permanent<br>`limit` (integer)<br>`offset` (integer)<br>`sort_by` (string)：可选 created_at/updated_at/importance<br>`actor` (string)：必填调用者身份（Agent ID），用于隐私过滤。<br>`session_id` (string)：调用者会话 ID（配合 actor 使用） |
| `memory_reflection` | 是 | 记忆反思（元认知）：主题分布、情感基调、关键经验、焦点漂移与结构化反思报告。 | `agent_id*` (string)<br>`days` (integer) |
| `memory_reinforce` | 是 | 记忆强化候选：识别高价值但正在衰减的记忆，给出强化排序与推荐动作。 | `agent_id*` (string)<br>`days` (integer)<br>`limit` (integer) |
| `memory_search` | 是 | Hybrid search: vector recall + TF-IDF + FTS5 + fuzzy (v5.4.5). Set use_embedding=false to disable vector search. Set explain=true for a per-result score breakdown (v6.3.2). | `query*` (string)：搜索查询<br>`max_results` (integer)<br>`min_relevance` (number)<br>`category` (string)：按分类过滤（可选）<br>`agent_id` (string)：按 Agent ID 过滤（可选）<br>`use_embedding` (boolean)：启用向量召回（v5.4.5，默认 true）<br>`explain` (boolean)：返回每条结果的得分分解：四路召回各自原始分、胜出路径、文本+向量融合明细（v6.3.2，默认 false 零开销） |
| `memory_skill_distill` | 否 | 从成功案例蒸馏技能模板并持久化（v5.8.0）。 | `min_cluster_size` (integer)<br>`max_skills` (integer) |
| `memory_skill_match` | 是 | 按新任务匹配已存技能（v5.8.0，触发词/标签/bigram 三重评分）。 | `query*` (string)：任务描述/查询<br>`limit` (integer) |
| `memory_skill_render` | 是 | 用参数渲染技能为可执行流程（v5.8.0）。 | `name*` (string)：技能名<br>`params` (object)：槽位参数 key=value 映射 |
| `memory_skill_stats` | 是 | 经验统计（v5.8.0）：案例数/技能数/结果分布。 | （无参数） |
| `memory_stats` | 是 | 记忆库统计：总数、分类、层级、重要性、标签数量等。 | （无参数） |
| `memory_supersede` | 否 | Bi-temporal 事实取代（v5.7.6）：关闭旧事实有效窗口并创建新事实，旧版本保留在历史中。 | `id*` (string)：要取代的旧记忆 ID<br>`content*` (string)：新事实内容<br>`category` (string)：新分类（默认继承旧事实）<br>`tags` (array<string>)：新标签（默认继承旧事实）<br>`importance` (string)：新重要性（默认继承旧事实）；可选 critical/high/medium/low<br>`layer` (string)：新层级（默认继承旧事实）；可选 sensory/short_term/long_term/permanent<br>`valid_from` (number)：新事实有效起始时间（Unix 秒，默认=当前时间）<br>`agent_id` (string)：调用者 Agent ID（写入审计） |
| `memory_valid_at` | 是 | 按事实有效时间查询（Bi-temporal as-of，v5.7.6）：返回 timestamp 时处于有效窗口的记忆。 | `ts` (number)：Unix 时间戳（默认=当前时间）<br>`category` (string)：按分类过滤<br>`limit` (integer)<br>`actor` (string)：调用者身份（Agent ID），启用隐私过滤<br>`session_id` (string)：调用者会话 ID |

### passport_* 工具（3 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `passport_export` | 否 | 功能 6：导出记忆护照（跨模型迁移，v6.0.0）。 | （无参数） |
| `passport_import` | 否 | 功能 6：导入记忆护照（v6.0.0）。 | `passport*` (object)<br>`mode` (string)：可选 merge/replace |
| `passport_revoke` | 否 | 功能 6：撤销记忆护照导入（可逆，v6.0.0）。 | `passport_id*` (string) |

### 预览通道（preview_*）（7 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `preview_channels` | 是 | 6G：列出预览通道。 | `include_closed` (boolean) |
| `preview_close` | 否 | 6G：关闭并清理预览通道。v6.1.2：purge=false 时只标记关闭、保留独立预览库文件。 | `channel_id*` (string)<br>`purge` (boolean)：是否删除独立库文件（默认 true） |
| `preview_distill` | 否 | 6G：上下文蒸馏（分层摘要 HIGH 保留全文 + Token 压缩）。 | `memory_ids*` (array<string>)<br>`max_tokens` (integer) |
| `preview_index` | 否 | 6G：增量索引统计（写入即索引的近实时召回指标）。 | （无参数） |
| `preview_open` | 否 | 6G：开启预览通道（与稳定版并行、互不污染，独立 SQLite 预览库）。 | `config` (object) |
| `preview_snapshot` | 是 | 6G：把主库记忆快照进预览通道（不修改主库）。 | `channel_id*` (string)<br>`memory_id*` (string) |
| `preview_timeline` | 是 | 6G：单记忆时间线（版本历史 + 演变记录 + 审计足迹）。 | `memory_id*` (string) |

### rebuild_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `rebuild_embeddings` | 否 | 重建所有记忆的嵌入向量（需安装 sentence-transformers）。 | `batch_size` (integer) |

### rerank_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `rerank_search` | 是 | 混合检索增强：同义词/上位词查询扩展 + 三路召回 + Cross-Encoder 风格重排。 | `query*` (string)<br>`max_results` (integer)<br>`expand` (boolean)<br>`rerank` (boolean) |

### session_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `session_focus` | 否 | 会话焦点分析：主题聚类、焦点词、漂移检测、可生成增强查询。 | `messages*` (array<object>)：每条为 {"id","role","content","timestamp?"} 或 {"role":"user","content":"..."}<br>`window_size` (integer)<br>`augment_query` (string)：若提供，生成带焦点的增强查询 |

### share_* 工具（4 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `share_conflict_dismiss` | 否 | 共享记忆冲突：人工关闭 open 冲突（判定无需处理）。 | `conflict_id*` (string)<br>`actor` (string)<br>`agent_id` (string)<br>`session_id` (string) |
| `share_conflict_list` | 是 | 共享记忆冲突：冲突记录列表（可按状态过滤 open/resolved/dismissed）。 | `status` (string)：可选 open/resolved/dismissed<br>`limit` (integer)<br>`actor` (string)<br>`agent_id` (string)<br>`session_id` (string) |
| `share_conflict_resolve` | 否 | 共享记忆冲突：按策略解决 open 冲突（lww=版本+时间戳决胜覆盖；keep_both=另存分支并关联）。 | `conflict_id*` (string)<br>`strategy*` (string)：可选 lww/keep_both<br>`actor` (string)<br>`agent_id` (string)<br>`session_id` (string) |
| `share_conflict_stats` | 是 | 共享记忆冲突：冲突态势统计（按状态/类型/解决方式）。 | （无参数） |

### 技能（skill_*）（3 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `skill_extract` | 否 | 从记忆中抽取可复用的技能模板（聚类→槽位→步骤→触发词）。 | `category` (string)<br>`limit` (integer)<br>`min_cluster_size` (integer) |
| `skill_pack_export` | 否 | 功能 3：导出可分享技能包（v6.0.0）。 | （无参数） |
| `skill_pack_import` | 否 | 功能 3：导入技能包（v6.0.0）。 | `pack*` (object)<br>`mode` (string)：可选 merge/replace |

### 多 Agent 空间（space_*）（7 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `space_add_member` | 否 | v6.0.0 正式版：向空间添加成员并分配角色（仅 owner，editor/reader）。 | `space*` (string)<br>`member_agent*` (string)<br>`role` (string)：可选 editor/reader |
| `space_create` | 否 | v6.0.0 正式版：创建多 Agent 共享记忆空间（owner 自动加入）。 | `name*` (string)<br>`description` (string)<br>`policy` (string)：可选 shared/broadcast |
| `space_join` | 否 | v6.0.0 正式版：以 reader 身份加入多 Agent 记忆空间。 | `space*` (string) |
| `space_list` | 是 | v6.0.0 正式版：列出多 Agent 记忆空间（可只看我加入的）。 | （无参数） |
| `space_memories` | 是 | v6.0.0 正式版：列出空间中的共享记忆。 | `space*` (string)<br>`limit` (integer) |
| `space_share` | 否 | v6.0.0 正式版：把记忆共享进多 Agent 空间（PRIVATE/STRICT 禁止）。 | `space*` (string)<br>`memory_id*` (string) |
| `space_stats` | 是 | v6.0.0 正式版：多 Agent 记忆空间统计（单空间或全局）。 | `space` (string) |

### timeline_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `timeline_viz` | 是 | 功能 2：记忆时间线可视化（聚合统计，不含明文，v6.0.0）。 | `category` (string)<br>`days` (integer) |

### v6_* 工具（1 个）

| 工具名 | 只读 | 功能说明 | 参数明细（`*` = 必填） |
|---|---|---|---|
| `v6_status` | 是 | v6.0.0 正式版：查看 v6 端口总览（多 Agent 协作 + 6G AI 记忆预览）。 | （无参数） |

## 相关文档

- 部署加固与 MCP stdio 信任模型：[DEPLOYMENT_SECURITY.md](DEPLOYMENT_SECURITY.md)
- 安全策略与威胁模型：[../SECURITY.md](../SECURITY.md)
- 密钥找回与换钥：[RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)
- 常见错误码排障：[TROUBLESHOOTING.md](TROUBLESHOOTING.md)
