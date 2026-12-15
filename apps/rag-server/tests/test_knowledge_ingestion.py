"""知识库摄取与授权检索单测(owner+kb_id 过滤、Agent 授权、COS 读取失败)."""

from __future__ import annotations

from typing import Any

import pytest
from agent_fakes import (
    FakeDocumentStorage,
    FakeKnowledgeRepo,
    FakeLlm,
    FakeRepo,
    FakeStore,
    make_settings,
)
from rag_server.modules.knowledge.document_storage import DocumentStorageError
from rag_server.modules.knowledge.ingestion import (
    SOURCE_DOC,
    SOURCE_TEXT,
    KnowledgeIngestion,
)
from rag_server.modules.knowledge.retriever import KnowledgeRetriever
from rag_server.modules.knowledge.store import KnowledgeHit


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


async def seed_kb(repo: FakeKnowledgeRepo, *, owner_user_id: int = 1, name: str = "KB") -> Any:
    return await repo.create_base(owner_user_id=owner_user_id, name=name, description="")


async def make_doc(
    repo: FakeKnowledgeRepo,
    storage: FakeDocumentStorage,
    kb_id: int,
    *,
    text: str,
    filename: str = "doc.txt",
) -> Any:
    key = f"agent-documents/knowledge-bases/{kb_id}/{filename}"
    storage.objects[key] = text.encode()
    return await repo.create_document(
        kb_id=kb_id,
        filename=filename,
        mime_type="text/plain",
        size_bytes=len(text.encode()),
        object_key=key,
        status="queued",
    )


def make_ingestion(
    repo: FakeKnowledgeRepo,
    llm: FakeLlm,
    store: FakeStore,
    storage: FakeDocumentStorage,
    **settings_overrides: Any,
) -> KnowledgeIngestion:
    return KnowledgeIngestion(
        repo=repo,
        llm=llm,
        store=store,
        storage=storage,
        settings=make_settings(**settings_overrides),
    )


async def test_ingest_document_success_writes_kb_chunks_and_owner_vectors() -> None:
    agent_repo = FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    storage = FakeDocumentStorage()
    llm = FakeLlm()
    kb = await seed_kb(repo, owner_user_id=7, name="研发")
    text = "\n\n".join(["第一段内容" * 10, "第二段内容" * 10, "第三段内容" * 10])
    doc = await make_doc(repo, storage, int(kb.id), text=text)
    ingestion = make_ingestion(
        repo, llm, store, storage, chunk_size=20, chunk_overlap=5, embed_batch=2
    )
    await ingestion.ingest_document(int(doc.id))

    updated = repo.documents[int(doc.id)]
    assert updated.status == "ready"
    assert updated.error_msg is None
    chunks = await repo.list_chunks_by_source(
        kb_id=int(kb.id), source_type=SOURCE_DOC, source_id=int(doc.id)
    )
    assert updated.chunk_count == len(chunks) > 1
    assert [c.kb_id for c in chunks] == [int(kb.id)] * len(chunks)
    points = [p for call in store.upsert_calls for p in call]
    assert {p.chunk_id for p in points} == {int(c.id) for c in chunks}
    assert all(p.owner_user_id == 7 and p.kb_id == int(kb.id) for p in points)
    assert repo.events[-1].action == "document_ready"
    assert repo.events[-1].kb_id == int(kb.id)


async def test_ingest_item_success_and_retry_idempotent() -> None:
    agent_repo = FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    storage = FakeDocumentStorage()
    llm = FakeLlm()
    kb = await seed_kb(repo, owner_user_id=1)
    item = await repo.create_item(
        kb_id=int(kb.id), title="制度", content="旧内容", status="pending"
    )
    ingestion = make_ingestion(repo, llm, store, storage, chunk_size=20, chunk_overlap=5)
    await ingestion.ingest_item(int(item.id))
    old_chunks = await repo.list_chunks_by_source(
        kb_id=int(kb.id), source_type=SOURCE_TEXT, source_id=int(item.id)
    )
    assert repo.items[int(item.id)].status == "ready"
    old_vectors = [c.vector_id for c in old_chunks]

    await repo.update_item_fields(int(item.id), {"content": "新内容" * 20})
    await ingestion.ingest_item(int(item.id))
    assert old_vectors[0] in store.delete_ids_calls[-1]
    new_chunks = await repo.list_chunks_by_source(
        kb_id=int(kb.id), source_type=SOURCE_TEXT, source_id=int(item.id)
    )
    assert len(new_chunks) > 0
    assert {c.id for c in new_chunks}.isdisjoint({c.id for c in old_chunks})

    # 向量删除失败时保留旧 PG 分片, 条目置 failed, 可重试
    store.fail_delete_ids = True
    await repo.update_item_fields(int(item.id), {"content": "又一份内容" * 20})
    with pytest.raises(RuntimeError):
        await ingestion.ingest_item(int(item.id))
    kept = await repo.list_chunks_by_source(
        kb_id=int(kb.id), source_type=SOURCE_TEXT, source_id=int(item.id)
    )
    assert {c.id for c in kept} == {c.id for c in new_chunks}
    assert repo.items[int(item.id)].status == "failed"

    store.fail_delete_ids = False
    await ingestion.ingest_item(int(item.id))
    assert repo.items[int(item.id)].status == "ready"


