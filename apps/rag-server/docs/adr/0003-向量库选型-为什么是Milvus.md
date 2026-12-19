---
title: "ADR 0003：向量库选型——为什么是 Milvus"
doc_type: adr
status: accepted
owner: agent-server
created: 2026-12-15
updated: 2026-12-16
tags: [adr, milvus, vector]
---

# ADR 0003：向量库选型——为什么是 Milvus

> 背景：知识库 / RAG 的向量存储决策。结论先行：**本项目选择 Milvus 作为向量数据库**——集合 `knowledge_base_chunks`，standalone `2.5.4`，`pymilvus 3.0.1`，`AUTOINDEX` + `COSINE` + `Strong` 一致性，多租户隔离通过标量过滤 `agent_id` 下沉到唯一检索出口。
>
> 先纠正一个常见说法：**etcd 不是向量库**。etcd 是 Milvus 内部依赖的元数据存储，不存向量、不做相似度检索；详见 [04 · 元数据存储选型：为什么 Milvus 使用 etcd](0004-元数据存储选型-为什么Milvus使用etcd.md)。向量模型（embedding）的选型见 [05 · 向量模型选型：Embedding 模型对比与选择](0005-向量模型选型-Embedding模型对比与选择.md)。
>
> 面向零背景读者：术语表先行，所有结论落到 agent-server 的真实代码、配置与部署事实。

---

## 1. 术语表

| 名词 | 大白话解释 |
|---|---|
| **向量 / embedding** | 把一段文本交给模型，输出一串固定长度的浮点数（如 1024 个）。语义越相近，向量在空间中越靠近。 |
| **向量维度（dim）** | 这串浮点数的个数。模型输出多少维，Milvus 集合的向量字段就必须建多少维。 |
| **余弦相似度（COSINE）** | 用两个向量的夹角衡量语义相似度，不看向量长度。本项目 Milvus 的检索度量是 `COSINE`。 |
| **ANN / 近似最近邻** | 不做全量逐个比对，而是用索引快速找出最相近的前 K 个；代价是有极小概率漏掉真正最近的点，用「召回率」衡量。 |
| **HNSW / IVF / DiskANN** | 常见的 ANN 索引结构：HNSW 是图索引，查询快、占内存；IVF 先分桶再查；DiskANN 面向磁盘。 |
| **AUTOINDEX** | Milvus 提供的自动索引配置入口：不手写索引参数，由 Milvus 按默认策略选择/配置索引。本项目当前使用它。 |
| **Collection** | Milvus 里类似「一张表」的概念，包含固定 schema：主键、向量字段、标量字段和向量索引。本项目是 `knowledge_base_chunks`。 |
| **标量字段 / 标量过滤** | 普通类型字段（如 `agent_id INT64`）及其查询过滤条件（`agent_id == 7`）。让过滤发生在向量检索内部，而不是查完再过滤。 |
| **一致性级别（Consistency Level）** | 写入后多久可被检索到。`Strong` 表示写入返回后立刻可查；`Bounded/Eventually` 更快但可能短暂读不到新数据。 |
| **standalone** | Milvus 的单机模式：把查询、写入、索引等角色合并进一个 `milvus` 进程，但元数据（etcd）和对象存储（S3/MinIO/COS）仍外置。 |
| **RAG** | 检索增强生成：先从知识库检索相关资料，再把资料和问题交给 LLM 生成回答。Milvus 承担其中的向量召回层。 |
| **双写 / 回表** | 正文写 PostgreSQL（权威），向量写 Milvus；检索命中只返回 `chunk_id`，再回 PostgreSQL 查原文。 |

> **本文只回答一个问题**：为什么这个项目用 Milvus 存知识向量，而不是 pgvector、Qdrant、Weaviate、Elasticsearch 或 Pinecone。Milvus 内部用到的 etcd/对象存储不在这里展开，见关联文档。

---

