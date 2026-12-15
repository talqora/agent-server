"""HTTP 进程入口:FastAPI app 装配 + uvicorn 启动。

角色:接请求 + 持有 SSE 连接;重活入队(Pulsar)交给 worker 进程。
"""

# ───────────────────────────────────────────────────────────────────────────────
# 索引:RAG 编号代表一次请求/任务的处理顺序(不是文件顺序),按号从小到大读即可串起链路
# ───────────────────────────────────────────────────────────────────────────────
# RAG-01  main.py:create_app              装配 FastAPI app(启动建上下文/生产者,退出释放)
# RAG-02  main.py:run                     uvicorn 启动 HTTP 进程,设置 SSE 优雅退出时长
# RAG-03  context.py:build_core           建立 DB/Redis/Milvus/LLM/RunEngine 核心上下文
# RAG-04  deps.py:get_ctx/get_producer    从 app.state 取进程级上下文与队列生产者
# RAG-05  deps.py:get_session             每个请求一个数据库会话,结束自动关闭
# RAG-06  deps.py:get_current_user        验签 token 得本地用户 id,并登记计费身份
# RAG-07  modules/conversations/service.py:ensure_owned   会话归属校验(非本人 404)
# RAG-08  modules/unified/router.py:unified_chat          统一入口:校验 → 路由 → 分派
# RAG-09  modules/unified/routing.py:IntentRouter.route   一次 LLM 调用判断 fast/agent
# RAG-10  modules/unified/routing.py:RouteDecisionStore.save  路由决策落库留痕
# RAG-11  modules/unified/router.py:_fast_path            复用 ChatService 流式直答
# RAG-12  shared/retrieval.py:RagRetriever.retrieve       向量化 → 按用户检索 → 回查原文
# RAG-13  shared/sse.py:sse_frame                         手写一帧 SSE 文本
# RAG-14  modules/unified/router.py:_agent_path(一)       用户提问落库 + 标题/时间回填
# RAG-15  modules/unified/router.py:_agent_path(二)       建 run 并投递 Pulsar 队列
# RAG-16  modules/unified/router.py:_agent_path(三)       run_created 首帧 + 桥接事件流
# RAG-17  shared/run_bridge.py:bridge_run_events          先订阅后补发,watermark 去重
# RAG-18  modules/agent/router.py:create_task             旧版 agent 任务入队(返回 runId)
# RAG-19  worker.py:_run                                  worker 主循环 + 信号优雅退出
# RAG-20  modules/runs/processor.py:process               按 job.kind 分派 + 统一生命周期
# RAG-21  modules/runs/processor.py:_persist_agent_answer 把 final_answer 回写成消息
# RAG-22  modules/agent/runner.py:run(一)                 组提示词与工具,进入多轮循环
# RAG-23  modules/agent/runner.py:run(二)                 执行 tool_calls 并把结果拼回对话
# RAG-24  modules/agent/runner.py:run(三)                 无工具调用/超步数时产出 final_answer
# RAG-25  modules/agent/runner.py:_exec_tool              按名执行工具,异常转文本喂回模型
# RAG-26  modules/agent/tools.py:ToolRegistry.__init__    注册四个工具并输出 schema
# RAG-27  modules/agent/tools.py:_retrieve_knowledge      工具:语义检索资料片段
# RAG-28  modules/agent/tools.py:_list_documents          工具:列出本人全部文档
# RAG-29  modules/agent/tools.py:_summarize_document      工具:摘要单个文档
# RAG-30  modules/agent/tools.py:_organize                工具:按文件名关键词筛文档
# RAG-31  modules/runs/router.py:stream                   SSE 订阅 run 事件(断线补发)
# RAG-32  modules/runs/router.py:snapshot                 run 快照(状态 + 全量事件)
# RAG-33  modules/runs/router.py:demo                     入队演示作业自检链路
# RAG-34  shared/run_wire.py:run_detail_wire              Run ORM → 前端线格式
# RAG-35  modules/conversations/service.py:create 等       会话增删查的其余 CRUD
# RAG-36  context.py:close_core                           按相反顺序释放上下文资源
# ───────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from agent_core.billing import install_quota_handler
from agent_core.logging import setup_logging
from agent_core.metrics import install_metrics
from agent_core.queue import RunJobProducer
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rag_server import __version__
from rag_server.context import build_core, close_core
from rag_server.errors import install_error_handlers
from rag_server.modules.agent.router import router as agent_router
from rag_server.modules.auth.router import router as auth_router
from rag_server.modules.bridge.router import router as bridge_router
from rag_server.modules.chat_index.router import router as chat_index_router
from rag_server.modules.conversations.router import router as conversations_router
from rag_server.modules.documents.router import router as documents_router
from rag_server.modules.health.router import router as health_router
from rag_server.modules.memory.router import router as memory_router
from rag_server.modules.proactive.router import router as proactive_router
from rag_server.modules.runs.router import router as runs_router
from rag_server.modules.task_sessions.router import router as task_sessions_router
from rag_server.modules.unified.router import router as unified_router
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.main")


