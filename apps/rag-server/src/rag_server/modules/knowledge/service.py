"""知识库业务服务:知识库 CRUD、条目/文档/历史管理、Agent 授权(全部 owner 隔离)."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from agent_core.queue import RUN_JOB_KIND_KB_KNOWLEDGE_INGEST, RunJob

from rag_server.db.models import Agent
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.knowledge.document_storage import DocumentStorage, build_document_key
from rag_server.modules.knowledge.ingestion import (
    SOURCE_DOC,
    SOURCE_TEXT,
    KnowledgeIngestion,
)
from rag_server.modules.knowledge.parser import SUPPORTED_HINT, is_supported
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.schemas import (
    AgentKnowledgeBaseOut,
    DocumentUploadOut,
    KnowledgeBaseOut,
    KnowledgeDocumentOut,
    KnowledgeEventOut,
    KnowledgeItemOut,
)
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.knowledge.service")


class JobSender(Protocol):
    async def send(self, job: RunJob) -> None: ...


def normalize_filename(name: str) -> str:
    """multipart 文件名兼容:部分解析器按 latin-1 解 UTF-8 字节(中文乱码)→ 还原."""
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def kb_out(
    kb: Any, *, item_count: int, doc_count: int, chunk_count: int
) -> dict[str, Any]:
    return KnowledgeBaseOut(
        id=int(kb.id),
        name=kb.name,
        description=kb.description or "",
        item_count=item_count,
        doc_count=doc_count,
        chunk_count=chunk_count,
        created_at=kb.created_at,
        updated_at=kb.updated_at,
    ).model_dump(mode="json", by_alias=True)


def item_out(item: Any) -> dict[str, Any]:
    return KnowledgeItemOut(
        id=int(item.id),
        kb_id=int(item.kb_id),
        title=item.title or "",
        content=item.content,
        status=item.status,
        error_msg=item.error_msg,
        created_at=item.created_at,
        updated_at=item.updated_at,
    ).model_dump(mode="json", by_alias=True)


def document_out(doc: Any) -> dict[str, Any]:
    return KnowledgeDocumentOut(
        id=int(doc.id),
        kb_id=int(doc.kb_id),
        filename=doc.filename,
        mime_type=doc.mime_type,
        size_bytes=int(doc.size_bytes),
        status=doc.status,
        error_msg=doc.error_msg,
        chunk_count=int(doc.chunk_count or 0),
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    ).model_dump(mode="json", by_alias=True)


def event_out(event: Any) -> dict[str, Any]:
    return KnowledgeEventOut(
        id=int(event.id),
        kb_id=int(event.kb_id),
        action=str(event.action),
        target_type=str(event.target_type),
        target_id=int(event.target_id) if event.target_id is not None else None,
        title=str(event.title or ""),
        detail=event.detail,
        data=dict(event.data or {}),
        created_at=event.created_at,
    ).model_dump(mode="json", by_alias=True)


class KnowledgeBaseService:
    def __init__(
        self,
        *,
        repo: KnowledgeBaseRepository,
        agent_repo: AgentRepository,
        settings: Settings,
        ingestion: KnowledgeIngestion,
        store: KnowledgeChunkStore,
        document_storage: DocumentStorage,
        producer: JobSender | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._settings = settings
        self._ingestion = ingestion
        self._store = store
        self._document_storage = document_storage
        self._producer = producer

    # ── 归属校验 ──

    async def _get_owned_base(self, owner_user_id: int, kb_id: int) -> Any:
        kb = await self._repo.get_base(kb_id)
        if kb is None or int(kb.owner_user_id) != int(owner_user_id):
            raise NotFoundError("知识库不存在")
        return kb

    async def _get_owned_agent(self, owner_user_id: int, agent_id: int) -> Agent:
        agent = await self._agent_repo.get_agent(agent_id)
        if (
            agent is None
            or int(agent.owner_user_id) != int(owner_user_id)
            or agent.status == "deleted"
        ):
            raise NotFoundError("Agent 不存在")
        return agent

    async def _kb_view(self, kb: Any) -> dict[str, Any]:
        kb_id = int(kb.id)
        return kb_out(
            kb,
            item_count=await self._repo.count_items(kb_id),
            doc_count=await self._repo.count_documents(kb_id),
            chunk_count=await self._repo.count_chunks(kb_id),
        )

    # ── 知识库 CRUD ──

    # 【RAG-69】列出某用户自己的全部知识库并附带统计。
    #
    # 【执行流程】按 owner 查知识库行,再逐库统计文本/文档/分片数量拼成返回视图。
    async def list_bases(self, owner_user_id: int) -> list[dict[str, Any]]:
        return [await self._kb_view(kb) for kb in await self._repo.list_bases(owner_user_id)]

    # 【RAG-71】读取单个知识库视图。
    #
    # 【执行流程】先按 owner 校验知识库归属(非本人 404),再统计条目/文档/分片数返回。
    async def get_base(self, owner_user_id: int, kb_id: int) -> dict[str, Any]:
        kb = await self._get_owned_base(owner_user_id, kb_id)
        return await self._kb_view(kb)

    # 【RAG-28】创建知识库。
    #
    # 【执行流程】先统计该用户已有知识库数,达到上限抛 409;否则落库并返回统计视图。
    async def create_base(
        self, owner_user_id: int, *, name: str, description: str = ""
    ) -> dict[str, Any]:
        count = await self._repo.count_bases(owner_user_id)
        if count >= int(self._settings.max_knowledge_bases_per_user):
            raise ConflictError(
                f"知识库数量已达上限({self._settings.max_knowledge_bases_per_user})",
                code="KB_LIMIT_REACHED",
            )
        kb = await self._repo.create_base(
            owner_user_id=owner_user_id, name=name, description=description
        )
        return await self._kb_view(kb)

    # 【RAG-30】更新知识库名称或描述。
    #
    # 【执行流程】校验归属后只收集显式传入字段更新 PG,最后重查并返回知识库视图。
    async def update_base(
        self,
        owner_user_id: int,
        kb_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = name
        if description is not None:
            values["description"] = description
        updated = await self._repo.update_base_fields(kb_id, values) if values else None
        kb = updated or await self._get_owned_base(owner_user_id, kb_id)
        return await self._kb_view(kb)

    # 【RAG-32】删除知识库及其全部资产。
    #
    # 【执行流程】校验归属→先删该库每个文档的 COS 对象(失败抛 503 不删库)→PG 级联删库/分片/授权→
    # 再尽力清 Milvus 向量(失败只记日志,DB 已删后残留不可达)。
    async def delete_base(self, owner_user_id: int, kb_id: int) -> None:
        await self._get_owned_base(owner_user_id, kb_id)
        documents = await self._repo.list_documents(kb_id)
        try:
            for doc in documents:
                key = str(getattr(doc, "object_key", "") or "")
                if key:
                    await self._document_storage.delete(key)
        except Exception as exc:
            logger.warning("删除知识库文档对象失败 kb=%s", kb_id, exc_info=True)
            raise ApiError(
                503, "知识库文件删除失败,请稍后重试", code="DOCUMENT_STORAGE_UNAVAILABLE"
            ) from exc
        await self._repo.delete_base(kb_id)
        try:
            await self._store.delete_by_kb(kb_id)
        except Exception:
            logger.warning("删除知识库向量失败(DB 已删,灰度残留不可达) kb=%s", kb_id, exc_info=True)
        logger.info("知识库已删除 kb=%s", kb_id)

    # ── 知识库内容 ──

    # 【RAG-34】返回知识库详情页所需的文本条目与文档列表。
    #
    # 【执行流程】校验归属后分别查条目与文档行,按输出 schema 序列化返回。
    async def get_knowledge(self, owner_user_id: int, kb_id: int) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        items = await self._repo.list_items(kb_id)
        documents = await self._repo.list_documents(kb_id)
        return {
            "items": [item_out(item) for item in items],
            "documents": [document_out(doc) for doc in documents],
        }

    # 【RAG-66】按游标分页查询知识库变更历史。
    #
    # 【执行流程】校验归属→limit 夹到 1~100→多取 1 条判断 hasMore→返回当前页与 nextBeforeId。
    async def get_knowledge_history(
        self,
        owner_user_id: int,
        kb_id: int,
        *,
        limit: int = 50,
        before_id: int | None = None,
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        safe_limit = max(1, min(int(limit), 100))
        rows = await self._repo.list_events(kb_id, limit=safe_limit + 1, before_id=before_id)
        has_more = len(rows) > safe_limit
        selected = rows[:safe_limit]
        return {
            "items": [event_out(row) for row in selected],
            "hasMore": has_more,
            "nextBeforeId": int(selected[-1].id) if has_more and selected else None,
        }

    # 【RAG-101】尽力写入一条知识库历史快照。
    #
    # 【执行流程】调仓库 add_event 记录动作/标题/详情/数据;写失败只记警告,不影响主业务。
    async def _record_event(
        self,
        *,
        kb_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        try:
            await self._repo.add_event(
                kb_id=kb_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                title=title,
                detail=detail,
                data=data,
            )
        except Exception:
            logger.warning(
                "记录知识库变更历史失败 kb=%s action=%s", kb_id, action, exc_info=True
            )

    # 【RAG-74】同步摄取文本条目并重读最新状态。
    #
    # 【执行流程】调 KnowledgeIngestion.ingest_item(异常只记日志)→重查条目→不存在抛 404→返回视图。
    async def _ingest_item_and_refresh(self, item_id: int) -> dict[str, Any]:
        try:
            await self._ingestion.ingest_item(item_id)
        except Exception:
            logger.warning("知识条目摄取失败 item=%s", item_id, exc_info=True)
        item = await self._repo.get_item(item_id)
        if item is None:
            raise NotFoundError("知识条目不存在")
        return item_out(item)

    # 【RAG-36】新增一条文本知识并立即摄取。
    #
    # 【执行流程】校验库归属→落 pending 条目→同步摄取并重读→写 item_created 历史→返回条目。
    async def create_item(
        self, owner_user_id: int, kb_id: int, *, title: str, content: str
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        item = await self._repo.create_item(
            kb_id=kb_id, title=title, content=content, status="pending"
        )
        result = await self._ingest_item_and_refresh(int(item.id))
        await self._record_event(
            kb_id=kb_id,
            action="item_created",
            target_type="text",
            target_id=int(item.id),
            title=str(result.get("title") or ""),
            data={
                "title": result.get("title"),
                "content": result.get("content"),
                "status": result.get("status"),
                "errorMsg": result.get("errorMsg"),
                "charCount": len(str(result.get("content") or "")),
            },
        )
        return result

    # 【RAG-73】修改文本知识并重新摄取。
    #
    # 【执行流程】校验库归属与条目归属→更新显式字段→重摄→比较新旧标题/正文写入 item_updated 快照→返回。
    async def update_item(
        self,
        owner_user_id: int,
        kb_id: int,
        item_id: int,
        *,
        title: str | None = None,
        content: str | None = None,
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        item = await self._repo.get_item(item_id)
        if item is None or int(item.kb_id) != int(kb_id):
            raise NotFoundError("知识条目不存在")
        old_title = str(item.title or "")
        old_content = str(item.content or "")
        values: dict[str, Any] = {}
        if title is not None:
            values["title"] = title
        if content is not None:
            values["content"] = content
        if values:
            await self._repo.update_item_fields(item_id, values)
        result = await self._ingest_item_and_refresh(item_id)
        new_title = str(result.get("title") or "")
        new_content = str(result.get("content") or "")
        title_changed = new_title != old_title
        content_changed = new_content != old_content
        event_data: dict[str, Any] = {
            "title": new_title,
            "content": new_content,
            "status": result.get("status"),
            "errorMsg": result.get("errorMsg"),
            "charCount": len(new_content),
            "titleChanged": title_changed,
            "contentChanged": content_changed,
        }
        if title_changed or content_changed:
            event_data["previous"] = {"title": old_title, "content": old_content}
        await self._record_event(
            kb_id=kb_id,
            action="item_updated",
            target_type="text",
            target_id=int(item_id),
            title=new_title,
            data=event_data,
        )
        return result

    # 【RAG-76】删除文本知识条目及其分片/向量。
    #
    # 【执行流程】校验归属→查源分片并删 PG 分片与条目→尽力删 Milvus 向量(失败记日志)→写 item_deleted 历史。
    async def delete_item(self, owner_user_id: int, kb_id: int, item_id: int) -> None:
        await self._get_owned_base(owner_user_id, kb_id)
        item = await self._repo.get_item(item_id)
        if item is None or int(item.kb_id) != int(kb_id):
            raise NotFoundError("知识条目不存在")
        chunks = await self._repo.list_chunks_by_source(
            kb_id=kb_id, source_type=SOURCE_TEXT, source_id=item_id
        )
        vector_ids = [chunk.vector_id for chunk in chunks]
        await self._repo.delete_chunks_by_source(
            kb_id=kb_id, source_type=SOURCE_TEXT, source_id=item_id
        )
        await self._repo.delete_item(item_id)
        if vector_ids:
            try:
                await self._store.delete_by_ids(vector_ids)
            except Exception:
                logger.warning(
                    "知识条目向量清理失败(已删 PG 分片,检索不会命中) item=%s",
                    item_id,
                    exc_info=True,
                )
        await self._record_event(
            kb_id=kb_id,
            action="item_deleted",
            target_type="text",
            target_id=int(item_id),
            title=str(item.title or ""),
            data={
                "title": str(item.title or ""),
                "content": str(item.content or ""),
                "status": item.status,
                "errorMsg": item.error_msg,
                "charCount": len(str(item.content or "")),
            },
        )
        logger.info("知识条目已删除 kb=%s item=%s", kb_id, item_id)

    # ── 知识库文档 ──

    # 【RAG-78】上传文档到 COS 并投递异步摄取作业。
    #
    # 【执行流程】校验归属/扩展名/大小→生成 object_key 写 COS(失败 503)→建 queued 文档行(失败删对象)→
    # 入队 kb_knowledge_ingest(未装配/失败则置 failed、删对象抛 503)→写 uploaded 历史→返回 documentId。
    async def upload_document(
        self,
        owner_user_id: int,
        kb_id: int,
        *,
        filename: str,
        mime_type: str,
        data: bytes,
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        original_name = normalize_filename(filename)
        if not is_supported(original_name):
            raise BadRequestError(f"不支持的文件类型({SUPPORTED_HINT})")
        if len(data) > self._settings.document_max_bytes:
            raise BadRequestError(f"文件过大,上限 {self._settings.document_max_bytes} 字节")

        content_type = mime_type or "application/octet-stream"
        object_key = build_document_key(self._settings.document_s3_prefix, kb_id, original_name)
        try:
            await self._document_storage.put_bytes(object_key, data, content_type)
        except Exception as exc:
            logger.warning("知识库文档对象存储写入失败 kb=%s", kb_id, exc_info=True)
            raise ApiError(
                503, "文档存储服务暂不可用,请稍后重试", code="DOCUMENT_STORAGE_UNAVAILABLE"
            ) from exc

        try:
            doc = await self._repo.create_document(
                kb_id=kb_id,
                filename=original_name,
                mime_type=content_type,
                size_bytes=len(data),
                object_key=object_key,
                status="queued",
            )
        except Exception:
            await self._delete_object_safe(object_key, kb_id)
            raise
        upload_data = {
            "filename": original_name,
            "mimeType": doc.mime_type,
            "sizeBytes": int(doc.size_bytes),
            "status": "queued",
        }
        if self._producer is None:
            await self._repo.update_document_fields(
                int(doc.id), {"status": "failed", "error_msg": "任务队列未装配"}
            )
            await self._record_event(
                kb_id=kb_id,
                action="document_failed",
                target_type="document",
                target_id=int(doc.id),
                title=original_name,
                detail="任务队列未装配",
                data={**upload_data, "status": "failed", "errorMsg": "任务队列未装配"},
            )
            await self._delete_object_safe(object_key, kb_id)
            raise ApiError(503, "任务队列未就绪,请稍后重试", code="QUEUE_UNAVAILABLE")
        try:
            await self._producer.send(
                RunJob(
                    run_id=f"kb-doc-{doc.id}",
                    user_id=owner_user_id,
                    kind=RUN_JOB_KIND_KB_KNOWLEDGE_INGEST,
                )
            )
        except Exception as exc:
            await self._repo.update_document_fields(
                int(doc.id), {"status": "failed", "error_msg": "文档摄取任务入队失败"}
            )
            await self._record_event(
                kb_id=kb_id,
                action="document_failed",
                target_type="document",
                target_id=int(doc.id),
                title=original_name,
                detail="文档摄取任务入队失败",
                data={
                    **upload_data,
                    "status": "failed",
                    "errorMsg": "文档摄取任务入队失败",
                },
            )
            await self._delete_object_safe(object_key, kb_id)
            raise ApiError(
                503, "文档摄取任务入队失败,请稍后重试", code="QUEUE_UNAVAILABLE"
            ) from exc
        await self._record_event(
            kb_id=kb_id,
            action="document_uploaded",
            target_type="document",
            target_id=int(doc.id),
            title=original_name,
            data=upload_data,
        )
        logger.info("知识库文档已上传 kb=%s doc=%s file=%s", kb_id, doc.id, original_name)
        return DocumentUploadOut(document_id=int(doc.id), status=str(doc.status)).model_dump(
            mode="json", by_alias=True
        )

    # 【RAG-102】上传失败补偿或清理时尽力删除 COS 对象。
    #
    # 【执行流程】key 为空直接返回;否则调对象存储 delete,异常只记警告不抛出。
    async def _delete_object_safe(self, key: str, kb_id: int) -> None:
        if not key:
            return
        try:
            await self._document_storage.delete(key)
        except Exception:
            logger.warning("删除知识库文档对象失败 kb=%s key=%s", kb_id, key, exc_info=True)

    # 【RAG-80】查询单个知识库文档状态。
    #
    # 【执行流程】校验知识库归属→查文档并校验 kb_id 归属→返回文档元数据/状态/分片数。
    async def get_document(
        self, owner_user_id: int, kb_id: int, document_id: int
    ) -> dict[str, Any]:
        await self._get_owned_base(owner_user_id, kb_id)
        doc = await self._repo.get_document(document_id)
        if doc is None or int(doc.kb_id) != int(kb_id):
            raise NotFoundError("知识文档不存在")
        return document_out(doc)

    # 【RAG-82】删除知识库文档。
    #
    # 【执行流程】校验归属→先删 COS 对象(失败抛 503 保留记录)→删 PG 分片与文档→尽力删向量→写 deleted 历史。
    async def delete_document(
        self, owner_user_id: int, kb_id: int, document_id: int
    ) -> None:
        await self._get_owned_base(owner_user_id, kb_id)
        doc = await self._repo.get_document(document_id)
        if doc is None or int(doc.kb_id) != int(kb_id):
            raise NotFoundError("知识文档不存在")
        object_key = str(getattr(doc, "object_key", "") or "")
        if object_key:
            try:
                await self._document_storage.delete(object_key)
            except Exception as exc:
                logger.warning(
                    "删除知识库文档对象失败 kb=%s doc=%s", kb_id, document_id, exc_info=True
                )
                raise ApiError(
                    503, "文档删除失败,请稍后重试", code="DOCUMENT_STORAGE_UNAVAILABLE"
                ) from exc
        chunks = await self._repo.list_chunks_by_source(
            kb_id=kb_id, source_type=SOURCE_DOC, source_id=document_id
        )
        vector_ids = [chunk.vector_id for chunk in chunks]
        await self._repo.delete_chunks_by_source(
            kb_id=kb_id, source_type=SOURCE_DOC, source_id=document_id
        )
        await self._repo.delete_document(document_id)
        if vector_ids:
            try:
                await self._store.delete_by_ids(vector_ids)
            except Exception:
                logger.warning(
                    "知识库文档向量清理失败(已删 PG 分片,检索不会命中) doc=%s",
                    document_id,
                    exc_info=True,
                )
        await self._record_event(
            kb_id=kb_id,
            action="document_deleted",
            target_type="document",
            target_id=int(document_id),
            title=str(doc.filename),
            data={
                "filename": str(doc.filename),
                "mimeType": str(doc.mime_type),
                "sizeBytes": int(doc.size_bytes),
                "status": str(doc.status),
                "chunkCount": int(doc.chunk_count or 0),
                "errorMsg": doc.error_msg,
            },
        )
        logger.info("知识库文档已删除 kb=%s doc=%s", kb_id, document_id)

    # ── Agent 知识库授权 ──

    # 【RAG-85】列出某 Agent 已授权的知识库。
    #
    # 【执行流程】校验 Agent 归属→联查授权关系与知识库行→组装 kbId/name/permission 列表返回。
    async def list_agent_knowledge_bases(
        self, owner_user_id: int, agent_id: int
    ) -> list[dict[str, Any]]:
        await self._get_owned_agent(owner_user_id, agent_id)
        rows = await self._repo.list_agent_grants(owner_user_id=owner_user_id, agent_id=agent_id)
        return [
            AgentKnowledgeBaseOut(
                kb_id=int(kb.id),
                name=str(kb.name),
                description=str(kb.description or ""),
                permission=permission,
                updated_at=kb.updated_at,
            ).model_dump(mode="json", by_alias=True)
            for kb, permission in rows
        ]

    # 【RAG-86】整体替换 Agent 的知识库授权集合。
    #
    # 【执行流程】校验 Agent 归属→检查权限只允许 query→校验全部 KB 同 owner 后替换授权行→返回新集合。
    async def replace_agent_knowledge_bases(
        self, owner_user_id: int, agent_id: int, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        await self._get_owned_agent(owner_user_id, agent_id)
        kb_ids = [int(item["kbId"]) for item in items]
        permissions = {int(item["kbId"]): str(item.get("permission") or "query") for item in items}
        for permission in permissions.values():
            if permission != "query":
                raise BadRequestError("当前仅支持 query 检索权限")
        ok = await self._repo.replace_agent_grants(
            owner_user_id=owner_user_id, agent_id=agent_id, kb_ids=kb_ids, permission="query"
        )
        if not ok:
            raise NotFoundError("Agent 或知识库不存在")
        return await self.list_agent_knowledge_bases(owner_user_id, agent_id)
