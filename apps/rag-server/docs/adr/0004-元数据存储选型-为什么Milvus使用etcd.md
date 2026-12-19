---
title: "ADR 0004：元数据存储选型——为什么 Milvus 使用 etcd"
doc_type: adr
status: accepted
owner: agent-server
created: 2026-12-15
updated: 2026-12-16
tags: [adr, milvus, etcd]
---

# ADR 0004：元数据存储选型——为什么 Milvus 使用 etcd

> 背景：知识库 / RAG 的向量存储选型说明之一。结论先行：**etcd 不是向量数据库**，它不存向量、不做相似度检索；它是 Milvus 的控制面元数据存储，负责集合 schema、段/索引元数据、节点注册与协调状态等少量但关键的信息。本项目使用 `quay.io/coreos/etcd:v3.5.18`，只作为 Milvus 的内部依赖，业务代码从不直接连接 etcd。
>
> 向量库选择（Milvus）见 [03 · 向量库选型：为什么是 Milvus](0003-向量库选型-为什么是Milvus.md)；embedding 模型见 [05 · 向量模型选型：Embedding 模型对比与选择](0005-向量模型选型-Embedding模型对比与选择.md)。
>
> 面向零背景读者：术语先行，区分「控制面/数据面」「etcd/对象存储/PostgreSQL 各存什么」，再讲选型理由、失效条件与运维要点。

---

## 1. 术语表

| 名词 | 大白话解释 |
|---|---|
| **etcd** | 基于 Raft 共识算法的分布式键值（KV）存储。最出名的用途是 Kubernetes 集群状态存储；本项目里只服务 Milvus 控制面。 |
| **Raft** | 让多节点就「同一份状态」达成一致的共识协议：写入需多数派确认，保证故障切换不丢已确认数据。单节点时退化为本地强一致。 |
| **线性一致 / 强一致** | 写入成功返回后，后续任何读都能看到这个写入；不会读到旧值。 |
| **Watch** | 客户端订阅某个 key 前缀的变化，变化时收到通知；不需要轮询。 |
| **Lease（租约）** | 带 TTL 的「我还活着」标记；节点定期续约，停止续约后过期，协调者据此发现节点掉线。 |
| **控制面 vs 数据面** | 控制面管「元数据、注册、调度、选主」；数据面管「真正的大块业务数据读写」。etcd 属于控制面。 |
| **Meta Store** | 元数据存储。Milvus 用它记录有哪些集合、schema、索引、段状态、节点状态等；本项目是 etcd。 |
| **对象存储** | 存大块文件的服务（S3 兼容）。Milvus 的 segment、索引文件、日志对象放这里；本地是 LocalStack S3，生产是腾讯 COS。 |
| **WAL / RocksMQ** | 写入前先落的日志。Milvus standalone 默认用内置 RocksMQ，不需要外接 Pulsar/Kafka。 |
| **standalone** | Milvus 单机模式：查询/写入/索引等角色合并进一个 `milvus` 进程，但 etcd 和对象存储仍外置。 |
| **MinIO** | S3 兼容对象存储。本项目本地 compose 中名为 `minio` 的服务实际镜像是 LocalStack（见 §6）；生产不需要 MinIO 容器，直接连 COS。 |

> **常见误区**：看到 docker compose 里有 `milvus`、`etcd`、`minio` 三个服务，就说「项目用了 Milvus + etcd 作为向量库」。**错。** 业务代码只连 Milvus 的 19530 端口；etcd 是 Milvus 内部的元数据库，MinIO/COS 是 Milvus 内部的对象存储，应用都不直接访问。

---

## 2. 大白话：etcd 在向量检索里扮演什么角色

把 Milvus 想象成一个图书馆：

- **向量书籍（segment、索引文件）**放在仓库里——仓库是对象存储（MinIO/COS）；
- **图书馆的目录卡（有哪些 collection、每个 collection 的 schema、哪些段属于谁、哪些节点在值班）**放在目录柜里——目录柜是 etcd；
- 读者（`rag-http` / `rag-worker`）只跟图书管理员（Milvus Proxy，19530 端口）打交道，**不会直接去翻目录柜**。

