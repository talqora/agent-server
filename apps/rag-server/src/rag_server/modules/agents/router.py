"""Agent 面板 API(用户态 JWT,/api 前缀;响应统一 {"success": true, "data": ...})。

所有接口按 owner_user_id 做归属校验,非本人一律 404。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Response, UploadFile
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.modules.agents.ingestion import AgentKnowledgeIngestion
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import (
    AgentCreateReq,
    AgentUpdateReq,
    KnowledgeItemCreateReq,
    KnowledgeItemUpdateReq,
)
from rag_server.modules.agents.service import AgentService

router = APIRouter(tags=["agents"])


def _ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data})


def _service(ctx: CtxDep, producer: Any) -> AgentService:
    repo = AgentRepository(ctx.session_factory)
    ingestion = AgentKnowledgeIngestion(
        repo=repo, llm=ctx.llm, store=ctx.knowledge_store, settings=ctx.settings
    )
    return AgentService(
        repo=repo,
        settings=ctx.settings,
        llm=ctx.llm,
        store=ctx.knowledge_store,
        ingestion=ingestion,
        biz=ctx.biz_client,
        producer=producer,
        user_store=ctx.user_store,
    )


# ── Agent CRUD ──


@router.get("/agents")
async def list_agents(user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep) -> JSONResponse:
    data = await _service(ctx, producer).list_agents(user_id)
    return _ok(data)


@router.post("/agents", status_code=201)
async def create_agent(
    user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep, req: AgentCreateReq
) -> JSONResponse:
    data = await _service(ctx, producer).create_agent(
        user_id,
        name=req.name,
        avatar=req.avatar,
        description=req.description,
        instructions=req.instructions,
    )
    return _ok(data, status_code=201)


@router.get("/agents/{agent_id}")
async def get_agent(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    data = await _service(ctx, producer).get_agent(user_id, agent_id)
    return _ok(data)


@router.put("/agents/{agent_id}")
async def update_agent(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    req: AgentUpdateReq,
) -> JSONResponse:
    data = await _service(ctx, producer).update_agent(
        user_id, agent_id, req.model_dump(exclude_unset=True)
    )
    return _ok(data)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> Response:
    await _service(ctx, producer).delete_agent(user_id, agent_id)
    return Response(status_code=204)


@router.post("/agents/{agent_id}/provision")
async def retry_provision(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    """pending Agent 的 provision 重试(创建时 biz 失败后的补偿入口)。"""
    data = await _service(ctx, producer).retry_provision(user_id, agent_id)
    return _ok(data)


# ── 知识管理 ──


@router.get("/agents/{agent_id}/knowledge")
async def get_knowledge(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    data = await _service(ctx, producer).get_knowledge(user_id, agent_id)
    return _ok(data)


@router.post("/agents/{agent_id}/knowledge/items", status_code=201)
async def create_knowledge_item(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    req: KnowledgeItemCreateReq,
) -> JSONResponse:
    data = await _service(ctx, producer).create_item(
        user_id, agent_id, title=req.title, content=req.content
    )
    return _ok(data, status_code=201)


@router.put("/agents/{agent_id}/knowledge/items/{item_id}")
async def update_knowledge_item(
    agent_id: int,
    item_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    req: KnowledgeItemUpdateReq,
) -> JSONResponse:
    data = await _service(ctx, producer).update_item(
        user_id, agent_id, item_id, title=req.title, content=req.content
    )
    return _ok(data)


@router.delete("/agents/{agent_id}/knowledge/items/{item_id}", status_code=204)
async def delete_knowledge_item(
    agent_id: int,
    item_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> Response:
    await _service(ctx, producer).delete_item(user_id, agent_id, item_id)
    return Response(status_code=204)


@router.post("/agents/{agent_id}/knowledge/documents", status_code=201)
async def upload_knowledge_document(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    file: Annotated[UploadFile, File()],
) -> JSONResponse:
    data = await file.read()
    doc = await _service(ctx, producer).upload_document(
        user_id,
        agent_id,
        filename=file.filename or "upload",
        mime_type=file.content_type or "application/octet-stream",
        data=data,
    )
    return _ok(doc, status_code=201)


@router.get("/agents/{agent_id}/knowledge/documents/{document_id}")
async def get_knowledge_document(
    agent_id: int,
    document_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    data = await _service(ctx, producer).get_document(user_id, agent_id, document_id)
    return _ok(data)


@router.delete("/agents/{agent_id}/knowledge/documents/{document_id}", status_code=204)
async def delete_knowledge_document(
    agent_id: int,
    document_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> Response:
    await _service(ctx, producer).delete_document(user_id, agent_id, document_id)
    return Response(status_code=204)
