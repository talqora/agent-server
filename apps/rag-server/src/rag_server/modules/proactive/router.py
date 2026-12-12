"""主动引擎用户端点(S6):主动中心(草稿列表/确认发送/丢弃)+ 设置读写。"""

from __future__ import annotations

from agent_core.billing import billing_subject
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from rag_server.deps import CtxDep, CurrentUserId
from rag_server.errors import NotFoundError

router = APIRouter(tags=["proactive"])


def _biz_subject(user_id: int) -> int:
    raw = billing_subject.get()
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return user_id


def _draft_json(d: object) -> dict[str, object]:
    return {
        "id": d.id,
        "conversationId": d.conversation_id,
        "contextMsgId": d.context_msg_id,
        "content": d.content,
        "status": d.status,
        "createdAt": d.created_at.isoformat(),
    }


@router.get("/proactive/drafts")
async def list_drafts(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    rows = await ctx.proactive.list_drafts(user_id)
    return {"success": True, "data": [_draft_json(d) for d in rows]}


@router.post("/proactive/drafts/{draft_id}/send")
async def send_draft(draft_id: int, user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    draft = await ctx.proactive.get_draft(user_id, draft_id)
    if draft is None or draft.status != "draft":
        raise NotFoundError("草稿不存在或已处理")
    await ctx.proactive.mark_draft(user_id, draft_id, "sent")
    # 发送由前端以本人身份经聊天通道上行(方案 D4:本人身份直发,agent 不代发)
    return {"success": True, "data": _draft_json(draft)}


@router.post("/proactive/drafts/{draft_id}/discard")
async def discard_draft(draft_id: int, user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    ok = await ctx.proactive.mark_draft(user_id, draft_id, "discarded")
    if not ok:
        raise NotFoundError("草稿不存在")
    return {"success": True}


@router.get("/proactive/settings")
async def get_settings(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    row = await ctx.proactive.get_settings(user_id)
    return {
        "success": True,
        "data": {
            "proactiveEnabled": row.proactive_enabled,
            "dailyRemindLimit": row.daily_remind_limit,
            "autoReplyGroups": row.auto_reply_groups,
        },
    }


class UpdateProactiveSettingsReq(BaseModel):
    model_config = ConfigDict(extra="ignore")

    proactiveEnabled: bool | None = Field(default=None, alias="proactiveEnabled")
    dailyRemindLimit: int | None = Field(default=None, alias="dailyRemindLimit", ge=0, le=50)
    autoReplyGroups: list[dict] | None = Field(default=None, alias="autoReplyGroups")


@router.put("/proactive/settings")
async def update_settings(
    user_id: CurrentUserId, ctx: CtxDep, body: UpdateProactiveSettingsReq
) -> dict[str, object]:
    row = await ctx.proactive.update_settings(
        user_id,
        biz_subject=_biz_subject(user_id),
        proactive_enabled=body.proactiveEnabled,
        daily_remind_limit=body.dailyRemindLimit,
        auto_reply_groups=body.autoReplyGroups,
    )
    return {
        "success": True,
        "data": {
            "proactiveEnabled": row.proactive_enabled,
            "dailyRemindLimit": row.daily_remind_limit,
            "autoReplyGroups": row.auto_reply_groups,
        },
    }
