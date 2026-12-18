"""biz 桥接器测试(httpx ASGITransport + dependency_overrides + 幂等内存存储)。

覆盖:
- 入站鉴权:无 token / 错 token / 配置空 token → 401;
- POST events:仅接受 group_mention(其它 type 400);
  正常 200 且入队一次(kind=agent_event);重复投递只入队一次;
- BizClient:provision/profile/revoke/pull/send URL·头·体与解析;非 2xx 抛 BizAPIError。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from agent_core.queue import RUN_JOB_KIND_AGENT_EVENT, RunJob
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from rag_server.deps import get_ctx, get_producer
from rag_server.main import create_app
from rag_server.modules.bridge.client import BizAPIError, BizClient
from rag_server.modules.bridge.router import AgentEventReq
from sqlalchemy import Insert, Select

AGENT_TOKEN = "dev-agent-token"

EVENT_BODY: dict[str, Any] = {
    "type": "group_mention",
    "serverMsgId": 900001,
    "conversationId": "group_9001",
    "seq": 42,
    "senderId": 1001,
    "groupId": 9001,
    "botUserIds": [2001],
    "content": "大家早上好",
    "msgType": "text",
    "timestamp": 1734100000,
}


class FakeResult:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value

    def scalar(self) -> Any:
        return self._value


class FakeBridgeStore:
    """模拟 rag.inbound_events 的唯一键 (server_msg_id, event_type) 幂等语义。"""

    def __init__(self) -> None:
        self.inbound: dict[tuple[int, str], int] = {}
        self.message_events: dict[str, int] = {}
        self._next_id = 0
        self._next_message_event_id = 0
        self.insert_attempts = 0

    @staticmethod
    def _extract_event(stmt: Any) -> tuple[int, str]:
        params = stmt.compile().params
        server_msg_id = next(v for k, v in params.items() if k.startswith("server_msg_id"))
        event_type = next(v for k, v in params.items() if k.startswith("event_type"))
        return int(server_msg_id), str(event_type)

    @staticmethod
    def _table_name(stmt: Any) -> str:
        table = getattr(stmt, "table", None)
        if table is not None:
            return str(getattr(table, "name", ""))
        try:
            for col in stmt.selected_columns:
                if getattr(col, "table", None) is not None:
                    return str(col.table.name)
        except Exception:
            pass
        return ""

    async def execute(self, stmt: Any) -> FakeResult:
        if self._table_name(stmt) == "message_events":
            params = stmt.compile().params
            event_id = str(next(v for k, v in params.items() if k.startswith("event_id")))
            if isinstance(stmt, Insert):
                if event_id in self.message_events:
                    return FakeResult(None)
                self._next_message_event_id += 1
                self.message_events[event_id] = self._next_message_event_id
                return FakeResult(self._next_message_event_id)
            if isinstance(stmt, Select):
                return FakeResult(self.message_events.get(event_id))
        if isinstance(stmt, Insert):
            self.insert_attempts += 1
            assert stmt.table.name == "inbound_events"
            key = self._extract_event(stmt)
            if key in self.inbound:
                return FakeResult(None)
            self._next_id += 1
            self.inbound[key] = self._next_id
            return FakeResult(self._next_id)
        if isinstance(stmt, Select):
            return FakeResult(self.inbound.get(self._extract_event(stmt)))
        raise AssertionError(f"未知语句类型: {type(stmt)}")


class FakeBridgeSession:
    def __init__(self, store: FakeBridgeStore) -> None:
        self._store = store

    async def __aenter__(self) -> FakeBridgeSession:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def execute(self, stmt: Any) -> FakeResult:
        return await self._store.execute(stmt)

    async def scalar(self, stmt: Any) -> Any:
        result = await self._store.execute(stmt)
        return result.scalar()

    async def commit(self) -> None:
        pass


class FakeBridgeSessionFactory:
    def __init__(self) -> None:
        self.store = FakeBridgeStore()

    def __call__(self) -> FakeBridgeSession:
        return FakeBridgeSession(self.store)


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[RunJob] = []

    async def send(self, job: RunJob) -> None:
        self.sent.append(job)


@pytest.fixture
def client() -> Any:
    sf = FakeBridgeSessionFactory()
    producer = FakeProducer()
    ctx = SimpleNamespace(
        session_factory=sf,
        settings=SimpleNamespace(agent_internal_token=AGENT_TOKEN),
    )
    app = create_app()

    def _fake_ctx(_: Request) -> Any:
        return ctx

    def _fake_producer(_: Request) -> Any:
        return producer

    app.dependency_overrides[get_ctx] = _fake_ctx
    app.dependency_overrides[get_producer] = _fake_producer
    return SimpleNamespace(
        client=AsyncClient(transport=ASGITransport(app=app), base_url="http://test"),
        store=sf.store,
        producer=producer,
        ctx=ctx,
    )


# ── 入站:鉴权 ──


async def test_events_without_token_rejected_401(client: Any) -> None:
    resp = await client.client.post("/api/internal/agent/events", json=EVENT_BODY)
    assert resp.status_code == 401
    assert client.producer.sent == []


async def test_events_with_wrong_token_rejected_401(client: Any) -> None:
    resp = await client.client.post(
        "/api/internal/agent/events",
        json=EVENT_BODY,
        headers={"X-Agent-Token": "wrong-token"},
    )
    assert resp.status_code == 401
    assert client.producer.sent == []


async def test_events_with_empty_configured_token_rejected_401(client: Any) -> None:
    client.ctx.settings.agent_internal_token = ""
    resp = await client.client.post(
        "/api/internal/agent/events",
        json=EVENT_BODY,
        headers={"X-Agent-Token": AGENT_TOKEN},
    )
    assert resp.status_code == 401
    assert client.producer.sent == []


# ── 入站:事件类型与幂等 ──


async def test_events_only_accepts_group_mention(client: Any) -> None:
    headers = {"X-Agent-Token": AGENT_TOKEN}
    for event_type in ("user_mentioned", "message_created", "unknown"):
        resp = await client.client.post(
            "/api/internal/agent/events",
            json={**EVENT_BODY, "type": event_type},
            headers=headers,
        )
        assert resp.status_code == 400
    assert client.producer.sent == []
    assert client.store.inbound == {}


async def test_events_creates_row_and_enqueues_once(client: Any) -> None:
    resp = await client.client.post(
        "/api/internal/agent/events",
        json=EVENT_BODY,
        headers={"X-Agent-Token": AGENT_TOKEN},
    )
    assert resp.status_code == 200
    assert resp.json() == {"success": True}
    assert len(client.producer.sent) == 1
    job = client.producer.sent[0]
    assert job.kind == RUN_JOB_KIND_AGENT_EVENT
    assert job.run_id == "agent-event-1"
    assert job.user_id == 0
    assert (EVENT_BODY["serverMsgId"], EVENT_BODY["type"]) in client.store.inbound


async def test_event_model_preserves_content_and_msg_type() -> None:
    parsed = AgentEventReq.model_validate(EVENT_BODY)
    dumped = parsed.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert dumped["content"] == "大家早上好"
    assert dumped["msgType"] == "text"
    assert "mentionedUserIds" not in dumped
    assert "indexedUserIds" not in dumped


async def test_event_model_preserves_truncation_metadata() -> None:
    body = {**EVENT_BODY, "truncated": True, "originalLength": 3623}
    parsed = AgentEventReq.model_validate(body)
    dumped = parsed.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert dumped["truncated"] is True
    assert dumped["originalLength"] == 3623


async def test_events_duplicate_delivery_enqueues_only_once(client: Any) -> None:
    headers = {"X-Agent-Token": AGENT_TOKEN}
    for _ in range(3):
        resp = await client.client.post(
            "/api/internal/agent/events", json=EVENT_BODY, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json() == {"success": True}
    assert len(client.producer.sent) == 1
    assert len(client.store.inbound) == 1
    assert client.store.insert_attempts == 3


async def test_message_events_endpoint_idempotent_and_enqueues(client: Any) -> None:
    body = {
        "eventId": "evt-001",
        "conversationId": "group_9001",
        "groupId": 9001,
        "seq": 7,
        "serverMsgId": 900007,
        "op": "created",
        "version": 1,
        "occurredAt": "2026-12-17T10:00:00Z",
    }
    headers = {"X-Agent-Token": AGENT_TOKEN}
    resp = await client.client.post(
        "/api/internal/agent/message-events", json=body, headers=headers
    )
    assert resp.status_code == 200
    assert resp.json() == {"success": True, "created": True}
    assert len(client.producer.sent) == 1
    job = client.producer.sent[0]
    assert job.kind == "agent_message_event"
    assert job.run_id == "message-event-1"
    assert client.store.message_events == {"evt-001": 1}
    # 重复投递幂等:不重复入队
    resp2 = await client.client.post(
        "/api/internal/agent/message-events", json=body, headers=headers
    )
    assert resp2.status_code == 200
    assert resp2.json() == {"success": True, "created": False}
    assert len(client.producer.sent) == 1


async def test_legacy_bots_endpoint_removed(client: Any) -> None:
    resp = await client.client.post(
        "/api/internal/agent/bots",
        json={"botUserId": 1, "groupId": 2, "ownerUserId": 3, "enabled": True},
        headers={"X-Agent-Token": AGENT_TOKEN},
    )
    assert resp.status_code == 404


# ── 出站:BizClient ──


async def test_biz_client_provision_url_body_headers() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        seen["token"] = request.headers.get("x-agent-token")
        return httpx.Response(
            200,
            json={"success": True, "data": {"botUserId": 8801, "username": "agent_user_9"}},
        )

    biz = BizClient("http://biz:3007/", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.provision_agent(
            agent_id=9, owner_user_id=700, name="小助手", avatar="https://a.png"
        )
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/agents/provision"
    assert seen["body"] == {
        "agentId": 9,
        "ownerUserId": 700,
        "name": "小助手",
        "avatar": "https://a.png",
    }
    assert seen["token"] == "token-1"
    assert result["data"]["botUserId"] == 8801


async def test_biz_client_provision_omits_empty_avatar() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"success": True, "data": {"botUserId": 1, "username": "u"}}
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.provision_agent(1, 2, "A", None)
    finally:
        await biz.close()
    assert seen["body"] == {"agentId": 1, "ownerUserId": 2, "name": "A"}


async def test_biz_client_update_agent_profile() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"success": True})

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.update_agent_profile(agent_id=9, name="新名字")
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/agents/9/profile"
    assert seen["body"] == {"name": "新名字"}


async def test_biz_client_revoke_agent() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"success": True})

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.revoke_agent(agent_id=9, owner_user_id=700)
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/agents/9/revoke"
    assert seen["body"] == {"ownerUserId": 700}


async def test_biz_client_pull_messages_bot_url_and_headers() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={"success": True, "data": [{"id": 1}], "hasMore": False, "beforeSeq": 10},
        )

    biz = BizClient("http://biz:3007/", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.pull_messages_bot(
            conversation_id="group_9001", limit=50, before_seq=10, bot_user_id=2001
        )
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/messages"
    assert seen["params"] == {
        "conversationId": "group_9001",
        "limit": "50",
        "beforeSeq": "10",
        "botUserId": "2001",
    }
    assert seen["headers"]["x-agent-token"] == "token-1"
    assert result["data"] == [{"id": 1}]
    assert result["hasMore"] is False


async def test_biz_client_pull_messages_bot_after_seq_incremental() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={"success": True, "data": [{"id": 2, "seq": 2}], "hasMore": True, "nextAfterSeq": 2},
        )

    biz = BizClient("http://biz:3007/", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.pull_messages_bot(
            conversation_id="group_9001",
            limit=200,
            before_seq=0,
            bot_user_id=2001,
            after_seq=1,
        )
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/messages"
    assert seen["params"] == {
        "conversationId": "group_9001",
        "limit": "200",
        "beforeSeq": "0",
        "botUserId": "2001",
        "afterSeq": "1",
    }
    assert result["nextAfterSeq"] == 2 and result["hasMore"] is True


async def test_biz_client_list_bot_groups_params_and_parse() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(
            200, json={"success": True, "data": [{"groupId": 9001}, {"groupId": 9002}]}
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.list_bot_groups(bot_user_id=2001)
    finally:
        await biz.close()
    assert seen["path"] == "/api/internal/agent/groups"
    assert seen["params"] == {"botUserId": "2001"}
    assert [g["groupId"] for g in result["data"]] == [9001, 9002]


async def test_biz_client_pull_group_info_params_and_parse() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "groupId": 9001,
                    "name": "项目群",
                    "members": [{"userId": 1001, "username": "u1", "nickname": "阿明"}],
                },
            },
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.pull_group_info(group_id=9001, bot_user_id=2001)
    finally:
        await biz.close()
    assert seen["params"] == {"groupId": "9001", "botUserId": "2001"}
    assert result["data"]["name"] == "项目群"
    assert result["data"]["members"][0]["nickname"] == "阿明"


async def test_biz_client_send_message_bot_body_and_parse() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"success": True, "data": {"serverMsgId": 77, "seq": 8, "deduped": False}},
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        result = await biz.send_message_bot(
            bot_user_id=2001,
            conversation_id="group_9001",
            client_msg_id="agent-reply-123-2001",
            content="你好",
            mentions=[1001],
            extra={"replyTo": 42},
        )
    finally:
        await biz.close()
    assert seen["body"] == {
        "botUserId": 2001,
        "conversationId": "group_9001",
        "clientMsgId": "agent-reply-123-2001",
        "content": "你好",
        "type": "text",
        "mentions": [1001],
        "extra": {"replyTo": 42},
    }
    assert result["data"] == {"serverMsgId": 77, "seq": 8, "deduped": False}


async def test_biz_client_raises_biz_api_error_on_non_2xx() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"success": False, "message": "bot 不属于该会话"})

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(BizAPIError) as exc_info:
            await biz.send_message_bot(2001, "group_9001", "c-1", "hi")
    finally:
        await biz.close()
    assert exc_info.value.status_code == 403
