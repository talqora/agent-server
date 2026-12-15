"""runs 路由:demo 提交 / SSE 事件流(断线补发)/ 快照。

与 Node 版逐条对齐(apps/node-server/src/modules/runs/runs.controller.ts):
- POST /api/runs/demo      造一个演示作业入队,立即返回 runId(202);
- GET  /api/runs/:id/stream SSE:支持 Last-Event-ID(或 ?lastEventId=)断线补发,
  **先订阅、后补发**,补发期间到达的实时事件由 Redis 连接缓冲,随后按 watermark 去重,
  保证"补缺 → 实时"无缝且不重号;终态事件收到即收尾;
- GET  /api/runs/:id        快照(状态 + 全量事件)。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from agent_core.queue import RUN_JOB_KIND_DEMO, RunJob
from agent_core.run_engine import (
    TERMINAL_EVENT_TYPES,
    RunEventRecord,
    event_to_wire,
    isoformat_ms,
)
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from rag_server.contracts import AgentRun, RunEventRow, RunIdResp, RunSnapshotResp, wire
from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.errors import NotFoundError

router = APIRouter(tags=["runs"])


# 【RAG-33】入队一个演示作业,用来验证"建 run → 队列消费 → 事件流"整条链路。
#
# 【执行流程】create_run 落一行 kind=agent_task 的 run,producer.send 却发一条 kind=demo 的
# RunJob —— run.kind 与 job.kind 故意不同:worker 里 demo 和真实 agent 任务的 run.kind 都是
# agent_task,只能靠入队时的 job.kind 区分;接口立刻返回 runId,前端拿它订阅
# /api/runs/:runId/stream 观察四个假步骤(parsing/chunking/embedding/indexing)推上来。
@router.post("/runs/demo", status_code=202)
async def demo(user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep) -> JSONResponse:
    """入队一个演示作业,返回 runId 供前端订阅进度。"""
    run = await ctx.run_engine.create_run(user_id=user_id, kind="agent_task", task="demo job")
    await producer.send(RunJob(run_id=run.run_id, user_id=user_id, kind=RUN_JOB_KIND_DEMO))
    return JSONResponse(content=wire(RunIdResp(run_id=run.run_id)))


def _parse_since_seq(request: Request) -> int:
    """断线重连的起点:优先 Last-Event-ID 头,其次 ?lastEventId= 查询参数。"""
    header = request.headers.get("last-event-id")
    query = request.query_params.get("lastEventId")
    raw = header if header is not None else query
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _frame_from_record(ev: RunEventRecord) -> dict[str, Any]:
    return {
        "id": str(ev.sequence_no),
        "event": ev.event_type,
        "data": json.dumps(event_to_wire(ev), ensure_ascii=False),
    }


def _frame_from_wire(ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(ev.get("sequenceNo", 0)),
        "event": str(ev.get("eventType", "message")),
        "data": json.dumps(ev, ensure_ascii=False),
    }


# 【RAG-31】订阅某个 run 的 SSE 事件流,支持断线后从 Last-Event-ID 续传。
#
# 【执行流程】先 get_run 校验 run 存在且属于本人(否则 404),从 Last-Event-ID 头或
# ?lastEventId= 解析起点 since_seq;event_stream 里必须"先订阅、后补发":先 subscribe_run
# 让此后到达的实时事件进 Redis 连接缓冲,再 get_events_since 补发缺失事件并推进 watermark;
# 补发完若 run 已是终态就直接收尾,否则转实时消费、只发 seq > watermark 的事件(去重),
# 遇终态 return,finally 关订阅;EventSourceResponse 的 ping=15 每 15 秒发心跳,防代理掐掉空闲连接。
@router.get("/runs/{run_id}/stream")
async def stream(
    run_id: str,
    request: Request,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> EventSourceResponse:
    """订阅某个 run 的实时事件流(SSE,支持 Last-Event-ID 断线回放)。"""
    run = await ctx.run_engine.get_run(run_id)
    if run is None or run.user_id != user_id:
        raise NotFoundError("运行不存在或无权访问")
    since_seq = _parse_since_seq(request)
    terminal = run.status in ("completed", "failed")

    async def event_stream() -> AsyncIterator[dict[str, Any]]:
        # 先订阅:此刻起到达的实时事件进入 Redis 连接缓冲(不会被丢)
        subscription = await ctx.event_bus.subscribe_run(run_id)
        watermark = since_seq
        try:
            # 再补发断线期间缺失的事件(与缓冲中的实时事件按 watermark 去重)
            missed = await ctx.run_engine.get_events_since(run_id, since_seq)
            for ev in missed:
                watermark = ev.sequence_no
                yield _frame_from_record(ev)
                if ev.event_type in TERMINAL_EVENT_TYPES:
                    return
            # 接入时 run 已是终态且事件已补齐:不会再有新消息,主动收尾
            if terminal:
                return
            # 转入实时:读取缓冲 + 持续推送
            async for wire_ev in subscription.events():
                seq = int(wire_ev.get("sequenceNo", 0))
                if seq <= watermark:
                    continue
                watermark = seq
                yield _frame_from_wire(wire_ev)
                if wire_ev.get("eventType") in TERMINAL_EVENT_TYPES:
                    return
        finally:
            await subscription.close()

    return EventSourceResponse(
        event_stream(),
        ping=15,
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


# 【RAG-32】返回 run 快照:状态 + 全量已落库事件,供前端刷新页面时一次性补齐。
#
# 【执行流程】get_snapshot 一次取 run 与它的事件,校验 run 属于本人(否则 404);
# 再逐字段转成 AgentRun / RunEventRow 线格式(时间统一 isoformat_ms、字段 camelCase),
# 与 SSE 推送的 data 形状一致,于是前端刷新后可以用同一套渲染逻辑重放整段过程。
@router.get("/runs/{run_id}")
async def snapshot(run_id: str, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """运行快照:状态 + 全量事件(落库行形状)。"""
    snap = await ctx.run_engine.get_snapshot(run_id)
    if snap is None or snap[0].user_id != user_id:
        raise NotFoundError("运行不存在或无权访问")
    run, events = snap
    payload = RunSnapshotResp(
        run=AgentRun(
            run_id=run.run_id,
            kind=run.kind,
            status=run.status,
            progress_msg=run.progress_msg,
            created_at=isoformat_ms(run.created_at),
            task=run.task,
        ),
        events=[RunEventRow.from_dict(event_to_wire(e)) for e in events],
    )
    return JSONResponse(content=wire(payload))
