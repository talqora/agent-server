"""HTTP 进程入口:FastAPI app 装配 + uvicorn 启动。

角色:接请求(Agent 面板 CRUD、知识管理、biz 事件 webhook);
重活入队(Pulsar)交给 worker 进程。
"""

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
from rag_server.modules.agents.router import router as agents_router
from rag_server.modules.auth.router import router as auth_router
from rag_server.modules.bridge.router import router as bridge_router
from rag_server.modules.health.router import router as health_router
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

    # 路由(全局前缀 /api):
    # - health:探活
    # - auth:本地注册/登录 + /auth/me 一键鉴权
    # - bridge:biz 内部 webhook(/api/internal/agent/events,X-Agent-Token)
    # - agents:我的 Agent 面板 CRUD + 知识管理(用户态 JWT)
    api_prefix = "/api"
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(auth_router, prefix=api_prefix)
    app.include_router(bridge_router, prefix=api_prefix)
    app.include_router(agents_router, prefix=api_prefix)
    return app


def run() -> None:
    """console script 入口:rag-http。"""
    settings = get_settings()
    setup_logging("rag-http", settings.log_level)
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=settings.port,
        log_level=settings.log_level.lower(),
        timeout_graceful_shutdown=10,
    )
