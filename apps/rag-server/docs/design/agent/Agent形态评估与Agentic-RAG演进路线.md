---
title: "Agent 形态评估与 Agentic RAG 演进路线"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-21
updated: 2026-12-21
tags: [design, agent, agentic-rag, evaluation, roadmap]
code:
  - apps/rag-server/src/rag_server/modules/agents
  - apps/rag-server/src/rag_server/modules/knowledge
  - apps/rag-server/src/rag_server/modules/evals
  - packages/agent-core/src/agent_core
related_adr: [0001, 0003, 0005]
---

# Agent 形态评估与 Agentic RAG 演进路线

> 评估日期：2026-12-21 ｜ 对象：当前 `rag-server` 群 @助手与知识库对话，以及 2026 年 Agentic RAG 前沿形态。
> 依据：代码与文档事实（`modules/agents/responder.py`、`modules/knowledge/{chat,retriever,query_processor,rerank,packer}.py`、`settings.py`、`modules/evals/`、架构 05/07/08/09、[Agent 与 RAG 前沿研究和技术调研](../../research/agent/Agent与RAG前沿研究和技术调研.md)、[01 · 业界前沿 Agent 架构范式调研](../../research/agent/01-业界前沿Agent架构范式调研.md)、2026-12 联网调研）。
> 配套文档：[RAG 评测主数据集最终选型](../../research/eval/RAG评测主数据集最终选型.md)、[RAG 检索与证据级评测集选型调研](../../research/eval/RAG检索与证据级评测集选型调研.md)、[自建证据金标与 Evidence 指标合理性评估](../../评测/指标/自建证据金标与Evidence指标合理性评估.md)。
> 说明：本文是 **proposed 设计/评估**，不修改代码；文中“目标/建议/新增”均为待实施方案，代码现状有源码行号证据。

## 0. 先讲人话：结论

**问题一：我们现在的 Agent 形态落后了吗？**

**是“能力形态落后”，但不是“基础设施全面落后”。**

- 当前线上实际上不是 Agent，而是 **固定单轮 retrieve-then-generate 管线**：群 @ 触发一次 → 拉消息/查知识库/读记忆 → 拼一个 prompt → 调一次 LLM → 发结果；没有 planner、没有 tool-calling 业务调用、没有多步/迭代检索、没有答案验证/反思循环、没有流式输出、没有拒答/证据不足策略、没有 Agent 轨迹。`LlmClient.chat_with_tools` 仅底层预留、无业务调用。
- 更现实的问题：**连自己 261220 验证过的检索优化都还没成为生产默认**——`settings.py` 默认还是 `dense`、`splitter-v1`、`builtin-v1`、`index_version=v1`、`include_title/section=false`、`rerank_enabled=false`、`packing_enabled=false`、`rag_top_k=6`。也就是说，对“2026 Agentic RAG”前沿是**两代差距**（固定 RAG → 自适应/Agentic RAG → Deep Research/上下文基础设施），对“自己已写好的优化”也有一代**未启用的差距**。
- 但底层资产不落后：异步事件/Pulsar worker、PG+COS+Milvus 分层与授权 filter、L1–L5 分层持久化记忆、DocumentIR/splitter-v2/hybrid/RRF/rerank/packer 代码、评测平台 v3 与证据链，都是很好的地基。**不要推倒重来，也不要为了“像前沿”默认上多 Agent/GraphRAG/RL。**

**问题二：业界前沿已经不是“纯召回排序”了吗？**

**检索排序没有被淘汰，而是从“应用本身”降级为“Agent 的一个工具/上下文基础设施”。**

- 2026 年前沿不是“不检索”，而是：**先路由/规划（是否检索、查哪个源、查几轮）→ 检索是工具之一 → 多步/迭代/证据不足再检索 → 任务状态外置 + 验证器 → 带证据/引用的回答**。经典 hybrid+BM25+rerank 仍是工业强基线，只是不再是“唯一架构”。
- 2026 研究热点：**Agentic RAG / Deep Research / 自适应检索与查询鲁棒性、Context Engineering/Harness、外置任务账本与验证审计、证据全集覆盖/引用/拒答、时间/版本/冲突、GraphRAG 重新审计、多模态/视觉文档 RAG、记忆/技能/工具安全、Agentic RL（仍偏研究）**。详见已有调研 [Agent 与 RAG 前沿研究和技术调研](../../research/agent/Agent与RAG前沿研究和技术调研.md)。

**问题三：我们该怎么演进？**

**采用“分层 Agentic RAG（Layered Agentic RAG）”**，而不是全量替换：

1. **Fast RAG 仍是默认**（简单事实问答走 hybrid+rerank+证据打包+引用，低延迟稳定）；
2. **加 Router/Triage**：判断是否要检索、走 Fast RAG 还是 Agentic 多步、查哪个数据源、预算多少；
3. **复杂/多跳/跨源/冲突题才进有界 Agentic 循环**：规划/分解 → 迭代检索 → 证据覆盖检查 → 验证（引用/事实/权限）→ 不足则拒答/澄清/补检索；
4. **证据账本 + 外置任务状态 + 工具层**：把证据、计划、步骤、验证、成本写入可追溯状态；工具（KB、记忆、结构化/外部 API、文档读取）统一权限/审计；
5. **先证据与评测可信，再谈高级能力**：按 [RAG 评测主数据集最终选型](../../research/eval/RAG评测主数据集最终选型.md) 切主集 + 内部中文业务证据金标；再按需 GraphRAG/多模态/Deep Research；短期不做默认多 Agent、Agentic RL、重型编排框架。

