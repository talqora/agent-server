# Agent Server · 技术与架构

AI 后端：RAG 知识库与互动 H5 小游戏生成。`uv workspace` 单仓多服务，每个服务由 HTTP 门面 + 队列 worker 双角色组成；共享库沉淀鉴权、运行引擎、队列、模型接入与可观测能力。前端、账号体系与用量裁决在 `talqora`，本仓负责 AI 能力、运行过程与产物。

## 1. 系统全景

```mermaid
flowchart TD
    subgraph OC["宿主应用"]
        W["Web · agentView / gameView"]
        IDP["biz<br/>OAuth IdP · JWKS · 用量裁决"]
        NG["nginx<br/>/agent/ · /game/ 同源反代"]
    end
    subgraph WS["AI 服务"]
        RH["rag-http :3101<br/>FastAPI · HTTP + SSE"]
        RW["rag-worker<br/>消费 rag-runs"]
        GH["game-http :3102<br/>FastAPI · HTTP + SSE"]
        GW["game-worker<br/>消费 game-runs"]
        CORE["agent-core<br/>auth · run-engine · queue · llm · vector · billing"]
    end
    subgraph DATA["数据与中间件"]
        PG[("PostgreSQL<br/>schema rag / game · 事件溯源")]
        RD[("Redis<br/>rag: / game: · 事件扇出 · 分享限流")]
        PU[("Pulsar<br/>rag-runs / game-runs · 至少一次")]
        MV[("Milvus<br/>rag_knowledge_chunks")]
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
    RH -->|"create_run + 入队"| PU
    PU -->|"rag-runs"| RW
    RW -->|"解析 / 切分 / embedding"| LLM
    RW --> MV
    RW --> PG
    GH -->|"create_run + 入队"| PU
    PU -->|"game-runs"| GW
    GW -->|"写代码 / 修复"| LLM
    GW -.->|"L2/L3 验收"| SB
    GW --> FS
    RH --> PG
    RH --> RD
    GH --> PG
    GH --> RD
    RD -.->|"run 事件扇出 + 断线补发"| RH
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
| HTTP 门面 | rag-http / game-http | 请求校验、202 + runId、SSE 进度、产物读写 | 无状态，可独立扩副本 |
| 计算 | rag-worker / game-worker | 摄取、工具循环、代码生成与沙盒验收 | Shared 竞争消费，可独立扩容 |
| 共享基座 | agent-core | 鉴权、事件引擎、队列、模型、向量、计费、指标 | 不放领域逻辑 |
| 数据 | PG / Redis / Pulsar / Milvus / 对象存储 | 持久化、广播、任务、检索、产物 | 按 schema、topic、前缀隔离 |
| 外部 | LLM / Playwright / biz | 生成与验收；身份与用量 | 统一 OpenAI 兼容协议 |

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
| Web / 流式 | FastAPI + Uvicorn + sse-starlette | 长耗时任务以 202 + SSE 事件流表达；pydantic 在边界做校验，内部保持简单数据结构 |
| 配置与校验 | pydantic v2 + pydantic-settings | 环境变量强类型、生产拒绝弱密钥，保证环境间配置一致 |
| 数据库 | SQLAlchemy 2 asyncio + asyncpg + Alembic | 异步连接池、schema 隔离、迁移可版本化；事件表是进度回放的真相源 |
| 任务队列 | Pulsar Shared 订阅 | 至少一次投递 + 竞争消费，HTTP 与 worker 各自独立扩缩容 |
| 事件扇出 | Redis pub/sub | 任意 HTTP 副本都能订阅同一个 run 的事件，配合 PG 事件表补发 |
| 向量检索 | Milvus + pymilvus | 向量与元数据分离；检索过滤固定在唯一出口，避免越权 |
| 模型接入 | OpenAI 兼容协议（AsyncOpenAI） | chat / stream / tools / embedding 统一接口，chat 与 embedding 端点可分离，模型可替换 |
| 鉴权 | PyJWT[crypto] + JWKS | 只验签不签发，身份由宿主 IdP 提供；联邦身份锚点 `(issuer, subject)` |
| 产物验收 | Playwright 无头浏览器 | 对 LLM 产物做真实运行时检查与试玩清单断言，而不只做静态字符串校验 |
| 契约 | Buf + betterproto2 + ts-proto | proto 是业务类型单一来源，Python 与 TS 生成物一致，JSON 线格式 camelCase |
| 观测 | prometheus-fastapi-instrumentator | 统一 `/metrics`，健康检查并行探测 PG / Redis / Milvus |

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
        CTX["context<br/>DB / Redis / EventBus / RunEngine / JWT / LLM"]
    end
    subgraph CORE_MOD["agent-core 模块"]
        A1["auth · federated"]
        A2["run_engine · queue · events"]
        A3["llm · vector · billing"]
        A4["settings · db · redis · metrics · logging"]
    end
    subgraph DOMAIN["领域模块"]
        R1["documents · conversations · unified<br/>agent · task_sessions · runs"]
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
| `rag-server` | rag-http / rag-worker | 文档、会话、统一入口、agent 工具链、任务会话、run | PG `rag` · topic `rag-runs` · Redis `rag:` · Milvus `rag_knowledge_chunks` |
| `game-server` | game-http / game-worker | 生成编排、代码生成与修复、验证沙盒、会话与作品、分享 | PG `game` · topic `game-runs` · Redis `game:` · 独立产物卷 |
| `agent-core` | 共享库 | 鉴权、事件引擎、队列、模型、向量、计费、指标、配置日志 | 不含任何服务领域逻辑 |
| `agent-contracts` | TS 类型包 | proto 生成的统一对话 / 任务会话 / 运行明细类型 | 供 Web 端消费 |

两个服务使用同一套装配：FastAPI lifespan 装生产者、CORS、错误处理、计费钩子与指标；`context` 统一构造依赖；worker 通过 `RunProcessor` 按队列 `kind` 分派。HTTP 角色不执行重活，worker 不对外提供 HTTP。

## 4. RAG 数据链路

```mermaid
flowchart TD
    UP["上传文档(PDF / DOCX)"] --> RUN["create_run(queued) + 入队 rag-runs"]
    RUN --> WK["rag-worker:解析 → 切分(800/100 overlap)"]
    WK --> EMB["批量 embedding(单批 ≤10 输入)"]
    EMB --> PG[("PG DocumentChunk")]
    EMB --> MV[("Milvus 向量")]
    QUERY["POST /api/chat(query, sessionId)"] --> ROUTE{"意图路由"}
    ROUTE -->|"知识问答"| RET["RagRetriever.retrieve"]
    RET --> FILTER["vector.search_by_user(user_id)"]
    FILTER --> MV
    FILTER --> RAW["回 PG 取原文"]
    RAW --> PROMPT["拼装 资料 + 会话上下文"]
    PROMPT --> CHAT["ChatService 流式生成"]
    CHAT --> SSE["SSE token / done + citations"]
    CHAT --> STORE["落提问与回答"]
    ROUTE -->|"复杂任务"| AGENT["工具循环<br/>retrieve_knowledge / list_documents<br/>summarize_document / organize"]
    AGENT --> SSE
