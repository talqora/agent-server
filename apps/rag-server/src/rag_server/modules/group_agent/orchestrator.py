"""群化身应答编排(需求 2,方案 §3.3/§4.2)。

worker 侧消费 `group_mention` 事件后的链路:
校验 bot 登记(enabled)→ 每群限流 → 拉本群最近 N 条 → 拼 prompt(防注入)→
LLM 生成 → 轻量校验 → 以 bot 身份回复(幂等 clientMsgId)。

失败模型:单条 bot 的处理异常只记日志并继续(worker 统一把事件标 processed,
事件是叫醒信号,重投只会空转;clientMsgId 幂等兜底防重复回复)。
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import AgentBot
from rag_server.modules.group_agent.prompts import build_messages
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.group_agent")


class BizBridge(Protocol):
    """编排层依赖的 biz 出站能力(由 CoreContext.biz_client 鸭子满足)。

    用 Protocol 而不是直接 import bridge 模块:模块边界纪律——编排层只依赖
    注入的能力,不依赖具体客户端实现。
    """

    async def pull_messages_bot(
        self, conversation_id: str, limit: int, before_seq: int, bot_user_id: int
    ) -> dict[str, Any]: ...

    async def send_message_bot(
        self,
        bot_user_id: int,
        conversation_id: str,
        client_msg_id: str,
        content: str,
        msg_type: str = "text",
        mentions: list[Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class GroupRateLimiter:
    """每群滑动窗口限流(进程内;方案 §4.2「每分钟最多 N 次应答」防刷屏)。

    单事件循环内的纯内存操作,无需加锁;多 worker 副本时限额会被放大 N 倍,
    生产多副本场景需换 Redis 计数(方案 S6 护栏阶段收口)。
    """

    def __init__(self, per_min: int) -> None:
        self._per_min = max(1, per_min)
        self._hits: dict[int, deque[float]] = {}

    def allow(self, group_id: int) -> bool:
        now = time.monotonic()
        q = self._hits.setdefault(group_id, deque())
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self._per_min:
            return False
        q.append(now)
        return True


class GroupAgentOrchestrator:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        biz: BizBridge,
        settings: Settings,
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._biz = biz
        self._settings = settings
        self._limiter = GroupRateLimiter(settings.group_agent_rate_limit_per_min)

    async def handle_group_mention(self, payload: dict[str, Any]) -> None:
        """处理一条 group_mention 事件(可能带多个被 @ 的 bot,逐个应答)。"""
        bot_ids = payload.get("botUserIds") or []
        conv_id = payload.get("conversationId")
        server_msg_id = payload.get("serverMsgId")
        asker_id = payload.get("senderId")
        if not bot_ids or not conv_id or server_msg_id is None:
            logger.warning("group_mention 事件字段缺失,跳过: %s", payload)
            return
        for bot_id in bot_ids:
            try:
                await self._reply_one(int(bot_id), str(conv_id), int(server_msg_id), asker_id)
            except Exception:
                logger.exception("群助手应答失败 bot=%s conv=%s", bot_id, conv_id)

    async def _find_enabled_bot(self, bot_user_id: int) -> AgentBot | None:
        async with self._sf() as session:
            return await session.scalar(
                select(AgentBot).where(
                    AgentBot.bot_user_id == bot_user_id, AgentBot.enabled.is_(True)
                )
            )

    async def _reply_one(
        self, bot_id: int, conv_id: str, server_msg_id: int, asker_id: Any
    ) -> None:
        bot = await self._find_enabled_bot(bot_id)
        if bot is None:
            logger.info("bot 未登记或已停用,跳过应答 bot=%s", bot_id)
            return
        if not self._limiter.allow(bot.group_id):
            logger.warning("群助手限流命中,跳过本次应答 group=%s bot=%s", bot.group_id, bot_id)
            return

        # 1. 拉本群最近消息(bot 模式,biz 校验 bot 属于该群)
        resp = await self._biz.pull_messages_bot(
            conv_id,
            limit=self._settings.group_agent_context_limit,
            before_seq=0,
            bot_user_id=bot_id,
        )
        msgs = resp.get("data") or []
        if not msgs:
            logger.warning("拉取群消息为空,跳过应答 conv=%s", conv_id)
            return

        # 2. 拼 prompt(防注入:群消息包在原文标签内)并生成
        messages = build_messages(
            msgs,
            asker_id=int(asker_id) if asker_id is not None else 0,
            max_chars=self._settings.group_agent_context_max_chars,
        )
        reply = (await self._llm.chat(messages)).strip()
        if not reply:
            logger.warning("LLM 返回空回复,跳过发送 conv=%s", conv_id)
            return
        if len(reply) > self._settings.group_agent_reply_max_chars:
            reply = reply[: self._settings.group_agent_reply_max_chars]

        # 3. 以 bot 身份回复:clientMsgId 由事件 serverMsgId 派生,事件重放/重试幂等
        mentions: list[int] = []
        if isinstance(asker_id, int) and asker_id > 0:
            mentions = [asker_id]
        try:
            await self._biz.send_message_bot(
                bot_user_id=bot_id,
                conversation_id=conv_id,
                client_msg_id=f"agent-reply-{server_msg_id}-{bot_id}",
                content=reply,
                mentions=mentions,
            )
            logger.info("群助手已回复 conv=%s bot=%s len=%d", conv_id, bot_id, len(reply))
        except Exception:
            logger.exception("群助手回复发送失败 conv=%s bot=%s", conv_id, bot_id)
