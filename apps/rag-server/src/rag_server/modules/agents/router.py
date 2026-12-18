"""Agent 面板 API(用户态 JWT,/api 前缀;响应统一 {"success": true, "data": ...}).

只负责 Agent CRUD/启停/provision 补偿;知识库管理与 Agent 授权在 knowledge 域路由。
所有接口按 owner_user_id 做归属校验,非本人一律 404。
"""

from __future__ import annotations

from typing import Any

from agent_core.billing import billing_subject
from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.errors import NotFoundError
from rag_server.modules.agents.memory import MemoryService, MemoryStore
from rag_server.modules.agents.pipeline import GroupMemoryStore
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import (
    AgentCreateReq,
    AgentUpdateReq,
    MemoryConsolidateReq,
    MemoryCreateReq,
    MemoryUpdateReq,
)
from rag_server.modules.agents.service import AgentService

router = APIRouter(tags=["agents"])


def _ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data})


def _service(ctx: CtxDep) -> AgentService:
    return AgentService(
        repo=AgentRepository(ctx.session_factory),
        settings=ctx.settings,
        biz=ctx.biz_client,
        user_store=ctx.user_store,
    )


def _memory_service(ctx: CtxDep, producer: Any = None) -> MemoryService:
    return MemoryService(
        repo=AgentRepository(ctx.session_factory),
        store=MemoryStore(ctx.session_factory),
        settings=ctx.settings,
        biz=ctx.biz_client,
        producer=producer,
    )


async def _actor_biz_user_id(ctx: CtxDep, user_id: int) -> int | None:
    subject = billing_subject.get()
    if subject:
        try:
            return int(subject)
        except (TypeError, ValueError):
            return None
    if ctx.user_store is not None:
        try:
            found = await ctx.user_store.find_subject_by_id(user_id)
            if found:
                return int(found)
        except (TypeError, ValueError):
            return None
        except Exception:
            return None
    return None


@router.get("/agents")
async def list_agents(user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).list_agents(user_id))


# 【RAG-14】接收创建 Agent 请求。
#
# 【执行流程】请求体经 schema 校验后调 AgentService.create_agent 建行开通,返回 201 与 Agent 视图。
@router.post("/agents", status_code=201)
async def create_agent(
    req: AgentCreateReq, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    data = await _service(ctx).create_agent(
        user_id,
        name=req.name,
        avatar=req.avatar,
        description=req.description,
        instructions=req.instructions,
    )
    return _ok(data, status_code=201)


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).get_agent(user_id, agent_id))


# 【RAG-18】接收更新 Agent 请求。
#
# 【执行流程】只把显式传入字段(exclude_unset)交给 update_agent,改名/头像同步 biz 后返回视图。
@router.put("/agents/{agent_id}")
async def update_agent(
    agent_id: int,
    req: AgentUpdateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    data = await _service(ctx).update_agent(user_id, agent_id, req.model_dump(exclude_unset=True))
    return _ok(data)


# 【RAG-21】接收删除 Agent 请求。
#
# 【执行流程】调 delete_agent 软删并尽力注销 biz 身份(不动用户知识库),返回 204。
@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> Response:
    await _service(ctx).delete_agent(user_id, agent_id)
    return Response(status_code=204)


@router.post("/agents/{agent_id}/provision")
async def retry_provision(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).retry_provision(user_id, agent_id))


# 【RAG-52】接收启用 Agent 请求。
#
# 【执行流程】调 set_agent_enabled(enabled=True)校验归属与开通状态后切 active 并返回视图。
@router.post("/agents/{agent_id}/enable")
async def enable_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).set_agent_enabled(user_id, agent_id, True))


# 【RAG-53】接收停用 Agent 请求。
#
# 【执行流程】调 set_agent_enabled(enabled=False)校验归属与开通状态后切 disabled 并返回视图。
@router.post("/agents/{agent_id}/disable")
async def disable_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).set_agent_enabled(user_id, agent_id, False))


@router.get("/agents/{agent_id}/memories")
async def list_agent_memories(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None),
    status: str | None = Query(default=None),
) -> JSONResponse:
    data = await _memory_service(ctx).list_memories(
        user_id, agent_id, group_id=groupId, status=status
    )
    return _ok(data)


@router.post("/agents/{agent_id}/memories")
async def create_agent_memory(
    agent_id: int,
    req: MemoryCreateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data, created = await _memory_service(ctx).add_memory(
        user_id,
        agent_id,
        group_id=req.group_id,
        content=req.content,
        biz_user_id=biz_user_id,
    )
    return _ok(data, status_code=201 if created else 200)


@router.patch("/agents/{agent_id}/memories/{memory_id}")
async def update_agent_memory(
    agent_id: int,
    memory_id: int,
    req: MemoryUpdateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data = await _memory_service(ctx).update_memory(
        user_id,
        agent_id,
        memory_id,
        content=req.content,
        biz_user_id=biz_user_id,
    )
    return _ok(data)


@router.delete("/agents/{agent_id}/memories/{memory_id}")
async def forget_agent_memory(
    agent_id: int,
    memory_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data = await _memory_service(ctx).forget_memory(
        user_id, agent_id, memory_id, biz_user_id=biz_user_id
    )
    return _ok(data)


# 【RAG-219】所有者查询某 Agent 在某群的分层记忆覆盖水位/区间/死信/数据量。
#
# 【执行流程】从路径取 agent_id/group_id、从鉴权取当前用户 id;查 Agent,不存在/已删/非所有者都抛 NotFoundError;
# 构造 GroupMemoryStore 调 coverage_snapshot(f"{agent_id}:{group_id}", f"group_{group_id}"),
# 结果用 _ok 包装返回。
#
# 【潜在问题/优化方向】把“不存在”和“非所有者”统一返回 NotFound 避免泄露 Agent 存在性;
# 端点只读 DB 聚合,覆盖快照非事务一致,仅用于观测。
@router.get("/agents/{agent_id}/groups/{group_id}/coverage")
async def get_group_coverage(
    agent_id: int, group_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    """查看某 Agent 在群内的分层记忆覆盖水位/区间/死信/数据量(仅所有者)。"""
    repo = AgentRepository(ctx.session_factory)
    agent = await repo.get_agent(agent_id)
    if (
        agent is None
        or agent.status == "deleted"
        or int(agent.owner_user_id) != int(user_id)
    ):
        raise NotFoundError("Agent 不存在")
    snapshot = await GroupMemoryStore(ctx.session_factory).coverage_snapshot(
        f"{int(agent_id)}:{int(group_id)}", f"group_{int(group_id)}"
    )
    return _ok(snapshot)


@router.post("/agents/{agent_id}/memories/consolidate", status_code=202)
async def consolidate_agent_memories(
    agent_id: int,
    req: MemoryConsolidateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    data = await _memory_service(ctx, producer).consolidate(
        user_id, agent_id, group_id=req.group_id
    )
    return _ok(data, status_code=202)
