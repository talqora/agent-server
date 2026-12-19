# agent-server 本地开发编排(Python 版:rag-server + agent-core)
#
# 一键启动:  make dev
#   首次自动:建 env(apps/rag-server/.env)+ uv sync + 起中间件 + 迁移,
#   随后并发跑 rag-http(:3101)/ rag-worker,合并输出,Ctrl-C 一起停。
# 本地 LLM:若本机没有 Ollama / 真实 API key,另开终端 `make llm-stub`(协议级模拟,端口同 Ollama)。
# 其它:      make middleware / down / env / deps / migrate / llm-stub
#            make test / lint / proto
#
# 中间件(postgres/redis/pulsar/etcd/minio/milvus)跑 docker;业务跑宿主机热重载。
# 端口偏移见 docker/docker-compose.dev.yml(5433/6380/6650/19530/4566,避开 our-chat);
# LocalStack S3(minio 服务)同时供 Milvus 与本地 Agent 原始文档存储。

DEV_COMPOSE := docker/docker-compose.dev.yml
APP_DIR     := apps/rag-server
GAME_APP_DIR := apps/game-server

# 兼容两种 compose 实现:docker compose 插件 / docker-compose 独立二进制(colima 只带后者)。
COMPOSE ?= $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo "docker-compose")

.PHONY: dev middleware down env deps migrate llm-stub test lint docs-lint proto proto-sync start stop restart \
        game-env game-dev game-start game-stop game-restart game-smoke game-e2e

# 一键起全部:env/依赖就绪 → 起中间件 → 等 PG → 迁移 → 并发跑 http + worker(Ctrl-C 一起退出)
dev: env deps middleware
	@printf '⏳ 等待 PostgreSQL'; \
	until docker exec agent-postgres pg_isready -U agent >/dev/null 2>&1; do printf '.'; sleep 1; done; echo ' ✓'
	@printf '⏳ 等待 LocalStack S3'; \
	until [ "$$(docker inspect -f '{{.State.Health.Status}}' agent-minio 2>/dev/null)" = "healthy" ]; do printf '.'; sleep 1; done; echo ' ✓'
	@echo '⏩ 应用数据库迁移'; cd $(APP_DIR) && uv run alembic upgrade head
	@echo '▶ rag-http(HTTP):3101 · rag-worker(Ctrl-C 全部停止)'
	@trap 'kill 0' INT TERM EXIT; \
	( cd $(APP_DIR) && uv run rag-http ) & \
	( cd $(APP_DIR) && uv run rag-worker ) & \
	wait

# 只起中间件(postgres + redis + pulsar + etcd + minio + milvus)
middleware:
	$(COMPOSE) -f $(DEV_COMPOSE) up -d

# 停中间件
down:
	$(COMPOSE) -f $(DEV_COMPOSE) down

# 生成本地 env(幂等;不存在才建)
env:
	@test -f $(APP_DIR)/.env || { cp $(APP_DIR)/.env.example $(APP_DIR)/.env; echo "✓ 已生成 $(APP_DIR)/.env(按需改 LLM_* / JWT_SECRET)"; }

# 安装/同步依赖(uv workspace:rag-server + agent-core)
deps:
	uv sync --all-packages

# 应用数据库迁移(改模型后:先 alembic revision --autogenerate 再 upgrade)
migrate:
	cd $(APP_DIR) && uv run alembic upgrade head

# 本地 LLM 协议级 stub(OpenAI 兼容;无 Ollama/API key 时用于端到端联调)
# 仓库全局工具:rag-server 与 game-server 共用,保留在仓库根 tools/
llm-stub:
	uv run python tools/llm_stub.py

# 测试(单测/集成)。
# 分服务隔离跑:rag/game 的 ORM 模型同名(共用 agent-core Base 的 registry),
# 同一 pytest 进程同时 import 两侧会冲突,服务边界本就该分开测。
test:
	uv run pytest apps/rag-server
	uv run pytest apps/game-server

# 质量门禁:lint + 格式 + 严格类型
lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy apps/rag-server/src packages/agent-core/src

# 文档规范校验(front matter / 目录归类 / 相对链接;规则见 apps/rag-server/docs/文档规范.md)
docs-lint:
	uv run python apps/rag-server/tools/check_docs.py

# 从 proto 生成契约类型(TS 两份 + Python betterproto2;本地插件需 uv tool install betterproto2_compiler==0.10.0)
proto:
	buf generate

# 从 our-chat(canonical)同步 agent 域契约副本后重新生成。需 our-chat 与本仓库同级
proto-sync:
	rsync -a --delete ../our-chat/proto/ourchat/agent/ proto/ourchat/agent/
	buf generate

# 后台启动 rag-http + rag-worker(日志 /tmp/rag-*.log,pid /tmp/rag-*.pid)
start: env deps middleware
	@printf '⏳ 等待 PostgreSQL'; \
	until docker exec agent-postgres pg_isready -U agent >/dev/null 2>&1; do printf '.'; sleep 1; done; echo ' ✓'
	@printf '⏳ 等待 Milvus/Pulsar/LocalStack S3 就绪(冷启动较慢)'; \
	until [ "$$(docker inspect -f '{{.State.Health.Status}}' agent-milvus 2>/dev/null)" = "healthy" ] && \
	      [ "$$(docker inspect -f '{{.State.Health.Status}}' agent-pulsar 2>/dev/null)" = "healthy" ] && \
	      [ "$$(docker inspect -f '{{.State.Health.Status}}' agent-minio 2>/dev/null)" = "healthy" ]; do printf '.'; sleep 2; done; echo ' ✓'
	@echo '⏩ 应用数据库迁移'; cd $(APP_DIR) && uv run alembic upgrade head
	@echo '▶ 后台启动 rag-http:3101 + rag-worker'
	@( cd $(APP_DIR) && nohup uv run rag-http >> /tmp/rag-http.log 2>&1 & echo $$! > /tmp/rag-http.pid )
	@( cd $(APP_DIR) && nohup uv run rag-worker >> /tmp/rag-worker.log 2>&1 & echo $$! > /tmp/rag-worker.pid )
	@echo '✓ 已后台启动,日志 /tmp/rag-{http,worker}.log'

