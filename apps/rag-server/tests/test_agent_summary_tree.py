"""Agent 面板分层摘要树展示接口与树组装单测。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from httpx import ASGITransport, AsyncClient
from rag_server.deps import get_ctx, get_current_user
from rag_server.main import create_app
from rag_server.modules.agents import router as agents_router
from rag_server.modules.agents.pipeline import build_summary_tree_view


def _node(
    node_id: int,
    *,
    level: int = 0,
    seq_from: int = 1,
    seq_to: int = 20,
    title: str = "",
    child_ids: list[int] | None = None,
) -> dict[str, Any]:
    return {
        "id": node_id,
        "level": level,
        "seqFrom": seq_from,
        "seqTo": seq_to,
        "title": title or f"node-{node_id}",
        "content": f"content-{node_id}",
        "structured": {},
        "childIds": list(child_ids or []),
        "sourceMsgIds": [],
    }


def test_build_summary_tree_view_nests_children_and_sorts_by_seq() -> None:
    nodes = [
        _node(3, level=0, seq_from=21, seq_to=40),
        _node(1, level=0, seq_from=1, seq_to=20),
        _node(10, level=1, seq_from=1, seq_to=40, child_ids=[3, 1]),
    ]

    tree = build_summary_tree_view(nodes)

    assert len(tree) == 1
    assert tree[0]["id"] == 10
    assert [child["id"] for child in tree[0]["children"]] == [1, 3]


def test_build_summary_tree_view_keeps_orphans_as_roots_and_ignores_missing_children() -> None:
    nodes = [
        _node(10, level=1, seq_from=1, seq_to=40, child_ids=[1, 999]),
        _node(1, level=0, seq_from=1, seq_to=20),
        _node(2, level=0, seq_from=21, seq_to=40),
    ]

    tree = build_summary_tree_view(nodes)

    assert [root["id"] for root in tree] == [10, 2]
    assert [child["id"] for child in tree[0]["children"]] == [1]


def test_build_summary_tree_view_breaks_cycles_defensively() -> None:
    nodes = [
        _node(1, level=1, seq_from=1, seq_to=20, child_ids=[2]),
        _node(2, level=1, seq_from=1, seq_to=20, child_ids=[1]),
    ]

    tree = build_summary_tree_view(nodes)

    assert {root["id"] for root in tree} == {1, 2}
    for root in tree:
        assert root["children"] == []


def _make_app(monkeypatch: pytest.MonkeyPatch, owner_user_id: int, *, agent_status: str = "active") -> Any:
    class FakeRepo:
        def __init__(self, _session_factory: Any) -> None:
            pass

        async def get_agent(self, agent_id: int) -> Any:
            return SimpleNamespace(
                id=int(agent_id), owner_user_id=owner_user_id, status=agent_status
            )

    class FakeStore:
        calls: ClassVar[list[tuple[int, int | None]]] = []

        def __init__(self, _session_factory: Any) -> None:
            pass

        async def agent_summary_trees(self, agent_id: int, group_id: int | None = None) -> dict[str, Any]:
            FakeStore.calls.append((int(agent_id), group_id))
            if group_id is None:
                return {
                    "agentId": int(agent_id),
                    "groupCount": 1,
                    "nodeCount": 1,
                    "groups": [
                        {
                            "groupId": 250,
                            "conversationId": "group_250",
                            "scopeId": f"{agent_id}:250",
                            "nodeCount": 1,
                            "maxLevel": 0,
                            "summaryThroughSeq": 120,
                            "latestUpdatedAt": "2026-12-17T13:50:11+00:00",
                        }
                    ],
                }
            return {
                "agentId": int(agent_id),
                "groupCount": 1,
                "nodeCount": 1,
                "groups": [
                    {
                        "groupId": 250,
                        "conversationId": "group_250",
                        "scopeId": f"{agent_id}:250",
                        "nodeCount": 1,
                        "rootCount": 1,
                        "maxLevel": 0,
                        "summaryThroughSeq": 120,
                        "tree": [_node(1, title="真实摘要叶子")],
                    }
                ],
            }

    monkeypatch.setattr(agents_router, "AgentRepository", FakeRepo)
    monkeypatch.setattr(agents_router, "GroupMemoryStore", FakeStore)
    app = create_app()
    app.dependency_overrides[get_ctx] = lambda: SimpleNamespace(session_factory=object())
    app.dependency_overrides[get_current_user] = lambda: 116
    return SimpleNamespace(app=app, store=FakeStore)


async def test_summary_trees_endpoint_owner_can_read_list_and_group_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        list_resp = await client.get("/api/agents/42/summary-trees")
        detail_resp = await client.get("/api/agents/42/summary-trees?groupId=250")

    assert list_resp.status_code == 200
    list_body = list_resp.json()
    assert list_body["success"] is True
    assert list_body["data"]["agentId"] == 42
    assert list_body["data"]["groups"][0]["groupId"] == 250
    assert detail_resp.status_code == 200
    detail_body = detail_resp.json()
    assert detail_body["data"]["groups"][0]["tree"][0]["title"] == "真实摘要叶子"
    assert holder.store.calls == [(42, None), (42, 250)]


async def test_summary_trees_endpoint_rejects_invalid_group_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get("/api/agents/42/summary-trees?groupId=0")

    assert resp.status_code == 422
    assert holder.store.calls == []


async def test_summary_trees_endpoint_hides_other_owners_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=117)
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get("/api/agents/42/summary-trees")

    assert resp.status_code == 404
    assert holder.store.calls == []


async def test_summary_trees_endpoint_hides_deleted_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder = _make_app(monkeypatch, owner_user_id=116, agent_status="deleted")
    async with AsyncClient(transport=ASGITransport(app=holder.app), base_url="http://test") as client:
        resp = await client.get("/api/agents/42/summary-trees")

    assert resp.status_code == 404
    assert holder.store.calls == []
