"""统一入口 agent path 的 SSE 桥接:把 worker 侧 run 事件流搬到本次请求响应里。

与 GET /runs/:runId/stream 同构(先订阅、后补发、watermark 去重、终态收尾);
差异:POST /api/chat 的响应无断线重连语义,断线后重连统一走 /runs/:runId/stream。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from agent_core.events import EventBus
from agent_core.run_engine import TERMINAL_EVENT_TYPES, RunEngine, event_to_wire


async def bridge_run_events(
    run_engine: RunEngine, event_bus: EventBus, run_id: str, since_seq: int = 0
) -> AsyncIterator[dict[str, Any]]:
    """产出该 run 的事件线格式 dict,收到终态事件即收尾。"""
    subscription = await event_bus.subscribe_run(run_id)
    watermark = since_seq
    try:
        # 先补发已落库事件(此刻起到达的实时事件进 Redis 连接缓冲,不会丢)
        missed = await run_engine.get_events_since(run_id, since_seq)
        for ev in missed:
            watermark = ev.sequence_no
            yield event_to_wire(ev)
            if ev.event_type in TERMINAL_EVENT_TYPES:
                return
        # 再转实时:按 watermark 去重,终态收尾
        async for wire_ev in subscription.events():
            seq = int(wire_ev.get("sequenceNo", 0))
            if seq <= watermark:
                continue
            watermark = seq
            yield wire_ev
            if wire_ev.get("eventType") in TERMINAL_EVENT_TYPES:
                return
    finally:
        await subscription.close()