## 2. 大白话：向量库在项目里到底干什么

假设用户给某个 Agent 录入一条知识：

> “内部报销流程：单笔超过 5000 元需要部门总监审批，超过 20000 元需要财务总监审批。”

系统做两件事：

1. **正文写 PostgreSQL**：`rag.knowledge_base_chunks` 插入一行，得到 `chunk_id=42`，保存 `agent_id=7`、`chunk_index=0`、`content="内部报销流程：..."`。
2. **向量写 Milvus**：集合 `knowledge_base_chunks` 写入一个点：
   `id="8bb127ab-..."`、`vector=[0.013, -0.221, ...]`、`agent_id=7`、`chunk_id=42`、`chunk_index=0`。

之后群里有人 `@Agent` 问“5000 块以上谁审批？”：

```text
问题文本
  → embedding 模型 → 查询向量
  → Milvus.search(collection, vector, limit=6, filter="agent_id == 7")
  → 返回命中的 chunk_id + cosine 分数
  → 回 PostgreSQL 按 chunk_id 取原文
  → 拼入 prompt 交给 LLM 回答
```

**关键理解点**：Milvus 不存 Agent 配置、不存知识正文、不存聊天记录、不做权限系统；它只负责「给一个查询向量，按过滤条件快速返回某 Agent 名下最相近的若干 `chunk_id` + 相似度分数」。

---

## 3. 项目里的 Milvus：真实配置与数据流

### 3.1 代码与配置清单

| 项 | 当前值 / 行为 | 位置 |
|---|---|---|
| 服务端版本 | `milvusdb/milvus:v2.5.4`，`milvus run standalone` | `docker/docker-compose.dev.yml:94-121`；`docker/docker-compose.prod.yml:168-194` |
| Python 客户端 | `pymilvus==3.0.1`（同步客户端，调用统一用 `asyncio.to_thread` 包装） | `requirements.lock.txt:1090`；`knowledge_store.py:1-12` |
| 集合名 | `knowledge_base_chunks`（不复用旧单助手集合） | `apps/rag-server/src/rag_server/settings.py:44-48`；`.env.example:24-27` |
| Schema | `id VARCHAR(64) PK`；`vector FLOAT_VECTOR`；`agent_id INT64`；`chunk_id INT64`；`chunk_index INT64` | `modules/agents/knowledge_store.py:75-82` |
| 索引 / 度量 | 向量索引 `AUTOINDEX`，`metric_type="COSINE"` | `knowledge_store.py:61-65,83-86` |
| 一致性 / 加载 | 创建集合时 `consistency_level="Strong"`；启动无论新建与否都 `load_collection` | `knowledge_store.py:88-100` |
| 维度校验 | 启动 `ensure_collection`：不存在则建；存在则读 `vector` 字段 dim，与 `milvus_vector_size` 不一致直接抛 `RuntimeError` 阻止启动 | `knowledge_store.py:102-128` |
| 唯一检索出口 | `search_authorized(agent_id, vector, top_k)` 内写死 `filter=f"agent_id == {safe_agent_id}"`，参数先校验正整数；只回传 `agent_id/chunk_id/chunk_index` | `knowledge_store.py:157-190` |
| 删除原语 | `delete_by_ids`（主键批量删）、`delete_by_agent`（按 `agent_id` 过滤删） | `knowledge_store.py:192-204` |
| 健康检查 | `ping()` 调 `list_collections`；`build_core` 启动时先 `ensure_collection`，Milvus 不可达直接启动失败，无降级模式 | `knowledge_store.py:206-208`；`context.py:59-66` |

### 3.2 拓扑