def _install_cors(app: FastAPI, env: str, origins: list[str]) -> None:
    """CORS 与 Node 版行为对齐:
    - 白名单非空 → 精确匹配;
    - 空白名单 + 非生产 → 反射任意 origin(开发友好);
    - 空白名单 + 生产 → 不加中间件(等同拒所有跨源)。
    """
    common: dict[str, Any] = {
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
        "expose_headers": ["Last-Event-ID"],
    }
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, **common)
    elif env != "production":
        app.add_middleware(CORSMiddleware, allow_origin_regex=".*", **common)


# 【RAG-01】装配 FastAPI 应用:启动时建核心上下文与队列生产者,退出时再释放。
#
# 【执行流程】先取配置,声明 lifespan —— 用 asynccontextmanager 把"启动 → 对外服务 →
# 关闭"包成一段:进入前 build_core 建依赖、启动 RunJobProducer 并挂到 app.state,
# yield 期间正常接收请求,退出时先关生产者再关核心上下文;之后装 CORS 中间件、错误处理、
# 额度(计费)处理器与指标埋点;最后把 8 个路由模块统一挂到 /api 前缀(与 Node 版路径一一对应)。
def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ctx = await build_core(settings)
        producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic)
        await producer.start()
        app.state.ctx = ctx
        app.state.producer = producer
        try:
            yield
        finally:
            await producer.close()
            await close_core(ctx)

    app = FastAPI(title="rag-server", version=__version__, lifespan=lifespan)
    _install_cors(app, settings.env, settings.cors_origin_list())
    install_error_handlers(app)
    install_quota_handler(app)
    install_metrics(app)

    # 路由:与 Node 版路径逐一对应(全局前缀 /api)
    api_prefix = "/api"
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(auth_router, prefix=api_prefix)
    app.include_router(runs_router, prefix=api_prefix)
    app.include_router(documents_router, prefix=api_prefix)
    app.include_router(conversations_router, prefix=api_prefix)
    app.include_router(task_sessions_router, prefix=api_prefix)
    app.include_router(agent_router, prefix=api_prefix)
    app.include_router(unified_router, prefix=api_prefix)
    # biz 桥接内部端点(/api/internal/agent/*,X-Agent-Token 共享令牌)
    app.include_router(bridge_router, prefix=api_prefix)
    # 聊天索引开关(S3 面板聊天参考,用户态 JWT)
    app.include_router(chat_index_router, prefix=api_prefix)
    # 记忆管理 + 画像(S4 需求 3a,用户态 JWT)
    app.include_router(memory_router, prefix=api_prefix)
    # 主动中心 + 主动设置(S6 需求 3c,用户态 JWT)
    app.include_router(proactive_router, prefix=api_prefix)
    return app


# 【RAG-02】以 uvicorn 启动 HTTP 进程,监听 settings.port。
#
# 【执行流程】先按配置初始化日志(服务名 rag-http),再把 create_app() 造好的 app 交给
# uvicorn 常驻运行;host 固定 0.0.0.0 方便容器外访问。因为 SSE 是长连接,滚动重启时
# timeout_graceful_shutdown=10:最多等 10 秒让存量流收尾,超时强断,客户端重连后
# 靠 Last-Event-ID 续传,不会丢事件。
def run() -> None:
    """console script 入口:rag-http。"""
    settings = get_settings()
    setup_logging("rag-http", settings.log_level)
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=settings.port,
        log_level=settings.log_level.lower(),
        # SSE 是长连接:滚动重启时最多等 10s 优雅收尾,超时强断(客户端会重连补发)
        timeout_graceful_shutdown=10,
    )
