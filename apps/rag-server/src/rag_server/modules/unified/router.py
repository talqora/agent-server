"""统一智能体入口(Phase 1:意图路由收敛):一个入口 + 意图识别 + 分级执行。

POST /api/chat(UnifiedChatReq{query, sessionId, topK?}):
- **会话容器复用 Conversation**(不新建 TaskSession):
  fast path 强绑 Conversation/Message(历史/引用/标题回填),选 Conversation 让
  fast path 直接复用 ChatService 零改动;agent path 的 run 经新增
  runs.conversation_id 归组,对旧 /agent/tasks(task_session_id)零影响。
- L1/L2 意图路由(见 routing.py)→ fast path 复用 ChatService 流式直答(不产生
  Pulsar 消息)/ agent path 存提问 → create_run → 入队 → SSE 桥接 run 事件流。
- 每次请求的路由决策落库 route_decisions(intent/path/confidence/reason/耗时)。

事件形状(前端统一消费同一条 SSE 流):
- fast:token(逐字)/ done(messageId + citations)/ error —— 与 /conversations 一致;
- agent:run_created(首帧,含 runId)→ 桥接 run 事件(run_started/tool_called/
  tool_result/final_answer/run_completed/run_failed),event 名即事件类型。
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator

from agent_core.queue import RUN_JOB_KIND_AGENT, RunJob
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from sqlalchemy import func, update

from rag_server.contracts import ChatRunCreatedEvent, UnifiedChatReq, wire
from rag_server.db.models import Conversation, Message
from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.errors import BadRequestError
from rag_server.modules.conversations.chat import ChatService
from rag_server.modules.conversations.service import ConversationsService
from rag_server.modules.unified.routing import (
    AGENT_PATH,
    IntentRouter,
    RouteDecision,
    RouteDecisionStore,
)
from rag_server.shared.retrieval import RagRetriever
from rag_server.shared.run_bridge import bridge_run_events
from rag_server.shared.sse import sse_frame

logger = logging.getLogger("rag_server.unified")

router = APIRouter(tags=["chat"])

QUERY_MAX_CHARS = 2000

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _chat_service(ctx: CtxDep) -> ChatService:
    """与 conversations 路由同构的 ChatService 装配(fast path 复用)。"""
    return ChatService(
        session_factory=ctx.session_factory,
        llm=ctx.llm,
        retriever=RagRetriever(session_factory=ctx.session_factory, llm=ctx.llm, vector=ctx.vector),
        conversations=ConversationsService(ctx.session_factory),
        settings=ctx.settings,
    )


# 【RAG-08】统一入口:校验参数与会话归属,做一次意图路由,再分派 fast / agent 两条路。
#
# 【执行流程】先剥空格校验 query 非空、不超过 2000 字符、topK 在 1-20 之间;然后
# ensure_owned 确认会话属于本人 —— 这一步放在切换成 SSE 响应头之前,失败还能返回干净的
# 404 JSON;接着用 perf_counter 计时长调 IntentRouter.route 拿决策(耗时记成 latency_ms);
# 最后按 decision.path 分派:agent 走 _agent_path(入队 + 桥接事件流),其余走 _fast_path。
@router.post("/chat")
async def unified_chat(
    req: UnifiedChatReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> StreamingResponse:
    """统一智能体入口:路由 → fast(直答)或 agent(入队 + 事件流桥接)。

    预检归属:在切到 SSE 头之前抛,失败可返回干净的 404 JSON。
    """
    query = (req.query or "").strip()
    if not query:
        raise BadRequestError("query 不能为空")
    if len(query) > QUERY_MAX_CHARS:
        raise BadRequestError(f"query 过长(上限 {QUERY_MAX_CHARS} 字符)")
    if req.top_k is not None and not (1 <= req.top_k <= 20):
        raise BadRequestError("topK 需在 1-20 之间")

    conversations = ConversationsService(ctx.session_factory)
    conv = await conversations.ensure_owned(user_id, req.session_id)

    intent_router = IntentRouter(llm=ctx.llm)
    store = RouteDecisionStore(ctx.session_factory)

    started = time.perf_counter()
    decision = await intent_router.route(query)
    latency_ms = int((time.perf_counter() - started) * 1000)

    if decision.path == AGENT_PATH:
        return await _agent_path(
            ctx=ctx,
            producer=producer,
            user_id=user_id,
            conv=conv,
            query=query,
            decision=decision,
            store=store,
            latency_ms=latency_ms,
        )
    return await _fast_path(
        ctx=ctx,
        user_id=user_id,
        conv=conv,
        query=query,
        top_k=req.top_k,
        decision=decision,
        store=store,
        latency_ms=latency_ms,
    )


# 【RAG-11】fast path:先落路由决策,再复用 ChatService 流式直答,不产生 Pulsar 消息。
#
# 【执行流程】先把决策写进 route_decisions(评测留痕),再造 ChatService(检索器+LLM+
# 会话服务装配好);返回的 StreamingResponse 里 event_stream 是异步生成器:每拿到一个
# 事件 dict 就用 sse_frame 包一帧推给前端 —— token 逐字推,最后一帧 done 带 messageId
# 与 citations;生成中途抛异常就转成一帧 error 结束,因为响应头已经发出,只能用流内
# 事件报错,不能改 HTTP 状态码。
async def _fast_path(
    *,
    ctx: CtxDep,
    user_id: int,
    conv: Conversation,
    query: str,
    top_k: int | None,
    decision: RouteDecision,
    store: RouteDecisionStore,
    latency_ms: int,
) -> StreamingResponse:
    """fast path:复用 ChatService 流式直答,不产生 Pulsar 消息。"""
    await _save_decision(
        store,
        user_id=user_id,
        session_id=conv.id,
        query=query,
        decision=decision,
        latency_ms=latency_ms,
    )
    chat = _chat_service(ctx)

    async def event_stream() -> AsyncIterator[str]:
        try:
            async for event in chat.stream_answer(
                user_id=user_id,
                conversation_id=conv.id,
                query=query,
                top_k=top_k,
            ):
                yield sse_frame(str(event["type"]), event)
        except Exception as exc:
            yield sse_frame("error", {"message": str(exc) or "生成失败"})

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)


async def _agent_path(
    *,
    ctx: CtxDep,
    producer: ProducerDep,
    user_id: int,
    conv: Conversation,
    query: str,
    decision: RouteDecision,
    store: RouteDecisionStore,
    latency_ms: int,
) -> StreamingResponse:
    """agent path:存提问 → 建 run(挂 conversation)→ 入队 → SSE 桥接 run 事件流。"""
    # 【RAG-14】把用户提问落进会话表,并回填标题 / 刷新排序时间。
    #
    # 【执行流程】先单开一个 session 插入 role=user 的 Message 并提交(与 fast path 顺序一致,
    # 保证回答回来时会话里已有这次提问);再开一个 session 更新 Conversation:标题还是默认的
    # "新对话"就用提问前 64 字回填,否则只把 updated_at 推到现在供列表排序。
    # 两段分开提交,是为了中途失败也至少留下提问,不需要整段回滚。
    # 统一会话历史:与 fast path 一致先落用户提问(assistant 答案回写是 Phase 2)
    async with ctx.session_factory() as session:
        session.add(Message(conversation_id=conv.id, role="user", content=query))
        await session.commit()
    # 标题回填 / bump updatedAt(与 ChatService 尾部逻辑对齐)
    async with ctx.session_factory() as session:
        values: dict[str, object] = (
            {"title": query[:64]} if conv.title == "新对话" else {"updated_at": func.now()}
        )
        await session.execute(
            update(Conversation).where(Conversation.id == conv.id).values(**values)
        )
        await session.commit()

    # 【RAG-15】建 run 并把 agent 作业投进 Pulsar 队列。
    #
    # 【执行流程】create_run 落一行 runs(kind=agent_task,带上 conversation_id 把 run 归到
    # 这个会话,对旧 /agent/tasks 用 task_session_id 归组的方式零影响),拿到 run_id;
    # producer.send 投递一条 RunJob,worker 消费后才会真正跑工具编排 —— 所以这里只是"受理",
    # 真正的答案由 worker 通过事件流回传;最后把 run_id 一并写进路由决策,方便按 run 复盘。
    run = await ctx.run_engine.create_run(
        user_id=user_id,
        kind="agent_task",
        task=query[:255],
        conversation_id=conv.id,
    )
    # 服务委托(OBO):不转发/不存储用户凭证。run 本身即「用户已授权」的证据,
    # worker 侧经 user_store.find_subject_by_id 反查 actAs 声明(见 17 号设计文档)。
    await producer.send(RunJob(run_id=run.run_id, user_id=user_id, kind=RUN_JOB_KIND_AGENT))
    await _save_decision(
        store,
        user_id=user_id,
        session_id=conv.id,
        query=query,
        decision=decision,
        latency_ms=latency_ms,
        run_id=run.run_id,
    )

    # 【RAG-16】把 worker 侧的 run 事件流搬进本次 HTTP 响应,前端只消费一条 SSE 流。
    #
    # 【执行流程】生成器先吐一帧 run_created(带 runId,前端记下它,断线后可用
    # /runs/:runId/stream 续传),再交给 bridge_run_events 持续产出 run_started /
    # tool_called / tool_result / final_answer / run_completed 等事件,event 名直接用事件类型,
    # 前端按名分支渲染;异常同样降级成一帧 error(此时响应头已发出,只能走流内报错)。
    async def event_stream() -> AsyncIterator[str]:
        try:
            yield sse_frame("run_created", wire(ChatRunCreatedEvent(run_id=run.run_id)))
            async for wire_ev in bridge_run_events(ctx.run_engine, ctx.event_bus, run.run_id):
                yield sse_frame(str(wire_ev.get("eventType", "message")), wire_ev)
        except Exception as exc:
            yield sse_frame("error", {"message": str(exc) or "生成失败"})

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)


async def _save_decision(
    store: RouteDecisionStore,
    *,
    user_id: int,
    session_id: int,
    query: str,
    decision: RouteDecision,
    latency_ms: int,
    run_id: str | None = None,
) -> None:
    """路由决策落库(评测留痕)。落库失败只记日志,不阻断主流程。"""
    try:
        await store.save(
            user_id=user_id,
            session_id=session_id,
            query=query,
            decision=decision,
            latency_ms=latency_ms,
            run_id=run_id,
        )
    except Exception:
        logger.exception("路由决策落库失败 user=%s session=%s", user_id, session_id)
