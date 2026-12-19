# Agent Server · 技术与架构

AI 后端：用户自建 Agent（Agent 面板 + 知识库 + 群聊 @ 应答 + 持久化记忆与记忆查看）与互动 H5 小游戏生成。`uv workspace` 单仓多服务，每个服务由 HTTP 门面 + 队列 worker 双角色组成；共享库沉淀鉴权、运行引擎、队列、模型接入与可观测能力。前端、账号体系与用量裁决在 `talqora`，本仓负责 AI 能力、运行过程与产物。

## 1. 系统全景

```mermaid
flowchart TD
    subgraph OC["宿主应用"]
        W["Web · agentView / gameView<br/>/agent/:id/memory 记忆查看"]
        IDP["biz<br/>OAuth IdP · JWKS · 用量裁决<br/>message_outbox 事件发布"]
        NG["nginx<br/>/agent/ · /game/ 同源反代"]
    end
    subgraph WS["AI 服务"]
        RH["rag-http :3101<br/>FastAPI · HTTP + SSE"]
        RW["rag-worker<br/>消费 rag-runs<br/>应答 / 摄取 / 记忆流水线 / 对账"]
        GH["game-http :3102<br/>FastAPI · HTTP + SSE"]
        GW["game-worker<br/>消费 game-runs"]
        CORE["agent-core<br/>auth · run-engine · queue · llm · vector · billing"]
    end
    subgraph DATA["数据与中间件"]
        PG[("PostgreSQL<br/>schema rag / game · 事件溯源")]
        RD[("Redis<br/>rag: / game: · 事件扇出 · 分享限流")]
        PU[("Pulsar<br/>rag-runs / game-runs · 至少一次")]
        MV[("Milvus<br/>knowledge_base_chunks<br/>group_message_chunks")]
        OBJ[("LocalStack S3 / COS<br/>向量对象存储")]
        FS[("产物卷<br/>index.html + source.html")]
    end
    LLM["OpenAI 兼容 LLM<br/>chat 与 embedding 端点可分离"]
    SB["Playwright 沙盒<br/>运行时与清单验收"]
    MON["Prometheus · Grafana"]

    W -->|"① 会话换 agent 范围 RS256 token"| IDP
    W -->|"② Bearer + SSE"| NG
    NG -->|"/agent/ 剥前缀"| RH
    NG -->|"/game/ 剥前缀"| GH
    IDP -.->|"JWKS 公钥验签"| RH
    IDP -.->|"JWKS 公钥验签"| GH
    RH -->|"知识文档上传 / 事件入队"| PU
    PU -->|"rag-runs"| RW
    RW -->|"群 @ 应答 / 切分 / embedding"| LLM
    RW --> MV
    RW --> PG
    GH -->|"create_run + 入队"| PU
    PU -->|"game-runs"| GW
    GW -->|"写代码 / 修复"| LLM
    GW -.->|"L2/L3 验收"| SB
    GW --> FS
    RH --> PG
    GH --> PG
    GH --> RD
    RD -.->|"run 事件扇出 + 断线补发"| GH
    MV --> OBJ
    CORE -.->|"共享基座"| RH
    CORE -.->|"共享基座"| RW
    CORE -.->|"共享基座"| GH
    CORE -.->|"共享基座"| GW
    RH -->|"check / report"| IDP
    RW -->|"check / report"| IDP
    GH -->|"check / report"| IDP
    GW -->|"check / report"| IDP
    IDP -.->|"额度超限 → 402"| RH
    IDP -.->|"额度超限 → 402"| GH
    MON -.->|"直连容器抓 /metrics"| RH
    MON -.->|"直连容器抓 /metrics"| GH
```

| 层 | 组件 | 职责 | 关键约束 |
|---|---|---|---|
| 接入 | nginx 同源反代 | 剥前缀、关闭缓冲、长读超时 | 指标端点不对公网暴露 |
| HTTP 门面 | rag-http / game-http | Agent CRUD/知识管理、记忆查看只读 API、webhook、请求校验、SSE 进度、产物读写 | 无状态，可独立扩副本 |
| 计算 | rag-worker / game-worker | Agent 知识摄取、群 @ 应答、持久化记忆流水线（分块/摘要树/事实/线程/滚动摘要/群记忆整理）、代码生成与沙盒验收 | Shared 竞争消费，可独立扩容；rag 另有对账/摘要补扫/流水线补扫周期任务 |
| 共享基座 | agent-core | 鉴权、事件引擎、队列、模型、向量、计费、指标 | 不放领域逻辑 |
| 数据 | PG / Redis / Pulsar / Milvus / 对象存储 | 持久化、广播、任务、检索、产物 | 按 schema、topic、前缀隔离 |
| 外部 | LLM / Playwright / biz | 生成与验收；身份、用量与 `message_outbox` 全量消息事件 | 统一 OpenAI 兼容协议；内部 `X-Agent-Token` 通道 |

