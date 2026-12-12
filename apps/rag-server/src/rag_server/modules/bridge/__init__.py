"""biz 桥接器(S1 底座):rag-server 与 talqora biz 之间的双向服务间通道。

入站(biz → 本服务,rag-http 内部端点,X-Agent-Token 共享令牌):
- POST /api/internal/agent/events:事件 webhook(group_mention / user_mentioned /
  message_created),幂等落库 inbound_events 后转 Pulsar 异步处理;
- POST /api/internal/agent/bots:群化身登记(bot_user_id upsert agent_bots)。

出站(本服务 → biz,BizClient):
- GET /api/internal/agent/messages:按会话拉消息原文(bot 模式 / 用户 agent-token 模式);
- POST /api/internal/agent/send-message:以 bot 身份发消息;
- POST /api/internal/agent/settings:同步用户主动感知/聊天索引开关。

模块边界纪律:本模块不 import 其他 modules/*,横向依赖只走 agent-core 与
rag_server 基础设施层(db/models、deps、context);DB 模型走 rag_server.db.models。
"""
