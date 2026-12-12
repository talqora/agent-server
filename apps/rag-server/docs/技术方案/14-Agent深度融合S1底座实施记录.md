# 14-Agent 深度融合 S1 底座实施记录(biz ↔ agent-server 通道)

> 对应《架构/Agent深度融合与主动智能体方案.md》§6.2 的 B1/B2/B3 任务与 M0 里程碑
> (biz 能推事件、agent-server 能拉消息、bot 能发消息)。本文记录功能设计、接口契约与
> 验证结论,是 S2(群化身编排)的直接前置参考;联调踩坑见
> `docs/debug/03-Agent深度融合S1联调踩坑.md`。

## 1. 交付总览

| 任务 | 仓库 | 交付物 | 状态 |
|---|---|---|---|
| B1 biz bot 身份 | talqora/biz | 迁移 0014(`users.type`/`bot_group_id` + `user_agent_switches` 薄表)、群助手开关接口(`/group/agent/enable|disable|status`)、bot 过滤(登录/资料/搜索/加好友) | 完成 |
| B2 biz 事件派发 + 内部端点 | talqora/biz | `service/agent.go` 派发器(异步、重试、开关缓存)、`api/agent_routes.go` 三端点、`service/agent_group.go` bot 生命周期 | 完成 |
| B3 agent-server 桥接器 | agent-server | `modules/bridge/`(webhook + BizClient)、迁移 `c3b7d9e2f1a5`(`agent_bots`/`inbound_events`)、worker `agent_event` 最小闭环 | 完成 |

## 2. 接口契约(已实现并验证,双方不要单方面改动)

### 2.1 biz → agent-server(X-Agent-Token 共享令牌)

- `POST {agent_server}/api/internal/agent/events`
  载荷:`{type: group_mention|user_mentioned|message_created, serverMsgId, conversationId, seq, senderId, groupId?, botUserIds?, mentionedUserIds?, indexedUserIds?, timestamp}`
  语义:幂等键 **(serverMsgId, type)**;重复投递同样返回 `200 {"success": true}` 且不重复入队。
- `POST {agent_server}/api/internal/agent/bots`
  载荷:`{action: upsert|remove, botUserId, groupId, ownerUserId, enabled}`
  语义:按 `bot_user_id` upsert(停用 = `enabled=false` 的 upsert,bot id 跨开关周期稳定)。

### 2.2 agent-server → biz(X-Agent-Token;拉取另有用户态)

- `GET {biz}/api/internal/agent/messages?conversationId=&limit=&beforeSeq=`
  - **bot 模式**:`X-Agent-Token` 头 + `botUserId` 参数,biz 校验 bot 的 `bot_group_id` 与目标群一致;
  - **用户模式**:`Authorization: Bearer <RS256 agent-token>`(agent-server 转发用户 token),biz 用自有 JWKS 验签取 `sub` 后走 `AuthorizeConversationMember`(方案 D7)。
  响应:`{success, data: [biz 消息原形状], hasMore, beforeSeq}`(升序最近一页,对齐 `/user/messages` 不传 limit 的语义)。
- `POST {biz}/api/internal/agent/send-message`
  载荷:`{botUserId, conversationId, clientMsgId, content, type, mentions, extra}`
  语义:bot 必须属于目标群;复用 `PersistAndBroadcastMessage`(client_msg_id 幂等 + seq 发号 + 正常扇出);重复 `clientMsgId` 返回 `deduped=true` 与首次结果。
- `POST {biz}/api/internal/agent/settings`
  载荷:`{userId, proactiveEnabled?, chatIndexEnabled?}`(缺省键 = 不改该开关)
  语义:upsert `user_agent_switches` 薄表 + **立即失效 biz 进程内开关缓存**。

### 2.3 用户侧(前端,S2 接 UI)

- `POST /group/agent/enable|disable`、`GET /group/agent/status?groupId=`(会话 JWT + CSRF,仅群主可开关)。

## 3. 关键设计决策

### 3.1 事件派发与消息热路径隔离(性能设计)

`PersistMessage` 是经过多轮调优的热路径(稳态单条 INSERT、一次往返,见
`message.go` 头部演进记录),事件派发**不放入其内部**,而是落在两条消息写入链路的
外围调用点:`handleUplink.go`(用户上行,HTTP+gRPC 共用)与
`push.go PersistAndBroadcastMessage`(机器发消息)。判定与推送两级成本隔离:

- **判定同步、推送全异步**:判定(mention 场景一次 RO 查询 + 内存 map 查找)在请求
  路径内完成,HTTP 推送走带缓冲队列 + 2 worker,指数退避(1s/2s)、单次超时 5s,
  重试耗尽仅记日志。队列满直接丢弃——事件是「叫醒信号」,agent-server 可经拉取
  兜底,不阻塞消息主链路。
