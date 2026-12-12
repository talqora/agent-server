"""biz 出站 HTTP 客户端(BizClient):拉消息 / bot 发消息 / 开关同步。

仿 BillingClient 的 httpx.AsyncClient 构造;失败策略与计费不同——桥接是业务链路,
非 2xx 抛 BizAPIError(带状态码),由调用方决定重试或降级。
transport 参数仅用于测试注入(httpx.MockTransport),业务代码不传。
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
    """与 talqora biz 内部 agent 端点的 HTTP 客户端(双向通道的出站侧)。"""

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

    async def pull_messages_bot(
        self, conversation_id: str, limit: int, before_seq: int, bot_user_id: int
    ) -> dict[str, Any]:
        """bot 模式拉会话消息(共享令牌 + bot 身份;biz 校验 bot 属于该会话)。

        返回 {"success": true, "data": [消息数组], "hasMore": bool, "beforeSeq": int64};
        消息 JSON 形状见 talqora/biz/internal/repo/message.go。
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

    async def pull_messages_user(
        self, conversation_id: str, limit: int, before_seq: int, agent_token: str
    ) -> dict[str, Any]:
        """用户模式拉会话消息(转发用户 RS256 agent-token,biz 验签 + 成员校验)。

        与 bot 模式的差异:biz 从 agent-token 的 sub 取用户身份,不传 botUserId。
        """
        resp = await self._client.get(
            "/api/internal/agent/messages",
            params={
                "conversationId": conversation_id,
                "limit": limit,
                "beforeSeq": before_seq,
            },
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        return self._unwrap(resp)

    async def pull_conversations_user(self, agent_token: str) -> dict[str, Any]:
        """用户模式拉会话列表(S3 聊天索引批量建索引用;D7 转发 agent-token)。

        返回 {"success": true, "data": [{conversationId, convType, title, lastActivity,
        peerId?, peerName?}]},按活跃倒序。
        """
        resp = await self._client.get(
            "/api/internal/agent/conversations",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        return self._unwrap(resp)

    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]:
        """bot 模式拉群资料(群名 + 成员简卡;biz 校验 bot 属于该群)。

        返回 {"success": true, "data": {"groupId", "name",
        "members": [{"userId", "username", "nickname"}]}}(不含 bot 自己)。
        供应答上下文:称呼成员昵称/知道群名;拉取失败调用方降级不带,不阻塞应答。
        """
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
        """以 bot 身份发消息(biz 校验 bot 属于目标会话,client_msg_id 幂等)。

        返回 {"success": true, "data": {"serverMsgId": int64, "seq": int64, "deduped": bool}}。
        mentions/extra 缺省发送 [] / {},保证与 biz agentSendBody 的 RawMessage 契约一致。
        """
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

    async def sync_settings(
        self,
        user_id: int,
        proactive_enabled: bool | None = None,
        chat_index_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """同步用户开关(主动感知 / 聊天索引);biz upsert 到薄表并失效开关缓存。

        None 表示本次不改该开关(键直接缺省,对齐 biz 的 *bool 指针语义)。
        """
        body: dict[str, Any] = {"userId": user_id}
        if proactive_enabled is not None:
            body["proactiveEnabled"] = proactive_enabled
        if chat_index_enabled is not None:
            body["chatIndexEnabled"] = chat_index_enabled
        resp = await self._client.post("/api/internal/agent/settings", json=body)
        return self._unwrap(resp)

    async def close(self) -> None:
        await self._client.aclose()
