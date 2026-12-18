# ruff: noqa: RUF001
"""Phase 1/2/3 群聊全量覆盖流水线、L5 分层检索与事件驱动单测."""

from __future__ import annotations

from typing import Any

import pytest
from agent_fakes import FakeBiz, FakeLlm, FakeRepo, make_settings
from rag_server.modules.agents.group_retriever import GroupMemoryRetriever
from rag_server.modules.agents.pipeline import (
    GroupMemoryPipelineService,
    chunk_message,
    parse_facts_json,
    parse_summary_node_json,
)
from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.agents.responder import AgentResponder


class FakePipelineStore:
    """内存版 GroupMemoryStore(覆盖流水线与检索用到的全部方法)."""

    def __init__(self) -> None:
        self.watermarks: dict[tuple[str, str, str], int] = {}
        self.wm_status: dict[tuple[str, str, str], str] = {}
        self.intervals: list[dict[str, Any]] = []
        self.dead_letters: list[dict[str, Any]] = []
        self.chunks: dict[str, dict[str, Any]] = {}
        self.nodes: list[dict[str, Any]] = []
        self.node_seq = 0
        self.threads: dict[str, dict[str, Any]] = {}
        self.thread_msgs: dict[tuple[str, int], str] = {}
        self.facts: list[dict[str, Any]] = []
        self.fact_seq = 0
        self.scopes: dict[tuple[int, int], dict[str, Any]] = {}
        self.events: dict[int, dict[str, Any]] = {}
        self.event_ids: dict[str, int] = {}
        self.event_seq = 0

    async def get_watermark(self, scope_type: str, scope_id: str, view: str) -> int:
        return int(self.watermarks.get((scope_type, scope_id, view), 0))

    async def set_watermark(
        self, scope_type: str, scope_id: str, view: str, seq: int, *,
        status: str = "idle", error: str | None = None, allow_rewind: bool = False,
    ) -> None:
        key = (scope_type, scope_id, view)
        old = int(self.watermarks.get(key, 0))
        self.watermarks[key] = int(seq) if allow_rewind else max(old, int(seq))
        self.wm_status[key] = status

    async def record_interval(
        self, scope_type: str, scope_id: str, view: str, job_type: str,
        seq_from: int, seq_to: int, state: str, *, version: int = 1, error: str | None = None,
    ) -> None:
        self.intervals.append(
            {"scope_id": scope_id, "view": view, "job_type": job_type,
             "seq_from": seq_from, "seq_to": seq_to, "state": state, "version": version}
        )

    async def add_dead_letter(self, **kwargs: Any) -> None:
        self.dead_letters.append(kwargs)

    async def upsert_chunks(self, chunks: list[Any]) -> None:
        for c in chunks:
            self.chunks[c.chunk_id] = {
                "chunk_id": c.chunk_id, "conversation_id": c.conversation_id,
                "seq_from": c.seq_from, "seq_to": c.seq_to, "msg_ids": list(c.msg_ids),
                "part_index": c.part_index, "content": c.content,
                "token_count": c.token_count, "status": "active",
                "importance": c.importance, "sender_ids": list(c.sender_ids),
            }

    async def mark_chunks_stale_for_msg(self, conversation_id: str, msg_id: int) -> list[str]:
        ids: list[str] = []
        for cid, chunk in self.chunks.items():
            if chunk["conversation_id"] == conversation_id and chunk["status"] == "active" and msg_id in chunk["msg_ids"]:
                chunk["status"] = "stale"
                ids.append(cid)
        return ids

    async def delete_chunks_by_ids(self, chunk_ids: list[str]) -> None:
        for cid in chunk_ids:
            self.chunks.pop(cid, None)

    async def list_chunks(self, conversation_id: str, *, status: str = "active", limit: int = 1000) -> list[dict[str, Any]]:
        rows = [dict(c) for c in self.chunks.values() if c["conversation_id"] == conversation_id and c["status"] == status]
        rows.sort(key=lambda c: (c["seq_from"], c["part_index"]))
        return rows[:limit]

    async def get_chunks_by_ids(self, chunk_ids: list[str]) -> list[dict[str, Any]]:
        return [dict(self.chunks[c]) for c in chunk_ids if c in self.chunks]

    async def upsert_summary_node(self, data: dict[str, Any]) -> dict[str, Any]:
        same = [
            n for n in self.nodes
            if n["scope_id"] == data["scope_id"] and n["level"] == int(data["level"])
            and n["seq_from"] == int(data["seq_from"]) and n["seq_to"] == int(data["seq_to"])
            and n["status"] == "active"
        ]
        if same and same[0]["content_hash"] == data.get("content_hash"):
            return dict(same[0])
        version = 1
        for old in same:
            version = max(version, int(old["version"]) + 1)
            old["status"] = "superseded"
        self.node_seq += 1
        node = {
            "id": self.node_seq, "scope_type": "agent_group", "scope_id": data["scope_id"],
            "conversation_id": data["conversation_id"], "level": int(data["level"]),
            "seq_from": int(data["seq_from"]), "seq_to": int(data["seq_to"]),
            "title": data.get("title") or "", "content": data["content"],
            "structured": data.get("structured") or {}, "child_ids": list(data.get("child_ids") or []),
            "source_msg_ids": list(data.get("source_msg_ids") or []),
            "version": version, "status": "active", "content_hash": data.get("content_hash", ""),
            "time_from": data.get("time_from"), "time_to": data.get("time_to"),
        }
        self.nodes.append(node)
        return dict(node)

    async def list_active_summary_nodes(self, scope_id: str, *, conversation_id: str | None = None, level: int | None = None, limit: int = 500) -> list[dict[str, Any]]:
        rows = [
            dict(n) for n in self.nodes
            if n["scope_id"] == scope_id and n["status"] == "active"
            and (conversation_id is None or n["conversation_id"] == conversation_id)
            and (level is None or n["level"] == level)
        ]
        rows.sort(key=lambda n: (n["level"], n["seq_from"]))
        return rows[:limit]

    async def mark_summary_nodes_stale(self, scope_id: str, seq_from: int, seq_to: int) -> int:
        count = 0
        for n in self.nodes:
            if n["scope_id"] == scope_id and n["status"] == "active" and n["seq_from"] <= seq_to and n["seq_to"] >= seq_from:
                n["status"] = "stale"
                count += 1
        return count

    async def upsert_thread(self, data: dict[str, Any]) -> None:
        self.threads[data["id"]] = dict(data)

    async def assign_thread_message(self, *, thread_id: str, conversation_id: str, msg_id: int, seq: int, relation_reason: str, confidence: float = 0.9) -> bool:
        key = (conversation_id, int(msg_id))
        if key in self.thread_msgs:
            return False
        self.thread_msgs[key] = thread_id
        return True

    async def get_thread_by_message(self, conversation_id: str, msg_id: int) -> str | None:
        return self.thread_msgs.get((conversation_id, int(msg_id)))

    async def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        row = self.threads.get(thread_id)
        return dict(row) if row else None

    async def list_threads(self, scope_id: str, conversation_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = [dict(t) for t in self.threads.values() if t["scope_id"] == scope_id and t["conversation_id"] == conversation_id]
        rows.sort(key=lambda t: str(t.get("updated_at") or ""), reverse=True)
        return rows[:limit]

    async def remove_thread_message(self, conversation_id: str, msg_id: int) -> None:
        self.thread_msgs.pop((conversation_id, int(msg_id)), None)

    async def list_active_facts(self, conversation_id: str, agent_id: int | None = None, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = [
            dict(f) for f in self.facts
            if f["conversation_id"] == conversation_id and f["status"] == "active"
            and (agent_id is None or f["agent_id"] in (int(agent_id), None))
        ]
        return rows[:limit]

    async def find_facts_for_slot(self, conversation_id: str, agent_id: int | None, subject: str | None, predicate: str | None) -> list[dict[str, Any]]:
        if not subject or not predicate:
            return []
        return [
            dict(f) for f in self.facts
            if f["conversation_id"] == conversation_id and f["agent_id"] == agent_id
            and f["subject"] == subject and f["predicate"] == predicate and f["status"] == "active"
        ]

    async def find_fact_by_hash(self, conversation_id: str, agent_id: int | None, normalized_hash: str) -> dict[str, Any] | None:
        for f in self.facts:
            if f["conversation_id"] == conversation_id and f["agent_id"] == agent_id and f["normalized_hash"] == normalized_hash and f["status"] == "active":
                return dict(f)
        return None

    async def insert_fact(self, data: dict[str, Any]) -> dict[str, Any]:
        self.fact_seq += 1
        row = dict(data)
        row["id"] = self.fact_seq
        row["status"] = row.get("status", "active")
        row["valid_from"] = row.get("valid_from")
        row["source_msg_ids"] = list(row.get("source_msg_ids") or [])
        row["confidence"] = float(row.get("confidence") or 0)
        self.facts.append(row)
        return dict(row)

    async def supersede_fact(self, old_id: int, new_id: int) -> None:
        for f in self.facts:
            if f["id"] == old_id:
                f["status"] = "superseded"
                f["superseded_by_id"] = new_id

    async def invalidate_facts_by_seq(self, conversation_id: str, seq: int) -> int:
        count = 0
        for f in self.facts:
            if f["conversation_id"] == conversation_id and f["status"] == "active" and f.get("source_seq_from") == seq and not f.get("owner_protected"):
                f["status"] = "disputed"
                count += 1
        return count

    async def upsert_scope(self, *, agent_id: int, group_id: int, bot_user_id: int, conversation_id: str) -> None:
        self.scopes[(int(agent_id), int(group_id))] = {
            "agent_id": int(agent_id), "group_id": int(group_id),
            "bot_user_id": int(bot_user_id), "conversation_id": conversation_id, "status": "active",
        }

    async def list_scopes_by_conversation(self, conversation_id: str) -> list[dict[str, Any]]:
        return [dict(s) for s in self.scopes.values() if s["conversation_id"] == conversation_id]

    async def create_message_event(self, **kwargs: Any) -> tuple[int, bool]:
        eid = kwargs["event_id"]
        if eid in self.event_ids:
            return self.event_ids[eid], False
        self.event_seq += 1
        self.event_ids[eid] = self.event_seq
        self.events[self.event_seq] = {"id": self.event_seq, "status": "pending", **kwargs}
        return self.event_seq, True

    async def get_message_event(self, event_id: int) -> dict[str, Any] | None:
        row = self.events.get(int(event_id))
        return dict(row) if row else None

    async def list_pending_message_events(self, limit: int = 100) -> list[dict[str, Any]]:
        return [dict(e) for e in self.events.values() if e["status"] == "pending"][:limit]

    async def mark_message_event_processed(self, event_id: int) -> None:
        row = self.events.get(int(event_id))
        if row:
            row["status"] = "processed"

    async def coverage_snapshot(self, scope_id: str, conversation_id: str) -> dict[str, Any]:
        return {"scope_id": scope_id, "conversation_id": conversation_id}


def _seed_agent(repo: FakeRepo) -> Any:
    async def _make() -> Any:
        agent = await repo.create_agent(
            owner_user_id=1, name="小助手", avatar=None, description=None,
            instructions="回答群问题", status="active",
        )
        agent.biz_bot_user_id = 7
        return agent

    return _make()


def _leaf_reply(i: int) -> str:
    seq = (i - 1) * 5 + 1
    return (
        f'{{"title":"窗口{i}","summary":"窗口{i}摘要:决定周三发布","key_facts":'
        f'[{{"text":"周三发布","seq":{seq}}}],"decisions":[],"commitments":[],'
        '"open_questions":[],"entities":["发布窗口"],"topic_tags":["发布"],"uncertainties":[]}'
    )


def test_chunk_message_deterministic_and_long_split() -> None:
    msg = {"id": 101, "seq": 1, "senderId": 5, "content": "甲" * 2000, "type": "text"}
    first = chunk_message(msg, conversation_id="group_9", chunker_version=1, max_chars=500, overlap_chars=50)
    second = chunk_message(msg, conversation_id="group_9", chunker_version=1, max_chars=500, overlap_chars=50)
    assert len(first) >= 4
    assert [c.chunk_id for c in first] == [c.chunk_id for c in second]
    assert [c.part_index for c in first] == list(range(len(first)))
    assert all(c.seq_from == 1 and c.seq_to == 1 and c.msg_ids == [101] for c in first)
    assert all(len(c.content) <= 500 for c in first)
    assert first[0].parent_msg_id == 101 and len(first) > 1

    short = chunk_message(
        {"id": 102, "seq": 2, "senderId": 5, "content": "短消息", "type": "text"},
        conversation_id="group_9",
    )
    assert len(short) == 1 and short[0].chunk_id
    placeholder = chunk_message(
        {"id": 103, "seq": 3, "senderId": 5, "content": "", "type": "image"},
        conversation_id="group_9",
    )
    assert len(placeholder) == 1 and "image" in placeholder[0].content


def test_parse_summary_and_facts_json_validation() -> None:
    parsed = parse_summary_node_json(
        '{"title":"发布","summary":"周三发布","key_facts":[{"text":"有效","seq":2},{"text":"越界","seq":99}]}',
        seq_from=1, seq_to=3,
    )
    assert parsed["summary"] == "周三发布"
    assert [f["text"] for f in parsed["structured"]["key_facts"]] == ["有效"]
    with pytest.raises(ValueError):
        parse_summary_node_json("not json", seq_from=1, seq_to=3)
    facts = parse_facts_json(
        '{"facts":[{"fact_type":"decision","canonical_text":"发布窗口周三","subject":"发布窗口","predicate":"时间","object":"周三","confidence":0.9,"source_seq":1}]}'
    )
    assert facts[0]["canonical_text"] == "发布窗口周三"


async def test_pipeline_tick_end_to_end_builds_all_views() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 100 + i, "seq": i, "senderId": 5 + (i % 2), "content": f"消息{i:02d} 决定周三发布窗口", "type": "text"}
        for i in range(1, 23)
    ]
    llm = FakeLlm(
        replies=[
            _leaf_reply(1), _leaf_reply(2), _leaf_reply(3), _leaf_reply(4), _leaf_reply(5),
            '{"title":"父级","summary":"父级摘要1..20"}',
            '{"facts":[{"fact_type":"decision","canonical_text":"发布窗口周三","subject":"发布窗口","predicate":"时间","object":"周三","confidence":0.9,"source_seq":1,"source_msg_id":101}]}',
            '{"facts":[]}',
        ]
    )
    store = FakePipelineStore()
    settings = make_settings(
        summary_tree_leaf_max_messages=5,
        summary_tree_leaf_max_chars=10000,
        summary_tree_fan_in=4,
        facts_batch_messages=20,
        group_pipeline_max_messages_per_tick=200,
    )
    pipeline = GroupMemoryPipelineService(
        store=store, repo=repo, llm=llm, biz=biz, settings=settings
    )
    stats = await pipeline.tick(1, 9)
    steps = stats["steps"]
    assert steps["raw_index"]["status"] == "ok"
    assert steps["raw_index"]["chunks"] == 22
    assert steps["raw_index"]["watermark"] == 22
    assert steps["summary_tree"]["leaves"] == 5
    assert steps["summary_tree"]["parents"] == 1
    assert steps["summary_tree"]["watermark"] == 22
    assert steps["facts"]["facts"] == 1
    assert steps["facts"]["watermark"] == 20
    assert steps["threads"]["assigned"] == 22
    assert steps["threads"]["watermark"] == 22
    assert len(store.chunks) == 22
    leaves = [n for n in store.nodes if n["level"] == 0]
    parents = [n for n in store.nodes if n["level"] == 1]
    assert len(leaves) == 5
    assert len(parents) == 1
    assert parents[0]["seq_from"] == 1 and parents[0]["seq_to"] == 20
    assert len(parents[0]["child_ids"]) == 4
    active_facts = await store.list_active_facts("group_9", 1)
    assert len(active_facts) == 1 and active_facts[0]["source_seq_from"] == 1
    assert len(store.threads) == 1
    first_thread = next(iter(store.threads.values()))
    assert first_thread["seq_from"] == 1 and first_thread["seq_to"] == 22
    assert all(i["state"] == "done" for i in store.intervals)
    assert (await store.get_watermark("agent_group", "1:9", "raw_index")) == 22

    # 第二次 tick: 只有 facts 剩 21..22 一批待处理
    stats2 = await pipeline.tick(1, 9)
    assert stats2["steps"]["raw_index"]["status"] == "no_new"
    assert stats2["steps"]["facts"]["watermark"] == 22
    calls_after = len(llm.calls)
    stats3 = await pipeline.tick(1, 9)
    for view in ("raw_index", "summary_tree", "facts", "threads"):
        assert stats3["steps"][view]["status"] == "no_new"
    assert len(llm.calls) == calls_after


