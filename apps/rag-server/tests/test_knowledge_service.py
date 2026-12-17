"""知识库域服务单测:知识库 CRUD/内容管理/COS 与向量清理/Agent 授权隔离."""

from __future__ import annotations

from typing import Any

import pytest
from agent_core.queue import RUN_JOB_KIND_KB_KNOWLEDGE_INGEST
from agent_fakes import (
    FakeDocumentStorage,
    FakeKnowledgeRepo,
    FakeLlm,
    FakeProducer,
    FakeRepo,
    FakeStore,
    make_settings,
)
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.knowledge.ingestion import KnowledgeIngestion
from rag_server.modules.knowledge.service import KnowledgeBaseService


def make_service(
    *,
    settings: Any | None = None,
    agent_repo: FakeRepo | None = None,
    llm: FakeLlm | None = None,
    store: FakeStore | None = None,
    storage: FakeDocumentStorage | None = None,
    producer: FakeProducer | None = None,
) -> tuple[KnowledgeBaseService, FakeKnowledgeRepo, FakeRepo, FakeStore, FakeDocumentStorage, FakeLlm]:
    agent_repo = agent_repo or FakeRepo()
    repo = FakeKnowledgeRepo(agent_repo)
    llm = llm or FakeLlm()
    store = store or FakeStore()
    storage = storage or FakeDocumentStorage()
    settings = settings or make_settings()
    ingestion = KnowledgeIngestion(
        repo=repo, llm=llm, store=store, storage=storage, settings=settings
    )
    service = KnowledgeBaseService(
        repo=repo,
        agent_repo=agent_repo,
        settings=settings,
        ingestion=ingestion,
        store=store,
        document_storage=storage,
        producer=producer if producer is not None else FakeProducer(),
    )
    return service, repo, agent_repo, store, storage, llm


async def seed_agent(agent_repo: FakeRepo, owner_user_id: int = 1) -> Any:
    agent = await agent_repo.create_agent(
        owner_user_id=owner_user_id,
        name="小助手",
        avatar=None,
        description=None,
        instructions="",
        status="active",
    )
    agent.biz_bot_user_id = 5001
    return agent


async def test_kb_crud_list_counts_limit_and_owner_404() -> None:
    service, _repo, *_ = make_service(settings=make_settings(max_knowledge_bases_per_user=2))
    created = await service.create_base(1, name="研发规范", description="团队文档")
    assert created["name"] == "研发规范"
    assert created["itemCount"] == 0 and created["docCount"] == 0

    with pytest.raises(NotFoundError):
        await service.get_base(2, created["id"])
    with pytest.raises(NotFoundError):
        await service.update_base(2, created["id"], name="越权")
    with pytest.raises(NotFoundError):
        await service.delete_base(2, created["id"])

    updated = await service.update_base(1, created["id"], name="研发规范 v2")
    assert updated["name"] == "研发规范 v2"
    await service.create_base(1, name="客服手册")
    with pytest.raises(ConflictError) as exc:
        await service.create_base(1, name="第三个")
    assert exc.value.code == "KB_LIMIT_REACHED"
    # 其他用户拥有自己的额度
    await service.create_base(2, name="别人的库")
    assert len(await service.list_bases(1)) == 2
    assert len(await service.list_bases(2)) == 1


async def test_kb_delete_cleans_cos_objects_vectors_and_grants() -> None:
    service, repo, agent_repo, store, storage, _ = make_service()
    kb = await service.create_base(1, name="知识库")
    kb_id = int(kb["id"])
    agent = await seed_agent(agent_repo, owner_user_id=1)
    await service.replace_agent_knowledge_bases(1, int(agent.id), [{"kbId": kb_id}])
    uploaded = await service.upload_document(
        1, kb_id, filename="a.txt", mime_type="text/plain", data=b"hello"
    )
    doc = repo.documents[int(uploaded["documentId"])]
    key = doc.object_key
    assert key.startswith(f"agent-documents/knowledge-bases/{kb_id}/")
    assert key in storage.objects

    await service.delete_base(1, kb_id)
    assert kb_id not in repo.bases
    assert key not in storage.objects
    assert key in storage.deleted_keys
    assert store.delete_kb_calls == [kb_id]
    assert repo.grants == {}


