# 03 · 原始文档 COS 对象存储方案设计与决策

> 适用对象：Agent 知识库上传文档（`pdf/docx/md/txt`）的原始文件存储。
>
> 结论先行：**上传的原文件改为存入私有 COS 桶（S3 兼容协议）；PostgreSQL 只保存文档元数据与对象 key（`object_key`），不再保存文件路径；文本条目正文与切分后的分片正文继续保存在 PostgreSQL；Milvus 只存向量与 `chunk_id` 定位字段。** 本地开发用 Docker 内的 LocalStack S3 模拟，生产用腾讯云 COS 私有桶。现网已有文档记录不迁移，迁移直接清空文档相关数据并改列名。

---

## 1. 背景：现状的问题

改造前实现（已废弃）：

- 上传的原始二进制文件写在 `rag-http` 本地磁盘 `DOCUMENT_STORAGE_DIR/knowledge-bases/<kb_id>/<uuid4>-<原文件名>`；
- 生产 compose 用单机 Docker 卷 `rag_storage` 同时挂给 `rag-http` 和 `rag-worker`，PostgreSQL `knowledge_base_documents.storage_path` 保存本地文件路径；
- PostgreSQL 另保存文本条目正文与切分后的分片正文（`knowledge_base_items.content`、`knowledge_base_chunks.content`），Milvus 保存向量。

问题：

| 问题 | 表现 |
|---|---|
| 绑定单机卷 | `rag-http` 上传写到一台机器的卷，worker 换机器/多副本部署时读不到文件；无法水平扩展 |
| 可靠性差 | 宿主机磁盘损坏、容器卷误删会永久丢失原始文件，无法重新解析；备份体系与对象存储脱节 |
| 职责混乱 | 原始大文件属于对象存储场景，却与业务代码所在磁盘耦合；`storage_path` 保存本机绝对路径，跨环境不可用 |
| 已有清理难 | Agent 删除、文档删除依赖本机 `Path.unlink`，失败只记日志，缺乏统一对象存储生命周期 |

同时要区分另外两类“原文”：

- **文本知识条目正文**（用户直接输入）→ 小文本、需要事务编辑/状态/历史快照，留在 PG；
- **切分后的分片正文** → 检索回表的权威正文，需要与 `kb_id/chunk_id` 一致、事务删除与回表校验，留在 PG；Milvus 只返回 `chunk_id`，不回 PG 就没有可读正文。

---

## 2. 方案对比

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A. 继续用本地磁盘卷 | 改动小、零外部依赖 | 单机绑定、多副本不可读、丢失风险高、备份割裂 | **废弃**；从 compose 移除 `rag_storage` 卷 |
| B. 原始文件存 PostgreSQL（bytea） | 与元数据同事务、无新组件 | 大对象膨胀数据库、备份/复制变重、读取影响连接池，不是 PG 擅长场景 | 不采用 |
| C. 放公有读 COS 桶并给直链 | 可直接下载 | 知识文档属于私有数据，公网可读会泄露；需要额外鉴权/代理 | 不采用 |
| D. 放私有 COS 桶（S3 兼容），服务端代理读写 | 标准 S3 协议，本地可换 LocalStack；私有桶安全；与实例/磁盘解耦；生命周期与备份清晰 | 增加对象存储依赖；上传/解析需要网络往返；需处理失败补偿 | **采用** |

### 2.1 为什么选私有 COS/S3 而不是公网直链

- Agent 知识文档属于用户私有内容，只允许通过已鉴权的 `rag-http` 接口上传/管理；不需要浏览器直接下载原文件（前端只展示元数据与状态）。
- 若使用预签名 URL 或公开链接，会引入额外鉴权/过期/越权面；当前由服务端代理上传与 worker 读取最简单、边界最清晰。
- 只有 Milvus 也需要对象存储；但它使用同一个 S3 协议接口，本项目向量库与文档对象存储各自独立前缀/桶职责不混用（见 §3.1 决策）。

---

## 3. 方案设计

### 3.1 存储分层

