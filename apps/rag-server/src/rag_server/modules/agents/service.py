"""Agent 面板业务服务:Agent CRUD(含 biz 身份开通/改名/注销补偿).

知识库是用户级资产,由 knowledge 域管理;Agent 删除只注销 biz 身份/移出群,
不删除任何知识库;Agent ↔ 知识库授权由 knowledge 域授权服务维护(级联清理)。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_core.billing import billing_subject
from agent_core.queue import RunJob
from sqlalchemy.exc import IntegrityError

from rag_server.db.models import Agent
from rag_server.errors import ApiError, BadRequestError, ConflictError, NotFoundError
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import AgentOut
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.agents.service")


class AgentProvisioner(Protocol):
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


def agent_out(agent: Agent, knowledge_base_count: int) -> dict[str, Any]:
    return AgentOut(
        id=int(agent.id),
        name=agent.name,
        avatar=agent.avatar,
        description=agent.description,
        instructions=agent.instructions or "",
        biz_user_id=int(agent.biz_bot_user_id) if agent.biz_bot_user_id is not None else None,
        status=agent.status,
        knowledge_base_count=knowledge_base_count,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
    ).model_dump(mode="json", by_alias=True)


class AgentService:
    def __init__(
        self,
        *,
        repo: AgentRepository,
        settings: Settings,
        biz: AgentProvisioner | None = None,
        user_store: UserSubjectLookup | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._biz = biz
        self._user_store = user_store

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

    async def list_agents(self, owner_user_id: int) -> list[dict[str, Any]]:
        agents = await self._repo.list_agents(owner_user_id)
        result: list[dict[str, Any]] = []
        for agent in agents:
            count = await self._repo.count_knowledge_base_grants(int(agent.id))
            result.append(agent_out(agent, count))
        return result

    async def get_agent(self, owner_user_id: int, agent_id: int) -> dict[str, Any]:
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        count = await self._repo.count_knowledge_base_grants(int(agent.id))
        return agent_out(agent, count)

    # 【RAG-15】创建 Agent:校验数量上限,落 pending 行后调 biz 开通。
    #
    # 【执行流程】统计 owner 已有 Agent 数(超限 409)→取当前请求的 biz 联合身份(缺失 400)→落 pending 行→
    # 调 _provision_agent 开通 biz bot 并回填 active/botUserId→返回 Agent 视图。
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
            raise BadRequestError(
                "缺少联合身份,无法创建 Agent", code="FEDERATED_IDENTITY_REQUIRED"
            )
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
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        if agent.status == "active" and agent.biz_bot_user_id is not None:
            count = await self._repo.count_knowledge_base_grants(agent_id)
            return agent_out(agent, count)
        biz_owner = billing_subject.get()
        if not biz_owner:
            raise BadRequestError(
                "缺少联合身份,无法开通 Agent", code="FEDERATED_IDENTITY_REQUIRED"
            )
        provisioned = await self._provision_agent(agent, int(biz_owner))
        count = await self._repo.count_knowledge_base_grants(agent_id)
        return agent_out(provisioned, count)

    # 【RAG-17】调 biz 内部端点开通 Agent 的 bot 身份并回填本地行。
    #
    # 【执行流程】biz 未装配抛 503→调 provision_agent 解析 botUserId(缺失/失败抛 502 保留 pending)→
    # 回填 biz_bot_user_id 与 active(唯一冲突 409)→返回更新行。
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

    # 【RAG-19】更新 Agent 可改字段,改名或头像变化时同步 biz profile。
    #
    # 【执行流程】校验归属→过滤允许字段(avatar 可传空,其余只收非空)→更新 PG→若改名/头像变化调 _sync_biz_profile(失败记日志)→返回视图。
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
            if key == "avatar" or value is not None:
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
                raw_avatar = allowed["avatar"]
                avatar_for_biz = "" if raw_avatar is None else str(raw_avatar)
            await self._sync_biz_profile(
                agent,
                name=str(allowed["name"]) if name_changed else None,
                avatar=avatar_for_biz,
            )
        count = await self._repo.count_knowledge_base_grants(agent_id)
        return agent_out(agent, count)

    # 【RAG-54】启停 Agent(切 active/disabled)并返回最新视图。
    #
    # 【执行流程】校验归属→pending 或未开通 biz 身份抛 400→目标状态与当前不同则更新 status→统计授权库数返回。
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
        count = await self._repo.count_knowledge_base_grants(agent_id)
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

    # 【RAG-22】软删 Agent 并尽力注销 biz 身份;不触碰用户知识库资产。
    #
    # 【执行流程】校验归属→置 status=deleted→删除该 Agent 的知识库授权关系→尽力 revoke biz bot/移出群→
    # 成功写 cleaned_at,失败保留 NULL 交给对账重试。
    async def delete_agent(self, owner_user_id: int, agent_id: int) -> None:
        """软删 Agent 并尽力注销 biz 身份;不触碰任何知识库资产(归属用户)."""
        agent = await self._get_owned_agent(owner_user_id, agent_id)
        await self._repo.update_agent_fields(agent_id, {"status": "deleted"})
        await self._repo.delete_knowledge_grants(agent_id)
        revoke_ok = await self._revoke_agent_safe(
            agent_id, owner_user_id, biz_bot_user_id=agent.biz_bot_user_id
        )
        if revoke_ok:
            await self._repo.update_agent_fields(agent_id, {"cleaned_at": datetime.now(UTC)})
        else:
            logger.warning(
                "Agent 删除清理未完成(保留 cleaned_at=NULL 待对账重试) agent=%s revoke=%s",
                agent_id,
                revoke_ok,
            )
        logger.info("Agent 已删除 id=%s", agent_id)

    async def _revoke_agent_safe(
        self, agent_id: int, owner_user_id: int, *, biz_bot_user_id: int | None = None
    ) -> bool:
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

    # 【RAG-24】对账扫描 pending Agent 重试 biz 开通。
    #
    # 【执行流程】biz 未装配跳过→查所有 pending Agent→逐个解析 owner 的 biz 身份→缺失跳过,存在则调 _provision_agent 修复并计数。
    async def reconcile_pending_agents(self) -> int:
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

    # 【RAG-25】对账扫描已删除但未清理完成的 Agent 补齐 biz 注销。
    #
    # 【执行流程】查 status=deleted 且 cleaned_at 为空的行→逐个调 _revoke_agent_safe→成功写 cleaned_at 并计数。
    async def reconcile_deleted_agents(self) -> int:
        """只扫 status=deleted 且 cleaned_at IS NULL 的 Agent,补齐 biz revoke."""
        agents = await self._repo.list_deleted_agents_to_clean()
        cleaned = 0
        for agent in agents:
            revoke_ok = await self._revoke_agent_safe(
                int(agent.id),
                int(agent.owner_user_id),
                biz_bot_user_id=agent.biz_bot_user_id,
            )
            if revoke_ok:
                await self._repo.update_agent_fields(
                    int(agent.id), {"cleaned_at": datetime.now(UTC)}
                )
                cleaned += 1
        return cleaned
