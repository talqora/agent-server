"""biz 桥接入站端点(rag-http 内部路径,仅 biz 调用,X-Agent-Token 共享令牌)。

main.py 以 prefix="/api" 挂载,故 router 内路径写 /internal/agent/...。
webhook 只做「鉴权 → 幂等落库 → 入队」,不阻塞 biz 的事件推送(S2 的 LLM
编排在 worker 侧跑);重复投递(唯一键冲突)同样返回 200 且不重复入队。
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
from rag_server.modules.bridge.service import BotRegistryService, InboundEventService

router = APIRouter(tags=["bridge"])


class AgentEventReq(BaseModel):
    """biz 事件 webhook 载荷(与 biz service/agent.go 的 AgentEvent json tag 逐字段对齐)。

    biz 侧用 omitempty:空数组 / 空 groupId 直接缺省,故这些字段给默认值;
    未知字段忽略(extra=ignore,与 Node ValidationPipe 行为一致)。
    """

    model_config = ConfigDict(extra="ignore")

    type: str  # group_mention / user_mentioned / message_created
    server_msg_id: int = Field(alias="serverMsgId")
    conversation_id: str = Field(alias="conversationId")
    seq: int
    sender_id: int = Field(alias="senderId")
    group_id: int | None = Field(default=None, alias="groupId")
    bot_user_ids: list[int] = Field(default_factory=list, alias="botUserIds")
    mentioned_user_ids: list[int] = Field(default_factory=list, alias="mentionedUserIds")
    indexed_user_ids: list[int] = Field(default_factory=list, alias="indexedUserIds")
    # S3 起 biz 携带消息原文(user_mentioned/message_created),供决策/索引直接消费
    content: str | None = Field(default=None)
    msg_type: str | None = Field(default=None, alias="msgType")
    timestamp: int  # unix 秒


class AgentBotUpsertReq(BaseModel):
    """biz 群助手登记载荷(与 biz botRegistration 的 json tag 对齐)。

    biz 停用群助手时以 enabled=false 的 upsert 表达(对齐 biz RegisterGroupBot:
    停用 = 登记 enabled=false),故 action 不区分处理,统一按 bot_user_id upsert、
    enabled 取请求值。
    """

    model_config = ConfigDict(extra="ignore")

    action: str = "upsert"  # upsert / remove
    bot_user_id: int = Field(alias="botUserId")
    group_id: int = Field(alias="groupId")
    owner_user_id: int = Field(alias="ownerUserId")
    enabled: bool


def require_agent_token(request: Request, ctx: CtxDep) -> None:
    """内部端点共享令牌校验(与 biz requireAgentToken 同源令牌)。

    配置为空 → 一律 401(未配置即未接入);比较用 secrets.compare_digest,
    避免普通 == 的时序侧信道。
    """
    expected = ctx.settings.agent_internal_token
    provided = request.headers.get("x-agent-token", "")
    if not expected or not secrets.compare_digest(str(expected), provided):
        raise UnauthorizedError("agent 内部令牌校验失败")


AgentTokenDep = Annotated[None, Depends(require_agent_token)]


@router.post("/internal/agent/events")
async def receive_agent_event(
    ctx: CtxDep,
    producer: ProducerDep,
    payload: AgentEventReq,
    _auth: AgentTokenDep,
) -> JSONResponse:
    """接收 biz 事件:幂等落库,新建成功才转 Pulsar 异步处理。

    biz 是「至少一次」投递:唯一键 (serverMsgId, type) 冲突时同样返回
    200 {"success": true} 且不重复入队(幂等,对齐 V-G4 验收)。
    """
    event_id, created = await InboundEventService(ctx.session_factory).record_event(
        server_msg_id=payload.server_msg_id,
        event_type=payload.type,
        # payload 存 biz 原始线格式(camelCase),S2 消费者与 biz 消息形状天然对齐
        payload=payload.model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    if created:
        # 只带定位信息;worker 按 run_id 反查 inbound_events 行(S2 再做 LLM 编排)
        await producer.send(
            RunJob(
                run_id=f"agent-event-{event_id}",
                user_id=0,  # bot/事件驱动,无本地用户身份
                kind=RUN_JOB_KIND_AGENT_EVENT,
            )
        )
    return JSONResponse(content={"success": True})


@router.post("/internal/agent/bots")
async def upsert_agent_bot(
    ctx: CtxDep,
    payload: AgentBotUpsertReq,
    _auth: AgentTokenDep,
) -> JSONResponse:
    """群化身登记:按 bot_user_id upsert agent_bots(enabled 取 biz 推送的最新值)。"""
    await BotRegistryService(ctx.session_factory).upsert(
        bot_user_id=payload.bot_user_id,
        group_id=payload.group_id,
        owner_user_id=payload.owner_user_id,
        enabled=payload.enabled,
    )
    return JSONResponse(content={"success": True})
