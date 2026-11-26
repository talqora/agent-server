"""game 路由:生成提交 / SSE 进度流(断线补发)/ 快照 / 产物试玩 / 作品列表。

路径设计(对齐 rag-server 的 runs 模式,前缀 /api/game):
- POST /api/game/generate            提交一句话需求,入队生成,立即返回 runId(202);
- GET  /api/game/runs/:id/stream     SSE:支持 Last-Event-ID 断线补发(同 rag 语义);
- GET  /api/game/runs/:id            快照(状态 + 全量事件);
- GET  /api/game/games/:id/play      产物试玩(单文件 HTML,手机扫码/链接即点即玩);
- GET  /api/game/games               我的作品列表(kind=game 且已完成的 run)。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from agent_core.queue import RunJob
from agent_core.run_engine import (
    TERMINAL_EVENT_TYPES,
    RunEventRecord,
    event_to_wire,
    isoformat_ms,
)
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sse_starlette.sse import EventSourceResponse

from game_server.db.models import Run
from game_server.deps import CtxDep, CurrentUserId, ProducerDep, SessionDep
from game_server.errors import NotFoundError
from game_server.mechanisms.kinds import RUN_JOB_KIND_GAME
from game_server.modules.game.schemas import GenerateRequest
from game_server.modules.game.service import artifact_root, play_url

router = APIRouter(tags=["game"])

_ARTIFACT_FILE = "index.html"


@router.post("/game/generate", status_code=202)
async def generate(
    body: GenerateRequest,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    """提交一句话需求,入队生成,返回 runId 供前端订阅进度。"""
    run = await ctx.run_engine.create_run(user_id=user_id, kind=RUN_JOB_KIND_GAME, task=body.prompt)
    await producer.send(RunJob(run_id=run.run_id, user_id=user_id, kind=RUN_JOB_KIND_GAME))
    return JSONResponse(content={"runId": run.run_id})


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


@router.get("/game/runs/{run_id}/stream")
async def stream(
    run_id: str,
    request: Request,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> EventSourceResponse:
    """订阅某个生成 run 的实时事件流(SSE,支持 Last-Event-ID 断线回放)。"""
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


@router.get("/game/runs/{run_id}")
async def snapshot(run_id: str, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """运行快照:状态 + 全量事件(落库行形状)。"""
    snap = await ctx.run_engine.get_snapshot(run_id)
    if snap is None or snap[0].user_id != user_id:
        raise NotFoundError("运行不存在或无权访问")
    run, events = snap
    return JSONResponse(
        content={
            "run": {
                "runId": run.run_id,
                "kind": run.kind,
                "status": run.status,
                "progressMsg": run.progress_msg,
                "createdAt": isoformat_ms(run.created_at),
                "task": run.task,
                "playUrl": play_url(run.run_id) if run.status == "completed" else None,
            },
            "events": [event_to_wire(e) for e in events],
        }
    )


@router.get("/game/games/{run_id}/play", response_class=HTMLResponse)
async def play(run_id: str, user_id: CurrentUserId, ctx: CtxDep) -> HTMLResponse:
    """产物试玩:直接返回生成的单文件 HTML(分享链接的落点)。"""
    run = await ctx.run_engine.get_run(run_id)
    if run is None or run.user_id != user_id:
        raise NotFoundError("运行不存在或无权访问")
    artifact = artifact_root(ctx.settings) / run_id / _ARTIFACT_FILE
    if not artifact.is_file():
        raise NotFoundError("产物不存在(生成未完成或已清理)")
    return HTMLResponse(content=artifact.read_text(encoding="utf-8"))


@router.get("/game/games")
async def list_games(user_id: CurrentUserId, ctx: CtxDep, session: SessionDep) -> JSONResponse:
    """我的作品列表:kind=game 且已完成的生成(按创建时间倒序)。"""
    rows = (
        await session.scalars(
            select(Run)
            .where(Run.user_id == user_id, Run.kind == RUN_JOB_KIND_GAME, Run.status == "completed")
            .order_by(Run.created_at.desc())
            .limit(50)
        )
    ).all()
    return JSONResponse(
        content={
            "games": [
                {
                    "runId": row.run_id,
                    "task": row.task,
                    "playUrl": play_url(row.run_id),
                    "createdAt": isoformat_ms(row.created_at),
                }
                for row in rows
            ]
        }
    )