一次典型查询「在 Agent 7 的知识里找与问题最相近的 6 个 chunk」：

1. 客户端把查询向量发给 Milvus（gRPC 19530）。
2. Milvus 从 etcd 知道集合 `knowledge_base_chunks` 的 schema、索引定义以及有哪些 segment 已加载到 Query Node。
3. Milvus 在 Query Node 内存/对象存储加载的段里做 `COSINE` 检索并按 `agent_id == 7` 过滤。
4. 返回 `chunk_id` 与分数；应用回 PostgreSQL 查正文。

如果目录柜（etcd）没了，即使仓库里对象文件还在，管理员也不知道「有哪些集合、这些文件属于哪个集合/段」，整个图书馆无法正常提供服务。

---

## 3. etcd 到底存什么、不存什么

### 3.1 职责分层

| 数据 / 职责 | 存在哪里 | 说明 |
|---|---|---|
| 向量、chunk 正文、Agent 配置 | PostgreSQL `rag` schema | 权威业务数据；Milvus 只保存 `chunk_id` 指针与向量 |
| 集合 schema、索引定义、分区/段/索引任务状态、节点注册与存活、控制面协调信息 | **etcd** | Milvus 控制面元数据；少量但关键；强一致 |
| Segment 文件、索引文件、日志对象等大块数据 | 对象存储：dev LocalStack S3（代号 `minio`）/ prod 腾讯 COS | 数据面大对象；由 Milvus 读写 |
| 写入 WAL / 流式消息 | Milvus standalone 内置 RocksMQ（分布式模式可换 Pulsar/Kafka） | 不是 etcd；也不是项目业务用的 Pulsar 任务队列 |
| 已加载集合的运行时内存结构 | Milvus Query Node 内存 | 由 `load_collection` 从对象存储加载；重启/重部署需重新加载 |

> Milvus 内部各版本实现的 RPC 细节、coordinator 用 etcd 的具体 key 结构会变化，这里不展开；排障以 Milvus 官方文档与日志为准，**不要手工修改 etcd 里的 key**。

### 3.2 与 PostgreSQL 的边界

项目里有两处容易混淆的「元数据」：

- **业务元数据**（Agent 名称、知识条目、文档状态、知识变更历史、chunk 正文）在 PostgreSQL，是产品权威数据；
- **Milvus 集群元数据**（collection schema、segment/index 状态、节点租约）在 etcd，是存储引擎内部状态。

两者不是同一层。重建 PostgreSQL 业务数据不会自动恢复 etcd；反之，备份 etcd 也不包含业务正文。

---

## 4. 项目里的 etcd：真实配置

| 项 | 当前值 | 位置 |
|---|---|---|
| 镜像版本 | `quay.io/coreos/etcd:v3.5.18`；生产默认经 daocloud 代理 `quay.m.daocloud.io/coreos/etcd:v3.5.18`，可用 `ETCD_IMAGE` 覆盖 | `docker/docker-compose.dev.yml:50-67`；`docker/docker-compose.prod.yml:143-165` |
| 启动参数 | `etcd -advertise-client-urls=http://etcd:2379 -listen-client-urls=http://0.0.0.0:2379 --data-dir=/etcd` | 同上 |
| 数据卷 | `etcd_data`（`agent-server-etcd-data`） | compose `volumes:` 段 |
| 自动压缩 | `ETCD_AUTO_COMPACTION_MODE=revision`，`ETCD_AUTO_COMPACTION_RETENTION=1000` | 同上 |
| 配额 | `ETCD_QUOTA_BACKEND_BYTES=4294967296`（4 GiB） | 同上 |
| 快照阈值 | `ETCD_SNAPSHOT_COUNT=50000` | 同上 |
| 健康检查 | `etcdctl endpoint health`，间隔 30s、超时 20s、重试 3 次 | 同上 |
| 网络暴露 | **不映射宿主机端口**，只在内部 bridge 网络 `agent-server` 上暴露 `2379` | 同上 |
| Milvus 连接 | `ETCD_ENDPOINTS: etcd:2379`，`depends_on: etcd: condition: service_healthy` | `docker/docker-compose.dev.yml:99-119`；`docker-compose.prod.yml:173-192` |
| 应用代码引用 | 业务 Python 代码中 **没有任何 etcd 客户端/引用**，仅 compose 配置出现 | 全局 grep `etcd` 仅命中 compose / 部署脚本 / 文档 |

