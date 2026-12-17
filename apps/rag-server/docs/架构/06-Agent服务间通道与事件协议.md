# 06 · Agent 服务间通道与事件协议

> 适用对象：当前用户自建 Agent（一个用户在 Agent 面板创建多个 Agent，每个 Agent 拥有 biz 侧 bot 身份，可被邀请进多个群，仅在群消息结构化 @ 时触发应答）。
>
> 本篇描述 `talqora/biz`（账号、群组、消息的权威方）与 `agent-server`（Agent 定义、知识、推理、计费上报的 AI 服务）之间的身份映射、接口契约、事件投递与补偿机制。总体架构见 [05 · 用户自建 Agent 与群聊 @ 交互架构设计](./05-用户自建Agent与群聊交互架构设计.md)；凭证与权限边界见 [鉴权与安全 02 · Agent 服务间授权与凭证边界](../鉴权与安全/02-Agent服务间授权与凭证边界.md)。

---

## 1. 设计目标与约束

| 目标 | 设计含义 |
|---|---|
| 两个系统不直接读对方数据库 | biz 拥有用户/群/消息；agent-server 拥有 Agent/知识库/向量；协作只经 HTTP 内部端点与事件。 |
| 服务信任域单一 | 两方向内部调用统一使用共享令牌 `X-Agent-Token`；业务用户态接口使用 JWT，不向 worker/内部存储传递用户凭证。 |
| 触发精确且不打扰 | 只有群消息的结构化 `mentions` 命中存活 `type='bot'` 用户才产生事件；普通消息、仅 @ 真人、正文里写 `@名字` 都不触发。 |
| 事件至少一次、处理幂等 | 事件按 `(serverMsgId, type)` 去重；回复按 `clientMsgId` 去重；知识摄取重跑前清场；跨服务双写靠重试与周期对账收敛。 |
| 不阻塞消息热路径 | biz 在消息落库后判定并异步派发事件，队列满可丢弃；事件只是「叫醒信号」，业务状态以数据库为准。 |
| 失败可收敛、不可用时先止损 | Agent 创建失败保持 `pending` 可重试；删除先用 `deleted` 立即停止应答，再做 revoke/清理并由对账补偿。 |

---

## 2. 组件与数据边界

```mermaid
flowchart LR
    subgraph BIZ["talqora / biz"]
        U["用户态接口：群组 / Agent 邀请"]
        M["消息落库与 bot 判定"]
        I["内部接口：provision / profile / revoke / messages / send-message / group-info"]
        E["事件派发器：group_mention"]
    end
    subgraph RAG["agent-server"]
        H["rag-http：面板 API + 内部 webhook"]
        Q[("Pulsar rag-runs")]
        W["rag-worker：应答 / 知识摄取 / 对账"]
        DB[("PostgreSQL rag schema")]
        MV[("Milvus knowledge_base_chunks")]
    end
    U --> I
    M --> E
    E -->|"X-Agent-Token"| H
    H -->|"幂等落库 + 入队"| DB
    H --> Q
    Q --> W
    W -->|"BotClient：X-Agent-Token"| I
    W --> DB
    W --> MV
```

| 数据 | 所在侧 | 说明 |
|---|---|---|
| 用户、群、群成员关系、消息、会话 | biz | IM 权威数据；Agent 的 bot 用户也在 `users` 中（`type='bot'`） |
| `agent_accounts(agent_id, user_id, owner_user_id)` | biz | Agent 身份映射表：`agent_id` 为 agent-server 主键，`user_id` 为 bot 用户，`owner_user_id` 为真人所有者；是 biz 判定 Agent 所有权与邀请权限的唯一依据 |
| `agent_bots` 旧表、`users.bot_group_id`、`user_agent_switches` | 已删除 | 旧单助手/群助手模型不再使用；Agent 可加入多个群，权限只看 `group_members` |
| `rag.agents` | agent-server | `id`、`owner_user_id`（本地 `rag.users.id`）、`biz_bot_user_id`（biz `users.id`）、`name/avatar/description/instructions`、`status`（`pending/active/disabled/deleted`）、`cleaned_at` |
| `rag.knowledge_bases` / `knowledge_base_*` / `agent_knowledge_grants` | agent-server | 用户级知识库、条目、文档、分片正文、变更历史；Agent 授权关系（见架构 07） |
| Milvus `knowledge_base_chunks` | agent-server | 仅存向量与 `owner_user_id/kb_id/chunk_id/chunk_index` 标量字段；按 owner + 授权 `kb_id` 集合过滤 |

