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

    # 【RAG-16】调用 biz 内部开通端点,为 Agent 创建 bot 身份(按 agentId 幂等)。
    #
    # 【执行流程】把 agentId/ownerUserId/name 和可选 avatar 拼成 JSON body,POST /api/internal/agent/agents/provision;
    # 请求头 X-Agent-Token 在客户端构造时已统一带上;响应交给 _unwrap:非 2xx 抛 BizAPIError(带状态码),
    # 2xx 返回解析后的 JSON(含 data.botUserId 与 username),由调用方决定重试或降级。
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

    # 【RAG-20】同步 Agent bot 的昵称/头像到 biz,缺省字段不传。
    #
    # 【执行流程】只把非 None 的 name/avatar 放进 body(约定 avatar="" 表示清空头像),POST
    # /api/internal/agent/agents/{agent_id}/profile,再经 _unwrap 把非 2xx 转成 BizAPIError。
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

    # 【RAG-23】调用 biz 注销 Agent 的 bot 身份,并把它移出其所在的所有群。
    #
    # 【执行流程】POST /api/internal/agent/agents/{agent_id}/revoke,body 带 ownerUserId 供 biz 校验归属;
    # 响应经 _unwrap 转成字典或抛 BizAPIError。
    async def revoke_agent(self, agent_id: int, owner_user_id: int) -> dict[str, Any]:
        """注销 Agent 的 biz bot 身份(移出所有群并置 deleted)。"""
        resp = await self._client.post(
            f"/api/internal/agent/agents/{agent_id}/revoke",
            json={"ownerUserId": owner_user_id},
        )
        return self._unwrap(resp)

    # ── 群消息与群资料 ──

    # 【RAG-41】以 bot 身份拉取群会话消息,供应答拼上下文与摘要/流水线增量追平。
    #
    # 【执行流程】GET /api/internal/agent/messages,query 固定带 conversationId/limit/beforeSeq/botUserId,
    # after_seq 非 None 时再带 afterSeq(正向增量分页);biz 侧校验该 bot 是会话成员;
    # 响应含 data(消息数组)、hasMore,以及 beforeSeq(最近页)或 nextAfterSeq(正向页)。
    async def pull_messages_bot(
        self,
        conversation_id: str,
        limit: int,
        before_seq: int,
        bot_user_id: int,
        *,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        """bot 模式拉会话消息(共享令牌 + bot 身份;biz 校验 bot 是群成员)。

        不传 after_seq: 兼容旧语义,按 beforeSeq 拉最近一页(升序返回);
        传 after_seq: 正向增量拉取 seq > after_seq 的一页(升序),响应带 nextAfterSeq,
        用于摘要从水位+1 连续追平(不再只拉最近 600 条)。
        返回 {"success": true, "data": [消息数组], "hasMore": bool, "beforeSeq"/"nextAfterSeq": int64}。
        """
        params: dict[str, Any] = {
            "conversationId": conversation_id,
            "limit": limit,
            "beforeSeq": before_seq,
            "botUserId": bot_user_id,
        }
        if after_seq is not None:
            params["afterSeq"] = int(after_seq)
        resp = await self._client.get(
            "/api/internal/agent/messages",
            params=params,
        )
        return self._unwrap(resp)

    # 【RAG-107】调用 biz 内部端点列出 bot 加入的全部群 id。
    #
    # 【执行流程】用 GET 请求 /api/internal/agent/groups,query 带 botUserId(共享令牌在构造 BizClient 时已统一注入);
    # 非 2xx 由 _unwrap 抛 BizAPIError,2xx 返回 {"success": true, "data": [{"groupId": int}]}。
    #
    # 【潜在问题/优化方向】端点一次返回全部群没有分页,群数量极大时响应体会变大;当前用于定时补扫,规模小可接受。
    async def list_bot_groups(self, bot_user_id: int) -> dict[str, Any]:
        """bot 模式列出该 bot 加入的全部群(摘要定时补扫用;biz 校验 bot 存活)。

        返回 {"success": true, "data": [{"groupId": int}, ...]}。
        """
        resp = await self._client.get(
            "/api/internal/agent/groups",
            params={"botUserId": bot_user_id},
        )
        return self._unwrap(resp)

    # 【RAG-43】以 bot 身份拉取群资料(群名与成员昵称/类型),供 prompt 匿名化展示。
    #
    # 【执行流程】GET /api/internal/agent/group-info,query 带 groupId 与 botUserId;biz 校验 bot 属于该群后
    # 返回 data.name 与 data.members(含 userId/nickname/type);非 2xx 由 _unwrap 抛 BizAPIError。
    async def pull_group_info(self, group_id: int, bot_user_id: int) -> dict[str, Any]:
        """bot 模式拉群资料(群名 + 成员简卡;biz 校验 bot 属于该群)。"""
        resp = await self._client.get(
            "/api/internal/agent/group-info",
            params={"groupId": group_id, "botUserId": bot_user_id},
        )
        return self._unwrap(resp)

    # 【RAG-50】以 bot 身份向会话发送一条消息,clientMsgId 保证重复发送幂等。
    #
    # 【执行流程】POST /api/internal/agent/send-message,body 带 botUserId/conversationId/clientMsgId/content/type,
    # mentions 为空时传空数组、extra 为空时传空对象;biz 校验 bot 属于目标会话后落消息并返回结果。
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