- **开关判定走进程内缓存,消除每消息一次 DB 查询**:`message_created` 需要对每个
  会话参与者的 `chat_index_enabled` 做判定,若每消息查库会引入新的连接池压力。
  用 30s TTL 的进程内快照(`user_agent_switches` 行数 = 开关用户数,天然小表),
  开关同步端点显式失效缓存,开启后零延迟生效。缓存用独立 `loaded` 布尔区分
  「已加载(可能为空)」与「从未加载」,避免空表反复击穿。
- **低频路径直查、不建缓存**:bot 名单(`type='bot'`)只在有 mention 时查一次,
  mention 本身低频,不值得缓存;缓存会引入失效窗口(开助手后 @bot 丢事件),直查零窗口。

### 3.2 bot 身份的生命周期建模

- **用户名固定 `agent_bot_<gid>` + `ON CONFLICT (username) DO UPDATE`**:首次建号,
  复用则重置归属群并复活(`status='offline'`),bot id 跨启停周期稳定,agent-server
  登记簿不需要处理「同群多个历史 bot」。密码用随机 bcrypt 占位,登录/搜索已按
  `type='bot'` 过滤,不可登录。
- **停用 = 删 `group_members` 行 + `users.status='deleted'`**:消息历史保留;
  `FindBotByID` 只认存活 bot,停用后 bot 立刻失去发消息/拉消息权限(403),
  无需额外开关位,权限判定只有「存活 bot + 归属群匹配」一条路径。
- **入群方式复用 `group_members` 行**:bot 发消息的群成员校验(`PersistMessage`
  既有路径)、群成员列表展示(前端群资料面板)零改动自然生效;bot 消息走正常
  扇出,所有成员实时可见。

### 3.3 事件去重键设计

`inbound_events` 唯一键取 **(server_msg_id, event_type)** 而非方案初稿的
`server_msg_id` 单列:同一消息可同时产生 `group_mention`(被 @ 的是 bot)与
`user_mentioned`(被 @ 的还有开了主动感知的人)两类事件,单列会互相吞;
`message_created` 的 `indexedUserIds` 列表让「一条消息对应一个索引事件」成立,
agent-server 无需再按参与者拆分。

### 3.4 worker 分派的位置语义

`agent_event` 队列任务的 `run_id`(`agent-event-<inbound_events.id>`)在 runs 表
**没有对应行**,`RunProcessor.process` 必须在 `run_engine.get_run` 查表之前按 kind
短路,否则必抛 `RuntimeError`。解析失败只记日志并 ack(避免毒消息无限重投);
B3 阶段该分支只做「标记 processed」的最小闭环,S2 替换为真编排。

### 3.5 payload 存储形状

webhook 落库存 biz 原始线格式(camelCase,`model_dump(by_alias=True)`),与 biz
消息 JSON 形状天然对齐,S2 消费者零转换;agent-server 内部不二次建模 biz 消息。

## 4. 验证结论(全部实测通过)

| 层级 | 结果 |
|---|---|
| 单测 | biz `go test ./...` 全绿(新增派发器 8 用例,DB 依赖经注入与缓存桩隔离);rag `pytest` 66 通过(新增 `test_bridge.py` 13 用例) |
| API 级 | 事件三类型全通;双模式拉消息(越权 403/无令牌 401);bot 发消息幂等 `deduped=true`;停用后 403;开关同步后**零延迟**触发事件(缓存失效生效);bot 过滤(搜索/登录/加好友)全生效 |
| 浏览器 e2e | `web/e2e/17-agent-bridge.mjs` **18 项 ALL PASS**:UI 注册→建群→开助手→bot 入群可见→bot 消息前端实时渲染→@bot→agent-server 收到 `group_mention|processed` 恰好一行→停用即时生效 |

## 5. S2 接口备忘(下一阶段直接消费)

- worker 侧 `RUN_JOB_KIND_AGENT_EVENT` 已入队(`run_id=agent-event-<id>`),S2 把
  `_process_agent_event` 的「标记 processed」替换为真正的编排:按 `payload.type`
  分派 → `BizClient.pull_messages_bot` 拉本群上下文 → LLM 生成 →
  `send_message_bot` 回复。
- 群化身限流、prompt 组装、校验按方案 §3.2/§4.1 落在 bridge 之上的编排层,
  不动本层契约。
- 前端(任务 G2)需要的后端能力已齐:群助手开关三接口、bot 在群成员列表自然可见
  (`group_members` 行)、bot 消息走正常扇出。