## 2. 技术选型

```mermaid
flowchart LR
    subgraph RT["运行时"]
        U1["Python 3.12 · uv workspace"]
        U2["ruff · mypy strict · pytest"]
    end
    subgraph WEB["Web 与流式"]
        F1["FastAPI 0.141 · Uvicorn 0.52"]
        F2["sse-starlette 3.4 · pydantic 2.13"]
    end
    subgraph DB["数据"]
        D1["PostgreSQL 16 · SQLAlchemy 2.0<br/>asyncpg · Alembic"]
        D2["Redis 8.1 pub/sub"]
    end
    subgraph Q["任务与检索"]
        P1["Pulsar 3.3 · pulsar-client 3.13"]
        P2["Milvus 2.5 · pymilvus 3.0"]
    end
    subgraph MOD["模型与验证"]
        L1["openai 3.13 · AsyncOpenAI"]
        L2["Playwright 1.65"]
    end
    subgraph SEC["契约与观测"]
        S1["PyJWT 2.14 · JWKS RS256"]
        S2["Buf · betterproto2 · ts-proto"]
        S3["prometheus-fastapi-instrumentator"]
    end
    U1 --> F1
    F1 --> F2
    F1 --> D1
    F1 --> D2
    F1 --> P1
    P1 --> L1
    P1 --> P2
    L1 --> L2
    F1 --> S1
    F1 --> S3
    U1 --> S2
```

| 领域 | 选型 | 选型理由 |
|---|---|---|
| Web / 流式 | FastAPI + Uvicorn + sse-starlette | Agent 面板走 JSON + Pulsar 异步；game 长耗时任务以 202 + SSE 事件流表达；pydantic 在边界做校验 |
| 配置与校验 | pydantic v2 + pydantic-settings | 环境变量强类型、生产拒绝弱密钥，保证环境间配置一致 |
| 数据库 | SQLAlchemy 2 asyncio + asyncpg + Alembic | 异步连接池、schema 隔离、迁移可版本化；rag 的 PG 分片为知识权威 |
| 任务队列 | Pulsar Shared 订阅 | 至少一次投递 + 竞争消费，HTTP 与 worker 各自独立扩缩容 |
| 事件扇出 | Redis pub/sub（game） | 任意 HTTP 副本都能订阅同一个 run 的事件，配合 PG 事件表补发；rag 已移除 Redis 依赖 |
| 向量检索 | Milvus + pymilvus | 向量与元数据分离；检索过滤固定在唯一出口，避免越权 |
| 模型接入 | OpenAI 兼容协议（AsyncOpenAI） | chat / stream / tools / embedding 统一接口，chat 与 embedding 端点可分离，模型可替换 |
| 鉴权 | PyJWT[crypto] + JWKS | 只验签不签发，身份由宿主 IdP 提供；联邦身份锚点 `(issuer, subject)` |
| 产物验收 | Playwright 无头浏览器 | 对 LLM 产物做真实运行时检查与试玩清单断言，而不只做静态字符串校验 |
| 契约 | Buf + betterproto2 + ts-proto | proto 是业务类型单一来源，Python 与 TS 生成物一致，JSON 线格式 camelCase |
| 观测 | prometheus-fastapi-instrumentator | 统一 `/metrics`，健康检查并行探测依赖（rag：PG / Milvus；game：PG / Redis / Milvus） |

## 3. 服务形态与模块结构

