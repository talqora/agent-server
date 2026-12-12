"""主动引擎服务(方案 §4.6):决策、行动执行、草稿管理、设置读写。

决策输入:事件(谁在哪个会话 @ 了我、说了什么)+ 画像 + 相关记忆;
决策输出五选一,失败降级 remind(D8:判断失败绝不自动代答)。
所有行动以 biz 用户 id 为外部身份键:biz 端点用 biz id(助手单聊 conv、
auto_reply 的群 bot),本地 DB 用联合身份 id。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    AgentBot,
    DraftedReply,
    ProactiveDecision,
    UserAgentSettings,
)
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.proactive")

# 全局 Agent 助手 bot 的 biz id(biz SeedAgentAssistant 固定)
AGENT_ASSISTANT_BOT_ID = 10302

DECIDE_PROMPT = """你是用户的主动智能体。用户被人在群聊里 @ 了,请决定是否行动以及如何行动。
只输出 JSON(不要任何多余文本):
{{"decision": "ignore|record|remind|draft|auto_reply", "content": "行动内容(非 ignore 时必填)"}}
决策标准:
- ignore:普通闲聊/已完结话题/无需用户关注;
- record:事件里有值得记的事实(如用户行踪、约定),但不需要用户立即处理;
- remind:需要用户知晓或回应(被点名问问题/要事),发一条提醒到用户与助手的私聊;
- draft:需要用户回应,且适合代拟回复草稿(用户确认后以本人身份发出);
- auto_reply:用户对该群开启了「代答」,且问题简单明确,content 写代答内容(不要提及是代答,标注由发送侧处理);
- 拿不准时选 remind。

用户画像:
{profile}

相关记忆:
{memories}

事件(群聊里有人 @ 了用户):
{event_desc}

