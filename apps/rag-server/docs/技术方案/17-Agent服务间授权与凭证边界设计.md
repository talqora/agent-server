# 17 Agent 服务间授权与凭证边界设计

> 背景:修复「chat_history 在 agent path 失败」时引入的 Redis 凭证中转方案,经评审认为其权责边界不合理。本篇分析问题本质、给出替代架构与迁移路径,并沉淀为 ADR。
>
> 关联文档:[05 鉴权多租户与配置基线](./05-鉴权多租户与配置基线.md)(本服务验签体系)、[14 S1 底座](./14-Agent深度融合S1底座实施记录.md)(内部端点契约)、talqora 侧《身份校验/agent-token RS256 跨服务令牌》。

## 0. TL;DR

- 现状方案把**用户 RS256 token 原文**写入 Redis、由 worker 转发给 biz。这违反了微服务凭证边界的三条纪律:**凭证不跨界、委托必须显式、凭证生命周期与服务生命周期对齐**。
- 替代方案(推荐):**服务委托(On-Behalf-Of)**——worker 以 agent-server 的**服务身份**(复用现有 `X-Agent-Token` 信任域)调 biz,显式声明 `actAs=<bizUserId>` 代理的用户;biz 校验服务身份 + 声明用户合法 + 会话成员,数据层授权不变。
- 顺带统一修复同构问题:批量聊天索引的后台任务同样依赖用户 token 的 15 分钟时效,委托模式一并解决。
- 不改信任模型:agent-server 本就拥有验签用户 token 的能力,委托只是把「持有用户凭证」替换为「证明已鉴权 + 声明身份」,信任等级不升不降。

## 1. 现状与问题

### 1.1 现状链路(修复后)

```
用户前端 ──RS256 用户 token──▶ rag-http /api/chat
                                  │  验签,确认用户身份
                                  │  ① token 原文 SET run-token:<run_id>(TTL 15min)
                                  ▼
                              Pulsar ──▶ rag-worker
                                  │  ② GET 取出 token(取后删)
                                  │  ③ Authorization: Bearer <用户 token> ──▶ biz 内部端点
                                  ▼
                                biz 验签 → sub → 成员校验 → 数据
```

### 1.2 四个缺陷

| # | 缺陷 | 说明 |
|---|---|---|
| 1 | **凭证复制存储** | 用户凭证原文进入 Redis,成为新的泄露点(与其它服务共享 Redis 实例时,任何可读 Redis 的组件都能拿到用户 token) |
| 2 | **审计断链** | biz 收到的请求"看起来是用户本人"——但用户此刻可能已离线,实际发起者是 agent 服务。`「用户调了 biz」`是一条**假事实**,审计/风控无法区分真人操作与代理操作 |
| 3 | **生命周期耦合** | 用户 token 有效期 15 分钟,而 worker 排队执行时间不定。队列积压 → token 过期 → 任务失败。凭证有效期与任务执行时间是两个不相干的变量,不应耦合 |
| 4 | **撤销不及时(TOCTOU)** | 用户被禁用/额度被收回后,已入队的任务仍持有旧 token 继续执行,直到 15 分钟过期 |

同构问题:**批量聊天索引**(`chat_index/service.py` 的 `_index_history`)以 `agent_token` 参数在后台任务里拉 biz 消息,同样受 15 分钟时效约束——代码注释自认「agent-token 有效期 15 分钟,超时中断也不影响」,把缺陷当成了设计约束。两个后台任务其实是同一个病。

## 2. 设计原则

1. **凭证不跨界**:每个信任域的凭证只在该域内使用。用户凭证的边界是「用户 ↔ agent-server HTTP 层」;agent-server 内部组件与对下游服务,一律用服务凭证。
2. **委托必须显式**:代理执行必须显式声明被代理身份,被调用方据此审计。不隐式借用用户凭证。
3. **凭证生命周期与服务生命周期对齐**:服务凭证长期有效、可轮换、可整体吊销;用户凭证只表达用户会话。
4. **授权校验就近**:数据所有者(biz)在自己边界上做最终授权(成员校验/用户状态校验),代理方只负责"身份声明"。

## 3. 方案对比

| 方案 | 描述 | 评价 |
|---|---|---|
| A. Redis 中转用户 token(现状) | token 原文存 Redis,worker 转发 | 缺陷见 §1.2 |
| **B. 服务委托(OBO)(推荐)** | worker 以服务身份 + `actAs` 声明调 biz | 复用现有信任域,改动小,边界清晰 |
| C. 能力令牌交换(token exchange,RFC 8693) | HTTP 层用用户 token 向 biz 换取窄化能力令牌(限定会话/短时/一次性) | 完备、可细粒度限权,但需新增令牌类型、签发端点、JWKS 扩展与两仓契约,当前两服务规模下过重;留作多服务共享 agent-server 时的演进方向 |
| D. 数据前置 | HTTP 层(有用户 token 上下文)同步拉好聊天数据,塞进任务负载 | 数据量不可控、任务负载膨胀、任务入队后数据即过期,不成立 |

