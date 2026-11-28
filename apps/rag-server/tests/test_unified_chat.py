"""统一入口 /api/chat 集成测试(httpx + 依赖覆盖 + fake 组件,不连真实中间件)。

覆盖:fast path(流式直答、无 Pulsar)、agent path(run 创建 + 入队 + 事件桥接 +
决策落库)、会话归属 404、参数校验 400。
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from agent_core.run_engine import RunEventRecord, RunRecord
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from rag_server.db.models import Conversation, Message
from rag_server.deps import get_ctx, get_current_user, get_producer
from rag_server.main import create_app
from rag_server.modules.conversations.chat import ChatService
from rag_server.modules.unified.routing import FAST_PATH

USER_ID = 1
SESSION_ID = 99


class FakeSession:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        pass

    async def refresh(self, obj: Any) -> None:
        pass

    async def execute(self, stmt: Any) -> None:
        pass

    async def scalar(self, stmt: Any) -> None:
        return None


class FakeSessionFactory:
    def __init__(self) -> None:
        self.session = FakeSession()

    def __call__(self) -> FakeSessionFactory:
        return self

    async def __aenter__(self) -> FakeSession:
        return self.session

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, job: Any) -> None:
        self.sent.append(job)


class FakeRunEngine:
    def __init__(self) -> None:
        self.created: list[RunRecord] = []
        self.events: list[RunEventRecord] = []

    async def create_run(self, **kw: Any) -> RunRecord:
        run = RunRecord(
            run_id="run-test",
            user_id=int(kw["user_id"]),
            kind=str(kw["kind"]),
            task=str(kw["task"]),
            status="queued",
            ref_id=None,
            task_session_id=None,
            conversation_id=kw.get("conversation_id"),
            progress_msg=None,
            created_at=datetime.now(UTC),
            started_at=None,
            completed_at=None,
        )
        self.created.append(run)
        return run

    async def get_events_since(self, run_id: str, since_sequence_no: int) -> list[RunEventRecord]:
        return self.events


class FakeSubscription:
    async def events(self) -> Any:
        if False:  # async generator 空实现
            yield {}

    async def close(self) -> None:
        pass


class FakeEventBus:
    async def subscribe_run(self, run_id: str) -> FakeSubscription:
        return FakeSubscription()


class FakeLlm:
    """可编程 LLM 桩:chat 只服务于意图分类(统一入口所有请求都先经 LLM 判断)。"""

    def __init__(self) -> None:
        self.classify_path = FAST_PATH
        self.classify_calls = 0

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.classify_calls += 1
        return (
            '{"intent": "test", "complexity": "simple", "path": "'
            + self.classify_path
            + '", "reason": "test", "confidence": 0.9}'
        )


def _event(seq: int, event_type: str, payload: dict[str, Any]) -> RunEventRecord:
    return RunEventRecord(
        id=seq,
        run_id="run-test",
        sequence_no=seq,
        event_type=event_type,
        payload=payload,
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    sf = FakeSessionFactory()
    producer = FakeProducer()
    run_engine = FakeRunEngine()
    run_engine.events = [
        _event(1, "tool_called", {"name": "list_documents", "args": {}}),
        _event(2, "final_answer", {"content": "已对比完成"}),
        _event(3, "run_completed", {"progressMsg": "done"}),
    ]
    llm = FakeLlm()
    ctx = SimpleNamespace(
        session_factory=sf,
        llm=llm,
        vector=SimpleNamespace(),
        run_engine=run_engine,
        event_bus=FakeEventBus(),
        settings=SimpleNamespace(rag_top_k=6, history_limit=10),
    )
    app = create_app()

    async def _fake_user(_: Request) -> int:
        return USER_ID

    def _fake_ctx(_: Request) -> Any:
        return ctx

    def _fake_producer(_: Request) -> Any:
        return producer

    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_ctx] = _fake_ctx
    app.dependency_overrides[get_producer] = _fake_producer
    return SimpleNamespace(
        client=AsyncClient(transport=ASGITransport(app=app), base_url="http://test"),
        sf=sf,
        producer=producer,
        run_engine=run_engine,
        llm=llm,
    )


def _owned_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_ensure_owned(self: Any, user_id: int, conversation_id: int) -> Conversation:
        return Conversation(id=SESSION_ID, user_id=user_id, title="新对话")

    monkeypatch.setattr(
        "rag_server.modules.conversations.service.ConversationsService.ensure_owned",
        fake_ensure_owned,
    )


async def test_fast_path_streams_tokens_without_pulsar(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owned_conversation(monkeypatch)

    async def fake_stream_answer(
        self: Any, *, user_id: int, conversation_id: int, query: str, top_k: int | None
    ) -> Any:
        yield {"type": "token", "value": "你好"}
        yield {"type": "done", "messageId": 1, "citations": []}

    monkeypatch.setattr(ChatService, "stream_answer", fake_stream_answer)

    resp = await client.client.post("/api/chat", json={"sessionId": SESSION_ID, "query": "你好"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "event: token" in resp.text
    assert "event: done" in resp.text
    # fast path 不产生 Pulsar 消息
    assert client.producer.sent == []


async def test_fast_path_route_decision_persisted(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owned_conversation(monkeypatch)

    async def fake_stream_answer(
        self: Any, *, user_id: int, conversation_id: int, query: str, top_k: int | None
    ) -> Any:
        yield {"type": "done", "messageId": 1, "citations": []}

    monkeypatch.setattr(ChatService, "stream_answer", fake_stream_answer)

    await client.client.post("/api/chat", json={"sessionId": SESSION_ID, "query": "你好"})
    rows = [r for r in client.sf.session.added if r.__class__.__name__ == "RouteDecision"]
    assert len(rows) == 1
    assert rows[0].path == "fast"
    assert rows[0].layer == "llm"
    assert rows[0].confidence >= 0.9
    # 意图识别经 LLM 判断(无正则规则层短路)
    assert client.llm.classify_calls == 1


async def test_agent_path_creates_run_and_bridges_events(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owned_conversation(monkeypatch)
    client.llm.classify_path = "agent"  # LLM 判为复杂任务 → agent path

    resp = await client.client.post(
        "/api/chat", json={"sessionId": SESSION_ID, "query": "帮我总结 A 文档并对比 B 文档"}
    )
    assert resp.status_code == 200
    assert "event: run_created" in resp.text
    assert "run-test" in resp.text
    assert "event: tool_called" in resp.text
    assert "event: final_answer" in resp.text
    assert "event: run_completed" in resp.text
    # 入队:kind=agent 的 RunJob 发到 Pulsar
    assert len(client.producer.sent) == 1
    assert client.producer.sent[0].run_id == "run-test"
    # run 归组到统一会话(conversation_id),旧 task_session 不受影响
    run = client.run_engine.created[0]
    assert run.conversation_id == SESSION_ID
    assert run.task_session_id is None
    # 用户提问落库到统一会话历史
    messages = [r for r in client.sf.session.added if isinstance(r, Message)]
    assert len(messages) == 1
    assert messages[0].role == "user" and messages[0].content.startswith("帮我总结")
    # 路由决策落库
    rows = [r for r in client.sf.session.added if r.__class__.__name__ == "RouteDecision"]
    assert len(rows) == 1
    assert rows[0].path == "agent"
    assert rows[0].run_id == "run-test"


async def test_unowned_session_returns_404(client: Any) -> None:
    # 不 monkeypatch ensure_owned:走真实归属校验(fake 会话查询返回 None → 404)
    resp = await client.client.post("/api/chat", json={"sessionId": SESSION_ID, "query": "你好"})
    assert resp.status_code == 404


async def test_empty_query_rejected_400(client: Any) -> None:
    resp = await client.client.post("/api/chat", json={"sessionId": SESSION_ID, "query": "  "})
    assert resp.status_code == 400


async def test_topk_out_of_range_rejected_400(client: Any) -> None:
    resp = await client.client.post(
        "/api/chat", json={"sessionId": SESSION_ID, "query": "你好", "topK": 99}
    )
    assert resp.status_code == 400
