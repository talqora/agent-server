# Agent Server

ChatGPT 式个人知识助手后端(单仓多服务):用户上传资料 → 自动解析/切分/向量化/组织 → 基于自己的资料多轮对话 + agent 任务。
前端在 **our-chat** 仓库的 `web/src/views/agentView/`,本仓库只含后端。

## 架构总览

```mermaid
flowchart TD
    subgraph oc["our-chat(宿主应用)"]
        W["web agentView"]
        IDP["biz OAuth IdP<br/>POST /oauth/agent-token"]
    end
    subgraph rs["rag-server(本仓库 apps/rag-server)"]
        H["rag-http :3101<br/>FastAPI + SSE"]
        WK["rag-worker<br/>Pulsar 消费者"]
    end
    subgraph st["存储与中间件(dev 端口偏移,避开 our-chat)"]
        PG[("PostgreSQL :5433<br/>schema rag,事件溯源")]
        RD[("Redis :6380<br/>rag: 前缀,SSE 扇出")]
        PU[("Pulsar :6650<br/>topic rag-runs,至少一次")]
        MV[("Milvus :19530<br/>collection rag_knowledge_chunks")]
        S3[("MinIO(etcd 协同)<br/>Milvus 对象存储")]
    end
    LLM["OpenAI 兼容 LLM<br/>(DashScope qwen / Ollama / stub)"]

    W -->|"① 登录会话换 agent 范围 RS256 token"| IDP
    W -->|"② Bearer token 调 API + SSE"| H
    H --> PG
    H --> RD
    H --> MV
    H -->|"embedding/chat"| LLM
    H -->|"生产任务"| PU
    PU --> WK
    WK --> PG
    WK --> MV
    WK -->|"embedding/chat"| LLM
    MV --> S3
```

| 节点 | 职责 | 关键事实 |
|---|---|---|
| `rag-http` | HTTP + SSE 门面 | 同代码库双角色之一(uvicorn);摄取/对话/agent 会话均以 SSE 推送进度 |
| `rag-worker` | Pulsar 消费者 | 重活(解析/切分/向量化)异步执行;至少一次投递 + 业务幂等(摄取开写前清场) |
| 事件溯源 | 进度与断线补发 | PG 记录 run 事件 → Redis pub/sub 扇出 → SSE;**断线重连按事件偏移补发** |
| 多租户 | 按用户隔离 | 一切检索/读写按 user 过滤,唯一出口 `RagRetriever`/`search_by_user` |

★ **关键理解点**:agent 身份是"借"的——rag-server 不自己登录,前端拿 our-chat 已登录会话经 biz `/oauth/agent-token` 铸一枚 **agent-server 范围的 RS256 token**(biz 私钥签、rag-server 用 JWKS 公钥验签,双模兼容),两端解耦且各自可独立扩缩容。

## 服务形态

- **`apps/rag-server/`** — RAG 知识库服务(Python):同代码库双角色 **rag-http**(uvicorn,HTTP + SSE)+ **rag-worker**(Pulsar 消费者);技术栈 FastAPI + SQLAlchemy(async)+ Alembic + Pulsar + Milvus + Redis + OpenAI 兼容 LLM;契约从 proto 生成(betterproto2,禁止手改)。
- **`packages/agent-core/`** — 多服务共享库:auth(JWKS 双模验签 + 联邦身份)/ run-engine(事件溯源 + SSE 补发)/ queue(Pulsar 封装)/ llm / vector / 配置与日志。新服务从这里继承,不复制。
- **`apps/_template/`** — 新服务脚手架(复制 + 改命名空间,见其 README)。

架构与决策文档在 **`docs/架构设计/`**:多服务评估 → 队列/实时评审 → 多服务架构与独立扩缩容 → 契约生成与 FastAPI 整合。

## 统一智能体入口(Phase 1)

`POST /api/chat`(`UnifiedChatReq{query, sessionId, topK?}`)把「知识对话」与「agent 任务」
收敛为一个入口:意图路由(分级漏斗 L1 规则 → L2 LLM 分类兜底)→ 简单任务走 fast path
(复用 `ChatService` 流式直答,无 Pulsar)/ 复杂任务走 agent path(`create_run` + 入队 +
SSE 桥接 run 事件流)。路由决策落库 `route_decisions` 供准确率评测;旧接口
`/api/conversations/*`、`/api/agent/tasks` 保持兼容。详见
`apps/rag-server/docs/技术方案/统一智能体Phase1-意图路由收敛.md`。

## 本地启动

```bash
make dev          # 一键:建 env + uv sync + 起中间件 + 迁移 + 并发跑 rag-http(:3101)/rag-worker
make llm-stub     # (另开终端)本机无 Ollama / 真实 API key 时,起协议级 LLM stub(端口同 Ollama)
make e2e          # 全链路端到端(注册 → 上传 → 摄取 SSE → 对话 SSE → agent 工具链)
```

其它:`make middleware`(只起中间件) · `make down`(停) · `make migrate` · `make test` · `make lint` · `make scaling`(独立扩缩容验证,需两个 rag-http 副本)。

编排在 `docker/`:
- `docker-compose.dev.yml` — 本地开发,只起中间件(postgres/redis/pulsar/etcd/minio/milvus),业务跑宿主机;
- `docker-compose.prod.yml` — 全栈(rag-http/rag-worker + 自建 Pulsar;Milvus 对象存储用腾讯 COS)。

## 启动排障

| 症状 | 根因 | 处理 |
|---|---|---|
| `docker compose` 报 `unknown command` | compose v2 插件丢失 | 用 `docker-compose`(v1 二进制)替代,或 `brew install docker-compose` |
| rag-http `Application startup failed` + Pulsar `Error while recovering ledger error code: -10`,容器反复重启 | pulsar 数据卷 ledger 损坏 | 重置卷:`docker-compose stop pulsar && docker-compose rm -f pulsar && docker volume rm agent-server-pulsar-data && docker-compose up -d pulsar`(dev 数据可弃) |
| pulsar 长时间 `health: starting` | standalone 冷启动慢/上面卷损坏 | 健康后(`docker inspect agent-pulsar --format '{{.State.Health.Status}}'`)再起业务 |

## 关键约定(详见 docs/架构设计/)

- **契约**:proto(`proto/ourchat/agent/v1/`)是业务类型的单一来源;TS/Python 各自生成;JSON 线格式 camelCase。
- **命名空间**:PG schema `rag` · Pulsar topic `rag-runs` · Redis 前缀 `rag:` · Milvus collection `rag_knowledge_chunks`。
- **多租户**:一切检索/读写按 user 过滤(检索过滤写死在唯一出口 `RagRetriever`/`search_by_user`)。
- **可靠投递**:Pulsar 至少一次 + 业务幂等(摄取开写前清场);进度 = PG 事件溯源 + Redis pub/sub 扇出 + SSE 断线补发。
- **鉴权**:rag-server 只验签不登录;JWKS 从 biz 拉取,双模(内存缓存 + 强制刷新)验 RS256;`VITE_AGENT_API_BASE` 未配时前端默认 `http://localhost:3101/api`。
