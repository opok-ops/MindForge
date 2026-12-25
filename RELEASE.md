# 发布接口（PyPI）

> **模板说明**：本文件记录可复用的 PyPI 发布链路；下方「当前状态」已更新至 **v6.9.27**。发布新版本时版本真值始终以 `mindforge/core/version.py` 的 `__version__` 为准。

本文件记录 MindForge 的 PyPI 发布链路与当前状态，供后续版本复用。

## 发布链路（v6.1.2 起）

```
改 mindforge/core/version.py → CHANGELOG 补小节 → 文档守卫绿
        ↓
git tag vX.Y.Z && git push --tags
        ↓
release.yml      ：校验 tag ↔ version.py ↔ CHANGELOG 一致，
                  从 CHANGELOG 抽取正文创建 GitHub Release（--latest）
                  补发历史版本：workflow_dispatch 填 tag →
                  checkout 到该 tag、不带 --latest（不抢走 Latest）
        ↓
publish-pypi.yml ：三种触发互为补充——
                  ① workflow_run（Release 工作流成功且由 v* 标签触发；
                     补发历史版本的 dispatch run 不会误发）
                  ② 手动 release.published（网页手动发布 Release）
                  ③ workflow_dispatch（手动运行指定 ref，用于绕过 Release 直接补发）
                  → build → twine check →
                  PyPI（OIDC；已在 PyPI 的版本幂等跳过，重跑不 409）
```

## 当前状态（2026-12-25）

- 目标发布版本：`6.9.27`（标签 `v6.9.27`；打 tag 后由发布 workflow 创建 GitHub Release 并发布 PyPI）。
- 版本真值：`mindforge/core/version.py` 的 `__version__`；`pyproject.toml`
  通过 dynamic version 读取同一处。
- GitHub Releases Latest 与 PyPI 最新发布版本：由发布 workflow 在 tag 成功后同步到 `6.9.27`（发布前以 PyPI 实际最新版本为准）。
- PyPI 项目：`mindforge-memory`，已注册并启用 Trusted Publisher；
  Python 模块名 `mindforge.*`、CLI 入口与 `MindForge.py` 兼容层不受影响。
- 构建工具：`requirements-build.txt` 固定 build、twine、setuptools、wheel；
  `pyproject.toml` 的 build-system 依赖同步固定版本。
- 测试与安全门禁：以目标版本 CI 的测试矩阵、`bandit -lll`、运行时/开发依赖
  `pip-audit --strict` 和文档一致性守卫的最终结果为准。

## 发布步骤

1. 确认工作树干净，目标版本的全量验证通过。
2. 更新 `mindforge/core/version.py` 与 `CHANGELOG.md`，运行
   `python scripts/check_docs_consistency.py`。
3. 提交变更，创建并推送 `vX.Y.Z` 标签。
4. `release.yml` 自动创建 GitHub Release；`publish-pypi.yml` 随后构建、
   检查并上传 PyPI。
5. 如需补发历史版本，手动运行 `release.yml` 并填写历史 tag；不要追加
   `--latest`，避免改变最新版本指向。

## 验证发布成功

- 对应 Release 与 PyPI workflow 的结论均为 success。
- `https://pypi.org/pypi/mindforge-memory/json` 的 `info.version` 等于目标版本。
- 在干净环境执行 `pip install mindforge-memory==X.Y.Z`，然后运行
  `python -c "import mindforge; print(mindforge.__version__)"`。
