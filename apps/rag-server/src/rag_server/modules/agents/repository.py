"""Agent 定义持久化访问(知识库内容与授权由 knowledge 域仓储负责)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import Agent, AgentKnowledgeGrant


class AgentRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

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

    async def count_knowledge_base_grants(self, agent_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(AgentKnowledgeGrant)
                .where(AgentKnowledgeGrant.agent_id == agent_id)
            )
            return int(value or 0)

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

    async def delete_knowledge_grants(self, agent_id: int) -> None:
        """软删 Agent 时显式清空其知识库授权(DB FK 级联只在物理删行时触发)."""
        async with self._sf() as session:
            await session.execute(
                delete(AgentKnowledgeGrant).where(AgentKnowledgeGrant.agent_id == agent_id)
            )
            await session.commit()
