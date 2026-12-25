# MindForge 插件 SDK（v1）

> v6.9.25 落地；v6.9.27 更新加载时机与安全契约。生态初步版：先立契约与安全边界，再扩钩子面。
> （历史说明：项目早期内部代号 `Memrizon` 曾在部分旧注释中出现，v6.9.27 代码 docstring 已统一清理为 **MindForge**；正式产品与包名为 **MindForge / `mindforge-memory`**。）

## 一个插件是什么

一个目录，两件东西：

```
my-pack/
├── manifest.json     # 声明：名称 / 版本 / API 版本 / 描述 / 入口
└── plugin.py         # 入口：定义 setup(ctx)，宿主加载时调用一次
```

manifest.json 示例：

```json
{
  "name": "my-pack",
  "version": "0.1.0",
  "api_version": 1,
  "description": "一句话说清这个插件做什么",
  "entry": "plugin.py",
  "author": ""
}
```

`name` 规则：`^[a-z0-9][a-z0-9_-]{1,63}$`（小写字母或数字开头，2–64 字符）。
`api_version` 当前只接受 `1`；宿主升级大版本时会拒绝旧插件而不是静默错载。

## setup(ctx) 能做什么（v1 钩子面）

| 能力 | 签名 | 作用 |
|---|---|---|
| 词表注入 | `ctx.add_synonym(term, [同义词])` | 注入检索查询扩展（QueryExpander），检索时自动换说法召回 |
| 缩写注入 | `ctx.add_abbr(缩写, 全称)` | 查询里出现缩写时还原成全称参与扩展 |
| 事件订阅 | `ctx.subscribe(event, callback)` | 挂 EventBus（`memory_updated` / `memory_deleted` 等宿主实际发布的事件） |
| 日志 | `ctx.log(msg)` | 进插件加载报告（`MindForge plugin info` 可见），不落审计 |

词表注入是 v1 的主打钩子：官方内置插件 `zh-business-pack`（25 组业务同义词
+ 8 条业务缩写）就是用它实现的——core 词表保持精简通用，领域词包走插件。

## 命令

```
MindForge plugin list                     # 列出内置 + 用户插件（坏的标原因，不崩）
MindForge plugin info <name>              # 详情：注入了多少词、挂了几个钩子
MindForge plugin create <name>            # 生成脚手架到 ./plugins/<name>/
MindForge plugin install <dir>            # 校验 manifest 合法后复制进用户插件目录
MindForge plugin uninstall <name>         # 卸载用户插件（内置插件不可卸载）
MindForge plugin search <关键词>          # 查 registry（随包分发的目录）
```

用户插件目录：`~/.mindforge/plugins/`（全小写 `.mindforge`），可用环境变量 `MINDFORGE_PLUGINS_DIR`
覆盖（多实例 / 测试隔离）。
> 注意大小写区分：插件目录默认是 **`~/.mindforge/plugins/`**（小写），而默认数据库目录是 **`~/.MindForge/data/store/memory.db`**（大写 M）。两者是不同目录，不要混用。

## 加载时机与运行期重载（v6.9.27 O7/O22）

- **初始化阶段加载一次**：插件在 `MindForge` 引擎初始化时（普通库在构造函数末尾；加密库在 `init_with_password()` 解锁成功后且尚未加载时）通过 `MindForge.load_plugins()` 自动加载并缓存词表。
  - 自动加载开关：环境变量 **`MINDFORGE_PLUGIN_AUTOLOAD`**（`0/false/no/off` 关闭，`1/true/yes/on` 开启）优先于配置项 **`config.auto_load_plugins`**（默认 `True`）。
- **检索热路径不执行代码**：搜索时只读内存中已缓存的同义词/缩写词表，**不再在首次检索热路径隐式 `exec_module`**。
- **运行期安装或修改插件后**：已打开的引擎实例不会自动重读磁盘，需调用 `m.load_plugins(force=True)` 显式强制重载，或**重启宿主进程**。`load_plugins()` 默认幂等（已有加载结果且未传 `force=True` 时直接复用缓存）。
- **事件订阅副作用**：`ctx.subscribe` 会挂到 EventBus；强制重载或多次加载第三方插件前，确认插件 `setup()` 幂等，避免重复订阅回调。

## 安全面（如实告知）

- **插件是可信代码**：加载即执行 Python 代码，**没有沙箱、不隔离文件系统/网络/环境变量权限**。这与 VS Code / pytest 等 Python 插件体系相同。防线是：
  - **manifest 契约校验**：缺字段 / `api_version` 不符（当前只接受 `1`）/ 入口缺失或不符（`entry` 须为存在的普通文件）/ `name` 正则不符 → 拒绝加载；
  - **目录白名单**：只发现内置 `builtin/` 与用户插件目录（及显式 `extra_dirs`），其余路径不碰；
  - **安装包安全检查（v6.9.27 代码已落地，`install_plugin`）**：
    - **严格拒绝一切符号链接**：源目录本身若是 symlink 直接拒绝；遍历源目录时任何子目录或文件为 symlink 也一律拒绝（修正了 `shutil.copytree(symlinks=False)` 默认是「跟随并复制链接内容」而非拒绝链接的陷阱）；非普通文件（如设备/FIFO）同样拒绝；
    - **体积与条目上限**：默认包总体积 **`max_bytes = 20 MB`（`20 * 1024 * 1024` 字节）**、文件数 **`max_files = 200`**（超出即抛 `ValueError`；Python API 可用关键字参数调整，CLI 使用默认上限）；
    - 预检全部通过后才执行 `copytree`，目标插件目录已存在时拒绝覆盖（先 `uninstall` 再装）；
    - 安装路径仍过 CLI 路径校验体系（防路径遍历）。
  - **有界隔离**：单个插件加载/执行异常被捕获并记入 `errors`（`plugin list` / `load_plugins` 报告可见），不崩宿主进程与其余插件。
- **远程安装 v1 不做**：拉取远程代码执行风险明确大于收益，registry 只做目录检索。远程安装如做，会先立签名/哈希校验契约。

## 发布你的插件（初步流程）

1. `MindForge plugin create my-pack` → 改 `plugin.py`
2. 本地验证：`MindForge plugin install ./plugins/my-pack` → `plugin info my-pack`
3. 检索效果验证：注入词后问一个「换说法」的查询，确认能召回
4. 提 PR 到本仓库：`mindforge/plugins/registry.json` 加一行 +（可选）作为
   官方词包进 `mindforge/plugins/builtin/`

## 诚实边界

- 词表注入改善的是**词面检索的换说法召回**（见 `scripts/eval_zh_semantic.py`
  的评测口径），不是语义向量——子词泛化、跨领域迁移仍要靠 embeddings 后端。
- EventBus 钩子 v1 只有订阅，没有「修改检索结果」类钩子（rerank 后处理等
  留给后续版本，先观察生态需要什么再开）。
