# MindForge MCP server — stdio transport (MCP 2024-11-05, JSON-RPC over stdio)
#
# 用途：Glama 等 MCP 目录的 Docker 冒烟检查——镜像内 pip 装包，
# 入口 MindForge-mcp 起 stdio 服务，响应 initialize/tools-list 即通过。
# 数据落在容器内临时路径（默认 ~/.MindForge/），不外发任何数据。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MINDFORGE_EMBEDDING_BACKEND=none

RUN pip install --no-cache-dir "mindforge-memory>=6.8"

# 零依赖模式：TF-IDF + FTS5 + Fuzzy 三路检索，无 ML 依赖、无网络调用
ENTRYPOINT ["MindForge-mcp"]
CMD ["--db-path", "/data/memory.db"]
