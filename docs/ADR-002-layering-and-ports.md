# ADR-002：分层边界、端口契约与检索融合演进

- **状态**：Accepted（v6.9.27 第一阶段已落地；v6.9.28 完成 core→modules 依赖清零与标准 RRF 接入）
- **制定背景**：v6.9.x 架构复盘（v6.9.27 O10 渐进分层解耦；v6.9.28 O10 闭环、RRF 融合与 O17 类型收敛深化）
- **说明**：storage 物理拆包已完成合并：原 20,363 行 `storage.py` 拆为 **968 行外观** + `mindforge/core/storage_engines/` 下 **11 个领域 mixin 模块**，拆分前 **304 个方法签名与 71 个模块级导出符号 100% 保留**（`inspect.getsource` 锚点测试全过，`__init__.py` 已入 `pyproject.toml` packages 且真实 wheel 包含全部新文件）。核心解耦与标准 RRF 亦已在 v6.9.28 全部落地。

---

## 1. 背景与问题

MindForge 对外常被描述为「四层记忆架构（sensory → short-term → long-term → permanent）」。必须明确：**这四层是记忆生命周期/重要性分层（数据语义层），不是代码包的四层目录结构**。

当前仓库真实的 Python 包组织是平铺式的：

- `mindforge/core/mindforge.py`：统一门面 `MindForge`，对外暴露 CRUD、检索、整合、导入导出、rekey、GDPR 等大量方法；内部聚合存储、查询、索引、加密、事件总线、模块懒加载等。
- `mindforge/core/storage.py`：`StorageEngine` 现为 **968 行外观**，具体 SQLite 连接管理、WAL 事务、schema 迁移、备份恢复、GDPR 擦除、向量 blob 读写、密钥文件与 `key_generation` 检查等职责已按领域机械拆分到 `mindforge/core/storage_engines/` 下 **11 个 mixin 模块**（方法签名与导出符号 100% 兼容）。
- `mindforge/modules/`：业务功能模块平铺放置（压缩、冲突、技能、护照、遗忘、预览、图谱、连接器、插件支撑等）。
- `mindforge/adapters/`：外部框架适配器（LangGraph、CrewAI、Claude Code、OpenClaw、通用 API）与 `modules/` 平级。
- `mindforge/api/server.py`、`mindforge/mcp/server.py`、`mindforge/daemon/server.py`、`mindforge/cli/main.py`：多个并列入口各自做参数解析、权限/认证与门面调用。

由此产生三个现实问题：

1. **认知错位**：读者容易把「概念四层」当成「代码四层包」，或以为 `modules/` 已按端口-适配器严格隔离。
2. **门面膨胀与函数内懒导入散落**：v6.9.27 之前 `MindForge` 各方法散落大量 `from mindforge.modules.xxx import ...`；v6.9.27 虽引入 `ModuleRegistry` 收口 7 个模块，但 core 下仍残留 44 处对 `mindforge.modules` 的直接 import（`mindforge.py` 42 处 + `embedding.py` 2 处），且每次调用新建的对象若直接注册进缓存型注册表会有被误变单例的风险。
3. **检索融合尺度与基线约束**：单路检索内部文本/向量采用 `0.6/0.4` 加权 + max-score 合并；多查询/多路扩展合并曾采用首见序去重或拼接查询，尚未提供标准 RRF。改变融合公式会影响排序与分数尺度，必须有可切换策略、契约测试验证与本地 A/B 实测支撑。
4. **巨型 `storage.py`**：多类职责集中在一个类中，修改牵一发动全身；但一次性改写内部事务与加密顺序又会破坏稳定性，因此采用**保持 `StorageEngine` 方法签名不变的机械 mixin 物理拆包**，而非重写存储逻辑。

## 2. 决策

### 2.1 三层运行时结构 + 外部适配器

