---
title: "07 · 知识库与 Agent 授权架构设计"
doc_type: architecture
status: accepted
owner: agent-server
created: 2026-12-16
updated: 2026-12-16
tags: [architecture, knowledge]
---

# 07 · 知识库与 Agent 授权架构设计

> 适用对象：用户自建 Agent 的新知识架构——知识从「Agent 私有附件」升级为**用户级独立知识库**，Agent 仅通过用户显式授权访问所选知识库；前端新增「知识库」二级面板与对话子 tab，Agent 面板移除文件上传。
>
> 本文覆盖产品交互、数据模型（PG / COS / Milvus）、权限隔离、接口契约、关键流程与迁移策略；相关存储实现见 [检索 03 · 原始文档 COS 对象存储方案设计与决策](../adr/0006-原始文档COS存储方案设计与决策.md)，总体 Agent 流程见 [架构 05](05-用户自建Agent与群聊交互架构设计.md)，服务间协议见 [架构 06](06-Agent服务间通道与事件协议.md)。

---

## 1. 背景与目标

### 1.1 现状问题

- 知识（文本条目、文档、切片向量、变更历史）直接归属 `agent_id`：每个 Agent 只能有一份私有知识，不能复用、不能按主题管理，上传/维护入口混在 Agent 编辑器里。
- 权限边界只在「Agent → 自己的知识」一层，缺少用户级知识资产和 Agent 授权关系；未来一个 Agent 要读多个知识库或多个 Agent 复用同一知识库时无法表达。
- 文件上传与 Agent 配置耦合，Agent 面板承担了本该属于知识管理的职责。

### 1.2 目标

1. **知识库成为用户级一等资产**：用户可创建多个知识库，独立进行文本知识、文档上传、变更历史与删除管理；知识库属于且仅属于其所有者（本期不做用户间共享）。
2. **新增「知识库」二级面板**：主导航新增 `/knowledge` 入口（二级面板）；左侧为知识库列表，右侧为所选知识库内容；右侧提供子 tab：**文本知识 / 文档 / 变更历史 / 对话**。
3. **对话子 tab**：点击「对话」进入知识库对话页；默认会话范围是**当前用户的全部自有知识库**（所有者天然拥有全部自有知识库的完整权限），也支持切换为「当前知识库」或选择一个「我的 Agent」对话（Agent 只能使用它被授权的知识库）。
4. **Agent 面板不再提供任何文件上传/知识编辑入口**：Agent 编辑器仅保留「知识库授权」卡片，由用户勾选允许该 Agent 检索的知识库；未授权知识库对 Agent 零可见。
5. **权限隔离可验证**：服务端唯一检索出口强制按 `owner_user_id + kb_id ∈ 已授权集合` 过滤（Milvus 与 PG 回表双重约束）；所有知识库/知识条目/文档/授权接口做 owner 校验，非本人统一 404。
6. **存储分层清晰**：原始文件私有 COS（S3 兼容），文本/分片正文与结构化元数据 PostgreSQL，向量 Milvus（按 `owner_user_id/kb_id` 建标量过滤字段）。
7. **不保留旧数据兼容**：Agent 历史私有知识不迁移；迁移创建知识库域新表并清空旧 Agent 知识表，Milvus 使用新集合 `knowledge_base_chunks`。

### 1.3 非目标（本期不做）

- 知识库共享给其他用户 / 团队协作 / 细粒度成员权限（预留扩展，不实现）。
- Agent 通过工具写知识库或修改知识库（Agent 对授权知识库仅有 `query` 只读检索权限；Agent 面板无上传）。
- 服务端持久化知识库对话历史（对话页为即时多轮会话，刷新后清空；不写业务库；后续可加 `knowledge_chat_*` 表）。
- 多租户组织/空间隔离；当前用户维度即租户维度。

---

## 2. 产品与信息架构

### 2.1 新二级面板：知识库（`/knowledge`）

主导航（左竖栏 / 移动底栏）新增项：

```text
聊天 | 通讯录 | Agent | 知识库 | 我（移动端）
```

进入 `/knowledge` 后的布局（桌面左右分栏，移动端单列）：

