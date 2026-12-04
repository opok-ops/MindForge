# Pull Request 提交说明 / Pull Request checklist

> 提交前请对照本清单。CI 门禁：测试矩阵（Ubuntu 3.10–3.13 + Windows 3.12）、
> `bandit -lll` High 0、SQL f-string lint、文档一致性守卫
> （`python scripts/check_docs_consistency.py`）。

## 变更类型 / Type

- [ ] 🐛 Bug 修复（附最小复现 / 新契约测试）
- [ ] ✨ 新功能
- [ ] 🔒 安全加固
- [ ] 📝 文档 / 传播（README、官网、LAUNCH.md）
- [ ] 🔧 构建 / CI / 依赖
- [ ] ♻️ 重构（不改行为）

## 必查项 / Must pass

- [ ] 新增/变更行为有契约测试（命名沿用 `tests/test_v<ver>_*.py` 惯例）
- [ ] 全量测试本地通过：`python -m pytest tests/ -q`
- [ ] `ruff check mindforge/ tests/ --select F,E9,B,PLE` 无输出
- [ ] `bandit -r mindforge/ -x tests,.venv,venv,website,examples -lll` High 0
- [ ] `python scripts/check_sql_fstring.py` PASS
- [ ] 版本变更时：`mindforge/core/version.py`、CHANGELOG、README（中英）、
      website、RELEASE.md、LAUNCH.md 与版本钉住测试同步，
      `check_docs_consistency.py` 全绿
- [ ] 默认行为不变：存量库字节级兼容、公开 API 无破坏性变更（除非是
      经 ADR 讨论的破坏性版本）
- [ ] 安全相关变更已在 SECURITY.md / CHANGELOG 说明威胁模型

## 说明 / Notes

- 设计取舍请写在 PR 描述里，而不是只放在代码注释。
- 涉及加密 / 隐私 / 权限模型的改动，请主动 @ 维护者 review。
