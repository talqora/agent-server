"""知识库面板 API:知识库 CRUD、内容管理、Agent 授权与知识库对话(用户 JWT,/api 前缀).

所有接口按 owner_user_id 做归属校验,非本人统一 404。
"""

# 【知识库链路索引】按序号读即可串起知识库业务流程(全局链路见 main.py):
# RAG-27 create_knowledge_base / RAG-28 service.create_base
# RAG-29 update_knowledge_base / RAG-30 service.update_base
# RAG-31 delete_knowledge_base / RAG-32 service.delete_base
# RAG-33 get_knowledge / RAG-34 service.get_knowledge
# RAG-35 create_knowledge_item / RAG-36 service.create_item
# RAG-37 store.search_authorized / RAG-38 retriever.retrieve
# RAG-66/67 历史查询 service/router; RAG-68/69 列表; RAG-70/71 详情
# RAG-72-76 条目改删; RAG-77-82 文档上传/查询/删除; RAG-83-86 授权
# RAG-87/88 知识库对话; RAG-89-105 摄取/向量/COS/失败收尾

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Query, Response, UploadFile
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.knowledge.chat import KnowledgeChatService
from rag_server.modules.knowledge.ingestion import KnowledgeIngestion
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever
from rag_server.modules.knowledge.schemas import (
    AgentKbGrantsPutReq,
    KnowledgeBaseCreateReq,
    KnowledgeBaseUpdateReq,
    KnowledgeChatReq,
    KnowledgeItemCreateReq,
    KnowledgeItemUpdateReq,
)
from rag_server.modules.knowledge.service import KnowledgeBaseService

router = APIRouter(tags=["knowledge"])


def _ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data})


def _service(ctx: CtxDep, producer: Any) -> KnowledgeBaseService:
    repo = KnowledgeBaseRepository(ctx.session_factory)
    agent_repo = AgentRepository(ctx.session_factory)
    ingestion = KnowledgeIngestion(
        repo=repo,
        llm=ctx.llm,
        store=ctx.knowledge_store,
        storage=ctx.document_storage,
        settings=ctx.settings,
    )
    return KnowledgeBaseService(
        repo=repo,
        agent_repo=agent_repo,
        settings=ctx.settings,
        ingestion=ingestion,
        store=ctx.knowledge_store,
        document_storage=ctx.document_storage,
        producer=producer,
    )


def _chat_service(ctx: CtxDep) -> KnowledgeChatService:
    repo = KnowledgeBaseRepository(ctx.session_factory)
    agent_repo = AgentRepository(ctx.session_factory)
    retriever = KnowledgeRetriever(
        repo=repo, llm=ctx.llm, store=ctx.knowledge_store, settings=ctx.settings
    )
    return KnowledgeChatService(
        repo=repo,
        agent_repo=agent_repo,
        retriever=retriever,
        llm=ctx.llm,
        settings=ctx.settings,
    )


# ── 知识库 CRUD ──


# 【RAG-68】列出当前用户自己的全部知识库。
#
# 【执行流程】取登录用户 id,构造知识库服务并查该 owner 的库,逐个统计条目/文档/分片数返回。
@router.get("/knowledge-bases")
async def list_knowledge_bases(user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx, None).list_bases(user_id))


