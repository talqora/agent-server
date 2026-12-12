"""biz 桥接的持久化服务:事件幂等落库 + bot 登记 upsert(纯 CRUD,无编排)。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import AgentBot, InboundEvent


class InboundEventService:
    """事件 webhook 的幂等落库(INSERT ... ON CONFLICT DO NOTHING)。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def record_event(
        self,
        *,
        server_msg_id: int,
        event_type: str,
        payload: dict[str, Any],
    ) -> tuple[int, bool]:
        """落库一条事件,返回 (event_id, created)。

        created=False 表示唯一键 (server_msg_id, event_type) 已存在(webhook
        重复投递)——调用方据此决定是否入队。ON CONFLICT 由数据库保证并发下也幂等。
        """
        async with self._sf() as session:
            stmt = (
                pg_insert(InboundEvent)
                .values(server_msg_id=server_msg_id, event_type=event_type, payload=payload)
                .on_conflict_do_nothing(constraint="uq_inbound_events_dedup")
                .returning(InboundEvent.id)
            )
            event_id = (await session.execute(stmt)).scalar_one_or_none()
            if event_id is None:
                # 唯一键冲突:取既有行 id(本次无写入,提交保持会话整洁)
                existing_id = await session.scalar(
                    select(InboundEvent.id).where(
                        InboundEvent.server_msg_id == server_msg_id,
                        InboundEvent.event_type == event_type,
                    )
                )
                await session.commit()
                if existing_id is None:  # 理论不可达:唯一键命中必有行
                    raise RuntimeError("inbound_event 幂等查询异常")
                return int(existing_id), False
            await session.commit()
            return int(event_id), True


class BotRegistryService:
    """群化身登记簿:按 bot_user_id upsert agent_bots(enabled 取 biz 推送值)。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def upsert(
        self,
        *,
        bot_user_id: int,
        group_id: int,
        owner_user_id: int,
        enabled: bool,
    ) -> None:
        """按 bot_user_id upsert:biz 开启/停用群助手都会推最新状态过来。"""
        async with self._sf() as session:
            stmt = pg_insert(AgentBot).values(
                bot_user_id=bot_user_id,
                group_id=group_id,
                owner_user_id=owner_user_id,
                enabled=enabled,
            )
            stmt = stmt.on_conflict_do_update(
                constraint="uq_agent_bots_bot_user_id",
                set_={
                    "group_id": stmt.excluded.group_id,
                    "owner_user_id": stmt.excluded.owner_user_id,
                    "enabled": stmt.excluded.enabled,
                    "updated_at": func.now(),
                },
            )
            await session.execute(stmt)
            await session.commit()
