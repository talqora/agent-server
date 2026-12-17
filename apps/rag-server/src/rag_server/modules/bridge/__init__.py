"""biz 桥接器:rag-server 与 talqora biz 之间的双向服务间通道。

入站(biz → 本服务,rag-http 内部端点,X-Agent-Token 共享令牌):
- POST /api/internal/agent/events:仅接收 group_mention 事件,唯一键(serverMsgId, type)
  幂等落库 inbound_events 后转 Pulsar(RunJob kind=agent_event)异步处理。

出站(本服务 → biz,BizClient,全部带 X-Agent-Token):
- POST /api/internal/agent/agents/provision:按 agentId 开通 bot 身份(幂等);
- POST /api/internal/agent/agents/{agentId}/profile:同步昵称/头像(avatar="" 清空);
- POST /api/internal/agent/agents/{agentId}/revoke:注销 bot 身份并移出所有群;
- GET /api/internal/agent/messages:bot 模式拉群消息;
- GET /api/internal/agent/group-info:bot 模式拉群名与成员昵称/类型;
- POST /api/internal/agent/send-message:以 bot 身份发消息(clientMsgId 幂等)。

模块边界纪律:本模块不 import 其他 modules/*,横向依赖只走 agent-core 与
rag_server 基础设施层(db/models、deps、context);DB 模型走 rag_server.db.models。
"""
