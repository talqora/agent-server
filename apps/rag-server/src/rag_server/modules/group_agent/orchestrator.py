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

# S5 群纠正识别:判断 @ 消息是否在纠正助手上一轮回复(输出 JSON)。
CORRECTION_PROMPT = """判断下面群聊片段里,最后一条 @ 助手 的消息是否在纠正助手上一轮的回复。
只输出 JSON(不要任何多余文本):{"is_correction": true|false}
判定标准:消息表达「不对/错了/不是这样」并给出替代说法、或明确指出上一轮回复的错处 → true;
普通新问题、追问、闲聊 → false。

群聊片段:
{context}"""


class BizBridge(Protocol):
    """编排层依赖的 biz 出站能力(由 CoreContext.biz_client 鸭子满足)。

    用 Protocol 而不是直接 import bridge 模块:模块边界纪律——编排层只依赖
    注入的能力,不依赖具体客户端实现。
    """

    async def pull_messages_bot(
        self, conversation_id: str, limit: int, before_seq: int, bot_user_id: int
    ) -> dict[str, Any]: ...

    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]: ...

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
        memory: Any = None,
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._biz = biz
        self._settings = settings
        self._memory = memory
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

        # 1.5 S5 群纠正识别:若 @ 消息在纠正上一轮 bot 回复,沉淀纠正案例到群主记忆
        await self._maybe_record_correction(bot, conv_id, msgs, asker_id)

        # 2. 群资料(群名 + 成员昵称)进上下文:称呼更自然;失败降级不带,不阻塞应答
        group_name = ""
        member_names: dict[int, str] = {}
        try:
            info = await self._biz.pull_group_info(bot.group_id, bot_id)
            data = info.get("data") or {}
            group_name = str(data.get("name") or "")
            for m in data.get("members") or []:
                try:
                    member_names[int(m["userId"])] = str(
                        m.get("nickname") or m.get("username") or ""
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        except Exception:
            logger.warning("拉取群资料失败,应答不带群名/昵称 conv=%s", conv_id)

        # 3. 拼 prompt(防注入:群消息包在原文标签内)并生成
        messages = build_messages(
            msgs,
            asker_id=int(asker_id) if asker_id is not None else 0,
            max_chars=self._settings.group_agent_context_max_chars,
            bot_id=bot.bot_user_id,
            group_name=group_name,
            member_names=member_names,
        )
        reply = (await self._llm.chat(messages)).strip()
        if not reply:
            logger.warning("LLM 返回空回复,跳过发送 conv=%s", conv_id)
            return
        if len(reply) > self._settings.group_agent_reply_max_chars:
            reply = reply[: self._settings.group_agent_reply_max_chars]

        # 4. 以 bot 身份回复:clientMsgId 由事件 serverMsgId 派生,事件重放/重试幂等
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

    async def _maybe_record_correction(
        self, bot: AgentBot, conv_id: str, msgs: list[dict[str, Any]], asker_id: Any
    ) -> None:
        """S5 群纠正:LLM 判断 @ 消息是否纠正上一轮回复,是则存群主纠正案例。

        best-effort:判断失败/无上一轮 bot 回复/记忆服务未装配都直接跳过。
        """
        if self._memory is None:
            return
        # 上一轮 bot 回复 = 最新一条 bot 消息(排除本轮 @ 消息之后才发送的情况)
        last_bot = next(
            (
                m
                for m in reversed(msgs)
                if m.get("sender_id") == bot.bot_user_id and (m.get("type") in (None, "text"))
            ),
            None,
        )
        if last_bot is None:
            return
        context_lines = [
            f"成员{m.get('sender_id')}: {m.get('content')}"
            for m in msgs[-8:]
            if (m.get("type") in (None, "text")) and str(m.get("content") or "").strip()
        ]
        if not context_lines:
            return
        try:
            raw = await self._llm.chat(
                [
                    {
                        "role": "user",
                        "content": CORRECTION_PROMPT.format(context="\n".join(context_lines)),
                    }
                ],
                temperature=0.0,
            )
            import json

            parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            if not parsed.get("is_correction"):
                return
            await self._memory.record_group_correction(
                bot.owner_user_id,
                question=str(msgs[-1].get("content") or "")[:200],
                bot_reply=str(last_bot.get("content") or "")[:200],
                correction=str(msgs[-1].get("content") or "")[:200],
            )
            logger.info("群纠正案例已沉淀 conv=%s", conv_id)
        except Exception:
            logger.warning("群纠正识别失败,跳过 conv=%s", conv_id, exc_info=True)
