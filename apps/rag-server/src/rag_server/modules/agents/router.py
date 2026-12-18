"""Agent 面板 API(用户态 JWT,/api 前缀;响应统一 {"success": true, "data": ...}).

只负责 Agent CRUD/启停/provision 补偿;知识库管理与 Agent 授权在 knowledge 域路由。
所有接口按 owner_user_id 做归属校验,非本人一律 404。
"""

from __future__ import annotations

from typing import Any

from agent_core.billing import billing_subject
from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse

from rag_server.deps import CtxDep, CurrentUserId, ProducerDep
from rag_server.errors import NotFoundError
from rag_server.modules.agents.memory import MemoryService, MemoryStore
from rag_server.modules.agents.memory_inspect import AgentMemoryInspectStore
from rag_server.modules.agents.pipeline import GroupMemoryStore
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.agents.schemas import (
    AgentCreateReq,
    AgentUpdateReq,
    MemoryConsolidateReq,
    MemoryCreateReq,
    MemoryUpdateReq,
)
from rag_server.modules.agents.service import AgentService

router = APIRouter(tags=["agents"])


def _ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data})


def _service(ctx: CtxDep) -> AgentService:
    return AgentService(
        repo=AgentRepository(ctx.session_factory),
        settings=ctx.settings,
        biz=ctx.biz_client,
        user_store=ctx.user_store,
    )


def _memory_service(ctx: CtxDep, producer: Any = None) -> MemoryService:
    return MemoryService(
        repo=AgentRepository(ctx.session_factory),
        store=MemoryStore(ctx.session_factory),
        settings=ctx.settings,
        biz=ctx.biz_client,
        producer=producer,
    )


async def _actor_biz_user_id(ctx: CtxDep, user_id: int) -> int | None:
    subject = billing_subject.get()
    if subject:
        try:
            return int(subject)
        except (TypeError, ValueError):
            return None
    if ctx.user_store is not None:
        try:
            found = await ctx.user_store.find_subject_by_id(user_id)
            if found:
                return int(found)
        except (TypeError, ValueError):
            return None
        except Exception:
            return None
    return None


@router.get("/agents")
async def list_agents(user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).list_agents(user_id))


# 【RAG-14】接收创建 Agent 请求。
#
# 【执行流程】请求体经 schema 校验后调 AgentService.create_agent 建行开通,返回 201 与 Agent 视图。
@router.post("/agents", status_code=201)
async def create_agent(
    req: AgentCreateReq, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    data = await _service(ctx).create_agent(
        user_id,
        name=req.name,
        avatar=req.avatar,
        description=req.description,
        instructions=req.instructions,
    )
    return _ok(data, status_code=201)


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).get_agent(user_id, agent_id))


# 【RAG-18】接收更新 Agent 请求。
#
# 【执行流程】只把显式传入字段(exclude_unset)交给 update_agent,改名/头像同步 biz 后返回视图。
@router.put("/agents/{agent_id}")
async def update_agent(
    agent_id: int,
    req: AgentUpdateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    data = await _service(ctx).update_agent(user_id, agent_id, req.model_dump(exclude_unset=True))
    return _ok(data)


# 【RAG-21】接收删除 Agent 请求。
#
# 【执行流程】调 delete_agent 软删并尽力注销 biz 身份(不动用户知识库),返回 204。
@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> Response:
    await _service(ctx).delete_agent(user_id, agent_id)
    return Response(status_code=204)


@router.post("/agents/{agent_id}/provision")
async def retry_provision(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).retry_provision(user_id, agent_id))


# 【RAG-52】接收启用 Agent 请求。
#
# 【执行流程】调 set_agent_enabled(enabled=True)校验归属与开通状态后切 active 并返回视图。
@router.post("/agents/{agent_id}/enable")
async def enable_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).set_agent_enabled(user_id, agent_id, True))


# 【RAG-53】接收停用 Agent 请求。
#
# 【执行流程】调 set_agent_enabled(enabled=False)校验归属与开通状态后切 disabled 并返回视图。
@router.post("/agents/{agent_id}/disable")
async def disable_agent(agent_id: int, user_id: CurrentUserId, ctx: CtxDep) -> JSONResponse:
    return _ok(await _service(ctx).set_agent_enabled(user_id, agent_id, False))


@router.get("/agents/{agent_id}/memories")
async def list_agent_memories(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None),
    status: str | None = Query(default=None),
) -> JSONResponse:
    data = await _memory_service(ctx).list_memories(
        user_id, agent_id, group_id=groupId, status=status
    )
    return _ok(data)


