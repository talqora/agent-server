"""biz 桥接器测试(httpx ASGITransport + dependency_overrides + 带唯一约束语义的 Fake 存储)。

覆盖:
- 入站鉴权:无 token / 错 token / 配置空 token → 401;
- POST events:正常 200 且入队一次(kind=agent_event);
  同一 (serverMsgId, type) 重复投递 3 次 → 每次 200、只有一次入队;
- POST bots:upsert 200;同 bot 再推不同 enabled → 更新不新增;
- BizClient:httpx.MockTransport 验 URL/头/体与响应解析;非 2xx 抛 BizAPIError。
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
    # mentionedUserIds / indexedUserIds 缺省:验证 biz omitempty 的默认值路径
    "timestamp": 1734100000,
}

BOT_BODY: dict[str, Any] = {
    "action": "upsert",
    "botUserId": 2001,
    "groupId": 9001,
    "ownerUserId": 1001,
    "enabled": True,
}


class FakeResult:
    """模拟 AsyncSession.execute 的 Result(仅 bridge service 用到的取值方法)。"""

    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value

    def scalar(self) -> Any:
        return self._value


class FakeBridgeStore:
    """带唯一约束语义的内存存储:模拟 rag.inbound_events / rag.agent_bots。

    - Insert 到 inbound_events:(server_msg_id, event_type) 已存在 → 模拟
      ON CONFLICT DO NOTHING(无返回行 → created=False);否则分配新 id;
    - Insert 到 agent_bots:同 bot_user_id → 覆盖(ON CONFLICT DO UPDATE);
    - Select:按 (server_msg_id, event_type) 返回 inbound_events 行 id。
    """

    def __init__(self) -> None:
        self.inbound: dict[tuple[int, str], int] = {}
        self.bots: dict[int, dict[str, Any]] = {}
        self._next_id = 0
        self.insert_attempts = 0

    @staticmethod
    def _extract_event(stmt: Any) -> tuple[int, str]:
        """从 Insert/Select 的编译参数里提取幂等键(列名自动带 _1 后缀,按前缀匹配)。"""
        params = stmt.compile().params
        server_msg_id = next(v for k, v in params.items() if k.startswith("server_msg_id"))
        event_type = next(v for k, v in params.items() if k.startswith("event_type"))
        return int(server_msg_id), str(event_type)

    async def execute(self, stmt: Any) -> FakeResult:
        if isinstance(stmt, Insert):
            self.insert_attempts += 1
            if stmt.table.name == "inbound_events":
                key = self._extract_event(stmt)
                if key in self.inbound:
                    return FakeResult(None)  # ON CONFLICT DO NOTHING
                self._next_id += 1
                self.inbound[key] = self._next_id
                return FakeResult(self._next_id)
            if stmt.table.name == "agent_bots":
                params = stmt.compile().params
                bot_id = int(params["bot_user_id"])
                self.bots[bot_id] = {
                    "bot_user_id": bot_id,
                    "group_id": int(params["group_id"]),
                    "owner_user_id": int(params["owner_user_id"]),
                    "enabled": bool(params["enabled"]),
                }
                return FakeResult(None)
            raise AssertionError(f"未知 insert 表: {stmt.table.name}")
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

    async def rollback(self) -> None:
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
    # 配置为空 → 一律 401(未配置即未接入)
    client.ctx.settings.agent_internal_token = ""
    resp = await client.client.post(
        "/api/internal/agent/events",
        json=EVENT_BODY,
        headers={"X-Agent-Token": AGENT_TOKEN},
    )
    assert resp.status_code == 401
    assert client.producer.sent == []


async def test_bots_without_token_rejected_401(client: Any) -> None:
    resp = await client.client.post("/api/internal/agent/bots", json=BOT_BODY)
    assert resp.status_code == 401


# ── 入站:事件幂等 ──


async def test_events_creates_row_and_enqueues_once(client: Any) -> None:
    resp = await client.client.post(
        "/api/internal/agent/events",
        json=EVENT_BODY,
        headers={"X-Agent-Token": AGENT_TOKEN},
    )
    assert resp.status_code == 200
    assert resp.json() == {"success": True}
    # 只入队一次:kind=agent_event,run_id 带落库行 id
    assert len(client.producer.sent) == 1
    job = client.producer.sent[0]
    assert job.kind == RUN_JOB_KIND_AGENT_EVENT
    assert job.run_id == "agent-event-1"
    assert job.user_id == 0
    # 幂等键落库
    assert (EVENT_BODY["serverMsgId"], EVENT_BODY["type"]) in client.store.inbound


async def test_event_model_preserves_content_and_msg_type() -> None:
    """事件原文/msgType 不能因 extra=ignore 被丢弃(决策与索引直接消费)。"""
    from rag_server.modules.bridge.router import AgentEventReq

    parsed = AgentEventReq.model_validate(EVENT_BODY)
    dumped = parsed.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert dumped["content"] == "大家早上好"
    assert dumped["msgType"] == "text"


async def test_events_duplicate_delivery_enqueues_only_once(client: Any) -> None:
    headers = {"X-Agent-Token": AGENT_TOKEN}
    for _ in range(3):
        resp = await client.client.post(
            "/api/internal/agent/events", json=EVENT_BODY, headers=headers
        )
        assert resp.status_code == 200
        assert resp.json() == {"success": True}
    # 三次都 200,但只有一次入队;存储只有一行(后两次被 ON CONFLICT 忽略)
    assert len(client.producer.sent) == 1
    assert len(client.store.inbound) == 1
    assert client.store.insert_attempts == 3


# ── 入站:bot 登记 ──


async def test_bots_upsert_and_update_not_insert(client: Any) -> None:
    headers = {"X-Agent-Token": AGENT_TOKEN}
    resp = await client.client.post("/api/internal/agent/bots", json=BOT_BODY, headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"success": True}
    assert client.store.bots[BOT_BODY["botUserId"]]["enabled"] is True

    again = await client.client.post(
        "/api/internal/agent/bots",
        json={**BOT_BODY, "enabled": False},
        headers=headers,
    )
    assert again.status_code == 200
    # 同 bot_user_id 更新不新增
    assert len(client.store.bots) == 1
    assert client.store.bots[BOT_BODY["botUserId"]]["enabled"] is False


# ── 出站:BizClient ──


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


async def test_biz_client_pull_messages_for_uses_act_as() -> None:
    """服务委托(OBO):以服务身份(X-Agent-Token)+ actAs 声明拉消息,不传用户凭证。"""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        seen["x_agent_token"] = request.headers.get("x-agent-token")
        return httpx.Response(
            200, json={"success": True, "data": [], "hasMore": False, "beforeSeq": 0}
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.pull_messages_for(conversation_id="conv-1", limit=30, before_seq=5, act_as=700)
    finally:
        await biz.close()
    assert seen["params"] == {
        "conversationId": "conv-1",
        "limit": "30",
        "beforeSeq": "5",
        "actAs": "700",
    }
    # 服务身份走 X-Agent-Token(构造时已带),不得携带用户 Bearer token
    assert seen["x_agent_token"] == "token-1"
    assert "authorization" not in seen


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
            client_msg_id="agent-msg-1",
            content="你好,我是群助手",
            mentions=[1001],
            extra={"replyTo": 42},
        )
    finally:
        await biz.close()
    assert seen["body"] == {
        "botUserId": 2001,
        "conversationId": "group_9001",
        "clientMsgId": "agent-msg-1",
        "content": "你好,我是群助手",
        "type": "text",
        "mentions": [1001],
        "extra": {"replyTo": 42},
    }
    assert result["data"] == {"serverMsgId": 77, "seq": 8, "deduped": False}


async def test_biz_client_send_message_defaults_mentions_extra() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"success": True, "data": {"serverMsgId": 1, "seq": 1, "deduped": False}}
        )

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.send_message_bot(2001, "group_9001", "c-2", "hi")
    finally:
        await biz.close()
    assert seen["body"]["type"] == "text"
    assert seen["body"]["mentions"] == []
    assert seen["body"]["extra"] == {}


async def test_biz_client_sync_settings_omits_unset_fields() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"success": True})

    biz = BizClient("http://biz:3007", "token-1", transport=httpx.MockTransport(handler))
    try:
        await biz.sync_settings(user_id=7, proactive_enabled=True)
    finally:
        await biz.close()
    assert seen["body"] == {"userId": 7, "proactiveEnabled": True}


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
