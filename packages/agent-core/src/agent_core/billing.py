"""Token 计费钩子:AI 调用前查额度、调用后上报用量(计入 our-chat biz 的每日聚合表)。

架构约定(与 talqora biz 对齐):
- biz 是计费权威:存 token_usage_daily(user_id, usage_date 聚合)与 users.daily_cost_limit;
- agent-server 每次 LLM 调用前后经 HTTP 调 biz 的 /api/internal/billing/check|report,
  共享令牌 X-Billing-Token(BILLING_INTERNAL_TOKEN);
- 计费身份 = biz 用户 id(JWT 的 sub)。HTTP 路径由 deps 把 claims.sub 放进 contextvar;
  worker 路径只有本地 user id,由 subject_resolver(查本地 users 表的 issuer/subject)换算。

失败策略:check/report 网络失败 → 记 warning 放行(可用性优先;额度准确性以 biz 侧为准)。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("agent_core.billing")

# 当前请求/任务的计费身份(biz 用户 id,字符串)。HTTP:claims.sub;worker:由 resolver 换算。
billing_subject: ContextVar[str | None] = ContextVar("billing_subject", default=None)
# worker 进程只有本地 user id,先放这里再由 resolver 换算成 biz subject。
billing_local_user_id: ContextVar[int | None] = ContextVar("billing_local_user_id", default=None)


class QuotaExceededError(RuntimeError):
    """用户当日 AI 费用已达每日限额,调用被拒绝。"""

    def __init__(self) -> None:
        super().__init__("今日 AI 用量已达每日限额,请明天再试或联系管理员调整额度")


SubjectResolver = Callable[[int], Awaitable[str | None]]


class BillingClient:
    """与 biz 计费内部端点的 HTTP 客户端。"""

    def __init__(self, base_url: str, token: str, timeout_s: float = 5.0) -> None:
        if not token:
            # 空令牌会让 biz 的 /api/internal/billing/* 全部 401,check/report 走 fail-open,
            # 表现为「AI 正常用、计费面板恒为 0」——必须启动时就显式告警。
            logger.warning(
                "BILLING_INTERNAL_TOKEN 为空:计费上报会被 biz 拒绝(401),用量不会入库;"
                "请核对部署 .env 与 biz 的 BILLING_INTERNAL_TOKEN"
            )
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            headers={"X-Billing-Token": token},
        )

    async def check(self, subject: str) -> dict[str, Any]:
        """查额度:返回 {allowed, usedCost, dailyCostLimit}。"""
        resp = await self._client.post("/api/internal/billing/check", json={"userId": int(subject)})
        resp.raise_for_status()
        return dict(resp.json())

    async def report(self, subject: str, prompt_tokens: int, completion_tokens: int) -> dict[str, Any]:
        """上报一次调用的 tokens(biz 折价累加)。返回累加后的额度状态。"""
        resp = await self._client.post(
            "/api/internal/billing/report",
            json={
                "userId": int(subject),
                "promptTokens": int(prompt_tokens),
                "completionTokens": int(completion_tokens),
            },
        )
        resp.raise_for_status()
        return dict(resp.json())

    async def close(self) -> None:
        await self._client.aclose()


class UsageReporter:
    """LlmClient 的计费钩子:ensure_quota(调用前)/ report_usage(调用后)。

    subject 解析顺序:contextvar billing_subject(HTTP 直取 JWT sub)→
    billing_local_user_id + subject_resolver(worker 反查)→ 无 → 不参与计费(本地账号)。
    """

    def __init__(self, client: BillingClient, subject_resolver: SubjectResolver | None = None) -> None:
        self._client = client
        self._resolver = subject_resolver
        self._cache: dict[int, str] = {}

    async def current_subject(self) -> str | None:
        subject = billing_subject.get()
        if subject:
            return subject
        local_id = billing_local_user_id.get()
        if local_id is None or self._resolver is None:
            return None
        cached = self._cache.get(local_id)
        if cached is not None:
            return cached
        try:
            resolved = await self._resolver(local_id)
        except Exception:
            logger.exception("本地用户 → biz subject 反查失败 user_id=%s", local_id)
            return None
        if resolved:
            self._cache[local_id] = resolved
        return resolved

    async def ensure_quota(self) -> None:
        """调用前查额度:超限抛 QuotaExceededError;biz 不可达则放行(记 warning)。"""
        subject = await self.current_subject()
        if subject is None:
            return  # 本地注册账号(无 biz 映射)不参与计费
        try:
            result = await self._client.check(subject)
        except Exception:
            logger.warning("额度检查失败(放行):subject=%s", subject, exc_info=True)
            return
        if not result.get("allowed", True):
            raise QuotaExceededError()

    async def report_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        """调用后上报 tokens;失败只记 warning(不打断业务)。"""
        if prompt_tokens <= 0 and completion_tokens <= 0:
            return
        subject = await self.current_subject()
        if subject is None:
            return
        try:
            await self._client.report(subject, prompt_tokens, completion_tokens)
        except Exception:
            logger.warning(
                "用量上报失败 subject=%s prompt=%s completion=%s",
                subject,
                prompt_tokens,
                completion_tokens,
                exc_info=True,
            )


def install_quota_handler(app: FastAPI) -> None:
    """把 QuotaExceededError 映射成 402(HTTP 面统一语义;SSE 流内错误由业务层自行处理)。"""

    @app.exception_handler(QuotaExceededError)
    async def _handle_quota(request: Request, exc: QuotaExceededError) -> JSONResponse:
        return JSONResponse(
            status_code=402,
            content={"success": False, "message": str(exc), "code": "DAILY_QUOTA_EXCEEDED"},
        )


__all__ = [
    "BillingClient",
    "QuotaExceededError",
    "UsageReporter",
    "billing_local_user_id",
    "billing_subject",
    "install_quota_handler",
]