```text
┌───────────────┬──────────────────────────────────────────────────────────┐
│ 知识库二级面板  │  当前知识库标题 + 描述 + 编辑/删除                          │
│               │  ┌────────┬────────┬────────┬────────┐                  │
│ [+ 新建知识库] │  │ 文本知识│  文档  │ 变更历史│  对话  │  ← 子 tab         │
│               │  └────────┴────────┴────────┴────────┘                  │
│ • 研发规范     │                                                          │
│ • 客服手册     │   内容区：对应 tab 的管理或对话页面                         │
│ • 产品资料     │                                                          │
│               │                                                          │
│ 刷新           │                                                          │
└───────────────┴──────────────────────────────────────────────────────────┘
```

- **左侧列表**：当前用户的自有知识库（名称、简短描述、更新时间/内容数量提示）；支持新建知识库（名称必填 ≤64、描述 ≤500）、选中切换、刷新。
- **头部操作**：编辑当前知识库名称/简介、删除当前知识库（统一 `ConfirmDialog` 危险确认；后端级联清理文档对象、分片、向量、历史与 Agent 授权）。
- **子 tab**：
  1. **文本知识**：搜索、状态筛选、新增/编辑（右侧抽屉）、失败重试、删除确认、展开全文；与原 Agent 知识条目能力一致，但归属知识库。
  2. **文档**：拖拽/多选上传（`pdf/docx/md/txt`，≤10MB/文件）、顺序上传队列、状态轮询（`queued/processing/ready/failed`）、失败原因展示、删除确认；原始文件写私有 COS，PG 只存元数据与对象 key。
  3. **变更历史**：时间线（新增/修改/重试/删除/文档上传/解析成功失败），支持快照对比、文档元数据、游标分页加载更多。
  4. **对话**：嵌入式对话页，见 §2.3。

### 2.2 Agent 面板变化

- 移除 Agent 编辑器中的知识上传/文档/知识条目管理入口与旧 `/agent/:agentId/knowledge` 页面；Agent 面板不再出现文件上传控件。
- Agent 编辑器新增「**知识库授权**」卡片：
  - 列出当前用户全部知识库（名称/描述/内容概览），每行一个勾选开关（可检索权限 `query`），显示「已授权 N 个」；
  - 勾选/取消即时调用授权接口（先确认 Agent 已保存；新建 Agent 在创建成功后展示可授权列表）；
  - 未创建任何知识库时提示并可跳转 `/knowledge` 创建；
  - 说明文案明确：Agent 只能在群聊 @ 应答中包含已授权知识库的检索结果，不能查看未授权知识库、不能修改知识库内容。
  - 权限模型预留 `permission` 枚举（当前仅 `query`），后续可扩展 `write` 等；界面当前只呈现「允许该 Agent 检索此知识库」。
- Agent 列表/详情可展示已授权知识库数量（`knowledgeBaseCount`），不显示旧 `knowledgeCount`。

### 2.3 对话子 tab（知识库对话页）

- 默认状态：选中当前知识库，但**对话范围默认为「全部知识库」**（当前用户作为所有者拥有其全部自有知识库的完整读取/管理权限）；用户可切换范围：
  1. `all`（默认）：全部自有知识库（用户全权限，最多取最新/全部自有 KB 检索）；
  2. `kb`：仅当前知识库；
  3. `agent`：选择一个自己的 Agent（下拉列出非删除 Agent；可显示其已授权 KB 数量），使用该 Agent 的要求（instructions）+ **该 Agent 被授权的知识库**作答。Agent 未授权任何 KB 时明确提示「该 Agent 尚未授权任何知识库」。
- 对话区：消息列表（用户/助手气泡）、输入框（Enter 发送 / Shift+Enter 换行，移动端发送按钮）、发送中禁用、失败提示、清空对话、引用来源展示（知识库名 + 来源标题，可展开摘要）。
- 多轮：前端把最近 ≤20 条消息作为 `messages` 传给后端；后端用最后一条用户消息做检索，拼入历史上下文与参考资料，限制长度防 token 膨胀。
- 边界：对话页不写知识库内容，不触发群消息/Agent 群应答；对话历史不落库（刷新清空），属于明确的 v1 范围。

---

## 3. 数据模型与存储设计