| 数据 | 存放位置 | 说明 |
|---|---|---|
| 原始上传文档 | **私有 COS 桶**（S3 兼容），对象 key 形如 `knowledge_base_documents/knowledge-bases/<kb_id>/<uuid4>-<原文件名>` | 仅服务端通过 `boto3` S3 客户端读写；不对外暴露 URL |
| 文档元数据 | PG `rag.knowledge_base_documents`：`kb_id/filename/mime_type/size_bytes/object_key/status/error_msg/chunk_count` | 归属用户知识库；`object_key` 为完整对象 key（含配置前缀），不存绝对路径、不存文件内容 |
| 文本条目正文 | PG `rag.knowledge_base_items.content` | 保持现状，不迁离 PG |
| 分片正文 | PG `rag.knowledge_base_chunks.content` | 检索回表权威正文，保持现状 |
| 向量 | Milvus `knowledge_base_chunks` | 只存向量与 `kb_id/chunk_id/chunk_index`，保持现状 |
| 历史快照 | PG `rag.knowledge_base_events` | 保持 append-only；文档事件快照写元数据/错误/chunkCount，不存原文件字节 |

### 3.2 抽象与依赖

- 新增 `rag_server.modules.agents.document_storage`：
  - `DocumentStorage` Protocol：`put_bytes(key, data, content_type)`、`get_bytes(key)`、`delete(key)`、`close()`；
  - `S3DocumentStorage` 实现：内部用同步 `boto3` 客户端 + `asyncio.to_thread` 包装（与 `pymilvus` 处理方式一致，避免阻塞事件循环）；配置 `signature_version="s3v4"`、超时与重试；
  - `DocumentStorageError` 统一包装 S3 异常，向上映射为业务错误或文档失败状态；
  - `build_document_key(prefix, kb_id, filename)`：清理路径分隔符后生成对象 key，`uuid4` 防冲突；`kb_id` 进入 key 便于排查与后续按前缀清理。
- `CoreContext` 持有 `document_storage`，在 `build_core` 中按 Settings 构造；`rag-http` 的 AgentService、`rag-worker` 的 `AgentKnowledgeIngestion` 共用同一实例类型；`close_core` 中关闭客户端。
- HTTP 路由/前端 API 契约不变：上传仍是 `POST /api/agents/{id}/knowledge/documents`（multipart），响应仍为 `{documentId, status}`；前端无需感知 COS。

### 3.3 关键决策

| 决策 | 内容 | 理由 |
|---|---|---|
| 存储后端 | 生产：腾讯云 COS（私有桶，S3 兼容协议）；本地开发：Docker LocalStack S3（默认 `http://localhost:4566`，`force_path_style=true`） | 与腾讯云部署一致；本地无凭证时可离线/低成本联调；代码只面向 S3 协议，不写两套实现 |
| 桶与权限 | 使用**私有桶**；不配置公有读、不用业务主站公有读桶 | Agent 文档是私有数据，且当前不需要前端直链下载 |
| 生产桶选择 | 当前复用 `agent-server` 已有的私有 COS 桶，通过独立前缀 `knowledge_base_documents/` 隔离；代码支持用 `DOCUMENT_S3_BUCKET` 等变量独立覆盖（未来建专用桶只改配置） | 不新增云资源与密钥即可落地；避开公开读的聊天文件桶；后续需要权限/成本隔离时可平滑切独立私有桶 |
| 凭证注入 | 独立配置名 `DOCUMENT_S3_ENDPOINT/REGION/BUCKET/ACCESS_KEY/SECRET_KEY/PREFIX`；生产 CI 未显式配置 `DOCUMENT_S3_*` 时从已有 `MILVUS_COS_*` 派生（复用同一对 AK/SK，私有桶前缀隔离），并去掉 endpoint 末尾 `:443` 适配 boto3 | 最小化 Secret 变更；显式配置优先，方便后续切换独立桶/密钥 |
| 对象 key | 存完整 key 到 `knowledge_base_documents.object_key`；key 含前缀与 `knowledge-bases/<kb_id>/`；对象 key 不进前端响应 | 换桶只需改配置；对象定位不依赖进程 cwd；接口不泄露内部路径 |
| 上传方式 | 服务端代理上传：HTTP 读入 multipart 字节（≤10MB，现有上限）→ 扩展名/大小/归属校验 → `put_bytes` → 写 `knowledge_base_documents(status=queued)` → Pulsar 入队 | 保持现有 API 与权限校验在 HTTP 层；不需要新增前端/直传签名接口 |
| 读取方式 | worker 消费 `kb_knowledge_ingest` 后 `get_bytes(object_key)` → 解析 → 切分 → embed → 双写 | 原始文件只有摄取阶段需要；解析后的正文在 PG，群聊应答不再访问 COS |
| 删除方式 | 删除文档：先 `delete(object_key)`，成功后删 PG 分片/文档、清 Milvus、记历史；删除 Agent 清理：先删名下所有对象，成功后再删 PG/向量/历史并返回清理完成，失败留给对账重试 | 防止“数据库已删但对象仍在”；对象删除失败可重试；S3 DeleteObject 本身幂等 |
| 失败补偿 | 上传：对象写入成功但 DB 建行失败 → 删除对象；队列未装配/send 失败 → 文档置 failed、删除对象、记失败历史、抛 503；对象写入失败 → 抛 503 不建文档行 | 不产生孤儿对象/脏文档行；重试由客户端重新上传 |
| 启动行为 | Settings 启动即校验配置（生产拒绝 localhost/弱默认凭证）；**不**在启动时对 COS 做强制连通性探活 | 群聊 @ 回答只依赖 PG/Milvus，COS 故障不应拖垮整个服务；上传/摄取失败时明确报 503/failed |
| 对象存储不可用语义 | 上传/删除返回 503（code `DOCUMENT_STORAGE_UNAVAILABLE`）；worker 读取失败置 `document.status=failed` 并写错误信息，可重试/重新上传 | 业务错误可读、可观测，不静默成功 |
| 兼容性/迁移 | 不迁移旧本地文件；迁移清空文档相关数据（`knowledge_base_documents`、`source_type='doc'` 分片、文档类历史）并把 `storage_path` 重命名为 `object_key`；旧本地卷 `rag_storage` 从生产 compose 删除 | 项目允许清空现网文档数据；避免维护本地/COS 双路径 |