**一句话：不是“不搞 RAG 了”，而是“RAG 变成 Agent 的上下文与证据基础设施”；我们要从固定管线升级为“有路由、有工具、有验证、有证据、有成本边界”的分层 Agentic RAG。**

## 1. 当前形态的事实基线（代码证据）

### 1.1 在线执行链路：固定管线，不是 Agent 循环

| 环节 | 当前事实 | 代码证据 | 判断 |
|---|---|---|---|
| 触发入口 | 群 @ 事件从 biz → Pulsar `agent_event` → `RunProcessor` → `AgentResponder.handle_group_mention`；另有 `POST /api/knowledge-bases/chat` | `bridge/router.py:74-98`、`agents/processor.py:132-148,259-292`、`agents/responder.py:250-282,687`、`knowledge/router.py:110-114` | 事件驱动异步地基好；但两个入口行为分裂，统一编排缺失 |
| 群应答流程 | `_reply_one`：查 Agent/限流 → 锚点拉最多 2 页群消息 → 解析当前问题 → `aprocess_query` → 读 L2 摘要/L3 群记忆 → `retrieve_for_agent` 知识检索 → `GroupMemoryRetriever.retrieve` L5 → `_build_prompt/build_messages` → **单次 `chat_with_usage`** → 发送 → 后台摘要/记忆 | `responder.py:687-1089`（检索 `:815-895`、prompt `:437,492`、LLM `:396-401,997`、后台入队 `:1089`） | 固定单轮 retrieve-then-generate；仅上下文超限 shrink 重试一次，不是规划/反思循环 |
| 知识库对话 | `KnowledgeChatService.chat`：`last_question=req.messages[-1].content` → `retriever.retrieve` → `llm.chat` 非流式 → JSON answer+citations；历史只进回答 prompt | `knowledge/chat.py:105-193`（`last_question` 约 `:120`） | **多轮检索不使用历史**（只有回答阶段看历史）；无流式 SSE；知识对话多轮指代会漏召回 |
| Planner / Tool / Loop | 全库无 `planner/ReAct/max_steps` 业务调用；`LlmClient.chat_with_tools` 已实现但 grep 仅文档/底层，无调用方；无 MCP/tools 注册模块 | `packages/agent-core/src/agent_core/llm.py:166`（无调用方） | **尚未进入 tool-calling/Agentic 形态** |
| 结构化输出/思考 | 摘要/记忆/改写 JSON 均手工解析；未使用 `response_format/json_schema`；仅 query 改写对 Ollama 传 `reasoning_effort=none` | `query_processor.py:371-374`、`agents/summary.py` 等 | 可靠性与可观测性弱，长任务易静默漂移 |
| 流式 | `LlmClient.chat_stream` 存在，rag-server 无调用/无 SSE | `llm.py:140`；`chat.py` 非流式 | 体验与长任务反馈落后 |
| 记忆 | L1 覆盖账本/上下文、L2 滚动摘要、L3 群记忆、L4 事实/线程、L5 分层检索；后台 `agent_memory_manage` / `agent_summary` / pipeline | `agents/{responder,summary,memory,memory_manager,pipeline}.py`、`knowledge/group_retriever.py` | **是优势**；但知识检索与记忆检索仍是两个平面，未统一证据/时间/冲突/权限语义 |

### 1.2 检索与生产配置：代码已有 261220 组件，默认仍是旧链路

- `KnowledgeRetriever.retrieve`（`knowledge/retriever.py:191-805`）已具备：`aprocess_query` → 授权 KB → dense/hybrid 并行召回（BM25 fail-open）→ PG 回查+二次归属校验 → RRF/doc_rrf 融合+类型路由加权 → rerank（DashScope/local/lexical）→ adjacent_expand / legacy expand → `pack_chunks`（去重/MMR/预算/citations）→ trace。
- `query_processor.py` 已具备规范化/问题段/5 类查询类型/规则改写/可选 LLM 改写+守卫回退+缓存；但 **`variants` 只写 trace，未做多查询检索**；无查询分解/子问题/多跳迭代。
- **默认值仍是旧行为**（`settings.py:112-161`）：`knowledge_retrieval_mode="dense"`、`knowledge_candidate_k=0`、`knowledge_chunker_version="splitter-v1"`、`knowledge_parser_version="builtin-v1"`、`knowledge_index_version="v1"`、`knowledge_include_title/section_path=False`、`knowledge_rerank_enabled=False`、`knowledge_packing_enabled=False`、`frontend`/`chat.py`/`responder.py` 未显式传 `RetrievalOptions`；`rag_top_k=6`。也就是说 **261220 B0 的 hybrid/v2/rerank/packer 收益只在评测路径，未成为生产默认**。
- 已具备的检索能力不是“当前纯向量”那么简单：代码已超越纯 dense；但 **产品行为仍是纯向量+固定 top6，且无证据级/引用级验证**。
- **缺失**：多跳/查询分解/迭代检索/证据充分性判定、GraphRAG/知识图谱（仅架构/调研提及）、多模态/版面/视觉文档检索、外部搜索工具、工具调用式检索、跨请求检索缓存（仅有改写/rerank 进程内缓存）、流式。