async def test_kb_delete_object_failure_keeps_kb() -> None:
    service, repo, _, store, storage, _ = make_service()
    kb = await service.create_base(1, name="知识库")
    kb_id = int(kb["id"])
    uploaded = await service.upload_document(
        1, kb_id, filename="a.txt", mime_type="text/plain", data=b"hello"
    )
    assert uploaded["status"] == "queued"
    storage.fail_delete = True
    with pytest.raises(ApiError) as exc:
        await service.delete_base(1, kb_id)
    assert exc.value.status == 503
    assert kb_id in repo.bases
    assert store.delete_kb_calls == []


async def test_text_item_create_update_retry_delete_and_history() -> None:
    service, repo, _, store, _, llm = make_service()
    kb = await service.create_base(1, name="规范")
    kb_id = int(kb["id"])
    created = await service.create_item(1, kb_id, title="报销", content="报销需在 3 天内提交")
    assert created["status"] == "ready"
    chunks = await repo.list_chunks_by_source(kb_id=kb_id, source_type="text", source_id=created["id"])
    assert len(chunks) == 1
    assert repo.items[created["id"]].kb_id == kb_id

    updated = await service.update_item(
        1, kb_id, int(created["id"]), title="报销流程", content="报销需在 5 天内提交"
    )
    assert updated["title"] == "报销流程"
    assert store.delete_ids_calls  # 清过旧向量

    llm.raise_on_embed = True
    failed = await service.update_item(
        1, kb_id, int(created["id"]), content="新内容导致失败"
    )
    assert failed["status"] == "failed"
    assert failed["errorMsg"]
    llm.raise_on_embed = False
    retried = await service.update_item(1, kb_id, int(created["id"]), content="恢复内容")
    assert retried["status"] == "ready"

    await service.delete_item(1, kb_id, int(created["id"]))
    assert int(created["id"]) not in repo.items
    assert await repo.list_chunks_by_source(
        kb_id=kb_id, source_type="text", source_id=created["id"]
    ) == []

    history = await service.get_knowledge_history(1, kb_id, limit=3)
    assert [item["action"] for item in history["items"]] == [
        "item_deleted",
        "item_updated",
        "item_updated",
    ]
    assert history["hasMore"] is True
    with pytest.raises(NotFoundError):
        await service.get_knowledge_history(2, kb_id)


async def test_document_upload_success_enqueue_failure_and_storage_failure() -> None:
    service, repo, _, _, storage, _ = make_service()
    kb = await service.create_base(1, name="文档库")
    kb_id = int(kb["id"])
    data = "# 标题\n\n正文".encode()
    uploaded = await service.upload_document(
        1, kb_id, filename="指南.md", mime_type="text/markdown", data=data
    )
    assert uploaded["status"] == "queued"
    doc = repo.documents[int(uploaded["documentId"])]
    assert doc.kb_id == kb_id
    assert doc.object_key.startswith(f"agent-documents/knowledge-bases/{kb_id}/")
    assert storage.objects[doc.object_key] == data
    assert storage.content_types[doc.object_key] == "text/markdown"

    with pytest.raises(BadRequestError):
        await service.upload_document(1, kb_id, filename="x.exe", mime_type="", data=b"1")
    with pytest.raises(BadRequestError):
        await service.upload_document(
            1, kb_id, filename="big.txt", mime_type="text/plain", data=b"x" * (1024 * 1024 + 1)
        )

    storage.fail_put = True
    with pytest.raises(ApiError) as exc:
        await service.upload_document(
            1, kb_id, filename="a.txt", mime_type="text/plain", data=b"hi"
        )
    assert exc.value.status == 503
    assert exc.value.code == "DOCUMENT_STORAGE_UNAVAILABLE"
    storage.fail_put = False

    producer = FakeProducer()
    producer.fail = True
    service2, repo2, _, _, storage2, _ = make_service(producer=producer)
    kb2 = await service2.create_base(1, name="队列失败库")
    with pytest.raises(ApiError) as exc2:
        await service2.upload_document(
            1, int(kb2["id"]), filename="a.txt", mime_type="text/plain", data=b"hi"
        )
    assert exc2.value.status == 503
    failed_doc = next(iter(repo2.documents.values()))
    assert failed_doc.status == "failed"
    # 对象已补偿删除
    assert failed_doc.object_key not in storage2.objects
    assert failed_doc.object_key in storage2.deleted_keys


