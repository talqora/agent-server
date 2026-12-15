"""领域模块:auth / health / bridge / agents。

- auth:本地注册/登录与 /auth/me;
- health:基础设施探活;
- bridge:biz 内部 webhook 入站 + 出站客户端(身份开通/群消息/token 契约);
- agents:用户自建 Agent 面板 CRUD、知识管理/摄取/检索、群内 @ 应答编排。

模块边界纪律(见 docs/架构设计/03 §6.2):模块之间不互相 import;横向依赖只走 agent-core 与基础设施层。
"""