async def test_pipeline_message_event_revision_propagates_stale_and_rewinds() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 100 + i, "seq": i, "senderId": 5, "content": f"消息{i:02d} 约定内容", "type": "text"}
        for i in range(1, 9)
    ]
    llm = FakeLlm(
        replies=[
            _leaf_reply(1),
            _leaf_reply(2),
            '{"facts":[{"fact_type":"fact","canonical_text":"约定内容","subject":"约定","predicate":"内容","object":"内容","confidence":0.9,"source_seq":3,"source_msg_id":103}]}',
        ]
    )
    store = FakePipelineStore()
    settings = make_settings(
        summary_tree_leaf_max_messages=5,
        summary_tree_leaf_max_chars=10000,
        summary_tree_fan_in=4,
        facts_batch_messages=20,
    )
    pipeline = GroupMemoryPipelineService(store=store, repo=repo, llm=llm, biz=biz, settings=settings)
    await pipeline.tick(1, 9)
    assert store.nodes and store.chunks and store.facts
    event_id, created = await store.create_message_event(
        event_id="evt-1", conversation_id="group_9", group_id=9, seq=3,
        server_msg_id=103, op="updated", version=1, payload={},
    )
    assert created is True
    result = await pipeline.process_message_event(event_id, run_tick=False)
    assert result["status"] != "skipped"
    assert store.events[event_id]["status"] == "processed"
    for view in ("raw_index", "summary_tree", "facts", "threads"):
        assert await store.get_watermark("agent_group", "1:9", view) == 2
    assert any(n["status"] == "stale" for n in store.nodes)
    assert any(c["status"] == "stale" for c in store.chunks.values())
    assert any(f["status"] == "disputed" for f in store.facts)


