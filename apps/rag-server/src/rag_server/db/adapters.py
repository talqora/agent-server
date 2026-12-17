"""持久化适配器:把 agent-core 的 UserStore 端口落到 rag schema。

端口定义见 agent-core(federated.UserStore);每方法一个短事务(不跨 await 持锁)。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import User


class SqlAlchemyUserStore:
    """UserStore 端口实现(联邦身份零接触建号 / 本地 id → biz subject 反查)。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def find_by_issuer_subject(self, issuer: str, subject: str) -> int | None:
        async with self._sf() as session:
            value = await session.scalar(
                select(User.id).where(User.issuer == issuer, User.subject == subject)
            )
            return int(value) if value is not None else None

    async def find_subject_by_id(self, user_id: int) -> str | None:
        """本地用户 id → 外部 IdP subject(biz 用户 id)。非联合用户(本地注册)返回 None。"""
        async with self._sf() as session:
            value = await session.scalar(
                select(User.subject).where(User.id == user_id, User.subject.is_not(None))
            )
            return str(value) if value is not None else None

    async def create_federated_user(
        self,
        *,
        issuer: str,
        subject: str,
        username: str,
        display_name: str,
        role_code: str,
    ) -> int:
        async with self._sf() as session:
            user = User(
                username=username,
                # 联合用户从不走本地密码登录:空哈希作"无本地密码"哨兵
                password_hash="",
                display_name=display_name,
                role_code=role_code,
                issuer=issuer,
                subject=subject,
            )
            session.add(user)
            await session.commit()
            return user.id