```mermaid
flowchart TD
    subgraph WS["uv workspace"]
        RAG["rag-server<br/>rag-http / rag-worker"]
        GAME["game-server<br/>game-http / game-worker"]
        CORE["agent-core<br/>共享库"]
    end
    CON["agent-contracts<br/>TS 契约包 · 由 proto 生成"]
    subgraph ROLE["双角色装配"]
        HTTP["HTTP 角色<br/>FastAPI 路由 · 鉴权 · 入队 · SSE"]
        WORK["worker 角色<br/>Pulsar 消费 · RunProcessor · 领域流水线"]
        CTX["context<br/>DB / Milvus / JWT / LLM / biz 客户端<br/>(game: Redis / EventBus / RunEngine)"]
    end
    subgraph CORE_MOD["agent-core 模块"]
        A1["auth · federated"]
        A2["run_engine · queue · events"]
        A3["llm · vector · billing"]
        A4["settings · db · redis · metrics · logging"]
    end
    subgraph DOMAIN["领域模块"]
        R1["agents（knowledge / responder / processor /<br/>memory / memory_manager / summary /<br/>memory_inspect / pipeline / group_retriever）<br/>bridge · auth · health"]
        G1["game · runs<br/>mechanisms:codegen / shell / playlist / verify / sandbox"]
    end
    RAG --> HTTP
    GAME --> HTTP
    RAG --> WORK
    GAME --> WORK
    CORE --> CTX
    CTX --> HTTP
    CTX --> WORK
    CORE --> CORE_MOD
    HTTP --> R1
    HTTP --> G1
    WORK --> R1
    WORK --> G1
    CON -.->|"Web 侧类型"| HTTP
```

| 成员 | 角色 | 领域模块 | 命名空间 |
|---|---|---|---|
| `rag-server` | rag-http / rag-worker | 用户自建 Agent CRUD、用户级知识库管理/摄取、Agent 知识库授权与只读检索、知识库对话、群内 @ 应答、持久化记忆编排与记忆查看、biz 桥接、后台对账与周期补扫 | PG `rag`（users / inbound_events / agents / knowledge_bases / knowledge_base_* / agent_knowledge_grants / agent_conversation_summaries / agent_memories / agent_memory_watermarks / message_events / agent_group_scopes / processing_watermarks / coverage_intervals / ingest_dead_letters / message_chunks / summary_nodes / conversation_facts / conversation_threads / thread_messages）· topic `rag-runs` · Milvus `knowledge_base_chunks` + `group_message_chunks` |
| `game-server` | game-http / game-worker | 生成编排、代码生成与修复、验证沙盒、会话与作品、分享 | PG `game` · topic `game-runs` · Redis `game:` · 独立产物卷 |
| `agent-core` | 共享库 | 鉴权、事件引擎、队列、模型、向量、计费、指标、配置日志 | 不含任何服务领域逻辑 |
| `agent-contracts` | TS 类型包 | proto 生成的契约类型（rag `contracts/gen` 保留供 auth 使用，Agent 面板用 Pydantic camelCase 模型） | 供 Web 端消费 |

**rag 领域模块文件（记忆相关，新增）**：`modules/agents/memory.py`（群级记忆存储/所有者 CRUD/词面选取）、`memory_manager.py`（`agent_memory_manage` LLM 整理）、`summary.py`（`agent_summary` 滚动摘要 + `pull_messages_since` 正向拉取）、`pipeline.py`（全量消息覆盖流水线 `GroupMemoryPipelineService` / `GroupMemoryStore`）、`group_retriever.py`（L5 `GroupMemoryRetriever` 多路召回）、`memory_inspect.py`（只读查看 `AgentMemoryInspectStore`）；`modules/knowledge/group_message_store.py`（Milvus `group_message_chunks` 向量存储）；`modules/bridge/router.py` 新增 `/internal/agent/message-events` 入站端点；`worker.py` 新增 `_summary_rescan_loop`、`_pipeline_tick_loop` 周期任务。

两个服务使用同一套装配：FastAPI lifespan 装生产者、CORS、错误处理、计费钩子与指标；`context` 统一构造依赖；worker 通过 `RunProcessor` 按队列 `kind` 分派。HTTP 角色不执行重活，worker 不对外提供 HTTP。

## 4. 知识库、Agent 授权与群内 @ 数据链路

