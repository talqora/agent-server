# 16-Agent 深度融合 S3-S6 实施记录(面板参考 / 记忆 / 自进化 / 主动引擎)

> 对应《架构/Agent深度融合与主动智能体方案.md》§6.2 的 S3(需求 1)、S4(需求 3a)、
> S5(需求 3b)、S6(需求 3c)与 M2/M3/M4 里程碑。前置:S1/S2 见 14、15 号文档。
> 联调踩坑见 `docs/debug/03`(S3-S6 新增条目 8-14)。

## 1. 交付总览

| 阶段 | agent-server | biz | web |
|---|---|---|---|
| S3 聊天参考 | `modules/chat_index/`(批量/增量索引 + Milvus `agent_chat_index`)、`chat_search`/`chat_history` 工具、开关端点 | 事件携带原文(content 截断 2000)、`GET /api/internal/agent/conversations` | 面板开关 + 引用 chip 跳转 |
| S4 记忆 | `modules/memory/`(画像/记忆提取/检索注入/管理端点)、Milvus `agent_memories` | — | 记忆管理 tab |
| S5 自进化 | 反馈端点 + 群纠正识别(编排内) | — | 赞踩/编辑反馈栏 |
| S6 主动引擎 | `modules/proactive/`(五选一决策、提醒/起草/受控代答、决策留痕)、草稿/设置端点 | 助手 bot 10302 + 单聊发送/拉取扩展 | 主动中心 tab |

## 2. 关键设计决策

### 2.1 用户身份的三套键与映射纪律(S3/S6 最核心的坑)

系统里并存三套用户键,边界必须清晰:
- **biz 用户 id**:biz 侧一切(会话、事件里的 `indexedUserIds`/`mentionedUserIds`、薄表键);
- **本地联合身份 id**:agent-server 的 `rag.users` 主键(settings/记忆/索引的键);
- **billing_subject**(=biz sub):HTTP 请求带 RS256 agent-token 时由 `get_current_user`
  置入 contextvar,是「调用 biz 时代表谁」的唯一正确取值。

规则:**写 agent-server 自己的表用本地 id;调 biz 端点一律用 biz id(billing_subject
或事件载荷里的 biz id 经 federated 映射)**。事件驱动路径(worker)没有 contextvar,
必须先 `federated.resolve_local_user_id(issuer, subject)` 映射。S3/S6 各踩过一次
用错口径的坑(见 debug 03)。

### 2.2 增量索引直接消费事件原文(契约扩展)

方案 §3.3 说「处理前重查 biz 核对」,但增量索引若逐条回拉,worker 需要用户
agent-token(不在场)且单聊无 bot 身份可拉。S3 把 `message_created` 事件扩展为
携带原文(截断 2000 字符):内网共享令牌通道、攻击面不变,索引链路零回拉;
幂等靠 Milvus 主键 = server_msg_id 天然 upsert。批量历史仍走「开启时转发用户
agent-token」模式(D7)。

### 2.3 开关双表职责划分

`user_agent_settings`(agent-server)是**用户设置的权威**(面板读写);
biz 的 `user_agent_switches` 薄表是**事件派发的过滤器**(由 agent-server 经
内部端点同步)。事件到达后仍以本地 settings 为权威复核(竞态窗口:关开关后
在途事件被过滤)。

### 2.4 主动决策的降级与护栏(方案 D8)

- 五选一决策(ignore/record/remind/draft/auto_reply)由 LLM 输出 JSON;解析失败、
  非法值、LLM 异常**一律降级 remind**——提醒发到用户自己的助手单聊,风险最低;
- auto_reply 是唯一「以 agent 名义对外发言」的行动,双重闸:决策=auto_reply
  **且**目标群在 `auto_reply_groups` 白名单,缺一不可;内容末尾标注「(由 XX 的
  助手代答)」;
- 每事件唯一决策留痕(`proactive_decisions.event_id` UNIQUE):事件重放不会重复
  行动,也是审计与日限额(当天 remind 计数)的依据;
- 草稿绝不自动发出(D4 三级授权):前端点「发送」才以本人身份经 wsClient 上行。