### 3.4 数据流与失败分支

```mermaid
flowchart TD
    U["上传文档 POST /knowledge/documents"] --> V["校验归属/扩展名/大小"]
    V --> K["生成 object_key"]
    K --> P["S3/COS PutObject（服务端代理）"]
    P -->|"失败"| E503["503 DOCUMENT_STORAGE_UNAVAILABLE（不建行）"]
    P -->|"成功"| DB["INSERT knowledge_base_documents(status=queued, object_key)"]
    DB -->|"失败"| DEL1["补偿 DeleteObject"]
    DB -->|"成功"| Q["Pulsar 入队 kb_knowledge_ingest"]
    Q -->|"队列失败"| F["文档 failed + 删除对象 + 记历史 + 503"]
    Q -->|"成功"| W["rag-worker 消费"]
    W --> G["GetObject(object_key)"]
    G -->|"对象缺失/异常"| FAIL["文档 failed + error_msg + 记历史"]
    G -->|"成功"| PARSE["解析 → 切分 → embedding → PG 分片 + Milvus 向量"]
    PARSE --> READY["文档 ready / failed（幂等清场）"]
```

### 3.5 配置项

| 变量 | 本地开发默认 | 生产 | 说明 |
|---|---|---|---|
| `DOCUMENT_S3_ENDPOINT` | `http://localhost:4566` | `https://cos.ap-nanjing.myqcloud.com`（CI 从 `MILVUS_COS_ENDPOINT` 去掉 `:443` 派生，可显式覆盖） | S3 兼容 endpoint |
| `DOCUMENT_S3_REGION` | `us-east-1` | `ap-nanjing` | 随桶地域 |
| `DOCUMENT_S3_BUCKET` | `knowledge_base_documents` | 私有 COS 桶（默认复用 `MILVUS_COS_BUCKET`，可覆盖） | 私有读写；LocalStack 由初始化脚本自动建桶 |
| `DOCUMENT_S3_ACCESS_KEY` | `minioadmin` | 复用 `MILVUS_COS_ACCESS_KEY` 或专用子账号 | 不写入日志 |
| `DOCUMENT_S3_SECRET_KEY` | `minioadmin` | 复用 `MILVUS_COS_SECRET_KEY` 或专用子账号 | 不写入日志 |
| `DOCUMENT_S3_PREFIX` | `knowledge_base_documents/` | `knowledge_base_documents/` | 对象 key 前缀，隔离同桶内其他数据（如 Milvus 对象） |
| `DOCUMENT_S3_FORCE_PATH_STYLE` | `true` | `false` | 本地 LocalStack 需 path-style；COS 用 virtual-hosted style |
| `DOCUMENT_S3_CONNECT_TIMEOUT_SECONDS` | `10` | `10` | boto3 连接超时 |
| `DOCUMENT_S3_READ_TIMEOUT_SECONDS` | `60` | `60` | boto3 读写超时（10MB 文件） |

Settings 校验：生产环境（`ENV=production`）强制 `DOCUMENT_S3_ENDPOINT/REGION/BUCKET/ACCESS_KEY/SECRET_KEY` 非空，且 endpoint 不能是 localhost/127.0.0.1、凭证不能是 `minioadmin`，否则启动失败（配置错误前置暴露）。`DOCUMENT_STORAGE_DIR` 配置废弃删除。