### 2.1 身份键与映射纪律

| 键 | 所在侧 | 用途 |
|---|---|---|
| `agent_id` | agent-server | Agent 定义主键；知识、事件、对账、biz 映射键 |
| `biz_bot_user_id` | biz `users.id` | Agent 的 IM 身份（入群、@、发消息、事件中的 `botUserIds`）；与 `agent_accounts.user_id` 双向锚定 |
| `owner_user_id`（本地） | agent-server `rag.users.id` | 面板归属校验（非本人 404）、计费归属、知识归属 |
| `owner_user_id`（biz） | biz `users.id` | 邀请/移除权限与 `agent_accounts` 归属判定 |
| `billing_subject` | agent-server HTTP contextvar | 面板请求中由 RS256 用户 token 的 `sub` 得到，是调用 biz 时代表用户的 biz id；不接受前端直接传入 |

规则：

- agent-server 自己的表只写本地 user id；调用 biz 一律使用 biz id（HTTP 从 `billing_subject` 取；worker 无 JWT 上下文，需要时通过 `user_store.find_subject_by_id` / `federated` 反查）。
- 事件载荷里的 `senderId`、`botUserIds`、群成员 `userId` 全是 biz 侧 id，不拿它们直接查本地表。
- Agent 创建时的 `ownerUserId` 传给 biz provision，来源是 `billing_subject` 而非请求体。

---

## 3. 接口契约

### 3.1 biz → agent-server（入站，`X-Agent-Token`）

| 方法与路径 | 请求要点 | 语义 |
|---|---|---|
| `POST /api/internal/agent/events` | `type` 仅允许 `group_mention`；`serverMsgId`、`conversationId`、`seq`、`senderId`、`groupId?`、`botUserIds[]`、`content?`、`msgType?`、`timestamp`（unix 秒） | 校验必填字段（`serverMsgId>0 && conversationId!="" && botUserIds` 非空），否则 400。`INSERT ... ON CONFLICT (server_msg_id, event_type) DO NOTHING RETURNING id` 幂等落库 `inbound_events`；仅首次新建时入队 `agent_event`；重复投递返回 200 且不重复入队。 |

`AgentEventReq` 以 `extra="ignore"` 接收 biz 线格式（camelCase）；`payload` 原样存入 `inbound_events.payload`，不二次建模消息结构。事件 `content` 在 biz 侧截断为 2000 个 Unicode 字符（rune 安全），用于响应检索 query 与上下文。

### 3.2 agent-server → biz（出站内部接口，`X-Agent-Token`）

| 方法与路径 | 请求要点 | biz 侧校验 |
|---|---|---|
| `POST /api/internal/agent/agents/provision` | `agentId`、`ownerUserId`、`name`、可选 `avatar` | 事务内 `pg_advisory_xact_lock(agentId)` 串行化；创建/复用 `agent_accounts` 与 `type='bot'` 用户（不可登录/搜索/加好友）；按 `agentId` 幂等，冲突不改绑 `user_id`；返回 `botUserId`/`username` |
| `POST /api/internal/agent/agents/{agentId}/profile` | `name?`、`avatar?`（`avatar=""` 表示清空） | 校验归属与 bot 存活；同步 `users.nickname/avatar` 及已入群成员显示名 |
| `POST /api/internal/agent/agents/{agentId}/revoke` | `agentId`、`ownerUserId` | 校验归属；删除该 bot 在所有群的 `group_members`、`users.status='deleted'`、发 `groupMembersChanged`；保留 `users` 行兼容历史消息 |
| `GET /api/internal/agent/messages` | query：`conversationId`、`limit`、`beforeSeq`、`botUserId` | 校验 bot 存活且是目标会话成员；返回 `{data, hasMore, beforeSeq}`（升序最近一页） |
| `GET /api/internal/agent/group-info` | query：`groupId`、`botUserId` | 校验 bot 存活且是该群成员；返回群名与成员简卡（`userId/nickname/username/type` 等） |
| `POST /api/internal/agent/send-message` | `botUserId`、`conversationId`、`clientMsgId`、`content`、`type`、`mentions[]`、`extra{}` | 校验 bot 是目标会话成员；复用消息落库与广播链路；`clientMsgId` 幂等，重复返回 `deduped=true` |

