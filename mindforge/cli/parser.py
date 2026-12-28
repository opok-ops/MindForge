"""CLI argparse 解析器构造（7.0.1 从 ``mindforge/cli/main.py`` 纯内部拆分）。

公开命令、子命令、参数选项、默认值与 help 文案 100% 保持不变；本模块只负责
构建并返回 ``argparse.ArgumentParser``，参数解析后的分发仍由 ``cli.main`` 完成。
"""

import argparse

from mindforge.core.version import __version__


def build_parser():
    """构建主 CLI 参数解析器（257 个子命令，签名/结构与 7.0.0 完全一致）。"""
    from mindforge.cli.main import (
        _non_negative_int,
        _port_int,
        _positive_int,
    )

    parser = argparse.ArgumentParser(
        prog="mindforge",
        description=f"MindForge v{__version__} - AI Agent 终身记忆系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version", "-v", action="version", version=f"MindForge v{__version__}"
    )
    parser.add_argument(
        "--install-completion",
        dest="install_completion",
        choices=["bash", "zsh", "fish"],
        help="安装 Shell 自动补全（v5.4.6 新增，支持 bash/zsh/fish）",
    )

    # v5.6.5 P2 #18：默认 None，解析后由 core.paths 统一为跨 cwd 稳定的
    # 用户级路径（~/.MindForge/data/store/memory.db），与 MCP 入口一致；
    # 仍可用 --db-path 或 MINDFORGE_DB_PATH 覆盖。
    parser.add_argument("--db-path", default=None, help="数据库路径")
    # v6.7.4：默认 None 交给 MemoryConfig 锚定 db 同目录（旧默认
    # "./data/.key" 依赖 cwd，见 CHANGELOG v6.7.4 环境事故）
    parser.add_argument("--key-file", default=None, help="密钥文件路径（默认与数据库同目录）")
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="JSON 格式输出（供插件/脚本集成使用）",
    )

    sub = parser.add_subparsers(dest="command", required=False)

    # 共享 --json 参数（统一 dest=json_output，所有子命令复用）
    # default=SUPPRESS：子 parser 未显式指定 --json 时不覆盖主 parser 已解析的值
    # （Python 3.13+ subparser 解析会重置 namespace，必须用 SUPPRESS 才能保留前置值）
    json_parser = argparse.ArgumentParser(add_help=False)
    json_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        default=argparse.SUPPRESS,
        help="JSON 格式输出（供插件/脚本集成使用）",
    )

    p_init = sub.add_parser("init", help="初始化 MindForge")
    p_init.add_argument(
        "--no-encrypt", action="store_true", help="不启用加密（CI/自动化场景）"
    )
    p_init.add_argument(
        "--password", default=None, help="直接指定密码（非交互式，CI/脚本场景）"
    )

    sub.add_parser(
        "demo",
        help="60 秒跨会话记忆验证：临时库两个独立进程，教一次→关掉→新进程召回",
    )

    p_add = sub.add_parser("add", help="添加记忆", parents=[json_parser])
    p_add.add_argument("content", help="记忆内容")
    p_add.add_argument("--category", "-c", help="分类")
    p_add.add_argument("--tags", "-t", nargs="+", help="标签")
    p_add.add_argument(
        "--privacy",
        "-p",
        default="INTERNAL",
        choices=["PUBLIC", "INTERNAL", "PRIVATE", "STRICT"],
        type=str.upper,
        help="隐私等级",
    )
    p_add.add_argument(
        "--importance",
        "-i",
        default="MEDIUM",
        choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="重要性",
    )
    p_add.add_argument(
        "--layer",
        "-l",
        default="short_term",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="记忆层级",
    )
    p_add.add_argument(
        "--type",
        default="text",
        choices=["text", "image", "audio", "code", "structured"],
        help="记忆类型",
    )
    # v5.7.x fix: --session 默认空串，与 p_search / Python API 默认身份一致。
    # 此前默认 "cli"，而 search 默认 session_id=""，INTERNAL 隐私校验
    # (source_session == session_id) 不通过，CLI add 后 search 返回 0。
    p_add.add_argument(
        "--session",
        default="",
        help="会话 ID（默认空，与 search/Python API 默认身份一致）",
    )
    p_add.add_argument("--agent", default="cli", help="Agent ID")
    p_add.add_argument("--star", action="store_true", help="添加后直接收藏")
    p_add.add_argument(
        "--valid-from",
        type=float,
        default=0.0,
        help="事实有效起始时间（Unix 秒，v5.7.6 bi-temporal；0=无边界）",
    )
    p_add.add_argument(
        "--valid-to",
        type=float,
        default=0.0,
        help="事实有效截止时间（Unix 秒，v5.7.6 bi-temporal；0=无边界/仍有效）",
    )

    p_search = sub.add_parser("search", help="搜索记忆", parents=[json_parser])
    p_search.add_argument("query", help="搜索查询")
    p_search.add_argument("--limit", type=_positive_int, default=10, help="最大结果数")
    p_search.add_argument("--category", "-c", help="分类筛选")
    p_search.add_argument("--agent", default="", help="Agent ID")
    p_search.add_argument("--session", default="", help="会话 ID")
    p_search.add_argument(
        "--no-embedding",
        action="store_true",
        help="禁用向量检索，降级为 TF-IDF + Fuzzy 搜索（v5.4.5）",
    )
    p_search.add_argument(
        "--explain",
        action="store_true",
        help="显示每条结果的得分分解（v6.3.0：各召回路分数与胜出路径）",
    )

    p_list = sub.add_parser("list", help="列出记忆")
    p_list.add_argument("--category", "-c", help="分类筛选")
    p_list.add_argument("--layer", "-l", help="层级筛选")
    p_list.add_argument(
        "--starred", action="store_true", default=None, help="只显示已收藏"
    )
    p_list.add_argument(
        "--unstarred", action="store_true", default=None, help="只显示未收藏"
    )
    p_list.add_argument("--after", help="创建时间之后 (YYYY-MM-DD 或 ISO 格式)")
    p_list.add_argument("--before", help="创建时间之前 (YYYY-MM-DD 或 ISO 格式)")
    p_list.add_argument("--limit", type=_positive_int, default=50, help="数量限制")
    p_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")
    p_list.add_argument(
        "--sort",
        "-s",
        default="created_at",
        choices=[
            "created_at",
            "updated_at",
            "last_accessed_at",
            "access_count",
            "strength",
            "forgetting_score",
        ],
        help="排序字段（v5.1.4 新增）",
    )
    p_list.add_argument(
        "--order",
        "-o",
        default="desc",
        choices=["asc", "desc"],
        help="排序顺序（v5.1.4 新增）",
    )

    p_get = sub.add_parser("get", help="获取单条记忆（v5.1.1 补全）")
    p_get.add_argument("id", help="记忆 ID")
    p_get.add_argument("--agent", default="cli", help="Agent ID")
    p_get.add_argument("--session", default="cli", help="会话 ID")

    p_update = sub.add_parser("update", help="更新记忆（v5.1.1 补全）")
    p_update.add_argument("id", help="记忆 ID")
    p_update.add_argument("--content", help="新的记忆内容")
    p_update.add_argument("--category", "-c", help="新的分类")
    p_update.add_argument("--tags", "-t", nargs="+", help="新的标签")
    p_update.add_argument(
        "--privacy",
        "-p",
        choices=["PUBLIC", "INTERNAL", "PRIVATE", "STRICT"],
        type=str.upper,
        help="隐私等级",
    )
    p_update.add_argument(
        "--importance",
        "-i",
        choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="重要性",
    )
    p_update.add_argument(
        "--layer",
        "-l",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="记忆层级",
    )
    p_update.add_argument("--star", action="store_true", help="设为收藏")
    p_update.add_argument("--unstar", action="store_true", help="取消收藏")
    p_update.add_argument("--agent", default="cli", help="Agent ID")
    p_update.add_argument("--session", default="cli", help="会话 ID")
    p_update.add_argument(
        "--valid-from",
        type=float,
        help="事实有效起始时间（Unix 秒，v5.7.6 bi-temporal）",
    )
    p_update.add_argument(
        "--valid-to",
        type=float,
        help="事实有效截止时间（Unix 秒，v5.7.6 bi-temporal）",
    )

    p_supersede = sub.add_parser(
        "supersede",
        help="事实取代：关闭旧事实窗口并创建新事实（v5.7.6 新增）",
        parents=[json_parser],
    )
    p_supersede.add_argument("id", help="要取代的旧记忆 ID")
    p_supersede.add_argument("content", help="新事实内容")
    p_supersede.add_argument("--category", "-c", help="新分类（默认继承旧事实）")
    p_supersede.add_argument("--tags", "-t", nargs="+", help="新标签（默认继承旧事实）")
    p_supersede.add_argument(
        "--privacy",
        "-p",
        choices=["PUBLIC", "INTERNAL", "PRIVATE", "STRICT"],
        type=str.upper,
        help="隐私等级（默认继承旧事实）",
    )
    p_supersede.add_argument(
        "--importance",
        "-i",
        choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="重要性（默认继承旧事实）",
    )
    p_supersede.add_argument(
        "--layer",
        "-l",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="层级（默认继承旧事实）",
    )
    p_supersede.add_argument(
        "--valid-from",
        type=float,
        default=None,
        help="新事实有效起始时间（Unix 秒，默认=当前时间）",
    )
    p_supersede.add_argument("--agent", default="cli", help="Agent ID")
    p_supersede.add_argument("--session", default="", help="会话 ID")

    p_valid_at = sub.add_parser(
        "valid-at", help="按事实有效时间查询（v5.7.6 新增）", parents=[json_parser]
    )
    p_valid_at.add_argument(
        "--ts", type=float, default=None, help="Unix 时间戳（默认=当前时间）"
    )
    p_valid_at.add_argument("--category", "-c", help="分类筛选")
    p_valid_at.add_argument("--limit", type=_positive_int, default=50, help="数量限制")
    p_valid_at.add_argument("--agent", default="", help="Agent ID")
    p_valid_at.add_argument("--session", default="", help="会话 ID")

    sub.add_parser(
        "gdpr-report", help="GDPR 数据合规报告（v5.7.6 新增）", parents=[json_parser]
    )
    sub.add_parser(
        "privacy-report",
        help="隐私健康体检（隐私等级分布/审计事件/加密状态，v5.9.2 新增）",
        parents=[json_parser],
    )
    p_export_graph = sub.add_parser(
        "export-graph",
        help="导出知识图谱 JSON（不含记忆明文，v5.9.2 新增；支持隐私过滤）",
        parents=[json_parser],
    )
    p_export_graph.add_argument(
        "--output", default="", help="输出文件路径（缺省打印到 stdout）"
    )
    p_export_graph.add_argument(
        "--privacy", default="INTERNAL",
        choices=["PUBLIC", "INTERNAL", "PRIVATE", "STRICT"],
        type=str.upper,
        help="允许导出的最高隐私等级（v5.9.3，默认 INTERNAL："
             "STRICT/PRIVATE 来源的结构不导出）",
    )
    p_gdpr_export_all = sub.add_parser(
        "gdpr-export-all",
        help="导出全部个人数据（数据可携权，v5.7.6 新增）",
    )
    p_gdpr_export_all.add_argument("output", help="导出 JSON 文件路径")
    p_gdpr_erase = sub.add_parser(
        "gdpr-erase",
        help="删除权：永久擦除全部个人数据（v5.7.6 新增，不可逆）",
    )
    p_gdpr_erase.add_argument("--force", action="store_true", help="确认执行（不可逆）")
    p_gdpr_erase.add_argument(
        "--no-backup", action="store_true", help="跳过擦除前自动备份"
    )

    p_agent_pin = sub.add_parser(
        "agent-pin", help="Agent 标记关键记忆：置顶冻结衰减（v5.7.7 新增）"
    )
    p_agent_pin.add_argument("id", help="记忆 ID")
    p_agent_pin.add_argument(
        "--importance", choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="提升重要度（可选）"
    )
    p_agent_pin.add_argument("--agent", default="cli", help="Agent ID")
    p_agent_pin.add_argument("--session", default="cli", help="会话 ID")

    p_agent_forget = sub.add_parser(
        "memory-forget", help="Agent 自主遗忘：软删除移入回收站（v5.7.7 新增）"
    )
    p_agent_forget.add_argument("id", help="记忆 ID")
    p_agent_forget.add_argument("--reason", default="", help="遗忘原因（写入审计）")
    p_agent_forget.add_argument("--agent", default="cli", help="Agent ID")
    p_agent_forget.add_argument("--session", default="cli", help="会话 ID")

    p_agent_decay_boost = sub.add_parser(
        "memory-decay-boost", help="Agent 标记不再重要：加速遗忘（v5.7.7 新增）"
    )
    p_agent_decay_boost.add_argument("id", help="记忆 ID")
    p_agent_decay_boost.add_argument(
        "amount", type=float, nargs="?", default=1.0,
        help="遗忘分增量（封顶 10）"
    )
    p_agent_decay_boost.add_argument("--agent", default="cli", help="Agent ID")
    p_agent_decay_boost.add_argument("--session", default="cli", help="会话 ID")

    sub.add_parser(
        "connector-list", help="列出可用数据连接器（v5.7.7 新增）"
    )

    p_connector_ingest = sub.add_parser(
        "connector-ingest",
        help="通过连接器导入数据（v5.7.7 新增）",
        parents=[json_parser],
    )
    p_connector_ingest.add_argument(
        "connector", help="连接器名称（json/csv/markdown/file/url）"
    )
    p_connector_ingest.add_argument("source", help="数据源（文件路径或 URL）")
    p_connector_ingest.add_argument("--category", default=None, help="导入分类")
    p_connector_ingest.add_argument(
        "--source-agent", default="connector", help="来源 Agent 标记"
    )

    p_conflict_reconcile = sub.add_parser(
        "conflict-reconcile",
        help="冲突自动调和（Bi-temporal，v5.7.7 新增）",
        parents=[json_parser],
    )
    p_conflict_reconcile.add_argument(
        "--dry-run", action="store_true", help="仅报告不执行"
    )
    p_conflict_reconcile.add_argument(
        "--id", action="append", help="限定记忆 ID（可多次）"
    )

    p_delete = sub.add_parser(
        "delete", help="删除记忆（v5.1.1 补全）", parents=[json_parser]
    )
    p_delete.add_argument("id", help="记忆 ID")
    p_delete.add_argument("--hard", action="store_true", help="彻底删除（不可恢复）")
    p_delete.add_argument("--force", action="store_true", help="确认删除")
    p_delete.add_argument("--agent", default="cli", help="Agent ID")
    p_delete.add_argument("--session", default="cli", help="会话 ID")

    p_audit = sub.add_parser("audit", help="查看审计日志（v5.1.1 补全）")
    p_audit.add_argument("--id", help="限定记忆 ID")
    p_audit.add_argument("--actor", help="限定操作者")
    p_audit.add_argument("--limit", type=_positive_int, default=100, help="数量限制")

    p_recent = sub.add_parser("recent", help="最近添加的记忆（v5.1.1 新增）")
    p_recent.add_argument("--hours", type=_positive_int, default=24, help="最近 N 小时，默认 24")
    p_recent.add_argument("--limit", type=_positive_int, default=20, help="数量限制")
    p_recent.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_trash = sub.add_parser("trash", help="查看回收站（v5.1.1 新增）")
    p_trash.add_argument("--limit", type=_positive_int, default=50, help="数量限制")
    p_trash.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_restore = sub.add_parser("restore", help="从回收站恢复记忆（v5.1.1 新增）")
    p_restore.add_argument("id", help="记忆 ID")
    p_restore.add_argument("--agent", default="cli", help="Agent ID")
    p_restore.add_argument("--session", default="cli", help="会话 ID")

    p_stats = sub.add_parser("stats", help="统计信息", parents=[json_parser])
    p_stats.add_argument(
        "--detailed", action="store_true", help="显示详细统计（v5.1.4 新增）"
    )

    # v6.3.5：记忆压缩与自适应检索
    p_compress = sub.add_parser(
        "compress", help="自动压缩相似记忆簇（v6.3.5）", parents=[json_parser]
    )
    p_compress.add_argument("--threshold", type=float, default=0.75,
                            help="相似度阈值（默认 0.75；TF-IDF 为字面相似，"
                                 "中文同义改写建议 0.30-0.45，语义相似需装 "
                                 "sentence-transformers）")
    p_compress.add_argument("--dry-run", action="store_true",
                            help="只报告将压缩的簇，不写入")
    p_compress.add_argument("--category", help="限定类别")
    p_compress.add_argument("--min-cluster-size", type=_positive_int, default=3,
                            help="最小簇大小（默认 3）")

    sub.add_parser(
        "compress-list", help="列出全部压缩簇（v6.3.5）", parents=[json_parser]
    )

    p_decompress = sub.add_parser(
        "decompress", help="解压压缩簇：源恢复独立召回（v6.3.5）"
    )
    p_decompress.add_argument("cluster_id", help="压缩簇 ID（compress-list 可查）")

    p_adaptive = sub.add_parser(
        "adaptive-search", help="自适应检索（v6.3.5）", parents=[json_parser]
    )
    p_adaptive.add_argument("query", help="搜索查询")
    p_adaptive.add_argument("--session", default="cli", help="会话 ID")
    p_adaptive.add_argument("--limit", type=_positive_int, default=10, help="最大结果数")

    p_daemon = sub.add_parser(
        "daemon", help="常驻守护进程：行式 JSON over stdio，毫秒级调用（v6.4.0）"
    )
    p_daemon.add_argument("--agent", default="daemon", help="默认 Agent ID（写入类命令缺省值）")

    p_star = sub.add_parser("star", help="收藏记忆")
    p_star.add_argument("id", help="记忆 ID")
    p_star.add_argument("--agent", default="cli", help="Agent ID")
    p_star.add_argument("--session", default="cli", help="会话 ID")

    p_unstar = sub.add_parser("unstar", help="取消收藏")
    p_unstar.add_argument("id", help="记忆 ID")
    p_unstar.add_argument("--agent", default="cli", help="Agent ID")
    p_unstar.add_argument("--session", default="cli", help="会话 ID")

    p_batch_delete = sub.add_parser("batch-delete", help="批量删除记忆")
    p_batch_delete.add_argument("--category", "-c", help="按分类删除")
    p_batch_delete.add_argument("--layer", "-l", help="按层级删除")
    p_batch_delete.add_argument(
        "--starred", action="store_true", default=None, help="只删除已收藏的"
    )
    p_batch_delete.add_argument(
        "--unstarred", action="store_true", default=None, help="只删除未收藏的"
    )
    p_batch_delete.add_argument("--after", help="删除此时间之后的")
    p_batch_delete.add_argument("--before", help="删除此时间之前的")
    p_batch_delete.add_argument(
        "--hard", action="store_true", help="彻底删除（不可恢复）"
    )
    p_batch_delete.add_argument(
        "--force", action="store_true", help="确认删除（不加则只预览）"
    )
    p_batch_delete.add_argument("--agent", default="cli", help="Agent ID")
    p_batch_delete.add_argument("--session", default="cli", help="会话 ID")

    p_tag_search = sub.add_parser("tag-search", help="按标签搜索记忆")
    p_tag_search.add_argument("tag", help="标签名称")
    p_tag_search.add_argument("--category", "-c", help="分类筛选")
    p_tag_search.add_argument("--layer", "-l", help="层级筛选")
    p_tag_search.add_argument("--limit", type=_positive_int, default=50, help="数量限制")
    p_tag_search.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_dedup = sub.add_parser("deduplicate", help="记忆去重（v5.0.4 新增）")
    p_dedup.add_argument("--category", "-c", help="限定分类")
    p_dedup.add_argument(
        "--threshold", type=float, default=0.95, help="相似度阈值 (0-1)，默认 0.95"
    )
    p_dedup.add_argument(
        "--execute", action="store_true", help="实际执行删除（不加则默认试运行）"
    )
    p_dedup.add_argument("--verbose", "-v", action="store_true", help="显示详细信息")
    p_dedup.add_argument("--agent", default="cli", help="Agent ID")
    p_dedup.add_argument("--session", default="cli", help="会话 ID")

    p_export_md = sub.add_parser("export-md", help="导出为 Markdown（v5.0.4 新增）")
    p_export_md.add_argument(
        "--output", "-o", default="./data/memory.md", help="输出文件路径"
    )
    p_export_md.add_argument("--category", "-c", help="按分类筛选")
    p_export_md.add_argument("--layer", "-l", help="按层级筛选")
    p_export_md.add_argument("--starred", action="store_true", help="仅导出收藏的记忆")

    p_health = sub.add_parser(
        "health", help="数据库健康检查（v5.0.5 新增）", parents=[json_parser]
    )
    p_health.add_argument(
        "--dashboard",
        action="store_true",
        help="输出记忆健康仪表盘 JSON 报告（v5.4.6 新增）",
    )
    p_health.add_argument(
        "--html",
        action="store_true",
        help="仪表盘输出为 HTML 格式（配合 --dashboard 使用）",
    )

    p_summarize = sub.add_parser("summarize", help="记忆摘要（v5.0.5 新增）")
    p_summarize.add_argument("--category", "-c", help="限定分类")
    p_summarize.add_argument(
        "--group-by",
        "-g",
        default="category",
        choices=["category", "layer", "importance", "privacy"],
        help="分组维度（默认 category）",
    )

    sub.add_parser(
        "vacuum", help="重建 FTS 索引 + 数据库优化（v5.0.6 新增）"
    )

    p_rekey = sub.add_parser(
        "rekey",
        help="更换加密密钥 / 升级 KDF 参数（v5.6.0 新增）",
        description="安全更换加密密码或升级 PBKDF2 迭代次数（60k→600k）。所有加密记忆会被重加密，操作在事务中执行，失败自动回滚。",
    )
    p_rekey.add_argument("--old-password", help="旧密码（不传则交互输入）")
    p_rekey.add_argument("--new-password", help="新密码（不传则交互输入）")
    p_rekey.add_argument(
        "--iterations",
        type=_positive_int,
        default=None,
        help="新的 PBKDF2 迭代次数（默认使用当前推荐值 600,000）",
    )
    p_rekey.add_argument(
        "--upgrade-only",
        action="store_true",
        help="仅升级 KDF 参数，密码不变（new-password 可省略）",
    )
    p_rekey.add_argument(
        "--yes", action="store_true", help="跳过确认提示（脚本模式用）"
    )

    p_backup = sub.add_parser(
        "backup",
        help="创建记忆库完整备份（v5.6.0 新增）",
        description="打包数据库、密钥文件和配置为单个 ZIP 归档，用于灾备恢复或跨机器迁移。与 export-md 不同，备份是二进制级完整快照。",
        parents=[json_parser],
    )
    p_backup.add_argument(
        "--output", "-o", help="输出 ZIP 路径（默认在 data/ 目录生成带时间戳的文件名）"
    )
    p_backup.add_argument(
        "--keep",
        type=int,
        default=None,
        help="备份成功后自动轮转保留最新 N 份同目录备份（须 ≥1；未指定时可用 MINDFORGE_BACKUP_KEEP 控制）",
    )

    p_key_recovery = sub.add_parser(
        "key-recovery",
        help="加密恢复密钥托管与口令重置（v6.9.28 新增，口令丢失应急恢复）",
        description=(
            "管理加密口令恢复密钥（escrow）：\n"
            "  create          用当前口令为密钥文件创建恢复托管，恢复密钥仅显示一次\n"
            "                  （托管文件已存在时需 --force 或 --yes 确认覆盖，否则拒绝）\n"
            "  reset-password  凭恢复密钥在忘记旧口令时重置新口令（非交互必须 --yes）\n"
            "最安全方式是交互式 TTY 下用 getpass 隐藏输入口令与恢复密钥。若用环境变量\n"
            "（MINDFORGE_PASSWORD / MINDFORGE_RECOVERY_KEY / MINDFORGE_NEW_PASSWORD）传入：\n"
            "请先用 read -s MINDFORGE_PASSWORD 等方式设置变量后再运行命令（env 只减少 argv\n"
            "暴露，VAR=xxx cmd 行内前缀仍会写入 shell history）；环境变量对同机其他进程可见，\n"
            "本程序读取后会立即从进程环境中清除。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_key_recovery.add_argument(
        "action",
        choices=["create", "reset-password"],
        metavar="{create,reset-password}",
        help="子动作：create=创建托管恢复密钥；reset-password=用恢复密钥重置口令",
    )
    # default=SUPPRESS 避免子 parser 默认值覆盖主 parser 上已传入的 --db-path/--key-file
    p_key_recovery.add_argument(
        "--db-path", dest="db_path", default=argparse.SUPPRESS,
        help="数据库路径（默认沿用全局 --db-path 或 CLI 默认库路径）",
    )
    p_key_recovery.add_argument(
        "--key-file", dest="key_file", default=argparse.SUPPRESS,
        help="密钥文件路径（默认解析到数据库同目录 .key，与 rekey 一致）",
    )
    p_key_recovery.add_argument(
        "--escrow-path", default=None,
        help="escrow 文件路径（默认 <解析后的 key_file>.recovery.json）",
    )
    p_key_recovery.add_argument(
        "--password", default=None,
        help="[create] 当前加密口令（不推荐命令行直传；优先 MINDFORGE_PASSWORD 或交互输入）",
    )
    p_key_recovery.add_argument(
        "--recovery-key", default=None,
        help="自定义恢复密钥：create 为可选自定义材料；reset 不推荐（优先 MINDFORGE_RECOVERY_KEY）",
    )
    p_key_recovery.add_argument(
        "--yes", action="store_true", default=False,
        help="[reset-password] 非交互/脚本环境确认执行口令重置（非 TTY 无 --yes 一律拒绝）；[create] 亦视为确认覆盖已存在托管文件",
    )
    p_key_recovery.add_argument(
        "--force", action="store_true", default=False,
        help="[create] 覆盖已存在的恢复托管文件（旧恢复密钥立即作废）",
    )

    p_backup_restore = sub.add_parser(
        "backup-restore",
        help="从备份文件恢复（v5.6.0 新增）",
        description="从备份 ZIP 恢复数据库和密钥文件。注意：会覆盖目标位置的现有文件。",
        parents=[json_parser],
    )
    p_backup_restore.add_argument("backup_file", help="备份 ZIP 文件路径")
    p_backup_restore.add_argument(
        "--db-path", help="恢复后的数据库路径（默认使用当前配置）"
    )
    p_backup_restore.add_argument(
        "--key-file", help="恢复后的密钥文件路径（加密模式必需）"
    )
    p_backup_restore.add_argument(
        "--force", "-f", action="store_true", help="覆盖已存在的文件（危险操作）"
    )
    p_backup_restore.add_argument(
        "--yes", action="store_true", help="跳过确认提示（脚本模式用）"
    )

    p_purge_trash = sub.add_parser("purge-trash", help="清空回收站（v5.0.6 新增）")
    p_purge_trash.add_argument(
        "--force", action="store_true", help="确认永久删除（不加则只预览）"
    )
    p_purge_trash.add_argument("--agent", default="cli", help="Agent ID")
    p_purge_trash.add_argument("--session", default="cli", help="会话 ID")

    p_gc = sub.add_parser(
        "gc",
        help="记忆衰减/垃圾回收（v5.6.0 新增）",
        description="执行记忆生命周期管理：计算衰减分数 → 归档低强度记忆 → 清除过期归档。"
        "真实记忆系统会忘——长期不召回的记忆降权/归档，防止旧上下文污染新决策。",
        parents=[json_parser],
    )
    p_gc.add_argument(
        "--dry-run",
        action="store_true",
        help="只预览不执行（显示将被归档/删除的记忆数）",
    )
    p_gc.add_argument(
        "--status", action="store_true", help="仅查看当前衰减统计，不执行 GC"
    )
    p_gc.add_argument(
        "--skip-purge",
        action="store_true",
        help="跳过永久删除步骤（保守模式，只归档不删除）",
    )
    p_gc.add_argument(
        "--policy",
        choices=["conservative", "balanced", "aggressive"],
        default="balanced",
        help="衰减策略（默认 balanced）",
    )
    p_gc.add_argument(
        "--archive-threshold",
        type=float,
        help="归档强度阈值（覆盖策略默认值，0.0-1.0）",
    )
    p_gc.add_argument(
        "--purge-after-days", type=_positive_int, help="归档保留天数（覆盖策略默认值）"
    )

    sub.add_parser("analyze", help="记忆深度分析（v5.0.8 新增）")

    p_import_md = sub.add_parser(
        "import-md", help="从 Markdown 导入记忆（v5.0.8 新增）"
    )
    p_import_md.add_argument("input", help="Markdown 文件路径")
    p_import_md.add_argument(
        "--layer",
        "-l",
        default="short_term",
        choices=["sensory", "short_term", "long_term", "permanent"],
        help="目标记忆层级",
    )
    p_import_md.add_argument(
        "--force", action="store_true", help="确认导入（不加则只预览）"
    )

    p_migrate = sub.add_parser("migrate", help="数据库迁移（v5.0.8 新增）")
    p_migrate.add_argument(
        "--force", action="store_true", help="确认迁移（不加则只预览）"
    )

    p_export_html = sub.add_parser("export-html", help="导出记忆为 HTML（v5.0.9 新增）")
    p_export_html.add_argument(
        "--output", "-o", default="memory_export.html", help="输出文件路径"
    )

    p_export_xml = sub.add_parser("export-xml", help="导出记忆为 XML（v5.1.4 新增）")
    p_export_xml.add_argument(
        "--output", "-o", default="./data/memory_export.xml", help="输出文件路径"
    )

    p_import_xml = sub.add_parser("import-xml", help="从 XML 导入记忆（v5.1.4 新增）")
    p_import_xml.add_argument("input", help="XML 文件路径")
    p_import_xml.add_argument(
        "--force", action="store_true", help="强制导入（覆盖重复）"
    )

    p_export_json = sub.add_parser(
        "export-json", help="导出记忆为 JSON（v5.1.5 新增，v5.7.3 支持加密导出）"
    )
    p_export_json.add_argument(
        "--output", "-o", default="./data/memory_export.json", help="输出文件路径"
    )
    p_export_json.add_argument("--pretty", action="store_true", help="格式化输出")
    p_export_json.add_argument(
        "--password",
        "-p",
        default=None,
        help="使用密码加密导出（AES-256-GCM + PBKDF2，v5.7.3 新增）",
    )

    p_import_json = sub.add_parser(
        "import-json", help="从 JSON 导入记忆（v5.1.5 新增，v5.7.3 支持加密导入）"
    )
    p_import_json.add_argument("input", help="JSON 文件路径")
    p_import_json.add_argument(
        "--force", action="store_true", help="强制导入（覆盖重复）"
    )
    p_import_json.add_argument(
        "--dedup-threshold",
        type=float,
        default=0.0,
        help="智能去重阈值 0-1（v5.4.6，0=禁用，0.85=推荐）",
    )
    p_import_json.add_argument(
        "--password",
        "-p",
        default=None,
        help="解密导入：加密导出时使用的密码（v5.7.3 新增）",
    )
    p_import_json.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="分批导入的批大小（默认 1000；单文件超过 100MB 仍拒绝全量内存导入）",
    )

    # v5.4.6 新增
    p_import_csv = sub.add_parser("import-csv", help="从 CSV 导入记忆（v5.4.6 新增）")
    p_import_csv.add_argument("input", help="CSV 文件路径")
    p_import_csv.add_argument(
        "--force", action="store_true", help="强制导入（覆盖重复）"
    )
    p_import_csv.add_argument(
        "--dedup-threshold",
        type=float,
        default=0.0,
        help="智能去重阈值 0-1（0=禁用，0.85=推荐）",
    )
    p_import_csv.add_argument(
        "--layer",
        choices=["sensory", "short_term", "long_term", "permanent"],
        help="导入到指定层级",
    )

    p_merge = sub.add_parser("merge", help="合并重复记忆（v5.1.5 新增）")
    p_merge.add_argument("--threshold", type=float, default=0.8, help="相似度阈值")
    p_merge.add_argument("--dry-run", action="store_true", help="仅预览，不执行")

    p_remind = sub.add_parser("remind", help="遗忘提醒（v5.1.5 新增）")
    p_remind.add_argument("--count", type=_positive_int, default=10, help="提醒数量")
    p_remind.add_argument("--threshold", type=float, default=0.5, help="遗忘分数阈值")

    p_tags = sub.add_parser("tags", help="标签管理（v5.1.6 新增）")
    p_tags.add_argument("--list", action="store_true", help="列出所有标签")
    p_tags.add_argument("--top", type=_positive_int, default=20, help="显示前 N 个标签")

    p_cats = sub.add_parser("cats", help="分类统计（v5.1.6 新增）")
    p_cats.add_argument("--top", type=_positive_int, default=20, help="显示前 N 个分类")

    p_timeline = sub.add_parser("timeline", help="时间线视图（v5.1.6 新增）")
    p_timeline.add_argument("--days", type=_positive_int, default=30, help="查看最近 N 天")
    p_timeline.add_argument("--category", help="按分类筛选")

    p_top = sub.add_parser("top", help="热门记忆（v5.1.6 新增）")
    p_top.add_argument("--count", type=_positive_int, default=10, help="显示数量")
    p_top.add_argument(
        "--by",
        default="access_count",
        choices=["access_count", "strength", "created_at"],
        help="排序依据",
    )

    p_random = sub.add_parser("random", help="随机闪卡复习（v5.1.7 新增）")
    p_random.add_argument("--count", "-n", type=_positive_int, default=1, help="随机记忆数量")
    p_random.add_argument("--category", "-c", help="按分类筛选")

    p_rename_tag = sub.add_parser("rename-tag", help="重命名标签（v5.1.7 新增）")
    p_rename_tag.add_argument("old", help="旧标签名")
    p_rename_tag.add_argument("new", help="新标签名")
    p_rename_tag.add_argument("--force", "-f", action="store_true", help="强制确认")

    p_rename_cat = sub.add_parser("rename-cat", help="重命名分类（v5.1.7 新增）")
    p_rename_cat.add_argument("old", help="旧分类名")
    p_rename_cat.add_argument("new", help="新分类名")
    p_rename_cat.add_argument("--force", "-f", action="store_true", help="强制确认")

    sub.add_parser("config", help="查看配置（v5.1.7 新增）")

    p_doctor = sub.add_parser("doctor", help="全面诊断数据库（v5.1.8 新增）")
    p_doctor.add_argument("--fix", action="store_true", help="自动修复可修复的问题")
    p_doctor.add_argument(
        "--yes",
        action="store_true",
        help="非交互确认 doctor --fix 的写入修复（脚本/CI 场景必须显式指定）",
    )

    p_memory_report = sub.add_parser(
        "memory-report", help="记忆库容量/FTS/运行健康报告（v6.9.27 新增）"
    )
    p_memory_report.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        default=argparse.SUPPRESS,
        help="JSON 格式输出",
    )

    # v6.7.1 P4：端侧部署自检（面向中小企业与独立开发者的一键本地化）
    p_deploy = sub.add_parser(
        "deploy", help="端侧部署自检与环境报告（v6.7.1 新增）")
    p_deploy.add_argument(
        "--check", action="store_true", default=True,
        help="检查本地部署前置条件（python/sqlite/磁盘/加密/嵌入引擎）")
    p_deploy.add_argument(
        "--json", action="store_true", help="JSON 输出（供脚本消费）")

    p_audit_prune = sub.add_parser(
        "audit-prune", help="裁剪历史搜索审计流水（v6.2.0 新增）", parents=[json_parser])
    p_audit_prune.add_argument("--days", type=float, default=90.0,
                               help="保留最近 N 天的搜索流水（默认 90）")
    p_audit_prune.add_argument("--dry-run", action="store_true",
                               help="只统计将删除的行数，不动数据")

    p_find = sub.add_parser("find", help="高级查找记忆（v5.1.8 新增）")
    p_find.add_argument("--category", "-c", help="按分类筛选")
    p_find.add_argument("--layer", "-l", help="按层级筛选")
    p_find.add_argument("--tags", nargs="+", help="按标签筛选（支持多个）")
    p_find.add_argument("--keyword", "-k", help="关键词搜索")
    p_find.add_argument("--starred", action="store_true", help="仅收藏")
    p_find.add_argument("--after", type=float, help="起始时间戳")
    p_find.add_argument("--before", type=float, help="截止时间戳")
    p_find.add_argument("--limit", "-n", type=_positive_int, help="结果数量限制")

    p_export_excel = sub.add_parser(
        "export-excel", help="导出记忆为 Excel（v5.1.9 新增）"
    )
    p_export_excel.add_argument(
        "--output", "-o", default="./data/memory_export.xlsx", help="输出文件路径"
    )
    p_export_excel.add_argument("--category", "-c", help="按分类筛选")
    p_export_excel.add_argument("--layer", "-l", help="按层级筛选")
    p_export_excel.add_argument(
        "--starred", action="store_true", help="仅导出收藏的记忆"
    )

    p_import_excel = sub.add_parser(
        "import-excel", help="从 Excel 导入记忆（v5.1.9 新增）"
    )
    p_import_excel.add_argument("input", help="Excel 文件路径")
    p_import_excel.add_argument("--category", "-c", help="目标分类（覆盖文件中的分类）")
    p_import_excel.add_argument(
        "--layer",
        "-l",
        default="short_term",
        choices=["sensory", "short_term", "long_term", "permanent"],
        help="目标记忆层级",
    )
    p_import_excel.add_argument(
        "--force", action="store_true", help="强制导入（覆盖重复）"
    )

    p_copy = sub.add_parser("copy", help="复制记忆到新分类（v5.1.9 新增）")
    p_copy.add_argument("id", help="记忆 ID")
    p_copy.add_argument("category", help="目标分类")
    p_copy.add_argument("--agent", default="cli", help="Agent ID")
    p_copy.add_argument("--session", default="cli", help="会话 ID")

    p_move = sub.add_parser("move", help="移动记忆到新分类（v5.1.9 新增）")
    p_move.add_argument("id", help="记忆 ID")
    p_move.add_argument("category", help="目标分类")
    p_move.add_argument("--agent", default="cli", help="Agent ID")
    p_move.add_argument("--session", default="cli", help="会话 ID")

    # ===== v5.2.0 新增命令 =====

    p_fuzzy_search = sub.add_parser("fuzzy-search", help="模糊搜索记忆（v5.2.0 新增）")
    p_fuzzy_search.add_argument("query", help="搜索关键词")
    p_fuzzy_search.add_argument("--category", "-c", help="按分类筛选")
    p_fuzzy_search.add_argument("--layer", "-l", help="按层级筛选")
    p_fuzzy_search.add_argument(
        "--limit", "-n", type=_positive_int, default=20, help="结果数量限制"
    )
    p_fuzzy_search.add_argument(
        "--threshold", "-t", type=float, default=0.3, help="相似度阈值"
    )
    p_fuzzy_search.add_argument(
        "--highlight", action="store_true", help="高亮显示匹配词"
    )

    p_search_history = sub.add_parser(
        "search-history", help="查看搜索历史（v5.2.0 新增）"
    )
    p_search_history.add_argument(
        "--limit", "-n", type=_positive_int, default=20, help="显示数量"
    )

    p_batch_add_tags = sub.add_parser(
        "batch-add-tags", help="批量添加标签（v5.2.0 新增）"
    )
    p_batch_add_tags.add_argument("--ids", help="记忆 ID 列表，逗号分隔")
    p_batch_add_tags.add_argument("--tags", required=True, help="标签列表，逗号分隔")
    p_batch_add_tags.add_argument(
        "--category", "-c", help="按分类批量添加（替代 --ids）"
    )
    p_batch_add_tags.add_argument("--agent", default="cli", help="Agent ID")
    p_batch_add_tags.add_argument("--session", default="cli", help="会话 ID")

    p_batch_remove_tags = sub.add_parser(
        "batch-remove-tags", help="批量移除标签（v5.2.0 新增）"
    )
    p_batch_remove_tags.add_argument("--ids", help="记忆 ID 列表，逗号分隔")
    p_batch_remove_tags.add_argument("--tags", required=True, help="标签列表，逗号分隔")
    p_batch_remove_tags.add_argument("--agent", default="cli", help="Agent ID")
    p_batch_remove_tags.add_argument("--session", default="cli", help="会话 ID")

    p_merge_tags = sub.add_parser("merge-tags", help="合并标签（v5.2.0 新增）")
    p_merge_tags.add_argument("--source", required=True, help="源标签列表，逗号分隔")
    p_merge_tags.add_argument("--target", required=True, help="目标标签名")
    p_merge_tags.add_argument("--force", action="store_true", help="跳过确认")
    p_merge_tags.add_argument("--agent", default="cli", help="Agent ID")
    p_merge_tags.add_argument("--session", default="cli", help="会话 ID")

    p_db_backup = sub.add_parser("db-backup", help="创建数据库备份（v5.2.0 新增）")
    p_db_backup.add_argument("--dir", default="./data/backups", help="备份目录")
    p_db_backup.add_argument(
        "--keep",
        type=int,
        default=None,
        help="备份成功后自动轮转保留最新 N 份数据库备份（须 ≥1；未指定时可用 MINDFORGE_BACKUP_KEEP；均未指定默认不删除旧备份）",
    )

    p_db_backups = sub.add_parser("db-backups", help="列出备份文件（v5.2.0 新增）")
    p_db_backups.add_argument("--dir", default="./data/backups", help="备份目录")

    p_db_restore = sub.add_parser("db-restore", help="从备份恢复（v5.2.0 新增）")
    p_db_restore.add_argument("backup", help="备份文件路径")
    p_db_restore.add_argument(
        "--no-pre-backup", action="store_true", help="恢复前不先备份当前数据"
    )
    p_db_restore.add_argument("--force", action="store_true", help="跳过确认")

    p_db_clean_backups = sub.add_parser(
        "db-clean-backups", help="清理旧备份（v5.2.0 新增）"
    )
    p_db_clean_backups.add_argument("--dir", default="./data/backups", help="备份目录")
    p_db_clean_backups.add_argument("--keep", type=_non_negative_int, default=10, help="保留数量")
    p_db_clean_backups.add_argument("--force", action="store_true", help="跳过确认")

    # ===== AI 短剧记忆模块（v5.2.1 新增）=====

    p_drama_add = sub.add_parser("drama-add", help="添加短剧（v5.2.1 新增）")
    p_drama_add.add_argument("title", help="短剧标题")
    p_drama_add.add_argument(
        "--genre",
        "-g",
        default="other",
        choices=[
            "romance",
            "suspense",
            "comedy",
            "action",
            "horror",
            "scifi",
            "fantasy",
            "drama",
            "other",
        ],
        help="短剧类型",
    )
    p_drama_add.add_argument("--episodes", "-e", type=_non_negative_int, default=0, help="总集数")
    p_drama_add.add_argument(
        "--status",
        "-s",
        default="planned",
        choices=["watching", "completed", "planned", "dropped"],
        help="观看状态",
    )
    p_drama_add.add_argument("--platform", default="", help="播放平台")
    p_drama_add.add_argument("--rating", type=float, default=0.0, help="评分 (0-10)")
    p_drama_add.add_argument("--description", "-d", default="", help="简介")
    p_drama_add.add_argument("--tags", "-t", nargs="+", help="标签")
    p_drama_add.add_argument("--cover", default="", help="封面 URL")

    p_drama_list = sub.add_parser("drama-list", help="列出短剧（v5.2.1 新增）")
    p_drama_list.add_argument("--genre", "-g", help="按类型筛选")
    p_drama_list.add_argument("--status", "-s", help="按状态筛选")
    p_drama_list.add_argument("--platform", help="按平台筛选")
    p_drama_list.add_argument("--min-rating", type=float, default=0.0, help="最低评分")
    p_drama_list.add_argument("--limit", type=_positive_int, default=50, help="数量限制")
    p_drama_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")
    p_drama_list.add_argument(
        "--sort",
        default="updated_at",
        choices=["created_at", "updated_at", "rating", "last_watched_at", "title"],
        help="排序字段",
    )
    p_drama_list.add_argument(
        "--order", default="desc", choices=["asc", "desc"], help="排序顺序"
    )

    p_drama_get = sub.add_parser("drama-get", help="获取短剧详情（v5.2.1 新增）")
    p_drama_get.add_argument("id", help="短剧 ID")

    p_drama_update = sub.add_parser("drama-update", help="更新短剧（v5.2.1 新增）")
    p_drama_update.add_argument("id", help="短剧 ID")
    p_drama_update.add_argument("--title", help="新标题")
    p_drama_update.add_argument(
        "--genre",
        "-g",
        choices=[
            "romance",
            "suspense",
            "comedy",
            "action",
            "horror",
            "scifi",
            "fantasy",
            "drama",
            "other",
        ],
        help="新类型",
    )
    p_drama_update.add_argument("--episodes", "-e", type=_non_negative_int, help="总集数")
    p_drama_update.add_argument("--current", type=_non_negative_int, help="当前看到第几集")
    p_drama_update.add_argument(
        "--status",
        "-s",
        choices=["watching", "completed", "planned", "dropped"],
        help="观看状态",
    )
    p_drama_update.add_argument("--platform", help="播放平台")
    p_drama_update.add_argument("--rating", type=float, help="评分")
    p_drama_update.add_argument("--description", "-d", help="简介")
    p_drama_update.add_argument("--tags", "-t", nargs="+", help="标签")
    p_drama_update.add_argument("--cover", help="封面 URL")
    p_drama_update.add_argument(
        "--watched", action="store_true", help="标记为刚看过（更新观看时间）"
    )

    p_drama_delete = sub.add_parser("drama-delete", help="删除短剧（v5.2.1 新增）")
    p_drama_delete.add_argument("id", help="短剧 ID")
    p_drama_delete.add_argument("--force", action="store_true", help="确认删除")

    sub.add_parser("drama-stats", help="短剧统计（v5.2.1 新增）")

    # v5.2.2 新增命令
    p_drama_recommend = sub.add_parser(
        "drama-recommend", help="AI 智能推荐短剧（v5.2.2 新增）"
    )
    p_drama_recommend.add_argument(
        "--genre",
        "-g",
        choices=[
            "romance",
            "suspense",
            "comedy",
            "action",
            "horror",
            "scifi",
            "fantasy",
            "drama",
            "other",
        ],
        help="按类型筛选",
    )
    p_drama_recommend.add_argument(
        "--min-rating", type=float, default=7.0, help="最低评分"
    )
    p_drama_recommend.add_argument(
        "--limit", "-n", type=_positive_int, default=5, help="推荐数量"
    )
    p_drama_recommend.add_argument("--exclude", nargs="+", help="排除的短剧 ID")

    sub.add_parser(
        "drama-progress", help="观看进度统计（v5.2.2 新增）"
    )

    p_drama_export = sub.add_parser("drama-export", help="导出短剧数据（v5.2.2 新增）")
    p_drama_export.add_argument(
        "--output", "-o", default="./data/drama_export.json", help="输出文件"
    )
    p_drama_export.add_argument(
        "--ids", nargs="+", help="指定导出的短剧 ID 列表（默认全部）"
    )

    # ===== v5.2.9 AI 短剧增强 =====

    p_drama_import = sub.add_parser(
        "drama-import", help="从 JSON 批量导入短剧（v5.2.9 新增）"
    )
    p_drama_import.add_argument(
        "input", help="JSON 文件路径（与 drama-export 导出结构相同）"
    )
    p_drama_import.add_argument(
        "--overwrite",
        action="store_true",
        help="不跳过已存在的短剧（按 title 匹配，默认跳过）",
    )

    p_drama_stars = sub.add_parser("drama-stars", help="高分短剧排行榜（v5.2.9 新增）")
    p_drama_stars.add_argument(
        "--genre", "-g", default=None, help="类型过滤（ROMANCE/ACTION/...）"
    )
    p_drama_stars.add_argument(
        "--min-rating", "-r", type=float, default=0.0, help="最低评分（0-10，默认 0）"
    )
    p_drama_stars.add_argument(
        "--limit", "-n", type=_positive_int, default=50, help="返回数量（默认 50）"
    )

    p_scene_list_lines = sub.add_parser(
        "scene-list-lines", help="按场次列出台词（v5.2.9 新增）"
    )
    p_scene_list_lines.add_argument("scene_id", help="场次 ID")
    p_scene_list_lines.add_argument(
        "--limit", "-n", type=_positive_int, default=500, help="数量限制（默认 500）"
    )
    p_scene_list_lines.add_argument(
        "--offset", "-o", type=_non_negative_int, default=0, help="偏移量"
    )

    p_char_list_lines = sub.add_parser(
        "char-list-lines", help="按角色列出台词（v5.2.9 新增）"
    )
    p_char_list_lines.add_argument("char_id", help="角色 ID")
    p_char_list_lines.add_argument(
        "--drama-id", default=None, help="可选：仅列出此短剧下的台词"
    )
    p_char_list_lines.add_argument(
        "--limit", "-n", type=_positive_int, default=500, help="数量限制（默认 500）"
    )
    p_char_list_lines.add_argument("--offset", "-o", type=_non_negative_int, default=0, help="偏移量")

    # ===== v5.3.0 AI 短剧增强 =====

    p_drama_info = sub.add_parser("drama-info", help="短剧深度统计（v5.3.0 新增）")
    p_drama_info.add_argument("drama_id", help="短剧 ID")

    p_line_random = sub.add_parser("line-random", help="随机抽取台词（v5.3.0 新增）")
    p_line_random.add_argument("--drama-id", "-d", default=None, help="限定短剧 ID")
    p_line_random.add_argument("--char-id", "-c", default=None, help="限定角色 ID")
    p_line_random.add_argument("--classic", action="store_true", help="仅经典台词")
    p_line_random.add_argument(
        "--count", "-n", type=_positive_int, default=1, help="抽取数量（默认 1，上限 100）"
    )

    p_char_profile = sub.add_parser("char-profile", help="角色画像分析（v5.3.0 新增）")
    p_char_profile.add_argument("char_id", help="角色 ID")
    p_char_profile.add_argument("--drama-id", "-d", default=None, help="限定短剧 ID")

    # 台词相关
    p_line_add = sub.add_parser("line-add", help="添加短剧台词（v5.2.1 新增）")
    p_line_add.add_argument("drama_id", help="短剧 ID")
    p_line_add.add_argument("line", help="台词内容")
    p_line_add.add_argument("--character", "-c", default="", help="角色名")
    p_line_add.add_argument("--char-id", default="", help="角色 ID")
    p_line_add.add_argument("--scene-id", default="", help="场次 ID")
    p_line_add.add_argument("--context", default="", help="上下文")
    p_line_add.add_argument("--episode", "-e", type=_non_negative_int, default=0, help="集数")
    p_line_add.add_argument("--timestamp", default="", help="时间戳")
    p_line_add.add_argument("--classic", action="store_true", help="标记为经典台词")
    p_line_add.add_argument("--tags", "-t", nargs="+", help="标签")

    p_line_list = sub.add_parser("line-list", help="列出短剧台词（v5.2.1 新增）")
    p_line_list.add_argument("--drama-id", help="短剧 ID")
    p_line_list.add_argument("--scene-id", help="场次 ID")
    p_line_list.add_argument("--char-id", help="角色 ID")
    p_line_list.add_argument(
        "--classic", action="store_true", default=None, help="仅经典台词"
    )
    p_line_list.add_argument("--episode", type=_non_negative_int, help="集数")
    p_line_list.add_argument("--limit", type=_positive_int, default=100, help="数量限制")
    p_line_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_line_search = sub.add_parser("line-search", help="搜索台词（v5.2.1 新增）")
    p_line_search.add_argument("query", help="搜索关键词")
    p_line_search.add_argument("--drama-id", help="限定短剧 ID")
    p_line_search.add_argument(
        "--classic-only", action="store_true", help="仅搜索经典台词"
    )
    p_line_search.add_argument("--limit", type=_positive_int, default=20, help="数量限制")

    p_line_classic = sub.add_parser("line-classic", help="经典台词（v5.2.1 新增）")
    p_line_classic.add_argument("--drama-id", help="限定短剧 ID")
    p_line_classic.add_argument("--limit", type=_positive_int, default=20, help="数量限制")

    p_line_update = sub.add_parser("line-update", help="更新台词（v5.2.1 新增）")
    p_line_update.add_argument("id", help="台词 ID")
    p_line_update.add_argument("--line", help="新台词内容")
    p_line_update.add_argument("--character", help="新角色名")
    p_line_update.add_argument("--context", help="新上下文")
    p_line_update.add_argument(
        "--classic", action="store_true", default=None, help="标记为经典"
    )
    p_line_update.add_argument("--tags", "-t", nargs="+", help="新标签")

    p_line_delete = sub.add_parser("line-delete", help="删除台词（v5.2.1 新增）")
    p_line_delete.add_argument("id", help="台词 ID")
    p_line_delete.add_argument("--force", action="store_true", help="确认删除")

    # 角色相关
    p_char_add = sub.add_parser("char-add", help="添加短剧角色（v5.2.1 新增）")
    p_char_add.add_argument("drama_id", help="短剧 ID")
    p_char_add.add_argument("name", help="角色名")
    p_char_add.add_argument(
        "--role",
        default="supporting",
        choices=["lead", "supporting", "guest", "villain", "mentor"],
        help="角色定位",
    )
    p_char_add.add_argument("--actor", default="", help="演员名")
    p_char_add.add_argument("--description", "-d", default="", help="角色描述")
    p_char_add.add_argument("--personality", "-p", default="", help="性格特点")
    p_char_add.add_argument("--avatar", default="", help="头像 URL")
    p_char_add.add_argument("--tags", "-t", nargs="+", help="标签")

    p_char_list = sub.add_parser("char-list", help="列出短剧角色（v5.2.1 新增）")
    p_char_list.add_argument("--drama-id", help="短剧 ID")
    p_char_list.add_argument("--role", help="按角色定位筛选")
    p_char_list.add_argument("--limit", type=_positive_int, default=100, help="数量限制")
    p_char_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_char_get = sub.add_parser("char-get", help="获取角色详情（v5.2.1 新增）")
    p_char_get.add_argument("id", help="角色 ID")

    p_char_update = sub.add_parser("char-update", help="更新角色（v5.2.1 新增）")
    p_char_update.add_argument("id", help="角色 ID")
    p_char_update.add_argument("--name", help="新角色名")
    p_char_update.add_argument(
        "--role",
        choices=["lead", "supporting", "guest", "villain", "mentor"],
        help="新角色定位",
    )
    p_char_update.add_argument("--actor", help="新演员名")
    p_char_update.add_argument("--description", "-d", help="新描述")
    p_char_update.add_argument("--personality", "-p", help="新性格")
    p_char_update.add_argument("--avatar", help="新头像 URL")
    p_char_update.add_argument("--tags", "-t", nargs="+", help="新标签")

    p_char_delete = sub.add_parser("char-delete", help="删除角色（v5.2.1 新增）")
    p_char_delete.add_argument("id", help="角色 ID")
    p_char_delete.add_argument("--force", action="store_true", help="确认删除")

    # 场次相关
    p_scene_add = sub.add_parser("scene-add", help="添加短剧场次（v5.2.1 新增）")
    p_scene_add.add_argument("drama_id", help="短剧 ID")
    p_scene_add.add_argument("episode", type=_positive_int, help="集数")
    p_scene_add.add_argument("scene_number", type=_positive_int, help="场次号")
    p_scene_add.add_argument("title", help="场次标题")
    p_scene_add.add_argument("--content", "-c", default="", help="场次内容")
    p_scene_add.add_argument("--location", "-l", default="", help="地点")
    p_scene_add.add_argument("--time", default="", help="时间（日/夜）")
    p_scene_add.add_argument("--tags", "-t", nargs="+", help="标签")

    p_scene_list = sub.add_parser("scene-list", help="列出短剧场次（v5.2.1 新增）")
    p_scene_list.add_argument("--drama-id", help="短剧 ID")
    p_scene_list.add_argument("--episode", type=_non_negative_int, help="按集数筛选")
    p_scene_list.add_argument("--limit", type=_positive_int, default=100, help="数量限制")
    p_scene_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_scene_get = sub.add_parser("scene-get", help="获取场次详情（v5.2.1 新增）")
    p_scene_get.add_argument("id", help="场次 ID")

    p_scene_update = sub.add_parser("scene-update", help="更新场次（v5.2.1 新增）")
    p_scene_update.add_argument("id", help="场次 ID")
    p_scene_update.add_argument("--title", help="新标题")
    p_scene_update.add_argument("--content", "-c", help="新内容")
    p_scene_update.add_argument("--location", "-l", help="新地点")
    p_scene_update.add_argument("--time", help="新时间")
    p_scene_update.add_argument("--tags", "-t", nargs="+", help="新标签")

    p_scene_delete = sub.add_parser("scene-delete", help="删除场次（v5.2.1 新增）")
    p_scene_delete.add_argument("id", help="场次 ID")
    p_scene_delete.add_argument("--force", action="store_true", help="确认删除")

    p_consolidate = sub.add_parser("consolidate", help="记忆巩固")
    p_consolidate.add_argument("--agent", default="cli", help="Agent ID")
    p_consolidate.add_argument("--session", default="cli", help="会话 ID")

    p_graph = sub.add_parser("graph", help="知识图谱", parents=[json_parser])
    p_graph.add_argument(
        "graph_action", choices=["stats", "related", "extract", "path"], help="操作"
    )
    p_graph.add_argument("--entity", help="实体名称")
    p_graph.add_argument("--depth", type=_positive_int, default=2, help="深度")
    p_graph.add_argument("--text", help="要提取的文本")
    p_graph.add_argument("--memory-id", help="从指定记忆 ID 提取入图（v5.7.9）")
    p_graph.add_argument("--from-name", help="路径起点实体（v5.7.9）")
    p_graph.add_argument("--to-name", help="路径终点实体（v5.7.9）")

    p_exp = sub.add_parser("experience", help="程序性记忆/经验蒸馏（v5.8.0）", parents=[json_parser])
    p_exp.add_argument(
        "exp_action", choices=["record", "distill", "match", "render",
                                "stats", "list", "cases", "delete"], help="操作"
    )
    p_exp.add_argument("--task", help="任务描述")
    p_exp.add_argument("--content", default="", help="过程/步骤内容")
    p_exp.add_argument("--result", default="", help="结果")
    p_exp.add_argument("--outcome", default="success",
                       choices=["success", "partial", "failure"], help="结果类型")
    p_exp.add_argument("--duration", type=float, default=0.0, help="耗时秒")
    p_exp.add_argument("--tags", default="", help="逗号分隔标签")
    p_exp.add_argument("--agent", default="", help="Agent ID")
    p_exp.add_argument("--memory-ids", default="", help="逗号分隔来源记忆 ID")
    p_exp.add_argument("--query", help="匹配查询")
    p_exp.add_argument("--limit", type=_positive_int, default=10, help="数量限制")
    p_exp.add_argument("--min-cluster", type=_positive_int, default=2, help="最小聚类数")
    p_exp.add_argument("--name", help="技能名")
    p_exp.add_argument("--param", action="append", default=[], help="渲染参数 key=value")
    p_exp.add_argument("--case-id", help="案例 ID")

    p_personality = sub.add_parser("personality", help="人格化")
    p_personality.add_argument(
        "personality_action", choices=["profile", "interests"], help="操作"
    )
    p_personality.add_argument("--user-id", default="default", help="用户 ID")
    p_personality.add_argument("--limit", type=_positive_int, default=10, help="数量限制")

    # Agent 记忆统计（v5.2.2 新增）
    p_agent_stats = sub.add_parser("agent-stats", help="Agent 记忆统计（v5.2.2 新增）")
    p_agent_stats.add_argument("--agent", "-a", help="指定 Agent ID（默认统计全部）")

    p_agent_list = sub.add_parser("agent-list", help="列出 Agent 的记忆（v5.2.2 新增）")
    p_agent_list.add_argument("agent", help="Agent ID")
    p_agent_list.add_argument("--limit", "-n", type=_positive_int, default=50, help="数量限制")
    p_agent_list.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_evolve = sub.add_parser("evolve", help="记忆演化（v5.2.2 新增）")
    p_evolve.add_argument("--dry-run", action="store_true", help="仅统计不执行")

    p_agent_transfer = sub.add_parser(
        "agent-transfer", help="迁移 Agent 记忆（v5.2.2 新增）"
    )
    p_agent_transfer.add_argument("from_agent", help="源 Agent ID")
    p_agent_transfer.add_argument("to_agent", help="目标 Agent ID")
    p_agent_transfer.add_argument("--category", "-c", help="仅迁移指定分类")

    p_agent_clean = sub.add_parser(
        "agent-clean", help="清理 Agent 旧记忆（v5.2.2 新增）"
    )
    p_agent_clean.add_argument("agent", help="Agent ID")
    p_agent_clean.add_argument(
        "--days", "-d", type=_positive_int, default=90, help="清理超过多少天的记忆（默认 90 天）"
    )
    p_agent_clean.add_argument(
        "--max-importance",
        "-m",
        default=None,
        help="最高清理的重要级别（LOW/MEDIUM/HIGH/CRITICAL）",
    )
    p_agent_clean.add_argument("--dry-run", action="store_true", help="仅统计不执行")

    # ===== v5.2.9 Agent 记忆增强 =====

    p_agent_memories = sub.add_parser(
        "agent-list-memories", help="列出 Agent 记忆（v5.2.9 新增）"
    )
    p_agent_memories.add_argument("agent", help="Agent ID")
    p_agent_memories.add_argument(
        "--limit", "-n", type=_positive_int, default=50, help="返回数量（默认 50）"
    )
    p_agent_memories.add_argument("--offset", "-o", type=_non_negative_int, default=0, help="偏移量")
    p_agent_memories.add_argument(
        "--format", "-f", choices=["table", "json"], default="table", help="输出格式"
    )

    p_agent_rank = sub.add_parser("agent-rank", help="Agent 记忆排行榜（v5.2.9 新增）")
    p_agent_rank.add_argument(
        "--by",
        "-b",
        choices=["count", "last_active", "avg_importance", "starred"],
        default="count",
        help="排序维度（默认 count）",
    )
    p_agent_rank.add_argument(
        "--limit", "-n", type=_positive_int, default=20, help="返回数量（默认 20）"
    )

    p_agent_forget = sub.add_parser(
        "agent-forget", help="遗忘 Agent 低质量旧记忆（v5.2.9 新增）"
    )
    p_agent_forget.add_argument("agent", help="Agent ID")
    p_agent_forget.add_argument(
        "--min-score",
        "-s",
        type=_positive_int,
        default=30,
        help="质量分数阈值，低于此分数会被遗忘（默认 30，范围 0-100）",
    )
    p_agent_forget.add_argument(
        "--days",
        "-d",
        type=_positive_int,
        default=30,
        help="只遗忘超过多少天未更新的记忆（默认 30 天）",
    )
    p_agent_forget.add_argument("--dry-run", action="store_true", help="仅预览不执行")

    # ===== v5.3.0 Agent 记忆增强 =====

    p_agent_profile = sub.add_parser(
        "agent-profile", help="Agent 记忆画像（v5.3.0 新增）"
    )
    p_agent_profile.add_argument("agent", help="Agent ID")

    p_agent_merge = sub.add_parser(
        "agent-merge", help="合并两个 Agent 的记忆（v5.3.0 新增）"
    )
    p_agent_merge.add_argument("from_agent", help="源 Agent ID")
    p_agent_merge.add_argument("to_agent", help="目标 Agent ID")
    p_agent_merge.add_argument(
        "--dedup",
        "-d",
        choices=["exact", "none"],
        default="exact",
        help="去重模式（exact=内容完全相同则跳过，none=不去重，默认 exact）",
    )
    p_agent_merge.add_argument("--dry-run", action="store_true", help="仅预览不执行")

    p_agent_export = sub.add_parser(
        "agent-export", help="导出 Agent 记忆为 JSON 包（v5.3.0 新增）"
    )
    p_agent_export.add_argument("agent", help="Agent ID")
    p_agent_export.add_argument(
        "--output", "-o", default="./data/agent_export.json", help="输出文件路径"
    )
    p_agent_export.add_argument(
        "--include-audit", action="store_true", help="包含审计日志"
    )

    # ===== v5.3.1 新增 Agent 记忆命令 =====
    p_agent_search = sub.add_parser(
        "agent-search", help="在指定 Agent 的记忆中搜索关键词（v5.3.1 新增）"
    )
    p_agent_search.add_argument("agent", help="Agent ID")
    p_agent_search.add_argument("keyword", help="搜索关键词")
    p_agent_search.add_argument(
        "--limit", "-n", type=_positive_int, default=50, help="数量限制（1-500）"
    )
    p_agent_search.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")
    p_agent_search.add_argument(
        "--format", "-f", choices=["table", "json"], default="table", help="输出格式"
    )

    p_agent_compare = sub.add_parser(
        "agent-compare", help="对比两个 Agent 的记忆差异（v5.3.1 新增）"
    )
    p_agent_compare.add_argument("agent_a", help="Agent A ID")
    p_agent_compare.add_argument("agent_b", help="Agent B ID")

    # ===== v5.3.1 新增 AI 短剧命令 =====
    p_drama_search = sub.add_parser(
        "drama-search", help="按关键词搜索短剧（v5.3.1 新增）"
    )
    p_drama_search.add_argument("keyword", help="搜索关键词")
    p_drama_search.add_argument(
        "--genre", "-g", help="类型过滤（ROMANCE/ACTION/COMEDY/THRILLER/SCIFI 等）"
    )
    p_drama_search.add_argument(
        "--min-rating", "-r", type=float, default=0.0, help="最低评分（0-10）"
    )
    p_drama_search.add_argument(
        "--limit", "-n", type=_positive_int, default=50, help="数量限制（1-500）"
    )
    p_drama_search.add_argument("--offset", type=_non_negative_int, default=0, help="偏移量")

    p_char_ranking = sub.add_parser(
        "char-ranking", help="角色台词排行榜（v5.3.1 新增）"
    )
    p_char_ranking.add_argument("--drama-id", help="限定短剧 ID（不指定则全局排行）")
    p_char_ranking.add_argument(
        "--sort-by",
        "-s",
        default="lines",
        choices=["lines", "classic", "scenes"],
        help="排序维度（lines=总台词数/classic=经典台词数/scenes=出场场次数）",
    )
    p_char_ranking.add_argument(
        "--limit", "-n", type=_positive_int, default=20, help="数量限制（1-100）"
    )

    # ===== v5.3.2 新增 Agent 记忆命令 =====
    p_agent_diff = sub.add_parser(
        "agent-diff", help="对比同一 Agent 在不同时间段的记忆差异（v5.3.2 新增）"
    )
    p_agent_diff.add_argument("agent", help="Agent ID")
    p_agent_diff.add_argument(
        "--days-a", "-a", type=_positive_int, default=7, help="时间段 A 回溯天数（较早）"
    )
    p_agent_diff.add_argument(
        "--days-b", "-b", type=_positive_int, default=1, help="时间段 B 回溯天数（较近）"
    )

    p_agent_purge = sub.add_parser(
        "agent-purge", help="清空指定 Agent 的全部记忆（v5.3.2 新增，高危）"
    )
    p_agent_purge.add_argument("agent", help="目标 Agent ID")
    p_agent_purge.add_argument(
        "--force", "-f", action="store_true", help="实际执行（不加为 dry-run 预览）"
    )

    # ===== v5.3.2 新增 AI 短剧命令 =====
    p_drama_progress_upd = sub.add_parser(
        "drama-progress-update", help="更新短剧观看进度（v5.3.2 新增）"
    )
    p_drama_progress_upd.add_argument("drama", help="短剧 ID")
    p_drama_progress_upd.add_argument("episode", type=_positive_int, help="当前集数（≥1）")
    p_drama_progress_upd.add_argument(
        "--status",
        "-s",
        choices=["WATCHING", "COMPLETED", "DROPPED", "PLANNING"],
        help="观看状态",
    )
    p_drama_progress_upd.add_argument(
        "--rating", "-r", type=float, help="用户评分（0-10）"
    )

    p_drama_rec2 = sub.add_parser(
        "drama-smart-rec",
        aliases=["drama-rec2"],
        help="短剧智能推荐（状态感知；drama-rec2 为兼容别名）",
    )
    p_drama_rec2.add_argument("--genre", "-g", help="类型过滤（ROMANCE/ACTION 等）")
    p_drama_rec2.add_argument(
        "--min-rating", "-r", type=float, default=0.0, help="最低评分（0-10）"
    )
    p_drama_rec2.add_argument(
        "--mode",
        "-m",
        default="unwatched",
        choices=["unwatched", "watching", "dropped", "all"],
        help="推荐模式（默认 unwatched=优先未看）",
    )
    p_drama_rec2.add_argument(
        "--limit", "-n", type=_positive_int, default=20, help="数量限制（1-200）"
    )

    # ===== v5.3.3 新增命令 =====

    p_agent_timeline = sub.add_parser(
        "agent-timeline", help="Agent 记忆时间线分析（v5.3.3 新增）"
    )
    p_agent_timeline.add_argument("agent_id", help="Agent ID")
    p_agent_timeline.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    p_agent_heatmap = sub.add_parser(
        "agent-heatmap", help="Agent 记忆热力图（v5.3.3 新增）"
    )
    p_agent_heatmap.add_argument("agent_id", help="Agent ID")
    p_agent_heatmap.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    p_drama_binge = sub.add_parser("drama-binge", help="追剧统计（v5.3.3 新增）")
    p_drama_binge.add_argument("--drama-id", help="指定短剧 ID（不指定则统计全部）")

    p_char_network = sub.add_parser("char-network", help="角色关系网络（v5.3.3 新增）")
    p_char_network.add_argument("drama_id", help="短剧 ID")

    # ===== v5.3.4 新增 Agent 记忆命令 =====
    p_agent_sentiment = sub.add_parser(
        "agent-sentiment", help="Agent 记忆情感分析（v5.3.4 新增）"
    )
    p_agent_sentiment.add_argument("agent", help="Agent ID")
    p_agent_sentiment.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    p_memory_decay = sub.add_parser("memory-decay", help="记忆衰减评分（v5.3.4 新增）")
    p_memory_decay.add_argument("agent", help="Agent ID")
    p_memory_decay.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    # ===== v5.3.4 新增 AI 短剧命令 =====
    p_drama_compare = sub.add_parser(
        "drama-compare", help="短剧对比分析（v5.3.4 新增）"
    )
    p_drama_compare.add_argument("dramas", nargs="+", help="短剧 ID 列表（2-5 部）")

    p_char_arc = sub.add_parser("char-arc", help="角色成长弧线分析（v5.3.4 新增）")
    p_char_arc.add_argument("drama_id", help="短剧 ID")
    p_char_arc.add_argument("character_id", help="角色 ID")

    # ===== v5.3.5 新增 Agent 记忆命令 =====
    p_mem_cluster = sub.add_parser("memory-cluster", help="记忆主题聚类（v5.3.5 新增）")
    p_mem_cluster.add_argument("agent", help="Agent ID")
    p_mem_cluster.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )
    p_mem_cluster.add_argument(
        "--max-clusters", "-k", type=_positive_int, default=10, help="最大聚类数（1-50）"
    )

    p_agent_insight = sub.add_parser("agent-insight", help="Agent 行为洞察（v5.3.5 新增）", parents=[json_parser])
    p_agent_insight.add_argument("agent", help="Agent ID")
    p_agent_insight.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    # ===== v5.3.5 新增 AI 短剧命令 =====
    p_drama_summary = sub.add_parser(
        "drama-summary", help="短剧剧情摘要（v5.3.5 新增）"
    )
    p_drama_summary.add_argument("drama_id", help="短剧 ID")
    p_drama_summary.add_argument(
        "--max-length", "-l", type=_positive_int, default=500, help="摘要最大字符数（100-2000）"
    )

    p_scene_tension = sub.add_parser(
        "scene-tension", help="场景张力分析（v5.3.5 新增）"
    )
    p_scene_tension.add_argument("drama_id", help="短剧 ID")
    p_scene_tension.add_argument(
        "--top-k", "-k", type=_positive_int, default=10, help="返回 Top-K 高张力场景（1-50）"
    )

    # ===== v5.3.6 新增 Agent 记忆命令 =====
    p_mem_link = sub.add_parser("memory-link", help="记忆关联推理（v5.3.6 新增）")
    p_mem_link.add_argument("agent", help="Agent ID")
    p_mem_link.add_argument("memory_id", help="目标记忆 ID")
    p_mem_link.add_argument(
        "--top-k", "-k", type=_positive_int, default=10, help="返回 Top-K 关联记忆（1-50）"
    )
    p_mem_link.add_argument(
        "--days", "-d", type=_positive_int, default=90, help="回溯窗口天数（1-365）"
    )

    p_mem_recall = sub.add_parser(
        "memory-recall", help="智能记忆召回（v5.3.6 新增）", parents=[json_parser]
    )
    p_mem_recall.add_argument("agent", help="Agent ID")
    p_mem_recall.add_argument("query", help="查询文本")
    p_mem_recall.add_argument(
        "--top-k", "-k", type=_positive_int, default=10, help="返回 Top-K 召回记忆（1-50）"
    )
    p_mem_recall.add_argument(
        "--days", "-d", type=_positive_int, default=180, help="回溯窗口天数（1-365）"
    )

    # ===== v5.3.6 新增 AI 短剧命令 =====
    p_drama_pacing = sub.add_parser("drama-pacing", help="剧集节奏分析（v5.3.6 新增）")
    p_drama_pacing.add_argument("drama_id", help="短剧 ID")
    p_drama_pacing.add_argument(
        "--window", "-w", type=_positive_int, default=3, help="滑动窗口大小（场景数 1-10）"
    )

    p_char_inter = sub.add_parser(
        "char-interaction", help="角色互动分析（v5.3.6 新增）"
    )
    p_char_inter.add_argument("drama_id", help="短剧 ID")
    p_char_inter.add_argument(
        "--top-k", "-k", type=_positive_int, default=15, help="返回 Top-K 互动关系（1-50）"
    )

    p_quality = sub.add_parser("quality", help="记忆质量评分（v5.2.2 新增）")
    p_quality.add_argument("memory_id", nargs="?", help="记忆 ID（不指定则批量评分）")
    p_quality.add_argument("--category", "-c", help="批量评分时按分类过滤")
    p_quality.add_argument(
        "--limit", "-n", type=_positive_int, default=100, help="批量评分数量限制"
    )

    p_similar = sub.add_parser("similar", help="相似度分析（v5.2.2 新增）")
    p_similar.add_argument("memory_id", help="目标记忆 ID")
    p_similar.add_argument("--limit", "-n", type=_positive_int, default=10, help="返回数量")
    p_similar.add_argument(
        "--min-similarity", "-m", type=float, default=0.3, help="最低相似度阈值（0-1）"
    )

    # ===== v5.2.4 新增命令 =====

    p_note_add = sub.add_parser("note-add", help="添加记忆笔记（v5.2.4 新增）")
    p_note_add.add_argument("memory_id", help="记忆 ID")
    p_note_add.add_argument("content", help="笔记内容")
    p_note_add.add_argument("--author", "-a", default="cli", help="作者")
    p_note_add.add_argument("--tags", "-t", nargs="+", help="笔记标签")

    p_note_list = sub.add_parser("note-list", help="列出记忆笔记（v5.2.4 新增）")
    p_note_list.add_argument("memory_id", help="记忆 ID")
    p_note_list.add_argument("--limit", "-n", type=_positive_int, default=50, help="数量限制")

    p_note_delete = sub.add_parser("note-delete", help="删除笔记（v5.2.4 新增）")
    p_note_delete.add_argument("note_id", help="笔记 ID")
    p_note_delete.add_argument("--force", action="store_true", help="确认删除")

    p_template_add = sub.add_parser("template-add", help="添加记忆模板（v5.2.4 新增）")
    p_template_add.add_argument("name", help="模板名称")
    p_template_add.add_argument("content", help="模板内容（支持 {变量} 占位符）")
    p_template_add.add_argument("--category", "-c", default="general", help="默认分类")
    p_template_add.add_argument("--tags", "-t", nargs="+", help="默认标签")
    p_template_add.add_argument(
        "--importance",
        "-i",
        default="MEDIUM",
        choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="默认重要性",
    )
    p_template_add.add_argument(
        "--layer",
        "-l",
        default="short_term",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="默认层级",
    )
    p_template_add.add_argument("--description", "-d", default="", help="模板描述")

    p_template_list = sub.add_parser(
        "template-list", help="列出记忆模板（v5.2.4 新增）"
    )
    p_template_list.add_argument("--category", "-c", help="按分类筛选")
    p_template_list.add_argument("--limit", "-n", type=_positive_int, default=50, help="数量限制")

    p_template_use = sub.add_parser(
        "template-use", help="使用模板创建记忆（v5.2.4 新增）"
    )
    p_template_use.add_argument("template_id", help="模板 ID")
    p_template_use.add_argument("--var", nargs="+", help="变量替换（格式：key=value）")
    p_template_use.add_argument("--agent", default="cli", help="Agent ID")
    p_template_use.add_argument("--session", default="cli", help="会话 ID")

    p_template_delete = sub.add_parser(
        "template-delete", help="删除模板（v5.2.4 新增）"
    )
    p_template_delete.add_argument("template_id", help="模板 ID")
    p_template_delete.add_argument("--force", action="store_true", help="确认删除")

    p_batch_update = sub.add_parser("batch-update", help="批量更新记忆（v5.2.4 新增）")
    p_batch_update.add_argument("--ids", required=True, help="记忆 ID 列表，逗号分隔")
    p_batch_update.add_argument("--category", "-c", help="新分类")
    p_batch_update.add_argument("--tags", "-t", nargs="+", help="新标签")
    p_batch_update.add_argument(
        "--importance",
        "-i",
        choices=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        type=str.upper,
        help="新重要性",
    )
    p_batch_update.add_argument(
        "--layer",
        "-l",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="新层级",
    )
    p_batch_update.add_argument(
        "--star", action="store_true", default=None, help="设为收藏"
    )
    p_batch_update.add_argument(
        "--unstar", action="store_true", default=None, help="取消收藏"
    )
    p_batch_update.add_argument("--force", action="store_true", help="跳过确认")
    p_batch_update.add_argument("--agent", default="cli", help="Agent ID")
    p_batch_update.add_argument("--session", default="cli", help="会话 ID")

    p_schedule = sub.add_parser("schedule", help="复习计划管理（v5.2.4 新增）")
    p_schedule.add_argument(
        "schedule_action",
        choices=["create", "list", "review", "stats"],
        help="操作：create=创建计划, list=到期列表, review=完成复习, stats=统计",
    )
    p_schedule.add_argument("--memory-id", "-m", help="记忆 ID（create 时必填）")
    p_schedule.add_argument("--schedule-id", "-s", help="复习计划 ID（review 时必填）")
    p_schedule.add_argument(
        "--interval", type=float, default=1.0, help="复习间隔天数（create 时使用）"
    )
    p_schedule.add_argument("--limit", "-n", type=_positive_int, default=20, help="数量限制")

    p_export = sub.add_parser("export", help="导出记忆")
    p_export.add_argument(
        "--output", "-o", default="./data/export.json", help="输出文件"
    )
    p_export.add_argument(
        "--format", "-f", default="json", choices=["json", "csv"], help="导出格式"
    )
    p_export.add_argument("--category", "-c", help="按分类筛选")
    p_export.add_argument("--layer", "-l", help="按层级筛选")
    p_export.add_argument("--include-private", action="store_true", help="包含私密记忆")

    p_import = sub.add_parser("import", help="导入记忆")
    p_import.add_argument("input", help="导入文件路径")
    p_import.add_argument("--target-layer", help="目标记忆层级")
    p_import.add_argument("--force", action="store_true", help="强制导入（覆盖重复）")

    # --- v6.0.0 功能 1-8 命令 ---
    p_import_chat = sub.add_parser("import-chat", help="一键导入 ChatGPT/Claude 对话（v6.0.0）")
    p_import_chat.add_argument("input", help="导出 JSON 文件路径")
    p_import_chat.add_argument("--dry-run", action="store_true", help="试运行不写入")

    p_timeline = sub.add_parser("timeline-viz", help="记忆时间线可视化（v6.0.0）")
    p_timeline.add_argument("--category", "-c", help="按分类筛选")
    p_timeline.add_argument("--days", type=_positive_int, default=365, help="时间窗口天数")
    p_timeline.add_argument("--json", action="store_true", help="输出 JSON")

    p_skill_pack_export = sub.add_parser("skill-pack-export", help="导出技能包（v6.0.0）")
    p_skill_pack_export.add_argument("--output", "-o", default="skill_pack.json", help="输出文件")

    p_skill_pack_import = sub.add_parser("skill-pack-import", help="导入技能包（v6.0.0）")
    p_skill_pack_import.add_argument("input", help="技能包 JSON 文件")
    p_skill_pack_import.add_argument("--mode", default="merge", choices=["merge", "replace"])

    p_evolve_memory = sub.add_parser("evolve-memory", help="记忆演变（保留旧版本，v6.0.0）")
    p_evolve_memory.add_argument("memory_id", help="记忆 ID")
    p_evolve_memory.add_argument("--content", help="新内容")
    p_evolve_memory.add_argument("--reason", help="演变原因")

    p_evolution_history = sub.add_parser("evolution-history", help="记忆演变历史（v6.0.0）")
    p_evolution_history.add_argument("memory_id", help="记忆 ID")
    p_evolution_history.add_argument("--limit", type=_positive_int, default=50)
    p_evolution_history.add_argument("--json", action="store_true", help="输出 JSON")

    p_learn_outcome = sub.add_parser("learn-outcome", help="按结果学习的记忆（v6.0.0）")
    p_learn_outcome.add_argument("memory_id", help="记忆 ID")
    p_learn_outcome.add_argument("--outcome", default="success",
                                 choices=["success", "partial", "failure"])
    p_learn_outcome.add_argument("--note", default="", help="结果说明")

    p_passport_export = sub.add_parser("passport-export", help="导出记忆护照（v6.0.0）")
    p_passport_export.add_argument("--output", "-o", default="memory_passport.json", help="输出文件")

    p_passport_import = sub.add_parser("passport-import", help="导入记忆护照（v6.0.0）")
    p_passport_import.add_argument("input", help="护照 JSON 文件")
    p_passport_import.add_argument("--mode", default="merge", choices=["merge", "replace"])

    p_passport_revoke = sub.add_parser("passport-revoke", help="撤销记忆护照（v6.0.0）")
    p_passport_revoke.add_argument("passport_id", help="护照 ID")

    p_forget_explain = sub.add_parser("forget-explain", help="解释遗忘原因（v6.0.0）")
    p_forget_explain.add_argument("memory_id", help="记忆 ID")

    p_forget_run = sub.add_parser("forget-run", help="执行有原则遗忘 GC（v6.0.0）")
    p_forget_run.add_argument("--dry-run", action="store_true", help="试运行不归档")
    # v6.1.2：核心一直有 days 参数，但 CLI/MCP 都没暴露，且实现里根本没用它；
    # 本版把 days 做成真正的冷却窗口并接通三层接口。
    # v6.9.10：_positive_int（>=1）会误拒 0，而 0 = 关闭冷却是核心与 MCP
    # 层（lo=0）都支持的合法值 —— 改用 _non_negative_int 对齐两层语义。
    p_forget_run.add_argument("--days", type=_non_negative_int, default=30,
                              help="冷却窗口：创建不足 N 天的记忆不归档，0 = 关闭冷却（默认 30）")

    p_follow_up_create = sub.add_parser("follow-up-create", help="登记跟进（v6.0.0）")
    p_follow_up_create.add_argument("memory_id", help="记忆 ID")
    p_follow_up_create.add_argument("--note", default="", help="跟进说明")

    p_follow_up_due = sub.add_parser("follow-up-due", help="到期跟进（v6.0.0）")
    p_follow_up_due.add_argument("--limit", type=_positive_int, default=20)
    p_follow_up_due.add_argument("--json", action="store_true", help="输出 JSON")

    p_follow_up_resolve = sub.add_parser("follow-up-resolve", help="办结跟进（v6.0.0）")
    p_follow_up_resolve.add_argument("follow_up_id", help="跟进 ID")

    p_follow_up_nag = sub.add_parser(
        "follow-up-nag", help="主动催办到期跟进并生成回执（v6.1.1）")
    p_follow_up_nag.add_argument(
        "--interval", type=float, default=24.0, help="两次催办的最小间隔（小时）")
    p_follow_up_nag.add_argument(
        "--max-nags", type=_positive_int, default=3, help="单条事项催办次数上限")
    p_follow_up_nag.add_argument("--json", action="store_true", help="输出 JSON")

    sub.add_parser("compliance", help="合规报告")

    p_serve = sub.add_parser("serve", help="启动 Web UI 或 REST API")
    p_serve.add_argument("--port", type=_port_int, default=8080, help="端口")
    p_serve.add_argument(
        "--api", action="store_true", help="启动 REST API 模式（v5.4.6 新增）"
    )
    p_serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="绑定地址（默认 127.0.0.1，0.0.0.0 允许外部访问）",
    )
    # v5.6.1: TLS 参数
    p_serve.add_argument(
        "--ssl-cert", default="", help="TLS 证书文件路径（启用 HTTPS，API 模式）"
    )
    p_serve.add_argument(
        "--ssl-key", default="", help="TLS 私钥文件路径（默认与证书同文件）"
    )

    # v6.8.0 新增：dashboard 本地控制台
    p_dash = sub.add_parser(
        "dashboard",
        help="启动本地 Web 控制台（只读，浏览器查看/检索记忆，v6.8.0 新增）",
    )
    p_dash.add_argument("--port", type=_port_int, default=8080, help="端口")
    p_dash.add_argument(
        "--host", default="127.0.0.1",
        help="绑定地址（默认 127.0.0.1；非 localhost 绑定必须设 MINDFORGE_API_KEY）",
    )
    p_dash.add_argument(
        "--ssl-cert", default="", help="TLS 证书文件路径（启用 HTTPS）"
    )
    p_dash.add_argument(
        "--ssl-key", default="", help="TLS 私钥文件路径（默认与证书同文件）"
    )

    # v6.8.0 新增：integrate 集成片段生成器
    p_integ = sub.add_parser(
        "integrate",
        help="生成 Agent 集成片段（MCP/LangChain/Python/REST/CLI，复制即用，v6.8.0 新增）",
    )
    p_integ.add_argument(
        "--target",
        choices=["mcp", "langchain", "python", "rest", "cli", "crewai", "langgraph"],
        default="python",
        help="目标集成方式，默认 python",
    )
    p_integ.add_argument(
        "--db-path", default="", help="片段中引用的库路径（默认展示占位路径）"
    )

    p_cleanup = sub.add_parser("cleanup", help="清理过期记忆（v5.1.3 新增）")
    p_cleanup.add_argument(
        "--hours", type=_positive_int, default=24, help="超过 N 小时的记忆将被清理，默认 24"
    )
    p_cleanup.add_argument(
        "--layer",
        "-l",
        default="sensory",
        choices=["sensory", "short_term", "long_term", "permanent"],
        help="要清理的记忆层级，默认 sensory",
    )

    # v5.4.6 新增：归档命令
    p_archive = sub.add_parser("archive", help="自动归档过期记忆（v5.4.6 新增）")
    p_archive.add_argument(
        "--hours", type=_positive_int, default=24, help="超过 N 小时的记忆将被归档"
    )
    p_archive.add_argument(
        "--layer",
        "-l",
        default="sensory",
        choices=["sensory", "short_term"],
        help="要归档的记忆层级",
    )

    p_archived_list = sub.add_parser(
        "archived-list", help="列出归档记忆（v5.4.6 新增）"
    )
    p_archived_list.add_argument("--layer", "-l", help="按层级过滤")
    p_archived_list.add_argument("--category", "-c", help="按分类过滤")
    p_archived_list.add_argument("--limit", "-n", type=_positive_int, default=20, help="返回数量")

    p_archived_restore = sub.add_parser(
        "archived-restore", help="从归档恢复记忆（v5.4.6 新增）"
    )
    p_archived_restore.add_argument("archive_id", help="归档记录 ID")

    p_archived_purge = sub.add_parser(
        "archived-purge", help="永久删除过期归档记忆（v5.4.6 新增）"
    )
    p_archived_purge.add_argument(
        "--older-than-days", type=_positive_int, default=90, help="归档超过 N 天的永久删除"
    )

    # v5.4.6 新增：Obsidian 导出
    p_export_obsidian = sub.add_parser(
        "export-obsidian", help="导出为 Obsidian Vault 格式（v5.4.6 新增）"
    )
    p_export_obsidian.add_argument(
        "output_dir", help="输出目录（Obsidian vault 根目录）"
    )
    p_export_obsidian.add_argument("--category", "-c", help="按分类筛选")
    p_export_obsidian.add_argument(
        "--layer",
        "-l",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="按层级筛选",
    )
    p_export_obsidian.add_argument(
        "--starred", action="store_true", help="仅导出收藏记忆"
    )

    p_batch_add = sub.add_parser("batch-add", help="从文件批量添加记忆（v5.1.3 新增）")
    p_batch_add.add_argument("input", help="输入 JSON 文件路径")

    p_import_url = sub.add_parser(
        "import-url", help="从 URL 导入网页内容（v5.1.3 新增）"
    )
    p_import_url.add_argument("url", help="要导入的网页 URL")
    p_import_url.add_argument("--category", "-c", default="web", help="分类")
    p_import_url.add_argument("--tags", "-t", nargs="+", help="标签")
    p_import_url.add_argument(
        "--layer",
        "-l",
        default="short_term",
        choices=["sensory", "short_term", "long_term", "permanent"],
        type=str.lower,
        help="记忆层级",
    )

    # ===== 记忆关联命令（v5.2.5 新增）=====
    p_link = sub.add_parser("link", help="创建记忆关联（双向，v5.2.5 新增）")
    p_link.add_argument("source_id", help="源记忆 ID")
    p_link.add_argument("target_id", help="目标记忆 ID")
    p_link.add_argument(
        "--type",
        "-t",
        default="related",
        choices=["related", "depends_on", "extends", "contradicts"],
        help="关联类型（related/depends_on/extends/contradicts，默认 related）",
    )
    p_link.add_argument("--note", "-n", default="", help="关联备注（最多 500 字）")

    p_links = sub.add_parser("links", help="列出记忆的所有关联（v5.2.5 新增）")
    p_links.add_argument("memory_id", help="记忆 ID")

    p_unlink = sub.add_parser("unlink", help="删除记忆关联（v5.2.5 新增）")
    p_unlink.add_argument("link_id", help="关联 ID")

    # ===== 置顶命令（v5.2.5 新增）=====
    p_pin = sub.add_parser("pin", help="置顶记忆（v5.2.5 新增）")
    p_pin.add_argument("memory_id", help="记忆 ID")

    p_unpin = sub.add_parser("unpin", help="取消置顶（v5.2.5 新增）")
    p_unpin.add_argument("memory_id", help="记忆 ID")

    p_pinned = sub.add_parser("pinned", help="列出所有置顶记忆（v5.2.5 新增）")
    p_pinned.add_argument(
        "--limit", "-l", type=_positive_int, default=50, help="数量限制（默认 50）"
    )

    # ===== 记忆版本历史命令（v5.2.7 新增）=====
    p_history = sub.add_parser("history", help="查看记忆的修改历史（v5.2.7 新增）")
    p_history.add_argument("memory_id", help="记忆 ID")
    p_history.add_argument(
        "--limit", "-l", type=_positive_int, default=50, help="返回版本数量上限"
    )

    p_rollback = sub.add_parser(
        "rollback", help="回滚记忆到指定历史版本（v5.2.7 新增）"
    )
    p_rollback.add_argument("version_id", help="目标版本 ID")

    # ===== v5.2.8 新增命令 =====
    p_export_csv = sub.add_parser("export-csv", help="导出记忆为 CSV（v5.2.8 新增）")
    p_export_csv.add_argument(
        "--output", "-o", default="./data/memory_export.csv", help="输出文件路径"
    )
    p_export_csv.add_argument("--category", "-c", help="限定分类")
    p_export_csv.add_argument(
        "--include-private",
        action="store_true",
        help="包含 PRIVATE/STRICT 记忆（默认排除）",
    )

    p_diff = sub.add_parser("diff", help="对比记忆版本差异（v5.2.8 新增）")
    p_diff.add_argument("memory_id", help="记忆 ID")
    p_diff.add_argument(
        "--version-id",
        "-v",
        dest="version_id",
        default="",
        help="历史版本 ID（默认：最新历史版本 vs 当前内容）",
    )
    p_diff.add_argument(
        "--against", default="", help="第二个版本 ID（两个历史版本互相比较）"
    )

    # ===== 多 Agent 记忆空间命令（v6.0.0 起为正式能力）=====
    p_space_create = sub.add_parser(
        "space-create", help="创建多 Agent 记忆空间"
    )
    p_space_create.add_argument("name", help="空间名称（唯一）")
    p_space_create.add_argument("--desc", default="", help="空间描述")
    p_space_create.add_argument(
        "--policy",
        default="shared",
        choices=["shared", "broadcast"],
        help="空间策略：shared=成员协作 / broadcast=仅 owner 可写",
    )
    p_space_create.add_argument("--agent", default="cli", help="Owner Agent ID")

    p_space_list = sub.add_parser(
        "space-list", help="列出记忆空间"
    )
    p_space_list.add_argument(
        "--mine", action="store_true", help="仅列出我（--agent）加入的空间"
    )
    p_space_list.add_argument("--agent", default="cli", help="Agent ID")

    p_space_join = sub.add_parser(
        "space-join", help="以 reader 身份加入记忆空间"
    )
    p_space_join.add_argument("space", help="空间 ID 或名称")
    p_space_join.add_argument("--agent", default="cli", help="Agent ID")

    p_space_add_member = sub.add_parser(
        "space-add-member", help="添加空间成员（仅 owner）"
    )
    p_space_add_member.add_argument("space", help="空间 ID 或名称")
    p_space_add_member.add_argument("member_agent", help="要添加的 Agent ID")
    p_space_add_member.add_argument(
        "--role",
        default="reader",
        choices=["editor", "reader"],
        help="成员角色（owner 角色暂不支持转移）",
    )
    p_space_add_member.add_argument(
        "--agent", default="cli", help="操作者 Agent ID（须为 owner）"
    )

    p_space_share = sub.add_parser(
        "space-share", help="共享记忆到空间"
    )
    p_space_share.add_argument("space", help="空间 ID 或名称")
    p_space_share.add_argument("memory_id", help="要共享的记忆 ID")
    p_space_share.add_argument("--agent", default="cli", help="操作者 Agent ID")

    p_space_memories = sub.add_parser(
        "space-memories", help="列出空间中的共享记忆"
    )
    p_space_memories.add_argument("space", help="空间 ID 或名称")
    p_space_memories.add_argument("--agent", default="cli", help="Agent ID")
    p_space_memories.add_argument(
        "--limit", "-n", type=_positive_int, default=50, help="数量限制"
    )

    p_space_stats = sub.add_parser(
        "space-stats", help="记忆空间统计"
    )
    p_space_stats.add_argument(
        "space", nargs="?", default="", help="空间 ID 或名称（省略则全局统计）"
    )
    p_space_stats.add_argument("--agent", default="cli", help="Agent ID")

    # ===== v6.0.0 正式版：v6 端口 + 6G AI 记忆预览命令 =====
    sub.add_parser(
        "v6-status", help="查看 v6 端口总览（多 Agent 协作 + 6G AI 记忆预览，正式版）"
    )

    p_preview_open = sub.add_parser(
        "preview-open", help="开启 6G 预览通道（与稳定版并行，互不污染）"
    )
    p_preview_open.add_argument("--name", default="", help="通道名称")

    p_preview_close = sub.add_parser(
        "preview-close", help="关闭并清理 6G 预览通道"
    )
    p_preview_close.add_argument("channel", help="预览通道 ID")
    p_preview_close.add_argument("--keep-files", action="store_true",
                                 help="只标记关闭，保留独立预览库文件（purge=False）")

    p_preview_list = sub.add_parser(
        "preview-list", help="列出 6G 预览通道"
    )
    p_preview_list.add_argument(
        "--all", action="store_true", help="包含已关闭通道"
    )

    p_preview_distill = sub.add_parser(
        "preview-distill",
        help="6G 上下文蒸馏：分层摘要 + Token 压缩（HIGH 保留全文）",
    )
    p_preview_distill.add_argument(
        "memory_ids", nargs="+", help="要蒸馏的记忆 ID 列表"
    )
    p_preview_distill.add_argument(
        "--max-tokens", "-t", type=_positive_int, default=2000, help="Token 预算上限"
    )

    sub.add_parser(
        "preview-index", help="6G 增量索引统计（写入即索引的近实时召回指标）"
    )

    p_preview_timeline = sub.add_parser(
        "preview-timeline", help="6G 单记忆时间线（版本历史 + 演变 + 审计足迹）"
    )
    p_preview_timeline.add_argument("memory_id", help="记忆 ID")

    # ===== v5.3.7 新增 Agent 记忆命令 =====
    p_mem_importance = sub.add_parser(
        "memory-importance", help="记忆重要度分析（v5.3.7 新增）"
    )
    p_mem_importance.add_argument("agent", help="Agent ID")
    p_mem_importance.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯窗口天数（1-365）"
    )

    p_mem_context = sub.add_parser(
        "memory-context", help="上下文记忆注入（v5.3.7 新增）", parents=[json_parser]
    )
    p_mem_context.add_argument("agent", help="Agent ID")
    p_mem_context.add_argument("query", help="查询文本")
    p_mem_context.add_argument(
        "--max-tokens", "-t", type=_positive_int, default=4000, help="token 预算上限（500-32000）"
    )

    p_agent_emotion = sub.add_parser(
        "agent-emotion", help="Agent 情感追踪（v5.3.7 新增）"
    )
    p_agent_emotion.add_argument("agent", help="Agent ID")
    p_agent_emotion.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    # ===== v5.3.7 新增 AI 短剧命令 =====
    p_genre_trend = sub.add_parser(
        "drama-genre-trend", help="短剧类型趋势分析（v5.3.7 新增）"
    )
    p_genre_trend.add_argument(
        "--days", "-d", type=_positive_int, default=90, help="回溯窗口天数（1-365）"
    )

    p_binge_score = sub.add_parser(
        "drama-binge-score", help="追剧粘性评分（v5.3.7 新增）"
    )
    p_binge_score.add_argument("drama_id", help="短剧 ID")

    p_char_rel = sub.add_parser(
        "char-relationship", help="角色关系深度分析（v5.3.7 新增）"
    )
    p_char_rel.add_argument("drama_id", help="短剧 ID")
    p_char_rel.add_argument("char1", help="角色 1 ID")
    p_char_rel.add_argument("char2", help="角色 2 ID")

    # ===== v5.4.1 新增 Agent 记忆命令 =====
    p_mem_reflection = sub.add_parser(
        "memory-reflection", help="记忆反思（v5.4.1 新增）", parents=[json_parser]
    )
    p_mem_reflection.add_argument("agent", help="Agent ID")
    p_mem_reflection.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯窗口天数（1-365）"
    )

    p_mem_lineage = sub.add_parser(
        "memory-lineage", help="记忆血缘溯源（v5.4.1 新增）", parents=[json_parser]
    )
    p_mem_lineage.add_argument("memory_id", help="记忆 ID")

    p_mem_reinforce = sub.add_parser(
        "memory-reinforce", help="记忆强化候选（v5.4.1 新增）", parents=[json_parser]
    )
    p_mem_reinforce.add_argument("agent", help="Agent ID")
    p_mem_reinforce.add_argument(
        "--days", "-d", type=_positive_int, default=90, help="回溯窗口天数（1-365）"
    )
    p_mem_reinforce.add_argument(
        "--limit", "-l", type=_positive_int, default=10, help="返回候选上限（1-50）"
    )

    # ===== v5.5.8 新增 memory-diff 命令 =====
    p_mem_diff = sub.add_parser(
        "memory-diff",
        help="对比两个记忆版本的差异（v5.5.8 新增）",
        parents=[json_parser],
    )
    p_mem_diff.add_argument("version_a", help="版本 A 的 ID")
    p_mem_diff.add_argument("version_b", help="版本 B 的 ID")

    # ===== v5.4.1 新增 AI 短剧命令 =====
    p_plot_thread = sub.add_parser(
        "drama-plot-thread", help="剧情伏笔线索追踪（v5.4.1 新增）"
    )
    p_plot_thread.add_argument("drama_id", help="短剧 ID")

    p_episode_curve = sub.add_parser(
        "drama-episode-curve", help="分集张力曲线（v5.4.1 新增）"
    )
    p_episode_curve.add_argument("drama_id", help="短剧 ID")

    p_screen_time = sub.add_parser(
        "drama-screen-time", help="角色戏份平衡分析（v5.4.1 新增）"
    )
    p_screen_time.add_argument("drama_id", help="短剧 ID")

    # ===== v5.4.2 新增联邦 ACL 命令 =====
    p_acl_add = sub.add_parser("fed-acl-add", help="联邦 ACL：添加规则（v5.4.2 新增）")
    p_acl_add.add_argument(
        "--principal", "-p", required=True, help="主体（peer ID 或 * 表示任意节点）"
    )
    p_acl_add.add_argument(
        "--resource",
        "-r",
        required=True,
        help="资源表达式：all / memory:<id> / category:<名> / tag:<名>",
    )
    p_acl_add.add_argument(
        "--operations",
        "-o",
        default="read",
        help="操作：read/write/reshare/*（逗号分隔，默认 read）",
    )
    p_acl_add.add_argument(
        "--effect",
        "-e",
        default="allow",
        choices=["allow", "deny"],
        help="效果（默认 allow）",
    )
    p_acl_add.add_argument(
        "--priority", type=_positive_int, default=100, help="优先级（越大越先评估，默认 100）"
    )
    p_acl_add.add_argument(
        "--trust-min",
        type=float,
        default=0.0,
        help="peer 信任阈值（0-1，默认 0 不校验）",
    )
    p_acl_add.add_argument(
        "--expires-hours", type=float, default=None, help="规则有效时长（小时）"
    )
    p_acl_add.add_argument("--note", "-n", default="", help="备注")

    p_acl_remove = sub.add_parser(
        "fed-acl-remove", help="联邦 ACL：删除规则（v5.4.2 新增）"
    )
    p_acl_remove.add_argument("rule_id", help="规则 ID")

    p_acl_list = sub.add_parser(
        "fed-acl-list", help="联邦 ACL：规则列表（v5.4.2 新增）"
    )
    p_acl_list.add_argument(
        "--principal", "-p", default=None, help="按主体过滤（含通配规则）"
    )
    p_acl_list.add_argument(
        "--effect", "-e", default=None, choices=["allow", "deny"], help="按效果过滤"
    )
    p_acl_list.add_argument(
        "--limit", "-l", type=_positive_int, default=200, help="返回上限（默认 200）"
    )

    p_acl_check = sub.add_parser(
        "fed-acl-check", help="联邦 ACL：访问评估（v5.4.2 新增）"
    )
    p_acl_check.add_argument("peer", help="Peer ID")
    p_acl_check.add_argument("memory_id", help="记忆 ID")
    p_acl_check.add_argument(
        "--operation",
        "-o",
        default="read",
        choices=["read", "write", "reshare"],
        help="操作（默认 read）",
    )
    p_acl_check.add_argument(
        "--trust", type=float, default=None, help="peer 信任度（0-1）"
    )
    p_acl_check.add_argument(
        "--category", default=None, help="记忆分类（参与 category 规则匹配）"
    )
    p_acl_check.add_argument(
        "--tags", nargs="+", default=None, help="记忆标签（参与 tag 规则匹配）"
    )

    sub.add_parser("fed-acl-stats", help="联邦 ACL：统计（v5.4.2 新增）")

    # ===== v5.4.2 新增共享冲突命令 =====
    p_cfl_list = sub.add_parser("share-conflicts", help="共享冲突：列表（v5.4.2 新增）")
    p_cfl_list.add_argument(
        "--status",
        "-s",
        default=None,
        choices=["open", "resolved", "dismissed"],
        help="按状态过滤",
    )
    p_cfl_list.add_argument(
        "--limit", "-l", type=_positive_int, default=50, help="返回上限（默认 50）"
    )

    p_cfl_resolve = sub.add_parser(
        "share-conflict-resolve", help="共享冲突：解决（v5.4.2 新增）"
    )
    p_cfl_resolve.add_argument("conflict_id", help="冲突 ID")
    p_cfl_resolve.add_argument(
        "--strategy", "-s", required=True, choices=["lww", "keep_both"], help="解决策略"
    )
    p_cfl_resolve.add_argument("--actor", "-a", default="", help="操作者")

    p_cfl_dismiss = sub.add_parser(
        "share-conflict-dismiss", help="共享冲突：关闭（v5.4.2 新增）"
    )
    p_cfl_dismiss.add_argument("conflict_id", help="冲突 ID")
    p_cfl_dismiss.add_argument("--actor", "-a", default="", help="操作者")

    sub.add_parser(
        "share-conflict-stats", help="共享冲突：统计（v5.4.2 新增）"
    )

    # ===== v5.4.3 新增 Agent 记忆命令 =====
    p_influence_map = sub.add_parser(
        "agent-influence", help="Agent 记忆影响力图谱（v5.4.3 新增）"
    )
    p_influence_map.add_argument("agent", help="Agent ID")
    p_influence_map.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    p_memory_overlap = sub.add_parser(
        "memory-overlap", help="记忆重叠分析（v5.4.3 新增）"
    )
    p_memory_overlap.add_argument("agent_a", help="Agent A ID")
    p_memory_overlap.add_argument("agent_b", help="Agent B ID")
    p_memory_overlap.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    p_conflict_graph = sub.add_parser(
        "conflict-graph", help="记忆冲突检测图（v5.4.3 新增）"
    )
    p_conflict_graph.add_argument("agent", help="Agent ID")
    p_conflict_graph.add_argument(
        "--days", "-d", type=_positive_int, default=30, help="回溯天数（1-365）"
    )

    # ===== v5.4.3 新增 AI 短剧命令 =====
    p_quote_map = sub.add_parser("drama-quote-map", help="经典台词地图（v5.4.3 新增）")
    p_quote_map.add_argument("drama_id", help="短剧 ID")

    p_char_growth = sub.add_parser(
        "char-growth", help="角色成长深度分析（v5.4.3 新增）"
    )
    p_char_growth.add_argument("drama_id", help="短剧 ID")
    p_char_growth.add_argument("character_id", help="角色 ID")

    p_scene_rhythm = sub.add_parser("scene-rhythm", help="场景节奏分析（v5.4.3 新增）")
    p_scene_rhythm.add_argument("drama_id", help="短剧 ID")

    # ===== v5.3.9 新增五大能力 CLI =====
    p_intent_router = sub.add_parser(
        "intent-router", help="意图分类路由（v5.3.9 新增）", parents=[json_parser]
    )
    p_intent_router.add_argument("text", help="要分类的文本（用引号包裹）")
    p_intent_router.add_argument("--force", help="强制指定意图 ID 用于 debug")

    p_conflict_scan = sub.add_parser(
        "conflict-scan",
        help="矛盾扫描 + 自动衰减（v5.3.9 新增）",
        parents=[json_parser],
    )
    p_conflict_scan.add_argument("--category", help="只扫描指定类别")
    p_conflict_scan.add_argument(
        "--limit", type=_positive_int, default=500, help="扫描最多多少条记忆"
    )
    p_conflict_scan.add_argument(
        "--apply-decay",
        action="store_true",
        help="应用衰减动作（降低重要性 + 打 conflict 标签）",
    )

    p_skill_extract = sub.add_parser(
        "skill-extract",
        help="从记忆抽取可复用技能模板（v5.3.9 新增）",
        parents=[json_parser],
    )
    p_skill_extract.add_argument("--category", help="只抽取指定类别")
    p_skill_extract.add_argument(
        "--limit", type=_positive_int, default=2000, help="处理最多多少条记忆"
    )
    p_skill_extract.add_argument(
        "--min-cluster", type=_positive_int, default=2, help="最小聚类规模（2+）"
    )

    p_rerank_search = sub.add_parser(
        "rerank-search",
        help="混合检索（查询扩展 + Cross-Encoder 风格重排）（v5.3.9 新增）",
        parents=[json_parser],
    )
    p_rerank_search.add_argument("query", help="查询文本")
    p_rerank_search.add_argument(
        "--top", type=_positive_int, default=10, help="返回 Top N 条（默认 10）"
    )
    p_rerank_search.add_argument(
        "--no-expand", action="store_true", help="关闭查询扩展"
    )
    p_rerank_search.add_argument(
        "--no-rerank", action="store_true", help="关闭 Cross-Encoder 风格重排"
    )

    p_session_focus = sub.add_parser(
        "session-focus",
        help="会话焦点聚类 + 漂移检测（v5.3.9 新增）",
        parents=[json_parser],
    )
    p_session_focus.add_argument(
        "--messages",
        "-m",
        action="append",
        required=True,
        help='消息条目 "role:内容"，可多次传入',
    )
    p_session_focus.add_argument(
        "--window", type=_positive_int, default=40, help="滑动窗口大小（默认 40）"
    )
    p_session_focus.add_argument(
        "--augment", help="若指定，输出针对该 query 的增强查询"
    )

    # ===== v5.4.5 新增向量检索命令 =====
    p_rebuild_emb = sub.add_parser(
        "rebuild-embeddings",
        help="重建/增量构建嵌入向量（v5.4.5 新增，v5.4.6 增量模式）",
    )
    p_rebuild_emb.add_argument(
        "--batch-size", "-b", type=_positive_int, default=100, help="批量编码大小（默认 100）"
    )
    p_rebuild_emb.add_argument(
        "--full", action="store_true", help="全量重建（默认仅处理缺失项）"
    )

    sub.add_parser(
        "embedding-status", help="查看嵌入向量状态（v5.4.5 新增）"
    )

    # v6.9.15「记忆就是文件」：文件工作区（mirror/sync/rebuild/search/expand）
    p_ws = sub.add_parser(
        "workspace",
        help="文件工作区：记忆是普通 Markdown，躺在工作区里（v6.9.15 新增）",
    )
    p_ws.add_argument(
        "action",
        choices=["mirror", "sync", "rebuild", "search", "expand"],
        help="mirror=库→文件 | sync=文件→库 | rebuild=从文件重建派生索引"
             " | search=带坐标检索 | expand=沿路径展开",
    )
    p_ws.add_argument("--dir", "-d", required=True, help="工作区根目录")
    p_ws.add_argument("query", nargs="?", default="",
                      help="search 的查询文本（仅 search）")
    p_ws.add_argument("--path", default="",
                      help="expand 的文件相对路径（仅 expand）")
    p_ws.add_argument("--line", type=_positive_int, default=0,
                      help="expand 的锚行号（绝对行号，仅 expand）")
    p_ws.add_argument("--k", type=_positive_int, default=10,
                      help="search 返回条数（默认 10）")
    p_ws.add_argument("--lines", type=_positive_int, default=5,
                      help="search 片段行数（默认 5）")
    p_ws.add_argument("--before", type=_positive_int, default=5,
                      help="expand 向前行数（默认 5）")
    p_ws.add_argument("--after", type=_positive_int, default=25,
                      help="expand 向后行数（默认 25）")
    p_ws.add_argument(
        "--force", action="store_true",
        help="rebuild 时先清空库再从文件重建（破坏性，文件不受影响）")
    p_ws.add_argument(
        "--json", action="store_true",
        help="以 JSON 输出（契约稳定，供脚本消费）")

    # v6.9.25 插件生态 v1：plugin list|info|install|uninstall|create|search
    p_plug = sub.add_parser(
        "plugin",
        help="插件生态：词包等扩展的安装与管理（v6.9.25 新增）",
    )
    p_plug.add_argument(
        "action",
        choices=["list", "info", "install", "uninstall", "create", "search"],
        help="list=列出插件 | info=详情 | install=安装本地插件目录 | "
             "uninstall=卸载用户插件 | create=生成脚手架 | search=查 registry",
    )
    p_plug.add_argument("name", nargs="?", default="",
                        help="插件名（info/uninstall/create/search）")
    p_plug.add_argument("src", nargs="?", default="",
                        help="插件源目录（install）")

    return parser
