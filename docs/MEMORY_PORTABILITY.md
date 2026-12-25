# 记忆可携带权（Memory Portability）

> 一句话：**把自己在任意 AI 平台上的记忆导出，导入到 MindForge，从此跨工具、跨平台带着自己的记忆走。**

记忆是你生成的数据，不该被锁在某一家产品的服务器里。MindForge 把「导入 → 拥有 → 带走」做成一等公民能力：本地文件、静态加密、随时再导出为开放格式。

## 导入：从其他平台带走记忆

### ChatGPT

1. ChatGPT → Settings → **Data Controls → Export data** → 确认，等邮件，下载 ZIP
2. 一条命令导入（**ZIP 直接吃，不用解压**）：

```bash
MindForge import-chat ~/Downloads/chatgpt_export.zip
```

3. 想先看会发生什么、不动你的库：

```bash
MindForge import-chat chatgpt_export.zip --dry-run
```

### Claude

1. Claude → Settings → **Privacy → Export data**，下载 ZIP
2. 同一条命令：

```bash
MindForge import-chat claude_export.zip
```

### 导入时发生什么

- 自动嗅探平台（ChatGPT mapping 树 / Claude chat_messages 列表，含官方顶层数组与历史包裹变体）
- 用户消息中**第一人称画像信号**（我叫 X / 我住在 X / 我喜欢 X / 我在学 X…）→ HIGH 重要度 + `user_preference` 标签
- 普通用户陈述 → MEDIUM；助手回复不单独成条（防噪音）
- 系统噪音（寒暄/测试/提示词注入样文本）在导入阶段剔除
- 每条记忆带 `source_session: import:<platform>`，来源可追溯
- 护栏：200 MB 上限（ZIP 内成员同限）、ZIP 路径逃逸成员拒绝读取、导入量上限 5000 条、审计记录 `import_chat`

### 其他格式

| 命令 | 用途 |
|------|------|
| `MindForge import <file.json>` | MindForge JSON 导出文件 |
| `MindForge import-md <dir-or-file>` | Markdown 记忆库（Obsidian 兼容 frontmatter） |
| `MindForge import-csv <file.csv>` | CSV |
| `MindForge import-xml <file.xml>` | XML |
| `MindForge import-url <url>` | 从 URL 拉取 |
| `MindForge workspace sync` | 「记忆就是文件」：工作区 .md 双向同步 |

## 拥有：本地一个文件，静态加密

导入后记忆落在本机 SQLite（正文 AES-256-GCM 静态加密），不进任何云端。跨会话、跨工具（CLI / MCP / REST / LangGraph / CrewAI / Claude 适配器）共享同一份记忆。

## 带走：随时导出为开放格式

```bash
MindForge export-md memories.md        # Markdown（通用）
MindForge export-obsidian vault/       # Obsidian vault（frontmatter + 双链）
MindForge export memories.json         # JSON（机器可读，可再导入）
MindForge export-csv memories.csv      # CSV（表格）
MindForge gdpr-erase --force           # 被遗忘权：一键全删（含备份）
```

导出的 JSON 可用 `MindForge import` 原样迁回——**换机器、换库、做备份，记忆跟着你走**。

## 导出物安全边界（重要）

数据库静态加密**不会自动继承到导出的文件**：

- **导出文件是明文**：`export-md`、`export-obsidian`、`export`（JSON）、`export-csv` 写出的都是解密后的明文内容（即便源库开启加密，或加密库中 `MFENC1:` 保护的 `memory_notes` / `memory_evolutions` 文本在导出时已透明解密）。落盘后的 `.md` / `.csv` / `.json` 不含 AES 加密保护，请像保护密码本一样对待。
- **文件权限有平台边界**：程序对导出/密钥类敏感文件尽量设置 `0600`（Unix 生效）；Windows 上通过 `icacls` best-effort 尝试，失败只告警不阻断。共享主机或多人共用的磁盘目录请自行用 NTFS ACL / 加密卷加固。
- **派生元数据与图谱敏感级**：导出 JSON / CSV 可能包含 `tags`、`metadata`、来源 session、时间戳等元数据；知识图谱与审计明细在加密库中也可能是明文派生存储（见 [SECURITY.md](../SECURITY.md) 与 [ADR-001](ADR-001-derived-data-encryption.md)）。上传到第三方网盘、IM 或外部 LLM 之前务必先审查脱敏。
- **备份文件与 `.key` 的关系**：
  - `MindForge backup` 生成的 ZIP 备份默认**内含 `.key` 密钥文件**（成员位于 ZIP 根目录；`include_key=False` 可排除）——拿到含 `.key` 的 ZIP 就具备了离线解密所需的全部密钥材料（口令强度是唯一防线），传输/存放必须按最高敏感级处理。
  - `MindForge db-backup` / Python `create_backup()` 只产出 `.db` 快照，**不含 `.key`**——这类备份离开对应代次的 `.key` 无法解密，但也绝不能因此把 `.key` 与 `.db` 放在同一公开位置。
- **`gdpr-erase` 不覆盖外部导出物**：被遗忘权擦除只清理本库（17 张表）及擦除前自动生成的本机备份，**不会删除你已经导出到外部目录的 Markdown/CSV/JSON、Obsidian vault、外部备份卷或已外发的数据**。

## 诚实边界

- ChatGPT / Claude 的导出内容以**对话消息**为主：MindForge 从中提炼用户画像信号成记忆，不是逐条复刻对方产品内部的 memory 对象（该数据官方导出并不包含）。
- 平台导出格式由对方控制，可能变化；嗅探失败时会明确报「未识别到有效对话」，不会静默导入垃圾。
- 导入是**追加**，不去重：重复执行同一导出包会产生重复记忆。先 `--dry-run`，或导入后用 `MindForge search` 核对。
- ZIP 导入全程内存读取，不解压到磁盘；`conversations.json` 之外的可疑成员（路径逃逸/超限）直接跳过。
