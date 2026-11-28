# game-server 镜像:python:3.12-slim + uv(与 rag-server 同款构建方式)。
#
# 构建上下文 = **仓库根**(需要 pyproject.toml / uv.lock / packages/agent-core / apps/game-server):
#   docker build -f apps/game-server/Dockerfile -t game-server:local .
# 角色由入口决定(同镜像双角色,对齐"双进程单镜像"):
#   HTTP   → 默认 CMD(先 alembic upgrade head 再起 game-http)
#   worker → compose 覆盖 command 为 game-worker(不迁移)
#
# 关于 Playwright(P1 的 L2/L3 浏览器沙箱):
#   本镜像装 pip 依赖(playwright 包本身轻量),但**不装浏览器二进制**——生产默认
#   GAME_VERIFY_LEVELS=l1,不需要浏览器。若要在服务端启用 L2/L3,二选一:
#     ① 本 Dockerfile 末尾加 `RUN playwright install --with-deps chromium`(+300MB);
#     ② 独立沙箱服务(推荐,产物托管后的 P2 再做)。
#
# 注意:两阶段的 venv 路径必须一致(/app/.venv)——venv 内 console script 的 shebang 写死绝对路径。

# ========== 阶段一:依赖构建(uv workspace,非可编辑安装 → 运行期与源码路径无关) ==========
FROM python:3.12-slim AS builder

# 国内服务器构建:默认 pypi.org 直连极慢,阿里云镜像加速(构建在南京服务器,不走 runner)。
ARG UV_VERSION=0.12.0
RUN pip install --no-cache-dir -i https://mirrors.aliyun.com/pypi/simple "uv==${UV_VERSION}"
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple

# 与运行阶段同路径(venv shebang 兼容)
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages/agent-core ./packages/agent-core
COPY apps/game-server ./apps/game-server
# uv workspace 的 members 必须齐全(根 pyproject 声明了 rag-server + game-server),
# 否则 `uv sync --all-packages` 报 "Distribution not found at .../apps/rag-server"。
# 只拷目录占位,不安装(运行阶段也只保留本服务)。
COPY apps/rag-server ./apps/rag-server

# --frozen:锁文件即真相;--no-dev:不带测试/类型检查工具;--no-editable:装成 wheel
RUN uv sync --frozen --no-dev --all-packages --no-editable

# ========== 阶段二:运行 ==========
FROM python:3.12-slim

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# curl:容器健康检查
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv /app/.venv
# alembic.ini + alembic/ + templates/ 在运行期需要(迁移 / 构件资产随包)
COPY --from=builder /app/apps/game-server /app/apps/game-server

WORKDIR /app/apps/game-server
EXPOSE 3102

# HTTP 角色:先应用迁移(幂等,schema=game)再起服务;worker 由 compose 覆盖 command
CMD ["sh", "-c", "alembic upgrade head && game-http"]
