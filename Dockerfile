# MindForge MCP server — stdio transport (MCP 2024-11-05, JSON-RPC over stdio)
#
# 用途：Glama 等 MCP 目录的 Docker 冒烟检查——镜像内 pip 装包，
# 入口 MindForge-mcp 起 stdio 服务，响应 initialize/tools-list 即通过。
# 数据落在容器内临时路径（默认 ~/.MindForge/），不外发任何数据。
#
# 一行命令体验（30 秒看到记忆生效，镜像发布后可用）：
#   docker run --rm --entrypoint MindForge <image> demo
# demo 用一次性临时库，两个独立进程演示「教一句话 → 关掉 → 新进程召回」，
# 不落任何持久卷。发布镜像的 CI 工作流因 PAT 缺 workflow scope 暂缓，
# 与 [tool.ruff] CI lint 步骤一同在 12.28 Classic PAT 就绪后上线。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MINDFORGE_EMBEDDING_BACKEND=none

RUN pip install --no-cache-dir "mindforge-memory>=6.8"

# 零依赖模式：TF-IDF + FTS5 + Fuzzy 三路检索，无 ML 依赖、无网络调用
ENTRYPOINT ["MindForge-mcp"]
CMD ["--db-path", "/data/memory.db"]
