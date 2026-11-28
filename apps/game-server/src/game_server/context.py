"""进程上下文装配:HTTP 与 worker 两个入口共享的核心依赖。

装配顺序 = 依赖顺序;关闭顺序相反。所有连接在启动时建立(配置即启动断言)。
与 rag-server 的差异:game 服务无向量检索需求,不装配 Milvus。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from agent_core.auth import JwtVerifier
from agent_core.billing import BillingClient, UsageReporter
from agent_core.db import make_engine, make_session_factory
from agent_core.events import EventBus
from agent_core.federated import FederatedIdentity
from agent_core.llm import LlmClient
from agent_core.redis import RedisClient
from agent_core.run_engine import RunEngine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from game_server.db.adapters import SqlAlchemyRunRepository, SqlAlchemyUserStore
from game_server.settings import Settings

logger = logging.getLogger("game_server.context")


@dataclass
class CoreContext:
    """两个角色(HTTP / worker)共享的核心依赖。"""

    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: RedisClient
    event_bus: EventBus
    jwt_verifier: JwtVerifier
    federated: FederatedIdentity
    run_engine: RunEngine
    llm: LlmClient
    # token 计费:调用前查额度/调用后上报(billing_enabled=false 时为 None)
    usage_reporter: UsageReporter | None
    billing_client: BillingClient | None


async def build_core(settings: Settings) -> CoreContext:
    """建立核心上下文:DB / Redis / LLM / 鉴权 / 运行引擎。"""
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    redis = RedisClient(settings.redis_url)
    await redis.connect()

    event_bus = EventBus(redis, channel_prefix=settings.service_name)
    run_engine = RunEngine(repo=SqlAlchemyRunRepository(session_factory), bus=event_bus)

    user_store = SqlAlchemyUserStore(session_factory)
    jwt_verifier = JwtVerifier(
        jwks_uri=settings.oauth_jwks_uri,
        issuer=settings.oauth_issuer,
        hs_secret=settings.jwt_secret,
    )
    federated = FederatedIdentity(user_store)

    # token 计费装配(与 rag-server 同构):HTTP 用 JWT sub,worker 用 resolver 反查。
    billing_client: BillingClient | None = None
    usage_reporter: UsageReporter | None = None
    if settings.billing_enabled:
        billing_client = BillingClient(
            settings.biz_billing_base_url, settings.billing_internal_token
        )
        usage_reporter = UsageReporter(billing_client, subject_resolver=user_store.find_subject_by_id)

    llm = LlmClient(
        base_url=settings.resolved_llm_base_url,
        api_key=settings.llm_api_key,
        chat_model=settings.llm_chat_model,
        # game 服务只用 chat,不用 embedding;随便一个占位即可
        embed_model=settings.llm_chat_model,
        timeout_s=settings.llm_timeout_seconds,
        usage_reporter=usage_reporter,
    )

    logger.info(
        "核心上下文就绪(env=%s, db=%s, billing=%s)",
        settings.env,
        engine.url.render_as_string(hide_password=True),
        "on" if usage_reporter is not None else "off",
    )
    return CoreContext(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis,
        event_bus=event_bus,
        jwt_verifier=jwt_verifier,
        federated=federated,
        run_engine=run_engine,
        llm=llm,
        usage_reporter=usage_reporter,
        billing_client=billing_client,
    )


async def close_core(ctx: CoreContext) -> None:
    """释放核心上下文资源(顺序与建立相反)。"""
    await ctx.llm.close()
    if ctx.billing_client is not None:
        await ctx.billing_client.close()
    await ctx.redis.close()
    await ctx.engine.dispose()
    logger.info("核心上下文已释放")
