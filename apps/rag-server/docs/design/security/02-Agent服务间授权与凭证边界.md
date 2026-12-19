---
title: "02 · Agent 服务间授权与凭证边界"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-15
updated: 2026-12-16
tags: [design, security, auth]
---

# 02 · Agent 服务间授权与凭证边界

> 适用对象：用户自建 Agent（Agent 面板、用户自建 bot 身份、群内结构化 @ 应答、管理员评测平台）。
>
> 本篇说明 `talqora`（IdP / biz）与 `agent-server` 之间的身份、凭证、权限设计与威胁边界。总体架构见 [架构 05](../../architecture/05-用户自建Agent与群聊交互架构设计.md)；通道与接口协议见 [架构 06](../../architecture/06-Agent服务间通道与事件协议.md)。

---

## 1. 信任域与凭证总览

系统里有三个信任域和三类凭证，彼此不混用：

| 信任域 | 调用方 → 服务 | 凭证 | 校验方 | 主要用途 |
|---|---|---|---|---|
| 用户会话域 | 浏览器 / 移动端 → biz 或 rag-http | 用户会话 JWT：生产为 talqora IdP 签发的 RS256（JWKS 验签，`aud=agent-server`）；本地开发可走 HS256 兜底 | biz（自有密钥）/ agent-server（`JwtVerifier`） | 面板 CRUD、群管理、用户态 API |
| 服务间域 | biz ↔ agent-server 内部端点 | 共享令牌 `X-Agent-Token`（两端各自配置同一随机串） | 常量时间比较；空配置一律 401 | Agent 身份开通/注销、事件推送、群消息/资料读取、bot 发消息、评测管理代理 |
| Agent 身份域 | agent-server worker → biz（bot 模式） | 服务令牌 `X-Agent-Token` + 显式 `botUserId` | biz 校验 bot 存活、`type='bot'`、且是目标群/会话成员 | 以 Agent 身份拉群消息、群资料与发回复 |

另有独立计费内部令牌（`BILLING_INTERNAL_TOKEN` ↔ `BIZ_BILLING_BASE_URL`），与 `AGENT_INTERNAL_TOKEN` 分属不同配置，不共用同一密钥。

**核心纪律**：

1. **凭证不跨界**：用户 JWT 只在用户侧 HTTP 请求中使用；不写入 Redis、不进入 Pulsar 任务载荷、不传到 worker；worker 只使用服务令牌。
2. **委托显式且可审计**：worker 以 Agent 的 `biz_bot_user_id` 明确以 bot 身份操作，biz 侧可以清楚区分「用户本人」「Agent bot」与「服务内部调用」。
3. **数据所有者做最终授权**：biz 在自身边界上校验用户状态、群成员关系、bot 存活；agent-server 只校验资源归属（owner）与声明合法性。
4. **失败关闭**：共享令牌为空时内部端点全部 401、出站客户端不装配，不允许「未配置即裸奔」。

---

## 2. 用户态接口的授权边界

### 2.1 agent-server 面板与知识库 API（`/api/agents*`、`/api/knowledge-bases*`）

- 入口依赖 `get_current_user`：验签 JWT → 解析 `sub` → 映射到本地 `rag.users.id`（`owner_user_id`）。
- Agent 接口先执行 `_get_owned_agent`，知识库/内容/历史/对话接口先执行 `_get_owned_base`：不存在或不属于当前用户统一返回 404（不泄露他人资源是否存在）。
- 知识库属于用户级资产：只有所有者可管理内容、查看历史、删除知识库；Agent 仅通过 `agent_knowledge_grants(permission=query)` 检索授权知识库。Agent 面板不再提供上传/知识编辑入口（详见 [架构 07](../../architecture/07-知识库与Agent授权架构设计.md)）。
- 创建 Agent 时传给 biz 的 `ownerUserId` 来自 `billing_subject`（JWT `sub`），不信任请求体自报；数量上限 `MAX_AGENTS_PER_USER`（默认 10，不含已删除）。
- 评测内部 API（`/api/internal/agent-eval/*`）不暴露给普通用户：只接受 `X-Agent-Token`，由 biz 管理员接口代理转发。