async def test_document_upload_enqueues_kb_job_and_deletes_cleanly() -> None:
    producer = FakeProducer()
    service, repo, _, store, storage, _ = make_service(producer=producer)
    kb = await service.create_base(1, name="文档库")
    kb_id = int(kb["id"])
    uploaded = await service.upload_document(
        1, kb_id, filename="a.txt", mime_type="text/plain", data=b"hello"
    )
    job = producer.sent[0]
    assert job.kind == RUN_JOB_KIND_KB_KNOWLEDGE_INGEST
    assert job.run_id == f"kb-doc-{uploaded['documentId']}"
    assert job.user_id == 1

    doc_id = int(uploaded["documentId"])
    await repo.create_chunk(
        kb_id=kb_id,
        source_type="doc",
        source_id=doc_id,
        chunk_index=0,
        content="hello",
        token_count=1,
        vector_id="vec-doc",
    )
    doc = repo.documents[doc_id]
    await service.delete_document(1, kb_id, doc_id)
    assert doc_id not in repo.documents
    assert doc.object_key not in storage.objects
    assert store.delete_ids_calls[-1] == ["vec-doc"]
    assert repo.events[-1].action == "document_deleted"


async def test_document_delete_storage_failure_keeps_record() -> None:
    service, repo, _, _, storage, _ = make_service()
    kb = await service.create_base(1, name="文档库")
    kb_id = int(kb["id"])
    uploaded = await service.upload_document(
        1, kb_id, filename="a.txt", mime_type="text/plain", data=b"hi"
    )
    doc_id = int(uploaded["documentId"])
    storage.fail_delete = True
    with pytest.raises(ApiError) as exc:
        await service.delete_document(1, kb_id, doc_id)
    assert exc.value.status == 503
    assert doc_id in repo.documents


async def test_agent_grants_same_owner_cross_owner_and_clear() -> None:
    service, repo, agent_repo, _, _, _ = make_service()
    agent = await seed_agent(agent_repo, owner_user_id=1)
    other_agent = await seed_agent(agent_repo, owner_user_id=2)
    kb1 = await service.create_base(1, name="K1")
    kb2 = await service.create_base(1, name="K2")
    other_kb = await service.create_base(2, name="别人库")

    granted = await service.replace_agent_knowledge_bases(
        1, int(agent.id), [{"kbId": kb1["id"]}, {"kbId": kb2["id"]}]
    )
    assert [g["kbId"] for g in granted] == [kb1["id"], kb2["id"]]
    assert all(g["permission"] == "query" for g in granted)
    assert agent_repo.grant_counts[int(agent.id)] == 2
    assert await service.list_agent_knowledge_bases(1, int(agent.id)) == granted

    # 跨用户知识库不能授权
    with pytest.raises(NotFoundError):
        await service.replace_agent_knowledge_bases(
            1, int(agent.id), [{"kbId": other_kb["id"]}]
        )
    # 非本人 Agent 404
    with pytest.raises(NotFoundError):
        await service.replace_agent_knowledge_bases(
            1, int(other_agent.id), [{"kbId": kb1["id"]}]
        )
    with pytest.raises(NotFoundError):
        await service.list_agent_knowledge_bases(1, int(other_agent.id))
    # 非 query 权限拒绝
    with pytest.raises(BadRequestError):
        await service.replace_agent_knowledge_bases(
            1, int(agent.id), [{"kbId": kb1["id"], "permission": "write"}]
        )
    # 整体替换可清空
    cleared = await service.replace_agent_knowledge_bases(1, int(agent.id), [])
    assert cleared == []
    assert repo.grants == {}
