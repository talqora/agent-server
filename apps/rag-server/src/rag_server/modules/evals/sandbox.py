# ruff: noqa: RUF002
"""沙盒检索目标（SandboxExactTarget 的检索内核）v3 + 261219 优化扩展。

特性：
- 模式：dense（精确余弦）/ bm25（纯词面 BM25）/ hybrid（dense+BM25 加权 RRF / 文档级融合）；
- 可选 include_title / include_section_path / chunker_version=splitter-v2；
- 可选 rerank（DashScope/lexical，超时 fail-open）、文档聚合（max_chunks_per_doc）、
  MMR、字符预算打包与 query_processor（规范化/问题段/类型路由）；
- 持久化 Embedding 缓存（SQLite）：同一内容 + 模型 + 维度跨 run 复用；
- 返回结构化 trace（route top、candidate_doc_ids、耗时、缓存/成本/rerank/postprocess），供指标/归因；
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
from rag_server.modules.knowledge.packer import PackerOptions, pack_chunks
from rag_server.modules.knowledge.parser import text_to_blocks
from rag_server.modules.knowledge.query_processor import aprocess_query
from rag_server.modules.knowledge.rerank import (
    RerankConfig,
    Reranker,
    RerankItem,
    RerankQuotaError,
    build_reranker,
)
from rag_server.modules.knowledge.retriever import RetrievedChunk
from rag_server.modules.knowledge.splitter import (
    SplitOptions,
    StructuredSplitOptions,
    split_document,
    split_text,
)
from rag_server.settings import Settings

try:  # numpy 加速精确余弦(不改变排序语义);缺失时回退纯 Python
    import numpy as _np
except Exception:
    _np = None  # type: ignore[assignment]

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
    section_path: str = ""
    chunk_type: str = ""
    vector: list[float] | None = None


class SandboxRetriever:
    """数据集 corpus/fixture 的进程内检索器（可缓存向量；dense/bm25/hybrid + 可选 rerank/后处理）。"""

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
        chunker_version: str = "splitter-v1",
        include_section_path: bool = False,
        dense_weight: float = 1.0,
        bm25_weight: float = 1.0,
        fusion: str = "rrf",
        max_chunks_per_doc: int = 0,
        mmr_enabled: bool = False,
        rerank_config: RerankConfig | None = None,
        reranker: Reranker | None = None,
        query_rewrite_mode: str = "off",
        query_type_routing: bool = False,
        route_bm25_boost: float = 1.5,
        packing_enabled: bool = False,
        packing_max_chars: int = 0,
        per_doc_max_chars: int = 1200,
        rerank_top_n: int | None = None,
    ) -> None:
        self._llm = llm
        self._settings = settings
        self._fixture = fixture
        self._corpus = [item for item in (corpus or []) if isinstance(item, dict)]
        self._mode = str(mode or "dense")
        if self._mode not in ("dense", "bm25", "hybrid"):
            raise ValueError(f"不支持的沙盒检索模式: {self._mode}")
        self._include_title = bool(include_title)
        self._include_section_path = bool(include_section_path)
        self._chunker_version = str(chunker_version or "splitter-v1")
        self._chunk_size = int(chunk_size or settings.chunk_size)
        self._chunk_overlap = int(chunk_overlap or settings.chunk_overlap)
        self._rrf_k = max(1, int(rrf_k))
        self._candidate_k = int(candidate_k) if candidate_k else None
        self._dense_weight = float(dense_weight if dense_weight is not None else 1.0)
        self._bm25_weight = float(bm25_weight if bm25_weight is not None else 1.0)
        self._fusion = str(fusion or "rrf").lower()
        self._max_chunks_per_doc = max(0, int(max_chunks_per_doc or 0))
        self._mmr_enabled = bool(mmr_enabled)
        self._query_rewrite_mode = str(query_rewrite_mode or "off").lower()
        self._query_type_routing = bool(query_type_routing)
        self._route_bm25_boost = float(route_bm25_boost or 1.5)
        self._packing_enabled = bool(packing_enabled)
        self._packing_max_chars = int(packing_max_chars or 0)
        self._per_doc_max_chars = int(per_doc_max_chars or 1200)
        self._rerank_config = rerank_config
        self._reranker: Reranker | None = reranker
        if (
            self._reranker is None
            and rerank_config is not None
            and rerank_config.enabled
        ):
            self._reranker = build_reranker(rerank_config)
            if rerank_top_n and self._rerank_config is not None:
                self._rerank_config = RerankConfig(
                    **{**self._rerank_config.__dict__, "top_n": int(rerank_top_n)}
                )
        self._embed_concurrency = max(
            1, int(embed_concurrency or getattr(settings, "eval_embed_concurrency", 8) or 8)
        )
        self._uses_corpus = bool(self._corpus)
        self._chunks: list[_SandboxChunk] = []
        self._bm25: _BM25Index | None = None
        self._matrix: Any = None
        self._norms: Any = None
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
        v2_opts = StructuredSplitOptions(
            target_tokens=int(getattr(self._settings, "knowledge_chunk_target_tokens", 500) or 500),
            max_tokens=int(getattr(self._settings, "knowledge_chunk_max_tokens", 800) or 800),
            overlap_tokens=int(getattr(self._settings, "knowledge_chunk_overlap_tokens", 50) or 50),
            include_title=self._include_title,
            include_section_path=self._include_section_path,
        )
        raw: list[_SandboxChunk] = []

        def _v2_pieces(title: str, content: str) -> list[Any]:
            class _Doc:
                pass

            doc = _Doc()
            doc.title = title  # type: ignore[attr-defined]
            doc.blocks = text_to_blocks(content)  # type: ignore[attr-defined]
            return split_document(doc, v2_opts)

        if self._uses_corpus:
            for item in self._corpus:
                doc_id = str(item.get("id") or "").strip()
                title = str(item.get("title") or "")
                content = str(item.get("text") or "").strip()
                if not doc_id or not content:
                    continue
                if self._chunker_version == "splitter-v2":
                    drafts = _v2_pieces(title, content)
                    for piece_idx, draft in enumerate(drafts):
                        raw.append(
                            _SandboxChunk(
                                chunk_id=len(raw) + 1,
                                chunk_index=piece_idx,
                                doc_id=doc_id,
                                context_id=f"{doc_id}#{piece_idx}",
                                title=title,
                                content=draft.content,
                                retrieval_text=draft.search_text,
                                section_path=draft.section_path,
                                chunk_type=draft.chunk_type,
                            )
                        )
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
                if self._chunker_version == "splitter-v2":
                    drafts = _v2_pieces(title, content)
                    for piece_idx, draft in enumerate(drafts):
                        raw.append(
                            _SandboxChunk(
                                chunk_id=len(raw) + 1,
                                chunk_index=piece_idx,
                                doc_id="",
                                context_id=f"fixture-{doc_idx}#{piece_idx}",
                                title=title,
                                content=draft.content,
                                retrieval_text=draft.search_text,
                                section_path=draft.section_path,
                                chunk_type=draft.chunk_type,
                            )
                        )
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
        self._matrix = None
        self._norms = None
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
            if _np is not None:
                matrix = _np.asarray(vectors, dtype=_np.float64)
                self._matrix = matrix
                self._norms = _np.linalg.norm(matrix, axis=1)
                self._norms[self._norms == 0] = 1.0

        if self._mode in ("bm25", "hybrid"):
            self._bm25 = _BM25Index([chunk.retrieval_text for chunk in self._chunks])

        build_ms = int((time.perf_counter() - started) * 1000)
        self._build_stats = {
            "index_built": True,
            "chunks": len(self._chunks),
            "mode": self._mode,
            "include_title": self._include_title,
            "include_section_path": self._include_section_path,
            "chunker_version": self._chunker_version,
            "chunk_size": self._chunk_size,
            "chunk_overlap": self._chunk_overlap,
            "embedding_model": self._embed_model,
            "embedding_dim": self._embed_dim,
            "fusion": self._fusion,
            "candidate_k": self._candidate_k,
            "rrf_k": self._rrf_k,
            "dense_weight": self._dense_weight,
            "bm25_weight": self._bm25_weight,
            "max_chunks_per_doc": self._max_chunks_per_doc,
            "rerank": self._rerank_config.to_spec() if self._rerank_config else {"enabled": False},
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

    def _to_chunk(
        self,
        chunk: _SandboxChunk,
        score: float,
        *,
        rerank_score: float | None = None,
    ) -> RetrievedChunk:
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
            section_path=chunk.section_path,
            chunk_type=chunk.chunk_type,
            rerank_score=rerank_score,
        )

    def _dense_scores(self, qvec: list[float]) -> list[float]:
        if self._matrix is not None and self._norms is not None and _np is not None:
            qv = _np.asarray(qvec, dtype=_np.float64)
            qnorm = float(_np.linalg.norm(qv))
            if qnorm == 0.0:
                return [0.0] * len(self._chunks)
            return list((self._matrix @ qv) / (self._norms * qnorm))
        return [_cosine(qvec, chunk.vector or []) for chunk in self._chunks]

    async def retrieve_with_trace(self, query: str, top_k: int) -> tuple[list[RetrievedChunk], dict[str, Any]]:
        started = time.perf_counter()
        # 0) 查询理解(规则默认在 settings;评测 spec 默认 off=原文直检)
        t_rewrite = time.perf_counter()
        processed = await aprocess_query(
            str(query or ""),
            mode=self._query_rewrite_mode,
            llm=self._llm if self._query_rewrite_mode == "llm" else None,
            timeout_ms=int(getattr(self._settings, "knowledge_query_rewrite_timeout_ms", 1500) or 1500),
            max_chars=int(getattr(self._settings, "knowledge_query_rewrite_max_chars", 300) or 300),
            history_turns=int(getattr(self._settings, "knowledge_query_rewrite_history_turns", 4) or 4),
        )
        rewrite_ms = int((time.perf_counter() - t_rewrite) * 1000)
        text = processed.retrieval_query.strip()
        trace: dict[str, Any] = {
            "eval_target": "sandbox_baseline",
            "is_production": False,
            "retrieval_applicable": True,
            "context_source": "retrieved",
            "retrieval": {
                "mode": self._mode,
                "include_title": self._include_title,
                "include_section_path": self._include_section_path,
                "chunker_version": self._chunker_version,
                "embedding_model": self._embed_model,
                "embedding_dim": self._embed_dim,
                "chunk_size": self._chunk_size,
                "chunk_overlap": self._chunk_overlap,
                "corpus_docs": len(self._corpus) if self._uses_corpus else len(
                    self._fixture.get("knowledge") or []
                ),
                "chunks": len(self._chunks),
                "rrf_k": self._rrf_k,
                "fusion": self._fusion,
                "index": self._build_stats,
                "query_processing": processed.to_trace(include_text=True),
                "timings_ms": {},
                "query_embed": {},
            },
            "candidate_doc_ids": [],
        }
        if not text or top_k <= 0 or not self._chunks:
            trace["retrieval"]["timings_ms"] = {
                "rewrite": rewrite_ms,
                "retrieve_total": int((time.perf_counter() - started) * 1000),
            }
            return [], trace

        safe_top_k = max(1, int(top_k))
        candidate_k = max(safe_top_k, int(self._candidate_k or 20))
        route_top_n = min(candidate_k, 20)
        timings: dict[str, int] = {"rewrite": rewrite_ms}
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
            if self._matrix is not None and _np is not None:
                score_arr = _np.asarray(self._dense_scores(qvec), dtype=_np.float64)
                order = _np.argsort(-score_arr, kind="stable")[:candidate_k]
                dense_hits = [(int(idx), float(score_arr[int(idx)])) for idx in order]
            else:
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
            bm25_order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
            bm25_hits = [(idx, scores[idx]) for idx in bm25_order[:candidate_k] if scores[idx] > 0]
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

        # 融合(加权 RRF / 文档级融合;query_type_routing 可按类型提高 BM25 权重)
        t0 = time.perf_counter()
        dense_weight = max(0.0, float(self._dense_weight))
        bm25_weight = max(0.0, float(self._bm25_weight))
        routed = False
        if self._query_type_routing and processed.query_type in ("entity_abbr", "negation_polarity"):
            bm25_weight *= max(1.0, self._route_bm25_boost)
            routed = True
        final_hits: list[tuple[int, float]] = []
        fused_full: list[tuple[int, float]] = []
        fused_top: list[dict[str, Any]] = []
        if self._mode == "dense":
            final_hits = dense_hits[:safe_top_k]
            fused_full = dense_hits
            fused_top = route_top.get("dense", [])[: min(route_top_n, 10)]
            candidate_docs = list(dict.fromkeys(self._chunks[idx].doc_id for idx, _ in dense_hits))
        elif self._mode == "bm25":
            final_hits = bm25_hits[:safe_top_k]
            fused_full = bm25_hits
            fused_top = route_top.get("bm25", [])[: min(route_top_n, 10)]
            candidate_docs = list(dict.fromkeys(self._chunks[idx].doc_id for idx, _ in bm25_hits))
        else:
            if str(self._fusion).lower() == "doc_rrf":
                doc_rank_dense: dict[str, int] = {}
                for rank, (idx, _score) in enumerate(dense_hits, start=1):
                    doc_id = self._chunks[idx].doc_id
                    if doc_id not in doc_rank_dense:
                        doc_rank_dense[doc_id] = rank
                doc_rank_bm25: dict[str, int] = {}
                for rank, (idx, _score) in enumerate(bm25_hits, start=1):
                    doc_id = self._chunks[idx].doc_id
                    if doc_id not in doc_rank_bm25:
                        doc_rank_bm25[doc_id] = rank
                doc_scores: dict[str, float] = {}
                for doc_id in set(doc_rank_dense) | set(doc_rank_bm25):
                    score = 0.0
                    if doc_id in doc_rank_dense:
                        score += dense_weight / (self._rrf_k + doc_rank_dense[doc_id])
                    if doc_id in doc_rank_bm25:
                        score += bm25_weight / (self._rrf_k + doc_rank_bm25[doc_id])
                    doc_scores[doc_id] = score
                chunk_scores: dict[int, float] = {}
                for rank, (idx, _score) in enumerate(dense_hits, start=1):
                    chunk_scores[idx] = chunk_scores.get(idx, 0.0) + dense_weight / (self._rrf_k + rank)
                for rank, (idx, _score) in enumerate(bm25_hits, start=1):
                    chunk_scores[idx] = chunk_scores.get(idx, 0.0) + bm25_weight / (self._rrf_k + rank)
                chunks_by_doc: dict[str, list[int]] = {}
                for idx in set(chunk_scores):
                    chunks_by_doc.setdefault(self._chunks[idx].doc_id, []).append(idx)
                ordered_idxs: list[tuple[int, float]] = []
                for doc_id, doc_score in sorted(doc_scores.items(), key=lambda kv: (-kv[1], kv[0])):
                    doc_chunks = sorted(
                        chunks_by_doc.get(doc_id, []),
                        key=lambda i: (-chunk_scores.get(i, 0.0), i),
                    )
                    for pos, idx in enumerate(doc_chunks):
                        ordered_idxs.append((idx, doc_score if pos == 0 else doc_score * 0.99))
                fused_full = ordered_idxs
                final_hits = ordered_idxs[:safe_top_k]
            else:
                rrf: dict[int, float] = {}
                for rank, (idx, _score) in enumerate(dense_hits, start=1):
                    rrf[idx] = rrf.get(idx, 0.0) + dense_weight / (self._rrf_k + rank)
                for rank, (idx, _score) in enumerate(bm25_hits, start=1):
                    rrf[idx] = rrf.get(idx, 0.0) + bm25_weight / (self._rrf_k + rank)
                ordered = sorted(rrf.items(), key=lambda item: (-item[1], item[0]))
                fused_full = ordered
                final_hits = ordered[:safe_top_k]
            fused_top = [
                {
                    "doc_id": self._chunks[idx].doc_id,
                    "context_id": self._chunks[idx].context_id,
                    "chunk_id": self._chunks[idx].chunk_id,
                    "score": round(float(score), 4),
                    "rank": rank,
                }
                for rank, (idx, score) in enumerate(fused_full[: min(route_top_n, 10)], start=1)
            ]
            # 归因候选池:保持旧口径(dense/bm25 各自 candidate_k 并集,按 chunk 原始下标排序)
            union_idxs = {idx for idx, _ in dense_hits} | {idx for idx, _ in bm25_hits}
            candidate_docs = list(
                dict.fromkeys(self._chunks[idx].doc_id for idx in sorted(union_idxs))
            )
        timings["fusion_ms"] = int((time.perf_counter() - t0) * 1000)

        # Rerank(可选;仅对融合后的 top_n 候选;超时/失败 fail-open)
        t0 = time.perf_counter()
        ordered_with_scores: list[tuple[int, float]] = list(fused_full) if fused_full else list(final_hits)
        rerank_trace: dict[str, Any] = {"used": False, "fallback": False, "error": None}
        rerank_scores: dict[int, float] = {}
        if (
            self._reranker is not None
            and self._rerank_config is not None
            and self._rerank_config.enabled
            and ordered_with_scores
        ):
            top_n = max(1, int(self._rerank_config.top_n or len(ordered_with_scores)))
            pool = ordered_with_scores[:top_n]
            items = [
                RerankItem(
                    chunk_id=self._chunks[idx].chunk_id,
                    doc_id=self._chunks[idx].doc_id,
                    title=self._chunks[idx].title,
                    content=self._chunks[idx].content,
                    section_path=self._chunks[idx].section_path,
                )
                for idx, _ in pool
            ]
            try:
                outcome = await self._reranker.rerank(text, items, top_n=top_n)
                rerank_scores = {int(k): float(v) for k, v in outcome.scores.items()}
                order_by_chunk = {cid: pos for pos, cid in enumerate(outcome.ordered_chunk_ids)}
                pool_sorted = sorted(
                    enumerate(pool),
                    key=lambda pair: (
                        order_by_chunk.get(self._chunks[pair[1][0]].chunk_id, len(order_by_chunk) + pair[0]),
                        pair[0],
                    ),
                )
                reordered: list[tuple[int, float]] = []
                for _orig_pos, (idx, fused_score) in pool_sorted:
                    cid = self._chunks[idx].chunk_id
                    reordered.append((idx, rerank_scores.get(cid, fused_score)))
                reordered.extend(ordered_with_scores[top_n:])
                ordered_with_scores = reordered
                rerank_trace = {**outcome.to_trace(), "used": True, "fallback": False}
            except RerankQuotaError:
                # 欠费/额度耗尽:立即中止 run,不 fail-open 掩盖
                raise
            except Exception as exc:
                error_text = f"{exc.__class__.__name__}: {exc}"[:300]
                fail_open = bool(self._rerank_config.fail_open)
                rerank_trace = {
                    "used": False,
                    "fallback": fail_open,
                    "error": error_text,
                    "provider": self._rerank_config.provider,
                    "model": self._rerank_config.model,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "tokens": 0,
                    "calls": 0,
                }
                if not fail_open:
                    raise
        timings["rerank_ms"] = int((time.perf_counter() - t0) * 1000)

        # 后处理:去重/文档聚合/MMR/预算打包 → 输出 top_k
        t0 = time.perf_counter()
        result_chunks = [
            self._to_chunk(
                self._chunks[idx],
                score,
                rerank_score=(
                    rerank_scores.get(self._chunks[idx].chunk_id)
                    if self._chunks[idx].chunk_id in rerank_scores
                    else None
                ),
            )
            for idx, score in ordered_with_scores
        ]
        packer_opts = PackerOptions(
            dedup_enabled=True,
            max_chunks_per_doc=self._max_chunks_per_doc,
            mmr_enabled=self._mmr_enabled,
            budget_max_chars=self._packing_max_chars if self._packing_enabled else 0,
            per_doc_max_chars=self._per_doc_max_chars,
        )
        packed = pack_chunks(result_chunks, packer_opts)
        results = list(packed.chunks[:safe_top_k])
        timings["pack_ms"] = int((time.perf_counter() - t0) * 1000)

        timings["retrieve_total"] = int((time.perf_counter() - started) * 1000)
        trace["retrieval"]["candidate_k"] = candidate_k
        trace["retrieval"]["route_top"] = route_top
        trace["retrieval"]["fused_top"] = fused_top
        trace["retrieval"]["weights"] = {
            "dense": dense_weight,
            "bm25": bm25_weight,
            "query_type_routed": routed,
        }
        trace["retrieval"]["rerank"] = rerank_trace
        trace["retrieval"]["postprocess"] = {
            "packer": packer_opts.to_spec(),
            "returned_count": len(results),
            "docs_covered": len({c.doc_id for c in results if c.doc_id}),
        }
        pack_trace = packed.to_trace()
        pack_trace["returned_chunk_ids"] = [int(c.chunk_id) for c in results]
        trace["retrieval"]["packing"] = pack_trace
        trace["retrieval"]["timings_ms"] = timings
        trace["candidate_doc_ids"] = candidate_docs
        trace["degraded"] = {
            "degraded": bool(rerank_trace.get("fallback") or processed.fallback_used),
            "reasons": [
                reason
                for reason, flag in (
                    ("rerank_fallback", bool(rerank_trace.get("fallback"))),
                    ("rewrite_fallback", bool(processed.fallback_used)),
                )
                if flag
            ],
        }
        return results, trace

    async def retrieve(self, query: str, top_k: int) -> list[RetrievedChunk]:
        results, _trace = await self.retrieve_with_trace(query, top_k)
        return results
