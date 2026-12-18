"""worker RunProcessor 分派测试:agent_event / kb_knowledge_ingest 与异常隔离。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_core.billing import billing_local_user_id
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_EVENT,
    RUN_JOB_KIND_AGENT_SUMMARY,
    RUN_JOB_KIND_KB_KNOWLEDGE_INGEST,
    RunJob,
)
from agent_fakes import (
    FakeBiz,
    FakeDocumentStorage,
    FakeLlm,
    FakeProducer,
    FakeStore,
    make_settings,
)
from rag_server.modules.agents.processor import RunProcessor


def make_processor(*, biz_client: Any = None, llm: Any = None) -> RunProcessor:
    ctx = SimpleNamespace(
        session_factory=None,
        llm=llm or FakeLlm(),
        knowledge_store=FakeStore(),
        document_storage=FakeDocumentStorage(),
        settings=make_settings(),
        biz_client=biz_client if biz_client is not None else FakeBiz(),
    )
    return RunProcessor(ctx)  # type: ignore[arg-type]


class FakeResponder:
    def __init__(self, *, raise_on_handle: bool = False) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.raise_on_handle = raise_on_handle

    async def handle_group_mention(self, payload: dict[str, Any]) -> None:
        self.payloads.append(payload)
        if self.raise_on_handle:
            raise RuntimeError("编排失败")


class FakeIngestion:
    def __init__(self, *, raise_on_ingest: bool = False) -> None:
        self.doc_ids: list[int] = []
        self.billing_during: list[int | None] = []
        self.raise_on_ingest = raise_on_ingest

    async def ingest_document(self, document_id: int) -> None:
        self.doc_ids.append(document_id)
        self.billing_during.append(billing_local_user_id.get())
        if self.raise_on_ingest:
            raise RuntimeError("摄取失败")


def patch_event_access(processor: RunProcessor, payload: dict[str, Any] | None) -> dict[str, Any]:
    calls = {"load": 0, "marked": []}

    async def fake_load(event_id: int) -> dict[str, Any] | None:
        calls["load"] += 1
        return payload

    async def fake_mark(event_id: int) -> None:
        calls["marked"].append(event_id)

    processor._load_inbound_event = fake_load  # type: ignore[method-assign]
    processor._mark_event_processed = fake_mark  # type: ignore[method-assign]
    return calls


async def test_agent_event_group_mention_dispatches_to_responder() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    payload = {"type": "group_mention", "serverMsgId": 123, "botUserIds": [7]}
    calls = patch_event_access(processor, payload)
    await processor.process(
        RunJob(run_id="agent-event-5", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert calls["load"] == 1
    assert responder.payloads == [payload]
    assert calls["marked"] == [5]


async def test_agent_event_already_processed_skipped() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    calls = patch_event_access(processor, None)
    await processor.process(
        RunJob(run_id="agent-event-5", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert responder.payloads == []
    assert calls["marked"] == []


async def test_agent_event_unknown_type_no_action_but_marks_processed() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    calls = patch_event_access(processor, {"type": "message_created", "serverMsgId": 1})
    await processor.process(
        RunJob(run_id="agent-event-6", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert responder.payloads == []
    assert calls["marked"] == [6]


async def test_agent_event_responder_error_isolated() -> None:
    processor = make_processor()
    responder = FakeResponder(raise_on_handle=True)
    processor._responder = responder  # type: ignore[assignment]
    calls = patch_event_access(processor, {"type": "group_mention", "serverMsgId": 1})
    await processor.process(  # 不抛异常
        RunJob(run_id="agent-event-7", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert len(responder.payloads) == 1
    # 异常也要 best-effort 标记 processed,避免事件永久卡 received
    assert calls["marked"] == [7]


async def test_agent_event_bad_run_id_skipped() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    calls = patch_event_access(processor, {"type": "group_mention"})
    await processor.process(RunJob(run_id="not-an-event", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT))
    assert calls["load"] == 0
    assert responder.payloads == []


async def test_agent_event_without_biz_channel_skips_responder_but_marks() -> None:
    ctx = SimpleNamespace(
        session_factory=None,
        llm=FakeLlm(),
        knowledge_store=FakeStore(),
        document_storage=FakeDocumentStorage(),
        settings=make_settings(),
        biz_client=None,
    )
    processor = RunProcessor(ctx)  # type: ignore[arg-type]
    assert processor._responder is None
    calls = patch_event_access(processor, {"type": "group_mention", "serverMsgId": 1})
    await processor.process(
        RunJob(run_id="agent-event-8", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert calls["marked"] == [8]


async def test_knowledge_ingest_dispatches_with_billing_owner() -> None:
    processor = make_processor()
    ingestion = FakeIngestion()
    processor._ingestion = ingestion  # type: ignore[assignment]
    await processor.process(
        RunJob(run_id="kb-doc-42", user_id=7, kind=RUN_JOB_KIND_KB_KNOWLEDGE_INGEST)
    )
    assert ingestion.doc_ids == [42]
    assert ingestion.billing_during == [7]
    assert billing_local_user_id.get() is None  # finally reset


async def test_knowledge_ingest_error_isolated_and_resets_billing() -> None:
    processor = make_processor()
    ingestion = FakeIngestion(raise_on_ingest=True)
    processor._ingestion = ingestion  # type: ignore[assignment]
    await processor.process(  # 不抛异常
        RunJob(run_id="kb-doc-43", user_id=8, kind=RUN_JOB_KIND_KB_KNOWLEDGE_INGEST)
    )
    assert ingestion.doc_ids == [43]
    assert ingestion.billing_during == [8]
    assert billing_local_user_id.get() is None


async def test_knowledge_ingest_bad_run_id_skipped() -> None:
    processor = make_processor()
    ingestion = FakeIngestion()
    processor._ingestion = ingestion  # type: ignore[assignment]
    await processor.process(
        RunJob(run_id="bad-id", user_id=7, kind=RUN_JOB_KIND_KB_KNOWLEDGE_INGEST)
    )
    assert ingestion.doc_ids == []


async def test_unknown_kind_ignored() -> None:
    processor = make_processor()
    ingestion = FakeIngestion()
    processor._ingestion = ingestion  # type: ignore[assignment]
    await processor.process(RunJob(run_id="run-1", user_id=1, kind="demo"))
    assert ingestion.doc_ids == []


async def test_summary_job_requeues_when_has_more() -> None:
    ctx = SimpleNamespace(
        session_factory=None,
        llm=FakeLlm(),
        knowledge_store=FakeStore(),
        document_storage=FakeDocumentStorage(),
        settings=make_settings(),
        biz_client=FakeBiz(),
    )
    producer = FakeProducer()
    processor = RunProcessor(ctx, producer=producer)  # type: ignore[arg-type]

    class _FakeSummaryService:
        async def run_job(self, agent_id: int, group_id: int) -> dict[str, Any]:
            return {
                "status": "updated",
                "old_watermark": 0,
                "new_watermark": 100,
                "batches": 1,
                "has_more": True,
                "tail_first_seq": 639,
            }

    processor._summary_service = _FakeSummaryService()  # type: ignore[assignment]
    job = RunJob(run_id="agent-summary-1-9", user_id=1, kind=RUN_JOB_KIND_AGENT_SUMMARY)
    await processor.process(job)
    assert len(producer.sent) == 1
    assert producer.sent[0].run_id == "agent-summary-1-9"
    assert producer.sent[0].kind == RUN_JOB_KIND_AGENT_SUMMARY
    assert producer.sent[0].user_id == 1


async def test_reconcile_agents_once_calls_both() -> None:
    from rag_server.worker import reconcile_agents_once

    class FakeService:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def reconcile_pending_agents(self) -> int:
            self.calls.append("pending")
            return 2

        async def reconcile_deleted_agents(self) -> int:
            self.calls.append("deleted")
            return 1

    service = FakeService()
    result = await reconcile_agents_once(service)  # type: ignore[arg-type]
    assert result == (2, 1)
    assert service.calls == ["pending", "deleted"]


async def test_reconcile_loop_runs_immediately_and_sleeps(monkeypatch: Any) -> None:
    import asyncio

    from rag_server import worker as worker_module

    calls: list[str] = []
    sleeps: list[int] = []

    class FakeService:
        async def reconcile_pending_agents(self) -> int:
            calls.append("pending")
            return 1

        async def reconcile_deleted_agents(self) -> int:
            calls.append("deleted")
            return 0

    async def fake_sleep(seconds: int) -> None:
        sleeps.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(worker_module.asyncio, "sleep", fake_sleep)
    try:
        await worker_module._reconcile_loop(FakeService(), 60)  # type: ignore[arg-type]
        raise AssertionError("应被取消")
    except asyncio.CancelledError:
        pass
    assert calls == ["pending", "deleted"]  # 启动立即执行一次
    assert sleeps == [60]


async def test_reconcile_loop_catches_exception_and_continues(monkeypatch: Any) -> None:
    import asyncio

    from rag_server import worker as worker_module

    calls: list[str] = []

    class BrokenService:
        async def reconcile_pending_agents(self) -> int:
            calls.append("pending")
            raise RuntimeError("对账失败")

        async def reconcile_deleted_agents(self) -> int:
            calls.append("deleted")
            return 0

    async def fake_sleep(seconds: int) -> None:
        calls.append("sleep")
        raise asyncio.CancelledError

    monkeypatch.setattr(worker_module.asyncio, "sleep", fake_sleep)
    try:
        await worker_module._reconcile_loop(BrokenService(), 30)  # type: ignore[arg-type]
        raise AssertionError("应被取消")
    except asyncio.CancelledError:
        pass
    assert calls == ["pending", "sleep"]


async def test_agent_event_mark_failure_does_not_crash() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    calls = patch_event_access(processor, {"type": "group_mention", "serverMsgId": 1})

    async def fail_mark(event_id: int) -> None:
        raise RuntimeError("mark 失败")

    processor._mark_event_processed = fail_mark  # type: ignore[method-assign]
    await processor.process(
        RunJob(run_id="agent-event-9", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert len(responder.payloads) == 1
    assert calls["load"] == 1


async def test_agent_event_load_failure_no_mark() -> None:
    processor = make_processor()
    responder = FakeResponder()
    processor._responder = responder  # type: ignore[assignment]
    marked: list[int] = []

    async def fail_load(event_id: int) -> dict[str, Any] | None:
        raise RuntimeError("加载失败")

    async def fake_mark(event_id: int) -> None:
        marked.append(event_id)

    processor._load_inbound_event = fail_load  # type: ignore[method-assign]
    processor._mark_event_processed = fake_mark  # type: ignore[method-assign]
    await processor.process(
        RunJob(run_id="agent-event-10", user_id=0, kind=RUN_JOB_KIND_AGENT_EVENT)
    )
    assert responder.payloads == []
    assert marked == []
