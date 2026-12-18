"""Agent 持久化记忆查看只读接口契约测试(ASGI + dependency override + Fake)。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from httpx import ASGITransport, AsyncClient
from rag_server.deps import get_ctx, get_current_user
from rag_server.main import create_app
from rag_server.modules.agents import memory_inspect as inspect_mod
from rag_server.modules.agents import router as agents_router


def _make_app(
    monkeypatch: pytest.MonkeyPatch,
    owner_user_id: int,
    *,
    agent_status: str = "active",
    agent_exists: bool = True,
    user_id: int = 116,
) -> Any:
    class FakeRepo:
        def __init__(self, _session_factory: Any) -> None:
            pass

        async def get_agent(self, agent_id: int) -> Any:
            if not agent_exists:
                return None
            return SimpleNamespace(
                id=int(agent_id), owner_user_id=owner_user_id, status=agent_status
            )

    class FakeStore:
        calls: ClassVar[list[tuple[str, dict[str, Any]]]] = []

        def __init__(self, _session_factory: Any) -> None:
            pass

        async def overview(self, agent_id: int) -> dict[str, Any]:
            FakeStore.calls.append(("overview", {"agent_id": agent_id}))
            return {
                "agentId": agent_id,
                "groupCount": 1,
                "groups": [
                    {
                        "groupId": 250,
                        "conversationId": "group_250",
                        "scopeId": f"{agent_id}:250",
                        "status": "active",
                        "summaryNodeCount": 2,
                        "maxLevel": 1,
                        "summaryThroughSeq": 120,
                        "summaryStatus": "idle",
                        "summaryCount": 1,
                        "memoryActiveCount": 3,
                        "memoryTotalCount": 4,
                        "factActiveCount": 2,
                        "factTotalCount": 2,
                        "threadCount": 1,
                        "chunkActiveCount": 5,
                        "chunkStaleCount": 1,
                        "chunkTotalCount": 6,
                    }
                ],
                "totals": {
                    "summaryNodes": 2, "summaries": 1,
                    "memoryActiveCount": 3, "memoryTotalCount": 4,
                    "factActiveCount": 2, "factTotalCount": 2,
                    "threads": 1,
                    "chunkActiveCount": 5, "chunkStaleCount": 1, "chunkTotalCount": 6,
                },
            }

        async def conversation_summaries(
            self, agent_id: int, *, group_id: int | None = None, limit: int = 20, offset: int = 0
        ) -> dict[str, Any]:
            FakeStore.calls.append(
                ("conversation_summaries", {"agent_id": agent_id, "group_id": group_id,
                                            "limit": limit, "offset": offset})
            )
            return {
                "agentId": agent_id, "total": 1, "limit": limit, "offset": offset,
                "items": [
                    {
                        "id": 7, "groupId": 250, "conversationId": "group_250",
                        "summary": "早期对话摘要", "summarizedFromSeq": 1,
                        "summarizedThroughSeq": 120, "messageCount": 120,
                        "promptVersion": "v1",
                        "createdAt": "2026-12-17T13:50:11+00:00",
                        "updatedAt": "2026-12-17T13:50:11+00:00",
                    }
                ],
            }

        async def facts(
            self, agent_id: int, *, group_id: int | None = None, status: str | None = None,
            limit: int = 20, offset: int = 0,
        ) -> dict[str, Any]:
            FakeStore.calls.append(
                ("facts", {"agent_id": agent_id, "group_id": group_id, "status": status,
                           "limit": limit, "offset": offset})
            )
            return {
                "agentId": agent_id, "total": 1, "limit": limit, "offset": offset,
                "items": [
                    {
                        "id": 11, "groupId": 250, "conversationId": "group_250",
                        "agentId": agent_id, "factType": "fact",
                        "canonicalText": "每周五发版", "subject": "发版", "predicate": "时间",
                        "object": "周五", "validFrom": None, "validTo": None,
                        "recordedAt": "2026-12-17T13:50:11+00:00",
                        "sourceSeqFrom": 1, "sourceSeqTo": 2, "sourceMsgIds": [101, 102],
                        "confidence": 0.9, "status": "active",
                        "ownerProtected": False, "createdByKind": "llm",
                        "supersedesId": None, "supersededById": None,
                        "promptVersion": "v1", "model": "gpt-x",
                        "lastConfirmedAt": None, "meta": {},
                        "createdAt": "2026-12-17T13:50:11+00:00",
                        "updatedAt": "2026-12-17T13:50:11+00:00",
                    }
                ],
            }

        async def threads(
            self, agent_id: int, *, group_id: int | None = None, limit: int = 20, offset: int = 0
        ) -> dict[str, Any]:
            FakeStore.calls.append(
                ("threads", {"agent_id": agent_id, "group_id": group_id,
                             "limit": limit, "offset": offset})
            )
            return {
                "agentId": agent_id, "total": 1, "limit": limit, "offset": offset,
                "items": [
                    {
                        "id": "th-1", "groupId": 250, "conversationId": "group_250",
                        "scopeId": f"{agent_id}:250", "title": "发版讨论",
                        "topicTags": ["发版"], "participants": [1, 2],
                        "seqFrom": 1, "seqTo": 5, "timeFrom": None, "timeTo": None,
                        "status": "active", "summary": "线程摘要", "structured": {},
                        "version": 1, "messageCount": 2,
                        "updatedAt": "2026-12-17T13:50:11+00:00",
                    }
                ],
            }

        async def thread_detail(self, agent_id: int, thread_id: str) -> dict[str, Any]:
            FakeStore.calls.append(
                ("thread_detail", {"agent_id": agent_id, "thread_id": thread_id})
            )
            if thread_id == "missing":
                from rag_server.errors import NotFoundError

                raise NotFoundError("线程不存在")
            return {
                "agentId": agent_id, "groupId": 250,
                "thread": {
                    "id": thread_id, "groupId": 250, "conversationId": "group_250",
                    "scopeId": f"{agent_id}:250", "title": "发版讨论",
                    "topicTags": [], "participants": [1],
                    "seqFrom": 1, "seqTo": 5, "timeFrom": None, "timeTo": None,
                    "status": "active", "summary": "线程摘要", "structured": {},
                    "version": 1, "messageCount": 1,
                    "updatedAt": "2026-12-17T13:50:11+00:00",
                },
                "messages": [
                    {
                        "id": 1, "threadId": thread_id, "msgId": 101, "seq": 1,
                        "weight": 1.0, "relationReason": None, "confidence": None,
                        "createdAt": "2026-12-17T13:50:11+00:00",
                    }
                ],
            }

        async def message_chunks(
            self, agent_id: int, *, group_id: int | None = None, status: str | None = None,
            limit: int = 20, offset: int = 0,
        ) -> dict[str, Any]:
            FakeStore.calls.append(
                ("message_chunks", {"agent_id": agent_id, "group_id": group_id,
                                    "status": status, "limit": limit, "offset": offset})
            )
            return {
                "agentId": agent_id, "total": 1, "limit": limit, "offset": offset,
                "items": [
                    {
                        "id": 21, "chunkId": "c-1", "groupId": 250,
                        "conversationId": "group_250", "seqFrom": 1, "seqTo": 5,
                        "msgIds": [101, 102], "partIndex": 0, "parentMsgId": None,
                        "content": "分块正文", "contentHash": "hash", "tokenCount": 10,
                        "timeFrom": None, "timeTo": None, "senderIds": [1],
                        "msgTypes": ["text"], "threadId": "th-1", "importance": 0,
                        "chunkerVersion": 1, "status": "active",
                        "createdAt": "2026-12-17T13:50:11+00:00",
                        "updatedAt": "2026-12-17T13:50:11+00:00",
                    }
                ],
            }

    FakeStore.calls = []
    monkeypatch.setattr(agents_router, "AgentRepository", FakeRepo)
    monkeypatch.setattr(agents_router, "AgentMemoryInspectStore", FakeStore)
    app = create_app()
    app.dependency_overrides[get_ctx] = lambda: SimpleNamespace(session_factory=object())
    app.dependency_overrides[get_current_user] = lambda: user_id
    return SimpleNamespace(app=app, store=FakeStore)


ENDPOINTS = [
    ("/api/agents/42/memory-overview", {}),
    ("/api/agents/42/conversation-summaries", {}),
    ("/api/agents/42/facts", {}),
    ("/api/agents/42/threads", {}),
    ("/api/agents/42/threads/th-1", {}),
    ("/api/agents/42/message-chunks", {}),
]


async def test_owner_can_read_all_six_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        overview = await client.get("/api/agents/42/memory-overview")
        summaries = await client.get(
            "/api/agents/42/conversation-summaries?groupId=250&limit=10&offset=5"
        )
        facts = await client.get("/api/agents/42/facts?groupId=250&status=active&limit=15&offset=2")
        threads = await client.get("/api/agents/42/threads?groupId=250&limit=5&offset=1")
        detail = await client.get("/api/agents/42/threads/th-1")
        chunks = await client.get(
            "/api/agents/42/message-chunks?groupId=250&status=stale&limit=30&offset=0"
        )

    assert overview.status_code == 200
    body = overview.json()
    assert body["success"] is True
    assert body["data"]["agentId"] == 42
    assert body["data"]["groupCount"] == 1
    assert body["data"]["totals"]["summaryNodes"] == 2
    assert body["data"]["groups"][0]["scopeId"] == "42:250"

    assert summaries.status_code == 200
    sdata = summaries.json()["data"]
    assert sdata["total"] == 1
    assert sdata["limit"] == 10
    assert sdata["offset"] == 5
    assert sdata["items"][0]["summary"] == "早期对话摘要"

    assert facts.status_code == 200
    fdata = facts.json()["data"]
    assert fdata["items"][0]["canonicalText"] == "每周五发版"
    assert fdata["items"][0]["sourceMsgIds"] == [101, 102]

    assert threads.status_code == 200
    tdata = threads.json()["data"]
    assert tdata["items"][0]["id"] == "th-1"
    assert tdata["items"][0]["messageCount"] == 2

    assert detail.status_code == 200
    ddata = detail.json()["data"]
    assert ddata["agentId"] == 42
    assert ddata["groupId"] == 250
    assert ddata["thread"]["id"] == "th-1"
    assert ddata["messages"][0]["msgId"] == 101

    assert chunks.status_code == 200
    cdata = chunks.json()["data"]
    assert cdata["items"][0]["chunkId"] == "c-1"
    assert cdata["items"][0]["status"] == "active"

    calls = holder.store.calls
    assert calls[0] == ("overview", {"agent_id": 42})
    assert calls[1] == (
        "conversation_summaries",
        {"agent_id": 42, "group_id": 250, "limit": 10, "offset": 5},
    )
    assert calls[2] == (
        "facts",
        {"agent_id": 42, "group_id": 250, "status": "active", "limit": 15, "offset": 2},
    )
    assert calls[3] == (
        "threads",
        {"agent_id": 42, "group_id": 250, "limit": 5, "offset": 1},
    )
    assert calls[4] == ("thread_detail", {"agent_id": 42, "thread_id": "th-1"})
    assert calls[5] == (
        "message_chunks",
        {"agent_id": 42, "group_id": 250, "status": "stale", "limit": 30, "offset": 0},
    )


@pytest.mark.parametrize("path", [p for p, _ in ENDPOINTS])
async def test_other_owner_gets_404_on_all_endpoints(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=999, user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get(path)

    assert resp.status_code == 404
    assert holder.store.calls == []


@pytest.mark.parametrize("path", [p for p, _ in ENDPOINTS])
async def test_deleted_agent_gets_404_on_all_endpoints(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116, agent_status="deleted")
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get(path)

    assert resp.status_code == 404
    assert holder.store.calls == []


@pytest.mark.parametrize(
    "query",
    ["groupId=0", "limit=0", "limit=101", "offset=-1"],
)
async def test_invalid_query_params_return_422(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get(f"/api/agents/42/facts?{query}")

    assert resp.status_code == 422
    assert holder.store.calls == []


@pytest.mark.parametrize(
    "path",
    [
        "/api/agents/42/facts?status=bogus",
        "/api/agents/42/message-chunks?status=bogus",
    ],
)
async def test_invalid_status_returns_400(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)

    # 用真实 store 的校验逻辑(不伪造数据库:非法 status 在开 session 前就抛错)。
    monkeypatch.setattr(
        agents_router, "AgentMemoryInspectStore", inspect_mod.AgentMemoryInspectStore
    )
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get(path)

    assert resp.status_code == 400
    assert resp.json()["message"] == "status 取值非法"


async def test_thread_detail_missing_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get("/api/agents/42/threads/missing")

    assert resp.status_code == 404
    assert resp.json()["message"] == "线程不存在"


async def test_empty_data_still_has_page_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)

    class EmptyStore:
        def __init__(self, _session_factory: Any) -> None:
            pass

        async def conversation_summaries(self, agent_id: int, **kwargs: Any) -> dict[str, Any]:
            return {"agentId": agent_id, "total": 0, "limit": kwargs.get("limit", 20),
                    "offset": kwargs.get("offset", 0), "items": []}

        async def facts(self, agent_id: int, **kwargs: Any) -> dict[str, Any]:
            return {"agentId": agent_id, "total": 0, "limit": kwargs.get("limit", 20),
                    "offset": kwargs.get("offset", 0), "items": []}

        async def threads(self, agent_id: int, **kwargs: Any) -> dict[str, Any]:
            return {"agentId": agent_id, "total": 0, "limit": kwargs.get("limit", 20),
                    "offset": kwargs.get("offset", 0), "items": []}

        async def message_chunks(self, agent_id: int, **kwargs: Any) -> dict[str, Any]:
            return {"agentId": agent_id, "total": 0, "limit": kwargs.get("limit", 20),
                    "offset": kwargs.get("offset", 0), "items": []}

    monkeypatch.setattr(agents_router, "AgentMemoryInspectStore", EmptyStore)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        for path in [
            "/api/agents/42/conversation-summaries",
            "/api/agents/42/facts",
            "/api/agents/42/threads",
            "/api/agents/42/message-chunks",
        ]:
            resp = await client.get(path)
            assert resp.status_code == 200
            data = resp.json()["data"]
            assert data["total"] == 0
            assert data["items"] == []
            assert data["limit"] == 20
            assert data["offset"] == 0


async def test_store_rejects_invalid_status_before_touching_session() -> None:
    from rag_server.errors import BadRequestError

    store = inspect_mod.AgentMemoryInspectStore(None)  # type: ignore[arg-type]
    with pytest.raises(BadRequestError, match="status 取值非法"):
        await store.facts(42, status="bogus")
    with pytest.raises(BadRequestError, match="status 取值非法"):
        await store.message_chunks(42, status="superseded")


def test_iso_and_as_int_helpers() -> None:
    import datetime as dt

    assert inspect_mod._iso(None) is None
    assert inspect_mod._iso("2026-01-01") == "2026-01-01"
    assert inspect_mod._iso(dt.datetime(2026, 1, 1, 12, 0, 0)).startswith("2026-01-01T12:00:00")
    assert inspect_mod._as_int(None) == 0
    assert inspect_mod._as_int("5") == 5
    assert inspect_mod._as_int("bad", default=7) == 7
    assert inspect_mod._as_list(None) == []
    assert inspect_mod._as_dict(None) == {}


def test_id_list_keeps_only_positive_int_ids() -> None:
    assert inspect_mod._id_list([1, "2", 3]) == [1, 2, 3]
    assert inspect_mod._id_list((7, "9")) == [7, 9]
    assert 0 not in inspect_mod._id_list([0, "0", -1, "-2", None, "abc", True, False])
    assert inspect_mod._id_list([None, "abc", 0, -3, True, False, 5, "6"]) == [5, 6]
    assert inspect_mod._id_list(None) == []
    assert inspect_mod._id_list("5") == []
    assert inspect_mod._id_list(5) == []
    assert inspect_mod._id_list({"a": 1}) == []


def test_store_serializers_filter_dirty_id_lists() -> None:
    fact_row = SimpleNamespace(
        id=11, conversation_id="c", agent_id=42, fact_type="fact", canonical_text="t",
        subject="s", predicate="p", object="o", valid_from=None, valid_to=None,
        recorded_at=None, source_seq_from=1, source_seq_to=2,
        source_msg_ids=[101, "102", None, "bad", 0, -5, True],
        confidence=0.9, status="active", owner_protected=False, created_by_kind="llm",
        supersedes_id=None, superseded_by_id=None, prompt_version="v1", model="m",
        last_confirmed_at=None, meta={}, created_at=None, updated_at=None,
    )
    fact_item = inspect_mod.AgentMemoryInspectStore._fact_item(fact_row, 250)
    assert fact_item["sourceMsgIds"] == [101, 102]

    thread_row = SimpleNamespace(
        id="th-1", conversation_id="c", scope_id="42:250", title="", topic_tags=[],
        participants=[1, "2", None, 0, False], seq_from=1, seq_to=2, time_from=None,
        time_to=None, status="active", summary="", structured={}, version=1,
        updated_at=None,
    )
    thread_item = inspect_mod.AgentMemoryInspectStore._thread_item(thread_row, None, 0)
    assert thread_item["participants"] == [1, 2]

    chunk_row = SimpleNamespace(
        id=21, chunk_id="ch-1", conversation_id="c", seq_from=1, seq_to=5,
        msg_ids=[101, "bad", None, 0], part_index=0, parent_msg_id=None, content="",
        content_hash="h", token_count=1, time_from=None, time_to=None,
        sender_ids=[1, -1, True, "3"], msg_types=["text", 2], thread_id="th-1",
        importance=0, chunker_version=1, status="active", created_at=None,
        updated_at=None,
    )
    chunk_item = inspect_mod.AgentMemoryInspectStore._chunk_item(chunk_row, 250)
    assert chunk_item["msgIds"] == [101]
    assert chunk_item["senderIds"] == [1, 3]
    assert chunk_item["msgTypes"] == ["text", "2"]
