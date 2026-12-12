"""聊天索引开关端点(用户态 JWT):面板「参考我的聊天记录」的开关读写。

enable 需要前端把用户 agent-token 一并传上来(开启后立即批量拉历史建索引,
拉取按 D7 转发 agent-token 给 biz 验签);关闭只需用户身份。
biz 开关同步用 billing_subject(biz 用户 id),不是本地联合身份 id。
"""

from __future__ import annotations

from agent_core.billing import billing_subject
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from rag_server.deps import CtxDep, CurrentUserId
from rag_server.errors import BadRequestError

router = APIRouter(tags=["chat_index"])


class EnableChatIndexReq(BaseModel):
    """开启聊天索引:agentToken 用于批量历史拉取(biz 验签,D7)。"""

    model_config = ConfigDict(extra="ignore")

    agent_token: str = Field(alias="agentToken")


def _biz_subject(user_id: int) -> int:
    """biz 侧用户 id(biz 开关薄表/事件过滤都以 biz id 为键)。

    HTTP 带 RS256 agent-token 时 billing_subject 已在 get_current_user 里置为
    sub(biz 用户 id);本地 HS256 兜底 token 无 sub,回退本地 id(仅本地调试路径)。
    """
    raw = billing_subject.get()
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return user_id


@router.post("/chat-index/enable")
async def enable_chat_index(
    user_id: CurrentUserId, ctx: CtxDep, body: EnableChatIndexReq
) -> dict[str, object]:
    if not body.agent_token.strip():
        raise BadRequestError("缺少 agentToken")
    await ctx.chat_index.enable(
        user_id, body.agent_token.strip(), biz_subject=_biz_subject(user_id)
    )
    return {"success": True}


@router.post("/chat-index/disable")
async def disable_chat_index(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    await ctx.chat_index.disable(user_id, biz_subject=_biz_subject(user_id))
    return {"success": True}


@router.get("/chat-index/status")
async def chat_index_status(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    enabled = await ctx.chat_index.is_index_enabled(user_id)
    return {"success": True, "data": {"enabled": enabled}}