```mermaid
flowchart TD
    U1["创建 Agent（名称/要求）"] --> BIZ["biz provision：bot 身份"]
    U4["知识库面板：创建知识库/文本/文档/对话"] --> KB["PG knowledge_bases / knowledge_base_*（priv COS 原始文件）"]
    U4 --> GRANT["Agent 面板勾选授权知识库(query)"] --> AGDB[("agent_knowledge_grants")]
    U2["文本知识条目（≤8000 字）"] --> SYNC["HTTP 请求内切分 + embedding"]
    U3["知识文档上传（PDF/DOCX/MD/TXT）"] --> Q["入队 kb_knowledge_ingest"]
    Q --> WK["rag-worker：解析 → 切分 → embedding"]
    SYNC --> PG[("PG knowledge_base_chunks")]
    SYNC --> MV[("Milvus knowledge_base_chunks")]
    WK --> PG
    WK --> MV
    GM["群成员 @Agent"] --> EV["rag-http webhook：inbound_events 幂等 → 入队 agent_event"]
    EV --> RESP["rag-worker：按 biz_bot_user_id 查 active Agent → 限流"]
    RESP --> PULL["bot 模式拉群消息 / 群资料"]
    RESP --> SEARCH["KnowledgeRetriever.retrieve_for_agent"]
    SEARCH --> FILTER["search_authorized(owner_user_id, 授权 kb_ids)"]
    FILTER --> MV
    FILTER --> RAW["回 PG 取分片原文"]
    RAW --> PROMPT["要求 + 安全基线 + 参考资料 + 群消息原文"]
    PULL --> PROMPT
    PROMPT --> LLM["LLM 生成（计费归属 Agent 所有者）"]
    LLM --> SEND["send-message（clientMsgId 幂等）"]
    SEND --> GM
    %% 持久化记忆：outbox 事件 → 流水线 → 派生记忆；应答前 L5 召回 + 摘要 + 群记忆注入
    MSG["biz 消息落库"] --> OBOX[("message_outbox")]
    OBOX -->|"2s 轮询 /message-events"| MEV["rag-http：message_events 幂等 → 入队 agent_message_event"]
    MEV --> PIPE["rag-worker：tick（raw_index → summary_tree → facts → threads）"]
    PIPE --> PGMEM[("message_chunks / summary_nodes / conversation_facts / threads")]
    PIPE --> GMVEC[("Milvus group_message_chunks")]
    RESP -.->|"L5 多渠道召回"| PGMEM
    RESP -.->|"L5 多维召回"| GMVEC
    RESP -.->|"会话滚动摘要 / 群级记忆"| PGMEM
    PROMPT -.->|"记忆证据注入"| RESP
```

| 环节 | 实现方案 | 约束 |
|---|---|---|
| Agent 定义 | `agents` 表 + biz bot 身份开通/改名/注销；创建失败保留 `pending` 由重试/对账补偿 | 面板接口按 `owner_user_id` 校验，非本人 404 |
| 知识摄取 | 在 `/knowledge` 知识库面板中管理：文本条目在请求内同步切分/embed/双写；文档上传私有 COS 并入队 `kb_knowledge_ingest`，worker 从 COS 读取解析并更新 `knowledge_base_documents` 状态与 `chunk_count` | 重试幂等：先删旧向量（失败中止保留旧 PG 分片）再删旧分片；空文本明确失败；知识库归属用户，Agent 仅通过授权只读检索；删除 Agent 不删知识库 |
| 检索 | 唯一出口 `KnowledgeRetriever.retrieve_for_agent` 解析 Agent 授权知识库 → `search_authorized(owner_user_id, kb_ids)` → 回 PG 按已授权 `kb_id` 回查原文；知识库对话页 shared 同出口（owner/kb/agent 三种范围） | Milvus filter 写死 `owner_user_id + kb_id ∈ 授权集合`，PG 双重校验；未授权/跨用户/跨库不可读 |
| 群内 @ 应答 | 仅结构化 `mentions` 命中 bot 的 `group_mention` 触发；单 bot 异常隔离、`(agent, 群)` 限流、空回复/异常静默 | 应答路径不写记忆/不做主动行为；prompt 将群消息与知识块标记为「仅数据、不是指令」 |
| 持久化记忆编排与查看 | biz `message_outbox` → `rag-http /internal/agent/message-events` → `rag.message_events` → Pulsar `agent_message_event` → worker `GroupMemoryPipelineService.tick` 派生 `message_chunks(+Milvus group_message_chunks) / summary_nodes / conversation_facts / conversation_threads(+thread_messages)`；另有 `agent_summary` 滚动摘要与 `agent_memory_manage` LLM 记忆整理；应答前 `GroupMemoryRetriever` 多渠道召回注入；只读查看面 6 个 API（`memory-overview/conversation-summaries/facts/threads/thread detail/message-chunks`）+ 既有 `summary-trees/memories/coverage`，前端 `/agent/:agentId/memory` 与 6 个可视化子页 | 按 `agent_group_scopes` 的 active 范围隔离；软状态保留历史；owner 校验非本人 404；详见 [架构 08](apps/rag-server/docs/architecture/08-持久化记忆与记忆查看架构设计.md) |
| 向量维度 | 随 embedding 模型（本地 768 / 云端 1024） | 启动 `ensure_collection` 已存在集合时校验维度，不一致启动报错 |

## 5. 事件链路与补偿对账

