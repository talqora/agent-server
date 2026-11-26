"""game-server —— AI 生成互动 H5 小游戏服务(agent-server 的第二个服务)。

形态:HTTP 角色(uvicorn,HTTP + SSE)+ worker 角色(Pulsar 消费者),同一代码库两个入口。
核心资产:机制族模板库(稳定骨架 + 钩子契约 + 断言集)+ 分层验证器(L1 静态 / L2/L3 沙箱)。
"""

__version__ = "0.1.0"