## 4. 推荐方案:服务委托(On-Behalf-Of)

### 4.1 信任模型

```
            RS256(用户凭证)               服务凭证(X-Agent-Token)
用户 ─────────────────────▶ rag-http ───────────────────────────▶ biz
                                  │  验签确认身份                  ▲
                                  │  创建 run(run.user_id=本地id)   │ 校验:①服务身份
                                  ▼                                │  ②actAs 用户存活且非 bot
                            rag-worker ──── actAs=<bizUserId> ─────┘  ③会话成员(数据层授权,不变)
```

关键洞察:**run 本身就是「用户已授权」的持久化证据**。
- rag-http 验签通过才创建 run → run 的存在即证明用户授权过这次任务;
- worker 不需要再持有用户凭证,只需要**声明被代理的身份**;
- 本地 id → biz id 的转换复用现成能力 `user_store.find_subject_by_id`(billing 同款,`db/adapters.py:60`)。

### 4.2 biz 侧契约(委托模式)

`GET /api/internal/agent/messages` 新增第三种鉴权模式(与现有 bot 模式同信任域):

```
X-Agent-Token: <服务共享令牌>(证明调用者是 agent-server)
actAs: <bizUserId>(声明以谁的名义拉取)
```

biz 校验链:
1. `X-Agent-Token` == 配置值(服务身份,复用 `requireAgentToken` 语义);
2. `actAs` 是存活且 `type <> 'bot'` 的用户(委托目标必须是真人用户);
3. `AuthorizeConversationMember(actAs, convID)`(数据层授权,**与用户模式完全一致**,不因委托而放宽)。

`/api/internal/agent/conversations`(会话列表)同理。

### 4.3 agent-server 侧变更

| 组件 | 现状 | 改为 |
|---|---|---|
| `BizClient.pull_messages_user` | 转发用户 token | 改为 `pull_messages_for(act_as: int)`,带 `X-Agent-Token` + `actAs` |
| runner(`modules/agent/runner.py`) | 从 Redis 取 token → `ToolContext.agent_token` | 启动时 `find_subject_by_id(run.user_id)` → `ToolContext(act_as=...)`;取不到则工具中性降级(与现状一致) |
| `chat_index._index_history` | 持 `agent_token` 参数拉消息/会话列表 | 改为 `act_as` 委托模式,批量任务不再受 token 15 分钟时效约束 |
| unified router | 写 Redis 中转 | **删除**;HTTP 层只验签 + 建 run |
| chat-index enable 端点 | 前端传 `agentToken` 参数 | 不再需要(委托模式),参数保留兼容可后删 |

### 4.4 权责边界(核心)

| 层 | 责任 | 不负责 |
|---|---|---|
| 用户 | 通过正常登录/铸 token 流程授权 agent-server 代理自己 | — |
| rag-http | 验证用户身份;创建任务(run 记录 = 授权凭证) | 不向外传递用户凭证 |
| rag-worker | 以服务身份执行任务;显式声明代理的用户身份(actAs) | 不持有、不转发用户凭证 |
| biz | 验证服务身份;校验声明用户的合法性(存活/非 bot);执行数据层授权(成员校验)——**数据所有者的最终防线** | 不参与 agent-server 的鉴权细节 |

审计语义变为:**每次跨服务数据调用,都清楚标识「agent-server 以用户 X 名义调用」**——不再冒充用户本人,审计与风控可区分代理操作。

## 5. 安全分析

| 维度 | 现状(Redis 中转) | 委托模式 |
|---|---|---|
| 凭证泄露点 | Redis 中存有全部活跃任务的用户 token 原文 | 无用户凭证中间存储 |
| 信任方 | biz 看到"用户本人"(假事实) | biz 明确信任 agent-server + 声明 |
| 撤销及时性 | 依赖 token 15min 过期,用户禁用不即时 | biz 每次校验 actAs 用户状态,即时生效 |
| 服务令牌泄露风险 | — | 与现有 bot 模式(`X-Agent-Token`)**同等级**;缓解:内部端点不对外发布(nginx 白名单)、令牌可轮换 |
| agent-server 被攻破 | 可拿到 Redis 中所有用户 token(可直接以任意用户身份调 biz) | 可用服务令牌 + 任意 actAs 声明——**但攻击者本就能读任意用户数据(agent-server 是用户 token 的验签方)**,信任等级不升不降 |