### 4.1 启动依赖链

```mermaid
flowchart TD
    ETCD["etcd（元数据 / 节点协调）"] -->|"健康检查通过"| MV["Milvus standalone :19530"]
    OBJ["对象存储：LocalStack S3 / COS"] -->|"健康检查通过（dev）"| MV
    MV -->|"healthy"| RAG["rag-http / rag-worker 启动"]
    RAG -->|"build_core: ensure_collection"| MV
```

- dev compose：`milvus` 同时依赖 `etcd` 与 `minio`（LocalStack）的健康检查；`rag-http` / `rag-worker` 依赖 `milvus` 健康；
- prod compose：`milvus` 只依赖 `etcd` 健康（对象存储是外部 COS，不通过 compose 健康检查）；`rag-http` / `rag-worker` 依赖 `milvus` 健康；
- `rag-http` / `rag-worker` 启动时 `build_core` 调 `knowledge_store.ensure_collection()`：连接 Milvus，检查/创建集合、校验向量维度并 `load_collection`；Milvus 或 etcd 不可达会导致启动失败（不降级）。

---

## 5. 为什么选 etcd

### 5.1 先纠正选型问题本身：etcd 基本不是独立可选项

如果单独问「缓存/配置中心选 Redis 还是 etcd」，那是应用层选型；但这里的 etcd 是 **Milvus 架构的硬依赖**。Milvus 的元数据服务接口面向 etcd 设计，官方 standalone 部署的标准拓扑就是 `etcd + 对象存储 + milvus`。所以项目实际做的选择是：

1. 先决定向量库用 Milvus（理由见文档 03）；
2. 接受 Milvus 官方拓扑：用 etcd 存元数据、用 S3 兼容对象存储存数据；
3. 按项目资源约束调整 etcd 的压缩、配额、快照和卷配置。

除非换掉整个向量库，或改为 Milvus 官方支持的其他元数据后端（当前部署方式下并无此选项；新版本能力以官方文档复核为准），否则不存在「把 etcd 换成 PostgreSQL/Redis」的现实路径。

### 5.2 etcd 的技术特性为什么适合 Milvus 控制面

| 需求 | etcd 提供的能力 | 如果换成 Redis / 普通 KV 会怎样 |
|---|---|---|
| 集合 schema、段/索引状态不能写坏或读旧值 | Raft 强一致（写入多数派确认，线性一致读） | Redis 主从异步复制，故障切换可能丢已确认元数据，导致段状态错乱 |
| 节点掉线要被及时发现并重新分配任务 | Lease + Watch：节点定期续约，过期触发事件 | 需要自己轮询/心跳 + 额外实现一致性逻辑 |
| 配置变更要通知协调者/其他节点 | Watch 前缀/单键，变更推送 | Redis pub/sub 不持久、无可靠投递；需自造机制 |
| 部署资源要小 | 单个 Go 二进制，镜像轻；本项目单机约束下比 ZooKeeper（JVM）更省 | ZooKeeper 需要 JVM，运维和内存成本更高 |
| 社区与运维成熟度 | CNCF 毕业项目，K8s 大规模验证，文档/告警成熟 | 需自研可靠性方案 |

### 5.3 为什么不选其他方案

