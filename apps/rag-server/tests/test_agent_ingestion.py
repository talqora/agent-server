"""知识摄取(文档)与 Agent 知识检索/向量隔离测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_fakes import FakeLlm, FakeRepo, FakeStore, make_settings
from rag_server.modules.agents.ingestion import SOURCE_DOC, SOURCE_TEXT, AgentKnowledgeIngestion
from rag_server.modules.agents.knowledge_store import AgentKnowledgeStore, KnowledgeHit
from rag_server.modules.agents.retriever import AgentKnowledgeRetriever


async def seed_agent(repo: FakeRepo, *, owner_user_id: int = 1) -> Any:
    agent = await repo.create_agent(
        owner_user_id=owner_user_id,
        name="小助手",
        avatar=None,
        description=None,
        instructions="",
        status="active",
    )
    agent.biz_bot_user_id = 5001
    return agent


async def make_doc(repo: FakeRepo, tmp_path: Path, agent_id: int, *, text: str) -> Any:
    path = tmp_path / "doc.txt"
    path.write_text(text, encoding="utf-8")
    return await repo.create_document(
        agent_id=agent_id,
        filename="doc.txt",
        mime_type="text/plain",
        size_bytes=len(text.encode()),
        storage_path=str(path),
        status="queued",
    )


async def test_ingest_document_success(tmp_path: Path) -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(repo)
    settings = make_settings(tmp_path, chunk_size=20, chunk_overlap=5, embed_batch=2)
    text = "\n\n".join(["第一段内容" * 10, "第二段内容" * 10, "第三段内容" * 10])
    doc = await make_doc(repo, tmp_path, agent.id, text=text)
    ingestion = AgentKnowledgeIngestion(
        repo=repo,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=settings,
    )
    await ingestion.ingest_document(doc.id)

    updated = repo.documents[doc.id]
    assert updated.status == "ready"
    assert updated.error_msg is None
    chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type=SOURCE_DOC, source_id=doc.id
    )
    assert updated.chunk_count == len(chunks) > 1
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    points = [p for call in store.upsert_calls for p in call]
    assert {p.chunk_id for p in points} == {c.id for c in chunks}
    assert all(p.agent_id == agent.id for p in points)
    assert len(llm.embed_calls) >= 2


async def test_ingest_document_empty_and_missing_fail(tmp_path: Path) -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo)
    settings = make_settings(tmp_path)
    ingestion = AgentKnowledgeIngestion(
        repo=repo,  # type: ignore[arg-type]
        llm=FakeLlm(),  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=settings,
    )
    empty_doc = await make_doc(repo, tmp_path, agent.id, text="   \n  ")
    try:
        await ingestion.ingest_document(empty_doc.id)
        raise AssertionError("空文档应失败")
    except ValueError:
        pass
    assert repo.documents[empty_doc.id].status == "failed"
    assert "未能从文档中提取到文本" in (repo.documents[empty_doc.id].error_msg or "")

    missing_path = tmp_path / "missing.txt"
    missing = await repo.create_document(
        agent_id=agent.id,
        filename="missing.txt",
        mime_type="text/plain",
        size_bytes=1,
        storage_path=str(missing_path),
        status="queued",
    )
    try:
        await ingestion.ingest_document(missing.id)
        raise AssertionError("缺失文件应失败")
    except FileNotFoundError:
        pass
    assert repo.documents[missing.id].status == "failed"


async def test_ingest_document_retry_is_idempotent(tmp_path: Path) -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(repo)
    settings = make_settings(tmp_path, chunk_size=30, chunk_overlap=5)
    doc = await make_doc(repo, tmp_path, agent.id, text="重试文档内容")
    old_chunk = await repo.create_chunk(
        agent_id=agent.id,
        source_type=SOURCE_DOC,
        source_id=doc.id,
        chunk_index=0,
        content="旧分片",
        token_count=1,
        vector_id="old-vec",
    )
    old_vector = next(c for c in repo.chunks.values() if c.id == old_chunk).vector_id
    ingestion = AgentKnowledgeIngestion(
        repo=repo,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=settings,
    )
    await ingestion.ingest_document(doc.id)
    assert store.delete_ids_calls == [[old_vector]]
    chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type=SOURCE_DOC, source_id=doc.id
    )
    assert old_chunk not in {c.id for c in chunks}
    assert len(chunks) == repo.documents[doc.id].chunk_count


async def test_ingest_item_vector_delete_failure_keeps_old_chunks_and_retry(
    tmp_path: Path,
) -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(repo)
    settings = make_settings(tmp_path, chunk_size=30, chunk_overlap=5)
    ingestion = AgentKnowledgeIngestion(
        repo=repo,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        settings=settings,
    )
    item = await repo.create_item(agent_id=agent.id, title="t", content="旧内容", status="pending")
    await ingestion.ingest_item(item.id)
    old_chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type=SOURCE_TEXT, source_id=item.id
    )
    assert len(old_chunks) == 1
    old_ids = [c.id for c in old_chunks]
    old_vectors = [c.vector_id for c in old_chunks]

    await repo.update_item_fields(item.id, {"content": "新内容" * 10})
    store.fail_delete_ids = True
    try:
        await ingestion.ingest_item(item.id)
        raise AssertionError("delete_by_ids 失败应中止")
    except RuntimeError as exc:
        assert "删除向量失败" in str(exc)
    # 旧 PG 分片保留(未被删),未写新分片
    kept_chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type=SOURCE_TEXT, source_id=item.id
    )
    assert [c.id for c in kept_chunks] == old_ids
    assert [c.content for c in kept_chunks] == ["旧内容"]
    assert repo.items[item.id].status == "failed"

    store.fail_delete_ids = False
    await ingestion.ingest_item(item.id)
    new_chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type=SOURCE_TEXT, source_id=item.id
    )
    assert repo.items[item.id].status == "ready"
    assert old_ids != [c.id for c in new_chunks]
    assert old_vectors == store.delete_ids_calls[-1]


# ── 检索隔离 ──


async def test_retriever_filters_by_agent_and_enriches_title() -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent_a = await seed_agent(repo, owner_user_id=1)
    agent_b = await seed_agent(repo, owner_user_id=2)
    item_a = await repo.create_item(
        agent_id=agent_a.id, title="A 的知识", content="A 内容", status="ready"
    )
    item_b = await repo.create_item(
        agent_id=agent_b.id, title="B 的知识", content="B 内容", status="ready"
    )
    chunk_a = await repo.create_chunk(
        agent_id=agent_a.id,
        source_type=SOURCE_TEXT,
        source_id=item_a.id,
        chunk_index=0,
        content="A 内容",
        token_count=1,
        vector_id="va",
    )
    chunk_b = await repo.create_chunk(
        agent_id=agent_b.id,
        source_type=SOURCE_TEXT,
        source_id=item_b.id,
        chunk_index=0,
        content="B 内容",
        token_count=1,
        vector_id="vb",
    )
    # 模拟向量库意外返回跨 Agent 命中:检索层仍必须按 agent_id 过滤掉
    store.search_results = [
        KnowledgeHit(chunk_id=chunk_b, chunk_index=0, agent_id=agent_b.id, score=0.99),
        KnowledgeHit(chunk_id=chunk_a, chunk_index=0, agent_id=agent_a.id, score=0.80),
        KnowledgeHit(chunk_id=99999, chunk_index=0, agent_id=agent_a.id, score=0.70),
    ]
    retriever = AgentKnowledgeRetriever(
        repo=repo,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
    )
    results = await retriever.retrieve(agent_a.id, "问题", 4)
    assert store.search_calls == [{"agent_id": agent_a.id, "vector": [0.1, 0.2, 0.3], "top_k": 4}]
    assert [r.chunk_id for r in results] == [chunk_a]
    assert results[0].content == "A 内容"
    assert results[0].title == "A 的知识"
    assert "B 内容" not in [r.content for r in results]

    assert await retriever.retrieve(agent_a.id, "   ", 4) == []
    assert len(store.search_calls) == 1


async def test_retriever_uses_document_filename_as_title() -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo)
    doc = await repo.create_document(
        agent_id=agent.id,
        filename="手册.md",
        mime_type="text/markdown",
        size_bytes=1,
        storage_path="/tmp/x.md",
        status="ready",
    )
    chunk_id = await repo.create_chunk(
        agent_id=agent.id,
        source_type=SOURCE_DOC,
        source_id=doc.id,
        chunk_index=0,
        content="手册正文",
        token_count=1,
        vector_id="vd",
    )
    store.search_results = [
        KnowledgeHit(chunk_id=chunk_id, chunk_index=0, agent_id=agent.id, score=0.5)
    ]
    retriever = AgentKnowledgeRetriever(
        repo=repo,  # type: ignore[arg-type]
        llm=FakeLlm(),  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
    )
    results = await retriever.retrieve(agent.id, "问题", 2)
    assert results[0].title == "手册.md"
    assert results[0].source_type == SOURCE_DOC


# ── AgentKnowledgeStore 过滤写死 ──


class FakeMilvusClient:
    def __init__(self, *, dim: int = 3) -> None:
        self.has = True
        self.dim = dim
        self.created: list[dict[str, Any]] = []
        self.loaded: list[str] = []
        self.upserted: list[tuple[str, list[dict[str, Any]]]] = []
        self.deleted: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.listed = 0
        self.described = 0

    def has_collection(self, name: str) -> bool:
        return self.has

    def describe_collection(self, name: str) -> dict[str, Any]:
        self.described += 1
        return {
            "collection_name": name,
            "fields": [
                {"name": "id", "type": 21, "params": {"max_length": 64}},
                {"name": "vector", "type": 101, "params": {"dim": self.dim}},
            ],
        }

    def create_collection(self, **kwargs: Any) -> None:
        self.created.append(kwargs)
        self.has = True

    def load_collection(self, name: str) -> None:
        self.loaded.append(name)

    def upsert(self, collection: str, data: list[dict[str, Any]]) -> None:
        self.upserted.append((collection, data))

    def delete(self, collection: str, *, ids: Any = None, filter: str | None = None) -> None:
        self.deleted.append({"collection": collection, "ids": ids, "filter": filter})

    def search(self, **kwargs: Any) -> list[Any]:
        self.search_calls.append(kwargs)
        return [
            [
                {
                    "entity": {"agent_id": 3, "chunk_id": 11, "chunk_index": 2},
                    "distance": 0.88,
                }
            ]
        ]

    def list_collections(self) -> list[str]:
        self.listed += 1
        return ["agent_knowledge_chunks"]


def make_store(
    monkeypatch: Any, *, vector_size: int = 3, dim: int = 3
) -> tuple[AgentKnowledgeStore, FakeMilvusClient]:
    fake = FakeMilvusClient(dim=dim)
    monkeypatch.setattr(
        "rag_server.modules.agents.knowledge_store.MilvusClient",
        lambda uri, token=None: fake,
    )
    store = AgentKnowledgeStore(
        address="localhost:19530",
        token="",
        collection="agent_knowledge_chunks",
        vector_size=vector_size,
    )
    return store, fake


async def test_store_ensure_collection_creates_and_loads(monkeypatch: Any) -> None:
    store, fake = make_store(monkeypatch)
    fake.has = False
    await store.ensure_collection()
    assert len(fake.created) == 1
    created = fake.created[0]
    assert created["collection_name"] == "agent_knowledge_chunks"
    field_names = [f.name for f in created["schema"].fields]
    assert field_names == ["id", "vector", "agent_id", "chunk_id", "chunk_index"]
    assert created["consistency_level"] == "Strong"
    assert fake.loaded == ["agent_knowledge_chunks"]

    await store.ensure_collection()  # 幂等:已存在不重建,校验维度后 load
    assert len(fake.created) == 1
    assert fake.loaded == ["agent_knowledge_chunks", "agent_knowledge_chunks"]
    assert fake.described == 1


async def test_store_ensure_collection_rejects_dimension_mismatch(monkeypatch: Any) -> None:
    store, fake = make_store(monkeypatch, vector_size=768, dim=1024)
    try:
        await store.ensure_collection()
        raise AssertionError("维度不一致应启动报错")
    except RuntimeError as exc:
        assert "向量维度不一致" in str(exc)
        assert "1024" in str(exc) and "768" in str(exc)
    assert fake.loaded == []


async def test_store_search_by_agent_hardcodes_agent_filter(monkeypatch: Any) -> None:
    store, fake = make_store(monkeypatch)
    hits = await store.search_by_agent(3, [0.1, 0.2, 0.3], 5)
    call = fake.search_calls[0]
    assert call["collection_name"] == "agent_knowledge_chunks"
    assert call["filter"] == "agent_id == 3"
    assert call["limit"] == 5
    assert call["output_fields"] == ["agent_id", "chunk_id", "chunk_index"]
    assert len(hits) == 1
    assert hits[0].chunk_id == 11 and hits[0].agent_id == 3 and hits[0].score == 0.88


async def test_store_search_rejects_invalid_agent_id(monkeypatch: Any) -> None:
    store, fake = make_store(monkeypatch)
    try:
        await store.search_by_agent(0, [0.1], 5)
        raise AssertionError("非法 agent_id 应拒绝")
    except ValueError:
        pass
    assert fake.search_calls == []


async def test_store_upsert_and_deletes(monkeypatch: Any) -> None:
    from rag_server.modules.agents.knowledge_store import KnowledgePoint

    store, fake = make_store(monkeypatch)
    await store.upsert_chunks(
        [KnowledgePoint(id="p-1", vector=[0.1, 0.2, 0.3], agent_id=3, chunk_id=11, chunk_index=0)]
    )
    assert fake.upserted == [
        (
            "agent_knowledge_chunks",
            [
                {
                    "id": "p-1",
                    "vector": [0.1, 0.2, 0.3],
                    "agent_id": 3,
                    "chunk_id": 11,
                    "chunk_index": 0,
                }
            ],
        )
    ]
    await store.delete_by_ids(["p-1"])
    await store.delete_by_agent(3)
    assert fake.deleted == [
        {"collection": "agent_knowledge_chunks", "ids": ["p-1"], "filter": None},
        {"collection": "agent_knowledge_chunks", "ids": None, "filter": "agent_id == 3"},
    ]
    await store.ping()
    assert fake.listed == 1