> 上游网关/nginx 不对外暴露 `/api/internal/agent/*`；内部端点仅走内网/共享 Docker 网络 `oc-shared`。`X-Agent-Token` 为空时入站端点一律 401（fail-closed）。

### 3.3 biz 用户态接口（Agent 群管理）

| 方法与路径 | 鉴权 | 规则 |
|---|---|---|
| `POST /group/agents/invite` | 用户会话 JWT | 调用者必须是群成员且是该 Agent 所有者（`agent_accounts.owner_user_id`）；Agent bot 必须存活；幂等写 `group_members` 与会话成员关系（`ON CONFLICT DO NOTHING`）；重复邀请不产生重复成员 |
| `POST /group/agents/remove` | 用户会话 JWT | 调用者必须是群主或该 Agent 所有者（`canRemoveAgent`）；删除 `group_members` 行；失败返回 403/404 |
| `GET /group/agents?groupId=` | 用户会话 JWT | 仅群成员可查看；返回群内 Agent 列表（含 `ownerUserId` 等，供前端判断可移出） |
| `GET /group/info` | 用户会话 JWT | 群成员条目返回 `type`（`user`/`bot`）与 `agentId`，前端据此识别多 Agent |
| `POST /group/addMembers` / `POST /group/create` | 用户会话 JWT | 拒绝直接添加 bot 用户（Agent 只能经邀请接口入群） |

---

## 4. 关键流程

### 4.1 创建 Agent 与身份开通（双写补偿）

```mermaid
sequenceDiagram
    participant U as 用户前端
    participant R as rag-http
    participant DB as PostgreSQL
    participant B as biz
    U->>R: POST /api/agents（JWT）
    R->>DB: INSERT agents(status=pending)
    R->>B: POST /api/internal/agent/agents/provision（X-Agent-Token）
    alt 成功
        B-->>R: {botUserId, username}
        R->>DB: UPDATE agents SET biz_bot_user_id, status=active
    else 失败
        B-->>R: 错误 / 超时
        R-->>U: 502 可重试错误（Agent 保持 pending）
        Note over R,DB: 手动 POST /api/agents/{id}/provision 重试<br/>或 worker 周期对账 reconcile_pending_agents 自动补开通
    end
```

- 改名/改头像先更新 `agents`，再同步 biz profile；失败只记日志，由对账/下次修改补齐（允许短暂不一致）。
- `reconcile_pending_agents()` 周期扫描 `status=pending` 的 Agent 重试 provision；`reconcile_deleted_agents()` 扫描 `status=deleted AND cleaned_at IS NULL` 的 Agent 重试 biz revoke，成功后写 `cleaned_at=now()`；Agent 删除**不触碰知识库**（知识库为用户资产，`agent_knowledge_grants` 随 Agent 级联删除）。
- 对账循环由 `rag-worker` 后台任务按 `AGENT_RECONCILE_INTERVAL_SECONDS`（默认 60 秒）运行，启动时先跑一次。当前未加跨副本分布式锁，多副本时需后续用 DB/Redis 锁收敛。

### 4.2 群内 @ 触发与事件流转

```mermaid
sequenceDiagram
    participant M as 群成员
    participant B as biz
    participant H as rag-http
    participant DB as PostgreSQL
    participant P as Pulsar
    participant W as rag-worker
    M->>B: 发送群消息，mentions 包含 Agent bot
    B->>B: DispatchAgentEvents 判定（群聊、发送者非 bot、结构化 mentions 命中 bot）
    B-->>H: 异步 POST /api/internal/agent/events（X-Agent-Token）
    H->>H: 校验令牌与 type=group_mention
    H->>DB: inbound_events 唯一键 (serverMsgId,type) 幂等落库
    alt 首次新建
        H->>P: RunJob(run_id=agent-event-<id>, kind=agent_event)
    end
    H-->>B: 200 {success:true}
    P->>W: 消费 agent_event
    W->>DB: 加载事件（status=processed 则跳过）
    W->>W: AgentResponder 处理（见检索 02）
    W->>DB: best-effort 标记 processed
```

**biz 侧派发设计**：