当前为 2026-12 期间。请输出决策 JSON。"""


class MemoryBridge(Protocol):
    async def profile_text(self, user_id: int) -> str: ...

    async def retrieve_text(self, user_id: int, query: str) -> str: ...

    async def add_memory(self, user_id: int, kind: str, content: str, confidence: float) -> int: ...


class BizBridge(Protocol):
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

    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]: ...

    async def sync_settings(
        self,
        user_id: int,
        proactive_enabled: bool | None = None,
        chat_index_enabled: bool | None = None,
    ) -> dict[str, Any]: ...


class ProactiveService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: Any,
        settings: Settings,
        biz: BizBridge | None,
        memories: MemoryBridge | None = None,
        federated: Any = None,
        federated_issuer: str = "",
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._settings = settings
        self._biz = biz
        self._memories = memories
        self._federated = federated
        self._federated_issuer = federated_issuer

    async def _resolve_local_id(self, biz_user_id: int) -> int | None:
        if self._federated is None or not self._federated_issuer:
            return None
        return await self._federated.resolve_local_user_id(
            issuer=self._federated_issuer, subject=str(biz_user_id)
        )

    # ── 事件处理(worker 调用) ──

    async def handle_user_mentioned(self, payload: dict[str, Any]) -> None:
        """处理 user_mentioned 事件(biz 已按开关过滤,逐用户决策+行动)。"""
        event_id = payload.get("serverMsgId")
        mentioned = payload.get("mentionedUserIds") or []
        if not event_id or not mentioned:
            return
        for biz_uid in mentioned:
            try:
                biz_user_id = int(biz_uid)
                await self._handle_one(int(event_id), biz_user_id, payload)
            except Exception:
                logger.exception("主动感知处理失败 event=%s user=%s", event_id, biz_uid)

    async def _handle_one(self, event_id: int, biz_user_id: int, payload: dict[str, Any]) -> None:
        local_id = await self._resolve_local_id(biz_user_id)
        if local_id is None:
            return
        # 事件幂等:同 event 已决策过(重放)直接跳过
        if await self._decision_exists(event_id):
            return

        settings = await self._get_settings(local_id)
        event_desc = self._describe_event(payload)

        # LLM 决策;失败降级 remind(D8)
        decision, content = await self._decide(local_id, event_desc)
        if decision is None:
            decision, content = "remind", f"有人 @ 了你:{event_desc}"

        # 日限额:remind 超限则降级 ignore
        if decision == "remind" and not await self._remind_allowed(local_id, settings):
            decision, content = "ignore", ""

        result: dict[str, Any] = {}
        try:
            if decision == "remind":
                result = await self._act_remind(biz_user_id, event_desc, content, payload)
            elif decision == "draft":
                result = await self._act_draft(local_id, payload, content)
            elif decision == "auto_reply":
                result = await self._act_auto_reply(local_id, biz_user_id, payload, content)
            elif decision == "record":
                result = await self._act_record(local_id, event_desc, content)
        except Exception:
            logger.exception("主动行动执行失败 decision=%s", decision)
            result = {"error": "action_failed"}

        await self._save_decision(event_id, local_id, decision, result)

    def _describe_event(self, payload: dict[str, Any]) -> str:
        conv = payload.get("conversationId", "")
        sender = payload.get("senderId", "")
        seq = payload.get("seq", "")
        content = str(payload.get("content") or "").strip()
        base = f"会话 {conv} 中,成员 {sender} 在消息(seq={seq})里 @ 了用户"
        if content:
            base += f",原文:「{content[:200]}」"
        return base

    async def _decide(self, local_id: int, event_desc: str) -> tuple[str | None, str]:
        try:
            profile = ""
            memories = ""
            if self._memories is not None:
                profile = await self._memories.profile_text(local_id)
                memories = await self._memories.retrieve_text(local_id, event_desc)
            raw = await self._llm.chat(
                [
                    {
                        "role": "user",
                        "content": DECIDE_PROMPT.format(
                            profile=profile or "(无)",
                            memories=memories or "(无)",
                            event_desc=event_desc,
                        ),
                    }
                ],
                temperature=0.0,
            )
            parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            decision = str(parsed.get("decision") or "")
            if decision not in ("ignore", "record", "remind", "draft", "auto_reply"):
                return None, ""
            return decision, str(parsed.get("content") or "").strip()
        except Exception:
            logger.warning("主动决策 LLM 失败,降级 remind", exc_info=True)
            return None, ""

    # ── 行动 ──

    async def _act_remind(
        self, biz_user_id: int, event_desc: str, content: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if self._biz is None:
            return {"error": "no_biz"}
        text = content or f"有人 @ 了你:{event_desc}。需要回应吗?"
        client_msg_id = f"proactive-remind-{biz_user_id}-{int(__import__('time').time())}"
        # extra 携带结构化跳转信息:前端据此渲染「查看原文」按钮跳回群消息(V-K1 跳转)
        extra: dict[str, Any] = {
            "agentRemind": {
                "conversationId": str(payload.get("conversationId") or ""),
                "seq": int(payload.get("seq") or 0),
            }
        }
        await self._biz.send_message_bot(
            bot_user_id=AGENT_ASSISTANT_BOT_ID,
            conversation_id=f"single_{min(AGENT_ASSISTANT_BOT_ID, biz_user_id)}_{max(AGENT_ASSISTANT_BOT_ID, biz_user_id)}",
            client_msg_id=client_msg_id,
            content=f"[主动提醒] {text}",
            extra=extra,
        )
        return {"sent": True}

    async def _act_draft(
        self, local_id: int, payload: dict[str, Any], content: str
    ) -> dict[str, Any]:
        if not content:
            return {"error": "empty_draft"}
        conv_id = str(payload.get("conversationId") or "")
        context_msg_id = int(payload.get("serverMsgId") or 0) or None
        async with self._sf() as session:
            row = DraftedReply(
                user_id=local_id,
                conversation_id=conv_id,
                context_msg_id=context_msg_id,
                content=content,
                status="draft",
            )
            session.add(row)
            await session.flush()
            draft_id = row.id
            await session.commit()
        return {"draftId": draft_id}

    async def _act_auto_reply(
        self, local_id: int, biz_user_id: int, payload: dict[str, Any], content: str
    ) -> dict[str, Any]:
        conv_id = str(payload.get("conversationId") or "")
        if not conv_id.startswith("group_") or not content or self._biz is None:
            return {"error": "invalid_target"}
        gid = conv_id.removeprefix("group_")
        settings = await self._get_settings(local_id)
        if gid not in [str(g.get("groupId") or "") for g in settings.auto_reply_groups or []]:
            return {"error": "group_not_enabled"}
        bot = await self._find_group_bot(int(gid))
        if bot is None:
            return {"error": "no_group_bot"}
        # 标注用昵称(而非裸数字 id):拉群资料找被 @ 用户的昵称,失败降级数字 id
        label = f"@{biz_user_id}"
        try:
            info = await self._biz.pull_group_info(bot.group_id, bot.bot_user_id)
            sender_id = int(payload.get("senderId") or 0)
            for m in (info.get("data") or {}).get("members") or []:
                if int(m.get("userId") or 0) == sender_id:
                    label = "@" + str(m.get("nickname") or m.get("username") or biz_user_id)
                    break
        except Exception:
            logger.warning("代答标注昵称解析失败,降级数字 id gid=%s", gid)
        await self._biz.send_message_bot(
            bot_user_id=bot.bot_user_id,
            conversation_id=conv_id,
            client_msg_id=f"proactive-reply-{payload.get('serverMsgId')}-{bot.bot_user_id}",
            content=f"{content}\n\n(由 {label} 的助手代答)",
            mentions=[int(payload.get("senderId") or 0)] if payload.get("senderId") else None,
        )
        return {"sent": True, "botUserId": bot.bot_user_id}

    async def _act_record(self, local_id: int, event_desc: str, content: str) -> dict[str, Any]:
        if self._memories is None:
            return {"error": "no_memory"}
        text = content or f"事件备忘:{event_desc}"
        memory_id = await self._memories.add_memory(local_id, "episodic", text, 0.8)
        return {"memoryId": memory_id}

    async def _find_group_bot(self, gid: int) -> AgentBot | None:
        async with self._sf() as session:
            return await session.scalar(
                select(AgentBot).where(AgentBot.group_id == gid, AgentBot.enabled.is_(True))
            )

    # ── 决策留痕与限额 ──

    async def _decision_exists(self, event_id: int) -> bool:
        async with self._sf() as session:
            row = await session.scalar(
                select(ProactiveDecision.id).where(ProactiveDecision.event_id == event_id)
            )
            return row is not None

    async def _save_decision(
        self, event_id: int, local_id: int, decision: str, result: dict[str, Any]
    ) -> None:
        async with self._sf() as session:
            session.add(
                ProactiveDecision(
                    event_id=event_id, user_id=local_id, decision=decision, action_result=result
                )
            )
            await session.commit()

    async def _remind_allowed(self, local_id: int, settings: UserAgentSettings) -> bool:
        limit = max(0, settings.daily_remind_limit or 0)
        if limit <= 0:
            return True
        async with self._sf() as session:
            today = await session.scalar(
                select(func.count())
                .select_from(ProactiveDecision)
                .where(
                    ProactiveDecision.user_id == local_id,
                    ProactiveDecision.decision == "remind",
                    ProactiveDecision.created_at >= func.current_date(),
                )
            )
            return int(today or 0) < limit

    # ── 设置与草稿(HTTP 端点) ──

    async def _get_settings(self, user_id: int) -> UserAgentSettings:
        """幂等取设置行(不存在则插入;并发安全:ON CONFLICT DO NOTHING)。"""
        async with self._sf() as session:
            stmt = (
                pg_insert(UserAgentSettings)
                .values(user_id=user_id)
                .on_conflict_do_nothing(index_elements=["user_id"])
            )
            await session.execute(stmt)
            await session.commit()
            row = await session.scalar(
                select(UserAgentSettings).where(UserAgentSettings.user_id == user_id)
            )
            return row if row is not None else UserAgentSettings(user_id=user_id)

    async def get_settings(self, user_id: int) -> UserAgentSettings:
        return await self._get_settings(user_id)

    async def update_settings(
        self,
        user_id: int,
        *,
        biz_subject: int,
        proactive_enabled: bool | None = None,
        daily_remind_limit: int | None = None,
        auto_reply_groups: list[dict[str, Any]] | None = None,
    ) -> UserAgentSettings:
        """upsert 更新设置(并发安全:首次保存不会撞主键唯一约束)。"""
        updates: dict[str, Any] = {}
        if proactive_enabled is not None:
            updates["proactive_enabled"] = proactive_enabled
        if daily_remind_limit is not None:
            updates["daily_remind_limit"] = max(0, daily_remind_limit)
        if auto_reply_groups is not None:
            updates["auto_reply_groups"] = auto_reply_groups
        if updates:
            async with self._sf() as session:
                stmt = pg_insert(UserAgentSettings).values(user_id=user_id, **updates)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["user_id"],
                    set_={k: getattr(stmt.excluded, k) for k in updates},
                )
                await session.execute(stmt)
                await session.commit()
        merged = await self._get_settings(user_id)
        # biz 薄表同步:事件派发过滤条件
        if proactive_enabled is not None and self._biz is not None:
            try:
                await self._biz.sync_settings(biz_subject, proactive_enabled=proactive_enabled)
            except Exception:
                logger.warning("同步 biz proactive 开关失败 user=%s", user_id)
        return merged

    async def list_drafts(self, user_id: int, status: str = "draft") -> list[DraftedReply]:
        async with self._sf() as session:
            return list(
                (
                    await session.scalars(
                        select(DraftedReply)
                        .where(DraftedReply.user_id == user_id, DraftedReply.status == status)
                        .order_by(DraftedReply.created_at.desc())
                        .limit(100)
                    )
                ).all()
            )

    async def get_draft(self, user_id: int, draft_id: int) -> DraftedReply | None:
        async with self._sf() as session:
            return await session.scalar(
                select(DraftedReply).where(
                    DraftedReply.id == draft_id, DraftedReply.user_id == user_id
                )
            )

    async def mark_draft(self, user_id: int, draft_id: int, status: str) -> bool:
        async with self._sf() as session:
            row = await session.scalar(
                select(DraftedReply).where(
                    DraftedReply.id == draft_id, DraftedReply.user_id == user_id
                )
            )
            if row is None:
                return False
            row.status = status
            await session.commit()
        return True
