"""Agent 知识摄取:切分 → embedding → 双写(PG 分片 + Milvus 向量)。

- 文本条目:在 HTTP 请求内同步执行(内容 ≤ 8000 字,失败置 failed 可 PUT 重试);
- 文档:worker 消费 agent_knowledge_ingest 作业后执行(状态直接看 AgentDocument 行)。

双写顺序:先写 PG 分片拿 chunk_id → upsert Milvus(payload 带 chunk_id);
重试幂等靠开写前清掉该 source 的旧分片与旧向量。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_core.llm import LlmClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.modules.agents.knowledge_store import AgentKnowledgeStore, KnowledgePoint
from rag_server.modules.agents.parser import parse_to_text
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.splitter import SplitOptions, estimate_tokens, split_text
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.ingestion")

SOURCE_TEXT = "text"
SOURCE_DOC = "doc"


def _error_message(exc: Exception) -> str:
    return (str(exc) or exc.__class__.__name__)[:1000]


class AgentKnowledgeIngestion:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        repo: AgentRepository | None = None,
        llm: LlmClient,
        store: AgentKnowledgeStore,
        settings: Settings,
    ) -> None:
        if repo is None and session_factory is None:
            raise ValueError("repo 或 session_factory 至少提供一个")
        self._repo = repo if repo is not None else AgentRepository(session_factory)  # type: ignore[arg-type]
        self._llm = llm
        self._store = store
        self._settings = settings

    async def _record_event(
        self,
        *,
        agent_id: int,
        action: str,
        target_type: str,
        target_id: int,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        try:
            await self._repo.add_knowledge_event(
                agent_id=agent_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                title=title,
                detail=detail,
                data=data,
            )
        except Exception:
            logger.warning(
                "记录知识文档历史失败 agent=%s action=%s doc=%s",
                agent_id,
                action,
                target_id,
                exc_info=True,
            )

    # 【RAG-30】切分一条文本知识条目,清旧数据后双写 PG 分片与 Milvus 向量。
    #
    # 【执行流程】先查条目(不存在抛错),置 pending 清 error_msg;按配置的 chunk_size/chunk_overlap 递归切分
    # (切不出内容抛错);然后 _clear_source 清掉该条目旧分片与旧向量(重试幂等);再 _write_source 分批 embedding
    # 并双写;全部成功置 ready;任一步失败调 _mark_item_failed 置 failed 记 error_msg(若已清场还清掉半成品)后重抛。
    async def ingest_item(self, item_id: int) -> None:
        """切分并写入一条文本知识条目(成功 ready,失败 failed + error_msg)。"""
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
                agent_id=item.agent_id, source_type=SOURCE_TEXT, source_id=item_id
            )
            cleared = True
            await self._write_source(
                agent_id=item.agent_id,
                source_type=SOURCE_TEXT,
                source_id=item_id,
                texts=texts,
            )
            await self._repo.update_item_fields(item_id, {"status": "ready", "error_msg": None})
            logger.info("知识条目摄取完成 item=%s chunks=%d", item_id, len(texts))
        except Exception as exc:
            await self._mark_item_failed(item, exc, cleared=cleared)
            raise

    # 【RAG-33】解析文档→切分→清场→双写,并更新文档状态与分片数。
    #
    # 【执行流程】先查文档,置 processing 清 error_msg;用 asyncio.to_thread 读文件并调 parse_to_text 提取纯文本
    # (PDF/docx 解析是 CPU 活,放线程池不阻塞事件循环),再按 chunk_size 切分(切不出文本抛错);
    # 然后 _clear_source 清旧数据、_write_source 双写;成功置 ready 并写 chunk_count;失败若已清场先清半成品,
    # 再把文档置 failed 记错误信息并重抛。
    async def ingest_document(self, document_id: int) -> None:
        """解析文档 → 切分 → embedding → 双写;更新 AgentDocument 状态与 chunk_count。"""
        doc = await self._repo.get_document(document_id)
        if doc is None:
            raise RuntimeError(f"知识文档不存在: {document_id}")
        cleared = False
        try:
            await self._repo.update_document_fields(
                document_id, {"status": "processing", "error_msg": None}
            )
            raw = await asyncio.to_thread(Path(doc.storage_path).read_bytes)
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
                agent_id=doc.agent_id, source_type=SOURCE_DOC, source_id=document_id
            )
            cleared = True
            await self._write_source(
                agent_id=doc.agent_id,
                source_type=SOURCE_DOC,
                source_id=document_id,
                texts=texts,
            )
            await self._repo.update_document_fields(
                document_id,
                {"status": "ready", "error_msg": None, "chunk_count": len(texts)},
            )
            await self._record_event(
                agent_id=int(doc.agent_id),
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
            logger.info("知识文档摄取完成 doc=%s chunks=%d", document_id, len(texts))
        except Exception as exc:
            message = _error_message(exc)
            if cleared:
                await self._cleanup_partial(
                    agent_id=doc.agent_id, source_type=SOURCE_DOC, source_id=document_id
                )
            await self._repo.update_document_fields(
                document_id, {"status": "failed", "error_msg": message}
            )
            await self._record_event(
                agent_id=int(doc.agent_id),
                action="document_failed",
                target_type="document",
                target_id=int(document_id),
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
            raise

    # 【RAG-35】分批把文本转向量,先写 PG 分片拿 chunk_id,再把向量 upsert 到 Milvus。
    #
    # 【执行流程】按 embed_batch 分批(每批≤10 条)调 LLM embed;逐条生成 uuid4 当向量主键,先 create_chunk 写
    # PG 分片拿到自增 chunk_id,组装 KnowledgePoint 把 chunk_id 带进向量负载;一批写完后调 store.upsert_chunks
    # 写入 Milvus——先 PG 后向量,保证检索命中后一定能回查到 PG 原文。
    async def _write_source(
        self, *, agent_id: int, source_type: str, source_id: int, texts: list[str]
    ) -> None:
        """分批 embedding + 双写(PG 分片拿 chunk_id → Milvus upsert)。"""
        batch_size = max(1, self._settings.embed_batch)
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            vectors = await self._llm.embed(batch)
            points: list[KnowledgePoint] = []
            for offset, (content, vector) in enumerate(zip(batch, vectors, strict=True)):
                chunk_index = start + offset
                point_id = str(uuid4())
                chunk_id = await self._repo.create_chunk(
                    agent_id=agent_id,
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
                        agent_id=agent_id,
                        chunk_id=chunk_id,
                        chunk_index=chunk_index,
                    )
                )
            await self._store.upsert_chunks(points)

    # 【RAG-34】摄取/重试前清场:先删旧向量,成功后再删 PG 旧分片。
    #
    # 【执行流程】按 agent_id+source_type+source_id 查旧分片,取出 vector_id 列表;有旧向量就先调
    # store.delete_by_ids 删 Milvus——这一步失败会直接抛出,旧的 PG 分片保持完整,交给下次重试;
    # 删向量成功后再 delete_chunks_by_source 删 PG 分片,保证库里不留指向已删向量的悬空分片。
    async def _clear_source(self, *, agent_id: int, source_type: str, source_id: int) -> None:
        """重试清场:先删旧向量(失败则中止、保留旧 PG 分片),成功后再删 PG 旧分片。"""
        old_chunks = await self._repo.list_chunks_by_source(
            agent_id=agent_id, source_type=source_type, source_id=source_id
        )
        old_vector_ids = [c.vector_id for c in old_chunks]
        if old_vector_ids:
            await self._store.delete_by_ids(old_vector_ids)
        await self._repo.delete_chunks_by_source(source_type=source_type, source_id=source_id)

    async def _cleanup_partial(self, *, agent_id: int, source_type: str, source_id: int) -> None:
        try:
            await self._clear_source(
                agent_id=agent_id, source_type=source_type, source_id=source_id
            )
        except Exception:
            logger.warning("清理失败摄取残留失败 source=%s/%s", source_type, source_id)

    async def _mark_item_failed(self, item: Any, exc: Exception, *, cleared: bool) -> None:
        message = _error_message(exc)
        item_id = int(item.id)
        agent_id = int(item.agent_id)
        if cleared:
            # 清场已成功 → 清理本次失败可能写下的半成品分片/向量;
            # 若清场本身失败(旧数据保持完整),不能动旧 PG 分片,交给下次重试重清。
            await self._cleanup_partial(
                agent_id=agent_id, source_type=SOURCE_TEXT, source_id=item_id
            )
        await self._repo.update_item_fields(item_id, {"status": "failed", "error_msg": message})