@router.post("/agents/{agent_id}/memories")
async def create_agent_memory(
    agent_id: int,
    req: MemoryCreateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data, created = await _memory_service(ctx).add_memory(
        user_id,
        agent_id,
        group_id=req.group_id,
        content=req.content,
        biz_user_id=biz_user_id,
    )
    return _ok(data, status_code=201 if created else 200)


@router.patch("/agents/{agent_id}/memories/{memory_id}")
async def update_agent_memory(
    agent_id: int,
    memory_id: int,
    req: MemoryUpdateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data = await _memory_service(ctx).update_memory(
        user_id,
        agent_id,
        memory_id,
        content=req.content,
        biz_user_id=biz_user_id,
    )
    return _ok(data)


@router.delete("/agents/{agent_id}/memories/{memory_id}")
async def forget_agent_memory(
    agent_id: int,
    memory_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    biz_user_id = await _actor_biz_user_id(ctx, user_id)
    data = await _memory_service(ctx).forget_memory(
        user_id, agent_id, memory_id, biz_user_id=biz_user_id
    )
    return _ok(data)


# 【RAG-219】所有者查询某 Agent 在某群的分层记忆覆盖水位/区间/死信/数据量。
#
# 【执行流程】从路径取 agent_id/group_id、从鉴权取当前用户 id;查 Agent,不存在/已删/非所有者都抛 NotFoundError;
# 构造 GroupMemoryStore 调 coverage_snapshot(f"{agent_id}:{group_id}", f"group_{group_id}"),
# 结果用 _ok 包装返回。
#
# 【潜在问题/优化方向】把“不存在”和“非所有者”统一返回 NotFound 避免泄露 Agent 存在性;
# 端点只读 DB 聚合,覆盖快照非事务一致,仅用于观测。
@router.get("/agents/{agent_id}/groups/{group_id}/coverage")
async def get_group_coverage(
    agent_id: int, group_id: int, user_id: CurrentUserId, ctx: CtxDep
) -> JSONResponse:
    """查看某 Agent 在群内的分层记忆覆盖水位/区间/死信/数据量(仅所有者)。"""
    repo = AgentRepository(ctx.session_factory)
    agent = await repo.get_agent(agent_id)
    if (
        agent is None
        or agent.status == "deleted"
        or int(agent.owner_user_id) != int(user_id)
    ):
        raise NotFoundError("Agent 不存在")
    snapshot = await GroupMemoryStore(ctx.session_factory).coverage_snapshot(
        f"{int(agent_id)}:{int(group_id)}", f"group_{int(group_id)}"
    )
    return _ok(snapshot)


# 【RAG-248】所有者查询某 Agent 持久化的真实分层摘要树(只读;不带 groupId 返回群列表)。
#
# 【执行流程】从路径取 agent_id、从鉴权取当前用户 id;查 Agent,不存在/已删/非所有者都抛
# NotFoundError(不泄露存在性);通过后调 GroupMemoryStore.agent_summary_trees(agent_id, group_id):
# 不带 groupId 返回各群摘要元数据,带 groupId 返回该群嵌套树;结果用 _ok 包装回 200。
#
# 【潜在问题/优化方向】树按群懒加载避免一次返回所有群节点;单群仍可能较大且只有 active 节点,
# stale/superseded 历史版本不在面板展示;后续如需观测历史版本可加 include_history 参数。
@router.get("/agents/{agent_id}/summary-trees")
async def get_agent_summary_trees(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None, gt=0),
) -> JSONResponse:
    repo = AgentRepository(ctx.session_factory)
    agent = await repo.get_agent(agent_id)
    if (
        agent is None
        or agent.status == "deleted"
        or int(agent.owner_user_id) != int(user_id)
    ):
        raise NotFoundError("Agent 不存在")
    data = await GroupMemoryStore(ctx.session_factory).agent_summary_trees(
        int(agent_id), group_id=groupId
    )
    return _ok(data)


# 【RAG-267】校验当前用户是该 Agent 的所有者且 Agent 未删除。
#
# 【执行流程】用 AgentRepository.get_agent 按主键查 Agent;行不存在、status='deleted'、
# owner_user_id 与当前用户不匹配这三种情况统一抛 NotFoundError("Agent 不存在"),
# 通过后原样返回 Agent 行(供路由层继续调用只读存储)。
#
# 【潜在问题/优化方向】"不存在"和"非所有者"返回同一 404,避免泄露 Agent 是否存在;
# 该校验与后续只读查询分两次请求数据库,并发删除时仍可能读到已删 Agent 的数据。
async def _require_owned_agent(ctx: CtxDep, agent_id: int, user_id: int) -> Any:
    repo = AgentRepository(ctx.session_factory)
    agent = await repo.get_agent(agent_id)
    if (
        agent is None
        or agent.status == "deleted"
        or int(agent.owner_user_id) != int(user_id)
    ):
        raise NotFoundError("Agent 不存在")
    return agent


# 【RAG-268】所有者查看当前 Agent 持久化记忆的数据量总览。
#
# 【执行流程】先调 _require_owned_agent 做归属/删除校验(不通过抛 NotFoundError);
# 通过后调 AgentMemoryInspectStore.overview 拿到各群与 totals 聚合,结果用 _ok 包装回 200。
#
# 【潜在问题/优化方向】overview 内部有多个不带分页的聚合查询,群的规模很大时仍可能慢;
# 当前没有缓存,面板高频刷新会放大 DB 压力。
@router.get("/agents/{agent_id}/memory-overview")
async def get_agent_memory_overview(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).overview(int(agent_id))
    return _ok(data)


# 【RAG-269】所有者分页查看当前 Agent 的会话滚动摘要(L2)。
#
# 【执行流程】先 _require_owned_agent 校验归属;再调 AgentMemoryInspectStore.conversation_summaries
# 按 groupId 与 limit/offset 分页返回,结果用 _ok 包装。groupId 非法(<=0)由 FastAPI Query 直接 422。
#
# 【潜在问题/优化方向】limit 上限 100 时仍要全量 count,若摘要表很大可改游标分页;
# 排序按 updated_at DESC 未建复合索引,数据量大时可能产生临时排序。
@router.get("/agents/{agent_id}/conversation-summaries")
async def get_agent_conversation_summaries(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None, gt=0),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).conversation_summaries(
        int(agent_id), group_id=groupId, limit=limit, offset=offset
    )
    return _ok(data)


# 【RAG-270】所有者分页查看当前 Agent 范围内的时序事实(L4)。
#
# 【执行流程】先 _require_owned_agent 校验归属;再调 AgentMemoryInspectStore.facts 按
# groupId/status/limit/offset 过滤,status 非法抛 BadRequestError(400),结果用 _ok 包装。
#
# 【潜在问题/优化方向】facts 按 conversation_id 集合 + agent_id 条件过滤,依赖
# ix_conversation_facts_scope 索引;跨群查询 IN 列表过长时索引效率会下降。
@router.get("/agents/{agent_id}/facts")
async def get_agent_facts(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None, gt=0),
    status: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).facts(
        int(agent_id), group_id=groupId, status=status, limit=limit, offset=offset
    )
    return _ok(data)


