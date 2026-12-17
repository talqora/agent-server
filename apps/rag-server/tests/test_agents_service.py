"""Agent CRUD / owner 校验 / 上限 / biz provision 补偿 / 删除只止损不触碰知识库."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from agent_core.billing import billing_subject
from agent_fakes import FakeBiz, FakeRepo, FakeUserStore, make_settings
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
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
    settings: object | None = None,
    *,
    biz: FakeBiz | None = None,
    user_store: FakeUserStore | None = None,
) -> AgentService:
    return AgentService(
        repo=repo,  # type: ignore[arg-type]
        settings=settings or make_settings(),  # type: ignore[arg-type]
        biz=biz,
        user_store=user_store,
    )


async def seed_agent(
    repo: FakeRepo,
    *,
    owner_user_id: int = 1,
    name: str = "小助手",
    status: str = "active",
    biz_bot_user_id: int | None = 5001,
) -> SimpleNamespace:
    agent = await repo.create_agent(
        owner_user_id=owner_user_id,
        name=name,
        avatar=None,
        description=None,
        instructions="",
        status=status,
    )
    agent.biz_bot_user_id = biz_bot_user_id
    return agent


async def test_create_agent_provisions_biz_and_activates() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    service = make_service(repo, biz=biz)
    with as_biz("9001"):
        out = await service.create_agent(1, name="小助手", instructions="规则")
    assert out["status"] == "active"
    assert out["bizUserId"] == 5001
    assert out["knowledgeBaseCount"] == 0
    assert biz.provision_calls[0]["owner_user_id"] == 9001


async def test_create_agent_requires_federated_identity() -> None:
    repo = FakeRepo()
    service = make_service(repo, biz=FakeBiz())
    with pytest.raises(BadRequestError) as exc:
        await service.create_agent(1, name="A")
    assert exc.value.code == "FEDERATED_IDENTITY_REQUIRED"
    assert repo.agents == {}


async def test_create_agent_enforces_per_user_limit() -> None:
    repo = FakeRepo()
    service = make_service(repo, make_settings(max_agents_per_user=1), biz=FakeBiz())
    with as_biz("9001"):
        await service.create_agent(1, name="A")
        with pytest.raises(ConflictError) as exc:
            await service.create_agent(1, name="B")
    assert exc.value.code == "AGENT_LIMIT_REACHED"


async def test_create_agent_provision_failure_keeps_pending_and_retry_succeeds() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    biz.fail_provision = True
    service = make_service(repo, biz=biz)
    with as_biz("9001"):
        with pytest.raises(ApiError) as exc:
            await service.create_agent(1, name="A")
        assert exc.value.status == 502
        pending = next(iter(repo.agents.values()))
        assert pending.status == "pending"
        biz.fail_provision = False
        fixed = await service.retry_provision(1, int(pending.id))
    assert fixed["status"] == "active"
    assert fixed["bizUserId"] == 5001


async def test_reconcile_pending_agents_provisions_via_user_store() -> None:
    repo = FakeRepo()
    biz = FakeBiz()
    agent = await review_pending(repo)
    service = make_service(
        repo, biz=biz, user_store=FakeUserStore({1: "9001"})
    )
    fixed = await service.reconcile_pending_agents()
    assert fixed == 1
    assert repo.agents[agent.id].status == "active"


async def review_pending(repo: FakeRepo) -> SimpleNamespace:
    return await repo.create_agent(
        owner_user_id=1,
        name="pending",
        avatar=None,
        description=None,
        instructions="",
        status="pending",
    )


async def test_non_owner_gets_404_everywhere() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1)
    service = make_service(repo, biz=FakeBiz())
    with pytest.raises(NotFoundError):
        await service.get_agent(2, int(agent.id))
    with pytest.raises(NotFoundError):
        await service.update_agent(2, int(agent.id), {"name": "x"})
    with pytest.raises(NotFoundError):
        await service.set_agent_enabled(2, int(agent.id), False)
    with pytest.raises(NotFoundError):
        await service.delete_agent(2, int(agent.id))


async def test_update_agent_syncs_profile_only_when_profile_changes() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1)
    agent.avatar = "old.png"
    biz = FakeBiz()
    service = make_service(repo, biz=biz)
    with as_biz("9001"):
        await service.update_agent(1, int(agent.id), {"description": "新简介"})
        assert biz.profile_calls == []
        await service.update_agent(1, int(agent.id), {"name": "改名", "avatar": None})
    assert biz.profile_calls[-1]["name"] == "改名"
    assert biz.profile_calls[-1]["avatar"] == ""


async def test_set_agent_enabled_toggles_and_disabled_skips_active_lookup() -> None:
    repo = FakeRepo()
    service = make_service(repo, biz=FakeBiz())
    agent = await seed_agent(repo, owner_user_id=1, status="active")
    disabled = await service.set_agent_enabled(1, int(agent.id), False)
    assert disabled["status"] == "disabled"
    assert await repo.get_active_agent_by_biz_bot(5001) is None
    enabled = await service.set_agent_enabled(1, int(agent.id), True)
    assert enabled["status"] == "active"
    assert await repo.get_active_agent_by_biz_bot(5001) is not None
    pending = await review_pending(repo)
    with pytest.raises(BadRequestError) as exc:
        await service.set_agent_enabled(1, int(pending.id), True)
    assert exc.value.code == "AGENT_NOT_READY"


async def test_delete_agent_marks_deleted_before_revoke_and_does_not_clean_knowledge() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    repo.grant_counts[int(agent.id)] = 2
    biz = FakeBiz()
    observed: list[str] = []
    biz.on_revoke = lambda agent_id, owner: observed.append(repo.agents[agent_id].status)
    service = make_service(repo, biz=biz, user_store=FakeUserStore({1: "9001"}))
    with as_biz("9001"):
        await service.delete_agent(1, int(agent.id))
    assert observed == ["deleted"]
    assert biz.revoke_calls == [{"agent_id": agent.id, "owner_user_id": 9001}]
    assert repo.agents[int(agent.id)].cleaned_at is not None
    with pytest.raises(NotFoundError):
        await service.get_agent(1, int(agent.id))


async def test_delete_agent_revoke_failure_reconciles() -> None:
    repo = FakeRepo()
    agent = await seed_agent(repo, owner_user_id=1, biz_bot_user_id=5001)
    biz = FakeBiz()
    biz.fail_revoke = True
    service = make_service(repo, biz=biz, user_store=FakeUserStore({1: "9001"}))
    with as_biz("9001"):
        await service.delete_agent(1, int(agent.id))
    assert repo.agents[int(agent.id)].status == "deleted"
    assert repo.agents[int(agent.id)].cleaned_at is None
    biz.fail_revoke = False
    with as_biz("9001"):
        fixed = await service.reconcile_deleted_agents()
    assert fixed == 1
    assert repo.agents[int(agent.id)].cleaned_at is not None
    with pytest.raises(NotFoundError):
        await service.get_agent(1, int(agent.id))
