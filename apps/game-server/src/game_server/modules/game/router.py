"""game 路由:作品会话(多轮交互)/ 生成提交 / SSE 进度流 / 产物试玩 / 分享。

路径设计(前缀 /api/game,见 docs/技术方案/06):
- POST /api/game/generate                    创建作品会话 + 首轮生成 → 202 {sessionId, runId};
- POST /api/game/sessions/:id/messages       追加一轮修改指令 → 202 {runId}(kind=game_edit);
- GET  /api/game/sessions                    我的作品列表(会话维度,按更新时间倒序);
- GET  /api/game/sessions/:id                会话详情:消息历史 + 最新 run 快照;
- GET  /api/game/sessions/:id/play           最新产物试玩(取 current_run_id 的产物);
- POST /api/game/sessions/:id/share          生成/复用分享令牌 → {shareUrl}(鉴权);
- DELETE /api/game/sessions/:id/share        撤销分享,旧链接立即失效(鉴权);
- GET  /api/game/share/:token/play           公开试玩(无鉴权,凭令牌;IP 限流);
- GET  /api/game/runs/:id/stream | /runs/:id 生成/修改轮的事件流与快照(与首轮协议一致)。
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
from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import update
from sse_starlette.sse import EventSourceResponse

from game_server.context import CoreContext
from game_server.db.models import Run
from game_server.db.session_store import SqlAlchemyGameSessionStore
from game_server.deps import CtxDep, CurrentUserId, ProducerDep
from game_server.errors import NotFoundError, TooManyRequestsError
from game_server.mechanisms.kinds import RUN_JOB_KIND_GAME, RUN_JOB_KIND_GAME_EDIT
from game_server.modules.game.schemas import EditMessageRequest, GenerateRequest
from game_server.modules.game.service import artifact_root, session_play_url

router = APIRouter(tags=["game"])

_ARTIFACT_FILE = "index.html"


def _store(ctx: CtxDep) -> SqlAlchemyGameSessionStore:
    return SqlAlchemyGameSessionStore(ctx.session_factory)


async def _bind_run_to_session(ctx: CtxDep, run_id: str, session_id: int) -> None:
    """把新创建的 run 归属到作品会话(RunRepository 端口无该字段,补一次 UPDATE)。"""
    async with ctx.session_factory() as session:
        await session.execute(
            update(Run).where(Run.run_id == run_id).values(game_session_id=session_id)
        )
        await session.commit()


@router.post("/game/sessions", status_code=201)
async def create_session(user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """创建空作品会话(前端默认会话:首次进入无会话时先建一个并选中)。"""
    store = _store(ctx)
    gs = await store.create_session(user_id=user_id, title="新游戏")
    return JSONResponse(
        content={
            "sessionId": gs.id,
            "title": gs.title,
            "playUrl": None,
            "updatedAt": isoformat_ms(gs.updated_at),
            "createdAt": isoformat_ms(gs.created_at),
        }
    )


@router.post("/game/generate", status_code=202)
async def generate(
    body: GenerateRequest,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    """首轮生成:绑定已有会话(sessionId 提供)或新建会话,入队后返回 sessionId/runId。"""
    store = _store(ctx)
    if body.session_id is not None:
        gs = await store.get_session(body.session_id)
        if gs is None or gs.user_id != user_id:
            raise NotFoundError("作品不存在或无权访问")
    else:
        gs = await store.create_session(user_id=user_id, title=body.prompt[:50])
    await store.append_message(gs.id, role="user", content=body.prompt)
    run = await ctx.run_engine.create_run(user_id=user_id, kind=RUN_JOB_KIND_GAME, task=body.prompt)
    await _bind_run_to_session(ctx, run.run_id, gs.id)
    await producer.send(RunJob(run_id=run.run_id, user_id=user_id, kind=RUN_JOB_KIND_GAME))
    return JSONResponse(content={"sessionId": gs.id, "runId": run.run_id})


@router.post("/game/sessions/{session_id}/messages", status_code=202)
async def edit_message(
    session_id: int,
    body: EditMessageRequest,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    """追加一轮修改指令:入队 kind=game_edit,由 worker 做规格演化(自优化闭环)。"""
    store = _store(ctx)
    gs = await store.get_session(session_id)
    if gs is None or gs.user_id != user_id:
        raise NotFoundError("作品不存在或无权访问")
    await store.append_message(gs.id, role="user", content=body.content)
    run = await ctx.run_engine.create_run(
        user_id=user_id, kind=RUN_JOB_KIND_GAME_EDIT, task=body.content
    )
    await _bind_run_to_session(ctx, run.run_id, gs.id)
    await producer.send(RunJob(run_id=run.run_id, user_id=user_id, kind=RUN_JOB_KIND_GAME_EDIT))
    return JSONResponse(content={"runId": run.run_id})


@router.get("/game/sessions")
async def list_sessions(user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """我的作品列表(会话维度,按更新时间倒序)。"""
    rows = await _store(ctx).list_sessions(user_id)
    return JSONResponse(
        content={
            "sessions": [
                {
                    "sessionId": row.id,
                    "title": row.title,
                    "playUrl": session_play_url(row.id) if row.current_run_id else None,
                    "updatedAt": isoformat_ms(row.updated_at),
                    "createdAt": isoformat_ms(row.created_at),
                }
                for row in rows
            ]
        }
    )


@router.get("/game/sessions/{session_id}")
async def get_session_detail(session_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """会话详情:消息历史 + 最新 run 快照(对话面板初始化/续播用)。"""
    store = _store(ctx)
    gs = await store.get_session(session_id)
    if gs is None or gs.user_id != user_id:
        raise NotFoundError("作品不存在或无权访问")
    messages = await store.list_messages(gs.id)

    latest_run: dict[str, Any] | None = None
    # 优先取进行中的 run(queued/running):前端凭它刷新/切会话后继续订阅事件流,
    # 恢复"生成中"状态;没有进行中的才回落到产物锚点 current_run_id(已完成)。
    active_run_id = await store.get_active_run_id(gs.id)
    run_id_for_snapshot = active_run_id or gs.current_run_id
    if run_id_for_snapshot:
        run = await ctx.run_engine.get_run(run_id_for_snapshot)
        if run is not None:
            latest_run = {
                "runId": run.run_id,
                "status": run.status,
                "task": run.task,
                "createdAt": isoformat_ms(run.created_at),
            }
    return JSONResponse(
        content={
            "session": {
                "sessionId": gs.id,
                "title": gs.title,
                "playUrl": session_play_url(gs.id) if gs.current_run_id else None,
                "updatedAt": isoformat_ms(gs.updated_at),
            },
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "runId": m.run_id,
                    "createdAt": isoformat_ms(m.created_at),
                }
                for m in messages
            ],
            "latestRun": latest_run,
        }
    )


@router.get("/game/sessions/{session_id}/play", response_class=HTMLResponse)
async def play(session_id: int, user_id: CurrentUserId, ctx: CtxDep) -> HTMLResponse:
    """最新产物试玩(本人):取 current_run_id 的产物(修改轮失败时旧产物仍可玩)。"""
    store = _store(ctx)
    gs = await store.get_session(session_id)
    if gs is None or gs.user_id != user_id:
        raise NotFoundError("作品不存在或无权访问")
    if not gs.current_run_id:
        raise NotFoundError("产物不存在(生成未完成)")
    artifact = artifact_root(ctx.settings) / gs.current_run_id / _ARTIFACT_FILE
    if not artifact.is_file():
        raise NotFoundError("产物不存在(生成未完成或已清理)")
    return HTMLResponse(content=artifact.read_text(encoding="utf-8"))


# ── 分享(公开试玩链接,不带 access_token)─────────────────────────────
def share_url(token: str) -> str:
    """分享链接路径(**不含 /api 前缀**——前缀由 include_router 统一加,
    与 session_play_url 同源;前端拿 GAME_BASE(已含 /api)直接拼接)。"""
    return f"/game/share/{token}/play"


@router.post("/game/sessions/{session_id}/share")
async def create_share(session_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    """开启/复用分享:生成高熵令牌(幂等),返回公开试玩链接。

    链接不带 access_token,任何人可打开试玩;服务端按 IP 限流(见 play_shared)。
    """
    store = _store(ctx)
    gs = await store.get_session(session_id)
    if gs is None or gs.user_id != user_id:
        raise NotFoundError("作品不存在或无权访问")
    if not gs.current_run_id:
        raise NotFoundError("产物不存在(生成未完成)")
    token = await store.get_or_create_share_token(session_id)
    return JSONResponse(content={"shareUrl": share_url(token)})


@router.delete("/game/sessions/{session_id}/share", status_code=204)
async def revoke_share(session_id: int, user_id: CurrentUserId, ctx: CtxDep) -> Response:
    """撤销分享:清空令牌,已发出的链接立即失效。"""
    store = _store(ctx)
    gs = await store.get_session(session_id)
    if gs is None or gs.user_id != user_id:
        raise NotFoundError("作品不存在或无权访问")
    await store.revoke_share_token(session_id)
    return Response(status_code=204)


def _client_ip(request: Request) -> str:
    """客户端 IP:优先 X-Forwarded-For 首跳,回退直连地址。

    注:XFF 可伪造——本地开发直连无代理;生产应在可信网关层清洗 XFF 后再做限流。
    """
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _check_share_rate_limit(ctx: CoreContext, ip: str) -> None:
    """分享链接的 IP 限流:Redis 固定窗口(60s),超限抛 429。

    用 pipeline 保证 INCR+EXPIRE 原子:首次 INCR 创建 key 后 nx 设置过期,
    后续请求不重置窗口。
    """
    limit = ctx.settings.game_share_rate_limit_per_min
    key = f"{ctx.settings.service_name}:share:rl:{ip}"
    pipe = ctx.redis.client.pipeline()
    pipe.incr(key)
    pipe.expire(key, 60, nx=True)
    count, _ = await pipe.execute()
    if int(count) > limit:
        raise TooManyRequestsError("访问过于频繁,请稍后再试")


@router.get("/game/share/{token}/play", response_class=HTMLResponse)
async def play_shared(token: str, request: Request, ctx: CtxDep) -> HTMLResponse:
    """公开试玩:免登录,凭分享令牌取产物。安全措施:

    - 令牌 192 bit 熵(secrets.token_urlsafe),不可枚举;无效令牌与不存在同 404(防探测);
    - 按客户端 IP 限流(Redis 固定窗口,超限 429);
    - 仅返回产物 HTML,不暴露会话/作者等任何元信息;
    - 安全响应头:nosniff / no-referrer / 短缓存。
    """
    await _check_share_rate_limit(ctx, _client_ip(request))

    store = _store(ctx)
    gs = await store.get_session_by_share_token(token)
    if gs is None or not gs.current_run_id:
        raise NotFoundError("分享不存在或已失效")
    artifact = artifact_root(ctx.settings) / gs.current_run_id / _ARTIFACT_FILE
    if not artifact.is_file():
        raise NotFoundError("分享不存在或已失效")
    return HTMLResponse(
        content=artifact.read_text(encoding="utf-8"),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "public, max-age=300",
        },
    )


# ── run 事件流与快照(首轮/修改轮共用,协议一致)───────────────────────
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
            },
            "events": [event_to_wire(e) for e in events],
        }
    )
