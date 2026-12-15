"""沙盒知识检索:把内置数据集 fixture 知识切分/embedding 后在进程内按余弦相似度召回.

用途:内置基准不依赖真实用户 Agent 的知识与 Milvus 状态,开箱即用且可复现;
切分/embedding 复用生产同一套 splitter 与 LlmClient.embed,top_k 与生产一致.
真实 Agent 模式仍走 KnowledgeRetriever(Postgres + Milvus, 按 Agent 授权知识库过滤).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from agent_core.llm import LlmClient

from rag_server.modules.knowledge.retriever import RetrievedChunk
from rag_server.modules.knowledge.splitter import SplitOptions, split_text
from rag_server.settings import Settings


@dataclass
class _SandboxChunk:
    chunk_id: int
    chunk_index: int
    title: str
    content: str
    vector: list[float]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class SandboxRetriever:
    """数据集内置知识的进程内检索器(实现与 KnowledgeRetriever.retrieve 相同的返回结构)."""

    def __init__(self, *, llm: LlmClient, settings: Settings, fixture: dict[str, Any]) -> None:
        self._llm = llm
        self._settings = settings
        self._fixture = fixture
        self._chunks: list[_SandboxChunk] = []

    @property
    def instructions(self) -> str:
        return str(self._fixture.get("instructions") or "")

    async def build_index(self) -> int:
        knowledge = self._fixture.get("knowledge") or []
        opts = SplitOptions(
            chunk_size=self._settings.chunk_size,
            chunk_overlap=self._settings.chunk_overlap,
        )
        raw_chunks: list[tuple[str, str]] = []
        for item in knowledge:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "")
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            for piece in split_text(content, opts):
                raw_chunks.append((title, piece))
        self._chunks = []
        if not raw_chunks:
            return 0
        vectors = await self._llm.embed([piece for _, piece in raw_chunks])
        for idx, ((title, piece), vector) in enumerate(zip(raw_chunks, vectors, strict=False)):
            self._chunks.append(
                _SandboxChunk(
                    chunk_id=idx + 1,
                    chunk_index=idx,
                    title=title,
                    content=piece,
                    vector=vector,
                )
            )
        return len(self._chunks)

    async def retrieve(self, query: str, top_k: int) -> list[RetrievedChunk]:
        text = query.strip()
        if not text or top_k <= 0 or not self._chunks:
            return []
        vector = (await self._llm.embed([text]))[0]
        scored = [
            (_cosine(vector, chunk.vector), chunk)
            for chunk in self._chunks
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[RetrievedChunk] = []
        for score, chunk in scored[:top_k]:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.chunk_id,
                    chunk_index=chunk.chunk_index,
                    content=chunk.content,
                    score=round(float(score), 4),
                    source_type="text",
                    source_id=0,
                    title=chunk.title,
                    kb_id=0,
                    kb_name="沙盒基准",
                )
            )
        return results