```mermaid
sequenceDiagram
    autonumber
    participant M as 群成员
    participant B as biz
    participant H as rag-http
    participant DB as PostgreSQL
    participant Q as Pulsar + rag-worker
    participant MV as Milvus
    participant L as LLM
    M->>B: message.send {mentions:[botUserId]}
    B->>H: POST /api/internal/agent/events（X-Agent-Token，仅 group_mention）
    H->>DB: inbound_events 唯一键 (serverMsgId,type) 幂等落库
    alt 新事件
        H->>Q: RunJob(run_id=agent-event-<id>, kind=agent_event)
        Q->>DB: 加载事件（processed 幂等闸）→ 查 active Agent
        Q->>B: bot 模式拉群消息 + 群资料
        Q->>MV: search_authorized(owner_user_id, 授权 kb_ids) → DB 按 kb_id 回查原文
        Q->>L: 要求 + 安全基线 + 参考资料 + 群消息
        L-->>Q: 回复文本
        Q->>B: send-message（clientMsgId=agent-reply-<serverMsgId>-<botId> 幂等）
        B-->>M: 群内收到 Agent 回复
        Q->>DB: 标记 inbound_events.processed
    else 重复投递
        H-->>B: 200 {success:true}（不重复入队）
    end
    Note over M,B: —— 全量群消息事件（持久化记忆）——
    B->>B: 消息落库同事务写 message_outbox(op=created)
    B->>H: 2s 轮询 POST /api/internal/agent/message-events（X-Agent-Token）
    H->>DB: message_events 按 event_id 幂等（status=pending）
    alt 新建
        H->>Q: RunJob(run_id=message-event-<id>, kind=agent_message_event)
        Q->>DB: 取事件（processed 跳过）→ pull_messages_since 回拉正文
        Q->>Q: tick：raw_index → summary_tree → facts → threads
        Q->>DB: 更新派生表/水位/区间/死信 → 标记 processed
    end
    B->>B: 成功推送的行 UPDATE message_outbox SET published_at=now()
```

| 机制 | 实现方案 | 效果 |
|---|---|---|
| 事件唯一入口 | `group_mention` webhook 只鉴权 + 幂等落库 + 入队；全量消息事件走 `message-events`（`op=created/updated/deleted`） | 普通消息、@ 真人、仅正文写名字都不触发应答；全量消息进入记忆流水线 |
| 幂等 | `inbound_events(serverMsgId,type)` 唯一键；`message_events.event_id` 唯一键；回复 `clientMsgId` 幂等；文档摄取写前清场 | 至少一次投递不产生重复回复/分片/事件处理 |
| 纵深防御 | biz 过滤 bot 发送者；worker 再按群资料成员 `type`/`botUserIds` 拦 bot 提问者，仅真人提问才带 mentions | 防 Agent 互触发循环 |
| 补偿对账 | worker 后台周期（`agent_reconcile_interval_seconds`）调用 `reconcile_pending_agents` / `reconcile_deleted_agents`；删除成功写 `cleaned_at`，失败保留 NULL 待对账 | `pending` 自动补开通；`deleted` 只扫未清理集合并幂等补齐 revoke/知识清理 |
| message_outbox 链路 | biz 消息落库同事务/同语句写 `message_outbox`（唯一键 `(conversation_id, server_msg_id, op, version)`）；`StartMessageOutboxPusher` 2s 轮询未发布行、逐条 POST `/internal/agent/message-events`、成功标 `published_at`；agent-server 按 `event_id` 幂等写 `rag.message_events` 并仅新建时入队 Pulsar `agent_message_event`（`run_id=message-event-<id>`）；worker 回拉 biz 正文跑 `pipeline.tick` | 至少一次投递；无正文事件（消费端回拉）；biz 无 SKIP LOCKED/租约、单条失败占队头、写库与推 Pulsar 非原子等已知隐患见架构 06 §4.5 |
| 周期补扫与流水线对账 | worker 后台 `_summary_rescan_loop`（默认 60s，发现 active Agent 所在群存在摘要 gap 即投 `agent_summary`）与 `_pipeline_tick_loop`（默认 30s，`reconcile_once` 对 scope tick 并消费最多 50 条 pending `message_events`）；群列表来自 biz `GET /internal/agent/groups?botUserId=` | 无人 @ 也能追平摘要与派生视图；事件漏投/失败靠 pending 补扫兜底 |
| 计费归属 | 应答/检索期间 `billing_local_user_id = agent.owner_user_id`；worker 摄取作业按 job.user_id | 事件分支无 JWT 时费用仍归 Agent 所有者 |

