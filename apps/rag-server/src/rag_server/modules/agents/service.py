"""Agent 面板业务服务:Agent CRUD(含 biz 身份开通/改名/注销补偿)+ 知识管理。

一致性约定(设计 §4.4):
- 创建:INSERT agents(pending) → biz provision → 回填 biz_bot_user_id + active;
  失败保留 pending 并抛可重试错误,补偿点 = retry_provision / reconcile_pending_agents;
- 改名/改头像:更新 agents 后同步 biz profile,失败记日志(允许短暂不一致);
- 删除:先置 deleted(立即不可应答) → biz revoke → 清理知识与向量;
  失败记日志,补偿点 = reconcile_deleted_agents;
- 知识:PG 分片为权威,向量同步写入 Milvus;删除先删 PG 分片与来源行,再清 Milvus 向量。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from agent_core.billing import billing_subject
from agent_core.llm import LlmClient
from agent_core.queue import RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST, RunJob
from sqlalchemy.exc import IntegrityError

from rag_server.db.models import Agent
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.ingestion import SOURCE_DOC, SOURCE_TEXT
from rag_server.modules.agents.knowledge_store import AgentKnowledgeStore
from rag_server.modules.agents.parser import SUPPORTED_HINT, is_supported
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import (
    AgentDocumentOut,
    AgentOut,
    KnowledgeEventOut,
    KnowledgeItemOut,
)
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.service")


class AgentProvisioner(Protocol):
    """biz 侧 Agent 身份管理能力(BizClient 鸭子满足)。"""

    async def provision_agent(
        self, agent_id: int, owner_user_id: int, name: str, avatar: str | None = None
    ) -> dict[str, Any]: ...

    async def update_agent_profile(
        self, agent_id: int, name: str | None = None, avatar: str | None = None
    ) -> dict[str, Any]: ...

    async def revoke_agent(self, agent_id: int, owner_user_id: int) -> dict[str, Any]: ...


class JobSender(Protocol):
    async def send(self, job: RunJob) -> None: ...


class UserSubjectLookup(Protocol):
    async def find_subject_by_id(self, user_id: int) -> str | None: ...


def normalize_filename(name: str) -> str:
    """multipart 文件名兼容:部分解析器按 latin-1 解 UTF-8 字节(中文乱码)→ 还原。"""
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def agent_out(agent: Agent, knowledge_count: int) -> dict[str, Any]:
    return AgentOut(
        id=int(agent.id),
        name=agent.name,
        avatar=agent.avatar,
        description=agent.description,
        instructions=agent.instructions or "",
        biz_user_id=int(agent.biz_bot_user_id) if agent.biz_bot_user_id is not None else None,
        status=agent.status,
        knowledge_count=knowledge_count,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
    ).model_dump(mode="json", by_alias=True)


def item_out(item: Any) -> dict[str, Any]:
    return KnowledgeItemOut(
        id=int(item.id),
        agent_id=int(item.agent_id),
        title=item.title or "",
        content=item.content,
        status=item.status,
        error_msg=item.error_msg,
        created_at=item.created_at,
        updated_at=item.updated_at,
    ).model_dump(mode="json", by_alias=True)


def document_out(doc: Any) -> dict[str, Any]:
    return AgentDocumentOut(
        id=int(doc.id),
        agent_id=int(doc.agent_id),
        filename=doc.filename,
        mime_type=doc.mime_type,
        size_bytes=int(doc.size_bytes),
        status=doc.status,
        error_msg=doc.error_msg,
        chunk_count=int(doc.chunk_count or 0),
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    ).model_dump(mode="json", by_alias=True)


def knowledge_event_out(event: Any) -> dict[str, Any]:
    return KnowledgeEventOut(
        id=int(event.id),
        agent_id=int(event.agent_id),
        action=str(event.action),
        target_type=str(event.target_type),
        target_id=int(event.target_id) if event.target_id is not None else None,
        title=str(event.title or ""),
        detail=event.detail,
        data=dict(event.data or {}),
        created_at=event.created_at,
    ).model_dump(mode="json", by_alias=True)


class AgentService:
    def __init__(
        self,
        *,
        repo: AgentRepository,
        settings: Settings,
        llm: LlmClient,
        store: AgentKnowledgeStore,
        ingestion: Any,
        biz: AgentProvisioner | None = None,
        producer: JobSender | None = None,
        user_store: UserSubjectLookup | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._llm = llm
        self._store = store
        self._ingestion = ingestion
        self._biz = biz
        self._producer = producer
        self._user_store = user_store

    # ── 归属校验 ──

    async def _get_owned_agent(self, owner_user_id: int, agent_id: int) -> Agent:
        agent = await self._repo.get_agent(agent_id)
        if agent is None or int(agent.owner_user_id) != int(owner_user_id):
            raise NotFoundError("Agent 不存在")
        if agent.status == "deleted":
            raise NotFoundError("Agent 不存在")
        return agent

    async def _resolve_biz_owner(self, owner_user_id: int) -> str | None:
        subject = billing_subject.get()
        if subject:
            return subject
        if self._user_store is not None:
            return await self._user_store.find_subject_by_id(owner_user_id)
        return None

    # ── Agent CRUD ──

    async def list_agents(self, owner_user_id: int) -> list[dict[str, Any]]:
        agents = await self._repo.list_agents(owner_user_id)
        result: list[dict[str, Any]] = []
        for agent in agents:
            count = await self._repo.count_knowledge(int(agent.id))
            result.append(agent_out(agent, count))
        return result

    async def get_agent(self, owner_user_id: int, agent_id: int) -> dict[str, Any]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        count = await self._repo.count_knowledge(int(agent.id))
        return agent_out(agent, count)

    # 【RAG-15】校验额度后先落一条 pending Agent,再调 biz 开通身份并返回结果。
    #
    # 【执行流程】先数该用户名下未删 Agent 数量,达到 max_agents_per_user 抛 409;再从 billing_subject
    # (鉴权依赖写入的计费主体 contextvar)取 biz 所有者,缺失抛 400(必须有联合身份才能开通 biz bot);
    # 然后 INSERT 一条 status=pending 的 agents 行,最后调 _provision_agent 开通——开通失败会保留 pending 行
    # 并抛可重试错误,补偿入口是 retry_provision 与后台对账。
    async def create_agent(
        self,
        owner_user_id: int,
        *,
        name: str,
        avatar: str | None = None,
        description: str | None = None,
        instructions: str = "",
    ) -> dict[str, Any]:
        count = await self._repo.count_agents(owner_user_id)
        if count >= self._settings.max_agents_per_user:
            raise ConflictError(
                f"最多可创建 {self._settings.max_agents_per_user} 个 Agent",
                code="AGENT_LIMIT_REACHED",
            )
        biz_owner = billing_subject.get()
        if not biz_owner:
            raise BadRequestError("缺少联合身份,无法创建 Agent", code="FEDERATED_IDENTITY_REQUIRED")
        agent = await self._repo.create_agent(
            owner_user_id=owner_user_id,
            name=name,
            avatar=avatar,
            description=description,
            instructions=instructions or "",
            status="pending",
        )
        provisioned = await self._provision_agent(agent, int(biz_owner))
        return agent_out(provisioned, 0)

    async def retry_provision(self, owner_user_id: int, agent_id: int) -> dict[str, Any]:
        """pending Agent 的 provision 重试(失败仍保留 pending)。"""
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        if agent.status == "active" and agent.biz_bot_user_id is not None:
            count = await self._repo.count_knowledge(agent_id)
            return agent_out(agent, count)
        biz_owner = billing_subject.get()
        if not biz_owner:
            raise BadRequestError("缺少联合身份,无法开通 Agent", code="FEDERATED_IDENTITY_REQUIRED")
        provisioned = await self._provision_agent(agent, int(biz_owner))
        count = await self._repo.count_knowledge(agent_id)
        return agent_out(provisioned, count)

    # 【RAG-17】调 biz 开通 Agent 的 bot 身份,成功后把 bot id 与 active 状态回填本地 agents 行。
    #
    # 【执行流程】biz 通道未装配直接抛 503;否则调 biz.provision_agent(按 agent.id 幂等),从响应
    # data.botUserId 取 bot 用户 id(缺失或 <=0 视为失败);任一步异常都包装成 502 AGENT_PROVISION_FAILED;
    # 然后 update_agent_fields 回填 biz_bot_user_id 并置 active——若唯一键冲突(同一 bot 已绑别的 Agent)转 409;
    # 回填成功才说明开通完成。
    async def _provision_agent(self, agent: Agent, biz_owner_id: int) -> Agent:
        if self._biz is None:
            raise ApiError(503, "biz 通道未接入,无法开通 Agent", code="BIZ_UNAVAILABLE")
        try:
            resp = await self._biz.provision_agent(
                int(agent.id), biz_owner_id, agent.name, agent.avatar
            )
            data = resp.get("data") if isinstance(resp, dict) else None
            bot_raw = (data or {}).get("botUserId")
            bot_user_id = int(bot_raw) if bot_raw is not None else 0
            if bot_user_id <= 0:
                raise RuntimeError("biz provision 返回缺少 botUserId")
        except Exception as exc:
            logger.warning("biz provision 失败 agent=%s", agent.id, exc_info=True)
            raise ApiError(
                502,
                f"Agent 开通失败(agentId={agent.id}),请稍后重试",
                code="AGENT_PROVISION_FAILED",
            ) from exc
        try:
            updated = await self._repo.update_agent_fields(
                int(agent.id), {"biz_bot_user_id": bot_user_id, "status": "active"}
            )
        except IntegrityError as exc:
            logger.warning(
                "Agent 回填 biz 身份唯一冲突 agent=%s bot=%s",
                agent.id,
                bot_user_id,
                exc_info=True,
            )
            raise ApiError(
                409,
                f"Agent 开通冲突(agentId={agent.id}),请稍后重试",
                code="AGENT_PROVISION_CONFLICT",
            ) from exc
        if updated is None:
            raise RuntimeError(f"Agent 回填 biz 身份失败: {agent.id}")
        logger.info("Agent 已开通 id=%s bot=%s", agent.id, bot_user_id)
        return updated

    # 【RAG-19】更新 Agent 可改字段,改名或改头像时尽力同步 biz profile。
    #
    # 【执行流程】先归属校验;只保留允许字段(name/avatar/description/instructions),avatar 允许显式 null 表示清空,
    # 其它字段为 None 视为本次不修改;有改动就更新 agents 行;对比新旧 name/avatar,变了才调 _sync_biz_profile
    # 同步 biz(avatar 传 "" 表示清空、None 表示不修改);同步失败只记警告允许短暂不一致,最后带知识数返回。
    async def update_agent(
        self, owner_user_id: int, agent_id: int, updates: dict[str, Any]
    ) -> dict[str, Any]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        old_name = agent.name
        old_avatar = agent.avatar
        allowed: dict[str, Any] = {}
        for key in ("name", "avatar", "description", "instructions"):
            if key not in updates:
                continue
            value = updates[key]
            if key == "avatar":
                allowed[key] = value  # 显式 null 表示清空头像
            elif value is not None:
                allowed[key] = value
        if allowed:
            updated = await self._repo.update_agent_fields(agent_id, allowed)
            if updated is not None:
                agent = updated
        name_changed = "name" in allowed and allowed["name"] != old_name
        avatar_changed = "avatar" in allowed and allowed["avatar"] != old_avatar
        if name_changed or avatar_changed:
            avatar_for_biz: str | None = None
            if avatar_changed:
                # biz profile 约定:avatar 传 "" 表示清空,None 表示本次不修改
                raw_avatar = allowed["avatar"]
                avatar_for_biz = "" if raw_avatar is None else str(raw_avatar)
            await self._sync_biz_profile(
                agent,
                name=str(allowed["name"]) if name_changed else None,
                avatar=avatar_for_biz,
            )
        count = await self._repo.count_knowledge(agent_id)
        return agent_out(agent, count)

    # 【RAG-54】按启用/停用意图切换 Agent 的 status,停用后应答链路立即跳过该 Agent。
    #
    # 【执行流程】先按 owner 取 Agent(不存在/他人/已删统一 404);status 仍是 pending 或没有 biz bot 身份
    # 时抛 400(身份还没开通不能启停);否则把目标状态算成 active 或 disabled,与当前状态不同就更新
    # agents 行并刷新内存对象;启停不改 biz 身份与群成员关系,只影响 worker 查 active Agent 的结果;
    # 最后带知识数返回最新视图(重复启用/停用是幂等空操作)。
    async def set_agent_enabled(
        self, owner_user_id: int, agent_id: int, enabled: bool
    ) -> dict[str, Any]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        if agent.status == "pending" or agent.biz_bot_user_id is None:
            raise BadRequestError("Agent 尚未完成开通,不能启停", code="AGENT_NOT_READY")
        target = "active" if enabled else "disabled"
        if agent.status != target:
            updated = await self._repo.update_agent_fields(agent_id, {"status": target})
            if updated is not None:
                agent = updated
        count = await self._repo.count_knowledge(agent_id)
        return agent_out(agent, count)

    async def _sync_biz_profile(
        self, agent: Agent, *, name: str | None, avatar: str | None
    ) -> None:
        if (
            self._biz is None
            or agent.biz_bot_user_id is None
            or agent.status not in ("active", "disabled")
        ):
            return
        try:
            await self._biz.update_agent_profile(int(agent.id), name=name, avatar=avatar)
        except Exception:
            logger.warning(
                "同步 biz profile 失败(允许短暂不一致) agent=%s", agent.id, exc_info=True
            )

    # 【RAG-22】软删 Agent 并尽力注销 biz 身份、清理本地知识与向量,失败留给后台对账。
    #
    # 【执行流程】先归属校验,立刻把 status 置 deleted(让应答链路查不到 active Agent,马上停止应答);
    # 再调 _revoke_agent_safe 注销 biz bot 身份、_cleanup_agent_knowledge_safe 删 PG 分片/条目/文档与 Milvus 向量;
    # 两步都成功才写 cleaned_at=当前时间(标记清理完成);任一失败只记警告、cleaned_at 保持 NULL 等对账重试。
    async def delete_agent(self, owner_user_id: int, agent_id: int) -> None:
        """软删 → 注销 biz 身份 → 清知识/向量。先置 deleted 保证立即不可应答。"""
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        await self._repo.update_agent_fields(agent_id, {"status": "deleted"})
        revoke_ok = await self._revoke_agent_safe(
            agent_id, owner_user_id, biz_bot_user_id=agent.biz_bot_user_id
        )
        cleanup_ok = await self._cleanup_agent_knowledge_safe(agent_id)
        if revoke_ok and cleanup_ok:
            await self._repo.update_agent_fields(agent_id, {"cleaned_at": datetime.now(UTC)})
        else:
            logger.warning(
                "Agent 删除清理未完成(保留 cleaned_at=NULL 待对账重试) agent=%s revoke=%s cleanup=%s",
                agent_id,
                revoke_ok,
                cleanup_ok,
            )
        logger.info("Agent 已删除 id=%s", agent_id)

    async def _revoke_agent_safe(
        self, agent_id: int, owner_user_id: int, *, biz_bot_user_id: int | None = None
    ) -> bool:
        """尝试注销 biz 身份;返回是否已无待办(未开通或注销成功)。"""
        if biz_bot_user_id is None:
            logger.info("Agent 尚未开通 biz 身份,跳过注销 agent=%s", agent_id)
            return True
        if self._biz is None:
            logger.warning("biz 通道未接入,跳过 Agent 身份注销 agent=%s", agent_id)
            return False
        try:
            biz_owner = await self._resolve_biz_owner(owner_user_id)
            if not biz_owner:
                logger.warning("无法解析 biz 所有者,跳过注销 agent=%s", agent_id)
                return False
            await self._biz.revoke_agent(agent_id, int(biz_owner))
            return True
        except Exception:
            logger.warning("biz revoke 失败(可由对账重试) agent=%s", agent_id, exc_info=True)
            return False

    async def _cleanup_agent_knowledge_safe(self, agent_id: int) -> bool:
        documents: list[Any] = []
        try:
            documents = await self._repo.list_documents(agent_id)
            await self._repo.delete_chunks_by_agent(agent_id)
            await self._repo.delete_items_by_agent(agent_id)
            await self._repo.delete_documents_by_agent(agent_id)
            await self._repo.delete_knowledge_events_by_agent(agent_id)
            await self._store.delete_by_agent(agent_id)
        except Exception:
            logger.warning("清理 Agent 知识失败(可由对账重试) agent=%s", agent_id, exc_info=True)
            return False
        for doc in documents:
            self._unlink_file_safe(str(getattr(doc, "storage_path", "")), agent_id)
        return True

    def _unlink_file_safe(self, path: str, agent_id: int) -> None:
        if not path:
            return
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("删除 Agent 文档文件失败 agent=%s path=%s: %s", agent_id, path, exc)

    # ── 补偿/对账 ──

    # 【RAG-24】对账扫描 pending 的 Agent,重试 biz 开通(按 agentId 幂等)。
    #
    # 【执行流程】biz 未装配直接返回 0;查所有 status=pending 的 Agent,逐个用 user_store 把 owner_user_id
    # (本地用户 id)反查成 biz subject(计费/身份主体);查不到 subject 跳过,查到就调 _provision_agent 开通;
    # 单个失败只记日志继续下一个,最后返回本轮补齐数量。
    async def reconcile_pending_agents(self) -> int:
        """对账:扫描 pending Agent 重试 biz provision(幂等,以 agentId 为键)。"""
        if self._biz is None:
            logger.warning("biz 通道未接入,跳过 pending Agent 对账")
            return 0
        agents = await self._repo.list_agents_by_status("pending")
        fixed = 0
        for agent in agents:
            if self._user_store is None:
                logger.warning("缺少 user_store,跳过 pending Agent 对账 agent=%s", agent.id)
                return fixed
            try:
                subject = await self._user_store.find_subject_by_id(int(agent.owner_user_id))
                if not subject:
                    logger.warning("pending Agent 所有者无 biz 身份 agent=%s", agent.id)
                    continue
                await self._provision_agent(agent, int(subject))
                fixed += 1
            except Exception:
                logger.warning("pending Agent 对账失败 agent=%s", agent.id, exc_info=True)
        return fixed

    # 【RAG-25】对账扫描已删但尚未清理完成的 Agent,补做 revoke 与知识清理。
    #
    # 【执行流程】查 status=deleted 且 cleaned_at IS NULL 的行(只在删失败或中途崩溃时存在);
    # 逐个调 _revoke_agent_safe 与 _cleanup_agent_knowledge_safe,两步都成功才写 cleaned_at 并计数返回;
    # 失败的保持 NULL 等下一轮重试。
    async def reconcile_deleted_agents(self) -> int:
        """对账:只扫 status=deleted 且 cleaned_at IS NULL 的 Agent,补齐 revoke/清理。"""
        agents = await self._repo.list_deleted_agents_to_clean()
        cleaned = 0
        for agent in agents:
            revoke_ok = await self._revoke_agent_safe(
                int(agent.id),
                int(agent.owner_user_id),
                biz_bot_user_id=agent.biz_bot_user_id,
            )
            cleanup_ok = await self._cleanup_agent_knowledge_safe(int(agent.id))
            if revoke_ok and cleanup_ok:
                await self._repo.update_agent_fields(
                    int(agent.id), {"cleaned_at": datetime.now(UTC)}
                )
                cleaned += 1
        return cleaned

    # ── 知识条目 ──

    async def get_knowledge(self, owner_user_id: int, agent_id: int) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        items = await self._repo.list_items(agent_id)
        documents = await self._repo.list_documents(agent_id)
        return {
            "items": [item_out(item) for item in items],
            "documents": [document_out(doc) for doc in documents],
        }

    # 【RAG-66】记录知识库变更历史(追加式快照,失败只告警不影响主操作).
    async def _record_knowledge_event(
        self,
        *,
        agent_id: int,
        action: str,
        target_type: str,
        target_id: int | None,
        title: str,
        detail: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        try:
            await self._repo.add_knowledge_event(
                agent_id=agent_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                title=title,
                detail=detail,
                data=data,
            )
        except Exception:
            logger.warning(
                "记录知识变更历史失败 agent=%s action=%s", agent_id, action, exc_info=True
            )

    async def get_knowledge_history(
        self,
        owner_user_id: int,
        agent_id: int,
        *,
        limit: int = 50,
        before_id: int | None = None,
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        safe_limit = max(1, min(int(limit), 100))
        rows = await self._repo.list_knowledge_events(
            agent_id, limit=safe_limit + 1, before_id=before_id
        )
        has_more = len(rows) > safe_limit
        selected = rows[:safe_limit]
        items = [knowledge_event_out(row) for row in selected]
        next_before_id = int(selected[-1].id) if has_more and selected else None
        return {
            "items": items,
            "hasMore": has_more,
            "nextBeforeId": next_before_id,
        }

    # 【RAG-28】创建一条文本知识条目并同步执行摄取。
    #
    # 【执行流程】先归属校验;INSERT 一条 status=pending 的条目,拿到 id 后立即调 _ingest_item_and_refresh
    # 做切分与写向量(文本条目 ≤8000 字,在 HTTP 请求内同步跑),返回刷新后的条目视图。
    async def create_item(
        self, owner_user_id: int, agent_id: int, *, title: str, content: str
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        item = await self._repo.create_item(
            agent_id=agent_id, title=title, content=content, status="pending"
        )
        result = await self._ingest_item_and_refresh(int(item.id))
        title_out = str(result.get("title") or "")
        content_out = str(result.get("content") or "")
        await self._record_knowledge_event(
            agent_id=agent_id,
            action="item_created",
            target_type="text",
            target_id=int(item.id),
            title=title_out,
            data={
                "title": title_out,
                "content": content_out,
                "status": result.get("status"),
                "errorMsg": result.get("errorMsg"),
                "charCount": len(content_out),
            },
        )
        return result

    async def update_item(
        self,
        owner_user_id: int,
        agent_id: int,
        item_id: int,
        *,
        title: str | None = None,
        content: str | None = None,
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        item = await self._repo.get_item(item_id)
        if item is None or int(item.agent_id) != int(agent_id):
            raise NotFoundError("知识条目不存在")
        old_title = str(item.title or "")
        old_content = str(item.content or "")
        values: dict[str, Any] = {}
        if title is not None:
            values["title"] = title
        if content is not None:
            values["content"] = content
        if values:
            await self._repo.update_item_fields(item_id, values)
        result = await self._ingest_item_and_refresh(item_id)
        new_title = str(result.get("title") or "")
        new_content = str(result.get("content") or "")
        title_changed = new_title != old_title
        content_changed = new_content != old_content
        changed = title_changed or content_changed
        event_data: dict[str, Any] = {
            "title": new_title,
            "content": new_content,
            "status": result.get("status"),
            "errorMsg": result.get("errorMsg"),
            "charCount": len(new_content),
            "titleChanged": title_changed,
            "contentChanged": content_changed,
        }
        if changed:
            event_data["previous"] = {"title": old_title, "content": old_content}
        await self._record_knowledge_event(
            agent_id=agent_id,
            action="item_updated" if changed else "item_retried",
            target_type="text",
            target_id=int(item_id),
            title=new_title,
            data=event_data,
        )
        return result

    # 【RAG-29】调摄取后重新读取条目状态,摄取失败也不向调用方抛错。
    #
    # 【执行流程】调 ingestion.ingest_item 切分并写向量;异常只记警告(条目自身已被 ingest_item 置为 failed
    # 并写 error_msg,调用方用 PUT 重试);最后重新查库返回最新条目,条目被并发删掉则 404。
    async def _ingest_item_and_refresh(self, item_id: int) -> dict[str, Any]:
        try:
            await self._ingestion.ingest_item(item_id)
        except Exception:
            logger.warning("知识条目摄取失败 item=%s", item_id, exc_info=True)
        item = await self._repo.get_item(item_id)
        if item is None:
            raise NotFoundError("知识条目不存在")
        return item_out(item)

    async def delete_item(self, owner_user_id: int, agent_id: int, item_id: int) -> None:
        await self._get_owned_agent(owner_user_id, agent_id)
        item = await self._repo.get_item(item_id)
        if item is None or int(item.agent_id) != int(agent_id):
            raise NotFoundError("知识条目不存在")
        chunks = await self._repo.list_chunks_by_source(
            agent_id=agent_id, source_type=SOURCE_TEXT, source_id=item_id
        )
        vector_ids = [chunk.vector_id for chunk in chunks]
        await self._repo.delete_chunks_by_source(source_type=SOURCE_TEXT, source_id=item_id)
        await self._repo.delete_item(item_id)
        if vector_ids:
            try:
                await self._store.delete_by_ids(vector_ids)
            except Exception:
                logger.warning(
                    "知识条目向量清理失败(已删 PG 分片,检索不会命中) item=%s",
                    item_id,
                    exc_info=True,
                )
        await self._record_knowledge_event(
            agent_id=agent_id,
            action="item_deleted",
            target_type="text",
            target_id=int(item_id),
            title=str(item.title or ""),
            data={
                "title": str(item.title or ""),
                "content": str(item.content or ""),
                "status": item.status,
                "errorMsg": item.error_msg,
                "charCount": len(str(item.content or "")),
            },
        )
        logger.info("知识条目已删除 item=%s", item_id)

    # ── 知识文档 ──

    # 【RAG-32】校验并保存上传文件,建 queued 文档行后投递 Pulsar 异步摄取作业。
    #
    # 【执行流程】先归属校验,还原被 latin-1 误解的中文文件名,校验扩展名支持与文件大小上限;
    # 把字节写到 document_storage_dir/agents/<agent_id>/<uuid4>-原文件名(用 asyncio.to_thread 避免阻塞事件循环),
    # 再建 status=queued 的 agent_documents 行(失败删文件再抛);若队列生产者未装配或 send 失败,把文档置 failed、
    # 删已落盘文件并抛 503;成功则返回 documentId 与 status。
    async def upload_document(
        self,
        owner_user_id: int,
        agent_id: int,
        *,
        filename: str,
        mime_type: str,
        data: bytes,
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        original_name = normalize_filename(filename)
        if not is_supported(original_name):
            raise BadRequestError(f"不支持的文件类型({SUPPORTED_HINT})")
        if len(data) > self._settings.document_max_bytes:
            raise BadRequestError(f"文件过大,上限 {self._settings.document_max_bytes} 字节")

        storage_dir = Path(self._settings.document_storage_dir) / "agents" / str(agent_id)
        storage_dir.mkdir(parents=True, exist_ok=True)
        storage_path = storage_dir / f"{uuid4()}-{os.path.basename(original_name)}"
        await asyncio.to_thread(storage_path.write_bytes, data)

        try:
            doc = await self._repo.create_document(
                agent_id=agent_id,
                filename=original_name,
                mime_type=mime_type or "application/octet-stream",
                size_bytes=len(data),
                storage_path=str(storage_path),
                status="queued",
            )
        except Exception:
            self._unlink_file_safe(str(storage_path), agent_id)
            raise
        upload_data = {
            "filename": original_name,
            "mimeType": doc.mime_type,
            "sizeBytes": int(doc.size_bytes),
            "status": "queued",
        }
        if self._producer is None:
            await self._repo.update_document_fields(
                int(doc.id), {"status": "failed", "error_msg": "任务队列未装配"}
            )
            await self._record_knowledge_event(
                agent_id=agent_id,
                action="document_failed",
                target_type="document",
                target_id=int(doc.id),
                title=original_name,
                detail="任务队列未装配",
                data={**upload_data, "status": "failed", "errorMsg": "任务队列未装配"},
            )
            self._unlink_file_safe(str(storage_path), agent_id)
            raise ApiError(503, "任务队列未就绪,请稍后重试", code="QUEUE_UNAVAILABLE")
        try:
            await self._producer.send(
                RunJob(
                    run_id=f"agent-doc-{doc.id}",
                    user_id=owner_user_id,
                    kind=RUN_JOB_KIND_AGENT_KNOWLEDGE_INGEST,
                )
            )
        except Exception as exc:
            await self._repo.update_document_fields(
                int(doc.id), {"status": "failed", "error_msg": "文档摄取任务入队失败"}
            )
            await self._record_knowledge_event(
                agent_id=agent_id,
                action="document_failed",
                target_type="document",
                target_id=int(doc.id),
                title=original_name,
                detail="文档摄取任务入队失败",
                data={
                    **upload_data,
                    "status": "failed",
                    "errorMsg": "文档摄取任务入队失败",
                },
            )
            self._unlink_file_safe(str(storage_path), agent_id)
            raise ApiError(
                503, "文档摄取任务入队失败,请稍后重试", code="QUEUE_UNAVAILABLE"
            ) from exc
        await self._record_knowledge_event(
            agent_id=agent_id,
            action="document_uploaded",
            target_type="document",
            target_id=int(doc.id),
            title=original_name,
            data=upload_data,
        )
        logger.info("知识文档已上传 doc=%s agent=%s file=%s", doc.id, agent_id, original_name)
        return {"documentId": int(doc.id), "status": str(doc.status)}

    async def get_document(
        self, owner_user_id: int, agent_id: int, document_id: int
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        doc = await self._repo.get_document(document_id)
        if doc is None or int(doc.agent_id) != int(agent_id):
            raise NotFoundError("知识文档不存在")
        return document_out(doc)

    async def delete_document(self, owner_user_id: int, agent_id: int, document_id: int) -> None:
        await self._get_owned_agent(owner_user_id, agent_id)
        doc = await self._repo.get_document(document_id)
        if doc is None or int(doc.agent_id) != int(agent_id):
            raise NotFoundError("知识文档不存在")
        chunks = await self._repo.list_chunks_by_source(
            agent_id=agent_id, source_type=SOURCE_DOC, source_id=document_id
        )
        vector_ids = [chunk.vector_id for chunk in chunks]
        await self._repo.delete_chunks_by_source(source_type=SOURCE_DOC, source_id=document_id)
        await self._repo.delete_document(document_id)
        if vector_ids:
            try:
                await self._store.delete_by_ids(vector_ids)
            except Exception:
                logger.warning(
                    "知识文档向量清理失败(已删 PG 分片,检索不会命中) doc=%s",
                    document_id,
                    exc_info=True,
                )
        self._unlink_file_safe(str(doc.storage_path), agent_id)
        await self._record_knowledge_event(
            agent_id=agent_id,
            action="document_deleted",
            target_type="document",
            target_id=int(document_id),
            title=str(doc.filename),
            data={
                "filename": str(doc.filename),
                "mimeType": str(doc.mime_type),
                "sizeBytes": int(doc.size_bytes),
                "status": str(doc.status),
                "chunkCount": int(doc.chunk_count or 0),
                "errorMsg": doc.error_msg,
            },
        )
        logger.info("知识文档已删除 doc=%s agent=%s", document_id, agent_id)