### 3.1 PostgreSQL（`rag` schema，权威业务数据）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `knowledge_bases` | `id PK`、`owner_user_id FK rag.users.id NOT NULL`、`name VARCHAR(64)`、`description VARCHAR(500)`、`created_at`、`updated_at`；索引 `(owner_user_id, id)` | 知识库定义与归属；
| `knowledge_base_items` | `id PK`、`kb_id FK knowledge_bases ON DELETE CASCADE`、`title VARCHAR(120)`、`content TEXT`、`status`（`pending/ready/failed`）、`error_msg`、时间戳；索引 `(kb_id)` | 文本知识条目（输入正文≤8000字） |
| `knowledge_base_documents` | `id PK`、`kb_id FK CASCADE`、`filename`、`mime_type`、`size_bytes`、`object_key VARCHAR(512)`、`status`（`queued/processing/ready/failed`）、`error_msg`、`chunk_count`、时间戳；索引 `(kb_id)` | 文档元数据与摄取状态机；`object_key` 指向私有 COS 对象 |
| `knowledge_base_chunks` | `id PK`、`kb_id FK CASCADE`、`source_type`（`text/doc`）、`source_id`、`chunk_index`、`content TEXT`、`token_count`、`vector_id`、`created_at`；索引 `(kb_id, source_type, source_id)` | 分片正文（检索回表权威源）；`vector_id` 对应 Milvus 主键 |
| `knowledge_base_events` | `id BIGSERIAL PK`、`kb_id FK CASCADE`、`action`、`target_type`、`target_id`、`title`、`detail`、`data JSONB`、`created_at`；索引 `(kb_id, id)` | 知识库变更历史（append-only 快照；删除条目/文档后历史保留；删除知识库时清理） |
| `agent_knowledge_grants` | `agent_id FK rag.agents ON DELETE CASCADE`、`kb_id FK knowledge_bases ON DELETE CASCADE`、`permission VARCHAR(16) NOT NULL DEFAULT 'query'`、`created_at`、`updated_at`；**PK `(agent_id, kb_id)`**，索引 `(kb_id)` | Agent ↔ 知识库授权关系；`query` 表示允许该 Agent 在对话/群 @ 应答中检索此知识库；Agent 删除级联删除授权，不影响知识库；知识库删除级联删除授权 |

保留表：

- `rag.agents`：继续保存 Agent 定义（`owner_user_id`、`biz_bot_user_id`、名称/头像/简介/要求/状态/`cleaned_at`）；`cleaned_at` 仅表示 biz 身份注销与群成员清理完成，Agent 删除不再清理知识库（知识库是用户资产）。
- `rag.users` / `inbound_events` / 评测表保留。
- 旧 `agent_knowledge_items` / `agent_documents` / `agent_knowledge_chunks` / `agent_knowledge_events` 在迁移中 **DROP**（数据按无兼容策略清空）；不保留旧路径。

**不变量（应用服务层强制）**：

1. 知识库及其下所有内容只能被 `owner_user_id` 用户读写/管理；
2. 授权只能建立在「同一 owner 的 Agent 与 KnowledgeBase」之间（`agent.owner_user_id == kb.owner_user_id`）；
3. 检索授权只认 `agent_knowledge_grants.permission = 'query'` 且 join 校验同 owner；
4. 删除知识库/Agent 的级联与 Milvus/COS 清理显式执行，避免孤儿数据。

### 3.2 对象存储（私有 COS，S3 兼容）

- 桶保持私有读写（生产复用现有私有 COS 桶 + 前缀，或独立桶配置）；本地开发用 LocalStack S3。
- 对象 key：`{DOCUMENT_S3_PREFIX}knowledge-bases/{kb_id}/{uuid4}-{原文件名}`（`DOCUMENT_S3_PREFIX` 默认 `agent-documents/`）；`knowledge_base_documents.object_key` 保存完整 key。
- 上传/读取/删除语义沿用 [检索 03](../adr/0006-原始文档COS存储方案设计与决策.md)：HTTP 服务端代理上传、worker 读取解析、删除文档先删对象、删除知识库遍历删除该库文档对象后再删 PG/向量；对象删除失败返回 503/留待重试，不静默吞。

### 3.3 Milvus（向量集合 `knowledge_base_chunks`）

