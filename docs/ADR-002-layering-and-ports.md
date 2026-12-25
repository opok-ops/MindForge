# ADR-002：分层边界与渐进式端口收敛

- **状态**：Accepted（渐进式执行中，v6.9.27 起落地第一阶段）
- **制定背景**：v6.9.x 架构复盘（对应 v6.9.27 O10 渐进分层解耦）

---

## 1. 背景与问题

MindForge 对外常被描述为「四层记忆架构（sensory → short-term → long-term → permanent）」。必须明确：**这四层是记忆生命周期/重要性分层（数据语义层），不是代码包的四层目录结构**。

当前仓库真实的 Python 包组织是平铺式的：

- `mindforge/core/mindforge.py`：统一门面 `MindForge`，对外暴露 CRUD、检索、整合、导入导出、rekey、GDPR 等大量方法；内部聚合存储、查询、索引、加密、事件总线、模块懒加载等。
- `mindforge/core/storage.py`：`StorageEngine` 单文件巨型类，承担 SQLite 连接管理、WAL 事务、schema 迁移、备份恢复、GDPR 17 表擦除、向量 blob 读写、密钥文件与 `key_generation` 检查等众多职责。
- `mindforge/modules/`：32 个非 `__init__.py` 的业务功能模块（压缩、冲突、技能、护照、遗忘、预览、图谱、连接器、插件支撑等），平铺放置，不存在 `mindforge/modules/adapters/` 目录。
- `mindforge/adapters/`：5 个非 `__init__.py` 的外部框架适配器（`claude_adapter.py`、`crewai_memory.py`、`generic_api.py`、`langgraph_store.py`、`openclaw_adapter.py`），与 `modules/` 平级。
- `mindforge/api/server.py`（REST）、`mindforge/mcp/server.py`（MCP stdio）、`mindforge/daemon/server.py`（本地 JSON 行守护进程）、`mindforge/cli/main.py`：多个并列入口各自做参数解析、权限/认证与门面调用。

由此产生三个现实问题：

1. **认知错位**：读者容易把「概念四层」当成「代码四层包」，或以为 `modules/` 已按端口-适配器严格隔离。
2. **门面膨胀与函数内懒导入散落**：`MindForge` 各方法中曾散落大量 `from mindforge.modules.xxx import ...` 的函数内懒导入，实例缓存散落在各私有属性里，难以统一测试替换与阅读依赖面。
3. **巨型 `storage.py`**：多类职责集中在一个类中，修改牵一发动全身；但一次性大拆分又会破坏正在运行的加密、rekey、事务与并发语义。

## 2. 决策

采用**渐进式收敛（evolutionary, non-breaking）**，不追求一步到位的大爆炸重构：

### 2.1 明确三层运行时结构 + 外部适配器

```
CLI / MCP(stdio) / REST / daemon / Python 入口
              │  （只做协议解析、认证授权、参数校验、序列化）
              ▼
        Facade：MindForge（mindforge/core/mindforge.py）
              │  ├─ 经 ModuleRegistry（惰性工厂注册表）装配 modules 能力
              │  ├─ 经 ports.py 静态 Protocol 约束核心依赖面（类型层）
              │  └─ 调用检索/索引/加密/存储引擎
              ▼
   StorageEngine / QueryEngine / IndexEngine / 加密与密钥管理
              │
              ▼
   SQLite 单文件（WAL + FTS5）+ 密钥文件（.key）+ 外部可选服务（embedding/LLM/Webhook）
```

- 外部框架接入（LangGraph、CrewAI、Claude Code、OpenClaw、通用 HTTP）统一归口 `mindforge/adapters/`；业务子能力归口 `mindforge/modules/`。
- 协议层（REST/MCP/daemon）不直接写 SQL、不自行实现加密，统一经门面/受控引擎接口访问数据。

### 2.2 `ModuleRegistry`：轻量惰性装配（已落地于 v6.9.27 O10）

`mindforge/core/mindforge.py` 中的 `ModuleRegistry` 负责把原先散落的函数内模块导入收口为「显式 `register(name, factory)` + `get(name)` 惰性实例化并缓存」：

- 首次 `get(name)` 才执行 factory（import + 构造），未访问的模块不付启动成本；
- 实例按名称缓存复用，线程安全由内部 `threading.RLock()` 保护；
- 提供 `reset(name=None)` 便于测试隔离与状态重置；
- **不引入第三方 DI 框架依赖，不改变任何公开方法签名**。

### 2.3 `mindforge/core/ports.py`：静态 `Protocol` 端口契约（v6.9.27 起步范围）

v6.9.27 新增的 `mindforge/core/ports.py` 提供以下最小静态类型契约：

