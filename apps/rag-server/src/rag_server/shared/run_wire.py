"""Run 线格式映射(ORM → 落库行形状),供会话详情/task 会话详情共用。

事件形状与 /runs/:runId/stream 的 data 一致(runId/sequenceNo/eventType/payload/createdAt,
camelCase)。原 task_sessions 路由里的私有映射函数抽到这里,避免两个会话域各写一份。
"""

from __future__ import annotations

from typing import Any

from agent_core.run_engine import RunEventRecord, event_to_wire, isoformat_ms

from rag_server.db.models import Run, RunEvent


def orm_event_record(event: RunEvent) -> RunEventRecord:
    """ORM RunEvent 行 → agent-core 的 RunEventRecord(供 event_to_wire 复用)。"""
    return RunEventRecord(
        id=event.id,
        run_id=event.run_id,
        sequence_no=event.sequence_no,
        event_type=event.event_type,
        payload=dict(event.payload or {}),
        created_at=event.created_at,
    )


# 【RAG-34】把 Run 的 ORM 行翻成前端线格式(会话详情、task 会话详情共用这一份)。
#
# 【执行流程】orm_event_record 先把 RunEvent 行搬成 agent-core 的 RunEventRecord,
# 复用 event_to_wire 保证事件形状(runId/sequenceNo/eventType/payload/createdAt,camelCase)
# 与 /runs/:runId/stream 的 data 完全一致;run_detail_wire 再拼 runId/kind/status/createdAt
# 与 events 列表;progressMsg、task 有值才带,可选字段为空就不输出,前端少判一层 null。
def run_detail_wire(run: Run) -> dict[str, Any]:
    """Run ORM → AgentRunDetail 线格式 dict(基础字段 + 落库行形状事件列表)。"""
    data: dict[str, Any] = {
        "runId": run.run_id,
        "kind": run.kind,
        "status": run.status,
        "createdAt": isoformat_ms(run.created_at),
        "events": [event_to_wire(orm_event_record(e)) for e in run.events],
    }
    if run.progress_msg is not None:
        data["progressMsg"] = run.progress_msg
    if run.task:
        data["task"] = run.task
    return data