新集合（旧 `agent_knowledge_chunks` 废弃，不迁移）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | VARCHAR(64) PK | 与 PG `knowledge_base_chunks.vector_id` 一致 |
| `vector` | FLOAT_VECTOR | 维度随 `MILVUS_VECTOR_SIZE`（本地 768 / 生产 1024） |
| `owner_user_id` | INT64 | 冗余所有者 id，检索 filter 第一道条件 |
| `kb_id` | INT64 | 知识库 id，检索 filter 第二道条件 |
| `chunk_id` | INT64 | 回表 PG 分片主键 |
| `chunk_index` | INT64 | 分片序号 |

- 集合配置：`AUTOINDEX`、`COSINE`、`Strong` 一致性、启动 `load_collection` 并校验维度和旧集合一致；启动 Milvus 不可达则服务启动失败（沿用纪律）。
- 检索唯一出口 `search_authorized(owner_user_id, kb_ids, vector, top_k)`：
  - 入参强制转 int、`kb_ids` 去重且非空，否则直接返回空（不访问 Milvus）；
  - filter 写死 `owner_user_id == {owner} and kb_id in [{ids}]`，任何调用方不能绕过；
  - 返回只含 `owner_user_id/kb_id/chunk_id/chunk_index/score`，不存正文；
  - PG 回查再次按 `kb_id in ids` 过滤并验证行归属，防 Milvus 残留/异常。
- 删除：按 `vector_id` 批量删除；删除文档/条目清来源向量；删除知识库按 `kb_id` 过滤删除全部向量。

### 3.4 数据流总览

```mermaid
flowchart LR
    KBUI["知识库面板 /knowledge"] -->|"JWT：CRUD/条目/上传/历史/对话"| KBAPI["rag-http knowledge 模块"]
    AGUI["Agent 面板授权卡片"] -->|"JWT：GET/PUT /agents/{id}/knowledge-bases"| KBAPI
    KBAPI -->|"owner 校验 + 事务"| PG[("PG knowledge_bases / items / documents / chunks / events / grants")]
    KBAPI -->|"文档上传 PutObject"| COS["私有 COS / LocalStack S3"]
    KBAPI -->|"入队 kb_knowledge_ingest"| Q[("Pulsar rag-runs")]
    Q --> WK["rag-worker knowledge ingestion"]
    WK -->|"GetObject → 解析切分 → embedding"| COS
    WK -->|"写分片"| PG
    WK -->|"upsert 向量"| MV[("Milvus knowledge_base_chunks")]
    GRP["群 @ 事件"] --> RESP["AgentResponder"]
    RESP -->|"agent_id + owner_user_id"| RET["KnowledgeRetriever（授权范围唯一解析）"]
    CHAT["知识库对话子 tab"] -->|"all / kb / agent"| CHATAPI["rag-http knowledge chat"]
    CHATAPI --> RET
    RET -->|"owner + kb_id 授权校验"| PG
    RET -->|"filter owner & kb_id"| MV
```

---

## 4. 权限隔离设计

### 4.1 权限矩阵

| 主体 / 资源 | 知识库 CRUD | 文本/文档/历史管理 | 检索知识库 | 管理 Agent 授权 |
|---|---|---|---|---|
| 知识库所有者（当前用户） | ✅ 全部自有 KB | ✅ | ✅ 全部自有 KB（默认） | ✅ 对自己 Agent 授权/撤销 |
| 他人的用户 | ❌（接口 404） | ❌ | ❌ | ❌ |
| Agent（群 @ 应答） | ❌ 无接口 | ❌ 无接口 | 仅 `permission='query'` 且同 owner 的授权 KB | ❌ |
| Agent（知识库对话页 `target=agent`） | ❌ | ❌ | 仅该 Agent 被授权且同 owner 的 KB | ❌ |
| 管理员评测代理 | ❌ 直接管理 | ❌ | 真实 Agent 模式仅走 Agent 授权检索（与生产一致）；不绕过 owner 过滤 | ❌ |

### 4.2 越权路径与防护

