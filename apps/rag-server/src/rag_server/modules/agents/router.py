"""Agent 面板 API(用户态 JWT,/api 前缀;响应统一 {"success": true, "data": ...})。

所有接口按 owner_user_id 做归属校验,非本人一律 404。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Query, Response, UploadFile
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


# 【RAG-14】接收创建 Agent 的 HTTP 请求,组装服务层并返回 201。
#
# 【执行流程】CurrentUserId 依赖先完成鉴权拿到本地用户 id;_service 用当前上下文临时装配
# AgentRepository/AgentKnowledgeIngestion/AgentService(依赖注入:参数标了 CtxDep/ProducerDep
# 就由 FastAPI 先调用对应依赖再注入);再调 service.create_agent 传 name/avatar/description/instructions,
# 结果用 _ok 包成 {"success": true, "data": ...} 返回。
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


# 【RAG-18】接收更新 Agent 的 HTTP 请求,只把显式传入的字段交给服务层。
#
# 【执行流程】先鉴权并装配服务层;用 req.model_dump(exclude_unset=True) 丢掉请求体没出现的字段
# (区分"没传"和"传了 null"),再调 service.update_agent 更新,返回结果包 _ok。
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


# 【RAG-21】接收删除 Agent 的 HTTP 请求并返回 204 无内容。
#
# 【执行流程】鉴权、装配服务层后调 service.delete_agent(软删+注销+清理),成功后返回状态码 204。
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


# 【RAG-52】接收启用 Agent 的 HTTP 请求,恢复 status=active 并返回最新 Agent。
#
# 【执行流程】鉴权后装配服务层,调 service.set_agent_enabled(owner, agentId, True);
# 服务层校验归属与开通状态后把 status 切回 active,结果包 _ok 返回。
@router.post("/agents/{agent_id}/enable")
async def enable_agent(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    data = await _service(ctx, producer).set_agent_enabled(user_id, agent_id, True)
    return _ok(data)


# 【RAG-53】接收停用 Agent 的 HTTP 请求,把 status 置 disabled 并保留群成员关系。
#
# 【执行流程】鉴权后装配服务层,调 service.set_agent_enabled(owner, agentId, False);
# 服务层把 status 置 disabled(不撤销 biz 身份/不移出群,worker 只查 active Agent 因此不再应答),
# 结果包 _ok 返回。
@router.post("/agents/{agent_id}/disable")
async def disable_agent(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    data = await _service(ctx, producer).set_agent_enabled(user_id, agent_id, False)
    return _ok(data)


# ── 知识管理 ──


@router.get("/agents/{agent_id}/knowledge")
async def get_knowledge(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep, producer: ProducerDep
) -> JSONResponse:
    data = await _service(ctx, producer).get_knowledge(user_id, agent_id)
    return _ok(data)


# 【RAG-67】接收知识变更历史查询(beforeId 游标分页,最多 100 条/页),交给服务层做归属校验与查询。
@router.get("/agents/{agent_id}/knowledge/history")
async def get_knowledge_history(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    limit: int = Query(default=50, ge=1, le=100),
    before_id: int | None = Query(default=None, alias="beforeId", ge=1),
) -> JSONResponse:
    data = await _service(ctx, producer).get_knowledge_history(
        user_id, agent_id, limit=limit, before_id=before_id
    )
    return _ok(data)


# 【RAG-27】接收创建文本知识条目的 HTTP 请求并返回 201。
#
# 【执行流程】鉴权后装配服务层,调 service.create_item 传 title/content(内容上限 8000 字由请求模型校验),
# 返回新条目视图包 _ok。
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


# 【RAG-31】接收知识文档上传请求,读出文件字节交给服务层落盘入队。
#
# 【执行流程】鉴权后装配服务层,await file.read() 读完整文件字节;文件名缺失兜底 "upload"、类型缺失兜底
# application/octet-stream,再调 service.upload_document,返回 documentId 与 status 包 _ok(状态码 201)。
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