- 判定点放在消息持久化之后的外围调用点（用户上行 `handleUplink` 与机器发消息 `PersistAndBroadcastMessage` 两条链路），不进入消息热路径内部；线上消息写入仍保持原有单条 INSERT/并发模型。
- `DispatchAgentEvents` 只处理群消息；发送者 `type='bot'` 时直接不派发（防 Agent 互触发死循环）；`mentions` 中筛选存活（`status <> 'deleted'`）的 `type='bot'` 用户，非空才产生 `group_mention`。
- 入队为内存队列（容量 4096），**非阻塞**；后台 worker 以超时 5 秒、指数退避重试推送；队列满直接丢弃。事件是叫醒信号，不保证不丢，但保证重复投递时 agent-server 幂等。
- 事件只产生 `group_mention` 一种；普通消息、仅 @ 真人、正文中手打 `@名字` 都不会产生事件。

**agent-server 侧落库与消费**：

- `inbound_events` 唯一键 `(server_msg_id, event_type)`；webhook 先做令牌校验、字段校验（`group_mention` 必填）和幂等落库，成功新建才入队 `agent_event`。丢弃查询 `ON CONFLICT DO NOTHING RETURNING id` 并回查既有行 id，返回 200。
- `RunJob` 的 `run_id=agent-event-<inbound_events.id>` 没有 runs 表记录，`RunProcessor` 按 `kind` 在查 runs 表前短路分派；加载事件时若 `status=processed` 直接跳过（重投幂等闸）。
- worker 处理无论成功/异常都在 `finally` 中 best-effort 标记 `processed`，避免毒事件永久卡在 `received`；`AgentResponder` 内单 bot 异常隔离，回复失败静默。

### 4.3 群内 @ 应答编排

应答在 `rag-worker` 内完成，详细设计见 [检索 02 · Agent 知识检索与群聊应答](../检索/02-检索与生成.md)：

1. 按事件 `botUserIds` 逐个处理（单消息可同时 @ 多个 Agent，各自独立）。
2. 通过 `biz_bot_user_id` 查 `status=active` 的 Agent；停用/删除/未开通跳过。
3. 按 `(agent_id, group_id)` 做 60 秒滑动窗口限流（默认每分钟 3 次；进程内实现）。
4. 以 bot 身份拉群消息（默认 20 条）与群资料；校验提问者不是 bot（纵深防御，防互触发）。
5. 用触发消息内容执行 `KnowledgeRetriever.retrieve_for_agent(agent_id, agent.owner_user_id, query, top_k)`：仅检索该 Agent 已授权（`permission=query`）且同 owner 的知识库；无授权直接为空；检索失败降级为空继续应答。
6. 拼装 prompt（Agent instructions + 安全基线 + 参考资料 + 群消息原文），调用 LLM；计费 contextvar 设为 Agent 所有者本地 user id。
7. 回复去空、超长截断（默认 500 字符），以 bot 身份发送，`clientMsgId=agent-reply-<serverMsgId>-<botUserId>` 幂等，`mentions` 只带真人提问者。

### 4.4 删除 Agent（只止损身份，不删知识库）

1. `DELETE /api/agents/{agent_id}` 将 `status` 置为 `deleted`（立即退出 active 查询，群内 @ 不再应答）。
2. 调 biz revoke：删除该 bot 在所有群的 `group_members`、`users.status='deleted'`、推送 `groupMembersChanged`。
3. `agent_knowledge_grants` 随 Agent 行级联删除；**不删除任何知识库、文本/文档、分片、向量或历史**（知识库归属用户，由用户在知识库面板独立删除）。
4. revoke 成功写 `cleaned_at=now()`；失败保留 `cleaned_at IS NULL`，进入 `reconcile_deleted_agents()` 周期重试。

---

## 5. 幂等、故障与限制

