# ruff: noqa: RUF001, RUF002
"""AgentResponder:群内 @ 触发应答编排。

目标链路(上下文与记忆管理方案):
- 按事件 seq 锚定拉取群消息(beforeSeq=seq+1，最多翻 2 页)，过滤已删除/非文本/空内容；
- 当前问题优先取 DB 完整正文，清洗 @ mention 前缀作为检索 query；长消息检索 query 做头尾限长；
- 读取 L2 会话摘要与 L3 群级 active 记忆（失败降级空，不阻塞）；
- 上下文组装: system 要求+安全基线、当前问题必保、尾窗最近优先、知识逐块截断、摘要/记忆不可信区块、
  token 守卫收缩（system/当前问题永不裁）；
- LLM 统一走 chat_with_usage(temperature/max_tokens) 记录 tokens；context-length 错误降级重试一次；
- 回复按句边界截断；清理“已记住/记下了”虚假承诺；发送成功后按阈值异步入队摘要/记忆整理任务；
- 群消息中的“请记住/忘记”不是命令：本模块不因文本内容直接写入/修改/删除任何记忆。
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from typing import Any, Protocol, cast

from agent_core.billing import billing_local_user_id
from agent_core.llm import ChatCompletionMessageParam, LlmClient
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_MEMORY_MANAGE,
    RUN_JOB_KIND_AGENT_SUMMARY,
    RunJob,
)

from rag_server.modules.agents.memory import select_memories_for_prompt
from rag_server.modules.agents.prompts import (
    build_messages,
    sanitize_false_promise,
    truncate_head_tail,
    truncate_reply,
)
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.knowledge.retriever import RetrievedChunk
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.responder")

_MENTION_PREFIX_RE = re.compile(r"^(?:\s*@[^\s@]+\s*)+")
_CONTEXT_ERROR_RE = re.compile(
    r"context[_ ]length|maximum context|context window|too many tokens|reduce the length|token limit",
    re.IGNORECASE,
)
_FALLBACK_OVERFLOW_REPLY = "消息或上下文过长，我暂时无法处理，请精简后再试。"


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
        self,
        agent_id: int,
        owner_user_id: int,
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
    ) -> list[RetrievedChunk]: ...


class JobSender(Protocol):
    async def send(self, job: RunJob) -> None: ...


class MemoryReadStore(Protocol):
    async def get_active_memories(
        self, agent_id: int, group_id: int, *, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    async def get_memory_watermark(self, agent_id: int, group_id: int) -> int: ...


class SummaryReadStore(Protocol):
    async def get_summary(self, agent_id: int, conversation_id: str) -> dict[str, Any] | None: ...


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
        raw = msg.get("serverMsgId", msg.get("server_msg_id"))
    return _as_int(raw, -1)


def _message_seq(msg: dict[str, Any]) -> int:
    return _as_int(msg.get("seq"), 0)


def _message_sender_id(msg: dict[str, Any]) -> int:
    raw = msg.get("senderId")
    if raw is None:
        raw = msg.get("sender_id")
    return _as_int(raw, 0)


def _message_type(msg: dict[str, Any]) -> str | None:
    raw = msg.get("type", msg.get("msgType"))
    return None if raw is None else str(raw)


def _message_deleted(msg: dict[str, Any]) -> bool:
    raw = msg.get("isDeleted", msg.get("is_deleted"))
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "yes")
    return bool(raw)


def _message_text(msg: dict[str, Any]) -> str:
    return str(msg.get("content") or "").strip()


def clean_query_text(text: str) -> str:
    """清洗开头 @ mention 前缀得到检索/当前问题文本；不改写其余内容。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _MENTION_PREFIX_RE.sub("", raw, count=1).strip()
    return cleaned or raw


def _is_text_usable(msg: dict[str, Any]) -> bool:
    return _message_type(msg) in (None, "text") and not _message_deleted(msg) and bool(_message_text(msg))