```mermaid
flowchart LR
    APP["rag-http / rag-worker"] -->|"pymilvus gRPC :19530"| MV["Milvus standalone 2.5.4"]
    APP -->|"写 chunk 正文 / 按 chunk_id 回表"| PG[("PostgreSQL rag schema")]
    APP -->|"embedding 请求"| EMB["Embedding 端点（见文档 05）"]
    MV -->|"集合/段/索引/节点元数据"| ETCD["etcd v3.5.18（见文档 04）"]
    MV -->|"段/索引/日志对象"| OBJ["对象存储：dev LocalStack S3 / prod 腾讯 COS"]
```

- 本地 dev 的 Milvus 依赖 `etcd` 和一个代号为 `minio` 的服务（实际镜像是 `localstack/localstack:3`，容器内端口 4566，仅 Milvus 使用）；生产没有 MinIO 容器，对象存储直接指向腾讯 COS。两者的分工见文档 04。
- Milvus standalone 自带内置 WAL（RocksMQ），不需要额外部署 Pulsar / Kafka；项目里的 Pulsar 是业务任务队列（见 [02 · 消息队列选型](0002-消息队列选型-Kafka还是Pulsar-裸MQ上自建任务队列.md)），与 Milvus 无关。

### 3.3 一次知识写入（带真实值的流程）

以文档摄取的第 3 个 chunk 为例：

1. `rag-worker` 消费 Pulsar 的 `kb_knowledge_ingest` 消息，解析并切分文档（默认 `chunk_size=800`、`chunk_overlap=100`）。
2. 按 `embed_batch` 分批调 embedding（应用默认 10 条；`LlmClient` 内部 `embed_batch_limit=10` 会再次兜底分批，避免 DashScope 单次 input >10 返回 400），得到每段文本的向量。
3. 逐条在 PG 插入 `rag.knowledge_base_chunks`，拿到 `chunk_id`，生成 `point_id = uuid4()` 作为 Milvus 主键及 PG 的 `vector_id`；组装 `KnowledgePoint(id=point_id, vector=[...], agent_id=7, chunk_id=..., chunk_index=3)`。
4. 批量 `upsert_chunks(points)` 写入 Milvus；集合是 `Strong` 一致，返回后立刻可检索。
5. 编辑、重试或删除时走 `_clear_source`：先列出该来源旧分片的 `vector_id` → 删 Milvus 旧向量 → 成功后再删 PG 旧分片；删向量失败会中止并保留旧 PG 分片，避免悬空引用。

对应代码：`apps/rag-server/src/rag_server/modules/agents/ingestion.py:207-255`。

### 3.4 当前实现的边界

- **单一集合 + 标量过滤**：所有 Agent 共用一个集合，隔离靠 `agent_id` 过滤写死在唯一出口；优点是不可能从别的调用点漏加过滤，代价是向量索引全局共享，大集合下过滤选择性会影响查询效率。
- **Strong 一致性**：满足「刚保存知识马上 @Agent 能查到」的产品语义，代价是相比 `Bounded/Eventually` 有更高一致性开销。
- **检索仍是纯 dense top_k**：`rag_top_k=6`，没有 BM25/稀疏混合、没有 rerank、没有相似度阈值、没有查询改写；这些属于检索策略层的后续优化，不构成换向量库的理由。
- **pymilvus 同步客户端**：统一 `asyncio.to_thread` 避免阻塞事件循环；高并发下线程池可能排队，是吞吐瓶颈之一。
- **模型版本未记录在 schema**：只有 `id/vector/agent_id/chunk_id/chunk_index`，启动只校验维度、不校验 embedding 模型身份；同维不同模型混写不会被发现。模型迁移规范见文档 05。

---

## 4. 先立靶子：本项目的真实需求画像

不从「哪个向量库 benchmark 最高」出发，而从负载和产品约束倒推：

