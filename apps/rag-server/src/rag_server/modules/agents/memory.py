# ruff: noqa: RUF001, RUF002, RUF003
"""群级记忆（L3）存储、词面相关选取、所有者 CRUD 与 LLM 受限操作应用。

设计要点：
- scope 强隔离：所有查询/写入都带 (agent_id, group_id)；
- 群消息没有命令语义：本模块不解析"请记住/忘记"；只读提示词注入与后台 LLM 自主整理；
- 变更只做软状态（active/superseded/forgotten）+ 新增行，保留来源与历史；
- source_kind='owner' 对 LLM 整理只读保护；所有者面板 API 可查看/新增/更正/忘记。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_core.queue import RUN_JOB_KIND_AGENT_MEMORY_MANAGE, RunJob
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import Agent, AgentMemory, AgentMemoryWatermark
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.prompts import truncate_at_sentence
from rag_server.modules.bridge.client import BizAPIError
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.memory")

MEMORY_STATUSES = ("active", "superseded", "forgotten")
MEMORY_SOURCE_KINDS = ("llm", "owner")
MEMORY_MIN_CONFIDENCE = 0.6
LLM_ALLOWED_OPS = ("add", "merge_compress", "supersede", "forget")

_SENSITIVE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|pwd)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\b(api[_-]?key|secret|access[_-]?token)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def normalize_content(raw: str, max_chars: int = 200) -> str:
    """清理控制字符/折叠空白并校验长度(不合法抛 400)。"""
    text_value = str(raw or "")
    text_value = re.sub(r"[\x00-\x1f\x7f]+", " ", text_value)
    text_value = re.sub(r"\s+", " ", text_value).strip()
    if not text_value:
        raise BadRequestError("记忆内容不能为空")
    if len(text_value) > max_chars:
        raise BadRequestError(f"记忆内容不能超过 {max_chars} 字")
    return text_value


def has_sensitive_pattern(content: str) -> bool:
    return any(pattern.search(content) for pattern in _SENSITIVE_PATTERNS)


def memory_terms(text_value: str) -> set[str]:
    """词面相关度词项: CJK 2-gram + 英文/数字词(长度>=2)。"""
    low = str(text_value or "").lower()
    terms: set[str] = set()
    for match in re.findall(r"[a-z0-9][a-z0-9_.-]{1,}", low):
        if len(match) >= 2:
            terms.add(match)
    for run in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(run) == 1:
            continue
        for i in range(len(run) - 1):
            terms.add(run[i : i + 2])
    return terms


def _timestamp(value: Any) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.timestamp()
    text_value = str(value or "")
    try:
        parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    except Exception:
        return 0.0


def _date_str(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%d")
    raw = str(value or "")
    return raw[:10] if len(raw) >= 10 else ""


def select_memories_for_prompt(
    memories: list[dict[str, Any]],
    query: str,
    *,
    max_items: int = 8,
    max_chars: int = 600,
    item_max_chars: int = 200,
) -> list[dict[str, Any]]:
    """按 词面相关度降序 -> updated_at 降序 -> id 降序 选取 active 记忆并渲染日期前缀。"""
    if not memories:
        return []
    q_terms = memory_terms(query)
    scored: list[tuple[int, float, int, dict[str, Any]]] = []
    for row in memories:
        if row.get("status") != "active":
            continue
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        terms = memory_terms(content)
        score = len(q_terms & terms) if q_terms else 0
        ts = _timestamp(row.get("last_confirmed_at") or row.get("updated_at"))
        scored.append((score, ts, int(row.get("id") or 0), row))
    # 相关度>0 优先(相关度降序→更新时间降序),无相关按更新时间降序补齐
    scored.sort(key=lambda x: (0 if x[0] > 0 else 1, -x[0], -x[1], -x[2]))
    selected: list[dict[str, Any]] = []
    used_chars = 0
    for score, _ts, _id, row in scored:
        if len(selected) >= max_items:
            break
        content = truncate_at_sentence(
            str(row.get("content") or "").replace("\n", " ").strip(), item_max_chars
        )
        date = _date_str(row.get("updated_at") or row.get("last_confirmed_at"))
        display = f"{date} · {content}" if date else content
        if display and selected and used_chars + len(display) + 1 > max_chars:
            # 剩余预算不足时不再塞入,保持相关度/时间顺序稳定
            break
        if len(display) > max_chars:
            display = truncate_at_sentence(display, max_chars)
        selected.append(
            {
                "id": int(row.get("id") or 0),
                "content": content,
                "date": date,
                "display": display,
                "updated_at": row.get("updated_at"),
                "last_confirmed_at": row.get("last_confirmed_at"),
                "source_kind": row.get("source_kind"),
                "score": score,
            }
        )
        used_chars += len(display) + 1
    return selected


def to_api_view(row: dict[str, Any]) -> dict[str, Any]:
    def iso(value: Any) -> str | None:
        if isinstance(value, datetime):
            dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
            return dt.isoformat()
        return str(value) if value else None

    return {
        "id": int(row.get("id") or 0),
        "groupId": int(row.get("group_id") or 0),
        "content": row.get("content") or "",
        "status": row.get("status") or "",
        "statusReason": row.get("status_reason"),
        "sourceKind": row.get("source_kind") or "",
        "sourceServerMsgId": row.get("source_server_msg_id"),
        "sourceSeq": row.get("source_seq"),
        "createdByBizUserId": row.get("created_by_biz_user_id"),
        "deactivatedByBizUserId": row.get("deactivated_by_biz_user_id"),
        "deactivatedAt": iso(row.get("deactivated_at")),
        "supersededById": row.get("superseded_by_id"),
        "createdAt": iso(row.get("created_at")),
        "updatedAt": iso(row.get("updated_at")),
        "lastConfirmedAt": iso(row.get("last_confirmed_at")),
    }


def _row_dict(row: AgentMemory) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "agent_id": int(row.agent_id),
        "group_id": int(row.group_id),
        "content": row.content,
        "status": row.status,
        "status_reason": row.status_reason,
        "source_kind": row.source_kind,
        "source_server_msg_id": row.source_server_msg_id,
        "source_seq": row.source_seq,
        "created_by_biz_user_id": row.created_by_biz_user_id,
        "superseded_by_id": row.superseded_by_id,
        "deactivated_by_biz_user_id": row.deactivated_by_biz_user_id,
        "deactivated_at": row.deactivated_at,
        "last_confirmed_at": row.last_confirmed_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class MemoryStore:
    """PG 持久化：群记忆与记忆整理水位。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def list_memories(
        self,
        agent_id: int,
        *,
        group_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        if status is not None and status not in MEMORY_STATUSES:
            raise BadRequestError("status 取值非法")
        async with self._sf() as session:
            stmt = select(AgentMemory).where(AgentMemory.agent_id == agent_id)
            if group_id is not None:
                stmt = stmt.where(AgentMemory.group_id == group_id)
            if status is not None:
                stmt = stmt.where(AgentMemory.status == status)
            stmt = stmt.order_by(
                AgentMemory.group_id.asc(), AgentMemory.updated_at.desc(), AgentMemory.id.desc()
            )
            rows = await session.scalars(stmt)
            return [_row_dict(row) for row in rows]

    async def get_active_memories(
        self, agent_id: int, group_id: int, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = await session.scalars(
                select(AgentMemory)
                .where(
                    AgentMemory.agent_id == agent_id,
                    AgentMemory.group_id == group_id,
                    AgentMemory.status == "active",
                )
                .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
                .limit(limit)
            )
            return [_row_dict(row) for row in rows]

    async def count_active(self, agent_id: int, group_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(AgentMemory)
                .where(
                    AgentMemory.agent_id == agent_id,
                    AgentMemory.group_id == group_id,
                    AgentMemory.status == "active",
                )
            )
            return int(value or 0)

    async def add_owner_memory(
        self,
        *,
        agent_id: int,
        group_id: int,
        content: str,
        biz_user_id: int | None,
        max_per_group: int = 50,
    ) -> tuple[dict[str, Any], bool]:
        """新增 owner active 记忆；同内容 active 去重刷新；满 50 条 409。返回(row, created)。"""
        async with self._sf() as session:
            try:
                existing = await session.scalar(
                    select(AgentMemory)
                    .where(
                        AgentMemory.agent_id == agent_id,
                        AgentMemory.group_id == group_id,
                        AgentMemory.status == "active",
                        AgentMemory.content == content,
                    )
                    .with_for_update()
                )
                if existing is not None:
                    existing.last_confirmed_at = utcnow()
                    existing.updated_at = utcnow()
                    await session.commit()
                    await session.refresh(existing)
                    return _row_dict(existing), False
                active_count = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(AgentMemory)
                        .where(
                            AgentMemory.agent_id == agent_id,
                            AgentMemory.group_id == group_id,
                            AgentMemory.status == "active",
                        )
                    )
                    or 0
                )
                if active_count >= max_per_group:
                    raise ConflictError(f"该群记忆已达上限 {max_per_group} 条，请先更正或忘记旧记忆")
                now = utcnow()
                row = AgentMemory(
                    agent_id=agent_id,
                    group_id=group_id,
                    content=content,
                    status="active",
                    status_reason=None,
                    source_kind="owner",
                    created_by_biz_user_id=biz_user_id,
                    last_confirmed_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                await session.commit()
                await session.refresh(row)
                return _row_dict(row), True
            except IntegrityError:
                await session.rollback()
                existing = await session.scalar(
                    select(AgentMemory).where(
                        AgentMemory.agent_id == agent_id,
                        AgentMemory.group_id == group_id,
                        AgentMemory.status == "active",
                        AgentMemory.content == content,
                    )
                )
                if existing is not None:
                    existing.last_confirmed_at = utcnow()
                    existing.updated_at = utcnow()
                    await session.commit()
                    await session.refresh(existing)
                    return _row_dict(existing), False
                raise ConflictError("记忆内容冲突，请重试") from None

    async def update_owner_memory(
        self,
        *,
        agent_id: int,
        memory_id: int,
        content: str,
        biz_user_id: int | None,
        max_per_group: int = 50,
    ) -> dict[str, Any]:
        """所有者更正：新建 owner active 行，旧行 superseded(owner_edit) 保留历史。"""
        async with self._sf() as session:
            try:
                old = await session.scalar(
                    select(AgentMemory)
                    .where(AgentMemory.id == memory_id, AgentMemory.agent_id == agent_id)
                    .with_for_update()
                )
                if old is None:
                    raise NotFoundError("记忆不存在")
                if old.status != "active":
                    raise ConflictError("只能更正生效中的记忆")
                if old.content == content:
                    now = utcnow()
                    old.last_confirmed_at = now
                    old.updated_at = now
                    await session.commit()
                    await session.refresh(old)
                    return _row_dict(old)
                group_id = int(old.group_id)
                # 若目标内容已有其他 active 行：让旧行指向它，避免重复 active
                other = await session.scalar(
                    select(AgentMemory)
                    .where(
                        AgentMemory.agent_id == agent_id,
                        AgentMemory.group_id == group_id,
                        AgentMemory.status == "active",
                        AgentMemory.content == content,
                        AgentMemory.id != memory_id,
                    )
                    .with_for_update()
                )
                now = utcnow()
                if other is not None:
                    old.status = "superseded"
                    old.status_reason = "owner_edit"
                    old.superseded_by_id = int(other.id)
                    old.deactivated_by_biz_user_id = biz_user_id
                    old.deactivated_at = now
                    old.updated_at = now
                    other.last_confirmed_at = now
                    other.updated_at = now
                    await session.commit()
                    await session.refresh(other)
                    return _row_dict(other)
                active_count = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(AgentMemory)
                        .where(
                            AgentMemory.agent_id == agent_id,
                            AgentMemory.group_id == group_id,
                            AgentMemory.status == "active",
                        )
                    )
                    or 0
                )
                # 更正会替换旧 active,数量净增 0;仅防御异常状态
                if active_count > max_per_group:
                    raise ConflictError(f"该群记忆已达上限 {max_per_group} 条")
                new_row = AgentMemory(
                    agent_id=agent_id,
                    group_id=group_id,
                    content=content,
                    status="active",
                    status_reason=None,
                    source_kind="owner",
                    created_by_biz_user_id=biz_user_id,
                    last_confirmed_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(new_row)
                await session.flush()
                old.status = "superseded"
                old.status_reason = "owner_edit"
                old.superseded_by_id = int(new_row.id)
                old.deactivated_by_biz_user_id = biz_user_id
                old.deactivated_at = now
                old.updated_at = now
                await session.commit()
                await session.refresh(new_row)
                return _row_dict(new_row)
            except IntegrityError:
                await session.rollback()
                raise ConflictError("记忆内容冲突，请重试") from None

    async def forget_owner_memory(
        self,
        *,
        agent_id: int,
        memory_id: int,
        biz_user_id: int | None,
    ) -> dict[str, Any]:
        """所有者忘记：置 forgotten，保留审计字段；已忘记幂等返回。"""
        async with self._sf() as session:
            row = await session.scalar(
                select(AgentMemory)
                .where(AgentMemory.id == memory_id, AgentMemory.agent_id == agent_id)
                .with_for_update()
            )
            if row is None:
                raise NotFoundError("记忆不存在")
            if row.status == "forgotten":
                return _row_dict(row)
            now = utcnow()
            row.status = "forgotten"
            row.status_reason = "owner_forget"
            row.deactivated_by_biz_user_id = biz_user_id
            row.deactivated_at = now
            row.updated_at = now
            await session.commit()
            await session.refresh(row)
            return _row_dict(row)

    async def get_memory_watermark(self, agent_id: int, group_id: int) -> int:
        async with self._sf() as session:
            value = await session.scalar(
                select(AgentMemoryWatermark.processed_seq).where(
                    AgentMemoryWatermark.agent_id == agent_id,
                    AgentMemoryWatermark.group_id == group_id,
                )
            )
            return int(value or 0)

    async def apply_llm_operations(
        self,
        *,
        agent_id: int,
        group_id: int,
        raw_ops: list[Any],
        batch_messages: list[dict[str, Any]],
        new_seq: int,
        max_ops_per_run: int = 10,
        max_item_chars: int = 200,
        max_per_group: int = 50,
        min_confidence: float = MEMORY_MIN_CONFIDENCE,
    ) -> dict[str, Any]:
        """服务端校验并单事务应用 LLM 操作 + CAS 推进水位。返回统计。"""
        by_seq: dict[int, dict[str, Any]] = {}
        by_id: dict[int, dict[str, Any]] = {}
        for msg in batch_messages:
            try:
                seq = int(msg.get("seq") or msg.get("seqNo") or 0)
                mid = int(msg.get("id") or msg.get("serverMsgId") or 0)
            except (TypeError, ValueError):
                continue
            if seq > 0:
                by_seq[seq] = msg
            if mid > 0:
                by_id[mid] = msg

        rejected: list[dict[str, Any]] = []
        applied: list[dict[str, Any]] = []
        old_seq = 0
        advanced = False

        async with self._sf() as session:
            try:
                rows = list(
                    await session.scalars(
                        select(AgentMemory)
                        .where(
                            AgentMemory.agent_id == agent_id,
                            AgentMemory.group_id == group_id,
                            AgentMemory.status == "active",
                        )
                        .with_for_update()
                    )
                )
                active: dict[int, AgentMemory] = {int(r.id): r for r in rows}
                active_by_content: dict[str, AgentMemory] = {r.content: r for r in rows}

                def reject(idx: int, op: Any, reason: str) -> None:
                    rejected.append(
                        {
                            "index": idx,
                            "op": op.get("op") if isinstance(op, dict) else None,
                            "reason": reason,
                        }
                    )

                def resolve_source(op: dict[str, Any]) -> tuple[int | None, int | None]:
                    seq_val = op.get("source_seq")
                    msg_id_val = op.get("source_server_msg_id")
                    seq = int(seq_val) if isinstance(seq_val, (int, float)) or str(seq_val or "").isdigit() else None
                    mid = int(msg_id_val) if isinstance(msg_id_val, (int, float)) or str(msg_id_val or "").isdigit() else None
                    if seq is None and mid is not None and mid in by_id:
                        try:
                            seq = int(by_id[mid].get("seq") or 0)
                        except (TypeError, ValueError):
                            seq = None
                    if seq is None or seq not in by_seq:
                        return None, None
                    msg = by_seq[seq]
                    actual_mid = int(msg.get("id") or msg.get("serverMsgId") or 0)
                    if mid is not None and actual_mid and mid != actual_mid:
                        return None, None
                    return (seq, actual_mid or None)

                def check_confidence(op: dict[str, Any], required: bool = False) -> bool:
                    if "confidence" not in op:
                        return not required
                    try:
                        value = float(op.get("confidence"))
                    except (TypeError, ValueError):
                        return False
                    return value >= min_confidence

                # 先处理非 add（merge/supersede/forget 释放容量），再处理 add；保持操作上限
                ops = list(raw_ops)
                if len(ops) > max_ops_per_run:
                    for i in range(max_ops_per_run, len(ops)):
                        reject(i, ops[i], "max_ops")
                    ops = ops[:max_ops_per_run]
                ordered = [
                    (i, op)
                    for i, op in enumerate(ops)
                    if isinstance(op, dict) and op.get("op") in ("merge_compress", "supersede", "forget")
                ] + [
                    (i, op)
                    for i, op in enumerate(ops)
                    if isinstance(op, dict) and op.get("op") == "add"
                ] + [
                    (i, op)
                    for i, op in enumerate(ops)
                    if not isinstance(op, dict) or op.get("op") not in LLM_ALLOWED_OPS
                ]

                for idx, op in ordered:
                    if not isinstance(op, dict):
                        reject(idx, op, "schema")
                        continue
                    op_name = str(op.get("op") or "")
                    if op_name not in LLM_ALLOWED_OPS:
                        reject(idx, op, "schema")
                        continue

                    if op_name in ("add", "merge_compress"):
                        if not check_confidence(op, required=True):
                            reject(idx, op, "low_confidence")
                            continue
                        try:
                            content = normalize_content(str(op.get("content") or ""), max_item_chars)
                        except BadRequestError:
                            reject(idx, op, "content")
                            continue
                        if has_sensitive_pattern(content):
                            reject(idx, op, "sensitive")
                            continue
                        src_seq, src_mid = resolve_source(op)
                        if src_seq is None:
                            reject(idx, op, "source")
                            continue
                    else:
                        content = ""
                        src_seq, src_mid = None, None
                        if op.get("source_seq") is not None or op.get("source_server_msg_id") is not None:
                            src_seq, src_mid = resolve_source(op)
                            if src_seq is None:
                                reject(idx, op, "source")
                                continue
                        if not check_confidence(op, required=False):
                            reject(idx, op, "low_confidence")
                            continue

                    if op_name == "add":
                        existing = active_by_content.get(content)
                        if existing is not None:
                            if existing.source_kind == "owner":
                                reject(idx, op, "owner_protected")
                                continue
                            now = utcnow()
                            existing.last_confirmed_at = now
                            existing.updated_at = now
                            applied.append({"index": idx, "op": "add", "status": "duplicate_refresh", "id": int(existing.id)})
                            continue
                        if len(active) >= max_per_group:
                            reject(idx, op, "capacity")
                            continue
                        now = utcnow()
                        row = AgentMemory(
                            agent_id=agent_id,
                            group_id=group_id,
                            content=content,
                            status="active",
                            status_reason=None,
                            source_kind="llm",
                            source_server_msg_id=src_mid,
                            source_seq=src_seq,
                            last_confirmed_at=now,
                            created_at=now,
                            updated_at=now,
                        )
                        session.add(row)
                        await session.flush()
                        active[int(row.id)] = row
                        active_by_content[content] = row
                        applied.append({"index": idx, "op": "add", "id": int(row.id)})
                        continue

                    if op_name == "merge_compress":
                        raw_ids = op.get("source_ids")
                        if not isinstance(raw_ids, list) or not raw_ids:
                            reject(idx, op, "schema")
                            continue
                        try:
                            source_ids = sorted({int(x) for x in raw_ids})
                        except (TypeError, ValueError):
                            reject(idx, op, "schema")
                            continue
                        targets: list[AgentMemory] = []
                        bad_reason = None
                        for sid in source_ids:
                            target = active.get(sid)
                            if target is None:
                                bad_reason = "scope" if sid not in rows else "not_active"
                                break
                            if target.source_kind == "owner":
                                bad_reason = "owner_protected"
                                break
                            targets.append(target)
                        if bad_reason:
                            reject(idx, op, bad_reason)
                            continue
                        net_active = len(active) - len(targets) + 1
                        if net_active > max_per_group:
                            reject(idx, op, "capacity")
                            continue
                        existing = active_by_content.get(content)
                        if existing is not None and existing.source_kind == "owner":
                            reject(idx, op, "owner_protected")
                            continue
                        now = utcnow()
                        if existing is not None:
                            existing.last_confirmed_at = now
                            existing.updated_at = now
                            new_row = existing
                        else:
                            new_row = AgentMemory(
                                agent_id=agent_id,
                                group_id=group_id,
                                content=content,
                                status="active",
                                status_reason=None,
                                source_kind="llm",
                                source_server_msg_id=src_mid,
                                source_seq=src_seq,
                                last_confirmed_at=now,
                                created_at=now,
                                updated_at=now,
                            )
                            session.add(new_row)
                            await session.flush()
                            active[int(new_row.id)] = new_row
                            active_by_content[content] = new_row
                        for target in targets:
                            if int(target.id) == int(new_row.id):
                                continue
                            target.status = "superseded"
                            target.status_reason = "llm_merge"
                            target.superseded_by_id = int(new_row.id)
                            target.deactivated_at = now
                            target.updated_at = now
                            active.pop(int(target.id), None)
                            active_by_content.pop(target.content, None)
                        applied.append(
                            {
                                "index": idx,
                                "op": "merge_compress",
                                "id": int(new_row.id),
                                "sources": source_ids,
                            }
                        )
                        continue

                    if op_name == "supersede":
                        try:
                            target_id = int(op.get("target_id"))
                        except (TypeError, ValueError):
                            reject(idx, op, "schema")
                            continue
                        target = active.get(target_id)
                        if target is None:
                            reject(idx, op, "scope" if all(int(r.id) != target_id for r in rows) else "not_active")
                            continue
                        if target.source_kind == "owner":
                            reject(idx, op, "owner_protected")
                            continue
                        now = utcnow()
                        target.status = "superseded"
                        target.status_reason = "llm_supersede"
                        target.deactivated_at = now
                        target.updated_at = now
                        active.pop(target_id, None)
                        active_by_content.pop(target.content, None)
                        applied.append({"index": idx, "op": "supersede", "target_id": target_id})
                        continue

                    if op_name == "forget":
                        try:
                            target_id = int(op.get("target_id"))
                        except (TypeError, ValueError):
                            reject(idx, op, "schema")
                            continue
                        target = active.get(target_id)
                        if target is None:
                            reject(idx, op, "scope" if all(int(r.id) != target_id for r in rows) else "not_active")
                            continue
                        if target.source_kind == "owner":
                            reject(idx, op, "owner_protected")
                            continue
                        now = utcnow()
                        target.status = "forgotten"
                        target.status_reason = "llm_forget"
                        target.deactivated_at = now
                        target.updated_at = now
                        active.pop(target_id, None)
                        active_by_content.pop(target.content, None)
                        applied.append({"index": idx, "op": "forget", "target_id": target_id})
                        continue

                # 水位 CAS(与操作应用同事务;旧水位<新水位才推进)
                wm = await session.scalar(
                    select(AgentMemoryWatermark)
                    .where(
                        AgentMemoryWatermark.agent_id == agent_id,
                        AgentMemoryWatermark.group_id == group_id,
                    )
                    .with_for_update()
                )
                if wm is None:
                    old_seq = 0
                    wm = AgentMemoryWatermark(
                        agent_id=agent_id,
                        group_id=group_id,
                        processed_seq=int(new_seq),
                        updated_at=utcnow(),
                    )
                    session.add(wm)
                    advanced = True
                else:
                    old_seq = int(wm.processed_seq or 0)
                    if old_seq < int(new_seq):
                        wm.processed_seq = int(new_seq)
                        wm.updated_at = utcnow()
                        advanced = True
                await session.commit()
            except Exception:
                await session.rollback()
                raise
        return {
            "candidate_ops": len(raw_ops),
            "applied": applied,
            "applied_count": len(applied),
            "rejected": rejected,
            "rejected_count": len(rejected),
            "old_processed_seq": old_seq,
            "new_processed_seq": int(new_seq) if advanced else old_seq,
            "watermark_advanced": advanced,
        }


class JobSender(Protocol):
    async def send(self, job: RunJob) -> None: ...


class MemoryService:
    """群级记忆所有者管理 API 业务层与 prompt 读取入口。"""

    def __init__(
        self,
        *,
        repo: Any,
        store: MemoryStore,
        settings: Settings,
        biz: Any | None = None,
        producer: JobSender | None = None,
    ) -> None:
        self._repo = repo
        self._store = store
        self._settings = settings
        self._biz = biz
        self._producer = producer

    async def _get_owned_agent(self, owner_user_id: int, agent_id: int) -> Agent:
        agent = await self._repo.get_agent(agent_id)
        if agent is None or int(agent.owner_user_id) != int(owner_user_id):
            raise NotFoundError("Agent 不存在")
        if agent.status == "deleted":
            raise NotFoundError("Agent 不存在")
        return agent

    async def _verify_bot_in_group(self, agent: Agent, group_id: int) -> None:
        if int(group_id) <= 0:
            raise BadRequestError("groupId 非法")
        if self._biz is None:
            raise ApiError(503, "biz 通道未接入", code="BIZ_UNAVAILABLE")
        if agent.biz_bot_user_id is None:
            raise ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP")
        try:
            resp = await self._biz.pull_group_info(int(group_id), int(agent.biz_bot_user_id))
        except BizAPIError as exc:
            raise ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP") from exc
        except Exception as exc:
            logger.warning("校验 bot 群成员失败 agent=%s group=%s: %s", agent.id, group_id, exc)
            raise ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP") from exc
        data = resp.get("data") if isinstance(resp, dict) else None
        if data is None:
            raise ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP")

    async def list_memories(
        self,
        owner_user_id: int,
        agent_id: int,
        *,
        group_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        await self._get_owned_agent(owner_user_id, agent_id)
        rows = await self._store.list_memories(agent_id, group_id=group_id, status=status)
        return [to_api_view(row) for row in rows]

    async def add_memory(
        self,
        owner_user_id: int,
        agent_id: int,
        *,
        group_id: int,
        content: str,
        biz_user_id: int | None,
    ) -> tuple[dict[str, Any], bool]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        await self._verify_bot_in_group(agent, group_id)
        normalized = normalize_content(content, self._settings.group_agent_memory_max_chars_per_item)
        if has_sensitive_pattern(normalized):
            raise BadRequestError("记忆内容包含敏感凭据，无法保存")
        row, created = await self._store.add_owner_memory(
            agent_id=agent_id,
            group_id=group_id,
            content=normalized,
            biz_user_id=biz_user_id,
            max_per_group=self._settings.group_agent_memory_max_per_group,
        )
        return to_api_view(row), created

    async def update_memory(
        self,
        owner_user_id: int,
        agent_id: int,
        memory_id: int,
        *,
        content: str,
        biz_user_id: int | None,
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        normalized = normalize_content(content, self._settings.group_agent_memory_max_chars_per_item)
        if has_sensitive_pattern(normalized):
            raise BadRequestError("记忆内容包含敏感凭据，无法保存")
        row = await self._store.update_owner_memory(
            agent_id=agent_id,
            memory_id=memory_id,
            content=normalized,
            biz_user_id=biz_user_id,
            max_per_group=self._settings.group_agent_memory_max_per_group,
        )
        return to_api_view(row)

    async def forget_memory(
        self,
        owner_user_id: int,
        agent_id: int,
        memory_id: int,
        *,
        biz_user_id: int | None,
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        row = await self._store.forget_owner_memory(
            agent_id=agent_id, memory_id=memory_id, biz_user_id=biz_user_id
        )
        return to_api_view(row)

    async def consolidate(
        self,
        owner_user_id: int,
        agent_id: int,
        *,
        group_id: int,
    ) -> dict[str, Any]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        await self._verify_bot_in_group(agent, group_id)
        if self._producer is None:
            raise ApiError(503, "任务队列未接入", code="QUEUE_UNAVAILABLE")
        job = RunJob(
            run_id=f"agent-memory-manage-{agent_id}-{group_id}",
            user_id=int(agent.owner_user_id),
            kind=RUN_JOB_KIND_AGENT_MEMORY_MANAGE,
        )
        try:
            await self._producer.send(job)
        except Exception as exc:
            logger.warning("记忆整理任务入队失败 agent=%s group=%s: %s", agent_id, group_id, exc)
            raise ApiError(503, "记忆整理任务入队失败，请稍后重试", code="QUEUE_UNAVAILABLE") from exc
        return {"queued": True, "groupId": int(group_id)}

    async def load_memories_for_prompt(
        self, agent_id: int, group_id: int, query: str
    ) -> list[dict[str, Any]]:
        rows = await self._store.get_active_memories(
            agent_id, group_id, limit=self._settings.group_agent_memory_max_per_group
        )
        return select_memories_for_prompt(
            rows,
            query,
            max_items=self._settings.group_agent_memory_max_items,
            max_chars=self._settings.group_agent_memory_max_chars,
            item_max_chars=self._settings.group_agent_memory_max_chars_per_item,
        )