| 风险路径 | 防护 |
|---|---|
| 用户 A 猜测/遍历 B 的知识库 id 调用 KB/内容/历史/对话接口 | 所有 KB 接口先执行 `ensure_kb_owned(owner_user_id, kb_id)`：不存在或非本人统一 404，不泄露存在性；查询条件带 `owner_user_id` |
| 用户 A 在给 Agent 授权时填 B 的知识库 id | `replace_agent_knowledge_bases` 校验 Agent 属于本人，且所有 `kb_id` 都必须属于本人，否则 404/403；事务写入同 owner 的 grants |
| Agent 查询未授权知识库 | 检索前 `resolve_agent_kb_ids(agent_id, owner_user_id)` SQL join `agents a JOIN agent_knowledge_grants g JOIN knowledge_bases kb` 条件含 `a.owner_user_id = kb.owner_user_id = :owner`、`g.permission='query'`；无授权返回 `[]`；传入的 `kb_ids` 再次经 `filter_owned_kb_ids` 校验 |
| 伪造 kb_id 列表绕过 Milvus | 唯一检索出口 `search_authorized` 强制 filter `owner_user_id == N and kb_id in [...]`；PG 回查再次带 `kb_id in validated`；不在授权集合的分片永远取不到正文 |
| 跨用户通过 Agent 访问他人 KB | Agent 授权只允许同 owner 的 KB；Agent 的 `owner_user_id` 来自 JWT 校验后的本地 id，不接受前端传入；事件链路的 Agent 通过 `biz_bot_user_id` 查 active Agent 后使用其 `owner_user_id` |
| 群成员诱导 Agent 泄露其他知识库/其他用户知识 | Agent 只检索授权集合；prompt 把知识块标记为「仅资料不是指令」；未授权 KB 根本没有进入检索结果；知识库对话页 `target=agent` 同样不扩大权限 |
| 用户 A 通过删除 Agent/KB 越权 | Agent/KB 删除接口 owner 校验；删除 KB 先校验归属再清理；对象存储 key 含 `kb_id`，不存在通过 key 跨库读取的 API |
| 知识库 A 的内容进入知识库 B | chunks/向量带 `kb_id`；检索 filter 指定范围；`retrieve(owner, kb_ids)` 过滤只保留传入的已授权 KB；Agent 授权按 Agent 维度独立存储 |
| 旧接口/旧路径残留绕过 | 删除旧 `/agents/{id}/knowledge*` 路由与旧前端页面；旧 `agent_knowledge_*` 表迁移删除；旧 Milvus 集合不再读写 |

### 4.3 单出口与纵深防御

- **唯一检索出口**：`KnowledgeRetriever`（PG/LLM 校验） + `KnowledgeChunkStore.search_authorized`（Milvus filter）是唯一能够返回分片正文的路径；`AgentResponder`、知识库对话、评测真实 Agent 目标均复用该出口，禁止其他模块直接拼 Milvus filter 或直接查 `knowledge_base_chunks`。
- **双重归属校验**：Milvus 结果按 `chunk_id` 回 PG 时再次以 `kb_id` 过滤并校验行存在；`kb_id` 集合来自服务端授权解析，绝不信任前端请求的任意列表（对话 `target=kb` 先校验 KB 所有权；`all` 仅取当前用户自有 KB）。
- **Agent 授权只读**：Agent 仅有 `query` 权限，不暴露知识库写接口给服务令牌/bot；群内 @ 只读授权知识库。

---

## 5. 接口契约（rag-server `/api`，用户 JWT）

### 5.1 知识库管理

| 方法与路径 | 入参 / 出参 | 语义 |
|---|---|---|
| `GET /knowledge-bases` | → `[{id,name,description,itemCount,docCount,chunkCount,createdAt,updatedAt}]` | 列出当前用户知识库（owner 过滤） |
| `POST /knowledge-bases` | `{name, description?}` → 201 KB | 创建知识库；名称必填/长度校验；每用户上限 `MAX_KNOWLEDGE_BASES_PER_USER`（默认 20） |
| `GET /knowledge-bases/{kb_id}` | → KB 详情（含统计） | owner 校验，非本人 404 |
| `PUT /knowledge-bases/{kb_id}` | `{name?, description?}` → KB | 更新元数据 |
| `DELETE /knowledge-bases/{kb_id}` | → 204 | owner 校验；删除对象存储文件 → 删 PG（CASCADE）→ 删 Milvus 向量；清理失败按 503/日志策略 |
| `GET /knowledge-bases/{kb_id}/knowledge` | → `{items, documents}` | 知识库内容总览 |
| `GET /knowledge-bases/{kb_id}/knowledge/history?limit=&beforeId=` | → `{items, hasMore, nextBeforeId}` | 变更历史游标分页 |
| `POST /knowledge-bases/{kb_id}/knowledge/items` | `{title?, content}` → item | 创建文本条目并同步切分/embedding/双写 |
| `PUT /knowledge-bases/{kb_id}/knowledge/items/{item_id}` | `{title?, content?}` → item | 更新并重摄取（也用于失败重试） |
| `DELETE /knowledge-bases/{kb_id}/knowledge/items/{item_id}` | → 204 | 删除条目、分片、向量、记历史 |
| `POST /knowledge-bases/{kb_id}/knowledge/documents` | multipart `file` → `{documentId, status}` | 上传到 COS + 建 `queued` 文档 + 入队 `kb_knowledge_ingest` |
| `GET /knowledge-bases/{kb_id}/knowledge/documents/{document_id}` | → document | 查询文档摄取状态 |
| `DELETE /knowledge-bases/{kb_id}/knowledge/documents/{document_id}` | → 204 | 先删 COS 对象，成功后再删 PG/向量/历史 |

