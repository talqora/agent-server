"""biz 桥接入站端点(rag-http 内部路径,仅 biz 调用,X-Agent-Token 共享令牌)。

main.py 以 prefix="/api" 挂载,故 router 内路径写 /internal/agent/...。
webhook 只做「鉴权 → 仅接受 group_mention → 幂等落库 → 入队」,不阻塞 biz 的事件推送;
重复投递(唯一键冲突)同样返回 200 且不重复入队。
"""

from __future__ import annotations

import secrets
from typing import Annotated

from agent_core.auth import UnauthorizedError
from agent_core.queue import RUN_JOB_KIND_AGENT_EVENT, RunJob
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from rag_server.deps import CtxDep, ProducerDep
from rag_server.errors import BadRequestError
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
