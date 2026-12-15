"""会话与消息的持久化层(纯 CRUD,无 LLM/检索逻辑)。

所有读写都按 user_id 做归属校验——多租户隔离不能只靠检索过滤,会话/消息本身
也必须按 user 限定(与 Node 版一致)。
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import Conversation
from rag_server.errors import NotFoundError


class ConversationsService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # 【RAG-35】会话的其余增删查:create 落新会话、list 取本人列表、get 带消息、delete 删会话。
    #
    # 【执行流程】create 用 title or "新对话" 插入并 refresh 拿自增 id,供前端立刻跳转;
    # list 只查本人、按 updated_at 倒序(最近有动静的排前);get 额外 selectin 预加载消息
    # (一次额外查询代替逐条懒加载);delete 先复用 ensure_owned 做归属校验再按 id 删。
    # 这些方法一律带 user_id 条件 —— 会话行本身也必须做多租户隔离,不能只靠检索过滤。
    async def create(self, user_id: int, title: str | None) -> Conversation:
        async with self._sf() as session:
            conv = Conversation(user_id=user_id, title=title or "新对话")
            session.add(conv)
            await session.commit()
            await session.refresh(conv)
            return conv

    async def list(self, user_id: int) -> list[Conversation]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(Conversation)
                .where(Conversation.user_id == user_id)
                .order_by(Conversation.updated_at.desc())
            )
            return list(rows)

    async def get(self, user_id: int, conversation_id: int) -> Conversation:
        """取会话 + 全量消息(selectin 预加载,按时间升序),含归属校验。"""
        async with self._sf() as session:
            conv = await session.scalar(
                select(Conversation).where(Conversation.id == conversation_id)
            )
            if conv is None or conv.user_id != user_id:
                raise NotFoundError("会话不存在或无权访问")
            return conv

    # 【RAG-07】按 id 取会话并校验归属,不属于本人一律当成"不存在"抛出。
    #
    # 【执行流程】开 session 按 id 查 Conversation,查不到或 user_id 不匹配都抛
    # NotFoundError(统一 404,不透露"存在但不属于你");返回的是只含会话本身的对象、
    # 不预加载消息,所以在统一入口和 ChatService 开始生成前做一次很便宜的前置校验,
    # 让后续落库/检索不会作用在别人的会话上。
    async def ensure_owned(self, user_id: int, conversation_id: int) -> Conversation:
        """仅校验归属并返回会话本身(不拉消息),供 ChatService / 路由预检用。"""
        async with self._sf() as session:
            conv = await session.scalar(
                select(Conversation).where(Conversation.id == conversation_id)
            )
            if conv is None or conv.user_id != user_id:
                raise NotFoundError("会话不存在或无权访问")
            return conv

    async def delete(self, user_id: int, conversation_id: int) -> None:
        conv = await self.ensure_owned(user_id, conversation_id)
        async with self._sf() as session:
            await session.execute(delete(Conversation).where(Conversation.id == conv.id))
            await session.commit()