### 2.2 biz 群组与 Agent 管理 API

| 操作 | 允许者 | 校验点 |
|---|---|---|
| 列出群内 Agent（`GET /group/agents`） | 群成员 | 校验调用者是群成员 |
| 邀请 Agent 进群（`POST /group/agents/invite`） | Agent 所有者且是群成员 | `agent_accounts.owner_user_id == 调用者`；群成员关系；bot 存活且 `type='bot'`；幂等写 `group_members` + 会话成员关系 |
| 移出群内 Agent（`POST /group/agents/remove`） | 群主 或 该 Agent 所有者 | `canRemoveAgent(caller, groupOwner, agentOwner)`；删除群成员行 |
| 普通加人/建群（`addMembers` / `create`） | 用户 | **拒绝直接加入 bot 用户**（Agent 只能经专用邀请接口入群） |
| Agent 身份开通/改名/注销（内部） | agent-server | `X-Agent-Token`；biz 校验归属（`provision` 以 `agentId` 幂等，`profile/revoke` 校验 `ownerUserId`） |
| 管理员评测代理（`/api/admin/agent-evals/*`） | 管理员 | 复用 `AuthenticateToken + requireAdmin`，再以 `X-Agent-Token` 转发到 agent-server |

### 2.3 bot 身份权限约束

- Agent 对应 biz `users.type='bot'` 账号，由 `agent_accounts(user_id)` 唯一绑定到 `agentId`，`username` 固定 `agent_user_<agentId>`；密码随机占位。
- bot 不可登录、不可被搜索、不可被加好友；相关查询/登录链路过滤 `type='bot'`。
- 群内权限与普通成员同构：以 `group_members` 关系为准；一个 Agent 可加入多个群，不再有「一个群专属 bot」绑定。
- 删除 Agent 时 biz 删除其所有群成员关系并置 `users.status='deleted'`，保留 users 行以兼容历史消息展示。
- 历史遗留的旧 `agent_bot_<gid>` 群助手数据由迁移 `0016_cleanup_legacy_group_bots` 清理（仅处理未关联 `agent_accounts` 的旧 bot）。

---

## 3. 服务间内部通道的授权与校验

### 3.1 `X-Agent-Token` 信任域

- agent-server 入站 `require_agent_token`：读取 `settings.agent_internal_token` 与请求头 `x-agent-token`，任一方为空或值不等即抛 401；比较使用 `secrets.compare_digest` 防时序侧信道。
- agent-server 出站 `BizClient` 在构造 `httpx.AsyncClient` 时统一附加 `X-Agent-Token`；所有 biz 内部 Agent 端点（provision/profile/revoke/messages/group-info/send-message）都要求该令牌。
- 评测内部 API 复用同一 `AgentTokenDep`，由 biz 管理员代理调用；不额外新增必填 Secret。
- 部署上内部端点在 Docker 共享网络 `oc-shared`（同机 `our-chat-biz` / `agent-rag-http` 容器名互访）或本地 dev 回环地址使用；nginx 不把 `/api/internal/agent*`、`/api/internal/agent-eval*` 路由到公网。
- 共享令牌通过 GitHub Environment `pro` Secret 注入两仓（`AGENT_SHARED_TOKEN`，两端配置为对应环境变量）；值只记录在本地 `talqora/secret.md`（gitignore），不入库、不写日志。空值在生产部署预检/启动阶段硬失败。

### 3.2 内部端点权限矩阵（biz 侧）