### 1.3 模型与评测现状

- 模型接入：`LlmClient`（OpenAI 兼容）支持 chat/chat_stream/chat_with_tools/embed；默认 Ollama `qwen2.5:7b` + `nomic-embed-text`（`settings.py:63-75`）；无结构化输出 schema、无 reasoning 专用支持；rerank 独立模型默认 `qwen3-rerank`（`settings.py:146-157`）。
- 评测平台：`modules/evals/` 有 `retrieval_metrics`、规则 checks、LLM judge（correctness/faithfulness/relevance/instruction_following）、失败归因、Bootstrap/统计、4 类 adapter（`fixed_prompt/sandbox_baseline/production_knowledge/production_memory`），数据包含 BEIR SciFact、MultiHop-RAG、中文 golden v0(38题)、user-agent-quality-v1(30)、long-context-memory-v1(43) 等。
- **评测缺口**：任务类型只有 `rag/retrieval/prompt_behavior`；**无 Agent 轨迹/tool call/多轮交互/步骤成本评测**；检索评测主集是 BEIR SciFact（官方只 doc 级 qrels），证据金标是自建派生（已另文证明构念效度低）；判分规则/LLM 裁判曾同源、无人工校准；单 trial 无 pass^k/CI 常规输出；无真实生产链路默认配置下的中文业务证据金标验收。

## 2. 与 2026 前沿 Agentic RAG 的差距评估

### 2.1 前沿范式 vs 当前形态

| 维度 | 当前（2026-12-21 代码事实） | 2026 前沿/业界实践 | 差距 | 优先级 |
|---|---|---|---|---|
| 控制流 | 固定单轮 retrieve→prompt→LLM；无计划/循环 | 分层：Fast RAG / Agentic RAG / Deep Research；按复杂度和预算路由；有界计划-执行-验证循环 | **高** | P1 |
| 检索决策 | 每次都检索、固定 top6、无是否检索判断 | 自适应检索（是否检索/查几次/查哪个源）、查询分解、多查询、多跳迭代、查询扰动鲁棒 | **高** | P1/P2 |
| 证据与引用 | top-k chunks 拼 prompt；无 claim-citation 校验、无证据不足拒答、无 span 级证据金标 | 证据集/span 级覆盖、引用验证、grounding/faithfulness、拒答、时间/版本/冲突 | **高** | P0/P1 |
| 工具体系 | 无业务 tool calling；仅底层 `chat_with_tools` | 工具注册表、MCP 生态、代码/搜索/数据库/文件工具；权限/沙箱/审计/人工审批 | **高** | P2 |
| 任务状态/长程 | 无外置任务账本；只有单轮上下文和 L1–L5 记忆 | 外置任务状态/进度/约束/证据账本；干净上下文执行；审计器核验真实环境 | **高**（若做长任务） | P2 |
| 上下文工程 | 拼 prompt + 预算守卫；摘要保留自然语言 | source-linked evidence、压缩/分层、上下文预算按阶段分配、检索-生成落差治理 | 中 | P1 |
| 记忆 | L1–L5 分层持久化是优势；但与知识检索割裂，无时效/冲突/投毒专项 | 记忆循环与检索/工具统一证据语义；来源、时间、置信、权限、TTL/删除、注入防护 | 中 | P1 |
| 结构化/图/多模态 | 无 GraphRAG、无视觉/版面/视频/音频 RAG | GraphRAG 按关系/全局场景试点；ColPali/视觉文档、ViDoRe V3/CRAG-MM 等多模态评测 | 中（视产品） | P3 |
| 模型推理 | 单模型单次调用；无模型路由/思考模式/结构化输出 | 原生推理模型内建规划；小模型执行、强模型规划/验证；结构化工具输出 | 中 | P1/P2 |
| 评测 | doc 级检索 + 自建 evidence + 少量生成 judge；无轨迹评测 | outcome + trajectory + cost；人工证据/引用金标、动态基准、裁判元评测、pass^k | **高** | P0/P1 |
| 安全 | ACL 召回前过滤、prompt 安全基线有；无工具/记忆投毒/间接注入系统红队 | Agent 工具权限、间接 prompt injection、记忆投毒、引用伪造；utility/security 分报 | **高** | P1/P2 |

### 2.2 结论：落后多少、哪里不落后

- **能力形态落后约两代**：当前是 2023–2024 式的“固定单轮 RAG 管线”，尚未完成“路由/自适应检索 + 工具调用 + 验证循环”这一代；与 2026 的 Deep Research/Context Engineering/Agentic Search 更有代差。**但这是架构演进差距，不是推倒重来的理由**：业界强基线仍是 hybrid+rerank+证据打包，我们的 261220 代码已具备这条基线。
- **基础设施不落后**：事件驱动/Pulsar、PG 权威 + COS 原件 + Milvus 可重建、前置 ACL filter、L1–L5 记忆、评测平台、trace/统计，都是做 Agentic RAG 的稀缺地基。真正落后的是：
  1. **生产默认没启用已验证检索组件**；
  2. **没有路由/决策层**；
  3. **没有工具/多步/验证循环**；
  4. **没有可信的证据/引用/拒答评测与内部中文金标**；
  5. **评测平台还不能记录/评分 Agent 轨迹**。