| 场景 | 机制 | 保证 / 限制 |
|---|---|---|
| 事件重复投递 | DB 唯一键 `(server_msg_id, event_type)`；仅首次入队 | 重复 webhook 返回 200 不重复处理；`inbound_events` 是处理闸 |
| 事件重投/worker 重启 | 加载时 `status=processed` 跳过；回复 `clientMsgId` 幂等 | 回复最多产生一条；事件处理异常也标 processed，不自动重试（事件视为叫醒信号） |
| biz 推送失败或队列满 | biz 后台指数退避重试（单次超时 5s）；队列满直接丢弃 | **可能丢失事件**，没有 Outbox/持久化事件队列；后续若需强保证需引入 biz outbox 或对账补偿 |
| Agent 创建双写失败 | 保持 `pending` + 手动重试端点 + 周期对账 | 最终收敛；对账无分布式锁，多副本会重复尝试但 biz provision 幂等 |
| 删除清理中途失败 | `status=deleted` 先止损，`cleaned_at IS NULL` 待对账 | 群内先不可用，清理最终一致 |
| 多副本限流 | 每进程内存滑动窗口 | 多 worker 副本时每群限流放大 N 倍；生产多副本需换 Redis/DB 计数 |
| 外部依赖异常 | 知识检索/群资料拉取失败降级；LLM/发送异常单 bot 隔离并静默 | 不阻塞同消息其他 bot，不向群发错误消息；错误仅日志 |
| 跨服务 id 误用 | 统一映射纪律（本地 id vs biz id） | 违反会导致静默查空/错人；关键路径有测试覆盖，但新增接口需遵循同一约定 |

---

## 6. 配置项

| 侧 | 配置 | 作用 |
|---|---|---|
| agent-server | `BIZ_BASE_URL` | biz HTTP 地址；为空时不装配 `BizClient`，事件处理跳过应答 |
| agent-server | `AGENT_INTERNAL_TOKEN` | 内部共享令牌；入站/出站均用 `X-Agent-Token`；为空时入站 401、不装配出站能力 |
| agent-server | `AGENT_RECONCILE_INTERVAL_SECONDS` | 周期对账间隔（默认 60s） |
| agent-server | `GROUP_AGENT_CONTEXT_LIMIT` / `GROUP_AGENT_CONTEXT_MAX_CHARS` / `GROUP_AGENT_KNOWLEDGE_MAX_CHARS` / `GROUP_AGENT_REPLY_MAX_CHARS` | 群上下文条数/截断上限、知识注入上限、回复长度上限 |
| agent-server | `GROUP_AGENT_RATE_LIMIT_PER_MIN` | 每 `(agent, 群)` 每分钟应答上限（默认 3） |
| agent-server | `BILLING_ENABLED` / `BIZ_BILLING_BASE_URL` / `BILLING_INTERNAL_TOKEN` | 计费上报与额度查询（独立于 agent 内部令牌） |
| biz | `AGENT_SERVER_URL`、`AGENT_SERVER_TOKEN` | 事件推送与内部调用目标及共享令牌（与 `AGENT_INTERNAL_TOKEN` 同值） |

---

## 7. 关联文档

- [05 · 用户自建 Agent 与群聊 @ 交互架构设计](./05-用户自建Agent与群聊交互架构设计.md)
- [鉴权与安全 02 · Agent 服务间授权与凭证边界](../鉴权与安全/02-Agent服务间授权与凭证边界.md)
- [架构 07 · 知识库与 Agent 授权架构设计](./07-知识库与Agent授权架构设计.md)
- [检索 01 · 知识库知识摄取与向量化](../检索/01-文档摄取与向量化.md)
- [检索 02 · 知识库检索与群聊应答](../检索/02-检索与生成.md)
- [评测 15 · Agent 效果评测平台技术方案](../评测/15-Agent效果评测平台技术方案.md)
- [架构 01 · 整体架构与请求链路](./01-整体架构与请求链路.md)

## 附：源码索引

- `apps/rag-server/src/rag_server/modules/bridge/router.py`（入站端点、`X-Agent-Token` 常量时间校验、事件载荷解析与幂等）
- `apps/rag-server/src/rag_server/modules/bridge/service.py`（`InboundEventService.record_event`）
- `apps/rag-server/src/rag_server/modules/bridge/client.py`（`BizClient` 出站方法）
- `apps/rag-server/src/rag_server/modules/agents/service.py`（创建/删除/对账；知识库管理在 modules/knowledge）
- `apps/rag-server/src/rag_server/modules/agents/processor.py`（worker 分派与事件/文档任务处理）
- `apps/rag-server/src/rag_server/modules/agents/responder.py`（群聊 @ 应答编排）
- `talqora/biz/internal/service/agent.go`（事件判定与异步派发）
- `talqora/biz/internal/api/agent_routes.go`、`talqora/biz/internal/api/group_routes.go`（内部/用户端点）