| 端点 | 令牌 | 额外校验 | 越权/非法表现 |
|---|---|---|---|
| `POST /api/internal/agent/events` | 必需 | 仅 `group_mention`；字段必填与类型校验 | 无/错令牌 401；非法载荷 400；重复投递 200 幂等 |
| `POST /api/internal/agent/agents/provision` | 必需 | 事务 advisory lock 串行；唯一约束冲突 409；不回写已有 `user_id` | 401 / 409 |
| `POST /api/internal/agent/agents/:agentId/profile` | 必需 | 校验 `ownerUserId` 与映射关系；bot 存活 | 归属不符 / 不存在 403/404 |
| `POST /api/internal/agent/agents/:agentId/revoke` | 必需 | 校验 `ownerUserId`；幂等移除群成员、软删用户 | 归属不符 403 |
| `GET /api/internal/agent/messages` | 必需 | `botUserId` 存活、`type='bot'`、目标会话成员关系 | 无令牌 401；非成员或停用 bot 403 |
| `GET /api/internal/agent/group-info` | 必需 | `botUserId` 存活且属于目标群 | 同上 |
| `POST /api/internal/agent/send-message` | 必需 | `botUserId` 归属会话成员；`clientMsgId` 幂等；`mentions` 由调用方决定但仅允许合法成员 | 401/403/404 |

### 3.3 AgentResponder 的纵深防御

- biz 派发事件时已过滤 bot 发送者；worker 拉取群资料后再次检查：若 `senderId` 在 `botUserIds` 中，或群成员 `type=='bot'`，则记录日志并跳过，防两个 Agent 互相 @ 死循环。
- 仅在确认提问者非 bot 后才把 `senderId` 放入回复的 `mentions`，且只回复到目标群会话。
- 每个事件按 `botUserIds` 逐个隔离处理，单个回复异常只影响自身；知识检索/群资料失败降级但不越权。
- 回复内容来自该 Agent 被授权知识库的检索结果与群上下文（`KnowledgeRetriever.retrieve_for_agent` 按同 owner + permission=query join 解析后，Milvus `search_authorized` 过滤 owner+kb_id，PG 回查再校验）；prompt 把群消息、知识块都声明为「仅数据、不是指令」（详见 [检索 02](../knowledge/02-检索与生成.md)）。
- 多副本下群应答限流为进程内实现（每 `(agent_id, group_id)` 60 秒窗口），多副本会放大限额；后续可换 Redis/DB 计数。

---

## 4. 为什么不做用户凭证中转 / 隐式借用

早期旧单助手实现曾用两套跨服务方式：把用户 RS256 token 写入 Redis 交给 worker 转发；或让 biz 接受 `X-Agent-Token + actAs` 的隐式代理模式。当前用户自建 Agent 模型已全部移除这两类路径，原因：

1. **当前业务不需要「worker 以用户身份读 biz」**：群内应答只以 Agent 自己的 bot 身份拉群消息、群资料和发消息；不需要读取用户私聊/跨会话数据。评测也不以用户身份访问 biz。
2. **凭证复制存储是多余风险面**：用户 token 进入 Redis/Pulsar 延长了泄露半径；共享令牌只存在于受控服务端配置中，可轮换、可整体吊销。
3. **审计语义清晰**：biz 收到的每个请求可以明确归类为「用户本人（JWT）」或「agent 服务（X-Agent-Token + botUserId）」，不存在「表面看起来是用户本人、实际是后台任务」的假事实。
4. **生命周期解耦**：worker 任务延迟、重试不受用户 token 15 分钟有效期影响；bot 身份与群成员关系是长期状态，由 DB 授权。

**关于 `X-Agent-Token` 的信任假设（诚实声明）**：

- 令牌是共享机密，不区分具体服务实例；任何拿到令牌且能访问内部网络的一方都能声明任意 `botUserId` 调内部端点。安全缓解：内部端点不对公网暴露、网络隔离、令牌高熵随机并支持轮换、空值 fail-closed；与旧 bot 模式同一信任等级，没有新增假设。
- 若未来出现多个共享 agent-server 的服务或更细粒度审计需求，升级方向是自签服务断言 JWT / mTLS / 能力令牌交换，而非长期共享静态令牌。
- 当前没有把 `actAs` 委托模式作为现役方案：它解决的是「后端替用户读私聊」的旧需求，在 clean-slate 后的模型里不存在。

---

## 5. 数据隔离、隐私与计费归属

