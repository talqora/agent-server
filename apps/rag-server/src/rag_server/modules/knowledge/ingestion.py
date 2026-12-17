"""知识库摄取:切分 → embedding → 双写(PG 分片 + Milvus 向量).

- 文本条目:在 HTTP 请求内同步执行(≤8000 字,失败置 failed 可 PUT 重试);
- 文档:上传到私有 COS/S3 后入队 kb_knowledge_ingest,worker 异步读取解析/切分/embedding;
- 所有分片/向量/历史都以 kb_id 归属;写入向量带 owner_user_id + kb_id 供授权过滤。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import uuid4

from agent_core.llm import LlmClient

from rag_server.modules.knowledge.document_storage import DocumentStorage
from rag_server.modules.knowledge.parser import parse_to_text
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.splitter import SplitOptions, estimate_tokens, split_text
from rag_server.modules.knowledge.store import KnowledgeChunkStore, KnowledgePoint
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.knowledge.ingestion")

SOURCE_TEXT = "text"
SOURCE_DOC = "doc"


def _error_message(exc: Exception) -> str:
    return (str(exc) or exc.__class__.__name__)[:1000]


class KnowledgeIngestion:
    def __init__(
        self,
        *,
        repo: KnowledgeBaseRepository,
        llm: LlmClient,
        store: KnowledgeChunkStore,
        storage: DocumentStorage,
        settings: Settings,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._store = store
        self._storage = storage
        self._settings = settings

    async def _record_event(
        self,
        *,
        kb_id: int,
        action: str,
        target_type: str,
        target_id: int,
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

    # 【RAG-90】同步摄取一条文本知识条目:切分、双写分片与向量并切换状态。
    #
    # 【执行流程】查条目并置 pending 清错→按配置切分(空内容抛错)→_clear_source 清旧数据→
    # _write_source 分批 embedding 并先 PG 后 Milvus 双写→置 ready;异常标记 failed 后重抛。
    async def ingest_item(self, item_id: int) -> None:
        """切分并写入一条文本知识条目(成功 ready,失败 failed + error_msg)."""
        item = await self._repo.get_item(item_id)
        if item is None:
            raise RuntimeError(f"知识条目不存在: {item_id}")
        cleared = False
        try:
            await self._repo.update_item_fields(item_id, {"status": "pending", "error_msg": None})
            texts = split_text(
                item.content,
                SplitOptions(
                    chunk_size=self._settings.chunk_size,
                    chunk_overlap=self._settings.chunk_overlap,
                ),
            )
            if not texts:
                raise RuntimeError("知识条目内容为空,无法切分")
            await self._clear_source(
                kb_id=item.kb_id, source_type=SOURCE_TEXT, source_id=item_id
            )
            cleared = True
            await self._write_source(
                kb_id=item.kb_id,
                source_type=SOURCE_TEXT,
                source_id=item_id,
                texts=texts,
            )
            await self._repo.update_item_fields(item_id, {"status": "ready", "error_msg": None})
            logger.info("知识条目摄取完成 kb=%s item=%s chunks=%d", item.kb_id, item_id, len(texts))
        except Exception as exc:
            await self._mark_item_failed(item, exc, cleared=cleared)
            raise

    # 【RAG-91】异步摄取一条知识库文档:从 COS 读原件、解析、切分、双写并更新状态。
    #
    # 【执行流程】查文档置 processing→按 object_key 读 COS 字节→线程池 parse_to_text→切分(空文本抛错)→
    # 清旧分片/向量→双写→置 ready 并写 chunk_count 与 document_ready 历史;异常置 failed 并记录事件。
    async def ingest_document(self, document_id: int) -> None:
        """从 COS 读原始文件 → 解析 → 切分 → embedding → 双写;更新文档状态与分片数."""
        doc = await self._repo.get_document(document_id)
        if doc is None:
            raise RuntimeError(f"知识库文档不存在: {document_id}")
        cleared = False
        try:
            await self._repo.update_document_fields(
                document_id, {"status": "processing", "error_msg": None}
            )
            raw = await self._storage.get_bytes(doc.object_key)
            text = await asyncio.to_thread(parse_to_text, raw, doc.filename)
            texts = split_text(
                text,
                SplitOptions(
                    chunk_size=self._settings.chunk_size,
                    chunk_overlap=self._settings.chunk_overlap,
                ),
            )
            if not texts:
                raise RuntimeError("文档未提取到任何文本(可能是纯图片/扫描件或空文档)")
            await self._clear_source(
                kb_id=doc.kb_id, source_type=SOURCE_DOC, source_id=document_id
            )
            cleared = True
            await self._write_source(
                kb_id=doc.kb_id,
                source_type=SOURCE_DOC,
                source_id=document_id,
                texts=texts,
            )
            await self._repo.update_document_fields(
                document_id,
                {"status": "ready", "error_msg": None, "chunk_count": len(texts)},
            )
            await self._record_event(
                kb_id=int(doc.kb_id),
                action="document_ready",
                target_type="document",
                target_id=int(document_id),
                title=str(doc.filename),
                data={
                    "filename": str(doc.filename),
                    "mimeType": str(doc.mime_type),
                    "sizeBytes": int(doc.size_bytes),
                    "status": "ready",
                    "chunkCount": len(texts),
                },
            )
            logger.info(
                "知识文档摄取完成 kb=%s doc=%s chunks=%d", doc.kb_id, document_id, len(texts)
            )
        except Exception as exc:
            await self._mark_document_failed(doc, exc, cleared=cleared)
            raise

    # 【RAG-93】把一组切分文本批量向量化并双写 PG 分片与 Milvus 向量。
    #
    # 【执行流程】查知识库拿 owner_user_id→按 embed_batch 分批调 LLM embed(数量不符抛错)→
    # 逐片先写 PG 生成 chunk 行并生成 uuid 向量主键→每批 upsert Milvus(带 owner/kb 过滤字段)。
    async def _write_source(
        self,
        *,
        kb_id: int,
        source_type: str,
        source_id: int,
        texts: list[str],
    ) -> None:
        kb = await self._repo.get_base(kb_id)
        if kb is None:
            raise RuntimeError(f"知识库不存在: {kb_id}")
        owner_user_id = int(kb.owner_user_id)
        batch_size = max(1, int(self._settings.embed_batch))
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            vectors = await self._llm.embed(batch)
            if len(vectors) != len(batch):
                raise RuntimeError("embedding 返回数量与输入不一致")
            points: list[KnowledgePoint] = []
            for offset, (content, vector) in enumerate(zip(batch, vectors, strict=True)):
                chunk_index = start + offset
                point_id = str(uuid4())
                chunk = await self._repo.create_chunk(
                    kb_id=kb_id,
                    source_type=source_type,
                    source_id=source_id,
                    chunk_index=chunk_index,
                    content=content,
                    token_count=estimate_tokens(content),
                    vector_id=point_id,
                )
                points.append(
                    KnowledgePoint(
                        id=point_id,
                        vector=vector,
                        owner_user_id=owner_user_id,
                        kb_id=kb_id,
                        chunk_id=int(chunk.id),
                        chunk_index=chunk_index,
                    )
                )
            await self._store.upsert_chunks(points)

    # 【RAG-92】摄取重试前清场旧分片与旧向量。
    #
    # 【执行流程】查该来源旧分片拿 vector_id→先删 Milvus 向量(失败即中止保留 PG 旧分片)→成功后再删 PG 分片。
    async def _clear_source(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> None:
        """重试清场:先删旧向量(失败则中止、保留旧 PG 分片),成功后再删 PG 旧分片."""
        old_chunks = await self._repo.list_chunks_by_source(
            kb_id=kb_id, source_type=source_type, source_id=source_id
        )
        old_vector_ids = [c.vector_id for c in old_chunks]
        if old_vector_ids:
            await self._store.delete_by_ids(old_vector_ids)
        await self._repo.delete_chunks_by_source(
            kb_id=kb_id, source_type=source_type, source_id=source_id
        )

    async def _cleanup_partial(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> None:
        try:
            await self._clear_source(
                kb_id=kb_id, source_type=source_type, source_id=source_id
            )
        except Exception:
            logger.warning("清理失败摄取残留失败 source=%s/%s", source_type, source_id)

    # 【RAG-104】文本条目摄取失败收尾。
    #
    # 【执行流程】截断错误消息→若已开始清场则尽力清掉残留向量/分片→把条目置 failed 并写 error_msg→记警告日志。
    async def _mark_item_failed(self, item: Any, exc: Exception, *, cleared: bool) -> None:
        message = _error_message(exc)
        item_id = int(item.id)
        kb_id = int(item.kb_id)
        if cleared:
            await self._cleanup_partial(
                kb_id=kb_id, source_type=SOURCE_TEXT, source_id=item_id
            )
        await self._repo.update_item_fields(item_id, {"status": "failed", "error_msg": message})
        logger.warning("知识条目摄取失败 item=%s: %s", item_id, message)

    # 【RAG-103】文档摄取失败收尾。
    #
    # 【执行流程】截断错误消息→若已清场则尽力清残留→文档置 failed 并写 error_msg→写 document_failed 历史→记日志。
    async def _mark_document_failed(
        self, doc: Any, exc: Exception, *, cleared: bool
    ) -> None:
        message = _error_message(exc)
        document_id = int(doc.id)
        kb_id = int(doc.kb_id)
        if cleared:
            await self._cleanup_partial(
                kb_id=kb_id, source_type=SOURCE_DOC, source_id=document_id
            )
        await self._repo.update_document_fields(
            document_id, {"status": "failed", "error_msg": message}
        )
        await self._record_event(
            kb_id=kb_id,
            action="document_failed",
            target_type="document",
            target_id=document_id,
            title=str(doc.filename),
            detail=message,
            data={
                "filename": str(doc.filename),
                "mimeType": str(doc.mime_type),
                "sizeBytes": int(doc.size_bytes),
                "status": "failed",
                "errorMsg": message,
            },
        )
        logger.warning("知识文档摄取失败 doc=%s: %s", document_id, message)
