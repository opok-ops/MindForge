# MindForge MCP server — stdio transport (MCP 2024-11-05, JSON-RPC over stdio)
#
# 构建方式：从本地源码安装（不使用浮动 PyPI 版本 mindforge-memory>=6.8），
# 确保镜像内的 CLI / daemon / MCP / 核心修复与当前源码严格一致。
# 在仓库根目录执行：
#   docker build -t mindforge:local .
#
# 运行与持久化：
#   - 默认数据库路径为 /data/memory.db（与 ENTRYPOINT/CMD 的 --db-path 一致），
#     密钥文件默认解析为 /data/.key；务必挂载持久卷：
#       docker run -i --rm -v mf-data:/data mindforge:local
#   - 容器以非 root 用户 mindforge（uid/gid 10001）运行，/data 已 chown 给该用户；
#     若挂载宿主机目录，请预先 `chown 10001:10001` 保证可写。
#   - 加密库解锁：MCP 支持经环境变量 MINDFORGE_PASSWORD 注入密码（勿写入镜像层），
#     生产环境建议通过 Docker/K8s secret 挂载或 --env-file 注入：
#       docker run -i --rm -v mf-data:/data -e MINDFORGE_PASSWORD=... mindforge:local
#
# 检索模式：MINDFORGE_EMBEDDING_BACKEND=none（零 ML 重依赖、无网络外发，
# 走 TF-IDF + FTS5 + Fuzzy 本地检索；none 后端由 core/embedding.py 注册）。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    MINDFORGE_EMBEDDING_BACKEND=none

# 精确拷贝源码安装所需文件（不 COPY 整个仓库/.git，也无需额外 .dockerignore）。
# py-modules 包含根目录 MindForge.py，package-data 含 mindforge 内 SQL/JSON。
COPY pyproject.toml setup.py README.md MindForge.py /tmp/mindforge-src/
COPY mindforge /tmp/mindforge-src/mindforge

# 安装本地源码并清理构建目录；同时预建非 root 用户与数据目录
RUN pip install --no-cache-dir /tmp/mindforge-src \
    && rm -rf /tmp/mindforge-src \
    && groupadd --gid 10001 mindforge \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin mindforge \
    && mkdir -p /data \
    && chown -R mindforge:mindforge /data /home/mindforge

# 数据目录与默认挂载点声明
VOLUME ["/data"]

# 非 root 运行（uid 10001）
USER mindforge

# 健康检查：MCP 为 stdio 传输、无 HTTP 端口，这里以 Python 存活探针检查
# 核心入口可解析、数据目录存在且对当前非 root 用户可写。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,shutil,sys; sys.exit(0 if os.path.isdir('/data') and os.access('/data', os.W_OK) and shutil.which('MindForge-mcp') else 1)"]

# 零 ML 依赖模式：TF-IDF + FTS5 + Fuzzy 三路检索
ENTRYPOINT ["MindForge-mcp"]
CMD ["--db-path", "/data/memory.db"]