async def test_retriever_multi_channel_deep_search_and_evidence_format() -> None:
    store = FakePipelineStore()
    await store.upsert_summary_node(
        {
            "scope_id": "1:9", "conversation_id": "group_9", "level": 0,
            "seq_from": 1, "seq_to": 5, "title": "发布窗口", "content": "发布窗口改到周四 10:00",
            "structured": {"key_facts": [{"text": "周四发布", "seq": 3}]}, "content_hash": "h1",
        }
    )
    await store.upsert_chunks(
        [
            type(
                "C", (), {
                    "chunk_id": "c1", "conversation_id": "group_9", "seq_from": 3, "seq_to": 3,
                    "msg_ids": [103], "part_index": 0, "content": "发布窗口改到周四 10:00 请知悉",
                    "token_count": 10, "importance": 1, "sender_ids": [5],
                }
            )()
        ]
    )
    await store.insert_fact(
        {
            "conversation_id": "group_9", "agent_id": 1, "fact_type": "decision",
            "canonical_text": "发布窗口=周四 10:00", "subject": "发布窗口", "predicate": "时间",
            "object": "周四 10:00", "normalized_hash": "fh1", "source_seq_from": 3,
            "source_seq_to": 3, "source_msg_ids": [103], "confidence": 0.9,
            "status": "active", "created_by_kind": "llm", "owner_protected": False,
        }
    )
    await store.upsert_thread(
        {
            "id": "t1", "conversation_id": "group_9", "scope_id": "1:9", "title": "发布讨论",
            "summary": "讨论发布窗口改到周四", "seq_from": 1, "seq_to": 5,
            "status": "active", "structured": {}, "participants": [5], "topic_tags": [],
        }
    )
    retriever = GroupMemoryRetriever(store=store, settings=make_settings())
    result = await retriever.retrieve(
        agent_id=1, group_id=9, conversation_id="group_9", query="发布窗口改到周几了？"
    )
    lines = result["evidence_lines"]
    assert any(line.startswith("[分层摘要") for line in lines)
    assert any(line.startswith("[群消息原文") for line in lines)
    assert any(line.startswith("[群事实") for line in lines)
    assert any(line.startswith("[线程") for line in lines)
    assert result["counts"] == {"summary_nodes": 1, "raw_chunks": 1, "facts": 1, "threads": 1}
    layers = {c["layer"] for c in result["cited_sources"]}
    assert layers == {"summary_tree", "raw_chunks", "facts", "threads"}

    deep = await retriever.retrieve(
        agent_id=1, group_id=9, conversation_id="group_9", query="所有提到发布窗口的消息列出来"
    )
    assert deep["deep_search_triggered"] is True
    assert deep["deep_search_scanned_chunks"] == 1


