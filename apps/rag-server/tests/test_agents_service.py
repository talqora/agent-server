"""Agent 面板服务单测:CRUD / owner 校验 / 上限 / biz provision 补偿 / 知识管理。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from agent_core.billing import billing_subject
from agent_core.queue import RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST
from agent_fakes import (
    FakeBiz,
    FakeLlm,
    FakeProducer,
    FakeRepo,
    FakeStore,
    FakeUserStore,
    make_settings,
)
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.ingestion import AgentKnowledgeIngestion
from rag_server.modules.agents.service import AgentService


@contextmanager
def as_biz(subject: str | None) -> Iterator[None]:
    token = billing_subject.set(subject)
    try:
        yield
    finally:
        billing_subject.reset(token)


def make_service(
    repo: FakeRepo,
    settings: Any,
    *,
    llm: FakeLlm | None = None,
    store: FakeStore | None = None,
    biz: FakeBiz | None = None,
    producer: FakeProducer | None = None,
    user_store: FakeUserStore | None = None,
) -> AgentService:
    llm = llm or FakeLlm()
    store = store or FakeStore()
    ingestion = AgentKnowledgeIngestion(repo=repo, llm=llm, store=store, settings=settings)
    return AgentService(
        repo=repo,  # type: ignore[arg-type]
        settings=settings,
        llm=llm,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        ingestion=ingestion,
        biz=biz,
        producer=producer,
        user_store=user_store,
    )


async def seed_agent(
    repo: FakeRepo,
    *,
    owner_user_id: int = 1,
    name: str = "小助手",
    status: str = "active",
    biz_bot_user_id: int | None = 5001,
    instructions: str = "",
) -> Any:
    agent = await repo.create_agent(
        owner_user_id=owner_user_id,
        name=name,
        avatar=None,
        description=None,
        instructions=instructions,
        status=status,
    )
    if biz_bot_user_id is not None:
        agent.biz_bot_user_id = biz_bot_user_id
    return agent


# ── 创建与开通 ──


async def test_create_agent_provisions_biz_and_activates() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz)
    with as_biz("9001"):
        data = await service.create_agent(
            7, name="小助手", description="答疑", instructions="用简短中文回答"
        )
    assert data["id"] == 1
    assert data["status"] == "active"
    assert data["bizUserId"] == 5001
    assert data["instructions"] == "用简短中文回答"
    assert data["knowledgeCount"] == 0
    assert biz.provision_calls == [
        {"agent_id": 1, "owner_user_id": 9001, "name": "小助手", "avatar": None}
    ]
    assert repo.agents[1].owner_user_id == 7


async def test_create_agent_requires_federated_identity() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz)
    with as_biz(None), pytest.raises(BadRequestError) as exc:
        await service.create_agent(7, name="小助手")
    assert exc.value.code == "FEDERATED_IDENTITY_REQUIRED"
    assert repo.agents == {}
    assert biz.provision_calls == []


async def test_create_agent_enforces_per_user_limit() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    settings = make_settings(max_agents_per_user=1)
    service = make_service(repo, settings, biz=biz)
    await seed_agent(repo, owner_user_id=7)
    with as_biz("9001"), pytest.raises(ConflictError) as exc:
        await service.create_agent(7, name="第二个")
    assert exc.value.code == "AGENT_LIMIT_REACHED"
    assert biz.provision_calls == []


async def test_create_agent_provision_failure_keeps_pending_and_retry_succeeds() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    biz.fail_provision = True
    service = make_service(repo, make_settings(), biz=biz)
    with as_biz("9001"):
        with pytest.raises(ApiError) as exc:
            await service.create_agent(7, name="小助手")
        assert exc.value.status == 502
        assert exc.value.code == "AGENT_PROVISION_FAILED"
    agent = repo.agents[1]
    assert agent.status == "pending"
    assert agent.biz_bot_user_id is None

    biz.fail_provision = False
    with as_biz("9001"):
        data = await service.retry_provision(7, 1)
    assert data["status"] == "active"
    assert data["bizUserId"] == 5001
    assert len(biz.provision_calls) == 2


async def test_reconcile_pending_agents_provisions_via_user_store() -> None:
    repo = FakeRepo()
    await seed_agent(repo, owner_user_id=7, status="pending", biz_bot_user_id=None)
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz, user_store=FakeUserStore({7: "9001"}))
    fixed = await service.reconcile_pending_agents()
    assert fixed == 1
    assert repo.agents[1].status == "active"
    assert repo.agents[1].biz_bot_user_id == 5001
    assert biz.provision_calls[0]["owner_user_id"] == 9001


# ── 归属与更新/删除 ──


async def test_non_owner_gets_404_everywhere() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1)
    service = make_service(repo, make_settings())
    for coro in (
        service.get_agent(2, agent.id),
        service.update_agent(2, agent.id, {"name": "偷改"}),
        service.delete_agent(2, agent.id),
        service.get_knowledge(2, agent.id),
        service.create_item(2, agent.id, title="t", content="c"),
        service.delete_document(2, agent.id, 1),
    ):
        with pytest.raises(NotFoundError):
            await coro
    assert agent.name == "小助手"


async def test_update_agent_syncs_profile_only_when_profile_changes() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz)
    with as_biz("9001"):
        data = await service.update_agent(1, agent.id, {"name": "新名字", "instructions": "新要求"})
        assert data["name"] == "新名字"
        assert data["instructions"] == "新要求"
        assert biz.profile_calls == [{"agent_id": agent.id, "name": "新名字", "avatar": None}]

        await service.update_agent(1, agent.id, {"instructions": "再改要求"})
        assert len(biz.profile_calls) == 1  # 只改要求不触发 profile 同步

        biz.fail_profile = True
        data2 = await service.update_agent(1, agent.id, {"name": "再改名"})
        assert data2["name"] == "再改名"  # profile 失败不阻塞本地更新

    # 清空头像:按 biz 契约传 ""(None 表示未修改)
    repo.agents[agent.id].avatar = "old.png"
    biz.fail_profile = False
    await service.update_agent(1, agent.id, {"avatar": None})
    assert biz.profile_calls[-1] == {"agent_id": agent.id, "name": None, "avatar": ""}
    await service.update_agent(1, agent.id, {"avatar": "new.png"})
    assert biz.profile_calls[-1] == {"agent_id": agent.id, "name": None, "avatar": "new.png"}


async def test_set_agent_enabled_toggles_and_disabled_skips_active_lookup() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    await repo.create_item(agent_id=agent.id, title="t", content="c", status="ready")
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz)

    # 停用:status=disabled,active 查询立即查不到(应答链路跳过),知识数保留
    data = await service.set_agent_enabled(1, agent.id, False)
    assert data["status"] == "disabled"
    assert data["knowledgeCount"] == 1
    assert repo.agents[agent.id].status == "disabled"
    assert await repo.get_active_agent_by_biz_bot(5001) is None

    # 停用期间改名仍同步 biz profile(群内昵称保持一致)
    await service.update_agent(1, agent.id, {"name": "停用改名"})
    assert biz.profile_calls == [{"agent_id": agent.id, "name": "停用改名", "avatar": None}]

    # 重复停用幂等
    assert (await service.set_agent_enabled(1, agent.id, False))["status"] == "disabled"

    # 启用后恢复 active,active 查询又能查到
    data2 = await service.set_agent_enabled(1, agent.id, True)
    assert data2["status"] == "active"
    active = await repo.get_active_agent_by_biz_bot(5001)
    assert active is not None and active.id == agent.id


async def test_set_agent_enabled_rejects_pending_and_non_owner() -> None:
    repo = FakeRepo()
    pending = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=None, status="pending")
    service = make_service(repo, make_settings(), biz=FakeBiz())
    with pytest.raises(BadRequestError) as exc:
        await service.set_agent_enabled(1, pending.id, True)
    assert exc.value.code == "AGENT_NOT_READY"
    with pytest.raises(NotFoundError):
        await service.set_agent_enabled(2, pending.id, False)

    active = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    with pytest.raises(NotFoundError):
        await service.set_agent_enabled(2, active.id, False)


async def test_delete_agent_marks_deleted_before_revoke_and_cleans_knowledge() -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    item = await repo.create_item(agent_id=agent.id, title="t", content="c", status="ready")
    await repo.create_chunk(
        agent_id=agent.id,
        source_type="text",
        source_id=item.id,
        chunk_index=0,
        content="c",
        token_count=1,
        vector_id="v-1",
    )
    await store.upsert_chunks([])
    doc_path = Path("/tmp/not-exists-agent-doc.md")
    await repo.create_document(
        agent_id=agent.id,
        filename="a.md",
        mime_type="text/markdown",
        size_bytes=1,
        storage_path=str(doc_path),
        status="ready",
    )
    biz = FakeBiz()
    observed: list[str] = []
    biz.on_revoke = lambda agent_id, owner: observed.append(repo.agents[agent_id].status)
    service = make_service(repo, make_settings(), biz=biz, store=store)
    with as_biz("9001"):
        await service.delete_agent(1, agent.id)
    assert observed == ["deleted"]  # 先标记 deleted(立即不可应答)再 revoke
    assert biz.revoke_calls == [{"agent_id": agent.id, "owner_user_id": 9001}]
    assert repo.agents[agent.id].cleaned_at is not None  # 清理成功写入 cleaned_at
    assert repo.items == {}
    assert repo.documents == {}
    assert repo.chunks == {}
    assert store.delete_agent_calls == [agent.id]
    with pytest.raises(NotFoundError):
        await service.get_agent(1, agent.id)


async def test_delete_agent_revoke_failure_still_cleans_and_reconciles() -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    biz = FakeBiz()
    biz.fail_revoke = True
    service = make_service(
        repo,
        make_settings(),
        biz=biz,
        store=store,
        user_store=FakeUserStore({1: "9001"}),
    )
    with as_biz("9001"):
        await service.delete_agent(1, agent.id)
    assert repo.agents[agent.id].status == "deleted"
    assert repo.agents[agent.id].cleaned_at is None  # 失败不写 cleaned_at
    assert store.delete_agent_calls == [agent.id]

    biz.fail_revoke = False
    cleaned = await service.reconcile_deleted_agents()
    assert cleaned == 1
    assert repo.agents[agent.id].cleaned_at is not None
    assert len(biz.revoke_calls) == 2
    # 已清理的 deleted Agent 不再被重复扫描/revoke(H6)
    assert await service.reconcile_deleted_agents() == 0
    assert len(biz.revoke_calls) == 2


async def test_provision_unique_conflict_returns_409() -> None:
    from sqlalchemy.exc import IntegrityError

    repo = FakeRepo()
    biz = FakeBiz()
    service = make_service(repo, make_settings(), biz=biz)

    async def raise_integrity(agent_id: int, values: dict[str, Any]) -> Any:
        raise IntegrityError("UPDATE", {}, Exception("duplicate key value"))

    repo.update_agent_fields = raise_integrity  # type: ignore[method-assign]
    with as_biz("9001"), pytest.raises(ApiError) as exc:
        await service.create_agent(7, name="小助手")
    assert exc.value.status == 409
    assert exc.value.code == "AGENT_PROVISION_CONFLICT"
    assert repo.agents[1].status == "pending"


# ── 文本知识条目 ──


async def test_create_item_splits_embeds_and_writes_chunks_and_vectors() -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(repo, owner_user_id=1)
    settings = make_settings(chunk_size=20, chunk_overlap=5, embed_batch=2)
    service = make_service(repo, settings, llm=llm, store=store)
    content = "\n\n".join(["规则一" * 20, "规则二" * 20, "规则三" * 20])
    data = await service.create_item(1, agent.id, title="群规", content=content)
    assert data["status"] == "ready"
    assert data["agentId"] == agent.id
    assert data["title"] == "群规"
    assert data["errorMsg"] is None
    chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type="text", source_id=data["id"]
    )
    assert len(chunks) > 1
    assert len(store.upsert_calls) >= 1
    stored_points = [p for call in store.upsert_calls for p in call]
    assert len(stored_points) == len(chunks)
    assert {p.chunk_id for p in stored_points} == {int(c.id) for c in chunks}
    assert all(p.agent_id == agent.id for p in stored_points)
    assert len(llm.embed_calls) >= 2  # embed_batch=2 触发多批


async def test_update_item_rebuilds_chunks_and_cleans_old_vectors() -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    agent = await seed_agent(repo, owner_user_id=1)
    service = make_service(
        repo, make_settings(chunk_size=20, chunk_overlap=5), llm=llm, store=store
    )
    created = await service.create_item(1, agent.id, title="t", content="旧内容")
    old_chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type="text", source_id=created["id"]
    )
    old_vectors = [c.vector_id for c in old_chunks]

    updated = await service.update_item(1, agent.id, created["id"], content="新内容" * 10)
    assert updated["content"] == "新内容" * 10
    assert updated["status"] == "ready"
    assert store.delete_ids_calls[0] == old_vectors
    new_chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type="text", source_id=created["id"]
    )
    assert new_chunks != old_chunks
    assert all(point.agent_id == agent.id for point in store.points.values())


async def test_create_item_embed_failure_marks_failed_and_put_retries() -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo, owner_user_id=1)
    broken_llm = FakeLlm(raise_on_embed=True)
    service = make_service(repo, make_settings(), llm=broken_llm, store=store)
    data = await service.create_item(1, agent.id, title="t", content="内容")
    assert data["status"] == "failed"
    assert data["errorMsg"] and "embedding" in data["errorMsg"]
    assert (
        await repo.list_chunks_by_source(
            agent_id=agent.id, source_type="text", source_id=data["id"]
        )
        == []
    )

    ok_llm = FakeLlm()
    service2 = make_service(repo, make_settings(), llm=ok_llm, store=store)
    fixed = await service2.update_item(1, agent.id, data["id"])
    assert fixed["status"] == "ready"
    assert fixed["errorMsg"] is None


async def test_delete_item_clears_pg_chunks_and_vectors() -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo, owner_user_id=1)
    service = make_service(repo, make_settings(), store=store)
    created = await service.create_item(1, agent.id, title="t", content="内容")
    chunks = await repo.list_chunks_by_source(
        agent_id=agent.id, source_type="text", source_id=created["id"]
    )
    vectors = [c.vector_id for c in chunks]
    await service.delete_item(1, agent.id, created["id"])
    assert await repo.get_item(created["id"]) is None
    assert (
        await repo.list_chunks_by_source(
            agent_id=agent.id, source_type="text", source_id=created["id"]
        )
        == []
    )
    assert store.delete_ids_calls[-1] == vectors
    assert all(v not in store.points for v in vectors)


# ── 知识文档 ──


async def test_upload_document_saves_file_and_enqueues_job(tmp_path: Path) -> None:
    repo = FakeRepo()
    producer = FakeProducer()
    agent = await seed_agent(repo, owner_user_id=7)
    settings = make_settings(tmp_path)
    service = make_service(repo, settings, producer=producer)
    data = "# 标题\n\n正文".encode()
    result = await service.upload_document(
        7, agent.id, filename="指南.md", mime_type="text/markdown", data=data
    )
    assert result["status"] == "queued"
    doc = repo.documents[result["documentId"]]
    assert doc.filename == "指南.md"
    assert await asyncio.to_thread(Path(doc.storage_path).exists)
    assert await asyncio.to_thread(Path(doc.storage_path).read_bytes) == data
    assert f"agents/{agent.id}" in doc.storage_path
    assert len(producer.sent) == 1
    job = producer.sent[0]
    assert job.kind == RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST
    assert job.run_id == f"agent-doc-{result['documentId']}"
    assert job.user_id == 7


async def test_upload_document_rejects_bad_type_and_size(tmp_path: Path) -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=7)
    settings = make_settings(tmp_path, document_max_bytes=4)
    service = make_service(repo, settings, producer=FakeProducer())
    with pytest.raises(BadRequestError):
        await service.upload_document(7, agent.id, filename="x.exe", mime_type="", data=b"1234")
    with pytest.raises(BadRequestError):
        await service.upload_document(
            7, agent.id, filename="x.txt", mime_type="text/plain", data=b"12345"
        )


async def test_upload_document_enqueue_failure_marks_failed(tmp_path: Path) -> None:
    repo = FakeRepo()
    producer = FakeProducer()
    producer.fail = True
    agent = await seed_agent(repo, owner_user_id=7)
    service = make_service(repo, make_settings(tmp_path), producer=producer)
    with pytest.raises(ApiError) as exc:
        await service.upload_document(
            7, agent.id, filename="a.txt", mime_type="text/plain", data=b"hi"
        )
    assert exc.value.status == 503
    doc = next(iter(repo.documents.values()))
    assert doc.status == "failed"
    assert not await asyncio.to_thread(Path(doc.storage_path).exists)


async def test_upload_document_create_document_failure_unlinks_file(tmp_path: Path) -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=7)
    service = make_service(repo, make_settings(tmp_path), producer=FakeProducer())

    async def raise_create(**kwargs: Any) -> Any:
        raise RuntimeError("DB 写入失败")

    repo.create_document = raise_create  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="DB 写入失败"):
        await service.upload_document(
            7, agent.id, filename="a.txt", mime_type="text/plain", data=b"hi"
        )
    storage_dir = tmp_path / "storage" / "agents" / str(agent.id)
    files = await asyncio.to_thread(lambda: list(storage_dir.glob("*")))
    assert files == []


async def test_get_and_delete_document_cleans_chunks_vectors_and_file(tmp_path: Path) -> None:
    repo = FakeRepo()
    store = FakeStore()
    agent = await seed_agent(repo, owner_user_id=7)
    service = make_service(repo, make_settings(tmp_path), store=store, producer=FakeProducer())
    uploaded = await service.upload_document(
        7, agent.id, filename="a.txt", mime_type="text/plain", data="内容".encode()
    )
    doc_id = uploaded["documentId"]
    chunk_id = await repo.create_chunk(
        agent_id=agent.id,
        source_type="doc",
        source_id=doc_id,
        chunk_index=0,
        content="内容",
        token_count=1,
        vector_id="vecdoc-1",
    )
    detail = await service.get_document(7, agent.id, doc_id)
    assert detail["status"] == "queued"
    assert detail["chunkCount"] == 0
    assert detail["filename"] == "a.txt"
    assert chunk_id > 0
    doc = repo.documents[doc_id]
    await service.delete_document(7, agent.id, doc_id)
    assert await repo.get_document(doc_id) is None
    assert (
        await repo.list_chunks_by_source(agent_id=agent.id, source_type="doc", source_id=doc_id)
        == []
    )
    assert store.delete_ids_calls[-1] == ["vecdoc-1"]
    assert not await asyncio.to_thread(Path(doc.storage_path).exists)


async def test_knowledge_history_records_item_lifecycle_and_paginates() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=7)
    service = make_service(repo, make_settings(), producer=FakeProducer())

    created = await service.create_item(7, agent.id, title="报销制度", content="报销截止每周五17点.")
    await service.update_item(
        7, agent.id, created["id"], title="报销制度v2", content="报销截止每周五18点."
    )
    await service.update_item(7, agent.id, created["id"])
    await service.delete_item(7, agent.id, created["id"])

    history = await service.get_knowledge_history(7, agent.id)
    assert [item["action"] for item in history["items"]] == [
        "item_deleted",
        "item_retried",
        "item_updated",
        "item_created",
    ]
    assert history["hasMore"] is False
    updated_event = next(item for item in history["items"] if item["action"] == "item_updated")
    assert updated_event["data"]["titleChanged"] is True
    assert updated_event["data"]["previous"]["content"] == "报销截止每周五17点."
    deleted_event = history["items"][0]
    assert deleted_event["data"]["content"] == "报销截止每周五18点."

    page1 = await service.get_knowledge_history(7, agent.id, limit=2)
    assert len(page1["items"]) == 2
    assert page1["hasMore"] is True
    assert page1["nextBeforeId"] == page1["items"][-1]["id"]
    page2 = await service.get_knowledge_history(
        7, agent.id, limit=2, before_id=page1["nextBeforeId"]
    )
    assert [item["action"] for item in page2["items"]] == ["item_updated", "item_created"]
    assert page2["hasMore"] is False
    with pytest.raises(NotFoundError):
        await service.get_knowledge_history(8, agent.id)


async def test_knowledge_history_records_document_lifecycle(tmp_path: Path) -> None:
    repo = FakeRepo()
    store = FakeStore()
    llm = FakeLlm()
    settings = make_settings(tmp_path)
    agent = await seed_agent(repo, owner_user_id=7)
    service = make_service(
        repo, settings, llm=llm, store=store, producer=FakeProducer()
    )
    ingestion = AgentKnowledgeIngestion(repo=repo, llm=llm, store=store, settings=settings)

    uploaded = await service.upload_document(
        7,
        agent.id,
        filename="doc.txt",
        mime_type="text/plain",
        data="安全培训在3月举行,签到口令是白鹭。".encode(),
    )
    doc_id = int(uploaded["documentId"])
    await ingestion.ingest_document(doc_id)
    await service.delete_document(7, agent.id, doc_id)

    history = await service.get_knowledge_history(7, agent.id)
    assert [item["action"] for item in history["items"]] == [
        "document_deleted",
        "document_ready",
        "document_uploaded",
    ]
    ready_event = next(item for item in history["items"] if item["action"] == "document_ready")
    assert ready_event["data"]["chunkCount"] >= 1
    assert ready_event["data"]["filename"] == "doc.txt"

    uploaded2 = await service.upload_document(
        7,
        agent.id,
        filename="broken.txt",
        mime_type="text/plain",
        data=b"payload",
    )
    doc_id2 = int(uploaded2["documentId"])
    repo.documents[doc_id2].storage_path = str(tmp_path / "not-exists" / "broken.txt")
    with pytest.raises(OSError):
        await ingestion.ingest_document(doc_id2)
    history2 = await service.get_knowledge_history(7, agent.id, limit=1)
    assert history2["items"][0]["action"] == "document_failed"
    assert "broken.txt" in history2["items"][0]["detail"]
