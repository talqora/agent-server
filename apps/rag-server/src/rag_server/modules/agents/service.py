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

    async def _sync_biz_profile(
        self, agent: Agent, *, name: str | None, avatar: str | None
    ) -> None:
        if self._biz is None or agent.biz_bot_user_id is None or agent.status != "active":
            return
        try:
            await self._biz.update_agent_profile(int(agent.id), name=name, avatar=avatar)
        except Exception:
            logger.warning(
                "同步 biz profile 失败(允许短暂不一致) agent=%s", agent.id, exc_info=True
            )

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

    async def create_item(
        self, owner_user_id: int, agent_id: int, *, title: str, content: str
    ) -> dict[str, Any]:
        await self._get_owned_agent(owner_user_id, agent_id)
        item = await self._repo.create_item(
            agent_id=agent_id, title=title, content=content, status="pending"
        )
        return await self._ingest_item_and_refresh(int(item.id))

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
        values: dict[str, Any] = {}
        if title is not None:
            values["title"] = title
        if content is not None:
            values["content"] = content
        if values:
            await self._repo.update_item_fields(item_id, values)
        return await self._ingest_item_and_refresh(item_id)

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
        logger.info("知识条目已删除 item=%s", item_id)

    # ── 知识文档 ──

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
        if self._producer is None:
            await self._repo.update_document_fields(
                int(doc.id), {"status": "failed", "error_msg": "任务队列未装配"}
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
            self._unlink_file_safe(str(storage_path), agent_id)
            raise ApiError(
                503, "文档摄取任务入队失败,请稍后重试", code="QUEUE_UNAVAILABLE"
            ) from exc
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
        logger.info("知识文档已删除 doc=%s agent=%s", document_id, agent_id)
