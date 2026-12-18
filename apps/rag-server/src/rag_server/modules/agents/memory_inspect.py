"""Agent 持久化记忆查看存储(只读)。

只做查询与序列化:按当前 Agent 的 active agent_group_scope 隔离群范围,再读摘要/事实/线程/分块。
所有方法都不写库、不调外部服务,供 router 的只读端点直接调用。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    AgentConversationSummary,
    AgentGroupScope,
    AgentMemory,
    ConversationFact,
    ConversationThread,
    MessageChunk,
    ProcessingWatermark,
    SummaryNode,
    ThreadMessage,
)
from rag_server.errors import BadRequestError, NotFoundError

# facts 端点允许的 status 取值(其余传 BadRequestError)。
FACT_STATUSES = ("active", "disputed", "superseded")
# chunks 端点允许的 status 取值。
CHUNK_STATUSES = ("active", "stale")


# 【RAG-249】把数据库时间字段安全转成 ISO 字符串。
#
# 【执行流程】先判断为 None 直接返回 None;是 datetime(含日期)就调用 isoformat,
# 是 str 就原样返回(某些列可能被上游写成字符串),其它类型用 str 兜底。
#
# 【潜在问题/优化方向】datetime 与 str 精度不一致(Decimal/日期类型缺失),仅做安全转换不做时区归一,
# 若上游有非 utf8/非 ISO 字符串前端解析会失败,可在调用方统一转 UTC。
def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)


# 【RAG-250】把任意值安全转成 int,失败返回默认值。
#
# 【执行流程】先判断为 None 直接返回 default;再用 int(value) 抛出异常时兜底 default。
#
# 【潜在问题/优化方向】None 与非法字符串都映射到 default,调用方无法区分"缺省 0"和"非法值",
# 因为只用于展示层聚合数字,可以接受。
def _as_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# 【RAG-274】把 JSON ID 列表字段序列化成面向用户的合法 ID 列表,不伪造 0。
#
# 【执行流程】先把字段规整成 list(_as_list);逐项尝试 int(item),只有转换成功且 > 0 的项才保留,
# 顺序不变;非数字、<=0、布尔(bool 是 int 子类需显式排除)等非法项直接忽略;非 list/tuple 字段返回 []。
#
# 【潜在问题/优化方向】与 _as_int 不同,这里不产出 0 兜底(避免前端展示「消息 0」),
# 聚合计数仍走 _as_int 不受影响;持久化脏数据会被静默丢弃,若需排查脏数据可在日志层单独记录。
def _id_list(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[int] = []
    for item in value:
        if isinstance(item, bool):
            continue
        try:
            parsed = int(item)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            result.append(parsed)
    return result


# 【RAG-251】把可空 JSON 列表字段规整为 list,避免 None 直接给前端。
#
# 【执行流程】None 直接返回新空列表;是 list 就原样返回;其它类型(list 外)尝试转成 list。
def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


# 【RAG-252】把可空 JSON 对象字段规整为 dict。
#
# 【执行流程】是 dict 就原样返回,否则返回新的空 dict。
def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class AgentMemoryInspectStore:
    # 【RAG-253】保存异步 SQLAlchemy 会话工厂,供所有只读查询创建会话。
    #
    # 【执行流程】只把 session_factory 存到 self._sf,不做连接或校验。
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # 【RAG-254】查当前 Agent 的 active 群 scope,(可带 group_id 过滤),按 group_id 升序。
    #
    # 【执行流程】在 agent_group_scopes 上过滤 agent_id、status='active',传 group_id 时再加一条等值条件;
    # 返回 ORM 行列表,scope_id 由调用方拼成 f"{agent_id}:{group_id}" 不在库里存。
    #
    # 【潜在问题/优化方向】group_id 不属于该 Agent 时返回空列表,路由层需按空集合提前返回,避免空 IN 查询。
    async def _scopes(
        self, session: AsyncSession, agent_id: int, group_id: int | None
    ) -> list[AgentGroupScope]:
        stmt = select(AgentGroupScope).where(
            AgentGroupScope.agent_id == int(agent_id),
            AgentGroupScope.status == "active",
        )
        if group_id is not None:
            stmt = stmt.where(AgentGroupScope.group_id == int(group_id))
        return list(await session.scalars(stmt.order_by(AgentGroupScope.group_id.asc())))

    # 【RAG-255】汇总当前 Agent 所有 active 群的数据量总览(无群时也返回完整空结构)。
    #
    # 【执行流程】在同一会话里先查 active scopes(按 group_id 升序);无 scope 时直接返回
    # groupCount=0 与全 0 totals;有 scope 时用各表的分组聚合 SQL(按 scope_id/group_id/conversation_id
    # 聚合)一次性算 counts 避免逐群 N+1,最后按群组装 groups 并累加 totals。
    #
    # 【潜在问题/优化方向】10 个聚合查询在同一 session 里不是统一事务快照,并发写入时 totals
    # 与明细可能短期不一致(只读观测面板可接受);后续可按需拆成多个视图或缓存。
    async def overview(self, agent_id: int) -> dict[str, Any]:
        aid = int(agent_id)
        totals: dict[str, int] = {
            "summaryNodes": 0, "summaries": 0,
            "memoryActiveCount": 0, "memoryTotalCount": 0,
            "factActiveCount": 0, "factTotalCount": 0,
            "threads": 0,
            "chunkActiveCount": 0, "chunkStaleCount": 0, "chunkTotalCount": 0,
        }
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, None)
            if not scopes:
                return {"agentId": aid, "groupCount": 0, "groups": [], "totals": totals}
            scope_ids = [f"{int(s.agent_id)}:{int(s.group_id)}" for s in scopes]
            conversation_ids = [s.conversation_id for s in scopes]

            node_rows = await session.execute(
                select(
                    SummaryNode.scope_id,
                    func.count(SummaryNode.id),
                    func.max(SummaryNode.level),
                )
                .where(
                    SummaryNode.scope_id.in_(scope_ids),
                    SummaryNode.status == "active",
                )
                .group_by(SummaryNode.scope_id)
            )
            node_stats = {str(r[0]): (_as_int(r[1]), _as_int(r[2])) for r in node_rows}
            wm_rows = list(
                await session.scalars(
                    select(ProcessingWatermark).where(
                        ProcessingWatermark.scope_type == "agent_group",
                        ProcessingWatermark.scope_id.in_(scope_ids),
                        ProcessingWatermark.view == "summary_tree",
                    )
                )
            )
            wm_by_scope = {w.scope_id: w for w in wm_rows}
            summary_rows = await session.execute(
                select(
                    AgentConversationSummary.conversation_id,
                    func.count(AgentConversationSummary.id),
                )
                .where(
                    AgentConversationSummary.agent_id == aid,
                    AgentConversationSummary.conversation_id.in_(conversation_ids),
                )
                .group_by(AgentConversationSummary.conversation_id)
            )
            summary_by_conv = {str(r[0]): _as_int(r[1]) for r in summary_rows}
            memory_rows = await session.execute(
                select(
                    AgentMemory.group_id,
                    func.count(AgentMemory.id),
                    func.sum(case((AgentMemory.status == "active", 1), else_=0)),
                )
                .where(AgentMemory.agent_id == aid)
                .group_by(AgentMemory.group_id)
            )
            memory_stats = {_as_int(r[0]): (_as_int(r[1]), _as_int(r[2])) for r in memory_rows}
            fact_rows = await session.execute(
                select(
                    ConversationFact.conversation_id,
                    func.count(ConversationFact.id),
                    func.sum(case((ConversationFact.status == "active", 1), else_=0)),
                )
                .where(
                    ConversationFact.conversation_id.in_(conversation_ids),
                    (ConversationFact.agent_id == aid) | (ConversationFact.agent_id.is_(None)),
                )
                .group_by(ConversationFact.conversation_id)
            )
            fact_stats = {str(r[0]): (_as_int(r[1]), _as_int(r[2])) for r in fact_rows}
            thread_rows = await session.execute(
                select(ConversationThread.scope_id, func.count(ConversationThread.id))
                .where(ConversationThread.scope_id.in_(scope_ids))
                .group_by(ConversationThread.scope_id)
            )
            thread_count_by_scope = {str(r[0]): _as_int(r[1]) for r in thread_rows}
            chunk_rows = await session.execute(
                select(
                    MessageChunk.conversation_id,
                    func.count(MessageChunk.id),
                    func.sum(case((MessageChunk.status == "active", 1), else_=0)),
                    func.sum(case((MessageChunk.status == "stale", 1), else_=0)),
                )
                .where(MessageChunk.conversation_id.in_(conversation_ids))
                .group_by(MessageChunk.conversation_id)
            )
            chunk_stats = {
                str(r[0]): (_as_int(r[1]), _as_int(r[2]), _as_int(r[3])) for r in chunk_rows
            }

            groups: list[dict[str, Any]] = []
            for scope in scopes:
                sid = f"{int(scope.agent_id)}:{int(scope.group_id)}"
                cid = scope.conversation_id
                node_count, max_level = node_stats.get(sid, (0, 0))
                wm = wm_by_scope.get(sid)
                mem_total, mem_active = memory_stats.get(int(scope.group_id), (0, 0))
                fact_total, fact_active = fact_stats.get(cid, (0, 0))
                chunk_total, chunk_active, chunk_stale = chunk_stats.get(cid, (0, 0, 0))
                thread_count = thread_count_by_scope.get(sid, 0)
                summary_count = summary_by_conv.get(cid, 0)
                groups.append(
                    {
                        "groupId": int(scope.group_id),
                        "conversationId": cid,
                        "scopeId": sid,
                        "status": scope.status,
                        "summaryNodeCount": node_count,
                        "maxLevel": max_level,
                        "summaryThroughSeq": int(wm.contiguous_seq) if wm else 0,
                        "summaryStatus": wm.status if wm else "idle",
                        "summaryCount": summary_count,
                        "memoryActiveCount": mem_active,
                        "memoryTotalCount": mem_total,
                        "factActiveCount": fact_active,
                        "factTotalCount": fact_total,
                        "threadCount": thread_count,
                        "chunkActiveCount": chunk_active,
                        "chunkStaleCount": chunk_stale,
                        "chunkTotalCount": chunk_total,
                    }
                )
                totals["summaryNodes"] += node_count
                totals["summaries"] += summary_count
                totals["memoryActiveCount"] += mem_active
                totals["memoryTotalCount"] += mem_total
                totals["factActiveCount"] += fact_active
                totals["factTotalCount"] += fact_total
                totals["threads"] += thread_count
                totals["chunkActiveCount"] += chunk_active
                totals["chunkStaleCount"] += chunk_stale
                totals["chunkTotalCount"] += chunk_total
        return {
            "agentId": aid,
            "groupCount": len(groups),
            "groups": groups,
            "totals": totals,
        }

    # 【RAG-256】按群分页查询当前 Agent 的会话滚动摘要(L2)。
    #
    # 【执行流程】先沿用 active scopes 做范围隔离;指定 group_id 时命中该群 conversation_id,
    # 否则命中全部允许 conversation_id;count 与 rows 在同一 session 内按 updated_at DESC, id DESC 分页,
    # 最后逐行序列化成 SummaryItem。
    async def conversation_summaries(
        self,
        agent_id: int,
        *,
        group_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        aid = int(agent_id)
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, group_id)
            if not scopes:
                return {"agentId": aid, "total": 0, "limit": limit, "offset": offset, "items": []}
            conversation_ids = [s.conversation_id for s in scopes]
            base_filter = (
                AgentConversationSummary.agent_id == aid,
                AgentConversationSummary.conversation_id.in_(conversation_ids),
            )
            total = int(
                await session.scalar(
                    select(func.count())
                    .select_from(AgentConversationSummary)
                    .where(*base_filter)
                )
                or 0
            )
            rows = list(
                await session.scalars(
                    select(AgentConversationSummary)
                    .where(*base_filter)
                    .order_by(
                        AgentConversationSummary.updated_at.desc(),
                        AgentConversationSummary.id.desc(),
                    )
                    .limit(int(limit))
                    .offset(int(offset))
                )
            )
            scope_by_conv = {s.conversation_id: int(s.group_id) for s in scopes}
            items = [
                self._summary_item(row, scope_by_conv.get(row.conversation_id, 0))
                for row in rows
            ]
        return {"agentId": aid, "total": total, "limit": limit, "offset": offset, "items": items}

    # 【RAG-257】把一条会话摘要 ORM 行序列化成 SummaryItem。
    #
    # 【执行流程】逐字段读取并做 int/None 归一,时间用 _iso 转字符串;groupId 由调用方按 conversation_id 反查。
    @staticmethod
    def _summary_item(row: AgentConversationSummary, group_id: int) -> dict[str, Any]:
        return {
            "id": int(row.id),
            "groupId": group_id,
            "conversationId": row.conversation_id,
            "summary": row.summary,
            "summarizedFromSeq": (
                int(row.summarized_from_seq) if row.summarized_from_seq is not None else None
            ),
            "summarizedThroughSeq": int(row.summarized_through_seq),
            "messageCount": int(row.message_count or 0),
            "promptVersion": row.prompt_version or "",
            "createdAt": _iso(row.created_at),
            "updatedAt": _iso(row.updated_at),
        }

    # 【RAG-258】按群/状态分页查询当前 Agent 范围内的时序事实(L4)。
    #
    # 【执行流程】先校验 status 合法(仅 active/disputed/superseded,非法抛 BadRequestError);
    # 取 active scopes 隔离 conversation 集合,过滤 (agent_id=当前 agent OR agent_id IS NULL) 与可选 status;
    # 同 session 里 count 与 rows 按 updated_at DESC, id DESC 分页,最后序列化为 FactItem。
    async def facts(
        self,
        agent_id: int,
        *,
        group_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        if status is not None and status not in FACT_STATUSES:
            raise BadRequestError("status 取值非法")
        aid = int(agent_id)
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, group_id)
            if not scopes:
                return {"agentId": aid, "total": 0, "limit": limit, "offset": offset, "items": []}
            conversation_ids = [s.conversation_id for s in scopes]
            scope_by_conv = {s.conversation_id: int(s.group_id) for s in scopes}
            filters: list[ColumnElement[bool]] = [
                ConversationFact.conversation_id.in_(conversation_ids),
                (ConversationFact.agent_id == aid) | (ConversationFact.agent_id.is_(None)),
            ]
            if status is not None:
                filters.append(ConversationFact.status == status)
            total = int(
                await session.scalar(
                    select(func.count()).select_from(ConversationFact).where(*filters)
                )
                or 0
            )
            rows = list(
                await session.scalars(
                    select(ConversationFact)
                    .where(*filters)
                    .order_by(ConversationFact.updated_at.desc(), ConversationFact.id.desc())
                    .limit(int(limit))
                    .offset(int(offset))
                )
            )
            items = [self._fact_item(row, scope_by_conv.get(row.conversation_id, 0)) for row in rows]
        return {"agentId": aid, "total": total, "limit": limit, "offset": offset, "items": items}

    # 【RAG-259】把一条事实 ORM 行序列化成 FactItem。
    #
    # 【执行流程】逐字段读取并做 int/float/bool/list/dict 归一,时间字段用 _iso 转字符串。
    @staticmethod
    def _fact_item(row: ConversationFact, group_id: int) -> dict[str, Any]:
        return {
            "id": int(row.id),
            "groupId": group_id,
            "conversationId": row.conversation_id,
            "agentId": int(row.agent_id) if row.agent_id is not None else None,
            "factType": row.fact_type or "",
            "canonicalText": row.canonical_text,
            "subject": row.subject,
            "predicate": row.predicate,
            "object": row.object,
            "validFrom": _iso(row.valid_from),
            "validTo": _iso(row.valid_to),
            "recordedAt": _iso(row.recorded_at),
            "sourceSeqFrom": int(row.source_seq_from) if row.source_seq_from is not None else None,
            "sourceSeqTo": int(row.source_seq_to) if row.source_seq_to is not None else None,
            "sourceMsgIds": _id_list(row.source_msg_ids),
            "confidence": float(row.confidence or 0),
            "status": row.status,
            "ownerProtected": bool(row.owner_protected),
            "createdByKind": row.created_by_kind or "",
            "supersedesId": int(row.supersedes_id) if row.supersedes_id is not None else None,
            "supersededById": (
                int(row.superseded_by_id) if row.superseded_by_id is not None else None
            ),
            "promptVersion": row.prompt_version,
            "model": row.model,
            "lastConfirmedAt": _iso(row.last_confirmed_at),
            "meta": _as_dict(row.meta),
            "createdAt": _iso(row.created_at),
            "updatedAt": _iso(row.updated_at),
        }

    # 【RAG-260】按群分页查询当前 Agent 范围内的会话线程列表。
    #
    # 【执行流程】取 active scopes 得到 scope_id 集合;count 与分页 rows 按 scope_id IN (...) 过滤并
    # order_by updated_at DESC, id DESC;再用当前页 thread id 批量聚合 thread_messages 得到 messageCount,
    # 避免逐条线程查询造成 N+1。
    async def threads(
        self,
        agent_id: int,
        *,
        group_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        aid = int(agent_id)
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, group_id)
            if not scopes:
                return {"agentId": aid, "total": 0, "limit": limit, "offset": offset, "items": []}
            scope_ids = [f"{int(s.agent_id)}:{int(s.group_id)}" for s in scopes]
            total = int(
                await session.scalar(
                    select(func.count())
                    .select_from(ConversationThread)
                    .where(ConversationThread.scope_id.in_(scope_ids))
                )
                or 0
            )
            rows = list(
                await session.scalars(
                    select(ConversationThread)
                    .where(ConversationThread.scope_id.in_(scope_ids))
                    .order_by(
                        ConversationThread.updated_at.desc(),
                        ConversationThread.id.desc(),
                    )
                    .limit(int(limit))
                    .offset(int(offset))
                )
            )
            message_counts = await self._thread_message_counts(session, [r.id for r in rows])
            scope_by_id = {f"{int(s.agent_id)}:{int(s.group_id)}": s for s in scopes}
            items = [
                self._thread_item(
                    row,
                    scope_by_id.get(row.scope_id),
                    message_counts.get(row.id, 0),
                )
                for row in rows
            ]
        return {"agentId": aid, "total": total, "limit": limit, "offset": offset, "items": items}

    # 【RAG-261】按 thread_id 列表聚合 thread_messages 得到每条线程的消息数。
    #
    # 【执行流程】列表为空直接返回空字典;否则 GROUP BY thread_id 统计 func.count(id),
    # 返回 thread_id -> count 映射,供当前页线程一次性填 messageCount。
    @staticmethod
    async def _thread_message_counts(
        session: AsyncSession, thread_ids: list[str]
    ) -> dict[str, int]:
        if not thread_ids:
            return {}
        rows = await session.execute(
            select(ThreadMessage.thread_id, func.count(ThreadMessage.id))
            .where(ThreadMessage.thread_id.in_(thread_ids))
            .group_by(ThreadMessage.thread_id)
        )
        return {str(r[0]): _as_int(r[1]) for r in rows}

    # 【RAG-262】把一条线程 ORM 行序列化成 ThreadItem。
    #
    # 【执行流程】逐字段读取并做 int/float/list/dict 归一;groupId 取自匹配到的 scope 行,
    # messageCount 由调用方聚合传入,时间字段用 _iso 转字符串。
    @staticmethod
    def _thread_item(
        row: ConversationThread,
        scope: AgentGroupScope | None,
        message_count: int,
    ) -> dict[str, Any]:
        return {
            "id": row.id,
            "groupId": int(scope.group_id) if scope is not None else 0,
            "conversationId": row.conversation_id,
            "scopeId": row.scope_id,
            "title": row.title or "",
            "topicTags": _as_list(row.topic_tags),
            "participants": _id_list(row.participants),
            "seqFrom": int(row.seq_from) if row.seq_from is not None else None,
            "seqTo": int(row.seq_to) if row.seq_to is not None else None,
            "timeFrom": _iso(row.time_from),
            "timeTo": _iso(row.time_to),
            "status": row.status,
            "summary": row.summary or "",
            "structured": _as_dict(row.structured),
            "version": int(row.version or 1),
            "messageCount": int(message_count),
            "updatedAt": _iso(row.updated_at),
        }

    # 【RAG-263】按 thread_id 查询单个线程详情(线程元数据 + 归属消息列表)。
    #
    # 【执行流程】取当前 Agent 全部 active scope 拼 scope_id 集合;按主键查 conversation_threads,
    # 行不存在或 scope_id 不在允许集合内都抛 NotFoundError("线程不存在") 隐藏存在性;
    # 通过后按 conversation_id 与 thread_id 查 thread_messages,按 seq/msg_id/id 升序返回。
    #
    # 【潜在问题/优化方向】thread_messages 只存归属关系(没有正文),详情页只能展示权重/关系/时间,
    # 若需要正文需另外调 biz 拉消息详情(本端点有意不跨服务调用)。
    async def thread_detail(self, agent_id: int, thread_id: str) -> dict[str, Any]:
        aid = int(agent_id)
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, None)
            scope_ids = [f"{int(s.agent_id)}:{int(s.group_id)}" for s in scopes]
            row = await session.get(ConversationThread, thread_id)
            if row is None or row.scope_id not in scope_ids:
                raise NotFoundError("线程不存在")
            scope = next((s for s in scopes if f"{int(s.agent_id)}:{int(s.group_id)}" == row.scope_id), None)
            message_rows = list(
                await session.scalars(
                    select(ThreadMessage)
                    .where(
                        ThreadMessage.thread_id == thread_id,
                        ThreadMessage.conversation_id == row.conversation_id,
                    )
                    .order_by(
                        ThreadMessage.seq.asc(),
                        ThreadMessage.msg_id.asc(),
                        ThreadMessage.id.asc(),
                    )
                )
            )
            messages = [self._thread_message_item(m) for m in message_rows]
            thread_item = self._thread_item(row, scope, len(messages))
        return {
            "agentId": aid,
            "groupId": int(scope.group_id) if scope is not None else 0,
            "thread": thread_item,
            "messages": messages,
        }

    # 【RAG-264】把一条线程归属消息 ORM 行序列化成 ThreadMessageItem。
    #
    # 【执行流程】逐字段读取并做 int/float 归一;confidence 保留 None(与 weight 默认值可区分),
    # createdAt 用 _iso 转字符串。
    @staticmethod
    def _thread_message_item(row: ThreadMessage) -> dict[str, Any]:
        return {
            "id": int(row.id),
            "threadId": row.thread_id,
            "msgId": int(row.msg_id),
            "seq": int(row.seq),
            "weight": float(row.weight or 0),
            "relationReason": row.relation_reason,
            "confidence": float(row.confidence) if row.confidence is not None else None,
            "createdAt": _iso(row.created_at),
        }

    # 【RAG-265】按群/状态分页查询当前 Agent 范围的原始消息分块(L2)。
    #
    # 【执行流程】先校验 status 合法(仅 active/stale,非法抛 BadRequestError);取 active scopes 的
    # conversation_id 集合,过滤 conversation_id 与可选 status;同 session 内 count 与分页 rows
    # 按 seq_from ASC, part_index ASC, id ASC 排序(保证阅读顺序),最后序列化为 ChunkItem。
    #
    # 【潜在问题/优化方向】每条分块带 content 正文,limit 上限 100 时单页可能较大,
    # 前端需控制 pageSize;如需全文检索面板可加 token 上限截断或只返回摘要片段。
    async def message_chunks(
        self,
        agent_id: int,
        *,
        group_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        if status is not None and status not in CHUNK_STATUSES:
            raise BadRequestError("status 取值非法")
        aid = int(agent_id)
        async with self._sf() as session:
            scopes = await self._scopes(session, aid, group_id)
            if not scopes:
                return {"agentId": aid, "total": 0, "limit": limit, "offset": offset, "items": []}
            conversation_ids = [s.conversation_id for s in scopes]
            scope_by_conv = {s.conversation_id: int(s.group_id) for s in scopes}
            filters: list[ColumnElement[bool]] = [
                MessageChunk.conversation_id.in_(conversation_ids)
            ]
            if status is not None:
                filters.append(MessageChunk.status == status)
            total = int(
                await session.scalar(
                    select(func.count()).select_from(MessageChunk).where(*filters)
                )
                or 0
            )
            rows = list(
                await session.scalars(
                    select(MessageChunk)
                    .where(*filters)
                    .order_by(
                        MessageChunk.seq_from.asc(),
                        MessageChunk.part_index.asc(),
                        MessageChunk.id.asc(),
                    )
                    .limit(int(limit))
                    .offset(int(offset))
                )
            )
            items = [self._chunk_item(row, scope_by_conv.get(row.conversation_id, 0)) for row in rows]
        return {"agentId": aid, "total": total, "limit": limit, "offset": offset, "items": items}

    # 【RAG-266】把一条消息分块 ORM 行序列化成 ChunkItem。
    #
    # 【执行流程】逐字段读取并做 int/list 归一;msg_ids/sender_ids 用 _id_list 转合法 ID 列表(不伪造 0),
    # msg_types 转字符串列表,time_from/time_to 与 created_at/updated_at 用 _iso 转字符串。
    @staticmethod
    def _chunk_item(row: MessageChunk, group_id: int) -> dict[str, Any]:
        return {
            "id": int(row.id),
            "chunkId": row.chunk_id,
            "groupId": group_id,
            "conversationId": row.conversation_id,
            "seqFrom": int(row.seq_from),
            "seqTo": int(row.seq_to),
            "msgIds": _id_list(row.msg_ids),
            "partIndex": int(row.part_index or 0),
            "parentMsgId": int(row.parent_msg_id) if row.parent_msg_id is not None else None,
            "content": row.content,
            "contentHash": row.content_hash,
            "tokenCount": int(row.token_count or 0),
            "timeFrom": _iso(row.time_from),
            "timeTo": _iso(row.time_to),
            "senderIds": _id_list(row.sender_ids),
            "msgTypes": [str(x) for x in _as_list(row.msg_types)],
            "threadId": row.thread_id,
            "importance": int(row.importance or 0),
            "chunkerVersion": int(row.chunker_version or 1),
            "status": row.status,
            "createdAt": _iso(row.created_at),
            "updatedAt": _iso(row.updated_at),
        }
