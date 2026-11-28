"""作品会话存取:GameSession / GameMessage 的短事务操作(多轮交互的数据底座)。

- 规格即状态:latest_spec 是多轮修改的演化锚点(每轮成功后覆盖);
- 失败安全:修改轮失败不更新 current_run_id → 旧产物保留。
"""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from game_server.db.models import GameMessage, GameSession, Run


class SqlAlchemyGameSessionStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def create_session(self, *, user_id: int, title: str) -> GameSession:
        async with self._sf() as session:
            row = GameSession(user_id=user_id, title=title)
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def get_session(self, session_id: int) -> GameSession | None:
        async with self._sf() as session:
            row: GameSession | None = await session.scalar(
                select(GameSession).where(GameSession.id == session_id)
            )
            return row

    async def list_sessions(self, user_id: int, *, limit: int = 50) -> list[GameSession]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(GameSession)
                .where(GameSession.user_id == user_id)
                .order_by(GameSession.updated_at.desc())
                .limit(limit)
            )
            return list(rows)

    async def append_message(
        self, session_id: int, *, role: str, content: str, run_id: str | None = None
    ) -> None:
        async with self._sf() as session:
            session.add(
                GameMessage(session_id=session_id, role=role, content=content, run_id=run_id)
            )
            await session.commit()

    async def list_messages(self, session_id: int) -> list[GameMessage]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(GameMessage)
                .where(GameMessage.session_id == session_id)
                .order_by(GameMessage.id)
            )
            return list(rows)

    async def update_after_run(
        self,
        session_id: int,
        *,
        latest_spec: dict[str, Any],
        current_run_id: str,
        title: str | None = None,
    ) -> None:
        """一轮成功后的状态推进:当前规格 + 最新 run(多轮演化的落点)。"""
        values: dict[str, Any] = {"latest_spec": latest_spec, "current_run_id": current_run_id}
        if title is not None:
            values["title"] = title
        async with self._sf() as session:
            await session.execute(
                update(GameSession).where(GameSession.id == session_id).values(**values)
            )
            await session.commit()

    async def get_session_id_of_run(self, run_id: str) -> int | None:
        async with self._sf() as session:
            value = await session.scalar(select(Run.game_session_id).where(Run.run_id == run_id))
            return int(value) if value is not None else None

    async def get_active_run_id(self, session_id: int) -> str | None:
        """该会话进行中的 run(queued/running),按创建时间取最新。

        current_run_id 只在 run 成功后写入(产物锚点):首轮生成中它还是空,
        多轮修改中它指向上一轮旧产物——所以"正在生成"必须从 runs 表按状态
        动态查(前端凭它在刷新/切会话后续播事件流,恢复生成中状态)。
        """
        async with self._sf() as session:
            value = await session.scalar(
                select(Run.run_id)
                .where(
                    Run.game_session_id == session_id,
                    Run.status.in_(("queued", "running")),
                )
                .order_by(Run.created_at.desc())
                .limit(1)
            )
            return value

    # ── 分享令牌(公开试玩链接凭据)────────────────────────────────────
    async def get_or_create_share_token(self, session_id: int) -> str:
        """取会话的分享令牌,没有则生成一个落库(幂等:同一会话令牌稳定)。

        令牌用 secrets.token_urlsafe(24)(192 bit 熵),不可枚举;
        公开链接只暴露 token,不携带任何用户凭据。
        """
        async with self._sf() as session:
            row = await session.scalar(select(GameSession).where(GameSession.id == session_id))
            if row is None:
                raise ValueError(f"会话不存在: {session_id}")
            if row.share_token:
                return row.share_token
            token = secrets.token_urlsafe(24)
            row.share_token = token
            await session.commit()
            return token

    async def revoke_share_token(self, session_id: int) -> None:
        """撤销分享:清空令牌,旧链接立即失效。"""
        async with self._sf() as session:
            row = await session.scalar(select(GameSession).where(GameSession.id == session_id))
            if row is not None:
                row.share_token = None
                await session.commit()

    async def get_session_by_share_token(self, token: str) -> GameSession | None:
        """按分享令牌取会话(公开端点用,不校验归属)。"""
        async with self._sf() as session:
            return await session.scalar(select(GameSession).where(GameSession.share_token == token))