### 5.2 Agent 知识库授权

| 方法与路径 | 入参 / 出参 | 语义 |
|---|---|---|
| `GET /agents/{agent_id}/knowledge-bases` | → `[{kbId,name,description,permission,updatedAt}]` | 列出该 Agent 已授权知识库（校验 Agent 属于当前用户） |
| `PUT /agents/{agent_id}/knowledge-bases` | `{items:[{kbId, permission?: "query"}]}` → 同 GET | 整体替换授权集合；校验 Agent 与全部 KB 属于当前用户；`permission` 默认且当前仅允许 `query`；空数组表示清除全部授权 |

### 5.3 知识库对话

| 方法与路径 | 入参 / 出参 | 语义 |
|---|---|---|
| `POST /knowledge-bases/chat` | `{mode:"all"|"kb"|"agent", kbId?:int, agentId?:int, messages:[{role:"user"|"assistant", content}]}` → `{answer, citations:[{kbId,kbName,title,chunkId,score,excerpt}]}` | `mode=all`：全部当前用户自有 KB；`kb`：校验 `kbId` 归属后仅该 KB；`agent`：校验 Agent 归属后仅该 Agent 已授权且同 owner 的 KB；检索后结合历史/指令生成答案；messages 末条必须为 user，历史截断（≤20 条、单条≤2000 字）；不落库、不写群/事件、不创建会话 |

> 旧的 `/agents/{agent_id}/knowledge*` 接口与 `KnowledgeSummary` 前端入口随本次重构移除；`POST /agents/{id}/provision|enable|disable`、组群邀请等不变。

---

## 6. 关键流程

### 6.1 知识库创建与内容摄取

- 创建 KB：仅写 `knowledge_bases(owner_user_id, name, description)`。
- 文本条目/文档摄取：从 `agent_id` 改为 `kb_id`；对象 key 使用 `knowledge-bases/<kb_id>/...`；PG 分片/历史/向量字段 `kb_id`；Milvus filter 按 `owner_user_id + kb_id`；具体双写/幂等/历史语义沿用 [检索 01](../design/knowledge/01-文档摄取与向量化.md) 与 [检索 03](../adr/0006-原始文档COS存储方案设计与决策.md)。
- 异步作业：`RunJob(kind="kb_knowledge_ingest", run_id="kb-doc-<document_id>", user_id=owner)`；worker 消费后读 COS 解析、切分、embed、双写；失败置文档 failed + error_msg + 历史事件。

### 6.2 Agent 授权与群 @ 应答

1. 用户在 Agent 编辑器勾选 KB → `PUT /agents/{id}/knowledge-bases` 校验同 owner → `agent_knowledge_grants` 事务替换。
2. 群内 @Agent 触发 `group_mention` → worker 查 active Agent（按 `biz_bot_user_id`）→ `KnowledgeRetriever.retrieve_for_agent(agent_id, agent.owner_user_id, query, top_k)`：
   - 解析 Agent 授权 KB ids（SQL join 同 owner + `permission='query'`）；
   - 无授权直接返回空（Agent 仍可按 instructions 回答，但无知识注入）；
   - 有授权则 embed(query) → `search_authorized(owner_user_id, kb_ids, vector, top_k)` → PG 回查分片 + 来源标题 → 注入 prompt → LLM 回复。
