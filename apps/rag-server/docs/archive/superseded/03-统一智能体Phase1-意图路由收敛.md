---
title: "03 · 统一智能体 Phase 1:意图路由收敛"
doc_type: design
status: superseded
owner: agent-server
created: 2026-11-28
updated: 2026-12-15
tags: [archive, routing, legacy]
superseded_by: "architecture/05-用户自建Agent与群聊交互架构设计.md"
---

# 03 · 统一智能体 Phase 1:意图路由收敛

> 状态:已落地(分支 `rag-agent`)
> 目标:把割裂的「知识对话」(`/api/conversations`)与「agent 任务」(`/api/agent/tasks`)
> 收敛为一个统一智能体入口 `/api/chat`:一个入口 + 意图识别路由 + 分级执行。
> 本阶段纯新增路由层,旧接口保持兼容不回归。

## 1. 统一入口与设计决策

### 1.1 新入口 `POST /api/chat`

请求体(`UnifiedChatReq`,proto 单一来源 `proto/ourchat/agent/v1/agent.proto`):

```json
{ "query": "帮我总结 A 文档并对比 B 文档", "sessionId": 12, "topK": 6 }
```

响应:**始终 SSE 流**(`text/event-stream`,手写 SSE 帧,与 `/conversations` 一致):

| 路径 | 事件序列 | 语义 |
|---|---|---|
| fast | `token`(逐字)→ `done`(messageId + citations) | 与旧对话完全一致 |
| agent | `run_created`(runId)→ 桥接 run 事件:`run_started` / `tool_called` / `tool_result` / `final_answer` / `run_completed` / `run_failed` | 事件名即 run 事件类型,与 `/runs/:runId/stream` 同形 |
| 出错 | `error` | 收尾帧 |

前端统一消费一条流:收到 `token` 渲染正文;收到 `tool_*` 渲染进度;收到
`final_answer` 显示答案。agent path 断线重连仍走 `/runs/:runId/stream`(Last-Event-ID 补发)。

### 1.2 会话容器:复用 `Conversation`(而非 `TaskSession`)

理由:

1. **fast path 强绑 Conversation**。设计要求 fast path 直接复用 `ChatService.stream_answer`,
   它读 `Message` 历史、写 assistant 回答 + citations、首轮回填标题——全部基于
   `Conversation/Message`。选 Conversation 让 fast path 零改动;若选 TaskSession 则要新写
   一套消息存取逻辑,违背最小改动。
2. **统一智能体的产品形态是"对话型"**:一个会话里简单问题直答、复杂任务异步编排。
   `Message` 天然承载两种回答的历史(agent 最终答案回写为 assistant 消息,Phase 2)。
3. **agent path 代价极小**:`runs` 表新增可空 `conversation_id`(FK → conversations),
   统一入口提交的 run 归组到会话;旧 `/agent/tasks` 继续走 `task_session_id`,互不影响。

### 1.3 路由决策落库:新表 `route_decisions`

fast path 没有 run,无法塞 `Run.payload`,故新建轻量表覆盖两条路径,为后续
「路由准确率」评测留数据:

| 列 | 含义 |
|---|---|
| user_id / session_id | 多租户归属(FK) |
| query | 截断 512 |
| intent / path / confidence / reason / layer | 决策结果(layer ∈ llm / llm_fallback) |
| latency_ms | 路由耗时 |
| run_id | agent path 关联 run(可空) |
| created_at | 时间 |

## 2. 意图路由:LLM 判断(路由即工具思想)

实现:`src/rag_server/modules/unified/routing.py`(`IntentRouter`)。

**设计决策(用户拍板)**:第一层意图识别就交给 LLM——我们只提供工具,由 LLM 判断
请求是简单还是复杂:

- **fast**:简单问题(寒暄/单点知识问答),一次检索即可答,**不进入多步工具编排**;
- **agent**:需要工具编排(总结/对比/整理多文档、查文档清单等元信息)。

不做零成本正则规则层:规则脆、维护成本高,且拦不住"我有哪篇文档?"这类短元信息
问法(会被"短查询→fast"误伤,RAG 语义检索答不了文档清单问题——线上实测踩坑)。

路由提示词把工具能力(list_documents/retrieve_knowledge/summarize_document/organize)
描述给 LLM,由它输出一行 JSON:

```
你是一个意图路由器。你可以使用以下工具帮助用户:
- retrieve_knowledge:语义检索用户知识库片段(回答资料内容类问题);
- list_documents:列出用户已上传的全部文档;
- summarize_document:概括某一个文档;
- organize:按文件名关键词筛选文档。
请判断用户请求该走哪条执行路径:
- fast:简单问题(寒暄、闲聊、单个知识点问答),一次检索即可回答,
  不需要进入多步工具编排;
- agent:需要多步工具编排。例如:总结/对比/整理多个文档、跨文档综合分析、
  "帮我做某件事"类任务,以及"我有哪篇文档/有哪些资料"这类要查文档清单的元信息问题
  (清单靠工具查询,语义检索答不了)。
只输出一行 JSON(不要 markdown 代码块、不要其他任何文字),字段如下:
{"intent": "greeting|knowledge|doc_inventory|multi_doc|organize|other",
 "complexity": "simple|complex", "path": "fast|agent",
 "reason": "一句话理由", "confidence": 0.0到1.0之间的小数}
```

