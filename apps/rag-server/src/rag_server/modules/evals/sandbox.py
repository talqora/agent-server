"""沙盒知识检索:把数据集 corpus 或 fixture 知识切分/embedding 后在进程内按余弦相似度召回.

用途:内置基准/外部检索集不依赖真实用户 Agent 的知识与 Milvus 状态,开箱即用且可复现;
切分/embedding 复用生产同一套 splitter 与 LlmClient.embed,top_k 与生产一致.
- 若提供 corpus(带稳定 id),优先索引 corpus,qrels/gold doc IDs 可直接映射;
- 否则兼容旧 fixture.knowledge(无稳定 doc_id,仅适合旧 v1 回归集);
- 切片 context_id 稳定规则: corpus doc 为 `{doc_id}#{chunk_idx}`; fixture 为 `fixture-{i}#{chunk_idx}`.
真实 Agent 模式仍走 KnowledgeRetriever(Postgres + Milvus, 按 Agent 授权知识库过滤).
"""

from __future__ import annotations

import asyncio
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
    doc_id: str
    context_id: str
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
    """数据集内置语料/fixture 的进程内检索器(实现与 KnowledgeRetriever.retrieve 相同的返回结构)."""

    def __init__(
        self,
        *,
        llm: LlmClient,
        settings: Settings,
        fixture: dict[str, Any],
        corpus: list[dict[str, Any]] | None = None,
    ) -> None:
        self._llm = llm
        self._settings = settings
        self._fixture = fixture
        self._corpus = [item for item in (corpus or []) if isinstance(item, dict)]
        self._chunks: list[_SandboxChunk] = []
        self._uses_corpus = bool(self._corpus)

    @property
    def instructions(self) -> str:
        return str(self._fixture.get("instructions") or "")

    @property
    def chunk_count(self) -> int:
        return len(self._chunks)

    async def build_index(self) -> int:
        opts = SplitOptions(
            chunk_size=self._settings.chunk_size,
            chunk_overlap=self._settings.chunk_overlap,
        )
        raw_chunks: list[tuple[str, str, str, str]] = []
        if self._uses_corpus:
            for item in self._corpus:
                doc_id = str(item.get("id") or "").strip()
                title = str(item.get("title") or "")
                content = str(item.get("text") or "").strip()
                if not doc_id or not content:
                    continue
                for piece_idx, piece in enumerate(split_text(content, opts)):
                    raw_chunks.append((doc_id, f"{doc_id}#{piece_idx}", title, piece))
        else:
            knowledge = self._fixture.get("knowledge") or []
            for doc_idx, item in enumerate(knowledge):
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "")
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                for piece_idx, piece in enumerate(split_text(content, opts)):
                    raw_chunks.append(("", f"fixture-{doc_idx}#{piece_idx}", title, piece))
        self._chunks = []
        if not raw_chunks:
            return 0
        # 大语料(如 SciFact 12k chunks)串行 embedding 过慢: 按 10 条/请求并发调用,
        # 并发度默认 8, 仍由 LlmClient 按厂商限制子分批保证兼容.
        batch_size = 10
        batches = [
            [piece for _, _, _, piece in raw_chunks[start : start + batch_size]]
            for start in range(0, len(raw_chunks), batch_size)
        ]
        concurrency = max(1, int(getattr(self._settings, "eval_embed_concurrency", 8) or 8))
        semaphore = asyncio.Semaphore(concurrency)

        async def _embed_batch(batch: list[str]) -> list[list[float]]:
            async with semaphore:
                return await self._llm.embed(batch)

        batch_vectors = await asyncio.gather(*(_embed_batch(batch) for batch in batches))
        vectors = [vector for batch in batch_vectors for vector in batch]
        for idx, ((doc_id, context_id, title, piece), vector) in enumerate(
            zip(raw_chunks, vectors, strict=False)
        ):
            self._chunks.append(
                _SandboxChunk(
                    chunk_id=idx + 1,
                    chunk_index=idx,
                    doc_id=doc_id,
                    context_id=context_id,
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
        scored = [(_cosine(vector, chunk.vector), chunk) for chunk in self._chunks]
        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[RetrievedChunk] = []
        for score, chunk in scored[:top_k]:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.chunk_id,
                    chunk_index=chunk.chunk_index,
                    content=chunk.content,
                    score=round(float(score), 4),
                    source_type="corpus" if self._uses_corpus else "text",
                    source_id=0,
                    title=chunk.title,
                    kb_id=0,
                    kb_name="沙盒语料" if self._uses_corpus else "沙盒基准",
                    doc_id=chunk.doc_id,
                    context_id=chunk.context_id,
                )
            )
        return results
