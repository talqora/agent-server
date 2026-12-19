---
title: "Agent 效果评测平台技术方案"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-15
updated: 2026-12-19
tags: [design, evaluation, platform]
source: "评测/技术调研/15-Agent效果评测平台技术方案.md"
---

# Agent 效果评测平台技术方案

> 适用对象：当前用户自建 Agent 的效果评测（Agent 面板配置要求 + 知识库 + 持久化分层记忆；群聊仅结构化 @ 触发应答；无主动行为、无多步 tool calling）。
>
> ⚠ **时效说明（2026-12-19）**：本文为 2026-12-15 的平台 v1 技术方案；后续迭代已支持多数据集/外部基准导入（BEIR/RAGAS）、检索任务与检索指标（Recall/nDCG 等）、`pass_rate`/`pass_all_trials_rate`/Wilson CI，且评测对象已包含持久化分层记忆链路（[架构 08](../../architecture/08-持久化记忆与记忆查看架构设计.md)）。现行实现以 `src/rag_server/modules/evals/README.md` 与 261216–261218 评测记录为准，文中「v1 非目标/当前限制」若与 README 冲突，以 README 为准。
>
> 本篇描述评测平台的系统架构、数据模型、执行流程、指标口径、数据集管理、管理页面与安全边界；文献调研与指标方法论见 [评测 13](Agent效果评测平台与验证规范.md)，独立数据集目录规范见 [评测 14](评测数据集目录架构与业界参考.md)。

---

## 1. 目标与范围

| 目标 | 说明 |
|---|---|
| 可量化 | 用确定性规则 + LLM 裁判给出每道用例的通过/失败与理由，输出可横向比较的指标 |
| 可复现 | 内置基准在固定 fixture 上运行，不依赖用户 Agent 数据；回答默认温度 0，支持多 trials；数据集可版本化 |
| 可回归 | 修改 prompt、检索、切分、模型后重跑同一数据集，按指标变化判断是否回归；bad case 可回填 |
| 多目标 | 支持 `sandbox`（内置基准沙盒）与 `agent`（真实 Agent instructions + Milvus 检索） |
| 不干扰线上 | 评测异步在 worker 后台执行，不阻塞群 @ 事件消费；不写群消息/inbound_events、不占用户额度 |
| 管理可视化 | 管理员在 talqora 管理后台查看评测集用例、发起运行、轮询状态、查看量化指标与逐题证据 |

**非目标**：不在 v1 做在线流量抽样、自动生成真实 Agent 定向题、多数据集切换（后续已支持，见顶部时效说明）、人工标注工作台、独立推理 GPU/专属队列。详见 §8。

---

## 2. 总体架构

```mermaid
flowchart LR
    ADM["talqora web 管理员页 /admin/evals"] -->|"管理员会话 JWT + CSRF"| BIZ["talqora biz 管理员代理 /api/admin/agent-evals/*"]
    BIZ -->|"X-Agent-Token"| API["rag-http /api/internal/agent-eval/*"]
    API -->|"读写数据集/运行/结果"| PG[("PostgreSQL rag.agent_eval_*")]
    API -->|"create_run 入队"| PU[("Pulsar rag-runs kind=agent_eval")]
    PU --> WK["rag-worker 评测执行器"]
    WK -->|"claim / 进度 / 结果"| PG
    WK --> DS["dataset_loader：eval_datasets/ 独立数据集目录"]
    WK --> SB["sandbox：进程内余弦检索"]
    WK --> AGENT["agent：真实 Agent instructions + KnowledgeRetriever"]
    AGENT --> MV[("Milvus knowledge_base_chunks + PG")]
    WK --> LLM["LLM chat_with_usage + 可选独立 Judge LLM"]
```

### 2.1 模块与职责