```
CLI / MCP(stdio) / REST / daemon / Python 入口
              │  （只做协议解析、认证授权、参数校验、序列化）
              ▼
        Facade：MindForge（mindforge/core/mindforge.py）
              │  ├─ 经 ModuleRegistry（惰性工厂注册表）获取装配符号或缓存实例
              │  │      └─ 工厂唯一来源：core/module_defaults.py（唯一 modules 导入白名单）
              │  ├─ 经 ports.py 静态 Protocol 约束核心依赖面（纯类型层）
              │  └─ 调用检索/索引/加密/存储引擎
              ▼
   StorageEngine（公开/内部方法契约不变）/ QueryEngine / IndexEngine / 加密与密钥管理
              │
              ▼
   SQLite 单文件（WAL + FTS5）+ 密钥文件（.key）+ 外部可选服务（embedding/LLM/Webhook）
```

- 外部框架接入统一归口 `mindforge/adapters/`；业务子能力归口 `mindforge/modules/`。
- 协议层（REST/MCP/daemon）不直接写 SQL、不自行实现加密，统一经门面/受控引擎接口访问数据。

### 2.2 core → modules 直接导入清零（v6.9.28 已落地）

**装配边界**：`mindforge/core/module_defaults.py` 是 `mindforge/core/` 下**唯一**允许 import `mindforge.modules` 的文件：

- `default_module_factories()` 只构造闭包字典、本身零 `modules` 导入；每个工厂体内才懒执行 `from mindforge.modules...`。
- 工厂返回**未绑定类对象、函数对象、枚举或模块对象本身**（例如 `"query_expander_cls"` 返回 `QueryExpander` 类，`"v6_status_func"` 返回 `v6_status` 函数）。`ModuleRegistry` 缓存这些轻量符号是安全的；调用方拿到类后仍按原参数 `SomeClass(...)` 实例化，**每次调用新建对象的语义完全不变**。
- 原本按实例缓存的服务（如 compressor、adaptive_engine、knowledge_graph、event_bus、intent_router、multi_agent，以及 `privacy_engine`、`_evolution`、`_memory_preview`、`federated*`、`_skill_store_obj`）继续由门面实例属性或显式实例工厂持有并缓存，同时写回原有 `self._xxx` 属性以保持外部兼容。
- `embedding.py` 的 HTTPBackend 两处 `connectors` 懒导入改由 `module_defaults.get_connectors_module()` 解析，函数内模块属性访问（`_resolve_safe_ip` / `_read_limited` 等）方式不变，SSRF、超时、响应上限、URL patch 点全部未动。

**AST 分层守卫**：`tests/test_v6928_architecture_rrf.py` 遍历 `mindforge/core/**/*.py`（含函数内懒导入、`from mindforge import modules`、相对导入解析），除 `module_defaults.py` 外对 `mindforge.modules` 的直接 import 计数断言为 **0**（实测 core 共 17 个 `.py` 文件，非白名单违规 = **0**，白名单内部承载全部模块导入）。同测试断言 `ports.py` 只依赖 `__future__` 与 `typing`，不 import `mindforge.modules` / `mindforge.core.storage` / `mindforge.core.mindforge`。

### 2.3 `ModuleRegistry` 与 `ports.py` 的职责边界

- `ModuleRegistry` 继续提供 `register(name, factory)` / `get(name)` / `reset(name=None)` 与 `threading.RLock` 保护。
- `ports.py` 保持纯 `typing.Protocol`（不加 `@runtime_checkable`，不做运行时 `isinstance` 强制断言）。v6.9.28 在既有 `StoragePort`、`IndexPort`、`PluginRegistryPort`、`EventBusPort` 之上新增：
  - `ModuleRegistryPort`（`register` / `get` / `reset` 装配契约）
  - `ModuleDefaultsPort`（名称 → 惰性工厂的映射工厂契约）
  - `RankedFusionPort`（标准 RRF 融合函数契约）
- **剩余边界（如实声明）**：
  1. 解耦约束的是「`core/` 包不直接 import `modules/` 包」，门面运行时仍会通过装配工厂触发 `modules.*` 导入；`modules/` 与 `adapters/`、`bench/` 包内部的平铺相互引用不在本次清零范围内。
  2. `ports.py` 仍只覆盖最小能力面与装配/融合契约，不囊括 `StorageEngine` 全部方法；鸭子类型与具体 `MemoryEntry`/`MemoryChunk` 字段契约仍靠 pytest 守住。
  3. 门面类 `MindForge` 体量依然偏大，后续可继续按能力切片拆 mixin，但不以破坏公开方法解析顺序为代价。