async def test_ingest_document_empty_and_missing_object_fail() -> None:
    agent_repo = FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    storage = FakeDocumentStorage()
    kb = await seed_kb(repo, owner_user_id=1)
    ingestion = make_ingestion(repo, FakeLlm(), store, storage)

    empty_doc = await make_doc(repo, storage, int(kb.id), text="   \n  ")
    with pytest.raises(ValueError):
        await ingestion.ingest_document(int(empty_doc.id))
    assert repo.documents[int(empty_doc.id)].status == "failed"
    assert "未能从文档中提取到文本" in (repo.documents[int(empty_doc.id)].error_msg or "")
    assert repo.events[-1].action == "document_failed"

    missing = await repo.create_document(
        kb_id=int(kb.id),
        filename="missing.txt",
        mime_type="text/plain",
        size_bytes=1,
        object_key="agent-documents/knowledge-bases/missing/key.txt",
        status="queued",
    )
    with pytest.raises(DocumentStorageError):
        await ingestion.ingest_document(int(missing.id))
    assert repo.documents[int(missing.id)].status == "failed"
    assert "对象存储读取失败" in (repo.documents[int(missing.id)].error_msg or "")


async def test_retriever_filters_owner_kb_grants_and_cross_owner_hits() -> None:
    agent_repo = FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(agent_repo, owner_user_id=1)
    other_agent = await seed_agent(agent_repo, owner_user_id=2)
    kb_a = await seed_kb(repo, owner_user_id=1, name="A库")
    kb_b = await seed_kb(repo, owner_user_id=1, name="B库")
    kb_other = await seed_kb(repo, owner_user_id=2, name="他库")
    item_a = await repo.create_item(
        kb_id=int(kb_a.id), title="A知识", content="A内容", status="ready"
    )
    item_b = await repo.create_item(
        kb_id=int(kb_b.id), title="B知识", content="B内容", status="ready"
    )
    item_other = await repo.create_item(
        kb_id=int(kb_other.id), title="他知识", content="他内容", status="ready"
    )
    chunk_a = await repo.create_chunk(
        kb_id=int(kb_a.id), source_type=SOURCE_TEXT, source_id=int(item_a.id),
        chunk_index=0, content="A内容", token_count=1, vector_id="va",
    )
    chunk_b = await repo.create_chunk(
        kb_id=int(kb_b.id), source_type=SOURCE_TEXT, source_id=int(item_b.id),
        chunk_index=0, content="B内容", token_count=1, vector_id="vb",
    )
    chunk_other = await repo.create_chunk(
        kb_id=int(kb_other.id), source_type=SOURCE_TEXT, source_id=int(item_other.id),
        chunk_index=0, content="他内容", token_count=1, vector_id="vo",
    )
    # 模拟向量库意外返回其他 owner/其他 kb 命中:检索层必须过滤
    store.search_results = [
        KnowledgeHit(owner_user_id=2, kb_id=int(kb_other.id), chunk_id=int(chunk_other.id), chunk_index=0, score=0.99),
        KnowledgeHit(owner_user_id=1, kb_id=int(kb_b.id), chunk_id=int(chunk_b.id), chunk_index=0, score=0.95),
        KnowledgeHit(owner_user_id=1, kb_id=int(kb_a.id), chunk_id=int(chunk_a.id), chunk_index=0, score=0.80),
    ]
    retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store)

    # 未授权 Agent:直接空,不访问 store/llm
    assert await retriever.retrieve_for_agent(int(agent.id), 1, "问题", 4) == []
    assert store.search_calls == []
    assert llm.embed_calls == []

    await repo.replace_agent_grants(owner_user_id=1, agent_id=int(agent.id), kb_ids=[int(kb_a.id)])
    results = await retriever.retrieve_for_agent(int(agent.id), 1, "问题", 4)
    assert [r.content for r in results] == ["A内容"]
    assert results[0].kb_name == "A库"
    assert results[0].title == "A知识"
    assert store.search_calls[-1]["owner_user_id"] == 1
    assert store.search_calls[-1]["kb_ids"] == [int(kb_a.id)]

    # 即使直接调用 retrieve 传入未拥有/未授权 kb_id, 也会被 owner 过滤掉(不访问 store/llm)
    search_count = len(store.search_calls)
    embed_count = len(llm.embed_calls)
    direct = await retriever.retrieve(1, [int(kb_other.id)], "问题", 4)
    assert direct == []
    assert len(store.search_calls) == search_count
    assert len(llm.embed_calls) == embed_count

    # 其他 owner 的 Agent 无法读取 A 库
    await repo.replace_agent_grants(
        owner_user_id=2, agent_id=int(other_agent.id), kb_ids=[int(kb_other.id)]
    )
    other_hits = await retriever.retrieve_for_agent(int(other_agent.id), 2, "问题", 4)
    assert [r.content for r in other_hits] == ["他内容"]
    # B 库仍未被授权(只有 A 库里 chunk_a 命中, 被过滤后为空)
    results_after = await retriever.retrieve_for_agent(int(agent.id), 1, "问题", 4)
    assert [r.content for r in results_after] == ["A内容"]


async def test_retriever_empty_query_and_no_grants() -> None:
    agent_repo = FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(agent_repo, owner_user_id=1)
    kb = await seed_kb(repo, owner_user_id=1)
    retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store)
    assert await retriever.retrieve(1, [int(kb.id)], "   ", 4) == []
    await repo.replace_agent_grants(owner_user_id=1, agent_id=int(agent.id), kb_ids=[int(kb.id)])
    assert await retriever.retrieve_for_agent(int(agent.id), 1, "问题", 0) == []
    assert store.search_calls == []
    assert llm.embed_calls == []