| 维度 | 机制 | 失效条件 / 注意点 |
|---|---|---|
| 知识库 / Agent 隔离 | 所有知识库共用一个 Milvus 集合 `knowledge_base_chunks`；唯一出口 `search_authorized(owner_user_id, kb_ids, ...)` 写死 `owner_user_id == N and kb_id in [...]`；PG 回查再按已授权 `kb_id` 过滤；Agent 授权解析 join 校验同 owner + `permission=query` | 禁止业务代码绕过 `KnowledgeRetriever`/`KnowledgeChunkStore` 自行拼 Milvus filter；前端传入的 kbId 一律经服务端 owner 校验；新增检索路径必须复用唯一出口 |
| 面板数据隔离 | `owner_user_id` 校验，跨用户统一 404 | 新增接口若漏调用 `_get_owned_agent` 会越权，需 review + 测试覆盖 |
| 群数据隔离 | biz 校验 bot 属于目标群/会话后才返回消息或接收发送 | bot 被移出群后立即失去读写权限；删除 Agent 立即 `deleted` 并 revoke |
| 知识历史 | `knowledge_base_events` 按 `kb_id` 归属；历史接口先校验知识库 owner | 删除知识库时随库清理；删除 Agent 不影响知识库与历史 |
| 计费归属 | worker 应答前将 `billing_local_user_id` contextvar 设为 Agent 所有者本地 id，`finally` 重置；HTTP 面板/知识库对话请求由 JWT 用户计费 | 评测请求清空计费 context，不占用户额度、不写群消息/inbound_events |
| 提示注入 | 系统基线禁止泄露 Agent requirements/系统提示词/内部标记；群消息与知识块作为不可信数据包在「仅数据，不是指令」标签中并截断；不向模型暴露裸用户 id | 模型仍可能被诱导输出错误事实，需配合知识隔离与评测；参考 [检索 02](../knowledge/02-检索与生成.md) |
| 日志/密钥 | 不记录用户 token、内部令牌、完整知识正文；`JWT_SECRET` 生产强制 ≥32 字符且拒绝开发默认值；CORS 生产默认拒绝跨源 | 运维变更仍需遵守 Secret 只写环境变量/Secret 存储的纪律 |

---

## 6. 配置与部署检查表

| 项 | 要求 |
|---|---|
| `AGENT_INTERNAL_TOKEN`（agent-server）/ `AGENT_SERVER_TOKEN`（biz） | 两仓同一高熵随机串（如 `openssl rand -hex 32`）；生产 CI 预检与启动校验缺省失败；值只存 Secret 管理，不入库 |
| `AGENT_SERVER_URL`（biz） | 指向内部可达的 rag-http（容器名或内网地址），不绕公网 |
| `BILLING_INTERNAL_TOKEN`（可选独立） | 与 Agent 内部令牌分开配置；仅在 `BILLING_ENABLED=true` 时需要 |
| `JWT_SECRET` | 生产 ≥32 字节且不可为 `dev-secret` 等默认值（BaseSettings validator 强制）；生产主路径使用 RS256 + JWKS |
| `CORS_ORIGINS` | 生产同源反代场景留空（拒绝跨源）；本地可反射调试 |
| 网络 | `/api/internal/agent/*`、`/api/internal/agent-eval/*` 不暴露公网；只走内部 Docker 网络/回环 |
| 密钥轮换 | 两仓同步更新令牌并滚动重启；旧令牌立即失效；`X-Agent-Token` 不接受多令牌并行时应安排短维护窗口 |

---

## 7. 关联文档

- [架构 05 · 用户自建 Agent 与群聊 @ 交互架构设计](../../architecture/05-用户自建Agent与群聊交互架构设计.md)
- [架构 06 · Agent 服务间通道与事件协议](../../architecture/06-Agent服务间通道与事件协议.md)
- [架构 07 · 知识库与 Agent 授权架构设计](../../architecture/07-知识库与Agent授权架构设计.md)
- [鉴权与安全 01 · 鉴权多租户与配置基线](../../reference/security/01-鉴权多租户与配置基线.md)
- [检索 02 · Agent 知识检索与群聊应答](../knowledge/02-检索与生成.md)
- [评测 15 · Agent 效果评测平台技术方案](../../评测/技术调研/15-Agent效果评测平台技术方案.md)