| # | 需求 | 具体表现 | 为什么重要 |
|---|---|---|---|
| 1 | 元数据隔离下沉到检索引擎 | 每个 Agent 只能检索自己的知识；`search_authorized` 传 `filter="agent_id == N"` | 先查全库再应用层过滤既有越权风险又浪费带宽；过滤必须进 Milvus |
| 2 | 写入后立即可读 | 用户刚保存/修改知识，群里马上 @Agent 提问 | 决定 `Strong` 一致性；否则出现「刚保存就查不到」的体验 bug |
| 3 | 支持幂等重写与可靠删除 | 知识编辑、文档重试、删除 Agent 都要清向量；Pulsar 至少一次投递要求重跑幂等 | PG 权威 + 向量派生，需要「先清旧、再写新」可恢复 |
| 4 | 单机资源可控 | 生产单机 7.4 GiB，已承载 PG / Redis / Pulsar / etcd / Milvus / rag-http / worker | 不能选默认吃 8G+ 内存的引擎；内存是硬约束 |
| 5 | 模型可替换 | embedding 模型名/维度可配；本地 Ollama 与云端 DashScope 可切换 | 防厂商锁定，允许换模型重建集合 |
| 6 | 有增长空间 | 当前单用户最多 10 个 Agent，知识文本 ≤8000 字、文档 ≤10MB；未来用户/知识量会增长 | 不想在几十万/百万向量时被迫整体迁移 |
| 7 | 运维接得住 | 单机 Docker compose，生产用腾讯 COS；有健康检查、日志与备份路径 | 小团队无专职向量库 DBA |

**规模要诚实**：按 800 字切 800/overlap 100，一个 Agent 几十到几百个 chunk；1000 个活跃 Agent × 200 chunk ≈ 20 万向量。这个量级对 Milvus 不算大，**pgvector / Qdrant 同样能胜任**。所以选择 Milvus 不是「当前非它不可」的性能结论，而是**已有架构路径依赖 + 安全隔离语义已围绕它写死 + 为未来增长留空间 + 与 COS 部署整合**的综合结果。

**明确不需要的**：

- 不需要亿级/十亿级向量、多机房容灾、跨区域复制；
- 不需要百万 QPS、GPU 检索集群；
- 不需要图检索、地理检索、复杂事务；
- 不需要为了向量再引入一套重运维的分布式集群（当前 standalone 足够）。

---

## 5. Milvus 详细分析

### 5.1 Milvus 是什么、内部组成

Milvus 是 Apache 2.0 开源的专用向量数据库，核心能力是：**存向量 + 标量字段，建 ANN 索引，按过滤条件做相似度 top_k 检索**。2.x 架构在分布式模式下把控制面、Proxy、Query Node、Data Node、Index Node 分开；本项目使用的 `standalone` 把这些角色合并进一个 `milvus` 进程，但**元数据仍放 etcd，段/索引/日志等对象仍放对象存储**：

| 角色 | 负责什么 | 本项目 standalone 下的形态 |
|---|---|---|
| Proxy | 接收客户端 gRPC/HTTP 请求、转发、聚合结果 | 合并进 `milvus` 进程，暴露 `19530` |
| Coordinator（root/query/data/index） | 元数据管理、任务调度与协调 | 合并进 `milvus` 进程 |
| Query Node | 加载 segment、执行向量检索与标量过滤 | 合并进 `milvus` 进程，内存驻留已加载集合 |
| Data Node | 接收写入、刷盘为 segment | 合并进 `milvus` 进程 |
| Meta Store | 集合 schema、段/索引/节点状态等元数据 | 外部 `etcd` 容器（`2379`） |
| Object Storage | segment、索引文件、日志对象 | dev：LocalStack S3（代号 `minio`）；prod：腾讯 COS |
| WAL / MQ | 写入日志与流式消息 | standalone 内置 RocksMQ；分布式可换 Pulsar/Kafka |

> Milvus 内部线程/任务调度比上表更复杂（例如各个 node 的实现细节、segment 生命周期等），这里不展开；排障以官方架构文档和实际日志为准。

### 5.2 为什么选 Milvus（按本项目权重）