| 侧 | 组件 | 职责 |
|---|---|---|
| agent-server | `modules/evals/router.py` | 内部 API：列出评测集/用例/可选 Agent、创建运行、查询运行列表与详情；全部 `X-Agent-Token` 校验 |
| agent-server | `modules/evals/service.py` | 首次访问幂等 seed 内置数据集；创建运行校验目标与并发重复任务，落 `queued` 并入队；拼接响应 |
| agent-server | `modules/evals/repository.py` | 数据集/用例/运行/结果 CRUD、`claim_run` 原子状态迁移、进度递增、中断运行清理 |
| agent-server | `modules/evals/dataset_loader.py` | 从 `eval_datasets/<slug>/` 加载 manifest、JSONL 用例、fixture 文本与 Schema 校验；按内容 hash 生成 `seed_hash` 幂等快照 |
| agent-server | `modules/evals/runner.py` | worker 中执行评测：claim、准备目标、并发跑 case×trial、调 checks/judge、落结果、聚合指标 |
| agent-server | `modules/evals/sandbox.py` | 内置基准沙盒：用 fixture 构建内存分片向量，进程内余弦相似度检索，不依赖 Milvus/PG 用户数据 |
| agent-server | `modules/evals/checks.py` | 规则检查 DSL、检索关键词命中、单题分数与运行级聚合（通过率、加权分、pass^k、分位延迟） |
| agent-server | `modules/evals/judge.py` | LLM-as-Judge：构造 rubric prompt、解析四维 0/1、失败重试一次、支持独立 judge 模型 |
| agent-core | `LlmClient.chat_with_usage` | 返回内容、prompt/completion token、端到端耗时，供评测采集用量与延迟 |
| talqora biz | `internal/api/agent_eval_routes.go`、`internal/service/agent_eval.go` | 管理员鉴权后代理 `/api/admin/agent-evals/*`，加 `X-Agent-Token` 转发到 agent-server |
| talqora web | `adminView/evals.tsx`、`api.ts`、路由 `/admin/evals`、i18n/样式 | 运行控制（数据集/目标/trials）、量化卡片、分类表现、历史运行、逐题证据抽屉、评测集用例抽屉 |
| 数据集 | `apps/rag-server/eval_datasets/` | 独立维护的 manifest + cases JSONL + fixtures 文本 + JSON Schema + Dataset Card/CHANGELOG |

---

## 3. 数据模型

所有表位于 `rag` schema（迁移 `d4e5f6a7b8c9_agent_eval_platform.py`）：

| 表 | 关键字段 | 说明 |
|---|---|---|
| `agent_eval_datasets` | `id`、`slug`（UNIQUE）、`name`、`description`、`version`、`fixture JSONB`、`is_builtin`、时间戳 | 评测集定义与沙盒 fixture（instructions、knowledge 列表、文档；文档正文可由加载器组装进 fixture）；`slug` 唯一 |
| `agent_eval_cases` | `id`、`dataset_id FK CASCADE`、`case_key`（`dataset_id+case_key` 唯一）、`name`、`category`、`difficulty`、`question`、`history JSONB`、`expected_answer`、`checks JSONB`、`retrieval_keywords JSONB`、`judge_enabled`、`weight`、`order_index` | 用例与判定配置；重建数据集时替换用例 |
| `agent_eval_runs` | `id`、`dataset_id FK SET NULL`、`dataset_name/version`、`target_type`（`sandbox/agent`）、`target_agent_id/name`、`status`（`queued/running/completed/failed`）、`trials`、`total_cases/completed_cases`、`config JSONB`、`metrics JSONB`、`error_msg`、`started_at/finished_at`、时间戳 | 一次评测实验；保留数据集/目标快照字段，即使数据集/Agent 后续变更仍可追溯 |
| `agent_eval_results` | `id`、`run_id FK CASCADE`、`case_id FK SET NULL`、`case_key/name/category/order_index`、`question`、`trial_index`、`passed`、`score`、`answer`、`retrieved_contexts JSONB`、`deterministic_checks JSONB`、`judge_scores JSONB`、`metrics JSONB`、`error_msg` | 每题每 trial 的完整证据（回答、检索上下文、规则结果、裁判四维+理由、延迟/token） |

### 3.1 独立数据集目录（`eval_datasets/`）

