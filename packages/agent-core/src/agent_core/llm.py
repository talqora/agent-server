"""LLM 客户端(OpenAI 兼容协议):chat / 流式 / 工具调用 / embedding。

与 Node 版对齐(apps/node-server/src/shared/llm/llm.service.ts):
- 只走 OpenAI 兼容协议(千问 DashScope / Ollama / DeepSeek 等),业务代码不感知厂商;
- chat 默认非流式;需要流式时用 chat_stream(AsyncIterator 逐 token);
- embed 批处理(减少 HTTP 往返);embed 可配独立端点/密钥——部分厂商(如 DeepSeek)
  不提供 embedding API,embed 可单独走本地 Ollama,缺省复用 chat 端点(向后兼容)。

计费钩子(usage_reporter):
- 每次 LLM 调用前 ensure_quota(超限抛 QuotaExceededError),调用后 report_usage(按 resp.usage);
- 上报失败不打断业务(见 agent_core/billing.py 的失败策略)。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from openai import AsyncOpenAI
from openai.types.chat import (
    ChatCompletionMessage,
    ChatCompletionMessageParam,
    ChatCompletionToolParam,
)

if TYPE_CHECKING:
    from agent_core.billing import UsageReporter


@dataclass(frozen=True)
class ChatResult:
    """一次非流式 chat 的结果 + 用量/耗时(评测与调用方观测用)。"""

    content: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


class LlmClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        chat_model: str,
        embed_model: str,
        timeout_s: float = 120.0,
        embed_base_url: str | None = None,
        embed_api_key: str | None = None,
        embed_batch_limit: int = 10,
        usage_reporter: UsageReporter | None = None,
    ) -> None:
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_s)
        # embedding 独立端点(缺省复用 chat 端点,行为与旧版一致)
        self._embed_client = AsyncOpenAI(
            base_url=embed_base_url or base_url,
            api_key=embed_api_key or api_key,
            timeout=timeout_s,
        )
        self.chat_model = chat_model
        self.embed_model = embed_model
        # 厂商批量 embedding 上限(DashScope 限制单次 input ≤ 10 条,超限 400):
        # client 内部按此上限自动子分批,调用方给多大 batch 都安全。
        self._embed_batch_limit = max(1, embed_batch_limit)
        # 计费钩子(可选):调用前查额度、调用后上报 tokens
        self._usage = usage_reporter

    async def _ensure_quota(self) -> None:
        if self._usage is not None:
            await self._usage.ensure_quota()

    async def _report_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        if self._usage is not None:
            await self._usage.report_usage(prompt_tokens, completion_tokens)

    @staticmethod
    def _usage_of(resp: Any) -> tuple[int, int]:
        """从 OpenAI 兼容响应里取 (prompt_tokens, completion_tokens);缺 usage 返回 0。"""
        usage = getattr(resp, "usage", None)
        if usage is None:
            return 0, 0
        return int(getattr(usage, "prompt_tokens", 0) or 0), int(
            getattr(usage, "completion_tokens", 0) or 0
        )

    async def chat_with_usage(
        self,
        messages: Iterable[ChatCompletionMessageParam],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ChatResult:
        """非流式 chat,额外返回 prompt/completion tokens 与端到端耗时。"""
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = int(max_tokens)
        if extra_body:
            kwargs["extra_body"] = extra_body
        await self._ensure_quota()
        start = time.perf_counter()
        resp = await self._client.chat.completions.create(
            model=model or self.chat_model, messages=list(messages), stream=False, **kwargs
        )
        latency_ms = max(0, int((time.perf_counter() - start) * 1000))
        prompt, completion = self._usage_of(resp)
        await self._report_usage(prompt, completion)
        return ChatResult(
            content=resp.choices[0].message.content or "",
            prompt_tokens=prompt,
            completion_tokens=completion,
            latency_ms=latency_ms,
        )

    async def chat(
        self,
        messages: Iterable[ChatCompletionMessageParam],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> str:
        """非流式 chat,返回 assistant 文本。temperature 不传则由模型侧默认(0-2)。"""
        result = await self.chat_with_usage(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
            extra_body=extra_body,
        )
        return result.content

    async def chat_stream(
        self, messages: Iterable[ChatCompletionMessageParam]
    ) -> AsyncIterator[str]:
        """流式 chat:逐 token 产出 delta.content(供 SSE 边生成边推)。

        finally 里显式关闭上游流:客户端断开(SSE 取消)时及时释放对 LLM 的连接,
        不让生成在服务端空转。用量在最后一个 chunk(带 usage)落定时上报。
        """
        await self._ensure_quota()
        stream = await self._client.chat.completions.create(
            model=self.chat_model,
            messages=list(messages),
            stream=True,
            stream_options={"include_usage": True},
        )
        prompt_tokens, completion_tokens = 0, 0
        try:
            async for chunk in stream:
                if getattr(chunk, "usage", None) is not None:
                    prompt_tokens, completion_tokens = self._usage_of(chunk)
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        finally:
            await stream.close()
            await self._report_usage(prompt_tokens, completion_tokens)

    async def chat_with_tools(
        self,
        messages: Iterable[ChatCompletionMessageParam],
        tools: list[ChatCompletionToolParam],
        *,
        temperature: float | None = None,
    ) -> ChatCompletionMessage:
        """带工具的非流式 chat:返回原始 assistant 消息(可能带 tool_calls 或 content)。"""
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        await self._ensure_quota()
        resp = await self._client.chat.completions.create(
            model=self.chat_model, messages=list(messages), tools=tools, stream=False, **kwargs
        )
        prompt, completion = self._usage_of(resp)
        await self._report_usage(prompt, completion)
        return cast(ChatCompletionMessage, resp.choices[0].message)

    async def embed_with_usage(self, input: str | list[str]) -> tuple[list[list[float]], int]:
        """批量 embedding 并返回 (vectors, prompt_tokens 合计);供评测/成本口径使用."""
        batch = [input] if isinstance(input, str) else input
        vectors: list[list[float]] = []
        total_prompt = 0
        await self._ensure_quota()
        for start in range(0, len(batch), self._embed_batch_limit):
            sub = batch[start : start + self._embed_batch_limit]
            resp = await self._embed_client.embeddings.create(model=self.embed_model, input=sub)
            # embedding 只有输入侧消耗:prompt_tokens = total_tokens,completion = 0
            prompt, _ = self._usage_of(resp)
            if prompt == 0 and getattr(resp, "usage", None) is not None:
                prompt = int(getattr(resp.usage, "total_tokens", 0) or 0)
            total_prompt += prompt
            await self._report_usage(prompt, 0)
            vectors.extend([list(d.embedding) for d in sorted(resp.data, key=lambda d: d.index)])
        return vectors, total_prompt

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        """批量 embedding;单字符串自动包成列表(走 embed 独立端点)。

        超过厂商批量上限(embed_batch_limit,如 DashScope 10 条)时自动子分批
        顺序调用,并按响应 index 保序合并,调用方无需感知厂商差异。
        """
        vectors, _ = await self.embed_with_usage(input)
        return vectors

    async def close(self) -> None:
        await self._client.close()
        await self._embed_client.close()


__all__: list[str] = [
    "ChatCompletionMessage",
    "ChatCompletionMessageParam",
    "ChatCompletionToolParam",
    "ChatResult",
    "LlmClient",
]