### 2.5 意图路由的聊天参考感知

聊天参考工具只在 agent path 注册,而意图路由原 prompt 不感知聊天工具,会把
「我聊过什么」判到 fast path(实测)。修复:CLASSIFY_PROMPT 增加 chat_search/
chat_history 能力声明 + 「回忆自身聊天历史的问题必须走 agent」的硬规则。
用户未开索引时工具返回「尚未开启」提示,模型自然兜底——不需要动态 prompt。

### 2.6 首次写行的并发安全

三处「读不到就插入」的设置行(user_agent_settings / user_profiles / chat_index
settings)最初用 `session.add + commit`,前端 StrictMode/重复保存的并发请求会撞
主键唯一约束 500。统一改为 `pg_insert ... ON CONFLICT DO NOTHING / DO UPDATE`
幂等 upsert(见 debug 03 第 12 条)。

### 2.7 隐私纪律

单聊消息索引标记 `is_private`,检索唯一出口强制 `user_id` 过滤;关闭开关时
检索入口同步拒绝(防 Milvus 软删窗口),后台再物理清空;记忆全部带 source_ref,
面板可见可改可删。

## 3. 验证结论(全部实测)

| 层级 | 结果 |
|---|---|
| 单测 | rag 101 passed(新增 chat_index 8 + memory 7 + proactive 9);biz `go test` 全绿;web `tsc` 零错误 + agentView vitest 44 通过 |
| API 级 | 开关同步 biz 薄表(正确 biz id)、批量历史索引(13 条,单聊 private 标记)、增量事件映射后 upsert、chat_search 语义检索命中;主动设置并发保存不再 500 |
| 浏览器 e2e | **19-agent-chat-ref**(10 项):开开关→批量索引→提问→意图路由到 agent→chat_search→引用 chip→点击跳转会话→关开关;**20-agent-proactive-memory**(15 项):设置保存(后端校验)→@事件决策留痕(remind)→草稿区→画像编辑→记忆管理→点踩反馈 |

## 4. 遗留与后续(S7 打磨)

S7 打磨期已收口的事项:

- **批量索引增量游标**:`user_agent_settings.chat_index_cursor`(JSONB,{conv: last_seq}),重开开关只索引游标之后的消息(避免全量重拉重复 embed);关闭开关清空索引时同步清零游标。
- **群名/成员昵称进群应答 prompt**:biz 新增内部端点 `GET /api/internal/agent/group-info`(bot 模式),应答编排拉取群名与成员昵称,发言人以昵称替代匿名编号;拉取失败降级不带,不阻塞应答。注意昵称是群成员可控字符串,按原文同等级别防注入(截断 + 「仅用于区分发言人」声明)。
- **V-K1 提醒带结构化跳转**:remind 消息 `extra.agentRemind={conversationId,seq}`,前端助手单聊渲染「查看原文」按钮跳回群消息。
- **V-K2 代答标注用昵称**:`(由 @昵称 的助手代答)`(拉群资料解析昵称,失败降级数字 id)。
- **事件原文丢失修复**:bridge 的 `AgentEventReq` 补 `content/msgType` 字段(biz 早已携带,模型未定义被 `extra=ignore` 丢弃,导致增量索引实为空、决策退化成保守 remind)。
- **草稿发送一致性**:先 wsClient 发出消息成功再标记 sent(避免「草稿已 sent 但消息未发」);agentView 挂载建立 ws 连接。
- **验收缺口补单测**:V-E1 纠正闭环(record_feedback→correction→retrieve 注入)、V-K4 群应答 LLM 异常静默、V-S2 日限额超限降级 ignore(仍留痕)。
- e2e 21(提示注入对抗)/ 22(草稿发送丢弃)/ 23(综合验收:V-G2/V-P2/V-P3/V-K1/V-E1)全部通过。

仍未做(明确不做或留生产):

- 多副本限流/限额仍是进程内(群应答限流、主动日限额),生产多副本需换 Redis 计数(方案 S6 护栏阶段已注明);
- 移动端 @ 补全未实现(移动端不开发,桌面端可用);