- **“纯召回排序”不是被淘汰，而是降级为工具**：2026 前沿仍依赖检索排序，只是加上了“何时检索/检索几轮/哪个源/证据够不够/引用对不对/要不要拒答/成本多少”的 Agent 控制层。**不要为了追潮流把 Fast RAG 全换成多 Agent/GraphRAG/RL**；多数企业问答仍应 Fast RAG 默认，复杂题才升级。

## 3. 目标形态：Layered Agentic RAG（分层、可验证、可回退）

### 3.1 目标架构图

```mermaid
flowchart TD
    U["群 @ 事件 / 知识库对话 / API"] --> P["接入与会话层<br/>鉴权、幂等、会话历史"]
    P --> R["Policy Router / Triage<br/>规则+轻量LLM结构化决策"]
    R -->|"Direct / Clarify / Refuse"| O["输出<br/>流式回答 / 澄清 / 引用"]
    R -->|"Fast RAG（默认）"| F["RetrievalOrchestrator<br/>查询理解→授权→hybrid→rerank→证据打包"]
    R -->|"Agentic RAG（复杂）"| A["Agent Loop<br/>计划→子问题/多轮检索→复检"]
    R -->|"Tool / Action（按需）"| T["Tool Registry<br/>KB / Memory / DB / Web / 文档 / 审批"]
    F --> E["Evidence Ledger<br/>证据ID / span / 版本 / 时效 / 权限 / 引用"]
    A --> F
    A --> T
    T --> E
    E --> G["生成器<br/>结构化输出 + claim级引用"]
    G --> V["验证器<br/>确定性校验 + 独立claim-evidence核对 + ACL/拒答"]
    V -->|"证据不足/失败"| A
    V -->|"通过"| O
    R -.->|"状态/预算/轨迹"| S["Run Engine / 任务状态账本<br/>计划、步骤、证据、验证、成本"]
    A -.-> S
    V -.-> S
    S -.-> OBS["Trace / 评测 / 反馈回流"]
    OBS -.-> R
```

### 3.2 核心组件与落点

| 组件 | 职责（输入→输出） | 落点/复用 | 关键设计/边界 |
|---|---|---|---|
| **Policy Router / Triage** | 用户请求+会话状态 → `RouteDecision{mode, sources, budget, need_clarify}`；模式：`direct`（闲聊/无需知识）、`fast_rag`（默认）、`agentic_rag`（多跳/比较/聚合/冲突/复杂约束）、`tool_action`（执行类）、`clarify/refuse` | 新增 `modules/agents/router.py`（业务路由，注意与现有 FastAPI `agents/router.py` 重名需改名如 `intent_router.py`）；LLM 用 JSON schema+规则前置；失败回退 fast_rag；决策写 trace | 不要一开始用大图/多 Agent；支持按模型能力/配置切换；输出预算：max_steps、max_retrievals、timeout、tokens；路由准确率/误升级/误降级作为指标 |
| **统一检索编排** | 查询规范化/改写/多轮 standalone/翻译/子问题分解/多查询/自适应重试 → 授权 → hybrid+rerank+pack → 证据集 | 复用 `KnowledgeRetriever.retrieve` 为**唯一知识授权出口**；新增 `modules/retrieval/orchestrator.py` 统一 chat/responder/eval；复用 `query_processor`、`GroupMemoryRetriever` | 不绕过 ACL/filter；hybrid+rerank 保留强基线；`variants` 从 trace 升级为受控多查询（≤3）并做预算/回退；跨语言只在检测到时触发；历史感知改写进入 chat 检索 |
| **Agent Loop（复杂任务专用）** | 计划/子问题 → 工具检索 → 观察/证据缺口 → 继续或收束；有界 replan | 复用现有 `RunEngine`/事件溯源；新增 `modules/agents/agent_loop.py`（或 orchestrator）；`LlmClient.chat_with_tools` 接入；状态写任务账本 | 单 Agent+工具优先；步数/检索次数硬上限（建议 P2 初始 ≤3–5 步、≤3 轮检索）；超时/失败回退 Fast RAG；规划层可插拔（reasoner 内建规划 vs 小模型外部 plan）；**不做默认多 Agent/重型 LangGraph** |
| **Tool Registry** | 注册/描述/参数 schema/权限/调用/审计；首批：`search_knowledge`、`search_memory`、`read_document`、`search_structured`（只读 API/SQL 按需）、可选 `web_search` | 新增 `modules/tools/registry.py`；对外兼容 MCP；先只读；写操作/外部动作必须显式审批/审计 | 最小权限、读写分离、沙箱、超时/配额；工具输出按数据而非指令处理（防间接注入）；所有调用入 trace |
| **Evidence Ledger** | 每个 run 的证据集合：`{evidence_id, doc_id, chunk_id, source_type, title, section_path, page/offset, content, version, updated_at, authority, score, passage_label?, supersedes?}`；判定必选/补充/冲突/过期；生成引用与回答后验证 | 复用 `packer.py`/`RetrievedChunk`；扩展 schema/DDL（`source_time/version/span offset/citation_id`）；PG/事件持久化；按 run 存证 | 证据 ID 必须可回溯原文/位置；摘要/上下文压缩必须保留 source-linked evidence；证据不足要显式标注并触发澄清/拒答，不硬答 |
| **生成器** | 基于保留证据生成结构化答案：answer、claims、citations（claim→evidence_id→原文 offset）、confidence/limitations；支持流式 | `KnowledgeChatService`/`AgentResponder` 的 prompt 层与 `LlmClient`；新增 JSON schema/SSE；`chat_with_usage` 兼容旧路径 | 建议强约束引用格式；无证据不编造；冲突证据并列来源与时间；外部/未知强答要拒答；JSON schema 解析失败降级 |
| **验证器（Verifier）** | L0 确定性：citation bounds/span quote 匹配/数字单位/必填字段/ACL；L1 独立裁判：claim-evidence entailment、证据充分性、矛盾/时效；输出 `VerificationResult` | 复用 `modules/evals/checks.py` 的确定性思路 + 新 `modules/knowledge/verifier.py`；裁判模型独立、prompt 版本化、抽样人工校准 | **先确定性后 LLM**；失败→补检索（有界）/澄清/拒答；禁止只信生成模型自述；记录裁判 latency/token |
| **任务状态/Context Engineering** | `RunContext/TaskState`：目标、约束、计划、步骤、工具结果摘要、证据 ID、验证、成本；子任务干净上下文；检查点可回放 | 复用现有事件/运行状态体系；PG/Redis；新增 `modules/agents/task_state.py`；摘要保留 source-linked evidence | 不把所有历史/全库塞上下文；token 预算按阶段分配；外部状态是可审计事实，`Memory` 不等于事实 |
| **记忆/技能治理** | L1–L5 继续用；记忆检索纳入 hybrid/rerank；事实保留来源/时间/置信/TTL；技能（SOP/提示/脚本）版本化、权限、按需加载 | 复用 `agents/{summary,memory,memory_manager,pipeline}.py`、`group_retriever.py`；新增技能目录/来源元数据 | 防止记忆=真理/投毒/跨租户泄露；检索内容不当指令；owner 保护条目不变；记忆评测独立于知识评测 |
| **评测与观测** | trace 记录路由、计划、工具调用、检索阶段、证据 ID、验证、token/成本/延迟、fallback；离线分层评测与线上反馈回流 | 扩展 `modules/evals/`（trajectory schema、agent/tool tasks、span gold、citation judge、pass^k/CI）；生产 trace/日志/指标 | 公开基准做能力，内部私有 holdout 做验收；裁判独立+人工校准；失败回流 dev/regression；防污染/版本化 |

