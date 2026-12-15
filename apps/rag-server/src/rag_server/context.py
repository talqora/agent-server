"""进程上下文装配:HTTP 与 worker 两个入口共享的核心依赖。

装配顺序 = 依赖顺序;关闭顺序相反。所有连接在启动时建立(配置即启动断言)。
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
from agent_core.vector import MilvusVectorStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from rag_server.db.adapters import SqlAlchemyRunRepository, SqlAlchemyUserStore
from rag_server.modules.bridge.client import BizClient
from rag_server.modules.chat_index.service import ChatIndexService
from rag_server.modules.chat_index.store import ChatIndexStore
from rag_server.modules.memory.service import MemoryService
from rag_server.modules.memory.store import MemoryStore
from rag_server.modules.proactive.service import ProactiveService
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.context")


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
    vector: MilvusVectorStore
    # token 计费:调用前查额度/调用后上报(billing_enabled=false 时为 None)
    usage_reporter: UsageReporter | None
    billing_client: BillingClient | None
    # biz 桥接出站客户端(拉消息/bot 发消息/开关同步;biz_base_url 为空时不装配)
    biz_client: BizClient | None
    # 聊天索引(S3 面板聊天参考:开关编排 + Milvus agent_chat_index)
    chat_index: ChatIndexService
    # 记忆体系(S4:画像 + 长期记忆提取/检索,worker 与 HTTP 共用)
    memories: MemoryService
    # 主动引擎(S6:感知事件决策 + 提醒/起草/受控代答)
    proactive: ProactiveService
    # 用户存储(服务委托 OBO:本地 id → biz subject 反查,worker 侧 actAs 声明来源)
    user_store: SqlAlchemyUserStore


# 【RAG-03】按依赖顺序建立 HTTP 与 worker 共用的核心上下文(所有连接在启动期就绪)。
#
# 【执行流程】先建数据库引擎与 session 工厂,再连 Redis 并据此造 EventBus(跨进程广播
# run 事件)和 RunEngine(落库 run 与事件,并负责广播);随后造 Milvus 向量库客户端并
# ensure_collection(幂等:缺就建集合+索引+load,不可达直接启动失败);再建 JWT 验签器、
# 联合身份映射、计费客户端与 LLM 客户端(计费开关关闭时 usage_reporter 为 None,
# LLM 调用就不查额度也不上报);最后打一行就绪日志并把这些对象装进 CoreContext 返回。
async def build_core(settings: Settings) -> CoreContext:
    """建立核心上下文:DB / Redis / Milvus / LLM / 鉴权 / 运行引擎。"""
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    redis = RedisClient(settings.redis_url)
    await redis.connect()

    event_bus = EventBus(redis, channel_prefix=settings.service_name)
    run_engine = RunEngine(repo=SqlAlchemyRunRepository(session_factory), bus=event_bus)

    vector = MilvusVectorStore(
        address=settings.milvus_address,
        token=settings.milvus_token,
        collection=settings.milvus_collection,
        vector_size=settings.milvus_vector_size,
    )
    # 幂等:建集合(如缺)+ 索引 + load(检索前置条件);Milvus 不可达 → 启动失败(同 Node 版)
    await vector.ensure_collection()

    user_store = SqlAlchemyUserStore(session_factory)
    jwt_verifier = JwtVerifier(
        jwks_uri=settings.oauth_jwks_uri,
        issuer=settings.oauth_issuer,
        hs_secret=settings.jwt_secret,
    )
    federated = FederatedIdentity(user_store)

    # token 计费装配:HTTP 路径直接用 JWT 的 sub(biz 用户 id);
    # worker 路径把本地 user id 经 resolver 反查成 biz subject。
    billing_client: BillingClient | None = None
    usage_reporter: UsageReporter | None = None
    if settings.billing_enabled:
        billing_client = BillingClient(
            settings.biz_billing_base_url, settings.billing_internal_token
        )
        usage_reporter = UsageReporter(
            billing_client, subject_resolver=user_store.find_subject_by_id
        )

    # biz 桥接装配(S1 底座):biz_base_url 非空才建出站客户端;S2 编排消费它。
    biz_client: BizClient | None = None
    if settings.biz_base_url:
        biz_client = BizClient(settings.biz_base_url, settings.agent_internal_token)

    llm = LlmClient(
        base_url=settings.resolved_llm_base_url,
        api_key=settings.llm_api_key,
        chat_model=settings.llm_chat_model,
        embed_model=settings.llm_embed_model,
        timeout_s=settings.llm_timeout_seconds,
        embed_base_url=settings.llm_embed_base_url,
        embed_api_key=settings.llm_embed_api_key,
        usage_reporter=usage_reporter,
    )

    # 聊天索引装配(S3):独立 Milvus 集合 agent_chat_index,启动即幂等建集合;
    # 依赖 llm(embed),故在 LlmClient 之后装配。
    chat_index_store = ChatIndexStore(
        address=settings.milvus_address,
        token=settings.milvus_token,
        vector_size=settings.milvus_vector_size,
    )
    await chat_index_store.ensure_collection()
    chat_index = ChatIndexService(
        session_factory=session_factory,
        llm=llm,
        settings=settings,
        store=chat_index_store,
        biz=biz_client,
        federated=federated,
        federated_issuer=settings.oauth_issuer,
    )

    # 记忆体系装配(S4):独立 Milvus 集合 agent_memories。
    memory_store = MemoryStore(
        address=settings.milvus_address,
        token=settings.milvus_token,
        vector_size=settings.milvus_vector_size,
    )
    await memory_store.ensure_collection()
    memories = MemoryService(
        session_factory=session_factory,
        llm=llm,
        settings=settings,
        store=memory_store,
        federated=federated,
        federated_issuer=settings.oauth_issuer,
    )

    # 主动引擎装配(S6):决策与行动依赖 biz 通道、记忆与联合身份。
    proactive = ProactiveService(
        session_factory=session_factory,
        llm=llm,
        settings=settings,
        biz=biz_client,
        memories=memories,
        federated=federated,
        federated_issuer=settings.oauth_issuer,
    )

    logger.info(
        "核心上下文就绪(env=%s, db=%s, milvus=%s/%s, billing=%s)",
        settings.env,
        engine.url.render_as_string(hide_password=True),
        settings.milvus_address,
        settings.milvus_collection,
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
        vector=vector,
        usage_reporter=usage_reporter,
        billing_client=billing_client,
        biz_client=biz_client,
        chat_index=chat_index,
        memories=memories,
        proactive=proactive,
        user_store=user_store,
    )


# 【RAG-36】按建立的相反顺序释放上下文资源(进程退出时由 lifespan / worker 调用)。
#
# 【执行流程】先关 LLM 的 HTTP 连接池,再关计费客户端(两者都持长连接),然后关 Redis,
# 最后 dispose 数据库引擎把连接全部还掉;顺序与 build_core 相反,是因为上层对象依赖下层,
# 先关下层会让上层在收尾时踩到已关闭的连接。这里不做异常兜底,关闭失败向上抛给调用方记录。
async def close_core(ctx: CoreContext) -> None:
    """释放核心上下文资源(顺序与建立相反)。"""
    await ctx.llm.close()
    if ctx.billing_client is not None:
        await ctx.billing_client.close()
    if ctx.biz_client is not None:
        await ctx.biz_client.close()
    await ctx.redis.close()
    await ctx.engine.dispose()
    logger.info("核心上下文已释放")
