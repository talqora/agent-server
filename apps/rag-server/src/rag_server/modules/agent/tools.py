"""工具注册表:集中声明 agent 可用的全部工具,并按名取用。

与 Node 版对齐(apps/node-server/src/modules/agent/tool.registry.ts):
- 每个工具是 {schema, run} 对,捕获注入的 Retriever / Session / LLM 依赖;
- 所有读用户数据的工具都按 ctx.user_id 过滤(多租户隔离);
- 语义检索复用唯一检索入口 RagRetriever(user 过滤写死在其中)。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from agent_core.llm import ChatCompletionMessageParam, LlmClient
from openai.types.chat import ChatCompletionToolParam
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import Document, DocumentChunk
from rag_server.modules.bridge.client import BizClient
from rag_server.modules.chat_index.service import ChatIndexService
from rag_server.shared.retrieval import RagRetriever

# 喂回模型的工具结果上限,防单条工具输出塞爆上下文
MAX_DOC_CHARS = 6000


def _fmt_time(unix: int) -> str:
    """unix 秒 → 'MM-DD HH:MM'(失败回 0 的显示为 '--')。"""
    if not unix:
        return "--"
    try:
        import time

        return time.strftime("%m-%d %H:%M", time.localtime(unix))
    except (OverflowError, OSError, ValueError):
        return "--"


def _msg_unix(msg: dict[str, Any]) -> int:
    """biz 消息时间戳(ISO8601)→ unix 秒;失败回 0。"""
    raw = msg.get("timestamp") or msg.get("createdAt")
    if not raw:
        return 0
    try:
        from datetime import datetime

        return int(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except (ValueError, TypeError):
        return 0


@dataclass(frozen=True)
class ToolContext:
    user_id: int
    run_id: str
    # 服务委托(OBO)声明:worker 以服务身份调 biz 时声明的被代理用户(biz 用户 id)。
    # 来源:run.user_id(本地 id)经 user_store.find_subject_by_id 反查——
    # run 由 HTTP 层验签用户 token 后创建,本身就是「用户已授权」的持久化证据;
    # 取不到(非联合用户)时 chat_history 中性降级。设计见
    # 《17-Agent服务间授权与凭证边界设计》。
    act_as: int | None = None


@dataclass(frozen=True)
class AgentTool:
    name: str
    schema: ChatCompletionToolParam
    run: Callable[[dict[str, Any], ToolContext], Awaitable[str]]


def _as_string(value: Any) -> str:
    """LLM 给的工具参数是任意 JSON,非字符串一律当空串,避免 [object Object]。"""
    return value if isinstance(value, str) else ""


class ToolRegistry:
    # 【RAG-26】启动时把四个工具注册成"名字 → (schema, 执行函数)"的字典。
    #
    # 【执行流程】构造函数里依次调 _retrieve_knowledge / _list_documents /
    # _summarize_document / _organize,每个返回一个 AgentTool(schema 是给模型看的 JSON,
    # run 是捕获了 session_factory、llm、retriever 的协程),再按 name 建 dict;
    # schemas() 原样返回全部 schema 供 chat_with_tools 使用,get(name) 供执行时按名查找。
    # 所有读库工具都按 ctx.user_id 过滤,语义检索统一走 RagRetriever(租户过滤写死在里面)。
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LlmClient,
        retriever: RagRetriever,
        default_top_k: int,
        chat_index: ChatIndexService | None = None,
        biz_client: BizClient | None = None,
        chat_top_k: int = 6,
    ) -> None:
        self._sf = session_factory
        self._llm = llm
        self._retriever = retriever
        self._default_top_k = default_top_k
        self._chat_index = chat_index
        self._biz = biz_client
        self._chat_top_k = chat_top_k
        tools: list[AgentTool] = [
            self._retrieve_knowledge(),
            self._list_documents(),
            self._summarize_document(),
            self._organize(),
        ]
        # 聊天参考工具(S3):仅当索引/通道装配后才注册(未装配则工具缺席,模型不会调用)
        if chat_index is not None:
            tools.append(self._chat_search())
        if biz_client is not None:
            tools.append(self._chat_history())
        self._tools: dict[str, AgentTool] = {t.name: t for t in tools}

    def schemas(self) -> list[ChatCompletionToolParam]:
        """全部工具的 schema,直接喂给 chat_with_tools。"""
        return [t.schema for t in self._tools.values()]

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    # ── S3 聊天参考工具 ──

    def _chat_search(self) -> AgentTool:
        """chat_search:在用户聊天索引里语义检索(方案 §4.3 L2 全局检索)。"""

        async def run(args: dict[str, Any], ctx: ToolContext) -> str:
            query = _as_string(args.get("query")).strip()
            if not query:
                return "错误:query 不能为空"
            if not await self._chat_index.is_index_enabled(ctx.user_id):  # type: ignore[union-attr]
                return "用户尚未开启「参考我的聊天记录」,没有可检索的聊天内容。"
            hits = await self._chat_index.search(  # type: ignore[union-attr]
                ctx.user_id, query, self._chat_top_k
            )
            if not hits:
                return "没有在聊天记录中检索到相关内容。"
            lines = []
            for i, h in enumerate(hits, start=1):
                when = _fmt_time(h.sent_at)
                scope = "私聊" if h.is_private else "群聊"
                lines.append(f"[c{i}] ({scope} {h.conversation_id},时间 {when}) {h.content}")
            return "在用户聊天记录中检索到以下片段(回答时如引用请用 [cN] 编号标注):\n" + "\n".join(
                lines
            )

        return AgentTool(
            name="chat_search",
            schema={
                "type": "function",
                "function": {
                    "name": "chat_search",
                    "description": (
                        "在用户开启的聊天记录索引中做语义检索,命中用户的聊天原文片段"
                        "(带会话与时间)。用户问「我聊过什么/我之前说过」这类回忆性问题时使用;"
                        "需要先了解用户某次聊天内容时可先检索再按会话取窗口。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "检索关键词或问题"}
                        },
                        "required": ["query"],
                    },
                },
            },
            run=run,
        )

    def _chat_history(self) -> AgentTool:
        """chat_history:按会话/关键词取最近聊天窗口(方案 §4.3 L1 会话窗口)。

        鉴权链路(服务委托 OBO):worker 以服务身份(X-Agent-Token)调 biz,
        显式声明 actAs;biz 校验服务身份 → actAs 是存活真人 → 会话成员,
        工具无法越权拉他人会话。
        """

        async def run(args: dict[str, Any], ctx: ToolContext) -> str:
            act_as = ctx.act_as
            if act_as is None or self._biz is None:
                # 中性降级:不向模型暴露内部鉴权细节(否则会被原样转述给用户),
                # 引导它改用其它工具或如实说信息暂不可用
                return "(聊天原文暂时无法访问:内部授权未就绪。请基于 chat_search 检索结果或其它工具的信息回答,不要向用户提及此提示。)"
            conv_id = _as_string(args.get("conversationId")).strip()
            keyword = _as_string(args.get("keyword")).strip()
            if not conv_id and not keyword:
                return "错误:conversationId 与 keyword 至少提供一个"
            if not conv_id:
                # 按关键词在会话列表里定位(标题 / 单聊对方名)
                try:
                    resp = await self._biz.pull_conversations_for(act_as)
                except Exception:
                    return "拉取会话列表失败"
                convs = resp.get("data") or []
                kw = keyword.lower()
                matched = [
                    c
                    for c in convs
                    if kw
                    in (
                        str(c.get("title") or "")
                        + " "
                        + str(c.get("peerName") or "")
                        + " "
                        + str(c.get("peerId") or "")
                    ).lower()
                ][:3]
                if not matched:
                    return f"没有找到与「{keyword}」匹配的会话。"
                conv_id = str(matched[0].get("conversationId") or "")
            try:
                resp = await self._biz.pull_messages_for(
                    conv_id, limit=20, before_seq=0, act_as=act_as
                )
            except Exception:
                return f"拉取会话 {conv_id} 的消息失败"
            msgs = resp.get("data") or []
            if not msgs:
                return f"会话 {conv_id} 没有文本消息。"
            lines = [
                f"[{_fmt_time(_msg_unix(m))}] 成员{m.get('sender_id')}: {m.get('content')}"
                for m in msgs
                if (m.get("type") in (None, "text")) and str(m.get("content") or "").strip()
            ]
            if not lines:
                return f"会话 {conv_id} 没有文本消息。"
            return f"会话 {conv_id} 最近 {len(lines)} 条消息(时间从早到晚):\n" + "\n".join(lines)

        return AgentTool(
            name="chat_history",
            schema={
                "type": "function",
                "function": {
                    "name": "chat_history",
                    "description": (
                        "拉取某个聊天会话的最近消息原文。用户提到具体的人或群"
                        "(如「我和 X 聊了什么」「群里最近在讨论什么」)时,用 keyword 定位;"
                        "已通过 chat_search 拿到会话编号时用 conversationId 直接取窗口。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "conversationId": {
                                "type": "string",
                                "description": "会话编号(形如 single_1_2 / group_3),与 keyword 二选一",
                            },
                            "keyword": {
                                "type": "string",
                                "description": "按会话标题或对方昵称定位会话的关键词",
                            },
                        },
                    },
                },
            },
            run=run,
        )

    # ── 工具实现 ──

    # 【RAG-27】retrieve_knowledge 工具:语义检索用户资料,带编号返回命中片段。
    #
    # 【执行流程】取 query(非字符串一律当空串,因为模型可能给错类型),空就返回错误文本
    # 让模型改参数;否则调 RagRetriever.retrieve(user_id, query, rag_top_k) —— 租户过滤在
    # 检索器里写死;无命中返回"没有检索到相关资料",有命中拼成"[序号] (文档 id) 正文",
    # 让模型能按编号引用来源,而不是笼统说"根据资料"。
    def _retrieve_knowledge(self) -> AgentTool:
        async def run(args: dict[str, Any], ctx: ToolContext) -> str:
            query = _as_string(args.get("query")).strip()
            if not query:
                return "错误:query 不能为空"
            chunks = await self._retriever.retrieve(ctx.user_id, query, self._default_top_k)
            if not chunks:
                return "没有检索到相关资料。"
            return "\n\n".join(
                f"[{i + 1}] (文档 {c.document_id}) {c.content}" for i, c in enumerate(chunks)
            )

        return AgentTool(
            name="retrieve_knowledge",
            schema={
                "type": "function",
                "function": {
                    "name": "retrieve_knowledge",
                    "description": (
                        "在用户的个人知识库中按语义检索相关片段,返回命中的资料文本及其文档编号。"
                        "回答涉及资料内容的问题时优先用它。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "检索关键词或问题"}
                        },
                        "required": ["query"],
                    },
                },
            },
            run=run,
        )

    # 【RAG-28】list_documents 工具:列出本人全部文档的编号、文件名、状态与片段数。
    #
    # 【执行流程】开 session 按 user_id 查 Document、created_at 倒序(最新上传在前);
    # 一条都没有就返回"还没有上传任何文档",否则每行拼"文档 id:文件名(状态 x,y 片段)"。
    # 模型通常先调它拿到编号,再用 summarize_document 逐个概括,所以 id 必须和摘要工具对得上。
    def _list_documents(self) -> AgentTool:
        async def run(_args: dict[str, Any], ctx: ToolContext) -> str:
            async with self._sf() as session:
                docs = (
                    await session.scalars(
                        select(Document)
                        .where(Document.user_id == ctx.user_id)
                        .order_by(Document.created_at.desc())
                    )
                ).all()
            if not docs:
                return "用户还没有上传任何文档。"
            return "\n".join(
                f"文档 {d.id}:{d.filename}(状态 {d.status},{d.chunk_count} 片段)" for d in docs
            )

        return AgentTool(
            name="list_documents",
            schema={
                "type": "function",
                "function": {
                    "name": "list_documents",
                    "description": (
                        "列出用户已上传的全部文档(编号、文件名、摄取状态、片段数)。"
                        "需要先了解用户有哪些资料时调用。"
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            run=run,
        )

    # 【RAG-29】summarize_document 工具:取某个文档的前 20 个片段,叫 LLM 概括要点。
    #
    # 【执行流程】先把 documentId 转 int(转不动就返回错误文本,让模型改参数);查文档时
    # 同时带 id 和 user_id 条件,查不到就返回"不存在或无权访问",防止拿别人的 id 越权读;
    # 再按 chunk_index 顺序取前 20 段,拼文本后截到 6000 字(防塞爆上下文)喂给 llm.chat,
    # 系统提示限定 3-5 句且只输出概括本身;结果带上文档名返回,便于模型引用。
    def _summarize_document(self) -> AgentTool:
        async def run(args: dict[str, Any], ctx: ToolContext) -> str:
            try:
                document_id = int(args.get("documentId"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return "错误:documentId 必须是整数"
            async with self._sf() as session:
                doc = await session.scalar(
                    select(Document).where(
                        Document.id == document_id, Document.user_id == ctx.user_id
                    )
                )
                if doc is None:
                    return f"错误:文档 {document_id} 不存在或无权访问"
                chunks = (
                    await session.scalars(
                        select(DocumentChunk)
                        .where(
                            DocumentChunk.document_id == document_id,
                            DocumentChunk.user_id == ctx.user_id,
                        )
                        .order_by(DocumentChunk.chunk_index)
                        .limit(20)
                    )
                ).all()
            if not chunks:
                return f"文档 {document_id}({doc.filename})还没有可用片段(可能尚未摄取完成)。"
            text = "\n".join(c.content for c in chunks)[:MAX_DOC_CHARS]
            messages: list[ChatCompletionMessageParam] = [
                {
                    "role": "system",
                    "content": "用 3-5 句话概括下面文档内容的要点,只输出概括本身。",
                },
                {"role": "user", "content": text},
            ]
            summary = await self._llm.chat(messages)
            return f"文档 {document_id}({doc.filename})摘要:\n{summary}"

        return AgentTool(
            name="summarize_document",
            schema={
                "type": "function",
                "function": {
                    "name": "summarize_document",
                    "description": "概括某一个文档的要点。传入 list_documents 返回的文档编号。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "documentId": {"type": "integer", "description": "文档编号"}
                        },
                        "required": ["documentId"],
                    },
                },
            },
            run=run,
        )

    # 【RAG-30】organize 工具:按文件名关键词把"某一类"文档先圈出来。
    #
    # 【执行流程】取 keyword(空则返回错误文本让模型改参数),用 ilike 做不区分大小写的
    # 模糊匹配,并同样限定 user_id,按创建时间倒序;命中行的格式与 list_documents 一致
    # (文档 id:文件名(状态,片段数)),于是模型可以拿着编号继续逐个 summarize_document,
    # 形成"先筛类、再逐个摘要"的两步编排。
    def _organize(self) -> AgentTool:
        async def run(args: dict[str, Any], ctx: ToolContext) -> str:
            keyword = _as_string(args.get("keyword")).strip()
            if not keyword:
                return "错误:keyword 不能为空"
            async with self._sf() as session:
                docs = (
                    await session.scalars(
                        select(Document)
                        .where(
                            Document.user_id == ctx.user_id,
                            Document.filename.ilike(f"%{keyword}%"),
                        )
                        .order_by(Document.created_at.desc())
                    )
                ).all()
            if not docs:
                return f"没有文件名包含「{keyword}」的文档。"
            return "\n".join(
                f"文档 {d.id}:{d.filename}(状态 {d.status},{d.chunk_count} 片段)" for d in docs
            )

        return AgentTool(
            name="organize",
            schema={
                "type": "function",
                "function": {
                    "name": "organize",
                    "description": (
                        '按关键词筛选用户文档(匹配文件名),用于把"某一类"文档先圈出来,'
                        "再逐个 summarize_document。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "keyword": {
                                "type": "string",
                                "description": "用于匹配文件名的关键词",
                            }
                        },
                        "required": ["keyword"],
                    },
                },
            },
            run=run,
        )