### 3.3 数据契约（建议最小 schema）

- `RouteDecision{route, confidence, reason, sources, budget, fallback_route}`：必须落 trace（审计、评估路由）。
- `RetrievalPlan{queries[], filters, top_k, candidate_k, rerank, max_rounds}`：支持 Fast RAG 单查询与 Agentic 多子查询共用；每一轮检索/证据覆盖记日志。
- `EvidenceItem`：`evidence_id, doc_id, chunk_id, source_type, title, section_path, page_start/page_end, source_start/source_end, content, version, updated_at, score, cited_by_claims[]`；**证据金标将来按 `source_start/source_end` 或句子 span 存，不依赖 chunk 切分**。
- `ClaimCitation{claim_id, claim_text, evidence_ids[], support:"entailed|partial|contradicted|unknown"}`：支持 claim 级引用验证与引用召回/精确率评测。
- `RunBudget{max_steps, max_tool_calls, max_retrieval_rounds, max_tokens, timeout_ms}`：防 Agentic 成本失控；所有循环有硬上限。
- `Trace`：兼容现有 retrieval trace，新增 `route`, `plan`, `tool_calls[]`, `retrieval_rounds[]`, `evidence_ids[]`, `verification[]`, `cost/latency`。

## 4. 演进路线（分阶段、可验收、不推翻现有系统）

### Phase 0（立即–2 周）：可信评测与生产默认对齐（先“不做假 Agent”）

1. **评测主集与证据金标切换**：按 [RAG 评测主数据集最终选型](../../research/eval/RAG评测主数据集最终选型.md) 接入 GaRAGe（若许可硬阻断则 EnterpriseRAG-Bench）；建立内部中文业务证据金标 v0（真实脱敏 query+真实文档+人工句子/span+引用）；BEIR SciFact 降级为 doc 级回归；自建 EvRecall/EvPrecision 仅保留为诊断。
2. **把 261220 已验证检索组件灰度上生产默认**：`DocumentIR/splitter-v2`、title/section search_text、Milvus v2 BM25、hybrid+RRF、rerank（fail-open）、doc cap/packing；按 KB 版本蓝绿重建/切换，保留旧配置回滚；注意 261220 R4/R5 证据覆盖收益与 B0 文档级持平，需按业务风险决定 doc cap；生产链路需补实际 `trace`/耗时/候选/引用一致性。
3. **补最低限度可信约束**：citation→kept evidence 映射与边界校验默认开启；chat 查询纳入历史（多轮 standalone）；回答格式/引用编号规则；证据不足/检索失败明确降级提示，不靠模型自由发挥。
4. **建立统一评测记录**：每个 run 记录数据版本/许可、索引指纹、模型/prompt hash、逐题证据/引用/成本；先跑 GaRAGe dev 子集 + 内部 100–300 题中文金标基线；报告 n/CI/配对检验。
5. **验收**：生产默认配置在真实知识库样本与中文金标上无退化；引用边界 100%；证据/引用/拒答指标有基线；旧 BEIR/自建证据指标明确标注不再作为验收。