# 【RAG-271】所有者分页查看当前 Agent 群范围内的会话线程列表。
#
# 【执行流程】先 _require_owned_agent 校验归属;再调 AgentMemoryInspectStore.threads 按
# groupId/limit/offset 分页(每页线程批量聚合 thread_messages 得 messageCount),结果用 _ok 包装。
#
# 【潜在问题/优化方向】线程列表只返回线程元数据与 messageCount,不返回消息正文;
# 若前端需要 thread detail 需点进 GET /agents/{agent_id}/threads/{thread_id}。
@router.get("/agents/{agent_id}/threads")
async def get_agent_threads(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None, gt=0),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).threads(
        int(agent_id), group_id=groupId, limit=limit, offset=offset
    )
    return _ok(data)


# 【RAG-272】所有者查看单个线程详情(线程元数据 + 归属消息列表)。
#
# 【执行流程】先 _require_owned_agent 校验归属;再调 AgentMemoryInspectStore.thread_detail,
# 线程不存在或不属于本 Agent 的 active scope 抛 NotFoundError("线程不存在"),通过后用 _ok 包装。
#
# 【潜在问题/优化方向】thread_id 是字符串主键没有长度上限校验,超长输入会直接进 DB 查询;
# thread_messages 只存归属关系没有正文,详情页不能展示消息内容(有意不跨服务调 biz)。
@router.get("/agents/{agent_id}/threads/{thread_id}")
async def get_agent_thread_detail(
    agent_id: int,
    thread_id: str,
    user_id: CurrentUserId,
    ctx: CtxDep,
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).thread_detail(
        int(agent_id), thread_id
    )
    return _ok(data)


# 【RAG-273】所有者分页查看当前 Agent 范围内的原始消息分块(L2)。
#
# 【执行流程】先 _require_owned_agent 校验归属;再调 AgentMemoryInspectStore.message_chunks 按
# groupId/status/limit/offset 过滤,status 非法抛 BadRequestError(400),结果用 _ok 包装。
#
# 【潜在问题/优化方向】每条分块带 content 正文,limit 100 时单页响应可能很大;
# 如需全文浏览可加前端截断或单独返回摘要片段字段。
@router.get("/agents/{agent_id}/message-chunks")
async def get_agent_message_chunks(
    agent_id: int,
    user_id: CurrentUserId,
    ctx: CtxDep,
    groupId: int | None = Query(default=None, gt=0),
    status: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    await _require_owned_agent(ctx, agent_id, user_id)
    data = await AgentMemoryInspectStore(ctx.session_factory).message_chunks(
        int(agent_id), group_id=groupId, status=status, limit=limit, offset=offset
    )
    return _ok(data)


@router.post("/agents/{agent_id}/memories/consolidate", status_code=202)
async def consolidate_agent_memories(
    agent_id: int,
    req: MemoryConsolidateReq,
    user_id: CurrentUserId,
    ctx: CtxDep,
    producer: ProducerDep,
) -> JSONResponse:
    data = await _memory_service(ctx, producer).consolidate(
        user_id, agent_id, group_id=req.group_id
    )
    return _ok(data, status_code=202)
