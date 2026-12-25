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
完整索引见 [apps/rag-server/docs/文档索引.md](apps/rag-server/docs/文档索引.md)，文档组织与写作规范见 [apps/rag-server/docs/文档规范.md](apps/rag-server/docs/文档规范.md)。
文档按类型分目录（`apps/rag-server/docs/`）：
- `architecture/` 现行架构：01 整体架构与请求链路 → 02 多服务边界 → 05 用户自建 Agent 与群聊 @ 交互 → 06 服务间通道与事件协议 → 07 知识库与 Agent 授权 → 08 持久化记忆与记忆查看 → 09 存储检索与召回目标架构
- `adr/` 架构决策记录（0001–0007）；`design/` 专题设计（`knowledge/`、`memory/`、`contracts/`、`security/`）；`reference/` 参考基线；`guides/` 操作手册与代码注释规范；`research/` 调研；`postmortems/` 复盘；`archive/` 归档（旧路径映射见 `archive/归档说明与迁移映射.md`）
- `评测/` 保留为原始评测记录、评测数据与媒体产物目录（只读）；评测产出的架构/设计/决策文档已整理到 `design/evaluation/`、`design/knowledge/261216-检索召回优化方向/`、`design/memory/261217-记忆与上下文优化改动/`、`design/memory/261217-全量覆盖与分层记忆架构/`、`design/memory/261218-*`，索引入口 `design/evaluation/评测设计文档索引.md`；内置数据集独立维护于 `apps/rag-server/eval_datasets/`
- 新增/移动/归档文档前先读 `文档规范.md`；提交前运行 `make docs-lint`

## 跨服务约束
- **鉴权用 JWKS 验签**（PyJWT）：our-chat 是 IdP 签发 JWT，本服务用其公钥验签，**不自签发**（HS256 仅本地兜底）。
- **契约单一来源是 proto**：各端从 `proto/` 生成（TS：ts-proto；Python：betterproto2）；
  **生成物禁止手改**（`contracts/gen/`），改契约只改 proto + 重新生成。
- **多服务纪律**（docs/architecture/02）：资源命名空间（PG schema / Pulsar topic / Redis 前缀 / Milvus collection）；
  **禁止跨服务读表**（协作走 API/事件）；身份锚点是 `(issuer, subject)` 而非本地 id。
- 当前架构以架构 05（用户自建 Agent）为准，历史方案仅作背景参考。

## 代码注释（强制）
- 改代码必须同步维护注释，完整规则见 `apps/rag-server/docs/guides/代码注释规范.md`（与 talqora 的 `docs/prompts/代码注释Prompt.md` 同源同步）。
- **核心业务链路**：按业务流程执行顺序用 `前缀-序号`（如 `RAG-01`）编号，每块写【执行流程】说明先做什么 → 再做什么 → 为什么；入口文件顶部放索引（序号 → 文件:函数 → 一句话）；有真实隐患写【潜在问题/优化方向】。序号只给核心链路。
- **非核心链路**：非核心函数、代码块、逻辑块（分支/循环/重试降级/事务/数据转换等）也必须写注释——函数头写职责与关键约束，长函数的关键块上方写"这段做什么 + 为什么/边界"，不直观的定义写清含义与取值范围；不占序号，不逐行注释。
- **更新既有代码禁止覆盖旧注释**：先读现有注释（必要时 `git log`/`git blame` 查历史原因），新旧合并——保留仍成立的事实、决策理由与踩坑记录，只修过期部分；行为/契约/执行顺序/并发/性能等实质变更，在注释块追加 `【变更记录】YYYY-MM-DD 改了什么 → 为什么`，不得静默删除历史。

## 常用命令（仓库根）
- `make dev`（中间件 + 迁移 + 双角色）｜`make llm-stub`（无 Ollama 时的协议级 stub）
- 质量门禁：`make lint`（ruff + mypy strict）｜`make test`（pytest）｜`make e2e`（全链路端到端）