1. **过滤 + 向量检索在同一引擎内完成，隔离模式已经在代码里固化**
   `agent_id` 是普通标量字段，`search_authorized` 构造 `search()` 时直接把 `filter=f"agent_id == {safe_agent_id}"` 传入。Agent 知识越权属于安全边界，Milvus 的标量过滤让这条纪律落在存储层，而不是依赖每个调用方自觉。

2. **写入/删除/一致性原语匹配「PG 权威 + 向量派生」的双写模型**
   Milvus 支持按主键 `upsert`、按主键批量 `delete`、按标量 `delete`；配合 `Strong` 一致性和启动 `load_collection`，能实现写入立刻可查、重试前清旧向量、启动不可用即失败。这些行为已经在 `knowledge_store.py` 和 E2E 脚本里验证过。

3. **有清晰的索引与扩展升级路径**
   当前数据量小用 `AUTOINDEX`，不纠结 HNSW `M`/`efConstruction` 参数；未来量涨到百万/千万级或内存吃紧时，可切 HNSW/IVF/DiskANN、开启量化或升级分布式集群；Milvus 2.5 还支持稀疏向量、多向量/混合检索和基于 BM25 的原生全文检索（[Milvus 2.5 官方发布说明](https://zilliz.com.cn/blog/launch-Milvus-2.5)），可作为后续 `dense + BM25 + rerank` 的演进底座。**注意**：这些能力本项目尚未接入，属于升级选项而非现状。

4. **开源可自建，部署与现有腾讯云体系兼容**
   Apache 2.0 许可，支持 Docker standalone；生产 Milvus 的对象存储可以直接指向腾讯 COS（S3 兼容），与项目已有 COS 体系一致；`pymilvus` + Python 生态契合当前 FastAPI/SQLAlchemy 栈。相比闭源 SaaS，数据流向与私有化可控。

5. **路径依赖与总迁移成本**
   `agent-core` 的 `MilvusVectorStore`、`rag-server` 的 `KnowledgeChunkStore`、鉴权/安全测试、E2E 与文档都围绕 Milvus 语义构建（`search_by_user`/`search_authorized`、`ensure_collection` 维度校验、双写清场）。除非出现明确触发条件（§8），继续使用 Milvus 是总成本更低的决策。

### 5.3 选 Milvus 的代价与风险

| 代价 / 风险 | 具体表现 | 缓解方式 |
|---|---|---|
| 组件多、内存占用高 | 本地多起 `etcd + 对象存储 + milvus`；生产也需 `etcd + milvus`；文档估算整套 agent 栈约 1.4~2.6 G（含 PG/Redis/Pulsar 等，见技术选型 02 §6.1） | 容器设内存上限；本地可评估 Milvus Lite / stub 降低负担；持续观测 `docker stats` |
| standalone 单点 | 单个 Milvus / etcd 容器故障导致向量检索不可用，当前无高可用副本 | 接受当前规模单点；备份 etcd 卷并理解 COS 对象依赖；增长后升分布式集群 |
| `AUTOINDEX` 不透明 | 无法手调索引参数，性能上限取决于数据分布；数据量变化后可能需重选索引 | 用评测/压测观测延迟与召回，超阈值切显式 HNSW/IVF 调参 |
| 同步客户端包线程池 | `pymilvus` 同步 SDK，每次调用 `asyncio.to_thread`；高并发可能排队 | 控制 worker 并发、加超时与指标；必要时用隔离线程池 |
| Strong 一致性成本 | 写入/检索一致性开销高于 Eventually | 写入频率低且产品要求「刚写可查」，暂时保留；批量导入可评估降级 |
| 检索能力未用满 | 无稀疏/BM25、无 rerank、无 score 阈值，top_k 全量注入 | 属于检索策略层优化，按文档 05 的路线逐步加，不构成换库理由 |
| schema 无模型版本 | 同维换 embedding 模型不会被启动校验拦住 | 用带模型/维度的新集合名 + 全量重嵌入迁移，见文档 05 |

### 5.4 什么时候不该选 Milvus（反向边界）

- **向量量级 < 100 万、团队已在用 PostgreSQL、核心诉求是少一个中间件**：pgvector 是更强竞争者，可直接复用 PG 的事务、备份、权限与 Join；
- **只需要本地原型/嵌入式/离线演示**：Chroma、LanceDB、Milvus Lite 更轻；
- **强依赖开箱即用的 BM25 + 向量混合检索与成熟全文生态**：Weaviate、Elasticsearch/OpenSearch 更顺手；
- **完全没有运维投入、接受 SaaS 与海外数据驻留**：Pinecone / Zilliz Cloud 更省心。

---

## 6. 业界向量库主流选型对比

> 选型应看结构特性与运维代价，而不是只看公开 QPS 数字。VectorDBBench、ANN-Benchmarks 等基准受数据集、维度、索引参数、硬件、是否同时写入影响很大，且不少由厂商主导，**只适合做初筛，不能替代自己的 POC**。以下信息来自各项目官方文档与公开资料（待按实际版本复核）。

| 方案 | 类型 / 许可 | 核心优势 | 主要代价 | 对本项目的适配评价 |
|---|---|---|---|---|
| **Milvus** | 专用向量库；Apache 2.0；standalone / 分布式 | 多种 ANN 索引（HNSW/IVF/DiskANN/AUTOINDEX）、标量过滤与分区、多向量/混合检索、2.5 起原生 BM25 全文检索、开源自建、横向扩展路径清晰 | 依赖 etcd + 对象存储；standalone 也是三个容器；内存与运维面比 pgvector/Qdrant 大；小规模优势不明显 | **当前选择**：隔离语义、已有实现与扩展路径优先；代价是资源与运维 |
| **Qdrant** | 专用向量库；Apache 2.0；Rust；单二进制 / 云 | 元数据过滤与 payload 索引强、量化/磁盘索引、部署轻、单机性能好 | 生态/中文资料少于 Milvus；分布式需学习；需替换现有 Milvus 适配层 | 未来重选向量库时，**中规模 + 强过滤场景的第一挑战者** |
| **pgvector** | PostgreSQL 扩展；PostgreSQL License | 与业务库同事务/SQL/备份/权限；零新增中间件；HNSW/IVFFlat，版本相关支持半精度/二值量化 | 向量索引与关系查询共享 PG 内存/连接；超大向量量级扩展与调优弱于专用库；需迁移现有边界 | 当前量级下**实际可行**；若决定精简组件可做 POC，但迁移收益暂不抵改造成本 |
| **Weaviate** | 专用向量库；BSD-3；自建 / 云 | 开箱即用的 BM25 + 向量混合检索、模块生态、GraphQL | 组件偏重、概念多；引入新存储与运维 | 若未来主要痛点是「开箱混合检索」可重点评估 |
| **Elasticsearch / OpenSearch** | 搜索引擎；Elastic License 2.0 / Apache 2.0（OpenSearch） | 全文检索生态最成熟、BM25 + kNN 混合能力强、运维资料多 | 集群资源占用高；向量能力调优需经验；当前规模过重 | 有全文/日志检索诉求时更合适；当前不引入 |
| **Pinecone** | 闭源托管 SaaS | Serverless 零运维、弹性、上手快 | 数据出境/合规、按量成本、厂商锁定、不能私有化 | 不适合当前「腾讯云 + 自建」部署现实 |
| **Chroma** | 开源嵌入式/轻量服务；Apache 2.0 | 极轻、原型/单机开发友好 | 生产高可用、大规模与复杂运维有限 | 适合本地 Demo/测试替身，不适合当前生产形态 |
| **LanceDB** | 嵌入式列式向量库；Apache 2.0 | 本地/边缘、多模态数据、无需独立服务 | 生态与生产运维经验较少；与当前服务端架构不匹配 | 暂不适用 |
| **Redis Vector（RediSearch）** | 内存数据结构扩展 | 低延迟，可复用已有 Redis，适合缓存/小规模在线检索 | 内存成本高、持久化与运维需谨慎；不是为大规模知识库设计 | 不替换 Milvus |

### 6.1 为什么不选 pgvector（最强竞争者的诚实回答）

如果今天是全新项目、向量量级在 10 万~100 万、团队只有 PostgreSQL、追求最少组件，**pgvector 很可能是更理性的选择**：PG 的 `vector` 列 + HNSW 索引即可完成检索，Agent 知识与业务元数据同库同事务，备份/监控/权限全部复用 PG。

本项目没有选它，按权重是：

1. **已有 Milvus 契约与安全纪律**：`search_authorized` 把租户过滤写死在唯一出口、`ensure_collection` 启动维度校验、知识摄取幂等清理已有测试和 E2E 覆盖；迁到 pgvector 要重写这一层并重新证明不越权。
2. **增长路径**：Milvus standalone → 分布式、显式索引调优、混合/稀疏检索的升级路径更宽；未来到多模态/大规模知识库不必再次迁移。
3. **PG 职责已经较重**：PG 同时承担业务权威表、事件、计费元数据等；把高维向量与 ANN 索引放进同一实例会与业务查询争内存/CPU，独立 Milvus 把向量负载隔离。
4. **COS 对象存储已打通**：Milvus 用 COS 存段/索引对象的生产部署已跑通，无需新增系统设计。

**重评触发条件**：单机内存持续紧张、想砍掉 etcd/Milvus 两个容器、向量长期低于百万且业务需要强事务一致性——再做一次 pgvector POC，用真实数据比较延迟、内存与迁移成本后决定。

### 6.2 为什么不是 Qdrant / Weaviate / Elasticsearch

- **Qdrant**：技术上合适，但当前没有迫切换库的故障或瓶颈；换它等于重写尚未出问题的 Milvus 适配层，收益是「少一点运维」而非「修复问题」，现阶段不划算。
- **Weaviate / Elasticsearch**：强在「BM25 + 向量混合检索」和全文生态。当前项目尚未做混合检索；若未来把检索质量作为核心功能且需要大量全文/过滤能力，优先评估这类方案，或在 Milvus 2.5 上 POC 稀疏/全文能力（以官方文档与实测为准），而不是现在整体更换。

---

## 7. 常见踩坑

| 踩坑 | 触发条件 | 后果 | 修复 / 预防 |
|---|---|---|---|
| 同维换 embedding 模型导致检索乱 | 例如 v3 → v4 都是 1024 维，只改模型名或两个进程配置不一致 | 启动校验通过；新旧向量空间混写，相似度失真，召回随机变差且无报错 | 新集合名带模型/维度版本，全量重嵌入后切换；HTTP/worker 同步重启（见文档 05） |
| 只改 `LLM_EMBED_MODEL` 不改维度 | 本地 768（nomic）切到云端 1024（DashScope 等） | 读取已有 768 维集合时启动报维度不一致；或集合不存在时建错 | 同步改 `MILVUS_VECTOR_SIZE=1024`，新建集合/重建，参考文档 05 |
| Milvus 不可达导致服务起不来 | Milvus 容器未健康就启动 `rag-http` / `rag-worker` | `build_core` 调 `ensure_collection` 失败，进程启动失败 | compose 中 `depends_on: milvus: condition: service_healthy`；本地等待 `/healthz` 通过 |
| 调大 `EMBED_BATCH` 仍报 400 | 以为把 env 改成 16/32 就会一次发更多给 DashScope | 单次 input >10 返回 400 | `LlmClient` 已按 `embed_batch_limit=10` 兜底分批；不是 Milvus 问题，保持限制即可 |
| 误删对象存储/etcd | 见文档 04 | Milvus 集合元数据或对象丢失，无法正常加载 | etcd 与对象存储成组备份；不要随意清理卷 |

---

## 8. 结论与演进触发条件

### 8.1 结论

**继续使用 Milvus standalone 2.5.4 + `knowledge_base_chunks` 集合。** 决定性理由是：多租户标量过滤已经下沉为唯一出口的硬纪律、`Strong` 一致性符合刚写即查、删除/upsert 原语与幂等清场已经落到代码与测试、开源可自建且能对接腾讯 COS、未来量级增长有明确的索引与分布式升级路径。它在当前规模不是唯一可行解，但**综合迁移成本与演进空间是最合理的选择**。

### 8.2 何时重评

| 触发条件 | 建议动作 |
|---|---|
| 向量量级 > 千万 / 需要高可用多副本 / 写入 QPS 明显上升 | 评估 Milvus 分布式集群（3 节点 etcd、外部 Pulsar/Kafka WAL、对象存储 COS、独立 Query/Data Node 与监控） |
| 单机内存长期吃紧，想砍中间件；向量长期 < 100 万且强依赖 PG 事务 | 用真实数据做 pgvector POC，对比延迟、内存、迁移成本后再决定 |
| 需要开箱即用的强全文/混合检索生态 | 评估 Milvus 2.5 稀疏/BM25 能力，或 Weaviate/OpenSearch POC |
| 检索质量成为核心问题 | 先做评测基线与 chunking 优化，再加混合检索/rerank；不要先换库 |

### 8.3 关联文档

- [04 · 元数据存储选型：为什么 Milvus 使用 etcd](0004-元数据存储选型-为什么Milvus使用etcd.md)
- [05 · 向量模型选型：Embedding 模型对比与选择](0005-向量模型选型-Embedding模型对比与选择.md)
- [用户自建 Agent 与群聊交互架构设计](../architecture/05-用户自建Agent与群聊交互架构设计.md)
- [文档摄取与向量化](../design/knowledge/01-文档摄取与向量化.md)
- [鉴权多租户与配置基线](../reference/security/01-鉴权多租户与配置基线.md)
- [Agent 效果评测平台与验证规范](../design/evaluation/Agent效果评测平台与验证规范.md)

---

## 附：源码索引与外部参考

源码：

- `apps/rag-server/src/rag_server/modules/agents/knowledge_store.py`（schema、索引、一致性、维度校验、唯一检索出口、删除）
- `apps/rag-server/src/rag_server/modules/agents/ingestion.py:207-255`（embedding 批处理、PG 先写再 upsert 向量、重试清场）
- `apps/rag-server/src/rag_server/settings.py:38-61`（`embed_batch`、`milvus_*`、embedding 配置）
- `apps/rag-server/src/rag_server/context.py:59-66`（`ensure_collection` 启动装配）
- `docker/docker-compose.dev.yml:48-121`、`docker/docker-compose.prod.yml:142-194`（Milvus / etcd / 对象存储部署）
- `packages/agent-core/src/agent_core/vector.py`（早期通用 `MilvusVectorStore` 封装，`search_by_user` 唯一出口模式参考）

外部参考（参数与能力以官方页面为准，发布前复核）：

| 主题 | 来源 |
|---|---|
| Milvus 架构、standalone、一致性、索引、标量过滤 | Milvus 官方文档 `milvus.io/docs` |
| Milvus 2.5 新增全文检索/BM25/稀疏向量/混合检索 | Milvus 2.5 发布说明（Zilliz 中文博客 / Milvus 官方博客） |
| pgvector / Qdrant / Weaviate / OpenSearch 能力与许可 | 各项目官方文档与 GitHub 仓库 |
| 公开向量库基准（注意厂商偏向与配置差异） | VectorDBBench、ANN-Benchmarks 官方仓库与报告 |