### Phase 1（2–4 周）：Router + Fast RAG 生产化 + 证据/验证层 + 基础工具

1. **Policy Router v0**：规则优先 + 轻量 LLM JSON（`direct / fast_rag / agentic_rag / clarify / refuse`）；记录 route/预算；对“应检索/不应检索/需澄清”建立小型标注集；路由错误率纳入回归。
2. **统一 RetrievalOrchestrator**：chat/responder/eval 共用一条检索链路（唯一授权出口 `KnowledgeRetriever`）；统一 `RetrievalRequest/Result/trace`；补知识对话历史感知检索、查询改写守卫（否定/数字/实体/引用片段不丢）、多查询（有开关/预算）、跨语言触发；保留旧开关回退。
3. **Evidence Ledger + Verifier v0**：证据 ID/来源/版本/位置写入 trace；citation span/quote 校验、数字/单位/实体/ACL 确定性校验；LLM 独立裁判做 claim-evidence 支撑与证据充分性（抽样人工校准）；不足→澄清/拒答/有限补检索（仅 1 轮先）。
4. **工具底座**：ToolRegistry + 只读工具 `search_knowledge/search_memory/read_document`（内部调用现有 retriever，不做新权限绕过）；JSON schema + 审计日志；预留 MCP 适配层。
5. **体验与观测**：知识库对话/群回答支持流式（SSE 或现有通道分段），输出 claim 级引用 `[资料N]` 对应证据 ID；记录首 token/总延迟/token/工具调用/证据数。
6. **验收**：GaRAGe dev 证据 recall/引用/拒答基线可复现；路由准确率/误检索成本达标；生产 `trace` 可还原一次回答所依据证据；无越权；Fast RAG P95 不超预算（按业务定目标）。

### Phase 2（4–8 周）：有界 Agentic RAG + 验证循环 + 外置任务状态

1. **Agentic RAG 仅对复杂题开启**：Router 触发多跳/比较/聚合/强约束/多源题；`Planner` 分解 ≤3–5 子问题；迭代检索（≤3 轮）；证据缺口检查（claim→evidence 未覆盖则补检索）；超时/预算/失败回退 Fast RAG 一次回答。
2. **Planner 可插拔 + 模型分级**：强 reasoner/API 负责规划/难 synthesis；本地小模型负责改写/抽取/格式化/验证预处理；原生推理模型内建规划，小模型启用外部 plan；所有规划 JSON schema + 校验；不放任自由 ReAct 文本。
3. **任务账本 + 审计**：外置 TaskState 写入 PG/事件；长任务步骤可重放；只读 Auditor 用工具结果/检索证据核验（参考 MEA 思路，2026 预印本先试点不直接依赖数字）；成本/延迟预算可配置。
4. **工具扩展（按业务价值排序）**：结构化 DB/SQL（只读）、内部 API/日历/工单（读写分离，写操作人工审批）、可选 Web 搜索（外部来源白名单/时效/引用）；每个工具独立权限、配额、超时、沙箱、审计与红队。
5. **记忆升级**：L5 接入 hybrid/rerank、时间/版本/冲突、来源链；防记忆投毒/跨会话注入；记忆检索成为 Agent 工具之一，不自动当指令。
6. **评测扩展**：跑 `MultiHop-RAG`/`StratRAG`/`RAGRouter-Bench`/`RedQA`/`BrowseComp-Plus`（按许可/版本）与 GaRAGe 全量/内部中文金标；平台支持 `agentic_rag` task、轨迹/tool call/步骤成本/pass^k；人工抽检 + 独立裁判校准。
7. **验收**：复杂题相对 Fast RAG 有显著证据/答案增益且延迟/token 在预算内；轨迹可复现；路由误判/过度拒答可控；GAIA/DeepResearch 类暂不作生产门禁。

### Phase 3（8–16 周+）：按需前沿能力（不默认上）

- **时间/版本/冲突治理**：文档生效/失效时间、supersedes、冲突证据并列与“最新/权威”策略；评测用 evolveQA/EnterpriseRAG-Bench 冲突题/内部时效集。
- **GraphRAG/结构化检索试点**：只对关系查询/多跳/全局主题做 A/B，先建实体/关系评估集与成本基线；参考 2026 “Is GraphRAG Needed?” 的审计结论，不进默认主链路。
- **多模态/视觉文档 RAG**：PDF/报表/扫描件按需引入版面/视觉检索（ColPali 路线），评测 ViDoRe V3/CRAG-MM/内部页面证据；保留页码/区域引用。
- **Deep Research**：仅当有行业调研/综述业务需求，且基础检索/引用/拒答与成本闭环稳定后；用 BrowseComp-Plus/DeepResearch Bench 类 rubrics + 内部报告验收，不默认开启。
- **模型适配**：轨迹/反馈数据积累后做 SFT/偏好优化/工具策略后训练；Agentic RL 仅用于有稳定可验证环境与奖励的场景，不自研大规模 RL。
- **验收**：新增能力有独立业务价值与成本收益证明；不破坏 Fast RAG 基线与安全门禁。

## 5. 新形态下的评测体系：业界评测集是否“很多高质量”？

### 5.1 不是“多就等于高质量”：分级看