- `StoragePort`（`db_path`、`add_memory`、`get_memory`、`list_memories`、`count_memories`、`close` 等最小存储能力面）
- `IndexPort`（`index_memory` / `remove_memory`）
- `PluginRegistryPort`（`loaded` / `errors` / `expansion_vocab`）
- `EventBusPort`（`subscribe` / `publish`）

**关键边界（如实声明，不夸大解耦程度）**：

1. 这些 `Protocol` **仅供 mypy/pyright 静态类型检查与阅读边界参考**：
   - **不加 `@runtime_checkable`，不做运行时 `isinstance()` 强制断言**；
   - 运行时仍按 Python 鸭子类型传参，`StorageEngine` 等既有类无需为了对齐 Protocol 而改动方法签名；
   - `ports.py` **不反向 import 任何重业务模块**（只依赖 `typing`），因此任何模块均可安全引用而无循环导入风险。
2. 目前收敛进 `ModuleRegistry` 的是部分常用 `modules.*` 懒加载能力（如压缩、自适应上下文、事件总线等），**并非 `modules/` 下全部 32 个模块都已改走注册表**。剩余部分按「改动到该路径时顺带收口」的原则逐步迁移。
3. `ports.py` 当前覆盖的是最小核心面，尚未囊括 `StorageEngine` 的全部公共方法（如 rekey、GDPR、迁移等仍直接经 `StorageEngine`/`MindForge` 暴露）。

## 3. 部署与并发契约：单库单写进程

无论代码如何分层，**底层物理约束不变**：

- **一个 SQLite 数据库文件，同一时刻只应有一个持有写锁的活跃服务进程**（例如一个 MCP 进程或一个 REST/daemon 进程），其他读取方应通过该进程暴露的 API 访问，而不是多进程各自直接打开同一 `.db` 高并发写入。
- 多实例同时打开同一加密库还有密钥一致性约束：`rekey` 会递增 `mindforge_meta.key_generation`；其他已打开实例在下一次写操作或 rekey 前会检测到代数不一致并抛出 `SecurityError("密钥已被其他进程轮换…")`——这是有意的防误写保护，不是可忽略警告。处理方法：关闭旧实例并重新打开（加密库重新 `init_with_password`）。
- SQLite 的 WAL 与文件锁能防部分文件损坏，但不能替代单写者部署纪律，也不能消除长事务导致的 `database is locked`。

## 4. 明确推迟到 v7.x 的事项

以下项目经评估**不在 v6.9.x 内承诺**，避免为架构整洁牺牲稳定检索与存储行为：

1. **拆分巨型 `storage.py` 为多个独立存储类**：加密列/明文列迁移、`MFENC1:` 历史明文兼容、rekey 单事务原子性、`key_generation` 与在线备份深度耦合，必须设计完备的兼容测试矩阵后再动；v6.9.x 仅做辅助函数/纯函数的适度外提。
2. **标准 RRF（Reciprocal Rank Fusion）替换当前融合策略**：当前默认融合是逐路 max-score 融合（权重为小样本调参、非标准 RRF），改变融合公式会直接影响已公布的 LoCoMo 检索召回基线，须在独立 A/B 基准验证后才允许切换。
3. **引入 ANN（近似最近邻）向量索引**：加密库向量以 v2 `MFv2` 加密 blob 存储、检索走确定性暴力扫描以保证密文安全与结果确定性；引入外部 ANN 索引需要重新评估明文向量落盘风险与十亿/百万级规模收益，单机 10^5 规模当前暴力扫描不是首要瓶颈。

## 5. 影响与权衡

| 维度 | 收益 | 代价 / 约束 |
|---|---|---|
| 新人理解成本 | 端口、适配器、门面职责边界清晰；明确概念四层 ≠ 目录四层 | 仍需理解 `ModuleRegistry` 惰性加载与 `ports.py` 静态类型定位 |
| 兼容性 | 公开 API 签名不变、无第三方 DI 依赖、无运行时强制断言 | 类型检查不能替代运行时契约测试，仍需 pytest 守住行为 |
| 风险 | 避免一次性重写 `storage.py` 引发加密/事务回归 | `storage.py` 体量与门面方法数在短期内仍然偏大，属已知技术债 |
| 演进性 | 新模块默认通过 `ModuleRegistry` 注册并可声明 `Protocol` 依赖 | 迁移是渐进过程，文档与测试须同步更新 |

## 6. 相关文档

- 模块与适配器现状说明：[2027_ROADMAP.md](2027_ROADMAP.md)（模块计数口径）、[PLUGIN_SDK.md](PLUGIN_SDK.md)（插件加载契约）
- 加密、rekey 与 `key_generation` 细节：[RUNBOOK_KEY_RECOVERY.md](RUNBOOK_KEY_RECOVERY.md)、[ADR-001-derived-data-encryption.md](ADR-001-derived-data-encryption.md)
- 派生数据加密与检索融合现状：[../SECURITY.md](../SECURITY.md)