| 候选 | 结论 | 原因 |
|---|---|---|
| **ZooKeeper** | 不选 | 更老、JVM 更重；Milvus 当前版本默认拥抱 etcd，官方拓扑不含 ZK；本项目单机资源有限 |
| **Consul** | 不选 | 强项在服务发现与多数据中心，Milvus 不支持作为其 meta store 的直接替换 |
| **PostgreSQL** | 不选 | 业务已有 PG，但 Milvus 不提供用 PG 替代 etcd 的受支持后端（当前 2.5 部署方式；待复核新版本能力）；强行改造成本远高于收益 |
| **Redis（含 Sentinel/Cluster）** | 不选 | 持久化/一致性语义与 Raft 不同，不能作为 Milvus meta store 替换；Redis 在本项目的定位是事件 fan-out/缓存，不与 etcd 混用 |
| **Milvus 内置/嵌入式元数据** | 当前未采用 | 特定单机/轻量形态可能有内置 etcd 配置，但项目采用官方 compose 的显式 etcd 容器拓扑，行为更清晰、与生产一致（新版本能力以官方文档为准） |

### 5.4 本项目里的 etcd 配置为什么这么设

- **`ETCD_AUTO_COMPACTION_MODE=revision` + `RETENTION=1000`**：etcd 的历史 revision 会持续增长；自动压缩只保留最近 1000 个 revision，防止数据文件无限膨胀吃满磁盘。
- **`ETCD_QUOTA_BACKEND_BYTES=4 GiB`**：数据库配额上限，避免异常写入把单机磁盘/内存打爆；达到配额会触发告警且写入失败。对当前规模（几十个 Agent 的元数据）远远够用。
- **`ETCD_SNAPSHOT_COUNT=50000`**：每 50000 次应用写入触发一次快照（实际持久化/压缩辅助），属于标准运维配置。
- **数据放命名卷 `etcd_data`**：容器重建后元数据不丢；但 `docker compose down -v` 或手工删卷会导致 Milvus 集合元数据丢失（见 §7）。
- **不映射宿主机端口**：2379 只给内部 `agent-server` 网络里的 Milvus 访问，避免公网暴露控制面。
- **版本固定 `v3.5.18`**：与 Milvus 2.5.4 官方组合兼容；升级 Milvus 时一并核对 etcd 兼容性。

### 5.5 补充：MinIO / LocalStack / COS 与 etcd 的分工

用户最常把 compose 里这三个服务混在一起，这里一次性说清：

| 环境 | 组件 | 定位 | 谁在用 |
|---|---|---|---|
| 本地 dev | `etcd` | Milvus 元数据/控制面 | 仅 `milvus` 容器通过 `etcd:2379` 访问 |
| 本地 dev | `minio` 服务（实际镜像 `localstack/localstack:3`，容器内监听 4566） | Milvus 的对象存储，存段/索引/日志对象；因 MinIO 官方镜像拉取受限而用等价的 S3 兼容端点 | 仅 `milvus` 容器内访问，不暴露宿主机端口 |
| 生产 | `etcd` | 同 dev | 仅 `milvus` 容器访问 |
| 生产 | 腾讯 COS（`MILVUS_COS_*`） | 替换 MinIO 作为 Milvus 对象存储；`MINIO_USE_SSL=true`、`MINIO_CLOUD_PROVIDER=tencent` | `milvus` 通过 S3 协议访问 |
| 主项目 talqora | 业务侧 S3（本地 LocalStack :9000 / 生产 COS） | 头像、聊天上传文件等应用产物，**不是 Milvus 的对象存储** | `biz` 的 minio-go / aws-sdk-go-v2 |

**一句话**：etcd 存「目录」，对象存储存「书」，PostgreSQL 存「知识正文与业务数据」，应用只找 Milvus 这个「管理员」。

---

## 6. 故障模式与失效条件

