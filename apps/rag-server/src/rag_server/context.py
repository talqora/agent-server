"""进程上下文装配:HTTP 与 worker 两个入口共享的核心依赖。

装配顺序 = 依赖顺序;关闭顺序相反。所有连接在启动时建立(配置即启动断言)。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from agent_core.auth import JwtVerifier
from agent_core.billing import BillingClient, UsageReporter
from agent_core.db import make_engine, make_session_factory
from agent_core.federated import FederatedIdentity
from agent_core.llm import LlmClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from rag_server.db.adapters import SqlAlchemyUserStore
from rag_server.modules.bridge.client import BizClient
from rag_server.modules.knowledge.document_storage import DocumentStorage, S3DocumentStorage
from rag_server.modules.knowledge.group_message_store import GroupMessageVectorStore
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.context")


@dataclass
class CoreContext:
    """两个角色(HTTP / worker)共享的核心依赖。"""

    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    jwt_verifier: JwtVerifier
    federated: FederatedIdentity
    llm: LlmClient
    # 知识库向量库(Milvus knowledge_base_chunks;owner+kb_id 过滤)
    knowledge_store: KnowledgeChunkStore
    # L2 群消息片段向量库(Milvus group_message_chunks;conversation_id 强过滤)
    group_message_vector_store: GroupMessageVectorStore | None
    # 知识库原始文档对象存储(COS/S3 兼容)
    document_storage: DocumentStorage
    # token 计费:调用前查额度/调用后上报(billing_enabled=false 时为 None)
    usage_reporter: UsageReporter | None
    billing_client: BillingClient | None
    # biz 桥接出站客户端(身份开通/群应答拉发消息;biz_base_url 为空时不装配)
    biz_client: BizClient | None
    # 本地用户存储(联合身份映射 / 本地 id → biz subject 反查)
    user_store: SqlAlchemyUserStore


# 【RAG-02】建立进程级核心上下文(HTTP 与 worker 两个入口共用的依赖集合)。
#
# 【执行流程】先建数据库 engine 和会话工厂;再建 AgentKnowledgeStore 并调 ensure_collection
# (幂等:集合不存在就建、存在就校验维度;Milvus 是外部向量数据库,连不上直接启动失败);
# 开启 group_message_index_enabled 时再建群消息向量库 GroupMessageVectorStore 并确保集合存在;
# 接着装配本地用户存储、JWT 验签器、联合身份映射;billing_enabled 为真时装配计费客户端与上报器
# (worker 经 subject_resolver 把本地用户 id 反查成 biz 计费主体);biz_base_url 非空时装配
# BizClient(调 biz 内部端点的出站客户端);最后建 LLM 客户端并返回 CoreContext。
async def build_core(settings: Settings) -> CoreContext:
    """建立核心上下文:DB / Milvus / LLM / 鉴权 / 计费 / biz 客户端。"""
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    index_version = str(getattr(settings, "knowledge_index_version", "v1") or "v1").lower()
    if index_version == "v2":
        # v2 索引:真实摄取(rag-worker)与检索共用含 text+BM25 sparse 的集合/analyzer,
        # 避免 worker 仍写 v1 集合导致真实上传数据检索不到。
        knowledge_store = KnowledgeChunkStore(
            address=settings.milvus_address,
            token=settings.milvus_token,
            collection=str(getattr(settings, "knowledge_collection_v2", "") or "")
            or f"{settings.milvus_collection}_v2",
            vector_size=settings.milvus_vector_size,
            schema_version=2,
            analyzer=str(getattr(settings, "knowledge_bm25_analyzer", "english") or "english"),
        )
    else:
        knowledge_store = KnowledgeChunkStore(
            address=settings.milvus_address,
            token=settings.milvus_token,
            collection=settings.milvus_collection,
            vector_size=settings.milvus_vector_size,
        )
    # 幂等:建集合(如缺)+ 索引 + load(检索前置条件);Milvus 不可达 → 启动失败
    await knowledge_store.ensure_collection()

    group_message_vector_store: GroupMessageVectorStore | None = None
    if bool(getattr(settings, "group_message_index_enabled", True)):
        group_message_vector_store = GroupMessageVectorStore(
            address=settings.milvus_address,
            token=settings.milvus_token,
            collection=settings.group_message_index_collection,
            vector_size=settings.milvus_vector_size,
        )
        await group_message_vector_store.ensure_collection()

    # 原始文档对象存储:配置错误在 Settings 校验阶段即失败;不在启动时强制探活 COS
    document_storage = S3DocumentStorage(
        endpoint=settings.document_s3_endpoint,
        region=settings.document_s3_region,
        bucket=settings.document_s3_bucket,
        access_key=settings.document_s3_access_key,
        secret_key=settings.document_s3_secret_key,
        force_path_style=settings.document_s3_force_path_style,
        connect_timeout=settings.document_s3_connect_timeout_seconds,
        read_timeout=settings.document_s3_read_timeout_seconds,
    )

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

    logger.info(
        "核心上下文就绪(env=%s, db=%s, milvus=%s/%s, document_s3_bucket=%s, billing=%s)",
        settings.env,
        engine.url.render_as_string(hide_password=True),
        settings.milvus_address,
        settings.milvus_collection,
        settings.document_s3_bucket,
        "on" if usage_reporter is not None else "off",
    )
    return CoreContext(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        jwt_verifier=jwt_verifier,
        federated=federated,
        llm=llm,
        knowledge_store=knowledge_store,
        group_message_vector_store=group_message_vector_store,
        document_storage=document_storage,
        usage_reporter=usage_reporter,
        billing_client=billing_client,
        biz_client=biz_client,
        user_store=user_store,
    )


# 【RAG-51】按与建立相反的顺序释放核心上下文资源,供进程退出时调用。
#
# 【执行流程】先关 LLM 客户端,再按需关计费客户端和 biz 客户端,最后 dispose 数据库引擎(释放连接池);
# 顺序与 build_core 相反是为了让上层客户端先断、底层连接池后释放。
async def close_core(ctx: CoreContext) -> None:
    """释放核心上下文资源(顺序与建立相反)。"""
    await ctx.document_storage.close()
    await ctx.llm.close()
    if ctx.billing_client is not None:
        await ctx.billing_client.close()
    if ctx.biz_client is not None:
        await ctx.biz_client.close()
    await ctx.engine.dispose()
    logger.info("核心上下文已释放")