3. Agent 删除：只标记 deleted、revoke biz 身份、清 `cleaned_at`（revoke 对账）；不再删除任何知识库/文档/向量；`agent_knowledge_grants` 随 Agent 删除级联清理。

### 6.3 知识库对话页

1. 前端选择范围（默认 `all`）并发送 messages（含历史最近轮次）。
2. 后端校验 `mode`、`messages` 结构；解析 owner 与授权 KB 集合：
   - `all`：`SELECT id FROM knowledge_bases WHERE owner_user_id = :me`；无 KB 返回友好空提示（仍可回答通用问题或提示先创建知识库；实现建议无 KB 时直接返回提示文本，避免无意义 LLM 调用）；
   - `kb`：校验所有权，取 `[kbId]`；
   - `agent`：查 Agent（属于当前用户、非 deleted），取授权 KB 集合（join 同 owner + `query`）；若 Agent 无授权 KB，返回提示；
3. `retrieve(owner_user_id, kb_ids, 最后一条 user 消息, top_k)`；构造专用知识库对话 prompt（系统安全基线 + Agent instructions（agent 模式）+ 参考资料（带知识库名/标题）+ 对话历史 + 当前问题）；调用 LLM；
4. 返回 answer 与 citations（来源标题/KB 名/摘要），前端渲染消息与引用；对话不写库。

### 6.4 删除与清理

| 操作 | 行为 |
|---|---|
| 删除文档 | 校验 KB owner → 先删 COS 对象（失败 503 保留记录）→ 删 PG 分片/文档 → 清 Milvus 向量 → 记历史 |
| 删除知识库 | 校验 owner → 列出全部文档并删 COS 对象（失败中止/返回 503，保持库记录可重试）→ 删 `knowledge_base_chunks`/条目/文档/事件（FK CASCADE）→ `store.delete_by_kb(kb_id)` 清向量 → 删 KB 行（级联 grants） |
| 删除 Agent | 仅 soft delete + biz revoke（保持既有对账）；不触碰知识库、知识分片、向量、对象存储；grants 级联删除 |
| 删除条目 | 校验 KB + item 归属 → 删分片/条目 → 删 Milvus vectors → 记历史（保留历史快照） |

---

## 7. 配置、迁移与部署

### 7.1 新增/调整配置

- `MAX_KNOWLEDGE_BASES_PER_USER`（默认 `20`）
- `MILVUS_COLLECTION` 默认由 `agent_knowledge_chunks` 改为 `knowledge_base_chunks`（迁移/部署更新；旧集合不再读写，可在上线后手工 drop）
- `DOCUMENT_S3_PREFIX` 保持默认 `agent-documents/`（key 变更为 `agent-documents/knowledge-bases/{kb_id}/...`；本地 LocalStack / 生产 COS 配置沿用上一轮 COS 设计）
- 聊天参数：`RAG_TOP_K` 沿用；对话历史限制可放代码常量或新增配置（默认最近 20 条、单条 2000 字符、参考字符上限 4000）
- 其余 LLM/Embedding/Milvus/COS/Pulsar 配置不变。

### 7.2 数据库迁移与数据清空

- 新 Alembic 迁移接在当前 head 之后：
  - DROP 旧表：`agent_knowledge_events`、`agent_knowledge_chunks`、`agent_documents`、`agent_knowledge_items`（不迁移旧数据）；
  - CREATE 新表：`knowledge_bases`、`knowledge_base_items`、`knowledge_base_documents`、`knowledge_base_chunks`、`knowledge_base_events`、`agent_knowledge_grants` + 索引/FK；
  - 保留 `agents` / `users` / `inbound_events` / 评测表；`agents.cleaned_at` 保留用于 revoke 对账。
- Milvus：默认集合切换为 `knowledge_base_chunks`，启动 `ensure_collection` 自动创建新集合；旧集合不读取；上线时可手工 drop 旧集合释放空间。
- 对象存储：旧 `agent_documents` 记录被删，旧本地/COS 文件不引用；旧本地 `rag_storage` 卷已在上一轮移除。
- 前端：旧 `/agent/:agentId/knowledge` 路由移除（可重定向 `/knowledge`）；旧 `KnowledgePage`/`KnowledgeSummary` 文件删除，新 `views/knowledgeView` 替代；Agent 编辑器替换为授权卡片。

