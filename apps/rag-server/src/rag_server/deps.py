"""FastAPI 依赖:上下文 / 数据库会话 / 当前用户(鉴权)/ 队列生产者。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Annotated

from agent_core.auth import TokenClaims, UnauthorizedError
from agent_core.billing import billing_subject
from agent_core.queue import RunJobProducer
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from rag_server.context import CoreContext

# 当前请求的用户 agent-token 原文(S3 聊天参考工具转发生效):
# 本请求上下文中,agent 工具(biz 内部拉取需要)与聊天索引开启端点
# (批量历史建索引)都经此 contextvar 取 token,biz 侧验签拿 sub。
user_agent_token: ContextVar[str | None] = ContextVar("user_agent_token", default=None)


def get_ctx(request: Request) -> CoreContext:
    """进程上下文(启动时装配,挂在 app.state)。"""
    ctx: CoreContext = request.app.state.ctx
    return ctx


CtxDep = Annotated[CoreContext, Depends(get_ctx)]


def get_producer(request: Request) -> RunJobProducer:
    """任务队列生产者(HTTP 进程启动时建立)。"""
    producer: RunJobProducer = request.app.state.producer
    return producer


ProducerDep = Annotated[RunJobProducer, Depends(get_producer)]


async def get_session(ctx: CtxDep) -> AsyncIterator[AsyncSession]:
    """请求级数据库会话。"""
    async with ctx.session_factory() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _extract_token(request: Request) -> str:
    """从 Authorization: Bearer 或 SSE 兜底 ?access_token= 提取 token。"""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    query_token = request.query_params.get("access_token", "")
    if query_token:
        return query_token
    raise UnauthorizedError("缺少 token")


async def get_current_user(request: Request, ctx: CtxDep) -> int:
    """验签并解析本地用户 id(RS256/JWKS 或 HS256 兜底)。

    外部 IdP token(带 iss)走联合身份零接触映射;本地 token 直接用 sub。
    计费身份:外部 token 把 sub(biz 用户 id)放进 billing_subject contextvar,
    本请求内的 LLM 调用据此查额度/上报;本地 token 无 biz 映射,不参与计费。
    """
    token = _extract_token(request)
    claims: TokenClaims = ctx.jwt_verifier.verify(token)

    if claims.iss:
        billing_subject.set(str(claims.sub))
        # 外部 IdP token(RS256 agent-token):存原文,供工具/索引转发生效
        user_agent_token.set(token)
        return await ctx.federated.resolve_local_user_id(
            issuer=claims.iss,
            subject=claims.sub,
            username_hint=claims.username or None,
        )
    billing_subject.set(None)
    user_agent_token.set(None)
    try:
        return int(claims.sub)
    except ValueError as e:
        raise UnauthorizedError("token sub 不是本地用户 id") from e


CurrentUserId = Annotated[int, Depends(get_current_user)]