### 2.4 标准 RRF 实现与可配置接入（v6.9.28）

**纯函数实现**：`mindforge/core/fusion.py` 提供 `reciprocal_rank_fusion(ranked_lists, k=60.0, weights=None) -> List[RRFFusedItem]`：

- 公式严格为 `score(d) = Σ_i w_i / (k + rank_i(d))`，`rank` 从 1 开始；`k > 0` 且有限，权重有限非负（默认 1.0）；未命中某路不加分。
- 支持 `ranked_lists` 为 `{来源名: [(item_id, payload), ...]}` Mapping 或序列；单路重复 `item_id` 只计首次名次；返回对象携带 `item_id`、`score`（RRF 总分）、`payload`（首次出现的负载）、`ranks`、`contributions`、`best_rank`。
- **确定性 tie-break**：`(-score, best_rank, str(item_id))`，与输入字典遍历顺序无关。

**门面接入与默认值**：

- 接入方法（均保持原返回类型）：
  - `search_multi(..., fusion_strategy: Optional[str] = None, rrf_k: Optional[float] = None) -> RecallResult`
  - `search_broad(..., fusion_strategy: Optional[str] = None, rrf_k: Optional[float] = None) -> RecallResult`
  - `search_enhanced(..., fusion_strategy: Optional[str] = None, rrf_k: Optional[float] = None) -> Dict[str, Any]`
- 参数解析优先级：**显式参数 > 环境变量（`MINDFORGE_FUSION_STRATEGY` / `MINDFORGE_RRF_K`） > `MemoryConfig.fusion_strategy` / `MemoryConfig.rrf_k`**。非法策略名或非有限正数 `rrf_k` 抛 `ValueError`。
- **真实默认策略（入口级切分，主理人 v6.9.28 决策）**：
  - **主多路召回入口 `search_broad` 与 `search_enhanced` 默认 `"rrf"`**：参数优先级为显式 `fusion_strategy` > `MINDFORGE_FUSION_STRATEGY` > `MemoryConfig.fusion_strategy`（默认 `"rrf"`，字段位于 dataclass 末尾不破坏位置参数）；`rrf_k` 优先级为显式 `rrf_k` > `MINDFORGE_RRF_K` > `MemoryConfig.rrf_k`（默认 `60.0`）。用户传 `"legacy"` 或设 `MINDFORGE_FUSION_STRATEGY=legacy` 即可回切。
  - **多查询入口 `search_multi` 默认 `"legacy"`**：其「多查询改写」语义要求保留首查优先顺序（query-priority）与 `strategy_used == "multi:Nqueries"` 标签契约；优先级为显式 `fusion_strategy` > `MINDFORGE_FUSION_STRATEGY` > `"legacy"`（不继承 `MemoryConfig.fusion_strategy` 的 `"rrf"` 默认）。`search_broad` 内部调用 `search_multi` 时会把自己解析出的策略作为显式参数传入，因此主检索链路的 RRF 默认不受 `search_multi` 默认 legacy 影响。显式给 `search_multi` 传 `"rrf"` 时 `strategy_used` 标为 `"multi:Nqueries+rrf"`。
- **返回兼容**：
  - `RecallResult` 类型与字段不变；`retrieval_meta` 记录 `fusion_strategy` 与 `rrf_k`（RRF 模式另带 `fusion_details` 名次/贡献明细）。
  - RRF 模式下 `search_multi` 对返回 chunk 做浅拷贝并把 `relevance_score` 写为 RRF 总分（不污染子路原 chunk 对象）；同一 `memory_id` 去重。
  - `search_enhanced` 的 dict 新增 `retrieval_meta` 键；`rerank=False` 的 `chunks` 项键集合不变，`rerank=True` 的 `reranked` 项结构不变（RRF 在 Cross-Encoder 风格重排之前决定候选池与初序）。
