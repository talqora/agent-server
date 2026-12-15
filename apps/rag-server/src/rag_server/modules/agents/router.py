"""Agent 面板 API(用户态 JWT,/api 前缀;响应统一 {"success": true, "data": ...}).

只负责 Agent CRUD/启停/provision 补偿;知识库管理与 Agent 授权在 knowledge 域路由。
所有接口按 owner_user_id 做归属校验,非本人一律 404。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, CurrentUserId
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import AgentCreateReq, AgentUpdateReq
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