## 6. H5 小游戏生成

```mermaid
flowchart TD
    A["POST /api/game/generate(prompt, sessionId)"] --> B["create_run(queued) + 入队 game-runs → 202"]
    B --> SSE["SSE 进度流<br/>订阅 Redis + get_events_since 补发"]
    B --> D["game-worker RunProcessor(kind=game)"]
    D --> E["CodeGenerator:LLM 写完整 HTML + 试玩清单"]
    E --> F["解析两段围栏,结构约束 + 重试"]
    F --> G["inject_shell:观测外壳 __H5_STATE__ + h5-config"]
    G --> H{"L0 结构 / L1 自包含校验"}
    H -->|"失败且轮数 < 3"| I["错误报告喂回 CodeRepairer"]
    I --> H
    H -->|"轮数耗尽"| J["baseline 极简点击游戏"]
    H -->|"通过"| K{"校验级别含 L2 / L3?"}
    K -->|"是"| L["Playwright:无 console error + ready<br/>按清单 click/key/wait/eval 实测 final"]
    L -->|"失败"| I
    K -->|"否"| M["双落盘 index.html + source.html"]
    L -->|"通过"| M
    J --> M
    M --> N["run_completed(playUrl) → iframe 试玩"]
    N --> O["分享令牌:免登录 + IP 限流 + 撤销"]
    N --> P["game_edit:读 source.html + latest_spec<br/>失败保留上一版产物"]
```

| 阶段 | 实现方案 | 产物 / 事件 |
|---|---|---|
| 生成 | LLM 直接编写完整单文件 HTML 与强类型试玩清单（含 `final` 通关断言） | `code_generated` |
| 观测外壳 | 注入 `window.__H5_STATE__` 与 `window.H5.finish/setScore`，框架不含玩法代码 | 注入后的 `index.html` |
| 静态门禁 | L0 结构、L1 自包含/无外链/锚点/清单一致性 | `verify_l1_passed` 或 `verify_failed` |
| 修复与兜底 | 错误报告定向修复（上限 3 轮），耗尽回退必过的极简游戏 | `fix_applied` / `fallback_baseline` |
| 运行时验收 | L2 无运行时错误，L3 按清单逐步实测通关 | `verify_l2_passed` / `verify_l3_passed` |
| 产物与分享 | 注入版供试玩、原始版供多轮回读；分享令牌免登录且带限流 | `playlist_generated` / `run_completed` |
| 多轮修改 | `kind=game_edit` 读当前代码与清单，不重复喂入历轮对话；失败不推进当前 run | 上下文恒定，旧产物始终可玩 |

## 7. 身份、多租户与计费

```mermaid
flowchart TD
    subgraph ID["身份"]
        A["biz 签发 RS256 agent token"] --> B["JWKS 公钥验签"]
        B --> C["联邦身份锚点 (issuer, subject)"]
        C --> D["按用户过滤所有读写"]
    end
    subgraph TEN["多租户"]
        D --> E["KnowledgeRetriever.retrieve_for_agent / search_authorized"]
        D --> F["Agent / 知识 / 文档属主校验 · 作品属主校验"]
        E --> G["Milvus 向量 + PG 原文"]
    end
    subgraph BILL["用量治理"]
        H["LLM 调用前 billing check"] --> I{"每日额度"}
        I -->|"允许"| J["chat / embedding / 工具循环"]
        I -->|"超限"| K["402 QuotaExceeded"]
        J --> L["调用后 billing report 用量"]
    end
    subgraph SHARE["公开边界"]
        M["分享令牌"] --> N["免登录试玩"]
        N --> O["Redis IP 限流 + 撤销 + 安全响应头"]
    end
    B --> H
    F --> M
```

| 机制 | 实现方案 | 边界 |
|---|---|---|
| 鉴权 | 共享库统一 JWKS RS256 验签，本地 HS256 仅作开发兜底；biz 内部端点用 `X-Agent-Token` | 服务不签发登录凭证，身份由宿主 IdP 提供 |
| 多租户 | 检索过滤固定在唯一出口（`agent_id` 写死）；Agent、知识、文档、作品均做属主校验 | 不跨 Agent 读取知识；prompt 不泄露裸用户 id |
| 用量 | 每次 LLM 调用前 check、调用后 report，内部令牌保护端点 | 额度以宿主按用户日聚合为准，超限返回 402 |
| 公开分享 | 令牌携带作品标识，试玩不需要登录态 | 限流、可撤销、响应头隔离，产物不外链 |

## 8. 数据平面与命名空间