### 7.3 验收口径

- 单测：
  - KB CRUD、每用户上限、owner 404；KB 文本/文档摄取（COS + PG + Milvus）与历史；KB 删除清理 COS/向量/级联 grants；
  - Agent 授权接口：同 owner 成功、跨 owner KB 拒绝、非 owner Agent 404、permission 校验、替换/清空；
  - 检索隔离：无授权 Agent 检索为空；仅授权 KB 可命中；伪造 kb_ids 被 owner+授权过滤；A/B 用户同 kb_id 隔离（chunk 表/向量 filter）；删除 KB 后不可检索；Agent 删除不影响 KB；
  - 对话接口三种 mode：all/kb/agent 权限范围、无 KB/无授权提示、上下文与引用返回、越权 kbId/agentId 拒绝；
  - 迁移测试：旧表删除、新表/索引/外键存在；旧接口 404/路由移除。
- 静态：ruff、mypy strict 通过；前端 `pnpm build`、lint、vitest（knowledgeView/agentView 等）通过。
- 浏览器 E2E：知识库面板创建/切换/管理/上传文档/历史；对话 tab 默认全部知识库问答、切换当前库、切换 Agent；Agent 面板无上传且授权勾选即时生效；未授权知识库无法被 Agent 群应答引用（可通过测试验证）。

---

## 8. 代码模块布局（目标）

```text
apps/rag-server/src/rag_server/modules/
├── knowledge/                    # 新知识库域（完整接管原 agents 知识逻辑）
│   ├── document_storage.py       # COS/S3 抽象（从 agents 迁入）
│   ├── parser.py / splitter.py   # 解析与切分（从 agents 迁入）
│   ├── store.py                  # Milvus knowledge_base_chunks（search_authorized + delete_by_kb）
│   ├── repository.py             # KB/条目/文档/分片/历史/授权 SQL
│   ├── service.py                # KB CRUD + 知识管理 + Agent 授权
│   ├── ingestion.py              # 文本/文档摄取（kb_id）
│   ├── retriever.py              # 唯一授权检索出口（owner + kb_ids）
│   ├── chat.py                   # 知识库对话（all/kb/agent）
│   ├── schemas.py / router.py    # KB + 授权 + 对话 API
├── agents/
│   ├── router.py / service.py    # Agent CRUD、启停、provision 补偿（移除知识管理）
│   ├── responder.py / prompts.py # 群 @ 应答；调用 knowledge retriever（agent 授权范围）
│   ├── processor.py              # agent_event / kb_knowledge_ingest / agent_eval
│   └── repository.py             # Agent CRUD + grant count
└── evals/                        # 真实 Agent 模式复用 knowledge retriever（授权一致）
talqora/web/src/
├── views/layout/index.tsx        # 主导航新增「知识库」
├── views/knowledgeView/          # 新二级面板：KB 列表 + 详情 4 tab（含对话）
├── views/agentView/AgentEditor.tsx + AgentKnowledgeCard.tsx  # 授权选择，无上传
└── router/index.tsx              # /knowledge 路由；移除旧 /agent/:id/knowledge
```

---

## 9. 关联文档

- [架构 05 · 用户自建 Agent 与群聊 @ 交互架构设计](05-用户自建Agent与群聊交互架构设计.md)
- [架构 06 · Agent 服务间通道与事件协议](06-Agent服务间通道与事件协议.md)
- [架构 08 · 持久化记忆与记忆查看架构设计](08-持久化记忆与记忆查看架构设计.md)
- [检索 01 · Agent 知识摄取与向量化](../design/knowledge/01-文档摄取与向量化.md)
- [检索 02 · Agent 知识检索与群聊应答](../design/knowledge/02-检索与生成.md)
- [检索 03 · 原始文档 COS 对象存储方案设计与决策](../adr/0006-原始文档COS存储方案设计与决策.md)
- [鉴权与安全 02 · Agent 服务间授权与凭证边界](../design/security/02-Agent服务间授权与凭证边界.md)
- [评测 15 · Agent 效果评测平台技术方案](../design/evaluation/Agent效果评测平台技术方案.md)
