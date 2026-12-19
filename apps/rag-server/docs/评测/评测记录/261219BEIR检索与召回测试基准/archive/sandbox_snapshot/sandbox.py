# ruff: noqa: RUF002
"""沙盒检索目标（SandboxExactTarget 的检索内核）v3。

特性：
- 模式：dense（精确余弦）/ bm25（纯词面 BM25）/ hybrid（dense+BM25 RRF）；
- 可选 include_title：检索文本 = title + "\\n" + content（消融用）；
- 持久化 Embedding 缓存（SQLite）：同一内容 + 模型 + 维度跨 run 复用；
- 返回结构化 trace（route top、candidate_doc_ids、耗时、缓存/成本统计），供指标/归因使用；
- 明确标注为参考基线（非生产链路）：进程内精确排序，不模拟 Milvus ANN/权限过滤/top_k=6。
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_core.llm import LlmClient

from rag_server.modules.evals.cache import (
    CachedEmbeddingClient,
    EmbeddingCache,
    default_cache_dir,
)
from rag_server.modules.knowledge.retriever import RetrievedChunk
from rag_server.modules.knowledge.splitter import SplitOptions, split_text
from rag_server.settings import Settings

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _bm25_tokens(text: str) -> list[str]:
    low = str(text or "").lower()
    tokens = [m for m in _ASCII_TOKEN_RE.findall(low) if len(m) >= 2]
    for run in _CJK_RUN_RE.findall(low):
        if len(run) >= 2:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run)
    return tokens


class _BM25Index:
    """轻量 BM25（带倒排表），用于评测沙盒的 bm25/hybrid 消融。"""

    def __init__(self, texts: list[str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = float(k1)
        self.b = float(b)
        self.n_docs = len(texts)
        self.doc_len: list[int] = []
        self.avgdl = 1.0
        self.df: dict[str, int] = {}
        self.postings: dict[str, list[tuple[int, int]]] = {}
        total_len = 0
        for idx, text in enumerate(texts):
            tokens = _bm25_tokens(text)
            self.doc_len.append(len(tokens))
            total_len += len(tokens)
            counts: dict[str, int] = {}
            for tok in tokens:
                counts[tok] = counts.get(tok, 0) + 1
            for tok, tf in counts.items():
                self.df[tok] = self.df.get(tok, 0) + 1
                self.postings.setdefault(tok, []).append((idx, tf))
        self.avgdl = (total_len / self.n_docs) if self.n_docs else 1.0

    def _idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0)

    def scores(self, query: str) -> list[float]:
        out = [0.0] * self.n_docs
        q_tokens = _bm25_tokens(query)
        if not q_tokens:
            return out
        seen: set[str] = set()
        for term in q_tokens:
            if term in seen:
                continue
            seen.add(term)
            postings = self.postings.get(term)
            if not postings:
                continue
            idf = self._idf(term)
            for doc_idx, tf in postings:
                dl = self.doc_len[doc_idx] or 1
                denom = tf + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl)
                if denom:
                    out[doc_idx] += idf * (tf * (self.k1 + 1.0)) / denom
        return out


@dataclass
class _SandboxChunk:
    chunk_id: int
    chunk_index: int
    doc_id: str
    context_id: str
    title: str
    content: str
    retrieval_text: str
    vector: list[float] | None = None


class SandboxRetriever:
    """数据集 corpus/fixture 的进程内检索器（可缓存向量；dense/bm25/hybrid）。"""

    def __init__(
        self,
        *,
        llm: LlmClient,
        settings: Settings,
        fixture: dict[str, Any],
        corpus: list[dict[str, Any]] | None = None,
        mode: str = "dense",
        include_title: bool = False,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        rrf_k: int = 60,
        candidate_k: int | None = None,
        cache_path: str | None = None,
        embed_concurrency: int | None = None,
    ) -> None:
        self._llm = llm
        self._settings = settings
        self._fixture = fixture
        self._corpus = [item for item in (corpus or []) if isinstance(item, dict)]
        self._mode = str(mode or "dense")
        if self._mode not in ("dense", "bm25", "hybrid"):
            raise ValueError(f"不支持的沙盒检索模式: {self._mode}")
        self._include_title = bool(include_title)
        self._chunk_size = int(chunk_size or settings.chunk_size)
        self._chunk_overlap = int(chunk_overlap or settings.chunk_overlap)
        self._rrf_k = max(1, int(rrf_k))
        self._candidate_k = int(candidate_k) if candidate_k else None
        self._embed_concurrency = max(
            1, int(embed_concurrency or getattr(settings, "eval_embed_concurrency", 8) or 8)
        )
        self._uses_corpus = bool(self._corpus)
        self._chunks: list[_SandboxChunk] = []
        self._bm25: _BM25Index | None = None
        self._build_stats: dict[str, Any] = {}
        embed_model = str(getattr(llm, "embed_model", "") or "unknown")
        embed_dim = int(getattr(settings, "milvus_vector_size", 1024) or 1024)
        self._embed_model = embed_model
        self._embed_dim = embed_dim
        path = Path(cache_path) if cache_path else (default_cache_dir(settings) / "embeddings.sqlite3")
        self._cache = EmbeddingCache(path, embed_model=embed_model, dim=embed_dim)

    @property
    def instructions(self) -> str:
        return str(self._fixture.get("instructions") or "")

    @property
    def chunk_count(self) -> int:
        return len(self._chunks)

    @property
    def build_stats(self) -> dict[str, Any]:
        return dict(self._build_stats)

    def _build_chunks(self) -> list[_SandboxChunk]:
        opts = SplitOptions(chunk_size=self._chunk_size, chunk_overlap=self._chunk_overlap)
        raw: list[_SandboxChunk] = []
        if self._uses_corpus:
            for item in self._corpus:
                doc_id = str(item.get("id") or "").strip()
                title = str(item.get("title") or "")
                content = str(item.get("text") or "").strip()
                if not doc_id or not content:
                    continue
                for piece_idx, piece in enumerate(split_text(content, opts)):
                    retrieval_text = f"{title}\n{piece}" if self._include_title and title else piece
                    raw.append(
                        _SandboxChunk(
                            chunk_id=len(raw) + 1,
                            chunk_index=piece_idx,
                            doc_id=doc_id,
                            context_id=f"{doc_id}#{piece_idx}",
                            title=title,
                            content=piece,
                            retrieval_text=retrieval_text,
                        )
                    )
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
                    retrieval_text = f"{title}\n{piece}" if self._include_title and title else piece
                    raw.append(
                        _SandboxChunk(
                            chunk_id=len(raw) + 1,
                            chunk_index=piece_idx,
                            doc_id="",
                            context_id=f"fixture-{doc_idx}#{piece_idx}",
                            title=title,
                            content=piece,
                            retrieval_text=retrieval_text,
                        )
                    )
        return raw

    async def build_index(self) -> int:
        started = time.perf_counter()
        self._chunks = self._build_chunks()
        self._bm25 = None
        if not self._chunks:
            self._build_stats = {
                "index_built": False,
                "chunks": 0,
                "mode": self._mode,
                "cache": {"hits": 0, "misses": 0, "tokens": 0, "embed_ms": 0},
            }
            return 0

        cache_stats: dict[str, Any] = {"hits": 0, "misses": 0, "tokens": 0, "embed_ms": 0, "calls": 0}
        if self._mode in ("dense", "hybrid"):
            client = CachedEmbeddingClient(self._llm, cache=self._cache, stats=cache_stats)
            texts = [chunk.retrieval_text for chunk in self._chunks]
            batch_size = 10
            batches = [texts[i : i + batch_size] for i in range(0, len(texts), batch_size)]
            semaphore = asyncio.Semaphore(self._embed_concurrency)

            async def _embed_batch(batch: list[str]) -> list[list[float]]:
                async with semaphore:
                    return await client.embed(batch)

            batch_vectors = await asyncio.gather(*(_embed_batch(batch) for batch in batches))
            vectors = [vector for batch in batch_vectors for vector in batch]
            if len(vectors) != len(self._chunks):
                raise RuntimeError(
                    f"沙盒 embedding 数量不一致: expected={len(self._chunks)} actual={len(vectors)}"
                )
            for chunk, vector in zip(self._chunks, vectors, strict=True):
                chunk.vector = vector

        if self._mode in ("bm25", "hybrid"):
            self._bm25 = _BM25Index([chunk.retrieval_text for chunk in self._chunks])

        build_ms = int((time.perf_counter() - started) * 1000)
        self._build_stats = {
            "index_built": True,
            "chunks": len(self._chunks),
            "mode": self._mode,
            "include_title": self._include_title,
            "chunk_size": self._chunk_size,
            "chunk_overlap": self._chunk_overlap,
            "embedding_model": self._embed_model,
            "embedding_dim": self._embed_dim,
            "cache": {
                "hits": int(cache_stats.get("hits", 0)),
                "misses": int(cache_stats.get("misses", 0)),
                "tokens": int(cache_stats.get("tokens", 0)),
                "embed_ms": int(cache_stats.get("embed_ms", 0)),
                "calls": int(cache_stats.get("calls", 0)),
            },
            "build_ms": build_ms,
        }
        return len(self._chunks)

    def _to_chunk(self, chunk: _SandboxChunk, score: float) -> RetrievedChunk:
        return RetrievedChunk(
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

    async def retrieve_with_trace(self, query: str, top_k: int) -> tuple[list[RetrievedChunk], dict[str, Any]]:
        started = time.perf_counter()
        text = str(query or "").strip()
        trace: dict[str, Any] = {
            "eval_target": "sandbox_baseline",
            "is_production": False,
            "retrieval_applicable": True,
            "context_source": "retrieved",
            "retrieval": {
                "mode": self._mode,
                "include_title": self._include_title,
                "embedding_model": self._embed_model,
                "embedding_dim": self._embed_dim,
                "chunk_size": self._chunk_size,
                "chunk_overlap": self._chunk_overlap,
                "corpus_docs": len(self._corpus) if self._uses_corpus else len(
                    self._fixture.get("knowledge") or []
                ),
                "chunks": len(self._chunks),
                "rrf_k": self._rrf_k,
                "index": self._build_stats,
                "timings_ms": {},
                "query_embed": {},
            },
            "candidate_doc_ids": [],
        }
        if not text or top_k <= 0 or not self._chunks:
            trace["retrieval"]["timings_ms"] = {
                "retrieve_total": int((time.perf_counter() - started) * 1000)
            }
            return [], trace

        safe_top_k = max(1, int(top_k))
        candidate_k = max(safe_top_k, int(self._candidate_k or 20))
        route_top_n = min(candidate_k, 20)
        timings: dict[str, int] = {}
        route_top: dict[str, list[dict[str, Any]]] = {}
        candidate_docs: list[str] = []

        dense_hits: list[tuple[int, float]] = []
        bm25_hits: list[tuple[int, float]] = []

        if self._mode in ("dense", "hybrid"):
            t0 = time.perf_counter()
            query_stats: dict[str, Any] = {}
            client = CachedEmbeddingClient(self._llm, cache=self._cache, stats=query_stats)
            qvec = (await client.embed([text]))[0]
            timings["query_embed"] = int((time.perf_counter() - t0) * 1000)
            trace["retrieval"]["query_embed"] = {
                "hits": int(query_stats.get("hits", 0)),
                "misses": int(query_stats.get("misses", 0)),
                "tokens": int(query_stats.get("tokens", 0)),
                "embed_ms": int(query_stats.get("embed_ms", 0)),
                "calls": int(query_stats.get("calls", 0)),
            }
            t0 = time.perf_counter()
            scored = [
                (_cosine(qvec, chunk.vector or []), idx)
                for idx, chunk in enumerate(self._chunks)
            ]
            scored.sort(key=lambda item: (-item[0], item[1]))
            dense_hits = [(idx, score) for score, idx in scored[:candidate_k]]
            timings["dense_ms"] = int((time.perf_counter() - t0) * 1000)
            route_top["dense"] = [
                {
                    "doc_id": self._chunks[idx].doc_id,
                    "context_id": self._chunks[idx].context_id,
                    "chunk_id": self._chunks[idx].chunk_id,
                    "score": round(float(score), 4),
                    "rank": rank,
                }
                for rank, (idx, score) in enumerate(dense_hits[:route_top_n], start=1)
            ]

        if self._mode in ("bm25", "hybrid") and self._bm25 is not None:
            t0 = time.perf_counter()
            scores = self._bm25.scores(text)
            order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
            bm25_hits = [(idx, scores[idx]) for idx in order[:candidate_k] if scores[idx] > 0]
            timings["bm25_ms"] = int((time.perf_counter() - t0) * 1000)
            route_top["bm25"] = [
                {
                    "doc_id": self._chunks[idx].doc_id,
                    "context_id": self._chunks[idx].context_id,
                    "chunk_id": self._chunks[idx].chunk_id,
                    "score": round(float(score), 4),
                    "rank": rank,
                }
                for rank, (idx, score) in enumerate(bm25_hits[:route_top_n], start=1)
            ]

        final_hits: list[tuple[int, float]] = []
        fused_top: list[dict[str, Any]] = []
        if self._mode == "dense":
            final_hits = dense_hits[:safe_top_k]
            fused_top = route_top.get("dense", [])[: min(route_top_n, 10)]
            candidate_docs = list(dict.fromkeys(self._chunks[idx].doc_id for idx, _ in dense_hits))
        elif self._mode == "bm25":
            final_hits = bm25_hits[:safe_top_k]
            fused_top = route_top.get("bm25", [])[: min(route_top_n, 10)]
            candidate_docs = list(dict.fromkeys(self._chunks[idx].doc_id for idx, _ in bm25_hits))
        else:
            rrf: dict[int, float] = {}
            for route_hits in (dense_hits, bm25_hits):
                for rank, (idx, _score) in enumerate(route_hits, start=1):
                    rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (self._rrf_k + rank)
            ordered = sorted(rrf.items(), key=lambda item: (-item[1], item[0]))
            final_hits = ordered[:safe_top_k]
            fused_top = [
                {
                    "doc_id": self._chunks[idx].doc_id,
                    "context_id": self._chunks[idx].context_id,
                    "chunk_id": self._chunks[idx].chunk_id,
                    "score": round(float(score), 4),
                    "rank": rank,
                }
                for rank, (idx, score) in enumerate(ordered[: min(route_top_n, 10)], start=1)
            ]
            union_idxs = {idx for idx, _ in dense_hits} | {idx for idx, _ in bm25_hits}
            candidate_docs = list(
                dict.fromkeys(self._chunks[idx].doc_id for idx in sorted(union_idxs))
            )

        results = [self._to_chunk(self._chunks[idx], score) for idx, score in final_hits]
        timings["retrieve_total"] = int((time.perf_counter() - started) * 1000)
        trace["retrieval"]["candidate_k"] = candidate_k
        trace["retrieval"]["route_top"] = route_top
        trace["retrieval"]["fused_top"] = fused_top
        trace["retrieval"]["timings_ms"] = timings
        trace["candidate_doc_ids"] = candidate_docs
        return results, trace

    async def retrieve(self, query: str, top_k: int) -> list[RetrievedChunk]:
        results, _trace = await self.retrieve_with_trace(query, top_k)
        return results