| 层级 | 高质量/成熟可用 | 中等/需复核（2025–2026 新） | 主要问题 |
|---|---|---|---|
| **证据/引用/拒答（人工金标）** | **GaRAGe**（2,366 题/35,351 人工 grounding passages + 人工引用答案；CC-BY-NC）；**SciFact rationale**（人工证据句，300 test，许可需核）；**CFEVER dev**（中文句子级证据/NEI，3k dev，test 无标签）；**ALCE**（英文引用 precision/recall，1k dev×3）；BioASQ（生物医学专家 snippets/答案，非商用） | CiteCheck（中文 citation faithfulness，含人工验证+LLM 合成负例；MIT 代码）；MultiHop-RAG（句子 fact evidence + null；HF 标 ODC-BY 待核）；PoliRAG-Bench（波兰语 citation-aware，2026-12）；EnterpriseRAG（指令遵循/企业非理想检索，2026-08 预印本） | 多数英文；NC 许可；部分任务不是开放 RAG；标注粒度/一致性需读论文；CFEVER test 无标签；BioASQ 单域 |
| **企业/端到端 RAG** | CRAG（4,409 题、5 域、8 题型、标准答案+拒答；CC-BY-NC-4.0；模拟 API）；**EnterpriseRAG-Bench**（2026-05，500 题/约 51.2 万文档、10 题型、gold docs+gold answer+answer_facts；MIT 代码；合成+LLM 验证/人工在环，非逐题人工证据）；RAGBench（100k、TRACe；CC-BY-4.0；GPT-4 标注） | RAGStress（2026 知识库退化）、Legal RAG Bench（2026 法律）、EnterpriseRAG（2026-08 指令遵循）、LiveRAG（SIGIR 2026） | 合成/LLM 判分/无人工逐题证据；大规模建库成本；许可/版本/数据计数差异；新基准未广泛复现 |
| **Agentic/搜索代理/轨迹** | tau²-bench / tau-bench（工具-用户多轮、策略、pass^k）；BFCL（工具调用 AST）；AgentDojo（安全 utility/ASR）；BrowseComp-Plus（固定语料 830 query/100,195 docs 可复现搜索代理）；DeepResearch Bench / II（报告质量+引用 rubric；注意评分流程变更造成历史不可比）；GAIA（通用助手，公开集有污染/饱和风险） | RAGRouter-Bench（2026-01 路由）、StratRAG（2026 多跳）、RAGCap-Bench（搜索预算）、RAGPerf（系统级）、RedQA/PerfRecall（证据覆盖 ACL 2026）、Query Robustness（EMNLP 2026 22,183 问法）、BrowseComp 变体、MC-Search（ICLR 2026 多模态 agentic search）、Confidence-Gated RAG（ICLR 2026） | 2026 大量预印本/新基准，复现少、指标/协议不一致（如评分器变更、不同预算）；LLM judge/报告 rubric 昂贵；环境/工具 mock 差异大；防污染需私有 holdout |
| **中文/多模态/动态知识** | **CFEVER dev**（中文句子证据）；C-MTEB/T2Retrieval/T2Ranking、DuRetrieval（中文段落检索人工 qrels；无答案/证据）；CRAG-MM（2025 多模态多轮，KDD Cup 2025）；ViDoRe V3（2026-01 文档检索+定位+生成；含私有组件）；多模态/长上下文/时效仍缺统一权威中文企业集 | CRUD-RAG（中文 8 万新闻、端到端任务；证据金标不明确）；RGB（中英固定上下文鲁棒性；NC-SA）；Loong（中英长上下文）；CFVBench/UniDoc-Bench/M4-RAG/Visual-RAG（2026）；TEMPO/evolveQA/OAKS/TimelyQABench（时效） | 中文高质量证据/企业集稀缺；不少新集私有/协议不一致/许可复杂；中文事实核查≠企业 RAG；时效集协议差异大 |

### 5.2 对我们新形态的评测建议

1. **先定层，再选集**：检索层（doc qrels）→ 证据层（人工 grounding/span/引用）→ 答案层（正确性/拒答/忠实）→ Agent 轨迹层（工具/步骤/预算/恢复）→ 安全层（注入/越权/投毒）→ 线上层（真实反馈/灰度）。不要用一个“总分”混合。
2. **主集与验收分开**：公开主集 = GaRAGe（按 [主数据集选型](../../research/eval/RAG评测主数据集最终选型.md)）；最终验收 = 内部中文业务证据金标 + 私有 holdout；公开集做能力回归/对照，避免刷榜/污染。
3. **新形态评测需要平台升级**：
   - task 类型：`grounding/evidence`、`agentic_rag`、`tool_use`、`interactive_multi_turn`、`safety`；
   - 记录：route/plan/tool calls/evidence IDs/retrieval rounds/verification/cost/latency/tokens；支持轨迹回放和确定性终态检查（mock tools/sandbox）；
   - 指标：证据 span recall/precision、claim citation precision/recall/faithfulness、拒答/过度拒答、答案正确性/完整性、pass^k、步骤/token/成本、恢复率；
   - 统计：多 trial、配对 CI、预注册与 FDR；LLM 裁判独立/校准/位置交换；人工抽检；版本/许可/污染检查。