- **不改单路检索本身**：`QueryEngine.search` 内部的 TF-IDF / Fuzzy / FTS5 / 向量 / temporal / graph 单路召回与 max-score / `0.6/0.4` 分数融合保持不变。原因：RRF 原始分值集中在约 `0.016–0.05` 区间，若直接替换单路分数会与 `min_relevance=0.3` 默认阈值、`score_breakdown.final == relevance_score` 及大量钉死分数的旧契约冲突。门面 RRF 只在单路 `search` 完成各自召回之后合并多路排名。

## 3. RRF 默认策略的实测依据（零外部 LLM）

### 3.1 全量旧契约测试实验与默认策略结论

先把默认临时设为 `rrf`（`MemoryConfig.fusion_strategy="rrf"`，未改任何旧测试文件），跑**全量 pytest**（`tests` 目录，共收集 2167 条，耗时 259.30s）：

- 结果：**2148 passed, 17 skipped, 2 failed**。除下述 2 条外，其余全部检索、分数分解（`test_v630_search_explain` / `test_v632_explain_interfaces` / `test_v662_search`）、六路检索与插件测试全部通过——**没有任何数值分数硬编码失败**。
- 仅有的 2 条失败都在 `tests/test_v654_search_multi.py`：
  1. `TestSearchMulti::test_query_priority_order`：硬编码断言多查询结果保持首查优先级序（legacy 的「首次出现查询序位」契约）；
  2. `TestSearchMulti::test_strategy_and_timing`：硬编码断言 `res.strategy_used == "multi:2queries"`（RRF 路径如实标为 `"multi:2queries+rrf"`）。

**主理人切分决策**：由于这 2 条失败全部来自 `search_multi` 的多查询首见优先契约，而主检索入口 `search_broad` / `search_enhanced` 在 RRF 下与现有全部测试完全兼容，v6.9.28 采用**入口级切分默认值**：主多路召回 `search_broad` / `search_enhanced` 默认 `"rrf"`，`search_multi` 保留 `"legacy"` 默认（显式参数或 env 可切 RRF）。这样不改任何已有测试文件即可让全量 pytest 0 failed，同时主检索默认告别多查询首见序拼接（架构理由：多查询改写的 query-priority 语义不同于单次查询的多路候选融合）。切分后已复跑全量 pytest 验证：**2151 passed, 17 skipped, 0 failed**（共收集 2168 条，耗时 268.58s，`tests/test_v654_search_multi.py` 8/8 原样通过）。

### 3.2 本地 A/B 指标（`MINDFORGE_EMBEDDING_BACKEND=none`，确定性可复现）

> 诚实边界：本 worktree 本地没有 `locomo10.json`，未调用外部 LLM judge，因此**不虚报 LoCoMo 学术基准数字**；以下为本地可复跑的三组对照实测。

| 数据集 / 规模 | 指标 | `legacy` | `rrf`（k=60） | 变化 |
|---|---|---|---|---|
| ① 真实库中文换说法 24 问（`scripts/eval_zh_semantic.py` 24 条记忆，多路扩展 `search_multi` 与 `search_broad` 结果一致） | Recall@10 | 1.0000 (24/24) | 1.0000 (24/24) | 持平 |
| ① 同上 | MRR | 0.9583 | **0.9792** | **+0.0209** |
| ② 真实库多视角实体集（10 个主题查询 × 3 个子查询视角，双目标事实命中口径） | Recall@10 | 1.0000 | 1.0000 | 持平（Recall@5 均 0.7000，MRR 均 1.0000） |
| ③ 合成 3 路异尺度排序列表（200 查询、每问 4 gold、top-10，模拟 TF-IDF 0.02–0.55 与 fuzzy/向量 0.4–0.9 的尺度不可比） | Recall@10 | 0.4575（max-score） | **0.7362** | **+0.2787** |
| ③ 同上 | MRR | 0.8499 | 0.8368 | -0.0131（小样本首位微调） |