# 停止 rag-http + rag-worker
stop:
	@echo '▶ 停止 rag-http/rag-worker'
	@-lsof -tiTCP:3101 -sTCP:LISTEN | xargs kill 2>/dev/null || true
	@-pkill -f 'rag-http' 2>/dev/null || true
	@-pkill -f 'rag-worker' 2>/dev/null || true
	@echo '✓ 已停止'

# 一键重启更新:停 → 起
restart: stop start
	@echo '✓ 重启完成'

# ==================== game-server(AI 生成互动 H5 小游戏)====================
# 中间件复用 agent-server 同一套 docker(同库不同 schema),只多起 game-http/game-worker 两个角色。

# 生成 game-server 本地 env(幂等;不存在才建)
game-env:
	@test -f $(GAME_APP_DIR)/.env || { cp $(GAME_APP_DIR)/.env.example $(GAME_APP_DIR)/.env; echo "✓ 已生成 $(GAME_APP_DIR)/.env(按需改 LLM_* / JWT_SECRET)"; }

# 一键起 game 双角色:env/依赖就绪 → 起中间件 → 等 PG → 迁移 → 并发跑 game-http + game-worker
game-dev: game-env deps middleware
	@printf '⏳ 等待 PostgreSQL'; \
	until docker exec agent-postgres pg_isready -U agent >/dev/null 2>&1; do printf '.'; sleep 1; done; echo ' ✓'
	@echo '⏩ 应用数据库迁移(game schema)'; cd $(GAME_APP_DIR) && uv run alembic upgrade head
	@echo '▶ game-http(HTTP):3102 · game-worker(Ctrl-C 全部停止)'
	@trap 'kill 0' INT TERM EXIT; \
	( cd $(GAME_APP_DIR) && uv run game-http ) & \
	( cd $(GAME_APP_DIR) && uv run game-worker ) & \
	wait

# 后台启动 game-http + game-worker(日志 /tmp/game-*.log,pid /tmp/game-*.pid)
game-start: game-env deps middleware
	@printf '⏳ 等待 PostgreSQL'; \
	until docker exec agent-postgres pg_isready -U agent >/dev/null 2>&1; do printf '.'; sleep 1; done; echo ' ✓'
	@echo '⏩ 应用数据库迁移'; cd $(GAME_APP_DIR) && uv run alembic upgrade head
	@echo '▶ 后台启动 game-http:3102 + game-worker'
	@( cd $(GAME_APP_DIR) && nohup uv run game-http >> /tmp/game-http.log 2>&1 & echo $$! > /tmp/game-http.pid )
	@( cd $(GAME_APP_DIR) && nohup uv run game-worker >> /tmp/game-worker.log 2>&1 & echo $$! > /tmp/game-worker.pid )
	@echo '✓ 已后台启动,日志 /tmp/game-{http,worker}.log'

# 停止 game-http + game-worker
game-stop:
	@echo '▶ 停止 game-http/game-worker'
	@-lsof -tiTCP:3102 -sTCP:LISTEN | xargs kill 2>/dev/null || true
	@-pkill -f 'game-http' 2>/dev/null || true
	@-pkill -f 'game-worker' 2>/dev/null || true
	@echo '✓ 已停止'

# 一键重启更新 game 双角色(改代码/改 .env 后使用):停 → 迁移 → 后台起
# 不重跑 deps/middleware/等 PG(适合中间件已在跑的日常更新)
game-restart: game-stop
	@sleep 1
	@echo '⏩ 应用数据库迁移'; cd $(GAME_APP_DIR) && uv run alembic upgrade head
	@echo '▶ 后台重启 game-http:3102 + game-worker'
	@( cd $(GAME_APP_DIR) && nohup uv run game-http >> /tmp/game-http.log 2>&1 & echo $$! > /tmp/game-http.pid )
	@( cd $(GAME_APP_DIR) && nohup uv run game-worker >> /tmp/game-worker.log 2>&1 & echo $$! > /tmp/game-worker.pid )
	@sleep 3
	@if lsof -nP -iTCP:3102 -sTCP:LISTEN >/dev/null 2>&1; then \
		echo '✓ 已重启,game-http:3102 就绪,日志 /tmp/game-{http,worker}.log'; \
	else \
		echo '✗ 3102 未监听,请查看 /tmp/game-http.log'; \
	fi

# game-server 核心链路冒烟(不依赖中间件,自起 llm-stub)
game-smoke:
	uv run python apps/game-server/tools/game_smoke.py

# game-server 前端 e2e(需 talqora web(https:5173)/biz:3007/game 双角色/llm-stub 已启动)
game-e2e:
	uv run python apps/game-server/tools/game_e2e_web.py
