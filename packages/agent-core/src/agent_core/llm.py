"""LLM 客户端(OpenAI 兼容协议):chat / 流式 / 工具调用 / embedding。

与 Node 版对齐(apps/node-server/src/shared/llm/llm.service.ts):
- 只走 OpenAI 兼容协议(千问 DashScope / Ollama / DeepSeek 等),业务代码不感知厂商;
- chat 默认非流式;需要流式时用 chat_stream(AsyncIterator 逐 token);
- embed 批处理(减少 HTTP 往返);embed 可配独立端点/密钥——部分厂商(如 DeepSeek)
  不提供 embedding API,embed 可单独走本地 Ollama,缺省复用 chat 端点(向后兼容)。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from typing import Any, cast

from openai import AsyncOpenAI
from openai.types.chat import (
    ChatCompletionMessage,
    ChatCompletionMessageParam,
    ChatCompletionToolParam,
)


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

    async def chat(
        self, messages: Iterable[ChatCompletionMessageParam], *, temperature: float | None = None
    ) -> str:
        """非流式 chat,返回 assistant 文本。temperature 不传则由模型侧默认(0-2)。"""
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        resp = await self._client.chat.completions.create(
            model=self.chat_model, messages=list(messages), stream=False, **kwargs
        )
        return resp.choices[0].message.content or ""

    async def chat_stream(
        self, messages: Iterable[ChatCompletionMessageParam]
    ) -> AsyncIterator[str]:
        """流式 chat:逐 token 产出 delta.content(供 SSE 边生成边推)。

        finally 里显式关闭上游流:客户端断开(SSE 取消)时及时释放对 LLM 的连接,
        不让生成在服务端空转。
        """
        stream = await self._client.chat.completions.create(
            model=self.chat_model, messages=list(messages), stream=True
        )
        try:
            async for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        finally:
            await stream.close()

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
        resp = await self._client.chat.completions.create(
            model=self.chat_model, messages=list(messages), tools=tools, stream=False, **kwargs
        )
        return cast(ChatCompletionMessage, resp.choices[0].message)

    async def embed(self, input: str | list[str]) -> list[list[float]]:
        """批量 embedding;单字符串自动包成列表(走 embed 独立端点)。

        超过厂商批量上限(embed_batch_limit,如 DashScope 10 条)时自动子分批
        顺序调用,并按响应 index 保序合并,调用方无需感知厂商差异。
        """
        batch = [input] if isinstance(input, str) else input
        vectors: list[list[float]] = []
        for start in range(0, len(batch), self._embed_batch_limit):
            sub = batch[start : start + self._embed_batch_limit]
            resp = await self._embed_client.embeddings.create(model=self.embed_model, input=sub)
            vectors.extend([list(d.embedding) for d in sorted(resp.data, key=lambda d: d.index)])
        return vectors

    async def close(self) -> None:
        await self._client.close()
        await self._embed_client.close()


__all__: list[str] = [
    "ChatCompletionMessage",
    "ChatCompletionMessageParam",
    "ChatCompletionToolParam",
    "LlmClient",
]
