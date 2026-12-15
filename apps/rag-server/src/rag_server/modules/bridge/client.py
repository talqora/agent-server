"""biz 出站 HTTP 客户端(BizClient):Agent 身份开通/改名/注销 + 群消息拉取/bot 发消息。

仿 BillingClient 的 httpx.AsyncClient 构造;失败策略:非 2xx 抛 BizAPIError(带状态码),
由调用方决定重试或降级。transport 参数仅用于测试注入(httpx.MockTransport)。
全部请求带 X-Agent-Token 共享令牌。
"""

from __future__ import annotations

from typing import Any

import httpx


class BizAPIError(RuntimeError):
    """biz 内部端点返回非 2xx(带状态码,供调用方分级处理)。"""

    def __init__(self, status_code: int, message: str = "") -> None:
        self.status_code = status_code
        super().__init__(message or f"biz 返回 {status_code}")


class BizClient:
    """与 talqora biz 内部 agent 端点的 HTTP 客户端。"""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_s: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            headers={"X-Agent-Token": token},
            transport=transport,
        )

    def _unwrap(self, resp: httpx.Response) -> dict[str, Any]:
        """2xx → 响应 JSON;非 2xx → BizAPIError(带状态码)。"""
        if resp.status_code < 200 or resp.status_code >= 300:
            raise BizAPIError(resp.status_code, f"biz 返回 {resp.status_code}: {resp.text[:200]}")
        return dict(resp.json())

    # ── Agent 身份管理 ──

    async def provision_agent(
        self,
        agent_id: int,
        owner_user_id: int,
        name: str,
        avatar: str | None = None,
    ) -> dict[str, Any]:
        """开通 Agent 的 biz bot 身份(按 agentId 幂等)。

        返回 {"success": true, "data": {"botUserId": ..., "username": ...}}。
        """
        body: dict[str, Any] = {
            "agentId": agent_id,
            "ownerUserId": owner_user_id,
            "name": name,
        }
        if avatar is not None:
            body["avatar"] = avatar
        resp = await self._client.post("/api/internal/agent/agents/provision", json=body)
        return self._unwrap(resp)

    async def update_agent_profile(
        self,
        agent_id: int,
        name: str | None = None,
        avatar: str | None = None,
    ) -> dict[str, Any]:
        """同步 Agent bot 的昵称/头像(缺省字段不传)。"""
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if avatar is not None:
            body["avatar"] = avatar
        resp = await self._client.post(f"/api/internal/agent/agents/{agent_id}/profile", json=body)
        return self._unwrap(resp)

    async def revoke_agent(self, agent_id: int, owner_user_id: int) -> dict[str, Any]:
        """注销 Agent 的 biz bot 身份(移出所有群并置 deleted)。"""
        resp = await self._client.post(
            f"/api/internal/agent/agents/{agent_id}/revoke",
            json={"ownerUserId": owner_user_id},
        )
        return self._unwrap(resp)

    # ── 群消息与群资料 ──

    async def pull_messages_bot(
        self, conversation_id: str, limit: int, before_seq: int, bot_user_id: int
    ) -> dict[str, Any]:
        """bot 模式拉会话消息(共享令牌 + bot 身份;biz 校验 bot 是群成员)。

        返回 {"success": true, "data": [消息数组], "hasMore": bool, "beforeSeq": int64}。
        """
        resp = await self._client.get(
            "/api/internal/agent/messages",
            params={
                "conversationId": conversation_id,
                "limit": limit,
                "beforeSeq": before_seq,
                "botUserId": bot_user_id,
            },
        )
        return self._unwrap(resp)

    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]:
        """bot 模式拉群资料(群名 + 成员简卡;biz 校验 bot 属于该群)。"""
        resp = await self._client.get(
            "/api/internal/agent/group-info",
            params={"groupId": group_id, "botUserId": bot_user_id},
        )
        return self._unwrap(resp)

    async def send_message_bot(
        self,
        bot_user_id: int,
        conversation_id: str,
        client_msg_id: str,
        content: str,
        msg_type: str = "text",
        mentions: list[Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """以 bot 身份发消息(biz 校验 bot 属于目标会话,client_msg_id 幂等)。"""
        resp = await self._client.post(
            "/api/internal/agent/send-message",
            json={
                "botUserId": bot_user_id,
                "conversationId": conversation_id,
                "clientMsgId": client_msg_id,
                "content": content,
                "type": msg_type,
                "mentions": mentions or [],
                "extra": extra or {},
            },
        )
        return self._unwrap(resp)

    async def close(self) -> None:
        await self._client.aclose()