```

| 环节 | 实现方案 | 约束 |
|---|---|---|
| 摄取 | 上传即建 run 并入队；worker 解析、切分、批量向量化后 PG 与 Milvus 双写 | 开写前清场实现幂等；PDF 文本框与空文本有专门处理 |
| 检索 | 唯一出口 `RagRetriever` → `search_by_user` → 回 PG 取原文 | 用户过滤写死在共享库，任何调用方都无法跨租户检索 |
| 对话 | ChatService 在 HTTP 进程内完成流式生成与引用回传 | 提问与回答都落库，可回放 |
| 复杂任务 | 工具注册表 + 工具循环，工具内部同样按用户过滤 | 输出统一走 run 事件与 SSE |
| 向量维度 | 随 embedding 模型（本地 768 / 云端 1024） | 更换模型需重建 collection |

## 5. 统一智能体入口与运行引擎

```mermaid
sequenceDiagram
    autonumber
    participant W as Web
    participant H as rag-http
    participant R as IntentRouter / RunEngine
    participant Q as Pulsar + worker
    participant DB as PostgreSQL
    participant BUS as Redis pub/sub

    W->>H: POST /api/chat(query, sessionId)
    H->>R: 分级漏斗:L1 规则 → L2 LLM 分类
    R->>DB: 落 route_decisions 供评测
    alt fast path(简单问答)
        R->>H: 复用 ChatService 流式直答
        H-->>W: SSE token / done + citations
    else agent path(复杂任务)
        R->>DB: create_run(queued)
        R->>Q: 入队 rag-runs
        Q->>DB: emit 先落 sequence_no
        Q->>BUS: 广播 run 事件
        BUS->>H: 任意 HTTP 副本收到事件
        H-->>W: SSE 进度 / 工具调用 / 终态
        W->>H: 断线重连携带 Last-Event-ID
        H->>DB: get_events_since 补发
        H-->>W: 补齐事件后继续实时流
    end