| 故障场景 | 触发条件 | 具体表现 | 影响与应对 |
|---|---|---|---|
| etcd 不可用 / 不健康 | etcd 容器挂了、磁盘满、网络隔离、健康检查失败 | Milvus 启动失败或运行中元数据请求失败；`rag-http` / `rag-worker` 的 `ensure_collection` 失败 | 向量检索不可用（Agent @ 应答会失败/静默降级由上层处理）；排查 `docker logs agent-etcd`、`etcdctl endpoint health` |
| etcd 数据卷丢失 | `docker compose down -v`、手删 `agent-server-etcd-data`、宿主机盘损坏 | Milvus 找不到原有集合元数据，集合像「消失」；COS 里的段/索引文件成为无法关联的孤儿对象 | **灾难性**：只能重新建集合 + 重嵌入所有知识。必须把 etcd 卷与 COS/对象存储成组备份；不要当临时缓存清理 |
| 单节点 etcd SPOF | 当前 dev/prod compose 都是单实例 etcd | etcd 所在宿主机/容器故障即控制面中断，无自动故障切换 | 当前单机规模接受风险；若要求高可用，需 3 节点 etcd + Milvus 分布式集群（超出当前阶段） |
| 历史 revision 膨胀 | 长时间运行且未开启自动压缩/保留过大 | etcd 数据库文件增大、可能触发配额告警 | 项目已配置自动压缩保留 1000；不要随手关闭；监控磁盘与 `etcd_mvcc_db_total_size_in_bytes`（若接入监控） |
| 公网暴露 2379 | 错误发布端口或防火墙放行 | 控制面可被未授权访问/篡改，影响 Milvus 集群状态 | 保持 compose 不 ports 映射，只走内部网络；生产禁公网访问 |
| 手工改 etcd key | 排障时直接 `etcdctl put/delete` | Milvus 元数据不一致、coordinator 异常甚至集合损坏 | 禁止手改；优先查 Milvus 日志/官方工具；必要时从 etcd 快照恢复 |
| `MINIO_ADDRESS` / `MILVUS_COS_ENDPOINT` 带协议前缀 | 填了 `https://cos...` 完整 URL | Milvus 崩溃：`Endpoint url cannot have fully qualified paths` | 只写 `host:port`，SSL 由 `MINIO_USE_SSL=true` 控制（部署 SOP 已记录该坑） |

### 6.1 备份与恢复要点

- **备份对象**：etcd 数据（`etcdctl snapshot save` 或卷级备份）+ Milvus 对象存储（COS bucket / 本地 `milvus_data`、`minio_data` 卷）+ PostgreSQL 业务数据。三者时间点尽量对齐。
- **只备份 COS 不够**：没有 etcd 元数据就无法把对象文件映射回集合/段；只备份 etcd 不够：段/索引大对象在对象存储。
- **恢复顺序**：先恢复 etcd 到一致快照，再确保对象存储可用，启动 Milvus，最后启动 `rag-http`/`rag-worker`。
- 当前项目属于小规模单机部署，未强制要求每日快照；但涉及 volume 清理、宿主迁移、compose 重建时必须有意识保护 `etcd_data` 与 COS。

---

## 7. 常见踩坑

1. **「删卷重建」把 etcd 元数据删了**：本地调试执行 `cd docker && docker compose -f docker-compose.dev.yml down -v` 会删除 `etcd_data`、`minio_data`、`milvus_data` 等卷；再启动后 Milvus 是空库，`ensure_collection` 重建空集合，之前的知识向量全部消失（PG 里的 chunk 可能还在，但向量没了）。如果只是重启服务，使用 `down`（不带 `-v`）或 `restart`。
2. **误以为 etcd 存向量、去 etcd 里查知识**：etcd 只有 Milvus 元数据，没有业务正文也没有向量；查知识应看 PostgreSQL，查向量命中应调 Milvus 或看 `knowledge_store.py`。
3. **配置里给 Milvus 的 S3 地址带 `https://`**：Milvus 的 `MINIO_ADDRESS` 期望 `host:port`；生产连 COS 用 `MINIO_USE_SSL=true` + `MINIO_CLOUD_PROVIDER=tencent`，别把完整 URL 塞进 `MINIO_ADDRESS`。
4. **本地拉不到 MinIO 镜像**：`minio/minio` 曾在 Docker Hub 下架、quay 需登录；项目已用 LocalStack 替代 `minio` 服务提供等价 S3 端点（容器内 4566）。不要照旧文档改回官方 MinIO 镜像导致 `make middleware` 失败；也注意容器内地址是 `minio:4566` 而不是 9000。
5. **生产保留 MinIO 容器/卷**：生产 compose 本来就没有 MinIO 容器，对象存储由 COS 承担；如果照抄 dev compose 加 MinIO 容器不会解决任何问题，反而多一个故障源。