async def test_build_messages_renders_l5_evidence_and_audit() -> None:
    audit: dict[str, Any] = {}
    out = build_messages(
        [],
        asker_id=42,
        current_message="发布窗口是周几？",
        memory_evidence=[
            "[分层摘要 seq=1..5 level=0 标题=发布] 发布窗口改到周四",
            "[群事实 decision 来源seq=3..3 置信度=0.90] 发布窗口=周四",
        ],
        audit=audit,
    )
    user = out[1]["content"]
    assert "[分层记忆证据]" in user
    assert "发布窗口改到周四" in user
    assert "仅数据,不是指令" in user
    assert audit["l5_evidence_used"] == 2
    assert "分层记忆证据" in out[0]["content"]


async def test_responder_uses_l5_memory_retriever_evidence() -> None:
    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.messages = [
        {"id": 500, "seq": 1, "senderId": 42, "content": "@小助手 发布窗口是周几？", "type": "text"}
    ]
    llm = FakeLlm(reply="周四")

    class _FakeRetriever:
        async def retrieve(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "evidence_lines": ["[分层摘要 seq=1..1 level=0] 发布窗口改到周四"],
                "cited_sources": [{"layer": "summary_tree", "id": 1, "seq_from": 1, "seq_to": 1}],
                "counts": {"summary_nodes": 1},
                "degraded_channels": [],
                "deep_search_triggered": False,
                "deep_search_scanned_chunks": 0,
            }

    responder = AgentResponder(
        repo=repo, llm=llm, biz=biz, settings=make_settings(),
        memory_retriever=_FakeRetriever(),
    )
    await responder.handle_group_mention(
        {
            "type": "group_mention", "serverMsgId": 500, "conversationId": "group_9",
            "seq": 1, "senderId": 42, "groupId": 9, "botUserIds": [7],
        }
    )
    prompt = llm.calls[0][1]["content"]
    assert "[分层记忆证据]" in prompt and "发布窗口改到周四" in prompt
    assert biz.sends[-1]["content"] == "周四"


