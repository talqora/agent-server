# game-server 镜像:python:3.12-slim + venv + pip。
#
# 构建上下文 = **仓库根**(需要 requirements.lock.txt / packages/agent-core / apps/game-server):
#   docker build -f apps/game-server/Dockerfile -t game-server:local .
# 角色由入口决定(同镜像双角色):
#   HTTP   → 默认 CMD(先 alembic upgrade head 再起 game-http)
#   worker → compose 覆盖 command 为 game-worker(不迁移)
#
# 关于 Playwright(P1 的 L2/L3 浏览器沙箱):
#   本镜像装 pip 依赖(playwright 包本身轻量),但**不装浏览器二进制**——生产默认
#   GAME_VERIFY_LEVELS=l1,不需要浏览器。若要在服务端启用 L2/L3,二选一:
#     ① 本 Dockerfile 末尾加 `RUN playwright install --with-deps chromium`(+300MB);
#     ② 独立沙箱服务(推荐,产物托管后的 P2 再做)。
#
# 注意:
# - 两阶段 venv 路径必须一致(/app/.venv);
# - 依赖安装用 pip(曾踩坑:uv 0.12/0.13 在 Linux x86_64 上 uv sync 于 Built 后死锁卡死);
# - PyPI 走阿里云镜像(南京服务器直连 pypi.org 极慢;清华 TUNA 对该服务器 IP 403 限流)。

# ========== 阶段一:依赖构建 ==========
FROM python:3.12-slim AS builder

WORKDIR /app
RUN python -m venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

COPY requirements.lock.txt ./
COPY packages/agent-core ./packages/agent-core
COPY apps/game-server ./apps/game-server
# workspace 依赖齐全性:requirements 含 ./apps/rag-server 路径引用,需同上下文
COPY apps/rag-server ./apps/rag-server

# 锁文件即真相(含 hash 校验);本地包不能进 requirements(pip 对目录路径无法验 hash),
# 故单独装:--no-deps 依赖已在 requirements 里,按 agent-core → 业务包顺序
RUN pip install --no-cache-dir -r requirements.lock.txt \
    && pip install --no-cache-dir --no-deps ./packages/agent-core ./apps/rag-server ./apps/game-server

# ========== 阶段二:运行 ==========
FROM python:3.12-slim

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# 不装 curl:健康检查由 compose 用 python urllib 探活(基础镜像自带 python)。

COPY --from=builder /app/.venv /app/.venv
# alembic.ini + alembic/ + templates/ 在运行期需要(迁移 / 构件资产随包)
COPY --from=builder /app/apps/game-server /app/apps/game-server

WORKDIR /app/apps/game-server
EXPOSE 3102

# HTTP 角色:先应用迁移(幂等,schema=game)再起服务;worker 由 compose 覆盖 command
CMD ["sh", "-c", "alembic upgrade head && game-http"]
