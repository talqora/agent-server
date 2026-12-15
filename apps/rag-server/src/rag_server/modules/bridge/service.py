"""biz 桥接的持久化服务:事件幂等落库(纯 CRUD,无编排)。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import InboundEvent


class InboundEventService:
    """事件 webhook 的幂等落库(INSERT ... ON CONFLICT DO NOTHING)。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # 【RAG-09】用数据库唯一键幂等落库一条 biz 事件,并告知调用方是否本次新建。
    #
    # 【执行流程】在短会话里发 INSERT ... ON CONFLICT(server_msg_id, event_type) DO NOTHING RETURNING id:
    # 插入成功拿到新 event_id 并提交,返回 (event_id, True);若唯一键冲突返回 None,再按两列查既有行 id 提交,
    # 返回 (既有 id, False)——冲突判断由数据库唯一约束保证,并发重复投递也只会有一次 True。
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
