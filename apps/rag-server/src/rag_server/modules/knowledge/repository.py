"""知识库域持久化访问(SQLAlchemy async,每个方法一个短事务).

覆盖知识库、文本条目、文档、分片、变更历史与 Agent 授权;所有写/读方法都以 kb_id/owner 为边界。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    Agent,
    AgentKnowledgeGrant,
    KnowledgeBase,
    KnowledgeBaseChunk,
    KnowledgeBaseDocument,
    KnowledgeBaseEvent,
    KnowledgeBaseItem,
)


class KnowledgeBaseRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ── 知识库 ──

    async def list_bases(self, owner_user_id: int) -> list[KnowledgeBase]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBase)
                .where(KnowledgeBase.owner_user_id == owner_user_id)
                .order_by(KnowledgeBase.id)
            )
            return list(rows)

    async def count_bases(self, owner_user_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(KnowledgeBase)
                .where(KnowledgeBase.owner_user_id == owner_user_id)
            )
            return int(value or 0)

    async def get_base(self, kb_id: int) -> KnowledgeBase | None:
        async with self._sf() as session:
            row: KnowledgeBase | None = await session.scalar(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
            )
            return row

    async def create_base(
        self, *, owner_user_id: int, name: str, description: str
    ) -> KnowledgeBase:
        async with self._sf() as session:
            kb = KnowledgeBase(
                owner_user_id=owner_user_id, name=name, description=description
            )
            session.add(kb)
            await session.commit()
            await session.refresh(kb)
            return kb

    async def update_base_fields(
        self, kb_id: int, values: dict[str, Any]
    ) -> KnowledgeBase | None:
        async with self._sf() as session:
            await session.execute(
                update(KnowledgeBase)
                .where(KnowledgeBase.id == kb_id)
                .values(**values, updated_at=func.now())
            )
            await session.commit()
            row: KnowledgeBase | None = await session.scalar(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_id)
            )
            return row

    async def delete_base(self, kb_id: int) -> None:
        async with self._sf() as session:
            await session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == kb_id))
            await session.commit()

    async def count_items(self, kb_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(KnowledgeBaseItem)
                .where(KnowledgeBaseItem.kb_id == kb_id)
            )
            return int(value or 0)

    async def count_documents(self, kb_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(KnowledgeBaseDocument)
                .where(KnowledgeBaseDocument.kb_id == kb_id)
            )
            return int(value or 0)

    async def count_chunks(self, kb_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(KnowledgeBaseChunk)
                .where(KnowledgeBaseChunk.kb_id == kb_id)
            )
            return int(value or 0)

    async def list_owned_kb_ids(
        self, owner_user_id: int, kb_ids: Sequence[int] | None = None
    ) -> list[int]:
        """返回当前用户拥有的 kb_id(可按候选集合过滤),用于授权解析与检索前校验."""
        async with self._sf() as session:
            stmt = select(KnowledgeBase.id).where(
                KnowledgeBase.owner_user_id == owner_user_id
            )
            if kb_ids is not None:
                candidates = sorted({int(k) for k in kb_ids if int(k) > 0})
                if not candidates:
                    return []
                stmt = stmt.where(KnowledgeBase.id.in_(candidates))
            rows = await session.scalars(stmt.order_by(KnowledgeBase.id))
            return [int(x) for x in rows]

    # ── 文本条目 ──

    async def list_items(self, kb_id: int) -> list[KnowledgeBaseItem]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBaseItem)
                .where(KnowledgeBaseItem.kb_id == kb_id)
                .order_by(KnowledgeBaseItem.id.desc())
            )
            return list(rows)

    async def get_item(self, item_id: int) -> KnowledgeBaseItem | None:
        async with self._sf() as session:
            row: KnowledgeBaseItem | None = await session.scalar(
                select(KnowledgeBaseItem).where(KnowledgeBaseItem.id == item_id)
            )
            return row

    async def create_item(
        self, *, kb_id: int, title: str, content: str, status: str
    ) -> KnowledgeBaseItem:
        async with self._sf() as session:
            item = KnowledgeBaseItem(
                kb_id=kb_id, title=title, content=content, status=status, error_msg=None
            )
            session.add(item)
            await session.commit()
            await session.refresh(item)
            return item

    async def update_item_fields(
        self, item_id: int, values: dict[str, Any]
    ) -> KnowledgeBaseItem | None:
        async with self._sf() as session:
            await session.execute(
                update(KnowledgeBaseItem)
                .where(KnowledgeBaseItem.id == item_id)
                .values(**values, updated_at=func.now())
            )
            await session.commit()
            row: KnowledgeBaseItem | None = await session.scalar(
                select(KnowledgeBaseItem).where(KnowledgeBaseItem.id == item_id)
            )
            return row

    async def delete_item(self, item_id: int) -> None:
        async with self._sf() as session:
            await session.execute(delete(KnowledgeBaseItem).where(KnowledgeBaseItem.id == item_id))
            await session.commit()

    # ── 文档 ──

    async def list_documents(self, kb_id: int) -> list[KnowledgeBaseDocument]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBaseDocument)
                .where(KnowledgeBaseDocument.kb_id == kb_id)
                .order_by(KnowledgeBaseDocument.id.desc())
            )
            return list(rows)

    async def get_document(self, document_id: int) -> KnowledgeBaseDocument | None:
        async with self._sf() as session:
            row: KnowledgeBaseDocument | None = await session.scalar(
                select(KnowledgeBaseDocument).where(KnowledgeBaseDocument.id == document_id)
            )
            return row

    async def create_document(
        self,
        *,
        kb_id: int,
        filename: str,
        mime_type: str,
        size_bytes: int,
        object_key: str,
        status: str,
    ) -> KnowledgeBaseDocument:
        async with self._sf() as session:
            doc = KnowledgeBaseDocument(
                kb_id=kb_id,
                filename=filename,
                mime_type=mime_type,
                size_bytes=size_bytes,
                object_key=object_key,
                status=status,
                error_msg=None,
                chunk_count=0,
            )
            session.add(doc)
            await session.commit()
            await session.refresh(doc)
            return doc

    async def update_document_fields(
        self, document_id: int, values: dict[str, Any]
    ) -> KnowledgeBaseDocument | None:
        async with self._sf() as session:
            await session.execute(
                update(KnowledgeBaseDocument)
                .where(KnowledgeBaseDocument.id == document_id)
                .values(**values, updated_at=func.now())
            )
            await session.commit()
            row: KnowledgeBaseDocument | None = await session.scalar(
                select(KnowledgeBaseDocument).where(KnowledgeBaseDocument.id == document_id)
            )
            return row

    async def delete_document(self, document_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(KnowledgeBaseDocument).where(KnowledgeBaseDocument.id == document_id)
            )
            await session.commit()

    # ── 分片 ──

    async def list_chunks_by_source(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> list[KnowledgeBaseChunk]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBaseChunk)
                .where(
                    KnowledgeBaseChunk.kb_id == kb_id,
                    KnowledgeBaseChunk.source_type == source_type,
                    KnowledgeBaseChunk.source_id == source_id,
                )
                .order_by(KnowledgeBaseChunk.chunk_index)
            )
            return list(rows)

    async def create_chunk(
        self,
        *,
        kb_id: int,
        source_type: str,
        source_id: int,
        chunk_index: int,
        content: str,
        token_count: int,
        vector_id: str,
        doc_id: str | None = None,
        search_text: str | None = None,
        title: str | None = None,
        section_path: str | None = None,
        chunk_type: str | None = None,
        parent_chunk_id: int | None = None,
        page_start: int | None = None,
        page_end: int | None = None,
        content_hash: str | None = None,
        parser_version: str | None = None,
        chunker_version: str | None = None,
    ) -> KnowledgeBaseChunk:
        async with self._sf() as session:
            chunk = KnowledgeBaseChunk(
                kb_id=kb_id,
                source_type=source_type,
                source_id=source_id,
                chunk_index=chunk_index,
                content=content,
                token_count=token_count,
                vector_id=vector_id,
                doc_id=doc_id,
                search_text=search_text,
                title=title,
                section_path=section_path,
                chunk_type=chunk_type,
                parent_chunk_id=parent_chunk_id,
                page_start=page_start,
                page_end=page_end,
                content_hash=content_hash,
                parser_version=parser_version,
                chunker_version=chunker_version,
            )
            session.add(chunk)
            await session.commit()
            await session.refresh(chunk)
            return chunk

    async def get_chunks_by_ids(
        self, *, kb_ids: Sequence[int], chunk_ids: Sequence[int]
    ) -> list[KnowledgeBaseChunk]:
        if not kb_ids or not chunk_ids:
            return []
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBaseChunk).where(
                    KnowledgeBaseChunk.kb_id.in_(list(kb_ids)),
                    KnowledgeBaseChunk.id.in_(list(chunk_ids)),
                )
            )
            return list(rows)

    async def delete_chunks_by_source(
        self, *, kb_id: int, source_type: str, source_id: int
    ) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(KnowledgeBaseChunk).where(
                    KnowledgeBaseChunk.kb_id == kb_id,
                    KnowledgeBaseChunk.source_type == source_type,
                    KnowledgeBaseChunk.source_id == source_id,
                )
            )
            await session.commit()

    async def get_kb_names(self, kb_ids: Sequence[int]) -> dict[int, str]:
        if not kb_ids:
            return {}
        async with self._sf() as session:
            rows = await session.execute(
                select(KnowledgeBase.id, KnowledgeBase.name).where(
                    KnowledgeBase.id.in_(list(kb_ids))
                )
            )
            return {int(row[0]): str(row[1]) for row in rows}

    async def get_source_titles(
        self, *, kb_ids: Sequence[int], source_type: str, source_ids: Sequence[int]
    ) -> dict[int, str]:
        if not kb_ids or not source_ids:
            return {}
        async with self._sf() as session:
            if source_type == "text":
                rows = await session.execute(
                    select(KnowledgeBaseItem.id, KnowledgeBaseItem.title).where(
                        KnowledgeBaseItem.kb_id.in_(list(kb_ids)),
                        KnowledgeBaseItem.id.in_(list(source_ids)),
                    )
                )
            else:
                rows = await session.execute(
                    select(KnowledgeBaseDocument.id, KnowledgeBaseDocument.filename).where(
                        KnowledgeBaseDocument.kb_id.in_(list(kb_ids)),
                        KnowledgeBaseDocument.id.in_(list(source_ids)),
                    )
                )
            return {int(row[0]): str(row[1] or "") for row in rows}

    # ── 变更历史 ──

    async def add_event(
        self,
        *,
        kb_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> KnowledgeBaseEvent:
        async with self._sf() as session:
            event = KnowledgeBaseEvent(
                kb_id=kb_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                title=title[:160],
                detail=detail,
                data=data or {},
            )
            session.add(event)
            await session.commit()
            await session.refresh(event)
            return event

    async def list_events(
        self, kb_id: int, *, limit: int, before_id: int | None = None
    ) -> list[KnowledgeBaseEvent]:
        async with self._sf() as session:
            stmt = select(KnowledgeBaseEvent).where(KnowledgeBaseEvent.kb_id == kb_id)
            if before_id is not None:
                stmt = stmt.where(KnowledgeBaseEvent.id < before_id)
            rows = await session.scalars(
                stmt.order_by(KnowledgeBaseEvent.id.desc()).limit(limit)
            )
            return list(rows)

    # ── Agent 知识库授权 ──

    async def list_agent_grants(
        self, *, owner_user_id: int, agent_id: int
    ) -> list[tuple[KnowledgeBase, str]]:
        """返回该 Agent 的授权知识库 + permission(同 owner + 非 deleted Agent 约束)."""
        async with self._sf() as session:
            rows = await session.execute(
                select(KnowledgeBase, AgentKnowledgeGrant.permission)
                .join(AgentKnowledgeGrant, AgentKnowledgeGrant.kb_id == KnowledgeBase.id)
                .join(Agent, Agent.id == AgentKnowledgeGrant.agent_id)
                .where(
                    AgentKnowledgeGrant.agent_id == agent_id,
                    Agent.owner_user_id == owner_user_id,
                    Agent.status != "deleted",
                    KnowledgeBase.owner_user_id == owner_user_id,
                )
                .order_by(KnowledgeBase.id)
            )
            return [(row[0], str(row[1])) for row in rows]

    async def get_agent_authorized_kb_ids(
        self, *, agent_id: int, owner_user_id: int
    ) -> list[int]:
        """授权检索范围:Agent 非 deleted + 同 owner KnowledgeBase + permission=query."""
        async with self._sf() as session:
            rows = await session.scalars(
                select(KnowledgeBase.id)
                .join(AgentKnowledgeGrant, AgentKnowledgeGrant.kb_id == KnowledgeBase.id)
                .join(Agent, Agent.id == AgentKnowledgeGrant.agent_id)
                .where(
                    AgentKnowledgeGrant.agent_id == agent_id,
                    AgentKnowledgeGrant.permission == "query",
                    Agent.owner_user_id == owner_user_id,
                    Agent.status != "deleted",
                    KnowledgeBase.owner_user_id == owner_user_id,
                )
                .order_by(KnowledgeBase.id)
            )
            return [int(x) for x in rows]

    async def replace_agent_grants(
        self,
        *,
        owner_user_id: int,
        agent_id: int,
        kb_ids: Sequence[int],
        permission: str = "query",
    ) -> bool:
        """整体替换 Agent 授权;Agent/全部 KB 必须同 owner 且 Agent 非 deleted."""
        unique_kbs = sorted({int(k) for k in kb_ids if int(k) > 0})
        async with self._sf() as session:
            agent_id_ok = await session.scalar(
                select(Agent.id).where(
                    Agent.id == agent_id,
                    Agent.owner_user_id == owner_user_id,
                    Agent.status != "deleted",
                )
            )
            if agent_id_ok is None:
                return False
            if unique_kbs:
                owned = {
                    int(x)
                    for x in await session.scalars(
                        select(KnowledgeBase.id).where(
                            KnowledgeBase.owner_user_id == owner_user_id,
                            KnowledgeBase.id.in_(unique_kbs),
                        )
                    )
                }
                if owned != set(unique_kbs):
                    return False
            await session.execute(
                delete(AgentKnowledgeGrant).where(AgentKnowledgeGrant.agent_id == agent_id)
            )
            for kb_id in unique_kbs:
                session.add(
                    AgentKnowledgeGrant(
                        agent_id=agent_id, kb_id=kb_id, permission=permission
                    )
                )
            await session.commit()
            return True
