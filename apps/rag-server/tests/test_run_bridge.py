"""统一入口 agent path 的 SSE 桥接单测:先订阅后补发、watermark 去重、终态收尾。"""

from datetime import UTC, datetime
from typing import Any

from agent_core.run_engine import RunEventRecord, event_to_wire
from rag_server.shared.run_bridge import bridge_run_events


def _record(seq: int, event_type: str) -> RunEventRecord:
    return RunEventRecord(
        id=seq,
        run_id="run-bridge",
        sequence_no=seq,
        event_type=event_type,
        payload={"seq": seq},
        created_at=datetime.now(UTC),
    )


class FakeRunEngine:
    def __init__(self, events: list[RunEventRecord]) -> None:
        self._events = events

    async def get_events_since(self, run_id: str, since_sequence_no: int) -> list[RunEventRecord]:
        return [e for e in self._events if e.sequence_no > since_sequence_no]


class FakeSubscription:
    """模拟实时流:缓冲里既有与补发重复的 seq2,也有补发之后新到的 seq3(终态)。"""

    def __init__(self, buffered: list[dict[str, Any]]) -> None:
        self._buffered = buffered
        self.closed = False

    async def events(self) -> Any:
        for wire_ev in self._buffered:
            yield wire_ev

    async def close(self) -> None:
        self.closed = True


class FakeEventBus:
    def __init__(self, subscription: FakeSubscription) -> None:
        self._subscription = subscription

    async def subscribe_run(self, run_id: str) -> FakeSubscription:
        return self._subscription


async def test_bridge_replays_then_dedups_realtime() -> None:
    # 已落库:seq1(tool_called)、seq2(tool_result)
    engine = FakeRunEngine([_record(1, "tool_called"), _record(2, "tool_result")])
    # 实时缓冲:seq2(与补发重复,应去重)、seq3(run_completed 终态,应输出并收尾)
    subscription = FakeSubscription(
        [
            {"sequenceNo": 2, "eventType": "tool_result", "payload": {"seq": 2}},
            {"sequenceNo": 3, "eventType": "run_completed", "payload": {}},
        ]
    )
    bus = FakeEventBus(subscription)

    frames = [f async for f in bridge_run_events(engine, bus, "run-bridge")]  # type: ignore[arg-type]
    # 去重后恰为 3 帧:补发 2 帧 + 实时 1 帧终态(重复的 seq2 被 watermark 拦掉)
    assert [(f["sequenceNo"], f["eventType"]) for f in frames] == [
        (1, "tool_called"),
        (2, "tool_result"),
        (3, "run_completed"),
    ]
    assert subscription.closed


async def test_bridge_terminal_in_replay_stops_early() -> None:
    # 补发里直接含终态:输出到终态即收尾,不再读实时缓冲
    engine = FakeRunEngine(
        [_record(1, "run_started"), _record(2, "run_completed"), _record(3, "final_answer")]
    )
    subscription = FakeSubscription([])
    bus = FakeEventBus(subscription)

    frames = [f async for f in bridge_run_events(engine, bus, "run-bridge")]  # type: ignore[arg-type]
    assert [f["eventType"] for f in frames] == ["run_started", "run_completed"]
    assert subscription.closed


def test_replay_frame_is_wire_shape() -> None:
    # 补发帧走 event_to_wire:与 /runs/:runId/stream 的 data 形状一致(camelCase)
    wire = event_to_wire(_record(1, "run_started"))
    assert set(wire) == {"id", "runId", "sequenceNo", "eventType", "payload", "createdAt"}