# 【RAG-27】接收创建知识库请求。
#
# 【执行流程】入参先经 schema 校验,再调 KnowledgeBaseService.create_base 落库并返回 201。
@router.post("/knowledge-bases", status_code=201)
async def create_knowledge_base(
    req: KnowledgeBaseCreateReq, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    data = await _service(ctx, None).create_base(
        user_id, name=req.name, description=req.description
    )
    return _ok(data, status_code=201)


# 【RAG-87】知识库对话 HTTP 入口。
#
# 【执行流程】校验请求后交给 KnowledgeChatService.chat,按 all/kb/agent 范围检索并回答。
@router.post("/knowledge-bases/chat")
async def knowledge_base_chat(
    req: KnowledgeChatReq, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    return _ok(await _chat_service(ctx).chat(user_id, req))


# 【RAG-70】读取单个知识库详情。
#
# 【执行流程】把当前用户 id 与路径 kb_id 交给服务层做 owner 校验并返回视图。
@router.get("/knowledge-bases/{kb_id}")
async def get_knowledge_base(kb_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx, None).get_base(user_id, kb_id))


# 【RAG-29】接收更新知识库请求。
#
# 【执行流程】把显式传入的名称/描述交给 update_base 校验归属后更新,返回最新视图。
@router.put("/knowledge-bases/{kb_id}")
async def update_knowledge_base(
    kb_id: int, req: KnowledgeBaseUpdateReq, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    data = await _service(ctx, None).update_base(
        user_id, kb_id, name=req.name, description=req.description
    )
    return _ok(data)


# 【RAG-31】接收删除知识库请求。
#
# 【执行流程】调 delete_base 先删该库全部文档的 COS 对象,再级联清理 PG/授权/向量,返回 204。
@router.delete("/knowledge-bases/{kb_id}", status_code=204)
async def delete_knowledge_base(kb_id: int, user_id: CurrentUserId, ctx: CtxDep) -> Response:
    await _service(ctx, None).delete_base(user_id, kb_id)
    return Response(status_code=204)


# ── 知识库内容 ──


# 【RAG-33】查询知识库内容总览。
#
# 【执行流程】校验知识库归属后返回文本条目与文档列表供知识库详情页渲染。
@router.get("/knowledge-bases/{kb_id}/knowledge")
async def get_knowledge(kb_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx, None).get_knowledge(user_id, kb_id))


# 【RAG-67】查询知识库变更历史 HTTP 入口。
#
# 【执行流程】解析 limit 与 beforeId 查询参数,交给服务层按游标分页返回历史快照。
@router.get("/knowledge-bases/{kb_id}/knowledge/history")
async def get_knowledge_history(
    kb_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    limit: int = Query(default=50),
    before_id: int | None = Query(default=None, alias="beforeId"),
) -> JSONResponse:
    data = await _service(ctx, None).get_knowledge_history(
        user_id, kb_id, limit=limit, before_id=before_id
    )
    return _ok(data)


# 【RAG-35】新增文本知识条目 HTTP 入口。
#
# 【执行流程】校验请求体后调 create_item 落库并同步切分/embedding,返回 201 与条目状态。
@router.post("/knowledge-bases/{kb_id}/knowledge/items", status_code=201)
async def create_knowledge_item(
    kb_id: int,
    req: KnowledgeItemCreateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    data = await _service(ctx, None).create_item(
        user_id, kb_id, title=req.title, content=req.content
    )
    return _ok(data, status_code=201)


# 【RAG-72】更新文本知识条目 HTTP 入口。
#
# 【执行流程】把可选的标题/正文交给 update_item,校验归属后更新并重新摄取返回最新状态。
@router.put("/knowledge-bases/{kb_id}/knowledge/items/{item_id}")
async def update_knowledge_item(
    kb_id: int,
    item_id: int,
    req: KnowledgeItemUpdateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    data = await _service(ctx, None).update_item(
        user_id, kb_id, item_id, title=req.title, content=req.content
    )
    return _ok(data)


# 【RAG-75】删除文本知识条目 HTTP 入口。
#
# 【执行流程】调 delete_item 校验归属并清理分片/向量与记录历史,返回 204。
@router.delete("/knowledge-bases/{kb_id}/knowledge/items/{item_id}", status_code=204)
async def delete_knowledge_item(
    kb_id: int, item_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> Response:
    await _service(ctx, None).delete_item(user_id, kb_id, item_id)
    return Response(status_code=204)


# 【RAG-77】上传知识库文档 HTTP 入口。
#
# 【执行流程】读取 multipart 文件字节,交给 upload_document 校验/写 COS/落库/入队,返回 201。
@router.post("/knowledge-bases/{kb_id}/knowledge/documents", status_code=201)
async def upload_knowledge_document(
    kb_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
    file: Annotated[UploadFile, File()],
) -> JSONResponse:
    data_bytes = await file.read()
    data = await _service(ctx, producer).upload_document(
        user_id,
        kb_id,
        filename=file.filename or "upload",
        mime_type=file.content_type or "application/octet-stream",
        data=data_bytes,
    )
    return _ok(data, status_code=201)


# 【RAG-79】查询单个知识库文档状态 HTTP 入口。
#
# 【执行流程】校验知识库与文档归属后返回文档元数据、状态与分片数。
@router.get("/knowledge-bases/{kb_id}/knowledge/documents/{document_id}")
async def get_knowledge_document(
    kb_id: int, document_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    return _ok(await _service(ctx, None).get_document(user_id, kb_id, document_id))


# 【RAG-81】删除知识库文档 HTTP 入口。
#
# 【执行流程】调 delete_document 先删 COS 对象再清分片/向量与记录历史,返回 204。
@router.delete("/knowledge-bases/{kb_id}/knowledge/documents/{document_id}", status_code=204)
async def delete_knowledge_document(
    kb_id: int, document_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> Response:
    await _service(ctx, None).delete_document(user_id, kb_id, document_id)
    return Response(status_code=204)


# ── Agent 知识库授权 ──


# 【RAG-83】列出某 Agent 已授权的知识库 HTTP 入口。
#
# 【执行流程】校验 Agent 归属(含未删除)后返回已授权知识库及 query 权限。
@router.get("/agents/{agent_id}/knowledge-bases")
async def list_agent_knowledge_bases(
    agent_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    return _ok(await _service(ctx, None).list_agent_knowledge_bases(user_id, agent_id))


# 【RAG-84】整体替换某 Agent 的知识库授权集合 HTTP 入口。
#
# 【执行流程】把请求项归一为 kbId/permission 列表,交服务层校验同 owner 后落库并返回新集合。
@router.put("/agents/{agent_id}/knowledge-bases")
async def replace_agent_knowledge_bases(
    agent_id: int,
    req: AgentKbGrantsPutReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    items = [{"kbId": item.kb_id, "permission": item.permission} for item in req.items]
    return _ok(await _service(ctx, None).replace_agent_knowledge_bases(user_id, agent_id, items))