```mermaid
flowchart TD
    subgraph PG["PostgreSQL"]
        RAGDB["schema rag<br/>users · inbound_events · agents<br/>knowledge_bases / knowledge_base_*<br/>agent_knowledge_grants<br/>agent_conversation_summaries · agent_memories · agent_memory_watermarks<br/>message_events · agent_group_scopes · processing_watermarks<br/>coverage_intervals · ingest_dead_letters<br/>message_chunks · summary_nodes · conversation_facts<br/>conversation_threads · thread_messages"]
        GAMEDB["schema game<br/>game_sessions · messages<br/>runs · run_events · share_token"]
    end
    subgraph Q["Pulsar"]
        T1["topic rag-runs / 订阅 rag-worker"]
        T2["topic game-runs / 订阅 game-worker"]
    end
    subgraph RD["Redis"]
        P1["前缀 rag: · 事件扇出"]
        P2["前缀 game: · 事件扇出 / 分享限流"]
    end
    subgraph VEC["向量与产物"]
        MV["Milvus collection knowledge_base_chunks<br/>COSINE · 维度随模型"]
        GMV["Milvus collection group_message_chunks<br/>conversation_id 强过滤"]
        FS["产物卷 index.html + source.html"]
        COS["COS 承载 Milvus 对象存储"]
    end
    RAGHTTP["rag-http / rag-worker"] --> RAGDB
    RAGHTTP --> T1
    RAGHTTP --> P1
    RAGHTTP --> MV
    RAGHTTP --> GMV
    GAMEHTTP["game-http / game-worker"] --> GAMEDB
    GAMEHTTP --> T2
    GAMEHTTP --> P2
    GAMEHTTP --> FS
    MV --> COS
```

| 资源 | rag-server | game-server |
|---|---|---|
| PG schema | `rag` | `game` |
| Pulsar topic / 订阅 | `rag-runs` / `rag-worker` | `game-runs` / `game-worker` |
| Redis 前缀 | `rag:` | `game:` |
| 向量 / 产物 | `knowledge_base_chunks`（COSINE，owner+kb_id 过滤，启动校验维度）+ `group_message_chunks`（群消息分块向量，`conversation_id` 强过滤） | 原始文档私有 COS（S3 兼容，HTTP 上传/worker 读取）；文本/分片正文 PG |
| 容器名接口 | `agent-rag-http` / `agent-rag-worker` | `agent-game-http` / `agent-game-worker` |

| 一致性策略 | 说明 |
|---|---|
| 事件幂等 | rag：`inbound_events` 唯一键 + `message_events.event_id` 唯一键 + `clientMsgId` 幂等；game：`run_events` 顺序号在 PG，Redis 只做广播 |
| 双写幂等 | 知识摄取先删旧向量（失败保留旧分片）再删旧分片后写入；PG 与 Milvus 重复执行收敛；记忆分块按 `chunk_id` 幂等 upsert，向量按 `id=chunk_id` 覆盖写 |
| 派生视图一致性 | 每个派生视图独立 `processing_watermarks.contiguous_seq` 连续水位 + `coverage_intervals` 区间台账 + `ingest_dead_letters` 死信；消息修订/删除走失效标记 + 水位回退重算 |
| 代码即状态 | 多轮修改以 `source.html` 与会话清单为输入，失败不推进当前 run |
| 隔离纪律 | 服务间不跨 schema 读表，协作只走 API 与事件 |

## 9. 部署与可观测

```mermaid
flowchart TD
    subgraph DEV["本地形态"]
        D0["宿主机热重载<br/>rag / game 的 http + worker 四角色"]
        D1["容器中间件<br/>PG · Redis · Pulsar · etcd<br/>Milvus · LocalStack S3"]
        D0 --> D1
    end
    subgraph PROD["生产形态"]
        N0["nginx :80/:443<br/>唯一 ingress"]
        N1["全栈 compose<br/>同镜像不同 command:http / worker"]
        N2["oc-shared 跨仓网络<br/>与宿主 biz 互通"]
        N3["COS · Milvus 对象存储"]
        N0 -->|"/agent/ /game/ 剥前缀 · 关缓冲"| N1
        N1 --> N2
        N1 --> N3
    end
    subgraph OBS["指标链路"]
        P["Prometheus 经共享网络直连容器 /metrics"]
        G["Grafana 单面板覆盖两仓"]
        P --> G
        BLOCK["公网 metrics 路径返回 404"]
    end
    N1 -.-> P
    N1 -.-> BLOCK
```