解析容错:剥 markdown 代码围栏 → `json.loads` → 校验 `path ∈ {fast, agent}`、
`confidence ∈ [0,1]`;任何失败(JSON 非法/字段缺失/path 非法/模型异常)一律
**llm_fallback → fast**(不确定时永远走便宜路径)。layer 落库值:`llm` / `llm_fallback`。

### 升级/降级预留(Phase 2)

路由结构已预留钩子(当前恒 False,调用点见 `unified/router.py`):

- `maybe_upgrade_after_retrieve` — fast path 检索为空或低置信度 → 升级 agent;
- `maybe_downgrade_no_tools` — agent path 首轮无工具调用 → 降级直答。

## 3. 分级执行(复用现状,不重写)

```mermaid
flowchart TD
    A[POST /api/chat] --> B{query 非空 / topK 1-20}
    B -- 非法 --> E400[400]
    B --> C[ensure_owned Conversation]
    C -- 非本人会话 --> E404[404]
    C --> D[IntentRouter.route<br/>LLM 判断(路由即工具)]
    D -- 判简单 --> FP[fast path]
    D -- 判复杂 --> AG[agent path]
    D -- 解析失败/LLM 异常 --> FALLBACK[llm_fallback → fast<br/>便宜路径兜底]
    FP --> R1[RagRetriever.retrieve<br/>user 过滤写死]
    R1 --> S1[ChatService.stream_answer<br/>SSE: token → done]
    AG --> M1[存用户 Message + 标题回填]
    M1 --> CR[create_run<br/>kind=agent_task<br/>conversation_id=会话]
    CR --> Q[producer.send RunJob AGENT<br/>Pulsar 入队]
    Q --> W[worker RunProcessor → AgentRunnerService<br/>ReAct 工具循环 ≤8 步]
    Q --> BR[HTTP 侧 SSE 桥接<br/>subscribe + 补发 + watermark 去重]
    BR --> EV[tool_called / tool_result / final_answer<br/>run_completed 收尾]
    S1 --> SAVE[route_decisions 落库<br/>失败仅记日志不阻断]
    BR --> SAVE
```

- fast path:复用 `ChatService.stream_answer`(检索 → 拼 prompt → 流式 → 存回答),
  **不产生 Pulsar 消息**;
- agent path:复用 `create_run` + `producer.send(RunJob AGENT)` + 事件流,
  worker 端 `AgentRunnerService` 零改动;HTTP 侧经 `shared/run_bridge.py` 桥接
  run 事件到本次 SSE 响应(先订阅、后补发、watermark 去重、终态收尾,与
  `/runs/:runId/stream` 同构);
- 事件溯源纪律:agent path 的 run 全程走 `RunEngine` 生命周期(start/emit/complete/fail),
  断线补发与幂等由既有机制保证。

## 4. 多租户与兼容性

- 检索只经 `RagRetriever`(user 过滤写死在 `vector.search_by_user`),统一入口不新增
  任何检索旁路;
- 会话归属沿用 `ConversationsService.ensure_owned` 预检(切 SSE 头之前抛 404);
- 旧接口 `/api/conversations/*`、`/api/agent/tasks`、`/runs/*` 原样可用,零改动;
- `RunEngine.create_run` 新增的 `conversation_id` 是可选参数(默认 None),
  对现有全部调用点(摄取/demo/旧 agent 任务)向后兼容。

## 5. 契约与数据变更

- proto 新增 `UnifiedChatReq` / `ChatRunCreatedEvent`(`buf generate` 重新生成,
  Python + TS 两侧生成物已更新);
- `runs.conversation_id`(可空 FK + 索引)+ 新表 `route_decisions`;
- alembic 迁移:`alembic/versions/a7d3f2c1e9b4_unified_chat_routing.py`。

## 6. 测试

- `tests/test_unified_routing.py`:LLM 分类(问候→fast、文档清单→agent、代码围栏剥壳)、
  非法输出/LLM 异常兜底、置信度钳制、决策落库形状;
- `tests/test_unified_chat.py`(httpx + 依赖覆盖,不连真实中间件):fast path 流式直答
  且无 Pulsar、agent path 建 run + 入队 + 事件桥接 + 决策落库、归属 404、参数 400;
- 旧接口回归:全量 `pytest` + `tools/e2e_test.py`(需中间件)。