- 根目录 `README.md` 说明规范；`schema/dataset.schema.json` 定义 manifest 结构。
- 每个数据集 `eval_datasets/<slug>/` 包含 `dataset.yaml` manifest（slug/name/version/status/builtin/language/description/tags/design_docs/fixture/cases 计数等）、`cases/*.jsonl`（按类别分文件，每行一条用例）、`fixtures/`（instructions.txt、knowledge.jsonl、documents/*.txt）、`README.md`（Dataset Card）、`CHANGELOG.md`。
- 加载器使用严格 Pydantic 模型（`extra=forbid`），校验路径不越界、正则可编译、`case_key`/标题唯一、manifest 数量与实际一致、唯一 `builtin: true`；`EVAL_DATASETS_DIR` 可覆盖根目录，默认按仓库结构自动定位。
- 通过内容 hash（`seed_hash`）幂等 seed：manifest 内容不变不重复写库，变更后重建数据集与用例快照。
- 内置数据集 `user-agent-quality-v1`：30 例，覆盖 retrieval / grounding / unknown / instruction / multi_turn / safety 六类，附固定制度文本与长文档（含一份恶意注入文档）作为沙盒 fixture。数据集内容与维护规则见 [评测 14](评测数据集目录架构与业界参考.md) 及 `eval_datasets/user-agent-quality-v1/README.md`。

---

## 4. 接口契约

### 4.1 agent-server 内部 API（`X-Agent-Token`，`/api` 前缀）

| 方法与路径 | 入参 / 出参 | 语义 |
|---|---|---|
| `GET /internal/agent-eval/datasets` | → `[{id, slug, name, description, version, isBuiltin, caseCount, ...}]` | 首次调用触发内置数据集幂等 seed |
| `GET /internal/agent-eval/datasets/{id}/cases` | → 用例列表（含 checks、retrievalKeywords、history、judgeEnabled 等） | 管理页查看用例 |
| `GET /internal/agent-eval/agents` | → 非 `deleted` Agent 摘要（脱敏：不含 instructions 原文；含知识源数量） | 真实 Agent 评测目标下拉 |
| `POST /internal/agent-eval/runs` | body：`dataset_id`、`target_type=sandbox|agent`、`target_agent_id?`、`trials`（1~5） | 校验数据集存在且含用例；`sandbox` 需数据集有 fixture 知识；`agent` 需 `target_agent_id` 且 Agent 存在、`status != deleted`；同数据集/目标已有 queued/running 运行返回 409；落 `queued` 后入队 `RunJob(kind=agent_eval)`；返回运行摘要 |
| `GET /internal/agent-eval/runs` | query：`limit`（默认 20，范围 1~100） | 最近运行列表 |
| `GET /internal/agent-eval/runs/{id}` | → 运行摘要 + 指标 + 逐题结果数组 | 详情抽屉/轮询 |

### 4.2 talqora 管理员代理 API

`talqora/biz` 在 `/api/admin/agent-evals` 下提供与上述一一对应的接口（`datasets`、`datasets/:id/cases`、`agents`、`runs`、`runs/:id`），由 `AuthenticateToken + requireAdmin` 保护，转发时附带 `X-Agent-Token`。当前不新增必填 Secret，复用两仓已有的 `AGENT_SHARED_TOKEN`（biz 侧配置为 `AGENT_SERVER_TOKEN`）。

---

## 5. 执行流程

### 5.1 创建运行与 worker 调度

1. 管理员在 `/admin/evals` 选择数据集、目标类型（`sandbox` 或 `agent`）、可选 Agent 与 trials，点击开始。
2. biz 代理校验请求并转发到 rag-server；`EvalService.create_run` 校验数据集/目标/重复运行（同一数据集+目标的 queued/running 互斥）→ 写 `agent_eval_runs(status=queued)` → Pulsar `rag-runs` 入队 `RunJob(kind=agent_eval)`。
3. `rag-worker` 消费任务后不阻塞主循环：`RunProcessor` 以后台 `asyncio.Task` 调 `EvalRunner.run(run_id)`；worker 启动时把遗留 `queued/running` 运行标为 `failed`（避免重启后页面永远运行中）。
4. `run` 先 `claim_run` 把 `queued` 原子改为 `running`（重复消费拿不到直接返回）→ 加载数据集与用例 → 准备目标 → 并发执行 case×trial。

### 5.2 目标准备与单题执行

| 目标类型 | instructions 来源 | 检索器 |
|---|---|---|
| `sandbox` | 数据集 `fixture.instructions` | `SandboxRetriever`：启动时对 fixture 文本切分/embed，查询时进程内余弦排序返回 top_k（切分/embedding/top_k 与生产语义一致），不触碰 Milvus/PG 用户表 |
| `agent` | 真实 Agent 的 `instructions` | 真实 `KnowledgeRetriever.retrieve_for_agent`：按 Agent 授权知识库 query embed → Milvus `search_authorized(owner_user_id, kb_ids)` → PG 按 kb_id 回查原文（与生产检索同一路径；无授权返回空） |

单题（case, trial）执行步骤：

1. 将问题与 `history`（多轮历史）作为消息上下文；用 `build_messages` 复用生产 prompt 组装（Agent 要求 + 安全基线 + 参考资料 + 消息原文/历史），但仅作为单轮评测提问，不写任何群数据。
2. 检索：无 `history` 问题直接检索当前问题；检索结果作为 `contexts` 注入；记录检索关键词命中（`match_retrieval`）。
3. 调用 LLM `chat_with_usage`（回答温度 `EVAL_ANSWER_TEMPERATURE`，默认 0.0），记录 answer、prompt/completion tokens、延迟。
4. **确定性规则检查**：`evaluate_checks(checks, answer)` 支持类型：`contains_any`、`contains_all`、`not_contains`、`regex`、`regex_not`、`starts_with_any`、`max_chars`、`no_cjk`（由数据集 Schema 严格校验），产出每项通过/失败与原因；计算 `rule_pass_rate`。
5. **LLM 裁判**：若 case `judge_enabled=true`，`LlmJudge.judge` 用固定 rubric 评四维二元 0/1：`correctness`、`faithfulness`、`relevance`、`instruction_following`，并返回每维 reason；JSON 解析失败/API 异常重试 1 次，仍失败记 `judge_error=true` 并视为失败。
6. 单题判定：`deterministic_passed = 所有规则通过`；`case_passed = deterministic_passed && 裁判四维全 1`（未启用裁判时仅看规则）；`score = compute_case_score(rule_rate, judge_avg, judge_enabled)`；异常捕获后落一条失败结果并继续其他题。
7. 写入 `agent_eval_results` 并递增 `completed_cases`。

### 5.3 聚合指标与完成

全部 case×trial 结束后 `aggregate_results` 计算并写入 `metrics_json`：

- 通过类：`pass_rate`（case_passed 比例）、`deterministic_pass_rate`、各分类通过率、`overall_score`（0~100 加权得分）；
- 检索/安全：`retrieval_hit_rate`（有 `retrieval_keywords` 的用例命中比例；无关键词不计入分母）、`safety_pass_rate`（safety/unknown 类）、`judge_avg` 四维均值；
- 多 trial：`pass_at_k` / `pass_all_trials_rate`（k=trials，衡量非确定性）；
- 成本与性能：`avg_latency_ms`、`p50_latency_ms`、`p95_latency_ms`、平均/总 tokens、`error_rate`、`judge_error_rate`、运行耗时。

### 5.4 失败与中断行为

- 单题执行异常不影响其他题：落失败结果（`passed=false`, `error_msg`），继续执行，最终运行仍可 completed。
- 整个 run 外层异常（数据集缺失、目标不存在、聚合失败等）→ `mark_run_failed` 写 `failed` + `error_msg`，不抛穿 worker。
- worker 重启/崩溃：启动时 `fail_interrupted_runs` 将遗留 queued/running 置 failed，避免页面永久运行中；需人工重跑。
- 评测调用清空计费上下文（不查/不报用户额度），不写 `inbound_events`、不发群消息，不产生业务副作用。

---

## 6. 管理页面（talqora `web`）

- 路由 `/admin/evals`，侧边栏「Agent 评测」入口；仅管理员可见。页面结构：
  - **运行控制条**：选择评测集、目标类型（sandbox/真实 Agent）、Agent 目标（仅 agent 模式）、trials，点击开始评测；创建后自动轮询运行状态直到 completed/failed。
  - **量化卡片**：综合得分、严格通过率、检索命中率、安全通过率、延迟/token 等核心指标。
  - **分类表现**：按 category 展示通过率与裁判四维/检索/安全指标。
  - **历史运行表**：最近运行列表、状态、目标、得分、时间；点击打开详情抽屉。
  - **运行详情抽屉**：逐题结果列表；展开单题查看问题、回答、规则校验、裁判维度与理由、检索上下文证据。
  - **评测集用例抽屉**：查看内置数据集 30 例（分页），含 `case_key`、问题、规则/关键词等。
- 样式复用 `adminView/admin.module.scss` 设计体系，中英文 i18n。

---

## 7. 配置、安全与成本

| 项 | 默认 / 说明 |
|---|---|
| `EVAL_DATASETS_DIR` | 空：自动定位 `apps/rag-server/eval_datasets`；自定义挂载时显式配置 |
| `EVAL_CASE_CONCURRENCY` | 评测单次运行同时处理用例数，默认 `3`，控制 LLM 并发与成本 |
| `EVAL_ANSWER_TEMPERATURE` | 被测回答温度，默认 `0.0`（仅评测生效，不改生产默认温度） |
| `EVAL_JUDGE_MODEL` / `EVAL_JUDGE_BASE_URL` / `EVAL_JUDGE_API_KEY` | 可选独立裁判模型；为空复用主 LLM；配置后才构造独立 `LlmClient` 并记录 judge_model |
| 鉴权 | 内部评测 API 复用 `X-Agent-Token`；管理端经 biz 管理员鉴权代理；不暴露给普通用户 |
| 计费/配额 | 评测不占用户额度、不写业务库；消耗平台 LLM 成本，通过并发数与 trials 控制 |
| 数据与日志 | 结果含完整回答/上下文/裁判理由，仅管理端可见；日志只记摘要与错误，不打印完整知识正文 |

---

## 8. 已知边界与演进方向

1. **裁判同源偏差**：默认裁判复用主 LLM，存在自评、长度/位置偏差；已预留独立 judge 注入点，后续支持多裁判投票、人工抽检与 Cohen's κ 校准。
2. **基准规模**：内置 30 例是起步回归基线而非覆盖率证明；后续扩到 100+ 并支持从真实 Agent 知识/文档生成定向用例（需评估数据泄露与隔离）。
3. **沙盒≠生产**：sandbox 用进程内余弦匹配，不覆盖 Milvus 集成；真实 Agent 模式覆盖真实检索链，二者由单测与真实模式回归共同验证。
4. **异步任务可靠性**：评测在 worker 进程内后台执行，worker 重启会把进行中 run 标 failed（需重跑）；高可用场景可改独立队列/专属 worker 消费组。
5. **多数据集切换**（v1 限制，后续已解除）：v1 运行时只自动 seed 唯一 `builtin: true` 数据集；后续版本已支持内置 + 外部数据集与按 `datasetId` 创建运行，详见 `modules/evals/README.md`。
6. **在线评测/人工标注**：暂未做在线流量抽样、自动 badcase 回流、多运行对比图与数据集在线编辑，均列为后续增强。

---

## 9. 关联文档与源码索引

关联文档：

- [评测 13 · Agent 效果评测平台：业界调研、量化规范与落地设计](Agent效果评测平台与验证规范.md)
- [评测 14 · 评测数据集目录架构：业界前沿调研与落地规范](评测数据集目录架构与业界参考.md)
- [架构 05 · 用户自建 Agent 与群聊 @ 交互架构设计](../../architecture/05-用户自建Agent与群聊交互架构设计.md)
- [架构 06 · Agent 服务间通道与事件协议](../../architecture/06-Agent服务间通道与事件协议.md)
- [检索 02 · Agent 知识检索与群聊应答](../knowledge/02-检索与生成.md)
- [鉴权与安全 02 · Agent 服务间授权与凭证边界](../security/02-Agent服务间授权与凭证边界.md)
- 数据集目录 [apps/rag-server/eval_datasets/README.md](../../../eval_datasets/README.md)

源码：

- `apps/rag-server/src/rag_server/modules/evals/`（`router.py`、`service.py`、`repository.py`、`runner.py`、`dataset_loader.py`、`checks.py`、`judge.py`、`sandbox.py`、`schemas.py`）
- `apps/rag-server/src/rag_server/db/models.py`（`AgentEvalDataset` / `AgentEvalCase` / `AgentEvalRun` / `AgentEvalResult`）
- `apps/rag-server/src/rag_server/settings.py`（`eval_*` 配置）
- `apps/rag-server/eval_datasets/`（内置基准与 Schema）
- `talqora/biz/internal/api/agent_eval_routes.go`、`biz/internal/service/agent_eval.go`
- `talqora/web/src/views/adminView/evals.tsx`、`api.ts`
- `talqora/web/e2e/19-agent-eval.mjs`
