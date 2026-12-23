# Memrizon 插件 SDK（v1）

> v6.9.25 落地。生态初步版：先立契约与安全边界，再扩钩子面。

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

用户插件目录：`~/.mindforge/plugins/`，可用环境变量 `MINDFORGE_PLUGINS_DIR`
覆盖（多实例 / 测试隔离）。

## 安全面（如实告知）

- **插件是可信代码**：加载即执行，没有沙箱。这与 VS Code / pytest 等一切
  Python 插件体系相同。防线是：
  - manifest 契约校验：缺字段 / api_version 不符 / 入口不符 → 拒绝加载；
  - 目录白名单：只发现内置 `builtin/` 与用户插件目录，其余路径不碰；
  - 有界隔离：单个插件加载失败记录原因并跳过，不影响主进程与其余插件；
  - 安装路径过 CLI 路径校验体系（防路径遍历 / symlink）。
- **远程安装 v1 不做**：拉取远程代码执行风险明确大于收益，registry 只做
  目录检索。远程安装如做，会先立签名/哈希校验契约。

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