### 3.6 本地开发与部署

- **本地开发**：`docker/docker-compose.dev.yml` 的 LocalStack S3 服务（代号 `minio`）向宿主机暴露 `4566`（`MINIO_HOST_PORT` 可改），挂载初始化脚本在 ready 阶段创建 `knowledge_base_documents` 桶；`make env` 复制的 `apps/rag-server/.env.example` 默认指向 `localhost:4566`。Milvus 仍用容器内 `minio:4566`，互不影响。
- **生产部署**：`docker/docker-compose.prod.yml` 的 `x-rag-app-env` 注入 `DOCUMENT_S3_*`（必填校验），删除 `DOCUMENT_STORAGE_DIR` 与 `rag_storage` 卷挂载；`docker/ci-deploy.sh` 从 Secret 生成 `.env` 时写入 `DOCUMENT_S3_*`（默认从 `MILVUS_COS_*` 映射）。
- **迁移**：Alembic 迁移 `..._document_cos_object_key.py` 清空旧文档数据、将 `rag.knowledge_base_documents.storage_path` 重命名为 `object_key`；`down_revision` 接当前 head `e6a7c8d9f0b1`。旧本机文件不再迁移；旧 Milvus 文档向量在 PG 分片清空后回表时自动被过滤，不会注入 prompt；如需彻底清理可在上线后重建 Milvus 集合或等待自然清理。

### 3.7 安全与权限

- 桶私有读写，不生成公开 URL / 预签名 URL；所有对象访问经 `rag-http`（用户 JWT + 归属校验）或 `rag-worker`（内部任务）服务端完成。
- 上传前的 `ensure_owned`、文件类型/大小校验保持；对象 key 使用 `uuid4` 前缀避免猜测与覆盖。
- 内部配置仅通过环境变量/Secret 注入；日志只记录 `kb_id/document_id` 与错误摘要，不打印凭证或完整正文。
- 最小权限建议：COS 子账号仅授权目标私有桶的 `PutObject/GetObject/DeleteObject`（及必要的 `HeadBucket`/`ListBucket` 运维权限）；未来独立专用桶时替换 `DOCUMENT_S3_*` 即可。
- 文本条目/分片正文继续在 PG；Milvus 的 `kb_id` 过滤与 owner 校验不受本次改造影响。

### 3.8 已知限制与后续

- 上传接口仍先 `await file.read()` 全量读入内存（≤10MB 上限为现有约束）；后续可改流式分片上传降低峰值内存。
- 对象删除失败只在接口/对账路径返回错误并记录日志，当前没有后台孤儿对象清理任务；可后续加按前缀清理脚本。
- 历史事件与评估数据不存原文件字节；若未来需要原文件下载，应基于归属校验提供受控下载接口（直连 COS 的临时签名 URL），不要暴露公开读。
- S3 客户端异常与重试依赖 boto3 标准模式（默认 3 次）；COS 跨公网抖动严重时可调大超时/重试配置。

---

## 4. 源码与配置索引

| 主题 | 路径 |
|---|---|
| 对象存储抽象与 S3 实现 | `apps/rag-server/src/rag_server/modules/agents/document_storage.py` |
| 配置与生产校验 | `apps/rag-server/src/rag_server/settings.py` |
| 核心上下文装配/关闭 | `apps/rag-server/src/rag_server/context.py` |
| 上传/删除/Agent 清理 | `apps/rag-server/src/rag_server/modules/agents/service.py` |
| 文档解析时读取对象 | `apps/rag-server/src/rag_server/modules/agents/ingestion.py` |
| 元数据模型/迁移 | `apps/rag-server/src/rag_server/db/models.py`；`apps/rag-server/alembic/versions/..._document_cos_object_key.py` |
| 本地中间件 | `docker/docker-compose.dev.yml`、`docker/localstack/init-s3.sh`、`apps/rag-server/.env.example` |
| 生产编排/部署 | `docker/docker-compose.prod.yml`、`docker/ci-deploy.sh`、`docker/.env.example` |
| 相关文档 | [检索 01 · Agent 知识摄取与向量化](./01-文档摄取与向量化.md)、[检索 02 · Agent 知识检索与群聊应答](./02-检索与生成.md)、[架构 06 · Agent 服务间通道与事件协议](../架构/06-Agent服务间通道与事件协议.md) |
