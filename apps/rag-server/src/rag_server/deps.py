"""FastAPI 依赖:上下文 / 数据库会话 / 当前用户(鉴权)/ 队列生产者。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from agent_core.auth import TokenClaims, UnauthorizedError
from agent_core.billing import billing_subject
from agent_core.queue import RunJobProducer
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from rag_server.context import CoreContext


# 【RAG-04】从 app.state 取出进程级上下文与队列生产者(启动时装配好的单例)。
#
# 【执行流程】get_ctx 直接读 request.app.state.ctx,get_producer 读 app.state.producer ——
# 两者都是 lifespan 启动时挂上去的对象,这里不做创建也不做健康检查;下面的 CtxDep /
# ProducerDep 是 Annotated 别名,处理函数把参数标成 CtxDep 就等于声明"请先调这个依赖再注入",
# 这就是依赖注入(你只声明要什么,构造和传参由框架按声明顺序完成)。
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


def get_eval_producer(request: Request) -> RunJobProducer:
    """独立评测队列生产者(评测与生产任务队列隔离)。"""
    producer: RunJobProducer = request.app.state.eval_producer
    return producer


EvalProducerDep = Annotated[RunJobProducer, Depends(get_eval_producer)]


# 【RAG-05】给每个请求开一个数据库会话,请求结束后自动关闭归还连接。
#
# 【执行流程】async with 打开 session_factory 造的会话并把 session yield 给处理函数;
# 处理结束(流式响应则是流发送完毕)后生成器从 yield 处继续走完 with 块,session 关闭。
# 这里能用 yield 是因为 FastAPI 允许"生成器依赖":yield 前是准备、yield 后是清理,
# 于是处理函数里不用手写 try/finally,也不会出现忘记关会话导致连接池耗尽。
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


# 【RAG-06】验签 token 并把用户身份翻译成本地用户 id,同时登记本次请求的计费身份。
#
# 【执行流程】先从 Authorization: Bearer 头取 token(取不到再兜底 ?access_token=,给
# EventSource 这种不能自定义请求头的 SSE 客户端用,都没有就抛 401);交给 jwt_verifier
# 验签(RS256 + JWKS,失败回落 HS256);若 claims 带 iss(外部 IdP 签发)就走联合身份:
# 把 sub(biz 用户 id)写进 billing_subject 这个 contextvar(同一协程链上隐式传递的变量,
# 本请求内 LLM 调用据此查额度/上报),再由 federated 零接触映射出本地 rag 用户 id;
# 本地 token 无 iss 则清空计费身份,billing_subject 置 None 表示不参与计费。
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
        return await ctx.federated.resolve_local_user_id(
            issuer=claims.iss,
            subject=claims.sub,
            username_hint=claims.username or None,
        )
    billing_subject.set(None)
    try:
        return int(claims.sub)
    except ValueError as e:
        raise UnauthorizedError("token sub 不是本地用户 id") from e


CurrentUserId = Annotated[int, Depends(get_current_user)]
