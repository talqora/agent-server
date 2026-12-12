"""记忆体系(S4)单测:提取置信度过滤、管理 CRUD、检索注入文本。

LLM/Milvus 用 Fake;DB 用带真 ORM 对象的简化 Fake 会话(内存 dict 存 Memory 行)。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from rag_server.db.models import Memory, UserProfile
from rag_server.modules.memory.service import MemoryService


class FakeStore:
    def __init__(self) -> None:
        self.upserted: list[dict[str, Any]] = []
        self.deleted: list[int] = []
        self.cleared: list[int] = []
        self.hits: list[Any] = []

    async def upsert_memory(self, *, embed, user_id, memory_id, kind, content):
        self.upserted.append(
            {"user_id": user_id, "memory_id": memory_id, "kind": kind, "content": content}
        )

    async def delete_memory(self, memory_id: int) -> None:
        self.deleted.append(memory_id)

    async def clear_user(self, user_id: int) -> None:
        self.cleared.append(user_id)

    async def search(self, *, embed, user_id, query, top_k):
        return self.hits


class FakeLlm:
    def __init__(self, extract_raw: str = '{"facts":[],"episodic":[],"corrections":[]}') -> None:
        self.extract_raw = extract_raw
        self.chat_calls: list[Any] = []

    async def chat(self, messages, temperature=None):
        self.chat_calls.append(messages)
        return self.extract_raw

    async def embed(self, texts):
        return [[0.1] * 8 for _ in texts]


class FakeSessionFactory:
    def __init__(self) -> None:
        self.memories: dict[int, Memory] = {}
        self.profiles: dict[int, UserProfile] = {}
        self._next_id = 1000

    def __call__(self) -> FakeSession:
        return FakeSession(self)

    def next_id(self) -> int:
        self._next_id += 1
        return self._next_id


class FakeSession:
    def __init__(self, factory: FakeSessionFactory) -> None:
        self._f = factory

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    def add(self, row: Any) -> None:
        # 模拟 SQLAlchemy flush 时应用 Python default(直接实例化时属性仍是 None)
        if isinstance(row, Memory):
            row.id = self._f.next_id()
            if row.active is None:
                row.active = True
            if row.confidence is None:
                row.confidence = 0.5
            if row.source_ref is None:
                row.source_ref = {}
            self._f.memories[row.id] = row
        elif isinstance(row, UserProfile):
            if row.facts is None:
                row.facts = []
            if row.preferences is None:
                row.preferences = []
            self._f.profiles[row.user_id] = row

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def scalar(self, stmt: Any) -> Any:
        # 用编译参数定位(与 bridge 测试同思路,不依赖 SQLAlchemy 内部结构)
        text = str(stmt)
        params = stmt.compile().params
        if "memories" in text:
            mid = int(next(v for k, v in params.items() if k.startswith("id")))
            m = self._f.memories.get(mid)
            return m if m is not None and m.active else None
        if "user_profiles" in text:
            uid = int(next(v for k, v in params.items() if k.startswith("user_id")))
            return self._f.profiles.get(uid)
        return None

    async def execute(self, stmt: Any) -> Any:
        return FakeResult(list(self._f.memories.values()))

    async def scalars(self, stmt: Any) -> Any:
        return SimpleNamespace(all=lambda: list(self._f.memories.values()))


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> Any:
        return list(self._rows)


def make_service(
    extract_raw: str | None = None,
) -> tuple[MemoryService, FakeStore, FakeLlm, FakeSessionFactory]:
    sf = FakeSessionFactory()
    store = FakeStore()
    llm = FakeLlm(extract_raw or '{"facts":[],"episodic":[],"corrections":[]}')
    svc = MemoryService(
        session_factory=sf,
        llm=llm,
        settings=SimpleNamespace(),
        store=store,
    )
    return svc, store, llm, sf


@pytest.mark.asyncio
async def test_extract_filters_low_confidence_and_writes() -> None:
    raw = (
        '{"facts":[{"content":"用户是后端工程师","confidence":0.9},'
        '{"content":"用户可能喜欢猫","confidence":0.3}],'
        '"episodic":[{"content":"讨论了性能优化","confidence":0.8}],'
        '"corrections":[]}'
    )
    svc, store, _, sf = make_service(extract_raw=raw)

    count = await svc.extract_from_dialogue(7, "帮我优化查询", "先建索引...", {"conversationId": 1})

    assert count == 2  # 低置信度(0.3)被丢弃
    kinds = [m.kind for m in sf.memories.values()]
    assert sorted(kinds) == ["episodic", "facts"]
    # 向量双写
    assert len(store.upserted) == 2
    assert store.upserted[0]["user_id"] == 7


@pytest.mark.asyncio
async def test_extract_bad_json_returns_zero() -> None:
    svc, store, _, sf = make_service(extract_raw="not json")

    count = await svc.extract_from_dialogue(7, "task", "answer", {})

    assert count == 0
    assert sf.memories == {}
    assert store.upserted == []


@pytest.mark.asyncio
async def test_crud_roundtrip() -> None:
    svc, store, _, sf = make_service()

    mid = await svc.add_memory(7, "facts", "喜欢爬山", 0.9, {"conversationId": 1})
    assert mid > 0 and len(store.upserted) == 1

    rows = await svc.list_memories(7)
    assert len(rows) == 1 and rows[0].content == "喜欢爬山"

    ok = await svc.update_memory(7, mid, "喜欢徒步")
    assert ok
    assert sf.memories[mid].content == "喜欢徒步"
    assert store.upserted[-1]["content"] == "喜欢徒步"  # 向量同步更新

    ok = await svc.delete_memory(7, mid)
    assert ok
    assert sf.memories[mid].active is False
    assert store.deleted == [mid]

    # 已删的不可再改/删
    assert await svc.update_memory(7, mid, "x") is False
    assert await svc.delete_memory(7, mid) is False


@pytest.mark.asyncio
async def test_clear_memories() -> None:
    svc, store, _, sf = make_service()
    await svc.add_memory(7, "facts", "a", 0.9)
    await svc.add_memory(7, "episodic", "b", 0.9)

    count = await svc.clear_memories(7)

    assert count == 2
    assert all(not m.active for m in sf.memories.values())
    assert store.cleared == [7]


@pytest.mark.asyncio
async def test_profile_text_and_update() -> None:
    svc, _, _, _sf = make_service()

    await svc.update_profile(7, ["后端工程师"], ["简洁回答"])
    text = await svc.profile_text(7)
    assert "后端工程师" in text
    assert "偏好:简洁回答" in text

    empty = await svc.profile_text(8)
    assert empty == ""


@pytest.mark.asyncio
async def test_feedback_correction_stored_and_retrieved() -> None:
    """V-E1 纠正闭环:点踩 → 存 correction 记忆 → 相似问题检索注入该纠正。"""
    from rag_server.modules.memory.store import MemoryHit

    svc, store, _llm, sf = make_service()

    # 点踩:产生一条 correction 记忆(PG 落库 + 向量双写)
    count = await svc.record_feedback(user_id=7, task="周末去哪玩", answer="去爬山", rating="down")
    assert count == 1
    correction = next(m for m in sf.memories.values() if m.kind == "correction")
    assert "去爬山" in correction.content and "点了踩" in correction.content

    # 相似问题检索:命中该纠正并注入(纠正后再次提问体现纠正的机制落点)
    correction_hit = next(u for u in store.upserted if u["kind"] == "correction")
    store.hits = [
        MemoryHit(
            memory_id=correction_hit["memory_id"],
            kind="correction",
            content=correction.content,
            score=0.9,
        )
    ]
    text = await svc.retrieve_text(7, "周末去哪玩")
    assert "[correction]" in text
    assert "点了踩" in text


@pytest.mark.asyncio
async def test_retrieve_text_empty_hits() -> None:
    svc, store, _, _sf = make_service()
    store.hits = []

    text = await svc.retrieve_text(7, "旅行")

    assert text == ""


@pytest.mark.asyncio
async def test_retrieve_text_renders_hits() -> None:
    from rag_server.modules.memory.store import MemoryHit

    svc, store, _, _sf = make_service()
    store.hits = [
        MemoryHit(memory_id=1, kind="facts", content="用户喜欢爬山", score=0.9),
        MemoryHit(memory_id=2, kind="episodic", content="上次讨论过徒步路线", score=0.8),
    ]

    text = await svc.retrieve_text(7, "周末去哪")

    assert "[facts] 用户喜欢爬山" in text
    assert "[episodic] 上次讨论过徒步路线" in text
    assert "长期记忆" in text