**决策权衡**：RRF 在异尺度多路合并上 Recall@10 优势显著（`+0.2787`），真实库中文换说法 MRR 也提升 `+0.0209` 且 Recall 不退化；全量旧契约测试显示这足以支撑主检索 `search_broad` / `search_enhanced` 默认启用 `"rrf"`。而 `search_multi` 承担多查询改写的首查优先契约（2 条钉死测试），因此保留其 `"legacy"` 默认、开放显式 `"rrf"` 切换，是兼顾检索质量演进与零旧测试修改的最稳妥边界。

## 4. 部署与并发契约：单库单写进程

无论代码如何分层，**底层物理约束不变**：

- **一个 SQLite 数据库文件，同一时刻只应有一个持有写锁的活跃服务进程**（例如一个 MCP 进程或一个 REST/daemon 进程），其他读取方应通过该进程暴露的 API 访问，而不是多进程各自直接打开同一 `.db` 高并发写入。
- 多实例同时打开同一加密库还有密钥一致性约束：`rekey` 会递增 `mindforge_meta.key_generation`；其他已打开实例在下一次写操作或 rekey 前会检测到代数不一致并抛出 `SecurityError`——这是有意的防误写保护。处理方法：关闭旧实例并重新打开（加密库重新 `init_with_password`）。
- SQLite 的 WAL 与文件锁能防部分文件损坏，但不能替代单写者部署纪律，也不能消除长事务导致的 `database is locked`。

## 5. 明确推迟到 v7.x 的事项（已扣除 v6.9.28 完成项）

1. **引入 ANN（近似最近邻）向量索引**：加密库向量以加密 blob 存储、检索走确定性暴力扫描以保证密文安全与结果确定性；引入外部 ANN 索引需要重新评估明文向量落盘风险与规模收益。
2. **全量 `StorageEngine` 接口 Protocol 化与 `MindForge` 门面物理拆分**：本次已完成 core→modules import 清零与 storage 机械 mixin 拆包的装配侧配合；对全部存储方法做静态 Protocol 强约束与门面按能力域物理拆分留待后续，避免影响稳定事务与加密语义。

~~拆分 `storage.py` 物理结构~~（v6.9.28 已完成：968 行外观 + 11 个领域 mixin，304 方法签名 / 71 导出符号不变）与 ~~标准 RRF 主路径融合~~（v6.9.28 `search_broad` / `search_enhanced` 默认 `rrf`，见本 ADR §2.2–2.4；单路 `mf.search` 内仍保留 max-score 融合）已从推迟清单移出。

## 6. 影响与权衡

| 维度 | 收益 | 代价 / 约束 |
|---|---|---|
| 新人理解成本 | `core` 对 `modules` 依赖单点可见、有 AST 守卫防回流 | 需理解「类/函数符号缓存」与「实例缓存」的区别 |
| 兼容性 | 公开方法仅新增带默认值的可选参数；`MemoryConfig` 新字段在末尾；`search_multi` 默认顺序/`strategy_used` 与 `QueryEngine.search` 单路分数契约保持不变 | `search_broad`/`search_enhanced` 默认多路合并改为 RRF（可用 `"legacy"` 或 env 一键回切） |
| 可观测性 | `retrieval_meta` 记录实际融合策略、k 值与各来源名次/贡献 | RRF 模式下 `search_multi` 的 `relevance_score` 是 RRF 分（数值约 0.016–0.05）而非原始相似度 |
| 类型安全 | `mypy.ini` 扩至 10 个核心模块（新增 `lang.py`、`ports.py`、`fusion.py`、`query.py`、`module_defaults.py`）在 mypy 1.14.1 下 0 error | 仍需逐步扩大 `files` 面；`follow_imports=skip` 下跨文件签名一致性靠集成测试补充 |
| 演进性 | 新增业务模块只需在 `module_defaults.py` 注册工厂并在门面经 `_mod(...)` 使用 | 新增白名单文件需同步评审分层边界 |

## 7. 相关文档

- 模块与适配器现状说明：[2027_ROADMAP.md](2027_ROADMAP.md)、[PLUGIN_SDK.md](PLUGIN_SDK.md)
- 加密、rekey 与 `key_generation` 细节：[RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)、[ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)
- 派生数据加密与检索说明：[../SECURITY.md](../SECURITY.md)