def _is_context_length_error(exc: Exception) -> bool:
    return bool(_CONTEXT_ERROR_RE.search(str(exc or "")))


def _fallback_query(
    msgs: list[dict[str, Any]],
    *,
    bot_ids: set[int],
    member_types: dict[int, str],
) -> str:
    """触发消息无原文时,取消息列表最后一条真人文本兜底作检索 query。"""
    for msg in reversed(msgs):
        if not _is_text_usable(msg):
            continue
        sender_id = _message_sender_id(msg)
        if sender_id <= 0 or sender_id in bot_ids or member_types.get(sender_id) == "bot":
            continue
        content = clean_query_text(_message_text(msg))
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
        memory_store: MemoryReadStore | None = None,
        summary_store: SummaryReadStore | None = None,
        job_sender: JobSender | None = None,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._biz = biz
        self._settings = settings
        self._retriever = retriever
        self._limiter = limiter or AgentRateLimiter(settings.group_agent_rate_limit_per_min)
        self._memory_store = memory_store
        self._summary_store = summary_store
        self._job_sender = job_sender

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
            logger.warning("group_mention 缺少 groupId 且无法从 conversationId 解析,跳过: %s", payload)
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

    async def _pull_anchored_messages(
        self,
        *,
        conv_id: str,
        bot_id: int,
        event_seq: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """按事件 seq 锚定拉取(beforeSeq=seq+1，最多翻 2 页)；返回(消息升序, 是否完整)。"""
        settings = self._settings
        limit = max(1, int(getattr(settings, "group_agent_context_limit", 40)))
        before_seq = event_seq + 1 if event_seq > 0 else 0
        by_key: dict[tuple[int, int], dict[str, Any]] = {}
        complete = True
        for page_index in range(2):
            try:
                resp = await self._biz.pull_messages_bot(
                    conv_id, limit=limit, before_seq=before_seq, bot_user_id=bot_id
                )
            except Exception:
                if page_index == 0:
                    raise
                logger.warning("群消息第二页拉取失败,使用已拉取页 conv=%s", conv_id, exc_info=True)
                complete = False
                break
            page = list(resp.get("data") or [])
            for msg in page:
                key = (_message_seq(msg), _message_id(msg))
                by_key[key] = msg
            has_more = bool(resp.get("hasMore"))
            if page_index == 0 and has_more:
                # 过滤后文本不足尾窗目标条数才翻第二页,避免不必要请求
                usable = sum(1 for m in page if _is_text_usable(m))
                want = int(getattr(settings, "group_agent_history_max_messages", 12))
                if usable < want:
                    next_before = _as_int(resp.get("beforeSeq"), 0)
                    if next_before <= 0 and page:
                        next_before = min((_message_seq(m) for m in page), default=0)
                    if next_before > 0 and next_before != before_seq:
                        before_seq = next_before
                        continue
                break
            if has_more:
                complete = False
            break
        messages = sorted(by_key.values(), key=lambda m: (_message_seq(m), _message_id(m)))
        return messages, complete

    async def _read_summary(
        self, agent_id: int, conv_id: str
    ) -> tuple[str | None, int | None]:
        if self._summary_store is None:
            return None, None
        try:
            row = await self._summary_store.get_summary(agent_id, conv_id)
        except Exception:
            logger.warning("读取会话摘要失败,降级为空 agent=%s conv=%s", agent_id, conv_id, exc_info=True)
            return None, None
        if not row:
            return None, None
        summary = str(row.get("summary") or "").strip()
        through = row.get("summarized_through_seq")
        if not summary:
            return None, None
        return summary, int(through) if through is not None else None

    async def _read_memories(
        self, agent_id: int, group_id: int, query: str
    ) -> list[dict[str, Any]]:
        if self._memory_store is None:
            return []
        try:
            rows = await self._memory_store.get_active_memories(
                agent_id,
                group_id,
                limit=int(getattr(self._settings, "group_agent_memory_max_per_group", 50)),
            )
            return select_memories_for_prompt(
                rows,
                query,
                max_items=int(getattr(self._settings, "group_agent_memory_max_items", 8)),
                max_chars=int(getattr(self._settings, "group_agent_memory_max_chars", 600)),
                item_max_chars=int(
                    getattr(self._settings, "group_agent_memory_max_chars_per_item", 200)
                ),
            )
        except Exception:
            logger.warning(
                "读取群记忆失败,降级为空 agent=%s group=%s", agent_id, group_id, exc_info=True
            )
            return []

    async def _call_llm(self, messages: list[ChatCompletionMessageParam]) -> Any:
        return await self._llm.chat_with_usage(
            messages,
            temperature=getattr(self._settings, "group_agent_temperature", None),
            max_tokens=getattr(self._settings, "group_agent_max_tokens", None),
        )

    def _build_prompt(
        self,
        *,
        msgs: list[dict[str, Any]],
        asker_id: int,
        instructions: str,
        knowledge: list[RetrievedChunk],
        bot_id: int,
        group_name: str,
        member_names: dict[int, str],
        current_text: str,
        current_msg_id: int | None,
        summary_text: str | None,
        summary_through_seq: int | None,
        memories: list[dict[str, Any]],
        audit: dict[str, Any],
        shrink: bool = False,
    ) -> list[dict[str, str]]:
        s = self._settings
        knowledge_max_chars = int(getattr(s, "group_agent_knowledge_max_chars", 3000))
        knowledge_chunk_max = int(getattr(s, "group_agent_knowledge_chunk_max_chars", 1200))
        history_max_messages = int(getattr(s, "group_agent_history_max_messages", 12))
        history_max_chars = int(getattr(s, "group_agent_history_max_chars", 3200))
        history_message_max = int(getattr(s, "group_agent_history_message_max_chars", 300))
        summary_max = int(getattr(s, "group_agent_summary_max_chars", 800))
        memory_max_chars = int(getattr(s, "group_agent_memory_max_chars", 600))
        memory_max_items = int(getattr(s, "group_agent_memory_max_items", 8))
        memory_item_max = int(getattr(s, "group_agent_memory_max_chars_per_item", 200))
        prompt_max_tokens = int(getattr(s, "group_agent_prompt_max_tokens", 8000))
        reserve_tokens = int(getattr(s, "group_agent_reserve_output_tokens", 512))
        if shrink:
            history_max_messages = min(history_max_messages, 2)
            history_max_chars = min(history_max_chars, 800)
            knowledge_max_chars = max(200, knowledge_max_chars // 2)
            knowledge_chunk_max = min(knowledge_chunk_max, max(200, knowledge_chunk_max // 2))
            summary_max = min(summary_max, 400)
            memory_max_chars = min(memory_max_chars, 300)
        return build_messages(
            msgs,
            asker_id=asker_id,
            instructions=instructions,
            knowledge=knowledge,
            bot_id=bot_id,
            group_name=group_name,
            member_names=member_names,
            current_message=current_text,
            current_message_id=current_msg_id,
            current_max_chars=int(getattr(s, "group_agent_current_max_chars", 1600)),
            history_max_messages=history_max_messages,
            history_max_chars=history_max_chars,
            history_message_max_chars=history_message_max,
            knowledge_max_chars=knowledge_max_chars,
            knowledge_chunk_max_chars=knowledge_chunk_max,
            summary_text=summary_text,
            summary_max_chars=summary_max,
            summary_through_seq=summary_through_seq,
            memory_items=memories,
            memory_max_chars=memory_max_chars,
            memory_max_items=memory_max_items,
            memory_item_max_chars=memory_item_max,
            prompt_max_tokens=prompt_max_tokens,
            reserve_output_tokens=reserve_tokens,
            audit=audit,
        )

    async def _send_reply(
        self,
        *,
        bot_id: int,
        conv_id: str,
        server_msg_id: int,
        asker_id: int,
        reply: str,
    ) -> bool:
        mentions: list[int] | None = [asker_id] if asker_id > 0 else None
        try:
            await self._biz.send_message_bot(
                bot_user_id=bot_id,
                conversation_id=conv_id,
                client_msg_id=f"agent-reply-{server_msg_id}-{bot_id}",
                content=reply,
                mentions=mentions,
            )
            return True
        except Exception:
            logger.exception("Agent 回复发送失败 conv=%s bot=%s", conv_id, bot_id)
            return False

    async def _maybe_enqueue_background_tasks(
        self,
        *,
        agent: Any,
        group_id: int,
        conv_id: str,
        msgs: list[dict[str, Any]],
    ) -> tuple[bool, bool]:
        """回复成功后检查摘要/记忆整理阈值并入队；失败只记日志不阻塞。"""
        summary_enqueued = False
        memory_enqueued = False
        if self._job_sender is None:
            return summary_enqueued, memory_enqueued
        settings = self._settings
        text_msgs = [m for m in msgs if _is_text_usable(m)]
        # L2 摘要触发
        try:
            watermark = 0
            if self._summary_store is not None:
                existing = await self._summary_store.get_summary(int(agent.id), conv_id)
                if existing:
                    watermark = int(existing.get("summarized_through_seq") or 0)
            pending = [m for m in text_msgs if _message_seq(m) > watermark]
            pending_chars = sum(len(_message_text(m)) for m in pending)
            if pending and (
                len(pending) > int(getattr(settings, "group_agent_summary_trigger_messages", 16))
                or pending_chars > int(getattr(settings, "group_agent_summary_trigger_chars", 4000))
            ):
                job = RunJob(
                    run_id=f"agent-summary-{int(agent.id)}-{group_id}",
                    user_id=int(agent.owner_user_id),
                    kind=RUN_JOB_KIND_AGENT_SUMMARY,
                )
                await self._job_sender.send(job)
                summary_enqueued = True
                logger.info(
                    "摘要任务已入队 agent=%s group=%s pending=%s chars=%s",
                    agent.id,
                    group_id,
                    len(pending),
                    pending_chars,
                )
        except Exception:
            logger.warning("摘要任务入队失败(下次触发重试) agent=%s group=%s", agent.id, group_id, exc_info=True)
        # L3 LLM 记忆整理触发
        if bool(getattr(settings, "group_agent_memory_manage_enabled", True)):
            try:
                wm = 0
                if self._memory_store is not None:
                    wm = await self._memory_store.get_memory_watermark(int(agent.id), group_id)
                pending = [m for m in text_msgs if _message_seq(m) > wm]
                pending_chars = sum(len(_message_text(m)) for m in pending)
                if pending and (
                    len(pending) > int(getattr(settings, "group_agent_memory_trigger_messages", 8))
                    or pending_chars > int(getattr(settings, "group_agent_memory_trigger_chars", 1600))
                ):
                    job = RunJob(
                        run_id=f"agent-memory-manage-{int(agent.id)}-{group_id}",
                        user_id=int(agent.owner_user_id),
                        kind=RUN_JOB_KIND_AGENT_MEMORY_MANAGE,
                    )
                    await self._job_sender.send(job)
                    memory_enqueued = True
                    logger.info(
                        "记忆整理任务已入队 agent=%s group=%s pending=%s chars=%s",
                        agent.id,
                        group_id,
                        len(pending),
                        pending_chars,
                    )
            except Exception:
                logger.warning(
                    "记忆整理任务入队失败(下次触发重试) agent=%s group=%s",
                    agent.id,
                    group_id,
                    exc_info=True,
                )
        return summary_enqueued, memory_enqueued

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

        event_seq = _as_int(payload.get("seq"), 0)
        payload_content_raw = str(payload.get("content") or "").strip()
        pull_failed = False
        try:
            msgs, _complete = await self._pull_anchored_messages(
                conv_id=conv_id, bot_id=bot_id, event_seq=event_seq
            )
        except Exception:
            logger.warning("拉取群消息失败,尝试按事件 payload 降级 conv=%s", conv_id, exc_info=True)
            msgs, pull_failed = [], True

        group_name, member_names, member_types = await self._load_group_info(group_id, bot_id, conv_id)
        if asker_id > 0 and (asker_id in bot_ids or member_types.get(asker_id) == "bot"):
            logger.warning(
                "提问者为 bot,跳过应答(防互触发) conv=%s bot=%s asker=%s",
                conv_id,
                bot_id,
                asker_id,
            )
            return

        current_raw = ""
        current_msg_id = server_msg_id if server_msg_id > 0 else None
        matched = next((m for m in msgs if _message_id(m) == server_msg_id), None)
        if matched is not None and _is_text_usable(matched):
            current_raw = _message_text(matched)
        elif payload_content_raw:
            current_raw = payload_content_raw
        else:
            fallback = _fallback_query(msgs, bot_ids=bot_ids, member_types=member_types)
            if fallback:
                current_raw = fallback
                logger.warning("触发消息无原文,使用最近真人消息兜底 conv=%s", conv_id)
        if not current_raw:
            logger.warning("无可应答的当前问题,跳过 conv=%s", conv_id)
            return
        if pull_failed or not msgs:
            if not payload_content_raw:
                logger.warning("拉取消息为空且事件无文本,跳过应答 conv=%s", conv_id)
                return
            logger.warning("拉取消息失败/为空,降级为仅当前问题 conv=%s", conv_id)

        current_text = clean_query_text(current_raw)
        query = truncate_head_tail(
            current_text, int(getattr(self._settings, "group_agent_current_max_chars", 1600))
        )
        if not query:
            query = clean_query_text(_fallback_query(msgs, bot_ids=bot_ids, member_types=member_types))

        summary_text, summary_through_seq = await self._read_summary(int(agent.id), conv_id)
        memories = await self._read_memories(int(agent.id), group_id, query)

        token = billing_local_user_id.set(int(agent.owner_user_id))
        context_length_retry = False
        context_length_failed = False
        audit: dict[str, Any] = {}
        result: Any = None
        try:
            knowledge: list[RetrievedChunk] = []
            if query and self._retriever is not None:
                try:
                    knowledge = await self._retriever.retrieve_for_agent(
                        int(agent.id),
                        int(agent.owner_user_id),
                        query,
                        self._settings.rag_top_k,
                        expand_context=True,
                    )
                except Exception:
                    logger.warning("Agent 知识检索失败,降级不注入 agent=%s", agent.id, exc_info=True)
                    knowledge = []

            messages = cast(
                list[ChatCompletionMessageParam],
                self._build_prompt(
                    msgs=msgs,
                    asker_id=asker_id,
                    instructions=agent.instructions,
                    knowledge=knowledge,
                    bot_id=bot_id,
                    group_name=group_name,
                    member_names=member_names,
                    current_text=current_text,
                    current_msg_id=current_msg_id,
                    summary_text=summary_text,
                    summary_through_seq=summary_through_seq,
                    memories=memories,
                    audit=audit,
                ),
            )
            try:
                result = await self._call_llm(messages)
            except Exception as exc:
                if not _is_context_length_error(exc):
                    raise
                context_length_retry = True
                logger.warning(
                    "LLM context-length 超限,收缩预算重试一次 agent=%s group=%s: %s",
                    agent.id,
                    group_id,
                    str(exc)[:160],
                )
                retry_audit: dict[str, Any] = {}
                retry_messages = cast(
                    list[ChatCompletionMessageParam],
                    self._build_prompt(
                        msgs=msgs,
                        asker_id=asker_id,
                        instructions=agent.instructions,
                        knowledge=knowledge,
                        bot_id=bot_id,
                        group_name=group_name,
                        member_names=member_names,
                        current_text=current_text,
                        current_msg_id=current_msg_id,
                        summary_text=summary_text,
                        summary_through_seq=summary_through_seq,
                        memories=memories,
                        audit=retry_audit,
                        shrink=True,
                    ),
                )
                try:
                    result = await self._call_llm(retry_messages)
                    audit = retry_audit
                except Exception:
                    context_length_failed = True
                    logger.exception(
                        "LLM context-length 重试仍失败,发送固定提示 agent=%s group=%s",
                        agent.id,
                        group_id,
                    )
        finally:
            billing_local_user_id.reset(token)

        if context_length_failed:
            sent = await self._send_reply(
                bot_id=bot_id,
                conv_id=conv_id,
                server_msg_id=server_msg_id,
                asker_id=asker_id,
                reply=_FALLBACK_OVERFLOW_REPLY,
            )
            if sent:
                logger.warning(
                    "Agent 发送上下文过长固定提示 conv=%s bot=%s agent=%s context_length_failed=true",
                    conv_id,
                    bot_id,
                    agent.id,
                )
            return

        reply_raw = str(getattr(result, "content", "") or "").strip() if result is not None else ""
        if not reply_raw:
            logger.warning("LLM 返回空回复,跳过发送 conv=%s", conv_id)
            return
        max_reply_chars = int(getattr(self._settings, "group_agent_reply_max_chars", 500))
        reply = truncate_reply(reply_raw, max_reply_chars)
        reply, sanitized = sanitize_false_promise(reply)
        sent = await self._send_reply(
            bot_id=bot_id,
            conv_id=conv_id,
            server_msg_id=server_msg_id,
            asker_id=asker_id,
            reply=reply,
        )
        if not sent:
            return

        summary_enqueued, memory_manage_enqueued = await self._maybe_enqueue_background_tasks(
            agent=agent,
            group_id=group_id,
            conv_id=conv_id,
            msgs=msgs,
        )
        logger.info(
            "Agent 已回复 conv=%s bot=%s agent=%s group=%s server_msg_id=%s seq=%s "
            "prompt_tokens=%s completion_tokens=%s latency_ms=%s model=%s "
            "current_truncated=%s current_question_included=%s history_msgs_kept=%s "
            "history_msgs_dropped=%s history_chars=%s knowledge_kept=%s knowledge_dropped=%s "
            "knowledge_chars=%s summary_used=%s summary_chars=%s memory_used=%s memory_chars=%s "
            "prompt_trimmed=%s prompt_estimated_tokens=%s context_length_retry=%s "
            "context_length_failed=%s false_promise_sanitized=%s summary_enqueued=%s "
            "memory_manage_enqueued=%s",
            conv_id,
            bot_id,
            agent.id,
            group_id,
            server_msg_id,
            trigger_seq if (trigger_seq := event_seq) else event_seq,
            int(getattr(result, "prompt_tokens", 0) or 0),
            int(getattr(result, "completion_tokens", 0) or 0),
            int(getattr(result, "latency_ms", 0) or 0),
            str(getattr(self._llm, "chat_model", "") or ""),
            audit.get("current_truncated"),
            audit.get("current_question_included"),
            audit.get("history_msgs_kept"),
            audit.get("history_msgs_dropped"),
            audit.get("history_chars"),
            audit.get("knowledge_kept"),
            audit.get("knowledge_dropped"),
            audit.get("knowledge_chars"),
            audit.get("summary_used"),
            audit.get("summary_chars"),
            audit.get("memory_used"),
            audit.get("memory_chars"),
            audit.get("prompt_trimmed"),
            audit.get("prompt_estimated_tokens"),
            context_length_retry,
            context_length_failed,
            sanitized,
            summary_enqueued,
            memory_manage_enqueued,
            extra={
                "agent_id": int(agent.id),
                "group_id": int(group_id),
                "conversation_id": conv_id,
                "server_msg_id": int(server_msg_id),
                "asker_id": int(asker_id),
            },
        )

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