```

| 机制 | 实现方案 | 效果 |
|---|---|---|
| 意图路由 | 规则优先、LLM 分类兜底，输出意图/复杂度/路径/置信度 | 简单请求不进队列，复杂请求可回放，决策可评测 |
| 事件溯源 | `emit` 先写 PG `sequence_no` 再 Redis 广播 | 事件有序、可重放，HTTP 副本无需持有连接状态 |
| SSE 断线补发 | 订阅先行 + `get_events_since` + watermark 去重 + 终态收尾 | 重连不丢进度，不重复事件 |
| 至少一次投递 | Pulsar 重投由业务幂等吸收 | worker 重启、重复消费不产生重复产物 |
| 独立扩缩容 | HTTP 副本共享 Redis 背板，worker 竞争消费 | 两层可分别按负载扩容 |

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
        D --> E["RagRetriever / search_by_user"]
        D --> F["文档 / 会话 / run / 作品属主校验"]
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
| 鉴权 | 共享库统一 JWKS RS256 验签，本地 HS256 仅作开发兜底 | 服务不签发登录凭证，身份由宿主 IdP 提供 |
| 多租户 | 检索过滤固定在唯一出口；会话、run、作品均做属主校验 | 工具循环内部同样按用户过滤 |
| 用量 | 每次 LLM 调用前 check、调用后 report，内部令牌保护端点 | 额度以宿主按用户日聚合为准，超限返回 402 |
| 公开分享 | 令牌携带作品标识，试玩不需要登录态 | 限流、可撤销、响应头隔离，产物不外链 |

## 8. 数据平面与命名空间

```mermaid
flowchart TD
    subgraph PG["PostgreSQL"]
        RAGDB["schema rag<br/>documents · chunks · conversations<br/>messages · runs · run_events<br/>task_sessions · route_decisions"]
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
        MV["Milvus collection rag_knowledge_chunks<br/>COSINE · 维度随模型"]
        FS["产物卷 index.html + source.html"]
        COS["COS 承载 Milvus 对象存储"]
    end
    RAGHTTP["rag-http / rag-worker"] --> RAGDB
    RAGHTTP --> T1
    RAGHTTP --> P1
    RAGHTTP --> MV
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
| 向量 / 产物 | `rag_knowledge_chunks` | 产物卷（HTTP 读、worker 写） |
| 容器名接口 | `agent-rag-http` / `agent-rag-worker` | `agent-game-http` / `agent-game-worker` |

| 一致性策略 | 说明 |
|---|---|
| 事件表为真相源 | `run_events` 顺序号在 PG，Redis 只做广播，断线按偏移补发 |
| 双写幂等 | 摄取开写前清场，PG 与 Milvus 重复执行收敛到同一结果 |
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
| 健康检查 | `/api/health` 并行探测 PG / Redis / Milvus；`/metrics` 只经内网抓取 |

## 10. 可靠性与降级

```mermaid
flowchart TD
    A1["Pulsar 至少一次投递"] --> A2["业务幂等:摄取清场 / run 状态机"]
    B1["LLM 输出结构不合规"] --> B2["围栏解析重试(≤3) → CodeRepairer 定向修复"]
    B2 --> B3{"修复后通过 L0/L1?"}
    B3 -->|"否"| B4["baseline 兜底,保证总有可玩产物"]
    B3 -->|"是"| B5["按级别进入 L2/L3 或落盘"]
    C1["SSE 断线"] --> C2["Last-Event-ID + get_events_since 补发"]
    D1["每日额度超限"] --> D2["402 QuotaExceeded,不进入生成"]
    E1["分享链接被滥用"] --> E2["Redis IP 限流 + 令牌撤销"]
    F1["依赖不健康"] --> F2["/api/health 并行探活暴露状态"]
    G1["HTTP 副本重启"] --> G2["Redis 背板让任意副本继续推流"]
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