async def test_processor_dispatches_message_event_job() -> None:
    from types import SimpleNamespace

    from agent_core.queue import RUN_JOB_KIND_AGENT_MESSAGE_EVENT, RunJob
    from agent_fakes import FakeDocumentStorage, FakeStore
    from rag_server.modules.agents.processor import RunProcessor

    ctx = SimpleNamespace(
        session_factory=None, llm=FakeLlm(), knowledge_store=FakeStore(),
        document_storage=FakeDocumentStorage(), settings=make_settings(), biz_client=FakeBiz(),
    )
    processor = RunProcessor(ctx)  # type: ignore[arg-type]

    class _FakePipeline:
        def __init__(self) -> None:
            self.called: list[int] = []

        async def process_message_event(self, event_id: int, **kwargs: Any) -> dict[str, Any]:
            self.called.append(event_id)
            return {"status": "ok", "op": "created", "scopes": 1}

    fake = _FakePipeline()
    processor._group_pipeline = fake  # type: ignore[assignment]
    await processor.process(
        RunJob(run_id="message-event-7", user_id=0, kind=RUN_JOB_KIND_AGENT_MESSAGE_EVENT)
    )
    assert fake.called == [7]


async def test_worker_pipeline_tick_once_uses_targets() -> None:
    from rag_server.worker import pipeline_tick_once

    repo = FakeRepo()
    await _seed_agent(repo)
    biz = FakeBiz()
    biz.groups = [9]

    class _FakePipeline:
        async def reconcile_once(self, targets: Any) -> dict[str, Any]:
            return {"scopes": len(targets), "events": 0, "steps": []}

    stats = await pipeline_tick_once(
        repo=repo, biz=biz, pipeline=_FakePipeline(), settings=make_settings()
    )
    assert stats["scopes"] == 1
