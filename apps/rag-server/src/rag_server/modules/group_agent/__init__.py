"""群化身(需求 2):群聊 @bot 应答编排。

S2 职责:消费 biz 推送的 `group_mention` 事件(worker 侧)→ 校验 bot 登记与
每群限流 → 经 BizClient 拉本群最近消息 → 拼 prompt(防注入)→ LLM 生成 →
轻量校验 → 以 bot 身份回复(幂等 clientMsgId)。

模块边界纪律:不 import 其他 modules/*;依赖(biz_client/llm/session_factory)
全部经 CoreContext 注入,DB 模型走 rag_server.db.models。
"""
