"""biz 桥接入站端点(rag-http 内部路径,仅 biz 调用,X-Agent-Token 共享令牌)。

main.py 以 prefix="/api" 挂载,故 router 内路径写 /internal/agent/...。
webhook 只做「鉴权 → 仅接受 group_mention → 幂等落库 → 入队」,不阻塞 biz 的事件推送;
重复投递(唯一键冲突)同样返回 200 且不重复入队。
"""

# 入口索引见 main.py 的 RAG 链路索引(RAG-07..RAG-106)。
# 本文件还包含 biz outbox 全量群消息事件端点 /internal/agent/message-events(见 RAG-106)。

from __future__ import annotations

import secrets
from typing import Annotated

from agent_core.auth import UnauthorizedError
from agent_core.queue import (
    RUN_JOB_KIND_AGENT_EVENT,
    RUN_JOB_KIND_AGENT_MESSAGE_EVENT,
    RunJob,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from rag_server.deps import CtxDep, ProducerDep
from rag_server.errors import BadRequestError
from rag_server.modules.agents.pipeline import GroupMemoryStore
from rag_server.modules.bridge.service import InboundEventService

router = APIRouter(tags=["bridge"])


class AgentEventReq(BaseModel):
    """biz 事件 webhook 载荷(设计 §5.4:唯一事件 group_mention)。"""

    model_config = ConfigDict(extra="ignore")

    type: str
    server_msg_id: int = Field(alias="serverMsgId")
    conversation_id: str = Field(alias="conversationId")
    seq: int
    sender_id: int = Field(alias="senderId")
    group_id: int | None = Field(default=None, alias="groupId")
    bot_user_ids: list[int] = Field(default_factory=list, alias="botUserIds")
    content: str | None = Field(default=None)
    msg_type: str | None = Field(default=None, alias="msgType")
    truncated: bool = False
    original_length: int | None = Field(default=None, alias="originalLength")
    timestamp: int  # unix 秒


# 【RAG-07】校验 biz 内部 webhook 请求头里的 X-Agent-Token 共享令牌。
#
# 【执行流程】取配置的 agent_internal_token 与请求头 x-agent-token;配置为空或两者不一致就抛 401。
# 用 secrets.compare_digest 做常量时间比较,避免通过响应耗时逐字节猜令牌。
def require_agent_token(request: Request, ctx: CtxDep) -> None:
    """内部端点共享令牌校验(配置为空 → 一律 401;常量时间比较)。"""
    expected = ctx.settings.agent_internal_token
    provided = request.headers.get("x-agent-token", "")
    if not expected or not secrets.compare_digest(str(expected), provided):
        raise UnauthorizedError("agent 内部令牌校验失败")


AgentTokenDep = Annotated[None, Depends(require_agent_token)]


# 【RAG-08】接收 biz 推送的 group_mention 事件,幂等落库后仅在新建成功时投递异步任务。
#
# 【执行流程】先校验 payload.type 必须是 group_mention,否则 400;再调 InboundEventService.record_event
# 落库(幂等:同一 server_msg_id+event_type 重复投递只保留第一行),payload 按 biz 原始 camelCase 线格式存;
# 只有 created=True 才通过 Pulsar 生产者发 agent_event 作业(重复投递不发,避免重复应答);
# 无论是否重复都返回 200,不阻塞 biz 的事件推送。
@router.post("/internal/agent/events")
async def receive_agent_event(
    ctx: CtxDep,
    producer: ProducerDep,
    payload: AgentEventReq,
    _auth: AgentTokenDep,
) -> JSONResponse:
    """接收 biz group_mention 事件:幂等落库,新建成功才转 Pulsar 异步处理。"""
    if payload.type != "group_mention":
        raise BadRequestError("仅支持 group_mention 事件")
    event_id, created = await InboundEventService(ctx.session_factory).record_event(
        server_msg_id=payload.server_msg_id,
        event_type=payload.type,
        # payload 存 biz 原始线格式(camelCase),worker 直接按事件形状解析
        payload=payload.model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    if created:
        await producer.send(
            RunJob(
                run_id=f"agent-event-{event_id}",
                user_id=0,  # 事件驱动,无本地用户身份(计费在应答时按 Agent 所有者)
                kind=RUN_JOB_KIND_AGENT_EVENT,
            )
        )
    return JSONResponse(content={"success": True})


class MessageEventReq(BaseModel):
    """biz outbox 投递的全量群消息事件(created/updated/deleted,不含大正文)。"""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(alias="eventId")
    conversation_id: str = Field(alias="conversationId")
    group_id: int | None = Field(default=None, alias="groupId")
    seq: int
    server_msg_id: int = Field(alias="serverMsgId")
    op: str = "created"
    version: int = 1
    occurred_at: str | None = Field(default=None, alias="occurredAt")


# 【RAG-106】接收 biz outbox 投递的全量群消息事件,幂等落库后仅新事件投递 Pulsar 作业。
#
# 【执行流程】先校验 op 只能是 created/updated/deleted、conversationId 非空且≤100 字符、seq 非负且 serverMsgId 为正;
# 再调 GroupMemoryStore.create_message_event 按 event_id 幂等写 rag.message_events(status=pending),
# 只有本次新建成功(created=True)才 producer.send 一条 agent_message_event 作业到 Pulsar,重复投递直接回 200。
#
# 【潜在问题/优化方向】写库与 producer.send 不是原子的:落库成功后发 Pulsar 失败会返回 500,biz 重试时因 event_id 已存在
# 得到 created=False 直接回 200 而不会重投;目前依赖 reconcile_once 扫 pending 事件兜底,
# 更稳妥的是发现重复事件仍为 pending 时补投或返回 5xx。
@router.post("/internal/agent/message-events")
async def receive_message_event(
    ctx: CtxDep,
    producer: ProducerDep,
    payload: MessageEventReq,
    _auth: AgentTokenDep,
) -> JSONResponse:
    """接收 biz outbox 全量群消息事件: 幂等写 rag.message_events,仅新建时投递流水线任务。"""
    if payload.op not in ("created", "updated", "deleted"):
        raise BadRequestError("仅支持 created/updated/deleted 操作")
    if not payload.conversation_id or len(payload.conversation_id) > 100:
        raise BadRequestError("缺少合法 conversationId")
    if payload.seq < 0 or payload.server_msg_id <= 0:
        raise BadRequestError("seq/serverMsgId 非法")
    store = GroupMemoryStore(ctx.session_factory)
    event_db_id, created = await store.create_message_event(
        event_id=payload.event_id,
        conversation_id=payload.conversation_id,
        group_id=payload.group_id,
        seq=payload.seq,
        server_msg_id=payload.server_msg_id,
        op=payload.op,
        version=payload.version,
        payload=payload.model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    if created:
        await producer.send(
            RunJob(
                run_id=f"message-event-{event_db_id}",
                user_id=0,
                kind=RUN_JOB_KIND_AGENT_MESSAGE_EVENT,
            )
        )
    return JSONResponse(content={"success": True, "created": created})
