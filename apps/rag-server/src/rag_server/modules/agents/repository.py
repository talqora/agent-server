"""Agent 与知识元数据的持久化访问(SQLAlchemy async,每个方法一个短事务)。

服务层、摄取层、检索层与应答层都通过本类访问 rag schema 内的 Agent 域表,
便于单测用内存 fake 替换(不依赖真实 Postgres)。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    Agent,
    AgentDocument,
    AgentKnowledgeChunk,
    AgentKnowledgeEvent,
    AgentKnowledgeItem,
)


class AgentRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ── Agent ──

    async def list_agents(self, owner_user_id: int) -> list[Agent]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(Agent)
                .where(Agent.owner_user_id == owner_user_id, Agent.status != "deleted")
                .order_by(Agent.id)
            )
            return list(rows)

    async def count_agents(self, owner_user_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(Agent)
                .where(Agent.owner_user_id == owner_user_id, Agent.status != "deleted")
            )
            return int(value or 0)

    async def count_knowledge(self, agent_id: int) -> int:
        """知识源数量 = 文本条目数 + 文档数(面板列表展示 knowledgeCount)。"""
        async with self._sf() as session:
            item_count = await session.scalar(
                select(func.count())
                .select_from(AgentKnowledgeItem)
                .where(AgentKnowledgeItem.agent_id == agent_id)
            )
            doc_count = await session.scalar(
                select(func.count())
                .select_from(AgentDocument)
                .where(AgentDocument.agent_id == agent_id)
            )
            return int(item_count or 0) + int(doc_count or 0)

    async def get_agent(self, agent_id: int) -> Agent | None:
        async with self._sf() as session:
            row: Agent | None = await session.scalar(select(Agent).where(Agent.id == agent_id))
            return row

    async def get_active_agent_by_biz_bot(self, biz_bot_user_id: int) -> Agent | None:
        async with self._sf() as session:
            row: Agent | None = await session.scalar(
                select(Agent).where(
                    Agent.biz_bot_user_id == biz_bot_user_id, Agent.status == "active"
                )
            )
            return row

    async def list_agents_by_status(self, status: str) -> list[Agent]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(Agent).where(Agent.status == status).order_by(Agent.id)
            )
            return list(rows)

    async def list_deleted_agents_to_clean(self) -> list[Agent]:
        """待清理的已删 Agent:status=deleted 且 cleaned_at IS NULL。"""
        async with self._sf() as session:
            rows = await session.scalars(
                select(Agent)
                .where(Agent.status == "deleted", Agent.cleaned_at.is_(None))
                .order_by(Agent.id)
            )
            return list(rows)

    async def create_agent(
        self,
        *,
        owner_user_id: int,
        name: str,
        avatar: str | None,
        description: str | None,
        instructions: str,
        status: str,
    ) -> Agent:
        async with self._sf() as session:
            agent = Agent(
                owner_user_id=owner_user_id,
                biz_bot_user_id=None,
                name=name,
                avatar=avatar,
                description=description,
                instructions=instructions,
                status=status,
            )
            session.add(agent)
            await session.commit()
            await session.refresh(agent)
            return agent

    async def update_agent_fields(self, agent_id: int, values: dict[str, Any]) -> Agent | None:
        async with self._sf() as session:
            await session.execute(
                update(Agent).where(Agent.id == agent_id).values(**values, updated_at=func.now())
            )
            await session.commit()
            row: Agent | None = await session.scalar(select(Agent).where(Agent.id == agent_id))
            return row

    # ── 知识条目 ──

    async def list_items(self, agent_id: int) -> list[AgentKnowledgeItem]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentKnowledgeItem)
                .where(AgentKnowledgeItem.agent_id == agent_id)
                .order_by(AgentKnowledgeItem.id)
            )
            return list(rows)

    async def get_item(self, item_id: int) -> AgentKnowledgeItem | None:
        async with self._sf() as session:
            row: AgentKnowledgeItem | None = await session.scalar(
                select(AgentKnowledgeItem).where(AgentKnowledgeItem.id == item_id)
            )
            return row

    async def create_item(
        self, *, agent_id: int, title: str, content: str, status: str
    ) -> AgentKnowledgeItem:
        async with self._sf() as session:
            item = AgentKnowledgeItem(
                agent_id=agent_id,
                title=title,
                content=content,
                status=status,
                error_msg=None,
            )
            session.add(item)
            await session.commit()
            await session.refresh(item)
            return item

    async def update_item_fields(
        self, item_id: int, values: dict[str, Any]
    ) -> AgentKnowledgeItem | None:
        async with self._sf() as session:
            await session.execute(
                update(AgentKnowledgeItem)
                .where(AgentKnowledgeItem.id == item_id)
                .values(**values, updated_at=func.now())
            )
            await session.commit()
            row: AgentKnowledgeItem | None = await session.scalar(
                select(AgentKnowledgeItem).where(AgentKnowledgeItem.id == item_id)
            )
            return row

    async def delete_item(self, item_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeItem).where(AgentKnowledgeItem.id == item_id)
            )
            await session.commit()

    # ── 知识文档 ──

    async def list_documents(self, agent_id: int) -> list[AgentDocument]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentDocument)
                .where(AgentDocument.agent_id == agent_id)
                .order_by(AgentDocument.id)
            )
            return list(rows)

    async def get_document(self, document_id: int) -> AgentDocument | None:
        async with self._sf() as session:
            row: AgentDocument | None = await session.scalar(
                select(AgentDocument).where(AgentDocument.id == document_id)
            )
            return row

    async def create_document(
        self,
        *,
        agent_id: int,
        filename: str,
        mime_type: str,
        size_bytes: int,
        storage_path: str,
        status: str,
    ) -> AgentDocument:
        async with self._sf() as session:
            doc = AgentDocument(
                agent_id=agent_id,
                filename=filename,
                mime_type=mime_type,
                size_bytes=size_bytes,
                storage_path=storage_path,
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
    ) -> AgentDocument | None:
        async with self._sf() as session:
            await session.execute(
                update(AgentDocument)
                .where(AgentDocument.id == document_id)
                .values(**values, updated_at=func.now())
            )
            await session.commit()
            row: AgentDocument | None = await session.scalar(
                select(AgentDocument).where(AgentDocument.id == document_id)
            )
            return row

    async def delete_document(self, document_id: int) -> None:
        async with self._sf() as session:
            await session.execute(delete(AgentDocument).where(AgentDocument.id == document_id))
            await session.commit()

    # ── 知识分片 ──

    async def list_chunks_by_source(
        self, *, agent_id: int, source_type: str, source_id: int
    ) -> list[AgentKnowledgeChunk]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentKnowledgeChunk)
                .where(
                    AgentKnowledgeChunk.agent_id == agent_id,
                    AgentKnowledgeChunk.source_type == source_type,
                    AgentKnowledgeChunk.source_id == source_id,
                )
                .order_by(AgentKnowledgeChunk.chunk_index)
            )
            return list(rows)

    async def create_chunk(
        self,
        *,
        agent_id: int,
        source_type: str,
        source_id: int,
        chunk_index: int,
        content: str,
        token_count: int,
        vector_id: str,
    ) -> int:
        async with self._sf() as session:
            chunk = AgentKnowledgeChunk(
                agent_id=agent_id,
                source_type=source_type,
                source_id=source_id,
                chunk_index=chunk_index,
                content=content,
                token_count=token_count,
                vector_id=vector_id,
            )
            session.add(chunk)
            await session.commit()
            await session.refresh(chunk)
            return int(chunk.id)

    async def delete_chunks_by_source(self, *, source_type: str, source_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeChunk).where(
                    AgentKnowledgeChunk.source_type == source_type,
                    AgentKnowledgeChunk.source_id == source_id,
                )
            )
            await session.commit()

    async def delete_chunks_by_agent(self, agent_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeChunk).where(AgentKnowledgeChunk.agent_id == agent_id)
            )
            await session.commit()

    async def delete_items_by_agent(self, agent_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeItem).where(AgentKnowledgeItem.agent_id == agent_id)
            )
            await session.commit()

    async def delete_documents_by_agent(self, agent_id: int) -> None:
        async with self._sf() as session:
            await session.execute(delete(AgentDocument).where(AgentDocument.agent_id == agent_id))
            await session.commit()

    # ── 知识变更历史 ──

    async def add_knowledge_event(
        self,
        *,
        agent_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> AgentKnowledgeEvent:
        async with self._sf() as session:
            event = AgentKnowledgeEvent(
                agent_id=agent_id,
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

    async def list_knowledge_events(
        self, agent_id: int, *, limit: int, before_id: int | None = None
    ) -> list[AgentKnowledgeEvent]:
        async with self._sf() as session:
            stmt = select(AgentKnowledgeEvent).where(AgentKnowledgeEvent.agent_id == agent_id)
            if before_id is not None:
                stmt = stmt.where(AgentKnowledgeEvent.id < before_id)
            rows = await session.scalars(
                stmt.order_by(AgentKnowledgeEvent.id.desc()).limit(limit)
            )
            return list(rows)

    async def delete_knowledge_events_by_agent(self, agent_id: int) -> None:
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeEvent).where(AgentKnowledgeEvent.agent_id == agent_id)
            )
            await session.commit()

    async def get_chunks_by_ids(
        self, *, agent_id: int, chunk_ids: list[int]
    ) -> list[AgentKnowledgeChunk]:
        """按分片 id 回查原文,强制带 agent_id 过滤(防跨 Agent 回查)。"""
        if not chunk_ids:
            return []
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentKnowledgeChunk).where(
                    AgentKnowledgeChunk.agent_id == agent_id,
                    AgentKnowledgeChunk.id.in_(chunk_ids),
                )
            )
            return list(rows)

    async def get_source_titles(self, *, source_type: str, source_ids: list[int]) -> dict[int, str]:
        """取知识源标题(条目 title / 文档 filename),供参考资料标注来源。"""
        unique_ids = sorted(set(source_ids))
        if not unique_ids:
            return {}
        async with self._sf() as session:
            titles: dict[int, str] = {}
            if source_type == "text":
                rows = await session.execute(
                    select(AgentKnowledgeItem.id, AgentKnowledgeItem.title).where(
                        AgentKnowledgeItem.id.in_(unique_ids)
                    )
                )
                titles = {int(row_id): str(title or "") for row_id, title in rows.all()}
            elif source_type == "doc":
                rows = await session.execute(
                    select(AgentDocument.id, AgentDocument.filename).where(
                        AgentDocument.id.in_(unique_ids)
                    )
                )
                titles = {int(row_id): str(filename or "") for row_id, filename in rows.all()}
            return titles
