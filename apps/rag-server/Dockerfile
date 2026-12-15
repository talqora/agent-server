# rag-server 镜像:python:3.12-slim + venv + pip。
#
# 构建上下文 = **仓库根**(需要 requirements.lock.txt / packages/agent-core / apps/rag-server):
#   docker build -f apps/rag-server/Dockerfile -t rag-server:local .
# 角色由入口决定(同镜像双角色):
#   HTTP   → 默认 CMD(先 alembic upgrade head 再起 rag-http)
#   worker → compose 覆盖 command 为 rag-worker(不迁移)
#
# 注意:
# - 两阶段 venv 路径必须一致(/app/.venv)——console script 的 shebang 写死绝对路径;
# - 依赖安装用 pip(曾踩坑:uv 0.12/0.13 在 Linux x86_64 上 uv sync 于 Built 后死锁卡死,
#   下载停、进程 S 态,数小时不恢复;pip 无此问题);
# - PyPI 走阿里云镜像(南京服务器直连 pypi.org 极慢;清华 TUNA 对该服务器 IP 403 限流)。

# ========== 阶段一:依赖构建 ==========
FROM python:3.12-slim AS builder

WORKDIR /app
# venv 路径与运行阶段一致(console script shebang 兼容)
RUN python -m venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

COPY requirements.lock.txt ./
COPY packages/agent-core ./packages/agent-core
COPY apps/rag-server ./apps/rag-server
# [2026-12-13] game-server 停用:本镜像不再 COPY/安装它(否则要求构建上下文带 apps/game-server,
# 而 CI 已不再 scp 该目录 → COPY 报 "/apps/game-server: not found" 导致整个部署失败)。
# 锁文件同步改为只导出 rag 依赖:uv export --format requirements-txt --no-dev --no-editable
#   --package rag-server --no-emit-workspace --locked -o requirements.lock.txt
# 恢复游戏模块时:game 镜像自己装 game-server 与 playwright,不要把 game 依赖倒灌回 rag 镜像。

# 锁文件即真相(含 hash 校验);本地包不能进 requirements(pip 对目录路径无法验 hash),
# 故单独装:--no-deps 依赖已在 requirements 里,按 agent-core → 业务包顺序
RUN pip install --no-cache-dir -r requirements.lock.txt \
    && pip install --no-cache-dir --no-deps ./packages/agent-core ./apps/rag-server

# ========== 阶段二:运行 ==========
FROM python:3.12-slim

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# 不装 curl:健康检查由 compose 用 python urllib 探活(基础镜像自带 python)。
# 曾踩坑:apt 直连 deb.debian.org 装 curl 花了 20 分钟拖垮首次构建。

COPY --from=builder /app/.venv /app/.venv
# alembic.ini + alembic/ 在运行期要用于迁移
COPY --from=builder /app/apps/rag-server /app/apps/rag-server

WORKDIR /app/apps/rag-server
EXPOSE 3101

# HTTP 角色:先应用迁移(幂等)再起服务;worker 由 compose 覆盖 command(见 docker-compose.prod.yml)
CMD ["sh", "-c", "alembic upgrade head && rag-http"]