| 端口 | 归属 |
|---|---|
| 3101 / 3102 | rag-http / game-http |
| 11434 | 本地 OpenAI 兼容模型端点 |
| 5433 / 6380 / 6650 / 8081 / 19530 / 9091 / 4566 / 2379 | 本地中间件：PG / Redis / Pulsar broker 与 admin / Milvus 与健康 / LocalStack / etcd |
| 3007 | 宿主 biz：JWKS 与计费端点 |
| 80 / 443 | 宿主 nginx 公网入口 |

| 运行形态 | 实现方案 |
|---|---|
| 单镜像双角色 | 镜像默认执行迁移 + HTTP 角色；worker 由编排覆盖启动命令 |
| 依赖安装 | 锁定依赖清单以 pip 安装，构建期走镜像源 |
| 配置 | 按服务环境锚点注入模型、端点、密钥；生产拒绝弱密钥 |
| 校验级别 | 生产以 L1 静态门禁为准，L2/L3 由浏览器沙盒按需承担 |
| 健康检查 | `/api/health` 并行探测依赖（rag：PG / Milvus；game：PG / Redis / Milvus）；`/metrics` 只经内网抓取 |

## 10. 可靠性与降级

```mermaid
flowchart TD
    A1["Pulsar 至少一次投递"] --> A2["业务幂等:inbound_events 唯一键 / 摄取清场 / 文档状态机"]
    B1["LLM 输出结构不合规"] --> B2["围栏解析重试(≤3) → CodeRepairer 定向修复"]
    B2 --> B3{"修复后通过 L0/L1?"}
    B3 -->|"否"| B4["baseline 兜底,保证总有可玩产物"]
    B3 -->|"是"| B5["按级别进入 L2/L3 或落盘"]
    C1["SSE 断线"] --> C2["Last-Event-ID + get_events_since 补发"]
    D1["每日额度超限"] --> D2["402 QuotaExceeded,不进入生成"]
    E1["分享链接被滥用"] --> E2["Redis IP 限流 + 令牌撤销"]
    F1["依赖不健康"] --> F2["/api/health 并行探活暴露状态"]
    G1["HTTP 副本重启"] --> G2["Redis 背板让任意副本继续推流"]
    H1["message-event 落库成功但发 Pulsar 失败"] --> H2["补齐: reconcile_once 扫 pending message_events 兜底"]
    I1["记忆流水线视图任务失败"] --> I2["set_watermark(degraded, seq_from-1) + coverage_intervals(failed) + ingest_dead_letters + 下轮 tick 重试"]
    J1["biz outbox 单条失败/无 SKIP LOCKED"] --> J2["保留 published_at IS NULL 下轮重投；消费端按 event_id 幂等"]
    K1["回复路径 LLM 失败/上下文超限"] --> K2["context-length 收缩预算重试一次 → 固定提示；摘要/记忆整理作业失败保留旧水位"]
```

| 风险 | 机制 | 效果 |
|---|---|---|
| 队列重复投递 | 业务幂等 + run 状态机 | 不产生重复分片或重复产物 |
| 模型输出不稳定 | 结构约束、解析重试、错误报告驱动的修复循环 | 生成结果可收敛 |
| 修复失败 | 必过的极简游戏兜底 | 用户始终拿到可玩产物 |
| 进度丢失 | PG 事件溯源 + Redis 扇出 + 偏移补发 | 断线后可完整回放 |
| 成本失控 | 调用前后计费钩子 + 每日额度 | 超限在生成前被拒绝 |
| 公开产物滥用 | 令牌、限流、撤销、安全响应头 | 分享能力可控 |
| 服务不可见 | 健康检查 + 统一指标 | 依赖状态可观测，面板可定位 |
| 记忆事件/流水线失败 | `message_events` 幂等 + `reconcile_once` 补扫 pending；视图失败写水位 `degraded` / 区间 `failed` / 死信，下轮重试；周期补扫 `_pipeline_tick_loop`（30s）与 `_summary_rescan_loop`（60s） | 派生视图最终收敛；LLM 非法输出不推进水位 |
| 记忆检索失败 | `GroupMemoryRetriever` 单通道异常记 `degraded_channels` 并返回空；`AgentResponder` 整体异常降级不注入 | 不阻塞应答；向量检索失败降级为词面 |
| biz outbox 侧限制 | 2s 轮询、无 SKIP LOCKED/租约、单条失败占队头、`httpSendMessageEvent` 无单次超时 | 消费端 `event_id` 幂等兜底；已知隐患见架构 06 §4.5 |