---

## 8. 结论与演进触发条件

### 8.1 结论

**etcd 不是向量库，而是 Milvus 架构必需的控制面元数据存储。** 项目选择 etcd 不是应用层独立比较出来的结果，而是采用 Milvus 官方 standalone 拓扑的必然组成；它基于 Raft 提供强一致、Watch/Lease 支撑节点协调、单二进制轻量，配置上通过自动压缩/配额/快照/内部网络满足当前单机部署需求。应用代码零直连，降低误用风险。

### 8.2 何时重评 / 升级

| 触发条件 | 建议动作 |
|---|---|
| Milvus 升级 / 更换向量库 | 核对目标版本官方支持的元数据后端与版本兼容矩阵，重新固定镜像 tag |
| 要求向量检索高可用 | 升级 Milvus 分布式集群：**3 节点 etcd**（奇数节点多数派）、对象存储 COS、外置 WAL（Pulsar/Kafka）、多 Query/Data Node |
| 单机磁盘/内存长期紧张 | 先评估是否精简其他中间件；不要简单调小 etcd 配额或关闭自动压缩，可能导致控制面异常 |
| 发现需要跨服务共享的配置/服务发现 | 另做应用层选型评估，不要复用 Milvus 的 etcd（避免故障域和权限边界耦合） |

### 8.3 关联文档

- [03 · 向量库选型：为什么是 Milvus](0003-向量库选型-为什么是Milvus.md)
- [05 · 向量模型选型：Embedding 模型对比与选择](0005-向量模型选型-Embedding模型对比与选择.md)
- [用户自建 Agent 与群聊交互架构设计](../architecture/05-用户自建Agent与群聊交互架构设计.md)
- [Agent 效果评测平台与验证规范](../design/evaluation/Agent效果评测平台与验证规范.md)

---

## 附：源码索引与外部参考

源码 / 配置：

- `docker/docker-compose.dev.yml:48-121`（etcd 3.5.18、LocalStack S3、Milvus 2.5.4、健康检查与依赖）
- `docker/docker-compose.prod.yml:142-194`（etcd、Milvus、COS 环境变量、数据卷）
- `docker/docker-compose.prod.yml:310-325`（`etcd_data` / `milvus_data` 卷定义）
- `apps/rag-server/src/rag_server/context.py:59-66`（启动 `ensure_collection`：Milvus 不可达直接启动失败）
- `apps/rag-server/src/rag_server/modules/agents/knowledge_store.py:75-100`（集合创建与加载，依赖 Milvus 元数据）
- 部署 SOP：`talqora` 仓库 `docs/SOPs/02-服务器手动更新服务SOP.md` 中 Milvus `MINIO_ADDRESS` 带协议前缀报错记录

外部参考（以官方文档为准，发布前复核）：

| 主题 | 来源 |
|---|---|
| etcd 概念：Raft、Watch、Lease、事务、快照/压缩 | etcd 官方文档 `etcd.io/docs` |
| Milvus 架构、meta store、对象存储、standalone 组件 | Milvus 官方文档 `milvus.io/docs`（Architecture / Standalone） |
| Milvus 2.5 standalone 部署拓扑 | Milvus 官方 Docker Compose 示例 |
| LocalStack S3 兼容能力 | LocalStack 官方文档 |
| 腾讯 COS S3 兼容接口与 Milvus 对接配置 | 腾讯云 COS 文档 / Milvus 对象存储（S3）配置文档 |