4. **2026 新基准的采用原则**：只把 **可复现 + 数据/许可核实 + 标注/协议清楚 + 有基线** 的纳入能力集；预印本先小样本复现；不把单一 2026 排行榜分数写进发布门禁；企业/工具类先搭 mock 环境再用 tau²/BFCL/AgentDojo/BrowseComp-Plus 做回归/红队。

## 6. 不建议做 / 反向路线（避免“追新致落后”）

| 不要做 | 原因 | 替代 |
|---|---|---|
| 为“Agent 化”把简单知识问答都改成多步/多 Agent/Deep Research | 成本/延迟暴涨、错误传播、评测失真；企业问答多数是简单/中等题 | Router 分层：默认 Fast RAG，复杂题才 Agentic |
| 先上 GraphRAG/自研图库/多模态大平台再造 | 2026 实证对 GraphRAG 有争议，建图/更新/评测成本高；产品无明确需求会浪费 | 先补证据/引用/时效/中文金标；Graph/视觉按场景 A/B 试点 |
| 默认上多 Agent/重型编排框架（LangGraph/AutoGen/CrewAI/旧 AgentRunner 复活） | 与现有 Pulsar/RunEngine 事件溯源重复；上下文同步/成本/权限/审计难 | 复用现有 RunEngine + 单 Agent + ToolRegistry + 外置 TaskState；借鉴 routine/handoff/验证器最小原语 |
| 现在就做 Agentic RL/后训练 | 环境/奖励/数据成本高、易 reward hacking；产品基础与评测未稳 | 先积累可重放轨迹、高质量反馈、确定性 verifier/SFT 样本；RL 后置 |
| 直接全量上 EnterpriseRAG-Bench 50 万文档做验收 | 建库/评测成本高；合成英文非真实业务，不能替代内部中文验收 | 先 GaRAGe + 内部中文金标；EnterpriseRAG-Bench 按需跑子集/后续企业压力集 |
| 继续把自建 evidence / 旧 BEIR 当证据/Agent 验收 | 构念效度低、跨批不可比 | 公开主集 GaRAGe + 内部人工证据 span/引用金标；旧集降级回归/诊断 |
| 只评最终答案、不看轨迹和成本 | Agentic 多步错误会累积；高分可能靠多次重试/高 token；无法定位与复现 | outcome + trajectory + cost + pass^k；记录工具/步骤/证据/裁决 |

## 7. 验收清单与里程碑

| 阶段 | 关键交付 | 验收标准（建议） |
|---|---|---|
| **Phase 0** | 主集/内部金标接入、生产默认检索灰度、citation 校验/历史检索、基线报告 | GaRAGe dev 子集与中文金标基线跑通；生产默认配置无显著退化；citation 边界/证据 ID 100%；trace 可回放 |
| **Phase 1** | Router v0、统一 RetrievalOrchestrator、Evidence Ledger/Verifier v0、只读工具、流式 | 路由准确率/误升级率达标；知识对话多轮检索提升；GaRAGe 证据/引用/拒答有可比基线；P95 在预算内；无越权 |
| **Phase 2** | 有界 Agentic Loop、TaskState、工具扩展、记忆升级、轨迹评测 | 复杂多跳/跨源显著优于 Fast RAG；轨迹/tool call/步骤成本可评；失败/超时回退可控；MultiHop/StratRAG 等子集通过基线；安全红队无高危 |
| **Phase 3** | 时效/Graph/多模态/Deep Research 按需、模型后训练 | 每个能力有独立业务收益 + 成本/质量 A/B + 安全门禁；不破坏默认 Fast RAG；私有 holdout 验收通过 |

## 8. 结论

1. **当前形态评估**：不是“全落后”——事件驱动、权限隔离、L1–L5 分层记忆、评测平台、261220 检索组件都是好地基；但线上仍是**固定单轮 RAG 管线**，无路由/工具/循环/验证/引用校验/轨迹评测，且默认配置仍是旧 dense/v1/no-rerank/no-packing，**相对 2026 前沿 Agentic RAG 是明显的能力形态落后，大致两代**。
2. **前沿判断**：业界不是“纯召回排序不行了”，而是 **召回排序成为 Agent 的检索工具/上下文基础设施**；前沿竞争在**路由/自适应检索、任务状态与验证、证据/引用/拒答、时间/冲突、多模态/图按需、上下文工程、成本与安全**。Fast RAG 仍是强默认，不要用“全 Agent 化”替代工程判断。
3. **演进路线**：按 **“可信评测 + 生产默认落地 → Router + Fast RAG + 证据/验证/工具 → 有界 Agentic 循环 + TaskState → 按需 Graph/多模态/Deep Research”** 四阶段；复用现有 RunEngine/事件溯源/授权出口/记忆/评测平台，不推倒、不引重型框架、不做默认多 Agent/RL。
4. **评测集**：新形态下高质量评测集确实更多，但不是“多=都高质量”：**GaRAGe（人工证据/引用/拒答）、CFEVER dev（中文句子证据）、SciFact rationale（过渡）、MultiHop-RAG、CRAG、EnterpriseRAG-Bench、RAGBench、ALCE/CiteCheck、tau²/BFCL/AgentDojo/BrowseComp-Plus/DeepResearch Bench** 各有层级与许可/成熟度限制；最终验收必须用**内部中文业务证据金标 + 私有 holdout**。评测平台需升级支持 **grounding 证据 span、Agent 轨迹/tool call/步骤成本/pass^k/安全**。
