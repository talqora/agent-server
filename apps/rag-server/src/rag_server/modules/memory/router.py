"""记忆管理端点(用户态 JWT):面板「记忆管理」页的查看/编辑/删除/清空 + 画像。

记忆写入带来源、可见可改可删——用户能知道 agent 为什么知道这件事(方案 §4.4)。
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from rag_server.deps import CtxDep, CurrentUserId
from rag_server.errors import NotFoundError

router = APIRouter(tags=["memory"])


def _memory_json(m: object) -> dict[str, object]:
    return {
        "id": m.id,
        "kind": m.kind,
        "content": m.content,
        "confidence": m.confidence,
        "sourceRef": m.source_ref,
        "createdAt": m.created_at.isoformat(),
    }


@router.get("/memories")
async def list_memories(
    user_id: CurrentUserId, ctx: CtxDep, kind: str | None = None, q: str | None = None
) -> dict[str, object]:
    rows = await ctx.memories.list_memories(user_id, kind=kind, keyword=q)
    return {"success": True, "data": [_memory_json(m) for m in rows]}


class UpdateMemoryReq(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str = Field(min_length=1, max_length=4000)


@router.put("/memories/{memory_id}")
async def update_memory(
    memory_id: int, user_id: CurrentUserId, ctx: CtxDep, body: UpdateMemoryReq
) -> dict[str, object]:
    ok = await ctx.memories.update_memory(user_id, memory_id, body.content.strip())
    if not ok:
        raise NotFoundError("记忆不存在或无权操作")
    return {"success": True}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: int, user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    ok = await ctx.memories.delete_memory(user_id, memory_id)
    if not ok:
        raise NotFoundError("记忆不存在或无权操作")
    return {"success": True}


@router.post("/memories/clear")
async def clear_memories(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    count = await ctx.memories.clear_memories(user_id)
    return {"success": True, "data": {"cleared": count}}


@router.get("/profile")
async def get_profile(user_id: CurrentUserId, ctx: CtxDep) -> dict[str, object]:
    profile = await ctx.memories.get_profile(user_id)
    return {"success": True, "data": {"facts": profile.facts, "preferences": profile.preferences}}


class FeedbackReq(BaseModel):
    """面板反馈(S5 自进化):rating=down 或 edited 非空都会沉淀纠正案例。"""

    model_config = ConfigDict(extra="ignore")

    task: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=4000)
    rating: str | None = None  # up / down
    edited: str | None = None


@router.post("/memories/feedback")
async def record_feedback(
    user_id: CurrentUserId, ctx: CtxDep, body: FeedbackReq
) -> dict[str, object]:
    count = await ctx.memories.record_feedback(
        user_id, task=body.task, answer=body.answer, rating=body.rating, edited=body.edited
    )
    return {"success": True, "data": {"learned": count}}


class UpdateProfileReq(BaseModel):
    model_config = ConfigDict(extra="ignore")

    facts: list[str] | None = None
    preferences: list[str] | None = None


@router.put("/profile")
async def update_profile(
    user_id: CurrentUserId, ctx: CtxDep, body: UpdateProfileReq
) -> dict[str, object]:
    profile = await ctx.memories.update_profile(user_id, body.facts, body.preferences)
    return {"success": True, "data": {"facts": profile.facts, "preferences": profile.preferences}}
