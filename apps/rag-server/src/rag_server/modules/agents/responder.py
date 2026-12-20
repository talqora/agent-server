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
    build_current_question_view,
    build_messages,
    sanitize_false_promise,
    truncate_reply,
)
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.knowledge.query_processor import aprocess_query as process_retrieval_query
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
    # 【RAG-205】保存应答器所需的仓储、LLM、biz 桥接、配置、检索器、限流器、记忆/摘要存储与任务发送器。
    #
    # 【执行流程】把各依赖存到实例属性;限流器未传时用 group_agent_rate_limit_per_min 新建 AgentRateLimiter;
    # memory_retriever 等可选依赖允许为 None,后续调用前按 None 降级。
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
        memory_retriever: Any | None = None,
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
        self._memory_retriever = memory_retriever

    # 【RAG-39】处理一条 group_mention 事件:逐个被 @ 的 bot 隔离应答。
    #
    # 【执行流程】校验 botUserIds/conversationId/serverMsgId;缺 groupId 时从 conversationId 解析;
    # 归一化 bot id 后遍历 botUserIds 逐个调 _reply_one(见 RAG-40 起),单个 bot 异常只记日志,
    # 不影响同一事件里其他被 @ 的 bot。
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

    # 【RAG-206】以触发消息 seq 为锚点向前拉取最多两页群消息,返回升序消息与是否完整标记。
    #
    # 【执行流程】limit 取 group_agent_context_limit(默认 40),beforeSeq=eventSeq+1;最多翻两页,
    # 第一页若有 hasMore 且过滤后有效文本不足尾窗目标数才继续翻第二页,否则标记 complete=False;
    # 按 (seq,id) 去重排序返回(消息列表, 是否完整);第二页失败降级用已拉第一页。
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
                # 还有更早消息未拉取: 窗口不完整(供 gap 检测标注更早未覆盖段)
                complete = False
                break
            if has_more:
                complete = False
            break
        messages = sorted(by_key.values(), key=lambda m: (_message_seq(m), _message_id(m)))
        return messages, complete

    # 【RAG-207】读该 Agent 在该会话的滚动摘要正文与 summarized_through_seq,失败降级返回空。
    #
    # 【执行流程】summary_store 未装配返回 (None,None);调 get_summary,异常记 warn 返回空;
    # 无行返回空;空摘要正文但保留水位时返回 (None, watermark),否则返回 (summary, through_seq)。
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
        through_seq = int(through) if through is not None else None
        if not summary:
            # 摘要正文为空但仍保留水位,避免 gap 检测把已覆盖区间当未摘要重复桥接
            return None, through_seq
        return summary, through_seq

    # 【RAG-238】读取 active 群记忆并按 query 选择注入 prompt 的条目,失败降级为空。
    #
    # 【执行流程】memory_store 未装配返回 [];调 get_active_memories(limit=配置上限)取行,
    # 再交 select_memories_for_prompt 按查询/条数/字符预算筛选;异常记 warn 返回 []。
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

    # 【RAG-239】用配置的温度与最大输出 token 调 LlmClient.chat_with_usage 生成回复。
    #
    # 【执行流程】读取 group_agent_temperature(可为空)与 group_agent_max_tokens,调用 chat_with_usage
    # 并返回结果对象;异常由调用方处理。
    async def _call_llm(self, messages: list[ChatCompletionMessageParam]) -> Any:
        return await self._llm.chat_with_usage(
            messages,
            temperature=getattr(self._settings, "group_agent_temperature", None),
            max_tokens=getattr(self._settings, "group_agent_max_tokens", None),
        )

    # 【RAG-208】在回复前用带超时的方式同步执行一轮摘要任务,用于大 gap 场景。
    #
    # 【执行流程】临时用当前 summary_store/repo/llm/biz/settings 构造 SummaryService;
    # 超时取 group_agent_gap_sync_summary_timeout_seconds(默认 6 秒,最小 0.1);
    # asyncio.wait_for(service.run_job(agent_id, group_id), timeout) 并返回统计;超时/异常由调用方降级。
    #
    # 【潜在问题/优化方向】在应答请求路径里同步等 LLM 摘要,最长 6 秒会直接拉长回复延迟;
    # 且 wait_for 超时取消时底层 LLM 请求可能仍在占用连接,建议评估异步化或更短超时。
    async def _run_sync_gap_summary(self, agent_id: int, group_id: int) -> dict[str, Any]:
        """大 gap 回复前同步限时摘要(带超时;失败/超时由调用方退回桥接+缺口提示)."""
        import asyncio

        from rag_server.modules.agents.summary import SummaryService

        service = SummaryService(
            store=self._summary_store,  # type: ignore[arg-type]
            repo=self._repo,
            llm=self._llm,
            biz=self._biz,
            settings=self._settings,
        )
        timeout = float(
            getattr(self._settings, "group_agent_gap_sync_summary_timeout_seconds", 6.0)
        )
        return cast(
            dict[str, Any],
            await asyncio.wait_for(service.run_job(agent_id, group_id), timeout=max(0.1, timeout)),
        )

    # 【RAG-209】按配置与模型上下文窗口计算预算,调用 prompts.build_messages 生成本轮模型消息。
    #
    # 【执行流程】读取知识/历史/摘要/记忆/当前问题等所有预算配置;context_window_tokens>0 时计算能力上限
    # (原生窗口-输出预留-安全余量)并与配置预算取较小值;shrink=True 时进一步压缩历史/知识/摘要/记忆;
    # 调 build_messages 生成并写回 budget_mode/effective_input_tokens 等审计字段。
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
        gap_detection_enabled: bool = False,
        gap_unseen_before_msgs: int = 0,
        degrade_notice: str = "",
        memory_evidence: list[str] | None = None,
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
        configured_prompt_max = int(getattr(s, "group_agent_prompt_max_tokens", 16000))
        reserve_tokens = int(getattr(s, "group_agent_reserve_output_tokens", 512))
        max_output_tokens = int(getattr(s, "group_agent_max_tokens", 512))
        safety_tokens = int(getattr(s, "group_agent_model_safety_tokens", 256))
        context_window_tokens = int(getattr(s, "llm_context_window_tokens", 0) or 0)
        # 能力驱动预算: 有效输入预算 = min(配置输入预算, 原生窗口 - 输出预留 - 安全余量)
        prompt_max_tokens = configured_prompt_max
        budget_mode = "config"
        if context_window_tokens > 0:
            capability_input = (
                context_window_tokens - max(max_output_tokens, reserve_tokens) - safety_tokens
            )
            configured_input = max(1, configured_prompt_max - reserve_tokens)
            if capability_input > 0 and capability_input < configured_input:
                prompt_max_tokens = capability_input + reserve_tokens
                budget_mode = "capability_capped"
        if shrink:
            history_max_messages = min(history_max_messages, 2)
            history_max_chars = min(history_max_chars, 800)
            knowledge_max_chars = max(200, knowledge_max_chars // 2)
            knowledge_chunk_max = min(knowledge_chunk_max, max(200, knowledge_chunk_max // 2))
            summary_max = min(summary_max, 400)
            memory_max_chars = min(memory_max_chars, 300)
        messages = build_messages(
            msgs,
            asker_id=asker_id,
            instructions=instructions,
            knowledge=knowledge,
            bot_id=bot_id,
            group_name=group_name,
            member_names=member_names,
            current_message=current_text,
            current_message_id=current_msg_id,
            current_max_chars=int(getattr(s, "group_agent_current_max_chars", 3000)),
            current_middle_max_chars=int(
                getattr(s, "group_agent_current_middle_max_chars", 1200)
            ),
            current_middle_block_max_chars=int(
                getattr(s, "group_agent_current_middle_block_max_chars", 400)
            ),
            history_max_messages=history_max_messages,
            history_max_chars=history_max_chars,
            history_message_max_chars=history_message_max,
            knowledge_max_chars=knowledge_max_chars,
            knowledge_chunk_max_chars=knowledge_chunk_max,
            summary_text=summary_text,
            summary_max_chars=summary_max,
            summary_through_seq=summary_through_seq,
            gap_detection_enabled=gap_detection_enabled,
            gap_bridge_enabled=bool(getattr(s, "group_agent_gap_bridge_enabled", True)),
            gap_max_messages=int(getattr(s, "group_agent_gap_max_messages", 12)),
            gap_max_chars=int(getattr(s, "group_agent_gap_max_chars", 2000)),
            gap_message_max_chars=int(
                getattr(s, "group_agent_gap_message_max_chars", 300)
            ),
            gap_unseen_before_msgs=gap_unseen_before_msgs,
            degrade_notice=degrade_notice,
            memory_evidence=memory_evidence or (),
            evidence_max_chars=int(getattr(s, "l5_evidence_max_chars", 2000)),
            evidence_max_items=int(getattr(s, "l5_evidence_max_items", 12)),
            memory_items=memories,
            memory_max_chars=memory_max_chars,
            memory_max_items=memory_max_items,
            memory_item_max_chars=memory_item_max,
            prompt_max_tokens=prompt_max_tokens,
            reserve_output_tokens=reserve_tokens,
            audit=audit,
        )
        audit["prompt_budget_mode"] = budget_mode
        audit["model_context_window"] = context_window_tokens
        audit["prompt_config_max_tokens"] = configured_prompt_max
        audit["prompt_effective_input_tokens"] = max(1, prompt_max_tokens - reserve_tokens)
        return messages

    # 【RAG-240】通过 biz 桥接以 bot 身份发送回复并 @ 提问者,失败返回 False。
    #
    # 【执行流程】若 asker_id>0 则 mentions=[asker_id],否则 None;调用 send_message_bot,
    # client_msg_id 固定为 agent-reply-<serverMsgId>-<botId> 保证幂等;异常记 exception 返回 False。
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

    # 【RAG-210】回复成功后检查摘要缺口与记忆整理阈值,必要时投递后台任务,失败不阻塞。
    #
    # 【执行流程】job_sender 未装配返回 (False,False);摘要侧有 summary_store 时按 audit.gap_msgs>0 触发,
    # 否则按 pending 消息数/字符阈值兜底,发送 agent-summary 作业;记忆侧按 memory_trigger 阈值发送
    # agent-memory-manage 作业;两侧异常各自记 warn 不影响对方,返回两个入队标记。
    async def _maybe_enqueue_background_tasks(
        self,
        *,
        agent: Any,
        group_id: int,
        conv_id: str,
        msgs: list[dict[str, Any]],
        audit: dict[str, Any] | None = None,
    ) -> tuple[bool, bool]:
        """回复成功后检查摘要/记忆整理阈值并入队；失败只记日志不阻塞。

        摘要触发改为按“摘要水位之后、最近尾窗之前未覆盖的 gap”判断: gap>0 即入队,
        不再等 pending>16/4000;摘要管道未装配时保留旧阈值兜底。
        """
        summary_enqueued = False
        memory_enqueued = False
        if self._job_sender is None:
            return summary_enqueued, memory_enqueued
        settings = self._settings
        text_msgs = [m for m in msgs if _is_text_usable(m)]
        audit = audit or {}
        # L2 摘要触发
        try:
            gap_tracking = self._summary_store is not None
            gap_msgs = int(audit.get("gap_msgs", 0) or 0)
            gap_chars = int(audit.get("gap_chars", 0) or 0)
            gap_injected = int(audit.get("gap_injected_msgs", 0) or 0)
            if gap_tracking:
                watermark_raw = audit.get("summary_through_seq")
                watermark = int(watermark_raw) if watermark_raw is not None else 0
                pending = [m for m in text_msgs if _message_seq(m) > watermark]
                pending_chars = sum(len(_message_text(m)) for m in pending)
                should_summarize = gap_msgs > 0
            else:
                watermark = 0
                if self._summary_store is not None:
                    existing = await self._summary_store.get_summary(int(agent.id), conv_id)
                    if existing:
                        watermark = int(existing.get("summarized_through_seq") or 0)
                pending = [m for m in text_msgs if _message_seq(m) > watermark]
                pending_chars = sum(len(_message_text(m)) for m in pending)
                should_summarize = bool(pending) and (
                    len(pending)
                    > int(getattr(settings, "group_agent_summary_trigger_messages", 12))
                    or pending_chars
                    > int(getattr(settings, "group_agent_summary_trigger_chars", 3200))
                )
            if should_summarize:
                job = RunJob(
                    run_id=f"agent-summary-{int(agent.id)}-{group_id}",
                    user_id=int(agent.owner_user_id),
                    kind=RUN_JOB_KIND_AGENT_SUMMARY,
                )
                await self._job_sender.send(job)
                summary_enqueued = True
                logger.info(
                    "摘要任务已入队 agent=%s group=%s pending=%s chars=%s "
                    "gap_msgs=%s gap_chars=%s gap_injected_msgs=%s gap_tracking=%s",
                    agent.id,
                    group_id,
                    len(pending),
                    pending_chars,
                    gap_msgs,
                    gap_chars,
                    gap_injected,
                    gap_tracking,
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

    # 【RAG-211】处理一次 @bot 的应答:查 Agent、限流、拉消息、检索、组 prompt、调 LLM、发送并触发后台任务。
    #
    # 【执行流程】先查 active Agent、限流,按事件 seq 锚定拉消息并拉群资料;校验提问者非 bot 后定位当前问题原文
    # (拉取失败用事件体降级并注入数据完整性提示);读摘要/记忆并判断 gap;检索知识库与 L5 证据后组装 prompt;
    # 大 gap 时同步补摘要并重建 prompt;调 LLM(context-length 超限收缩重试),截断/清洗回复后发送并记录审计日志。
    #
    # 【潜在问题/优化方向】单轮流程很长且任何一步依赖失败都走降级分支,日志字段多;若拉取锚定消息失败会退化为仅当前问题作答,
    # 上下文缺失可能影响回答质量但不会报错。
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
        # 【RAG-40】定位 active Agent 并过滑动窗口限流,通过后按事件 seq 拉取群消息。
        #
        # 【执行流程】用 biz bot id 查 active Agent(不存在跳过);按 (agent_id, group_id) 调限流器,
        # 超限记 warn 跳过;通过后取事件 seq,调 _pull_anchored_messages 拉消息,失败置 pull_failed 降级。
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
        msgs_complete = True
        try:
            msgs, msgs_complete = await self._pull_anchored_messages(
                conv_id=conv_id, bot_id=bot_id, event_seq=event_seq
            )
        except Exception:
            logger.warning("拉取群消息失败,尝试按事件 payload 降级 conv=%s", conv_id, exc_info=True)
            msgs, pull_failed, msgs_complete = [], True, False

        group_name, member_names, member_types = await self._load_group_info(group_id, bot_id, conv_id)
        if asker_id > 0 and (asker_id in bot_ids or member_types.get(asker_id) == "bot"):
            logger.warning(
                "提问者为 bot,跳过应答(防互触发) conv=%s bot=%s asker=%s",
                conv_id,
                bot_id,
                asker_id,
            )
            return

        # 【RAG-44】拦 bot 提问者,定位触发消息的当前问题原文。
        #
        # 【执行流程】群资料里查 asker 是否 bot,是则跳过防互触发;按 serverMsgId 在拉到的消息里找当前消息,
        # 找不到/非文本再用事件 payload content 兜底,仍为空取最近真人文本;并判断事件正文是否被截断。
        current_raw = ""
        current_msg_id = server_msg_id if server_msg_id > 0 else None
        matched = next((m for m in msgs if _message_id(m) == server_msg_id), None)
        used_payload = False
        if matched is not None and _is_text_usable(matched):
            current_raw = _message_text(matched)
        elif payload_content_raw:
            current_raw = payload_content_raw
            used_payload = True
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

        payload_original_length = _as_int(payload.get("originalLength"), 0)
        event_truncated = (
            bool(payload.get("truncated"))
            or "中间截断" in payload_content_raw
            or (
                payload_content_raw
                and payload_original_length > 0
                and payload_original_length > len(payload_content_raw)
            )
        )
        db_fetch_degraded = bool(pull_failed or not msgs or (used_payload and event_truncated))
        degrade_notice = ""
        if used_payload and event_truncated:
            original_hint = (
                f"原始约 {payload_original_length} 字，"
                if payload_original_length > 0
                else ""
            )
            degrade_notice = (
                "本次未能从消息库读取完整原文，只能看到事件通知携带的截断预览"
                f"（{original_hint}中间内容可能缺失）。若回答依赖未展示内容，请明确说明无法确认，不要假设全文。"
            )
        elif pull_failed or not msgs:
            degrade_notice = (
                "本次未能从消息库读取消息历史/完整原文，只能依据事件通知中的当前消息作答；"
                "可能缺少上下文，请勿假设未提供的信息。"
            )

        current_text = clean_query_text(current_raw)
        current_max_chars = int(getattr(self._settings, "group_agent_current_max_chars", 3000))
        query, _query_meta = build_current_question_view(
            current_text,
            current_max_chars,
            middle_max_chars=int(getattr(self._settings, "group_agent_current_middle_max_chars", 1200)),
            middle_block_max_chars=int(
                getattr(self._settings, "group_agent_current_middle_block_max_chars", 400)
            ),
        )
        if not query:
            query = clean_query_text(_fallback_query(msgs, bot_ids=bot_ids, member_types=member_types))
        # 【RAG-305】检索 query 与长消息展示视图分离:用 query_processor 抽取问题段/规则改写,
        # 不再把头+中+尾截断视图直接送检索;展示视图 query 仍用于生成本轮上下文。
        history_items: list[dict[str, str]] = []
        for msg in msgs[-8:]:
            if current_msg_id is not None and _message_id(msg) == current_msg_id:
                continue
            content = clean_query_text(_message_text(msg))
            if content:
                history_items.append({"role": "user", "content": content})
        processed_retrieval = await process_retrieval_query(
            current_text or query,
            history=history_items,
            mode=str(getattr(self._settings, "knowledge_query_rewrite_mode", "rule") or "off"),
            llm=self._llm,
            timeout_ms=int(getattr(self._settings, "knowledge_query_rewrite_timeout_ms", 1500) or 1500),
            max_chars=int(getattr(self._settings, "knowledge_query_rewrite_max_chars", 300) or 300),
            history_turns=int(getattr(self._settings, "knowledge_query_rewrite_history_turns", 4) or 4),
            cache_ttl_s=int(
                getattr(self._settings, "knowledge_query_rewrite_cache_ttl_s", 3600) or 3600
            ),
        )
        retrieval_query = processed_retrieval.retrieval_query or query

        summary_text, summary_through_seq = await self._read_summary(int(agent.id), conv_id)
        gap_detection_enabled = self._summary_store is not None
        gap_unseen_before = 0
        if gap_detection_enabled and not msgs_complete:
            seqs = [s for s in (_message_seq(m) for m in msgs) if s > 0]
            if seqs:
                watermark = int(summary_through_seq) if summary_through_seq is not None else 0
                gap_unseen_before = max(0, min(seqs) - 1 - watermark)
        memories = await self._read_memories(int(agent.id), group_id, query)

        # 【RAG-45】设定计费归属,检索知识库与 L5 分层记忆证据,失败都容错降级。
        #
        # 【执行流程】把计费用户 contextvar 设为 Agent 所有者;有 retriever 时查授权知识库(异常置空),
        # 有 memory_retriever 时查 L5 证据并记录审计(异常置空证据并标记 assembler_error)。
        token = billing_local_user_id.set(int(agent.owner_user_id))
        context_length_retry = False
        context_length_failed = False
        summary_sync_attempted = False
        summary_sync_updated = False
        summary_sync_status = ""

        def _base_audit() -> dict[str, Any]:
            return {
                "db_fetch_degraded": db_fetch_degraded,
                "event_truncated": bool(event_truncated),
                "event_preview_used": bool(used_payload),
                "payload_original_length": int(payload_original_length),
                "gap_unseen_before_msgs_input": int(gap_unseen_before),
            }

        audit: dict[str, Any] = _base_audit()
        memory_evidence: list[str] = []
        l5_audit: dict[str, Any] = {}
        result: Any = None
        try:
            knowledge: list[RetrievedChunk] = []
            if query and self._retriever is not None:
                try:
                    knowledge = await self._retriever.retrieve_for_agent(
                        int(agent.id),
                        int(agent.owner_user_id),
                        retrieval_query,
                        self._settings.rag_top_k,
                        expand_context=True,
                    )
                except Exception:
                    logger.warning("Agent 知识检索失败,降级不注入 agent=%s", agent.id, exc_info=True)
                    knowledge = []

            if self._memory_retriever is not None and query:
                try:
                    l5 = await self._memory_retriever.retrieve(
                        agent_id=int(agent.id),
                        group_id=int(group_id),
                        conversation_id=conv_id,
                        query=query,
                    )
                    memory_evidence = list(l5.get("evidence_lines") or [])
                    l5_audit = {
                        "l5_counts": l5.get("counts") or {},
                        "l5_cited_sources": l5.get("cited_sources") or [],
                        "l5_degraded_channels": l5.get("degraded_channels") or [],
                        "l5_deep_search_triggered": bool(l5.get("deep_search_triggered")),
                        "l5_deep_search_scanned_chunks": int(
                            l5.get("deep_search_scanned_chunks", 0) or 0
                        ),
                    }
                except Exception:
                    logger.warning(
                        "L5 分层记忆检索失败,降级不注入 agent=%s", agent.id, exc_info=True
                    )
                    memory_evidence = []
                    l5_audit = {
                        "l5_counts": {},
                        "l5_cited_sources": [],
                        "l5_degraded_channels": ["assembler_error"],
                        "l5_deep_search_triggered": False,
                        "l5_deep_search_scanned_chunks": 0,
                    }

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
                    gap_detection_enabled=gap_detection_enabled,
                    gap_unseen_before_msgs=gap_unseen_before,
                    degrade_notice=degrade_notice,
                    memory_evidence=memory_evidence,
                ),
            )
            # 大 gap(桥接装不下)在回复前同步限时摘要,避免当轮缺失;失败/超时退回桥接+缺口提示
            if (
                gap_detection_enabled
                and bool(getattr(self._settings, "group_agent_gap_sync_summary_enabled", True))
                and int(audit.get("gap_omitted_msgs", 0) or 0) > 0
            ):
                summary_sync_attempted = True
                try:
                    sync_stats = await self._run_sync_gap_summary(int(agent.id), group_id)
                    summary_sync_status = str(sync_stats.get("status") or "")
                    summary_sync_updated = (
                        int(sync_stats.get("batches", 0) or 0) > 0
                        or summary_sync_status == "updated"
                    )
                except Exception:
                    summary_sync_status = "timeout_or_error"
                    logger.warning(
                        "回复前同步 gap 摘要失败/超时,退回原文桥接+缺口提示 agent=%s group=%s "
                        "gap_omitted=%s",
                        agent.id,
                        group_id,
                        audit.get("gap_omitted_msgs"),
                        exc_info=True,
                    )
                if summary_sync_updated:
                    new_summary_text, new_summary_through = await self._read_summary(
                        int(agent.id), conv_id
                    )
                    summary_text, summary_through_seq = new_summary_text, new_summary_through
                    if gap_detection_enabled and not msgs_complete:
                        seqs = [s for s in (_message_seq(m) for m in msgs) if s > 0]
                        if seqs:
                            new_wm = (
                                int(summary_through_seq)
                                if summary_through_seq is not None
                                else 0
                            )
                            gap_unseen_before = max(0, min(seqs) - 1 - new_wm)
                    audit = _base_audit()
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
                            gap_detection_enabled=gap_detection_enabled,
                            gap_unseen_before_msgs=gap_unseen_before,
                            degrade_notice=degrade_notice,
                            memory_evidence=memory_evidence,
                        ),
                    )
            # 【RAG-48】调用 LLM 生成回复,遇到上下文超限时收缩预算重试一次。
            #
            # 【执行流程】先调 _call_llm(prompt);若异常属于 context-length 错误,用 shrink=True 重建
            # prompt 再调一次;仍失败置 context_length_failed,后续发送固定过长提示。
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
                retry_audit: dict[str, Any] = _base_audit()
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
                        gap_detection_enabled=gap_detection_enabled,
                        gap_unseen_before_msgs=gap_unseen_before,
                        degrade_notice=degrade_notice,
                        memory_evidence=memory_evidence,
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

        audit["gap_sync_summary_attempted"] = summary_sync_attempted
        audit["gap_sync_summary_updated"] = summary_sync_updated
        audit["gap_sync_summary_status"] = summary_sync_status
        audit.update(l5_audit)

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
        # 【RAG-49】截断并清洗回复后以 bot 身份发送并 @ 提问者,成功后入队后台任务。
        #
        # 【执行流程】按句边界截断到 reply_max_chars,再 sanitize_false_promise 清理虚假记忆承诺;
        # 调 _send_reply(clientMsgId 固定 agent-reply-<serverMsgId>-<botId> 幂等)发送,失败直接返回;
        # 成功后调 _maybe_enqueue_background_tasks 入队摘要/记忆整理并记录审计日志。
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
            audit=audit,
        )
        logger.info(
            "Agent 已回复 conv=%s bot=%s agent=%s group=%s server_msg_id=%s seq=%s "
            "prompt_tokens=%s completion_tokens=%s latency_ms=%s model=%s "
            "current_truncated=%s current_question_included=%s history_msgs_kept=%s "
            "history_msgs_dropped=%s history_chars=%s knowledge_kept=%s knowledge_dropped=%s "
            "knowledge_chars=%s summary_used=%s summary_chars=%s memory_used=%s memory_chars=%s "
            "prompt_trimmed=%s prompt_estimated_tokens=%s context_length_retry=%s "
            "context_length_failed=%s false_promise_sanitized=%s summary_enqueued=%s "
            "memory_manage_enqueued=%s current_original_chars=%s current_kept_head_chars=%s "
            "current_kept_tail_chars=%s current_middle_kept_chars=%s "
            "current_middle_dropped_chars=%s current_middle_blocks=%s "
            "summary_through_seq=%s history_first_seq=%s gap_msgs=%s gap_chars=%s "
            "gap_injected_msgs=%s gap_injected_chars=%s gap_omitted_msgs=%s "
            "gap_unseen_before_msgs=%s gap_first_seq=%s gap_last_seq=%s "
            "db_fetch_degraded=%s event_truncated=%s event_preview_used=%s "
            "prompt_budget_mode=%s model_context_window=%s prompt_effective_input_tokens=%s "
            "degrade_notice_injected=%s gap_sync_summary_attempted=%s "
            "gap_sync_summary_updated=%s gap_sync_summary_status=%s "
            "l5_evidence_used=%s l5_counts=%s l5_cited=%s l5_deep_search=%s "
            "l5_degraded_channels=%s",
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
            audit.get("current_original_chars"),
            audit.get("current_kept_head_chars"),
            audit.get("current_kept_tail_chars"),
            audit.get("current_middle_kept_chars"),
            audit.get("current_middle_dropped_chars"),
            audit.get("current_middle_selected_blocks"),
            audit.get("summary_through_seq"),
            audit.get("history_first_seq"),
            audit.get("gap_msgs"),
            audit.get("gap_chars"),
            audit.get("gap_injected_msgs"),
            audit.get("gap_injected_chars"),
            audit.get("gap_omitted_msgs"),
            audit.get("gap_unseen_before_msgs"),
            audit.get("gap_first_seq"),
            audit.get("gap_last_seq"),
            audit.get("db_fetch_degraded"),
            audit.get("event_truncated"),
            audit.get("event_preview_used"),
            audit.get("prompt_budget_mode"),
            audit.get("model_context_window"),
            audit.get("prompt_effective_input_tokens"),
            audit.get("degrade_notice_injected"),
            audit.get("gap_sync_summary_attempted"),
            audit.get("gap_sync_summary_updated"),
            audit.get("gap_sync_summary_status"),
            audit.get("l5_evidence_used"),
            audit.get("l5_counts"),
            len(audit.get("l5_cited_sources") or []),
            audit.get("l5_deep_search_triggered"),
            audit.get("l5_degraded_channels"),
            extra={
                "agent_id": int(agent.id),
                "group_id": int(group_id),
                "conversation_id": conv_id,
                "server_msg_id": int(server_msg_id),
                "asker_id": int(asker_id),
            },
        )

    # 【RAG-42】拉取群名与成员昵称/类型;失败降级为空不阻塞应答。
    #
    # 【执行流程】调 biz.pull_group_info 取 data,遍历 members 收集 userId→昵称/类型
    # (缺 nickname 回落 username);异常记 warn 返回 ("", {}, {})。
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
