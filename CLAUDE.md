# agent-server — AI 工作入口

> 全局约束见 `~/.claude/CLAUDE.md`。本文件只给：定位 + 文档地图 + 跨服务约束 + 入口。
> 架构与计划在 `docs/` —— 开工前按需读，本文件不重复。

## 这是什么
AI 助手后端（与 our-chat IM 融合）。**Python 重写后**：
- `apps/rag-server/`（Python）：FastAPI + SQLAlchemy(async) + Alembic + Pulsar(任务队列) + Milvus(向量) +
  Redis(pub/sub 背板) + OpenAI 兼容 LLM；双角色同代码库：`rag-http`（HTTP/SSE）+ `rag-worker`（队列消费）。
- `packages/agent-core/`（Python 共享库）：auth / run-engine / queue / llm / vector / 配置日志 —— 新服务只依赖它。

> Node 版实现（原 `apps/node-server/`）已删除，**唯一实现是 Python 版**。
> 代码注释里若出现 `apps/node-server/src/...`，那是重写期的对照记录，不要再去找这些文件。

当前开发分支：`agent`（功能开发；历史 Python 重写分支 `feat/python-rewrite`）。工作区为 uv workspace（根 `pyproject.toml`）。

## 文档地图（权威，勿在 CLAUDE.md 重复）
完整索引见 [apps/rag-server/docs/README.md](apps/rag-server/docs/README.md)。文档按模块分目录维护（`apps/rag-server/docs/`）：
- 架构：`架构/`（01 整体架构与请求链路 → 02 多服务边界 → 03 对外入口 → 04 历史深度融合方案 → 05 用户自建 Agent 与群聊 @ 交互架构设计）
- 当前 Agent 模块技术方案：`架构/05-用户自建Agent与群聊交互架构设计.md`、`架构/06-Agent服务间通道与事件协议.md`、`架构/07-知识库与Agent授权架构设计.md`；`检索/01-文档摄取与向量化.md`、`检索/02-检索与生成.md`、`检索/03-原始文档COS存储方案设计与决策.md`；`鉴权与安全/02-Agent服务间授权与凭证边界.md`；Agent 评测平台：`评测/13-Agent效果评测平台与验证规范.md`、`评测/14-评测数据集目录架构与业界参考.md`、`评测/15-Agent效果评测平台技术方案.md`（内置数据集独立维护于 `apps/rag-server/eval_datasets/`）
- 其他模块：`推理/`、`记忆/`、`工具使用/`、`检索/`、`执行引擎/`、`鉴权与安全/`、`技术选型/`、`契约与规范/`、`评测/`
- 排障复盘：`debug/`（原 `排障/`）

## 跨服务约束
- **鉴权用 JWKS 验签**（PyJWT）：our-chat 是 IdP 签发 JWT，本服务用其公钥验签，**不自签发**（HS256 仅本地兜底）。
- **契约单一来源是 proto**：各端从 `proto/` 生成（TS：ts-proto；Python：betterproto2）；
  **生成物禁止手改**（`contracts/gen/`），改契约只改 proto + 重新生成。
- **多服务纪律**（docs/架构设计/03）：资源命名空间（PG schema / Pulsar topic / Redis 前缀 / Milvus collection）；
  **禁止跨服务读表**（协作走 API/事件）；身份锚点是 `(issuer, subject)` 而非本地 id。
- 当前架构以架构 05（用户自建 Agent）为准，历史方案仅作背景参考。

## 常用命令（仓库根）
- `make dev`（中间件 + 迁移 + 双角色）｜`make llm-stub`（无 Ollama 时的协议级 stub）
- 质量门禁：`make lint`（ruff + mypy strict）｜`make test`（pytest）｜`make e2e`（全链路端到端）
