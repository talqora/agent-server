"""AgentResponder:群内 @ 触发应答编排(设计 §6.1)。

链路:遍历 botUserIds → 按 biz_bot_user_id 查 active Agent → (agent, 群) 限流 →
拉群消息 + 群资料 → 校验提问者非 bot → 检索该 Agent 知识 →
拼 prompt(要求 + 安全基线 + 知识 + 群消息) → LLM(计费归属 Agent 所有者) →
以 bot 身份回复(clientMsgId 幂等)。

失败模型:单 bot 异常只记日志不影响其它 bot;空回复/异常静默不发送;
不写记忆、不做纠正识别、不触发其它 Agent。
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Protocol, cast

from agent_core.billing import billing_local_user_id
from agent_core.llm import ChatCompletionMessageParam, LlmClient

from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.knowledge.retriever import RetrievedChunk
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.responder")


class BizBridge(Protocol):
    """编排层依赖的 biz 出站能力(由 CoreContext.biz_client 鸭子满足)。"""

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


class KnowledgeRetrieverProtocol(Protocol):
    """群应答依赖的授权检索能力(由 knowledge.retriever.KnowledgeRetriever 提供)."""

    async def retrieve_for_agent(
        self, agent_id: int, owner_user_id: int, query: str, top_k: int
    ) -> list[RetrievedChunk]: ...


class AgentRateLimiter:
    """按 (agent_id, group_id) 的滑动窗口限流(进程内;多副本后续换 Redis)。"""

    def __init__(self, per_min: int) -> None:
        self._per_min = max(1, per_min)
        self._hits: dict[tuple[int, int], deque[float]] = {}

    def allow(self, key: tuple[int, int]) -> bool:
        now = time.monotonic()
        q = self._hits.setdefault(key, deque())
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self._per_min:
            return False
        q.append(now)
        return True


def _as_int(value: Any, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_group_id(payload: dict[str, Any], conv_id: str) -> int | None:
    """groupId 优先;缺失时从 conversationId `group_<gid>` 解析。"""
    raw = payload.get("groupId")
    if raw is not None:
        group_id = _as_int(raw, 0)
        if group_id > 0:
            return group_id
    if conv_id.startswith("group_"):
        parsed = _as_int(conv_id.removeprefix("group_"), 0)
        if parsed > 0:
            return parsed
    return None


def _message_id(msg: dict[str, Any]) -> int:
    raw = msg.get("id")
    if raw is None:
        raw = msg.get("serverMsgId")
    return _as_int(raw, -1)


def _message_sender_id(msg: dict[str, Any]) -> int:
    raw = msg.get("senderId")
    if raw is None:
        raw = msg.get("sender_id")
    return _as_int(raw, 0)


def _message_type(msg: dict[str, Any]) -> str | None:
    raw = msg.get("type", msg.get("msgType"))
    return None if raw is None else str(raw)


def _query_content(payload: dict[str, Any], msgs: list[dict[str, Any]], server_msg_id: int) -> str:
    content = str(payload.get("content") or "").strip()
    if content:
        return content
    for msg in reversed(msgs):
        if _message_id(msg) == server_msg_id:
            matched = str(msg.get("content") or "").strip()
            if matched:
                return matched
    return ""


def _fallback_query(
    msgs: list[dict[str, Any]],
    *,
    bot_ids: set[int],
    member_types: dict[int, str],
) -> str:
    """触发消息无原文时,取消息列表最后一条真人文本兜底作检索 query。"""
    for msg in reversed(msgs):
        msg_type = _message_type(msg)
        if msg_type not in (None, "text"):
            continue
        sender_id = _message_sender_id(msg)
        if sender_id <= 0 or sender_id in bot_ids or member_types.get(sender_id) == "bot":
            continue
        content = str(msg.get("content") or "").strip()
        if content:
            return content
    return ""


class AgentResponder:
    def __init__(
        self,
        *,
        repo: AgentRepository,
        llm: LlmClient,
        biz: BizBridge,
        settings: Settings,
        retriever: KnowledgeRetrieverProtocol | None = None,
        limiter: AgentRateLimiter | None = None,
    ) -> None:
        # retriever 类型见上方 Protocol;调用方传入知识库域 KnowledgeRetriever
        self._repo = repo
        self._llm = llm
        self._biz = biz
        self._settings = settings
        self._retriever = retriever
        self._limiter = limiter or AgentRateLimiter(settings.group_agent_rate_limit_per_min)

    # 【RAG-39】解析 group_mention 事件字段,逐个被 @ 的 bot 隔离处理应答。
    #
    # 【执行流程】先校验 botUserIds/conversationId/serverMsgId 非空,解析 groupId(优先 payload.groupId,
    # 缺失从 conversationId 的 group_<gid> 解析),解析不到直接跳过;把 botUserIds 归一成正整数集合;
    # 再遍历每个 bot 调 _reply_one,单个 bot 抛异常只记日志不影响其它 bot。
    async def handle_group_mention(self, payload: dict[str, Any]) -> None:
        """处理一条 group_mention 事件(可能带多个被 @ 的 bot,逐个隔离处理)。"""
        bot_ids = payload.get("botUserIds") or []
        conv_id_raw = payload.get("conversationId")
        server_msg_id_raw = payload.get("serverMsgId")
        if not bot_ids or not conv_id_raw or server_msg_id_raw is None:
            logger.warning("group_mention 事件字段缺失,跳过: %s", payload)
            return
        conv_id = str(conv_id_raw)
        server_msg_id = _as_int(server_msg_id_raw, 0)
        asker_id = _as_int(payload.get("senderId"), 0)
        group_id = _resolve_group_id(payload, conv_id)
        if group_id is None:
            logger.warning(
                "group_mention 缺少 groupId 且无法从 conversationId 解析,跳过: %s", payload
            )
            return
        normalized_bot_ids = {bid for bid in (_as_int(raw, 0) for raw in bot_ids) if bid > 0}
        for bot_raw in bot_ids:
            bot_id = _as_int(bot_raw, 0)
            if bot_id <= 0:
                logger.warning("group_mention 包含非法 botUserIds,跳过: %s", payload)
                continue
            try:
                await self._reply_one(
                    bot_id=bot_id,
                    conv_id=conv_id,
                    server_msg_id=server_msg_id,
                    asker_id=asker_id,
                    group_id=group_id,
                    payload=payload,
                    bot_ids=normalized_bot_ids,
                )
            except Exception:
                logger.exception("Agent 应答失败 bot=%s conv=%s", bot_id, conv_id)

    async def _reply_one(
        self,
        *,
        bot_id: int,
        conv_id: str,
        server_msg_id: int,
        asker_id: int,
        group_id: int,
        payload: dict[str, Any],
        bot_ids: set[int],
    ) -> None:
        # 【RAG-40】在 _reply_one 入口定位被 @ 的 active Agent,过限流后拉取群消息。
        #
        # 【执行流程】按 biz_bot_user_id 查 status=active 的 Agent,查不到跳过(已删/未开通不回复);
        # 用 AgentRateLimiter 按 (agent.id, group_id) 做 60 秒滑动窗口限流(进程内实现),超限跳过;
        # 然后调 biz.pull_messages_bot 拉最近 group_agent_context_limit 条消息,拉空跳过。
        agent = await self._repo.get_active_agent_by_biz_bot(bot_id)
        if agent is None:
            logger.info("bot 未关联 active Agent,跳过应答 bot=%s", bot_id)
            return

        limit_key = (int(agent.id), int(group_id))
        if not self._limiter.allow(limit_key):
            logger.warning(
                "Agent 应答限流命中,跳过 agent=%s group=%s bot=%s",
                agent.id,
                group_id,
                bot_id,
            )
            return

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

        group_name, member_names, member_types = await self._load_group_info(
            group_id, bot_id, conv_id
        )
        # 【RAG-44】二次拦截 bot 提问者并确定本次检索用的 query。
        #
        # 【执行流程】若提问者 senderId 在 botUserIds 里或群资料里类型是 bot,直接跳过(防两个 bot 互相触发);
        # 再取触发消息原文(事件 payload.content,缺失则从拉回的消息里找 serverMsgId 匹配的一条);
        # 仍拿不到就用 _fallback_query 取最后一条真人文本兜底,连兜底都没有则跳过知识检索但仍继续应答。
        # 纵深防御:biz 已过滤 bot 发送者,这里再拦一次(防误派发造成 bot 互触发)
        if asker_id > 0 and (asker_id in bot_ids or member_types.get(asker_id) == "bot"):
            logger.warning(
                "提问者为 bot,跳过应答(防互触发) conv=%s bot=%s asker=%s",
                conv_id,
                bot_id,
                asker_id,
            )
            return

        query = _query_content(payload, msgs, server_msg_id)
        if not query:
            query = _fallback_query(msgs, bot_ids=bot_ids, member_types=member_types)
            if query:
                logger.warning("触发消息无原文,使用最近真人消息兜底检索 conv=%s", conv_id)
            else:
                logger.warning("无可用检索 query,跳过知识检索 conv=%s", conv_id)

        # 【RAG-45】把计费归属设为 Agent 所有者并检索该 Agent 的知识。
        #
        # 【执行流程】用 billing_local_user_id 这个 contextvar(同协程链隐式传递的变量)记下 Agent 的 owner_user_id,
        # 本次 LLM 调用据此把 token 用量计到所有者名下,finally 里 reset 恢复;有 query 时调 retriever.retrieve
        # 取 top_k 条分片;检索抛异常只记警告并降级为空列表(不带知识照样回复)。
        token = billing_local_user_id.set(int(agent.owner_user_id))
        try:
            knowledge: list[RetrievedChunk] = []
            if query and self._retriever is not None:
                try:
                    knowledge = await self._retriever.retrieve_for_agent(
                        int(agent.id),
                        int(agent.owner_user_id),
                        query,
                        self._settings.rag_top_k,
                    )
                except Exception:
                    logger.warning(
                        "Agent 知识检索失败,降级不注入 agent=%s", agent.id, exc_info=True
                    )
                    knowledge = []

            messages = cast(
                list[ChatCompletionMessageParam],
                build_messages(
                    msgs,
                    asker_id=asker_id,
                    instructions=agent.instructions,
                    knowledge=knowledge,
                    max_chars=self._settings.group_agent_context_max_chars,
                    knowledge_max_chars=self._settings.group_agent_knowledge_max_chars,
                    bot_id=bot_id,
                    group_name=group_name,
                    member_names=member_names,
                ),
            )
            # 【RAG-48】调用 LLM 生成本次群聊回复。
            #
            # 【执行流程】把 build_messages 拼好的两条消息(system 要求+安全基线、user 参考资料+群消息原文)
            # 交给 llm.chat;返回后 strip 去首尾空白;finally 保证无论 LLM 是否异常都重置计费 contextvar。
            reply = (await self._llm.chat(messages)).strip()
        finally:
            billing_local_user_id.reset(token)

        if not reply:
            logger.warning("LLM 返回空回复,跳过发送 conv=%s", conv_id)
            return
        # 【RAG-49】截断过长回复并以 bot 身份发回群里,@ 触发提问的真人。
        #
        # 【执行流程】空回复直接跳过不发;超过 group_agent_reply_max_chars 就硬截断;提问者 id>0 时 mentions 带上它;
        # 调 biz.send_message_bot,clientMsgId 固定为 agent-reply-<serverMsgId>-<botId>(同一条触发消息重投也只会发一次);
        # 发送异常只记日志不外抛。
        max_chars = self._settings.group_agent_reply_max_chars
        if len(reply) > max_chars:
            reply = reply[:max_chars]

        # 已确认提问者非 bot:仅真人提问者才带 mentions
        mentions: list[int] | None = [asker_id] if asker_id > 0 else None
        try:
            await self._biz.send_message_bot(
                bot_user_id=bot_id,
                conversation_id=conv_id,
                client_msg_id=f"agent-reply-{server_msg_id}-{bot_id}",
                content=reply,
                mentions=mentions,
            )
            logger.info("Agent 已回复 conv=%s bot=%s agent=%s", conv_id, bot_id, agent.id)
        except Exception:
            logger.exception("Agent 回复发送失败 conv=%s bot=%s", conv_id, bot_id)

    # 【RAG-42】拉取群名与成员昵称/类型,失败降级为空字典不阻塞应答。
    #
    # 【执行流程】调 biz.pull_group_info 取 data;data.name 作为群名,遍历 data.members 解析 userId、昵称
    # (nickname 优先,兜底 username)和 type(bot/user);解析失败的单条跳过;任何异常只记警告并返回空值。
    async def _load_group_info(
        self, group_id: int, bot_id: int, conv_id: str
    ) -> tuple[str, dict[int, str], dict[int, str]]:
        """拉群资料(群名 + 成员昵称/类型);失败降级为空,不阻塞应答。"""
        try:
            info = await self._biz.pull_group_info(group_id, bot_id)
            data = info.get("data") or {}
            group_name = str(data.get("name") or "")
            member_names: dict[int, str] = {}
            member_types: dict[int, str] = {}
            for member in data.get("members") or []:
                try:
                    user_id = int(member["userId"])
                except (KeyError, TypeError, ValueError):
                    continue
                name = str(member.get("nickname") or member.get("username") or "")
                if name:
                    member_names[user_id] = name
                member_types[user_id] = str(member.get("type") or "")
            return group_name, member_names, member_types
        except Exception:
            logger.warning("拉取群资料失败,应答不带群名/昵称 conv=%s", conv_id)
            return "", {}, {}