关键结论:**委托模式没有新增任何信任假设**。agent-server 能验签用户 token、能用 bot 模式调 biz,它"有能力"以任意用户身份取数这件事在架构上已经成立;委托模式只是把这件事从「隐式借凭证」变成「显式声明 + 审计」,同时消除凭证存储与生命周期耦合。

## 6. 迁移路径

| 步 | 内容 | 验收 |
|---|---|---|
| 1 | biz:`messages`/`conversations` 端点加委托模式分支(X-Agent-Token + actAs);用户模式(转发 token)暂保留 | biz 单测:actAs 非存活/是 bot → 拒绝;非成员会话 → 403;委托拉取返回与用户模式一致 |
| 2 | agent-server:`BizClient` 加 `pull_messages_for`;runner 改为 `find_subject_by_id` + actAs;`chat_index` 批量任务改委托模式;删除 Redis 中转与 `user_agent_token` contextvar 的 worker 侧依赖 | rag 单测:runner 不再依赖 Redis;e2e 23(V-P3 越权 403)回归通过 |
| 3 | 前端:`chat-index/enable` 不再传 `agentToken`(兼容期可保留参数) | e2e 19(面板聊天参考)回归 |
| 4 | 观察一周后删除 biz 用户模式分支与前端兼容参数 | 无调用(nginx 日志) |

迁移期间两种模式并存,biz 侧按「用户模式优先、委托模式补位」顺序判定即可,不产生行为分叉。

## 7. ADR:服务间授权采用服务委托模式

**Status**: Proposed(方案已定,待迁移执行)
**Date**: 2026-12-12
**Deciders**: agent-server 技术负责人

**Context**:chat_history 等工具需在 worker 侧以用户身份拉取 biz 数据,现方案(Redis 中转用户 token)存在凭证复制存储、审计断链、生命周期耦合、撤销不及时四类缺陷;批量聊天索引后台任务同构。

**Decision**:worker 与后台任务一律以 agent-server 服务身份(现有 `X-Agent-Token` 信任域)+ 显式 `actAs` 声明调 biz;用户凭证不出 agent-server HTTP 边界;`run.user_id` 经 `find_subject_by_id` 转换为 biz 身份声明。

**Alternatives**:
- 能力令牌交换(RFC 8693):完备但重,留作 agent-server 被多服务共享时的演进方向;
- 数据前置:不成立(§3)。

**Consequences**:
- 正向:消除凭证中间存储与时效耦合;审计可区分代理操作;用户禁用即时生效;批量索引不再被 15 分钟中断;与 bot 模式同一信任域,零新增信任假设。
- 负向:biz 需新增委托模式并校验 actAs 合法性(约一个端点分支 + 测试);迁移期间双模式并存约一周;actAs 声明依赖 `find_subject_by_id` 的映射准确性(与 billing 共用,已有兜底)。

**Risks**:服务令牌(X-Agent-Token)泄露后攻击者可声明任意 actAs——缓解:与现有 bot 模式同等的令牌轮换 + 内部端点网络隔离;升级路径:agent-server 自签服务断言 JWT(act claim)替代共享令牌。

## 8. 落地状态(2026-12-12 已执行)

§6 迁移路径已一次性完成(文档与代码同批提交):

| 落点 | 变更 |
|---|---|
| biz `agent_routes.go` | `messages`/`conversations` 端点新增委托模式(`X-Agent-Token` + `actAs`,校验「存活真人」→ `AuthorizeConversationMember`);**删除转发用户 token 模式**(不再接受 Bearer 用户 token)与 `agentEnv`/`bearerToken` 死代码;`oauth_mount.go` 同步清理 |
| agent-server `BizClient` | `pull_messages_for` / `pull_conversations_for`(actAs 参数,服务身份走构造时的 `X-Agent-Token`) |
| `runner` / `tools` | `ToolContext.act_as` 替代 `agent_token`;runner 经 `user_store.find_subject_by_id` 反查 actAs(与 billing 同源),无 Redis 依赖 |
| `chat_index` | 批量历史索引改 actAs 委托(不再依赖用户 token 15min 时效);enable 端点不再要求 `agentToken` 参数 |
| `unified router` / `deps.py` | 删除 Redis 凭证中转与 `user_agent_token` contextvar |

实测:委托拉取六项断言(自己会话 200 / actAs 不存在 403 / 非成员 403 / 无令牌 401 / 旧 Bearer 模式 401 / 会话列表 200)全部通过;worker 侧 `chat_history` 经 actAs 正常拉到聊天原文,Redis 无 `run-token:*` 残留;e2e 19/23 回归 ALL PASS;两仓单测全绿(biz `go test`、rag 116 passed)。

ADR 状态:Proposed → **Accepted**。
