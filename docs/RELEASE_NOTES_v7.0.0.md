# MindForge 7.0.0 Release Notes（变更已随 v7.0.1 正式发布）

- **版本与状态**：`7.0.0`（原日期标记 `2026-12-28`）。`7.0.0` **未单独打 `v7.0.0` tag、未单独发布 PyPI**；其全部变更已随 2026-12-29 正式发布的 **`7.0.1`**（tag `v7.0.1`、GitHub Release、PyPI `mindforge-memory==7.0.1`）上线（PyPI 最新已是 `7.0.1`）。原“仅存在于本地分支、PyPI 停在 6.9.31”描述为提交时点快照，2026-12-29 回填。数据库 `schema_version` 保持 `2`。

## Breaking

1. **`MemoryConfig` 移除 10 个未接线字段**（政策 `VERSIONING_AND_DEPRECATION.md` §2.2 第 3 步）：`auto_consolidate`、`consolidate_interval_hours`、`forget_curve_enabled`、`vector_dim`、`max_short_term_items`、`sensory_buffer_size`、`sensory_retention_seconds`、`webhooks`、`webhook_secret`、`event_bus_enabled`。这些字段在 6.9.x 生产代码中无读取点；直接传关键字构造 `MemoryConfig` 现在抛 `TypeError`。
2. **`MemoryConfig` 设置 `kw_only=True`**：位置参数构造（如 `MemoryConfig("./x.db", None, False)`）一律抛 `TypeError`。

## 迁移要点

- 位置参数全部改为显式关键字参数（`db_path=`、`key_file=`、`encrypted=` 等）。
- 清理代码中的 10 个已删参数：巩固显式调用 `m.consolidate()`（或外部 cron 触发 CLI）；Webhook / 事件用 `EventBus.configure_from_dict`；嵌入维度由嵌入模型输出决定。
- 旧配置/备份恢复：`MemoryConfig.from_dict(d)` 与 `MindForge(**kwargs)` 对未知及已删键忽略并记录 warning 日志；`MindForge.restore_backup` 可直接恢复 6.9.x 标准备份 ZIP。完整步骤见 [UPGRADE_AND_MIGRATION.md](UPGRADE_AND_MIGRATION.md)。

## 其他变更与诚实边界

- 新增评测题数守恒不变量 `mindforge/bench/eval_integrity.py::check_conservation` 并接入 `benchmarks/locomo_ctxwin_eval.py`。
- 修复 `tests/test_v6935_bench.py` 的无占位符 f-string（ruff F541，6.9.35/6.9.36 CI lint 失败根因）；不补发 6.9.37，6.x 线不再重开。
- 新增契约 `tests/test_v700_config_removal.py`（9 项）与 `tests/test_v70_eval_conservation.py`（5 项），全量收集 2442 项。
- 未重跑 LoCoMo 外部 LLM 判分（API 欠费）；最新全量判分仍为 75.78%。Task State Pin 属 MINOR 新功能，计划留待 7.1.0 评估。
