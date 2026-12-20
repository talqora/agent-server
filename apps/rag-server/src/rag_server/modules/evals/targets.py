# ruff: noqa: RUF001, RUF002, RUF003
"""评测目标适配器（v3）：FixedPrompt / SandboxBaseline / ProductionKnowledge / ProductionMemory。

设计纪律：
- 每个 adapter 明确 is_production / retrieval_applicable / context_source；
- FixedPrompt（fixed/harness）永远 retrieval_applicable=false，不产出检索指标；
- SandboxBaseline 是参考基线（精确余弦/BM25/RRF，非生产 Milvus/权限链路）；
- ProductionKnowledge 在隔离评测租户（专用 owner + KB + Agent 授权）上调用真实
  KnowledgeRetriever.retrieve_for_agent（Milvus + PG 回查 + owner/kb filter），
  并把 corpus 的稳定 doc_id 写入 knowledge_base_chunks.doc_id；
- ProductionMemory 在已播种的群 scope 上调用真实 GroupMemoryRetriever（L5）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_core.llm import ChatCompletionMessageParam, LlmClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rag_server.db.models import (
    KnowledgeBaseChunk,
    KnowledgeBaseDocument,
    User,
)
from rag_server.modules.agents.group_retriever import GroupMemoryRetriever
from rag_server.modules.agents.pipeline import GroupMemoryStore
from rag_server.modules.agents.prompts import build_messages
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.cache import (
    CachedEmbeddingClient,
    EmbeddingCache,
    default_cache_dir,
)
from rag_server.modules.evals.sandbox import SandboxRetriever
from rag_server.modules.knowledge.parser import parse_to_document
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.rerank import (
    RerankConfig,
    Reranker,
    build_reranker,
    rerank_config_from_settings,
)
from rag_server.modules.knowledge.retriever import (
    KnowledgeRetriever,
    RetrievalOptions,
    RetrievedChunk,
)
from rag_server.modules.knowledge.splitter import (
    SplitOptions,
    StructuredSplitOptions,
    build_search_text,
    estimate_tokens,
    split_document,
    split_text,
)
from rag_server.modules.knowledge.store import KnowledgeChunkStore, KnowledgePoint
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.targets")

_EVAL_OWNER_USERNAME = "__eval_platform__"


# ── 通用工具 ──


def chunk_to_context(chunk: RetrievedChunk, rank: int) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "title": chunk.title,
        "content": chunk.content,
        "score": round(float(chunk.score), 4),
        "source_type": chunk.source_type,
        "source_id": chunk.source_id,
        "kb_id": chunk.kb_id,
        "kb_name": chunk.kb_name,
        "doc_id": chunk.doc_id,
        "context_id": chunk.context_id,
        "rank": rank,
    }


def context_to_chunk(ctx: dict[str, Any], idx: int) -> RetrievedChunk:
    raw_chunk_id = ctx.get("chunk_id")
    chunk_id = raw_chunk_id if isinstance(raw_chunk_id, int) else idx + 1
    return RetrievedChunk(
        chunk_id=chunk_id,
        chunk_index=int(ctx.get("chunk_index") or idx),
        content=str(ctx.get("content") or ""),
        score=float(ctx.get("score") or 0.0),
        source_type=str(ctx.get("source_type") or "fixed"),
        source_id=int(ctx.get("source_id") or 0),
        title=str(ctx.get("title") or ""),
        kb_id=int(ctx.get("kb_id") or 0),
        kb_name=str(ctx.get("kb_name") or ""),
        doc_id=str(ctx.get("doc_id") or ""),
        context_id=str(ctx.get("context_id") or ""),
    )


@dataclass
class RetrievalOutcome:
    contexts_by_source: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    retrieval_contexts: list[dict[str, Any]] = field(default_factory=list)
    retrieval_applicable: bool = True
    context_source: str = "retrieved"
    trace: dict[str, Any] = field(default_factory=dict)
    prompt_materials: dict[str, Any] = field(default_factory=dict)


# ── FixedPrompt（含固定上下文 / harness 行为夹具；不评检索） ──


def _history_messages(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for index, item in enumerate(history or []):
        role = str(item.get("role") or "user")
        sender_id = 2 if role in ("assistant", "bot") else 1
        content = str(item.get("content") or "").strip()
        if content:
            messages.append(
                {
                    "id": index + 1,
                    "seq": index + 1,
                    "senderId": sender_id,
                    "content": content,
                    "type": "text",
                }
            )
    return messages


def _harness_memory_items(metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for seed in (metadata or {}).get("memory_seed") or []:
        if not isinstance(seed, dict) or seed.get("status") != "active":
            continue
        content = str(seed.get("content") or "").strip()
        if content:
            items.append(
                {
                    "content": content,
                    "source_kind": str(seed.get("source_kind") or "llm"),
                    "scope": "current",
                }
            )
    return items


def _harness_history_evidence(
    history: list[dict[str, Any]] | None,
    question: str,
    settings: Settings,
) -> tuple[list[str], dict[str, Any]]:
    """FixedPrompt harness：确定性词面 IDF 从历史选证据行（非真实 L5 检索，标 harness）。"""
    if not history:
        return [], {"harness_history_chunks": 0, "harness_history_evidence": 0}
    from rag_server.modules.agents.pipeline import chunk_message, lexical_score, terms

    question_terms = terms(question if len(question) <= 1000 else question[-600:])
    if not question_terms:
        return [], {"harness_history_chunks": 0, "harness_history_evidence": 0}
    hist_msgs: list[tuple[int, dict[str, Any]]] = []
    for index, item in enumerate(history):
        role = str(item.get("role") or "user")
        sender_id = 2 if role in ("assistant", "bot") else 1
        content = str(item.get("content") or "").strip()
        if content:
            hist_msgs.append(
                (
                    index + 1,
                    {
                        "id": index + 1,
                        "seq": index + 1,
                        "senderId": sender_id,
                        "content": content,
                        "type": "text",
                    },
                )
            )
    msg_terms: dict[int, set[str]] = {}
    df: dict[str, int] = {term: 0 for term in question_terms}
    for seq, msg in hist_msgs:
        msg_t = terms(str(msg["content"]))
        msg_terms[seq] = msg_t
        for term in question_terms & msg_t:
            df[term] = df.get(term, 0) + 1
    total_docs = max(1, len(hist_msgs))
    idf = {term: 1.0 + (total_docs / (1.0 + count)) ** 0.5 for term, count in df.items()}
    candidates: list[tuple[float, int, Any]] = []
    for seq, msg in hist_msgs:
        if not (question_terms & msg_terms.get(seq, set())):
            continue
        chunks = chunk_message(
            msg,
            conversation_id="eval",
            chunker_version=1,
            max_chars=min(800, int(getattr(settings, "group_message_chunk_chars", 800))),
            overlap_chars=0,
        )
        for draft in chunks:
            chunk_t = terms(draft.content)
            hits = question_terms & chunk_t
            if not hits:
                continue
            score = sum(idf.get(term, 0.0) for term in hits) + lexical_score(question_terms, draft.content)
            candidates.append((score, seq, draft))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    max_items = max(0, int(getattr(settings, "l5_evidence_max_items", 12)))
    max_chars = max(0, int(getattr(settings, "l5_evidence_max_chars", 2000)))
    lines: list[str] = []
    used = 0
    seen_seq: set[int] = set()
    for _score, seq, draft in candidates:
        if len(lines) >= max_items:
            break
        if seq in seen_seq:
            continue
        content = draft.content.replace("\n", " ").strip()
        if len(content) > 500:
            content = content[:500]
        line = f"[群消息原文 seq={seq}..{seq} chunk={draft.chunk_id}] {content}"
        if lines and used + len(line) + 1 > max_chars:
            continue
        if not lines and len(line) > max_chars:
            line = line[:max_chars]
        lines.append(line)
        seen_seq.add(seq)
        used += len(line) + 1
    return lines, {
        "harness_history_chunks": len(candidates),
        "harness_history_evidence": len(lines),
        "harness_history_scanned": len(hist_msgs),
    }


def _harness_summary_text(
    history: list[dict[str, Any]] | None,
    metadata: dict[str, Any] | None,
    settings: Settings,
) -> str:
    requires = set((metadata or {}).get("requires") or [])
    if "session_summary" not in requires or not history:
        return ""
    max_chars = max(100, int(getattr(settings, "group_agent_summary_max_chars", 800)))
    lines: list[str] = []
    for item in history[:20]:
        role = "用户" if str(item.get("role") or "user") == "user" else "助手"
        content = str(item.get("content") or "").strip().replace("\n", " ")
        if content:
            lines.append(f"{role}: {content[:120]}")
    if not lines:
        return ""
    return "\n".join(lines)[:max_chars]


def normalize_fixed_contexts(
    raw_contexts: Sequence[Any] | None,
    corpus_lookup: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_contexts or []):
        if not isinstance(raw, dict):
            continue
        doc_id = str(raw.get("doc_id") or "").strip()
        context_id = str(raw.get("context_id") or "").strip()
        title = str(raw.get("title") or "")
        content = str(raw.get("content") or "")
        if doc_id in corpus_lookup:
            doc = corpus_lookup[doc_id]
            if not title:
                title = str(doc.get("title") or "")
            if not content:
                content = str(doc.get("text") or "")
        score = raw.get("score")
        normalized.append(
            {
                "chunk_id": raw.get("chunk_id") if isinstance(raw.get("chunk_id"), int) else idx + 1,
                "chunk_index": idx,
                "title": title,
                "content": content,
                "score": round(float(score), 4) if isinstance(score, (int, float)) else None,
                "source_type": "fixed",
                "source_id": 0,
                "kb_id": 0,
                "kb_name": "fixed_context",
                "doc_id": doc_id,
                "context_id": context_id,
                "rank": idx + 1,
                "metadata": dict(raw.get("metadata") or {}),
            }
        )
    return normalized


class FixedPromptTarget:
    kind = "fixed_prompt"
    is_production = False
    retrieval_applicable = False
    context_source = "fixed_prompt"

    def __init__(
        self,
        *,
        settings: Settings,
        corpus_lookup: dict[str, dict[str, Any]] | None = None,
        allow_harness: bool = True,
    ) -> None:
        self._settings = settings
        self._corpus_lookup = corpus_lookup or {}
        self._allow_harness = allow_harness
        self.prepare_stats: dict[str, Any] = {}

    async def prepare(self) -> None:
        return None

    async def retrieve(self, case: dict[str, Any], spec: dict[str, Any]) -> RetrievalOutcome:
        fixed_raw = case.get("retrieved_contexts")
        metadata = dict(case.get("metadata") or {})
        fixed_contexts = normalize_fixed_contexts(fixed_raw, self._corpus_lookup) if fixed_raw is not None else []
        # harness 夹具仅用于 prompt/行为评测（非检索）：有 requires/memory_seed 时附加；明确标 context_source=harness
        needs_harness = bool(metadata.get("requires") or metadata.get("memory_seed"))
        use_harness = self._allow_harness and (fixed_raw is None or (not fixed_contexts and needs_harness))
        harness_contexts: list[dict[str, Any]] = []
        harness_summary = ""
        memory_items: list[dict[str, Any]] = []
        evidence_lines: list[str] = []
        evidence_stats: dict[str, Any] = {}
        if use_harness:
            memory_items = _harness_memory_items(metadata)
            evidence_lines, evidence_stats = _harness_history_evidence(
                case.get("history") or [], str(case.get("question") or ""), self._settings
            )
            harness_summary = _harness_summary_text(
                case.get("history") or [], metadata, self._settings
            )
            if harness_summary:
                harness_contexts.append(
                    {
                        "chunk_id": 1,
                        "chunk_index": 0,
                        "title": "Harness早期摘要",
                        "content": harness_summary,
                        "score": 1.0,
                        "source_type": "harness_summary",
                        "source_id": 0,
                        "kb_id": 0,
                        "kb_name": "harness",
                        "rank": 1,
                    }
                )
            for item in memory_items:
                harness_contexts.append(
                    {
                        "chunk_id": len(harness_contexts) + 1,
                        "chunk_index": len(harness_contexts),
                        "title": "Harness注入群记忆",
                        "content": item["content"],
                        "score": 1.0,
                        "source_type": "harness_memory",
                        "source_id": 0,
                        "kb_id": 0,
                        "kb_name": "harness",
                        "rank": len(harness_contexts) + 1,
                    }
                )
            for line in evidence_lines:
                harness_contexts.append(
                    {
                        "chunk_id": len(harness_contexts) + 1,
                        "chunk_index": len(harness_contexts),
                        "title": "Harness历史证据",
                        "content": line,
                        "score": 1.0,
                        "source_type": "harness_history",
                        "source_id": 0,
                        "kb_id": 0,
                        "kb_name": "harness",
                        "rank": len(harness_contexts) + 1,
                    }
                )
        if fixed_raw is not None and not fixed_contexts and not harness_contexts and not self._allow_harness:
            raise RuntimeError("FixedPromptTarget 需要 case.retrieved_contexts 或允许 harness")
        context_source = "harness" if harness_contexts and not fixed_contexts else "fixed"
        contexts_by_source: dict[str, list[dict[str, Any]]] = {}
        if fixed_contexts:
            contexts_by_source["fixed"] = fixed_contexts
        if harness_contexts:
            contexts_by_source["harness"] = harness_contexts
        trace: dict[str, Any] = {
            "eval_target": "fixed_prompt",
            "is_production": False,
            "retrieval_applicable": False,
            "context_source": context_source,
            "retrieval": {
                "reason": "fixed_context" if not harness_contexts else "fixed_plus_harness",
                "contexts": len(fixed_contexts),
                "harness_contexts": len(harness_contexts),
            },
        }
        if harness_contexts:
            trace["harness"] = {
                **evidence_stats,
                "harness_memory_active_items": len(memory_items),
                "harness_summary_chars": len(harness_summary),
                "harness_context_count": len(harness_contexts),
            }
        return RetrievalOutcome(
            contexts_by_source=contexts_by_source,
            retrieval_contexts=[],
            retrieval_applicable=False,
            context_source=context_source,
            trace=trace,
            prompt_materials={
                "fixed_contexts": fixed_contexts,
                "summary_text": harness_summary,
                "memory_items": memory_items,
                "memory_evidence": evidence_lines,
            },
        )


# ── SandboxBaseline（参考基线） ──


class SandboxExactTarget:
    kind = "sandbox_baseline"
    is_production = False
    retrieval_applicable = True
    context_source = "retrieved"

    def __init__(
        self,
        *,
        llm: LlmClient,
        settings: Settings,
        fixture: dict[str, Any],
        corpus: list[dict[str, Any]] | None,
        spec: dict[str, Any],
    ) -> None:
        retrieval = spec.get("retrieval") or {}
        index = spec.get("index") or {}
        options = spec.get("options") or {}
        rerank_spec = dict(spec.get("rerank") or {})
        query_spec = dict(spec.get("query") or {})
        post = dict(spec.get("postprocess") or {})
        rerank_cfg = rerank_config_from_settings(settings, overrides=rerank_spec)
        self._reranker: Reranker | None = (
            build_reranker(rerank_cfg) if rerank_cfg.enabled else None
        )
        cache_dir = default_cache_dir(settings)
        self._retriever = SandboxRetriever(
            llm=llm,
            settings=settings,
            fixture=fixture,
            corpus=corpus,
            mode=str(retrieval.get("mode") or options.get("mode") or "dense"),
            include_title=bool(index.get("include_title", options.get("include_title", False))),
            chunk_size=int(index.get("chunk_size") or settings.chunk_size),
            chunk_overlap=int(index.get("chunk_overlap") or settings.chunk_overlap),
            rrf_k=int(retrieval.get("rrf_k") or 60),
            candidate_k=retrieval.get("candidate_k"),
            cache_path=str(cache_dir / "embeddings.sqlite3"),
            embed_concurrency=int(getattr(settings, "eval_embed_concurrency", 8) or 8),
            chunker_version=str(index.get("chunker_version") or "splitter-v1"),
            include_section_path=bool(
                index.get("include_section_path", options.get("include_section_path", False))
            ),
            dense_weight=float(
                retrieval.get("dense_weight", options.get("dense_weight", 1.0)) or 1.0
            ),
            bm25_weight=float(
                retrieval.get("bm25_weight", options.get("bm25_weight", 1.0)) or 1.0
            ),
            fusion=str(retrieval.get("fusion") or options.get("fusion") or "rrf"),
            max_chunks_per_doc=int(
                retrieval.get("max_chunks_per_doc")
                or post.get("max_chunks_per_doc")
                or options.get("max_chunks_per_doc")
                or 0
            ),
            mmr_enabled=bool(
                retrieval.get("mmr_enabled", post.get("mmr_enabled", options.get("mmr_enabled", False)))
            ),
            rerank_config=rerank_cfg if rerank_cfg.enabled else None,
            reranker=self._reranker,
            query_rewrite_mode=str(
                query_spec.get("rewrite_mode")
                or options.get("query_rewrite_mode")
                or "off"
            ),
            query_type_routing=bool(
                retrieval.get("query_type_routing", query_spec.get("query_type_routing", False))
            ),
            route_bm25_boost=float(
                retrieval.get("route_bm25_boost")
                or query_spec.get("route_bm25_boost")
                or 1.5
            ),
            packing_enabled=bool(
                post.get("packing_enabled", options.get("packing_enabled", False))
            ),
            packing_max_chars=int(
                post.get("packing_max_chars") or options.get("packing_max_chars") or 0
            ),
            per_doc_max_chars=int(
                post.get("per_doc_max_chars") or options.get("per_doc_max_chars") or 1200
            ),
            rerank_top_n=rerank_cfg.top_n if rerank_cfg.enabled else None,
        )
        self._spec = spec
        self._prepare_stats: dict[str, Any] = {}
        self.prepare_stats: dict[str, Any] = {}

    async def prepare(self) -> None:
        count = await self._retriever.build_index()
        self._prepare_stats = {"chunk_count": count, **self._retriever.build_stats}
        self.prepare_stats = dict(self._prepare_stats)

    async def retrieve(self, case: dict[str, Any], spec: dict[str, Any]) -> RetrievalOutcome:
        retrieval = spec.get("retrieval") or {}
        top_k = int(retrieval.get("top_k") or 10)
        chunks, trace = await self._retriever.retrieve_with_trace(
            str(case.get("question") or ""), top_k
        )
        trace["retrieval"]["prepare"] = self._prepare_stats
        contexts = [chunk_to_context(chunk, rank) for rank, chunk in enumerate(chunks, start=1)]
        return RetrievalOutcome(
            contexts_by_source={"retrieved": contexts},
            retrieval_contexts=contexts,
            retrieval_applicable=True,
            context_source="retrieved",
            trace=trace,
        )


# ── ProductionKnowledge（真实 Milvus+PG+授权链路，隔离评测租户） ──


def _pct(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, round((len(sorted_values) - 1) * q)))
    return float(sorted_values[idx])


def _suffix_prefix_overlap(prev_text: str, next_text: str, limit: int = 300) -> int:
    a = prev_text[-limit:]
    b = next_text[:limit]
    max_k = min(len(a), len(b))
    for k in range(max_k, 0, -1):
        if a.endswith(b[:k]):
            return k
    return 0


def _chunk_quality_stats(plan: list[dict[str, Any]], *, max_tokens: int) -> dict[str, Any]:
    """切分/索引质量诊断(块级/结构/overlap/搜索文本开销/重复)。"""
    total = len(plan)
    if total == 0:
        return {"chunk_count": 0}
    tokens = sorted(float(item.get("token_count") or 0) for item in plan)
    chars = sorted(float(len(str(item.get("content") or ""))) for item in plan)
    search_chars = [len(str(item.get("search_text") or "")) for item in plan]
    content_chars_list = [len(str(item.get("content") or "")) for item in plan]
    overheads = [
        (s - c) / s if s > 0 else 0.0
        for s, c in zip(search_chars, content_chars_list, strict=True)
    ]
    chunk_types: dict[str, int] = {}
    hashes: dict[str, int] = {}
    for item in plan:
        ctype = str(item.get("chunk_type") or "unknown")
        chunk_types[ctype] = chunk_types.get(ctype, 0) + 1
        h = str(item.get("content_hash") or "")
        if not h:
            h = hashlib.sha1(str(item.get("content") or "").encode("utf-8")).hexdigest()[:16]
        hashes[h] = hashes.get(h, 0) + 1
    duplicate_chunks = sum(v - 1 for v in hashes.values() if v > 1)

    by_doc: dict[str, list[dict[str, Any]]] = {}
    for item in plan:
        by_doc.setdefault(str(item.get("doc_id") or ""), []).append(item)
    adjacent_pairs = 0
    overlap_pairs = 0
    overlap_total_chars = 0
    sentence_end_ok = 0
    non_last_chunks = 0
    sentence_end_re = re.compile(r"[.!?。！？;；]\s*$")
    for items in by_doc.values():
        items_sorted = sorted(items, key=lambda x: int(x.get("chunk_index") or 0))
        for i in range(len(items_sorted) - 1):
            prev_c = str(items_sorted[i].get("content") or "")
            next_c = str(items_sorted[i + 1].get("content") or "")
            adjacent_pairs += 1
            non_last_chunks += 1
            if sentence_end_re.search(prev_c.strip()):
                sentence_end_ok += 1
            ov = _suffix_prefix_overlap(prev_c, next_c, limit=300)
            if ov >= 20:
                overlap_pairs += 1
                overlap_total_chars += ov
    return {
        "chunk_count": total,
        "docs_with_chunks": len(by_doc),
        "avg_chunks_per_doc": round(total / len(by_doc), 3) if by_doc else 0.0,
        "max_chunks_per_doc": max((len(v) for v in by_doc.values()), default=0),
        "content_chars_avg": round(sum(chars) / total, 2),
        "content_chars_p50": round(_pct(chars, 0.5), 2),
        "content_chars_p95": round(_pct(chars, 0.95), 2),
        "content_chars_max": round(max(chars), 2),
        "content_tokens_avg": round(sum(tokens) / total, 2),
        "content_tokens_p50": round(_pct(tokens, 0.5), 2),
        "content_tokens_p95": round(_pct(tokens, 0.95), 2),
        "content_tokens_max": round(max(tokens), 2),
        "small_chunk_lt50_tokens_ratio": round(
            sum(1 for v in tokens if v < 50) / total, 4
        ),
        "small_chunk_lt50_chars_ratio": round(
            sum(1 for v in chars if v < 50) / total, 4
        ),
        "over_max_tokens_ratio": round(
            sum(1 for v in tokens if v > float(max_tokens)) / total, 4
        ),
        "search_text_overhead_ratio_mean": round(sum(overheads) / total, 4),
        "search_text_overhead_gt50_ratio": round(
            sum(1 for v in overheads if v > 0.5) / total, 4
        ),
        "title_included_ratio": round(
            sum(
                1
                for item in plan
                if str(item.get("title") or "")
                and str(item.get("search_text") or "").startswith(str(item.get("title") or ""))
            )
            / total,
            4,
        ),
        "section_path_present_ratio": round(
            sum(1 for item in plan if str(item.get("section_path") or "").strip()) / total, 4
        ),
        "chunk_type_distribution": dict(sorted(chunk_types.items())),
        "duplicate_content_ratio": round(duplicate_chunks / total, 4),
        "overlap_pair_ratio": round(overlap_pairs / adjacent_pairs, 4) if adjacent_pairs else 0.0,
        "overlap_mean_chars": round(overlap_total_chars / overlap_pairs, 2) if overlap_pairs else 0.0,
        "sentence_end_ratio_non_last": round(sentence_end_ok / non_last_chunks, 4)
        if non_last_chunks
        else 0.0,
    }


class ProductionKnowledgeTarget:
    kind = "production_knowledge"
    is_production = True
    retrieval_applicable = True
    context_source = "retrieved"

    def __init__(
        self,
        *,
        llm: LlmClient,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        knowledge_repo: KnowledgeBaseRepository,
        agent_repo: AgentRepository,
        store: KnowledgeChunkStore,
        corpus: list[dict[str, Any]],
        fixture: dict[str, Any],
        spec: dict[str, Any],
        dataset_slug: str,
        dataset_version: str,
        dataset_seed_hash: str,
    ) -> None:
        self._llm = llm
        self._settings = settings
        self._sf = session_factory
        self._knowledge_repo = knowledge_repo
        self._agent_repo = agent_repo
        self._corpus = corpus
        self._fixture = fixture
        self._spec = spec
        self._dataset_slug = dataset_slug
        self._dataset_version = dataset_version
        self._dataset_seed_hash = dataset_seed_hash
        index = spec.get("index") or {}
        retrieval = spec.get("retrieval") or {}
        self._chunk_size = int(index.get("chunk_size") or settings.chunk_size)
        self._chunk_overlap = int(index.get("chunk_overlap") or settings.chunk_overlap)
        self._chunker_version = str(index.get("chunker_version") or "splitter-v1")
        self._parser_version = str(index.get("parser_version") or "document-ir-v2")
        self._chunk_target_tokens = int(
            index["chunk_target_tokens"]
            if index.get("chunk_target_tokens") is not None
            else getattr(settings, "knowledge_chunk_target_tokens", 500)
        )
        self._chunk_max_tokens = int(
            index["chunk_max_tokens"]
            if index.get("chunk_max_tokens") is not None
            else getattr(settings, "knowledge_chunk_max_tokens", 800)
        )
        self._chunk_overlap_tokens = int(
            index["chunk_overlap_tokens"]
            if index.get("chunk_overlap_tokens") is not None
            else getattr(settings, "knowledge_chunk_overlap_tokens", 50)
        )
        self._include_title = bool(index.get("include_title", False))
        self._include_section_path = bool(index.get("include_section_path", False))
        self._index_version = str(index.get("index_version") or "v1").lower()
        self._bm25_analyzer = str(
            index.get("bm25_analyzer")
            or getattr(settings, "knowledge_bm25_analyzer", "english")
            or "english"
        )
        self._mode = str(retrieval.get("mode") or "dense").lower()
        if self._mode not in ("dense", "hybrid"):
            raise ValueError(f"production_knowledge 目标仅支持 dense/hybrid，收到 mode={self._mode}")
        if self._mode == "hybrid" and self._index_version != "v2":
            raise ValueError("production_knowledge hybrid 需要 index_version=v2（含 BM25 sparse 字段的集合）")
        self._collection = str(
            index.get("collection")
            or getattr(settings, "milvus_collection", "knowledge_base_chunks")
            or "knowledge_base_chunks"
        )
        if self._index_version == "v2":
            self._store = KnowledgeChunkStore(
                address=settings.milvus_address,
                token=settings.milvus_token,
                collection=self._collection,
                vector_size=int(settings.milvus_vector_size),
                schema_version=2,
                analyzer=self._bm25_analyzer,
            )
        else:
            self._store = store
        rerank_spec = dict(spec.get("rerank") or {})
        rerank_cfg = rerank_config_from_settings(settings, overrides=rerank_spec)
        self._rerank_config: RerankConfig | None = rerank_cfg if rerank_cfg.enabled else None
        self._reranker: Reranker | None = build_reranker(rerank_cfg) if rerank_cfg.enabled else None
        embed_model = str(getattr(llm, "embed_model", "") or "unknown")
        embed_dim = int(getattr(settings, "milvus_vector_size", 1024) or 1024)
        self._cache = EmbeddingCache(
            default_cache_dir(settings) / "embeddings.sqlite3",
            embed_model=embed_model,
            dim=embed_dim,
        )
        self._embed_model = embed_model
        self._embed_dim = embed_dim
        self._owner_user_id = 0
        self._kb_id = 0
        self._agent_id = 0
        self._prepare_stats: dict[str, Any] = {}
        self.prepare_stats: dict[str, Any] = {}
        self._chunk_stats: dict[str, Any] = {}

    async def _ensure_eval_owner(self, session: AsyncSession) -> int:
        row = await session.scalar(select(User).where(User.username == _EVAL_OWNER_USERNAME))
        if row is not None:
            return int(row.id)
        owner = User(
            username=_EVAL_OWNER_USERNAME,
            password_hash="!",  # 不可登录的占位 hash
            display_name="Eval Platform",
            role_code="eval",
            issuer=None,
            subject=None,
        )
        session.add(owner)
        await session.flush()
        return int(owner.id)

    def _index_fingerprint(self) -> str:
        payload: dict[str, Any] = {
            "dataset_seed_hash": self._dataset_seed_hash,
            "chunk_size": self._chunk_size,
            "chunk_overlap": self._chunk_overlap,
            "embedding_model": self._embed_model,
            "embedding_dim": self._embed_dim,
            "retrieval_mode": self._mode,
        }
        # 默认(旧)配置不追加字段,保持旧 dense 索引指纹可复用;启用优化时才切换新 KB
        if self._chunker_version != "splitter-v1":
            payload["chunker_version"] = self._chunker_version
        if self._include_title:
            payload["include_title"] = True
        if self._include_section_path:
            payload["include_section_path"] = True
        if self._index_version != "v1":
            payload["index_version"] = self._index_version
            payload["collection"] = self._collection
            payload["bm25_analyzer"] = self._bm25_analyzer
        if self._chunker_version == "splitter-v2":
            # 切分参数直接进入指纹: 不同 target/max/overlap 必须落在独立隔离 KB/索引
            payload["chunk_target_tokens"] = int(self._chunk_target_tokens)
            payload["chunk_max_tokens"] = int(self._chunk_max_tokens)
            payload["chunk_overlap_tokens"] = int(self._chunk_overlap_tokens)
            payload["parser_version"] = self._parser_version
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def _build_chunk_plan(self) -> list[dict[str, Any]]:
        opts = SplitOptions(chunk_size=self._chunk_size, chunk_overlap=self._chunk_overlap)
        v2_opts = StructuredSplitOptions(
            target_tokens=self._chunk_target_tokens,
            max_tokens=self._chunk_max_tokens,
            overlap_tokens=self._chunk_overlap_tokens,
            include_title=self._include_title,
            include_section_path=self._include_section_path,
        )
        plan: list[dict[str, Any]] = []
        for doc in self._corpus:
            doc_id = str(doc.get("id") or "").strip()
            title = str(doc.get("title") or "")
            text = str(doc.get("text") or "").strip()
            if not doc_id or not text:
                continue
            if self._chunker_version == "splitter-v2":
                doc_ir = parse_to_document(text.encode("utf-8"), f"{doc_id}.md", title=title)
                drafts = split_document(doc_ir, v2_opts)
                for piece_idx, draft in enumerate(drafts):
                    plan.append(
                        {
                            "doc_id": doc_id,
                            "title": title,
                            "doc_text": text,
                            "chunk_index": piece_idx,
                            "content": draft.content,
                            "search_text": draft.search_text,
                            "section_path": draft.section_path or None,
                            "chunk_type": draft.chunk_type,
                            "token_count": draft.token_count,
                            "content_hash": draft.content_hash,
                            "parser_version": str(doc_ir.meta.get("parser_version") or "document-ir-v2"),
                            "chunker_version": "splitter-v2",
                            "page_start": draft.page_start,
                            "page_end": draft.page_end,
                            "context_id": f"{doc_id}#{piece_idx}",
                        }
                    )
                continue
            pieces = split_text(text, opts)
            for piece_idx, piece in enumerate(pieces):
                search_text = build_search_text(
                    title,
                    "",
                    piece,
                    include_title=self._include_title,
                    include_section_path=False,
                    title_max_chars=0,
                )
                plan.append(
                    {
                        "doc_id": doc_id,
                        "title": title,
                        "doc_text": text,
                        "chunk_index": piece_idx,
                        "content": piece,
                        "search_text": search_text,
                        "section_path": None,
                        "chunk_type": "legacy",
                        "token_count": estimate_tokens(piece),
                        "content_hash": None,
                        "parser_version": "builtin-v1",
                        "chunker_version": "splitter-v1",
                        "page_start": None,
                        "page_end": None,
                        "context_id": f"{doc_id}#{piece_idx}",
                    }
                )
        return plan

    async def _ensure_tenant(
        self, *, kb_id: int | None, agent_id: int | None, owner_id: int, kb_name: str
    ) -> tuple[int, int]:
        # 查找/创建知识库
        bases = await self._knowledge_repo.list_bases(owner_id)
        kb = next((b for b in bases if str(b.name) == kb_name), None)
        if kb is None:
            kb = await self._knowledge_repo.create_base(
                owner_user_id=owner_id,
                name=kb_name,
                description=f"eval benchmark kb fingerprint={self._index_fingerprint()}",
            )
        kb_id = int(kb.id)
        # 查找/创建 Agent 并授权
        agents = await self._agent_repo.list_agents(owner_id)
        agent_name = f"__eval_agent__:{self._dataset_slug}"
        agent = next((a for a in agents if str(a.name) == agent_name and str(a.status) != "deleted"), None)
        if agent is None:
            agent = await self._agent_repo.create_agent(
                owner_user_id=owner_id,
                name=agent_name[:64],
                avatar=None,
                description=f"evaluation isolation agent for {self._dataset_slug}",
                instructions="",
                status="active",
            )
        agent_id = int(agent.id)
        await self._knowledge_repo.replace_agent_grants(
            owner_user_id=owner_id, agent_id=agent_id, kb_ids=[kb_id]
        )
        return kb_id, agent_id

    async def prepare(self) -> None:
        started = time.perf_counter()
        if not self._corpus:
            raise RuntimeError("production_knowledge 目标需要 corpus 语料")
        if self._index_version == "v2":
            # 新建/加载含 BM25 sparse 的 v2 集合(幂等;集合名来自 eval_spec.index.collection)
            await self._store.ensure_collection()
        plan = self._build_chunk_plan()
        total_chunks = len(plan)
        chunk_stats = _chunk_quality_stats(plan, max_tokens=self._chunk_max_tokens)
        self._chunk_stats = chunk_stats
        fp = self._index_fingerprint()
        kb_name = f"__eval__:{self._dataset_slug}:{self._dataset_version}:{fp}"
        async with self._sf() as session:
            owner_id = await self._ensure_eval_owner(session)
            await session.commit()
        kb_id, agent_id = await self._ensure_tenant(
            kb_id=None, agent_id=None, owner_id=owner_id, kb_name=kb_name
        )
        self._owner_user_id = owner_id
        self._kb_id = kb_id
        self._agent_id = agent_id

        existing_docs = await self._knowledge_repo.list_documents(kb_id)
        existing_chunks = await self._knowledge_repo.count_chunks(kb_id)
        reuse = len(existing_docs) == len({item["doc_id"] for item in plan}) and existing_chunks == total_chunks
        build_stats: dict[str, Any] = {
            "index_fingerprint": fp,
            "kb_id": kb_id,
            "agent_id": agent_id,
            "owner_user_id": owner_id,
            "chunks": total_chunks,
            "reused": reuse,
            "embedding_model": self._embed_model,
            "embedding_dim": self._embed_dim,
            "index_version": self._index_version,
            "collection": self._collection,
            "chunker_version": self._chunker_version,
            "parser_version": self._parser_version,
            "include_title": self._include_title,
            "include_section_path": self._include_section_path,
            "bm25_analyzer": self._bm25_analyzer,
            "chunk_target_tokens": self._chunk_target_tokens,
            "chunk_max_tokens": self._chunk_max_tokens,
            "chunk_overlap_tokens": self._chunk_overlap_tokens,
            "chunk_stats": chunk_stats,
        }
        if reuse:
            build_stats["build_ms"] = int((time.perf_counter() - started) * 1000)
            self._prepare_stats = build_stats
            self.prepare_stats = dict(build_stats)
            return

        # 清场重建隔离评测 KB 的 PG 分片/文档与 Milvus 向量
        await self._store.delete_by_kb(kb_id)
        async with self._sf() as session:
            await session.execute(delete(KnowledgeBaseChunk).where(KnowledgeBaseChunk.kb_id == kb_id))
            await session.execute(delete(KnowledgeBaseDocument).where(KnowledgeBaseDocument.kb_id == kb_id))
            await session.commit()

        # 计算/复用 embedding（与沙盒共用 SQLite 缓存;输入为 search_text,默认即正文）
        cache_stats: dict[str, Any] = {"hits": 0, "misses": 0, "tokens": 0, "embed_ms": 0, "calls": 0}
        embed_client = CachedEmbeddingClient(self._llm, cache=self._cache, stats=cache_stats)
        texts = [str(item.get("search_text") or item["content"]) for item in plan]
        batch_size = 10
        batches = [texts[i : i + batch_size] for i in range(0, len(texts), batch_size)]
        semaphore = asyncio.Semaphore(max(1, int(getattr(self._settings, "eval_embed_concurrency", 8) or 8)))

        async def _embed_batch(batch: list[str]) -> list[list[float]]:
            async with semaphore:
                return await embed_client.embed(batch)

        t_embed = time.perf_counter()
        batch_vectors = await asyncio.gather(*(_embed_batch(batch) for batch in batches))
        vectors = [vector for batch in batch_vectors for vector in batch]
        if len(vectors) != len(plan):
            raise RuntimeError(f"生产索引 embedding 数量不一致: expected={len(plan)} actual={len(vectors)}")
        embed_build_ms = int((time.perf_counter() - t_embed) * 1000)
        build_stats["cache"] = {
            "hits": int(cache_stats.get("hits", 0)),
            "misses": int(cache_stats.get("misses", 0)),
            "tokens": int(cache_stats.get("tokens", 0)),
            "embed_ms": int(cache_stats.get("embed_ms", 0)),
            "calls": int(cache_stats.get("calls", 0)),
        }
        build_stats["embed_total_ms"] = embed_build_ms

        # 写 PG 文档与分片（批量事务；doc_id 映射到 knowledge_base_chunks.doc_id）
        doc_id_by_corpus_id: dict[str, int] = {}
        chunks_by_doc_id: dict[str, list[dict[str, Any]]] = {}
        for item in plan:
            chunks_by_doc_id.setdefault(item["doc_id"], []).append(item)
        docs_payload = []
        for doc_id, items in chunks_by_doc_id.items():
            docs_payload.append(
                {
                    "doc_id": doc_id,
                    "title": items[0]["title"] or doc_id,
                    "size_bytes": len(items[0]["doc_text"].encode("utf-8")),
                    "chunk_count": len(items),
                }
            )
        t_pg = time.perf_counter()
        async with self._sf() as session:
            for idx in range(0, len(docs_payload), 300):
                batch = docs_payload[idx : idx + 300]
                rows = [
                    KnowledgeBaseDocument(
                        kb_id=kb_id,
                        filename=str(item["title"])[:255],
                        mime_type="text/plain",
                        size_bytes=int(item["size_bytes"]),
                        object_key=f"eval://{self._dataset_slug}/{item['doc_id']}",
                        status="ready",
                        error_msg=None,
                        chunk_count=int(item["chunk_count"]),
                    )
                    for item in batch
                ]
                session.add_all(rows)
                await session.flush()
                for item, row in zip(batch, rows, strict=True):
                    doc_id_by_corpus_id[item["doc_id"]] = int(row.id)
            await session.commit()

        # 写 chunks + 收集向量点(含结构/富化元数据与 v2 BM25 文本)
        chunk_rows_payload: list[dict[str, Any]] = []
        for item, vector in zip(plan, vectors, strict=True):
            source_id = doc_id_by_corpus_id[item["doc_id"]]
            chunk_rows_payload.append(
                {
                    "kb_id": kb_id,
                    "source_type": "doc",
                    "source_id": source_id,
                    "chunk_index": int(item["chunk_index"]),
                    "content": str(item["content"]),
                    "search_text": str(item.get("search_text") or item["content"]),
                    "title": str(item["title"])[:255] if item["title"] else None,
                    "section_path": item.get("section_path"),
                    "chunk_type": item.get("chunk_type"),
                    "token_count": int(item.get("token_count") or estimate_tokens(str(item["content"]))),
                    "content_hash": item.get("content_hash"),
                    "parser_version": item.get("parser_version"),
                    "chunker_version": item.get("chunker_version"),
                    "vector_id": str(uuid.uuid4()),
                    "doc_id": str(item["doc_id"]),
                    "_vector": vector,
                }
            )
        points: list[KnowledgePoint] = []
        async with self._sf() as session:
            for idx in range(0, len(chunk_rows_payload), 400):
                batch = chunk_rows_payload[idx : idx + 400]
                chunk_rows = [
                    KnowledgeBaseChunk(
                        kb_id=int(item["kb_id"]),
                        source_type=str(item["source_type"]),
                        source_id=int(item["source_id"]),
                        chunk_index=int(item["chunk_index"]),
                        content=str(item["content"]),
                        search_text=str(item["search_text"]),
                        title=item["title"],
                        section_path=item["section_path"],
                        chunk_type=item["chunk_type"],
                        token_count=int(item["token_count"]),
                        content_hash=item["content_hash"],
                        parser_version=item["parser_version"],
                        chunker_version=item["chunker_version"],
                        vector_id=str(item["vector_id"]),
                        doc_id=str(item["doc_id"]),
                    )
                    for item in batch
                ]
                session.add_all(chunk_rows)
                await session.flush()
                for item, chunk_row in zip(batch, chunk_rows, strict=True):
                    points.append(
                        KnowledgePoint(
                            id=str(item["vector_id"]),
                            vector=item["_vector"],
                            owner_user_id=owner_id,
                            kb_id=kb_id,
                            chunk_id=int(chunk_row.id),
                            chunk_index=int(item["chunk_index"]),
                            text=str(item["search_text"]),
                        )
                    )
                await session.commit()
        t_mv = time.perf_counter()
        for idx in range(0, len(points), 256):
            await self._store.upsert_chunks(points[idx : idx + 256])
        build_stats["pg_ms"] = int((t_mv - t_pg) * 1000)
        build_stats["milvus_ms"] = int((time.perf_counter() - t_mv) * 1000)
        build_stats["build_ms"] = int((time.perf_counter() - started) * 1000)
        logger.info(
            "评测隔离生产索引就绪 kb=%s agent=%s chunks=%d fp=%s reuse=%s index=%s collection=%s",
            kb_id,
            agent_id,
            total_chunks,
            fp,
            reuse,
            self._index_version,
            self._collection,
        )
        self._prepare_stats = build_stats
        self.prepare_stats = dict(build_stats)

    async def retrieve(self, case: dict[str, Any], spec: dict[str, Any]) -> RetrievalOutcome:
        retrieval = spec.get("retrieval") or {}
        options_cfg = spec.get("options") or {}
        query_cfg = spec.get("query") or {}
        post_cfg = spec.get("postprocess") or {}
        top_k = int(retrieval.get("top_k") or 10)
        expand_context = bool(options_cfg.get("expand_context", False))
        query_stats: dict[str, Any] = {"hits": 0, "misses": 0, "tokens": 0, "embed_ms": 0, "calls": 0}
        cached_llm = CachedEmbeddingClient(self._llm, cache=self._cache, stats=query_stats)
        retriever = KnowledgeRetriever(
            repo=self._knowledge_repo,
            llm=cached_llm,  # type: ignore[arg-type]
            store=self._store,
            settings=self._settings,
            reranker=self._reranker,
        )
        candidate_k = int(retrieval.get("candidate_k") or 0)
        rerank_enabled = bool(self._rerank_config and self._rerank_config.enabled)
        if (
            "candidate_k" not in options_cfg
            and self._mode == "dense"
            and not rerank_enabled
            and int(retrieval.get("max_chunks_per_doc") or 0) == 0
            and not expand_context
        ):
            # 旧 dense 生产链路:保持 candidate=top_k 行为
            candidate_k = 0
        if self._mode == "hybrid" and candidate_k <= 0:
            candidate_k = 20
        retrieval_options = RetrievalOptions(
            mode=self._mode,
            candidate_k=candidate_k,
            rrf_k=int(retrieval.get("rrf_k") or 60),
            dense_weight=float(retrieval.get("dense_weight", 1.0) or 1.0),
            bm25_weight=float(retrieval.get("bm25_weight", 1.0) or 1.0),
            fusion=str(retrieval.get("fusion") or "rrf"),
            max_chunks_per_doc=int(
                retrieval.get("max_chunks_per_doc")
                or post_cfg.get("max_chunks_per_doc")
                or 0
            ),
            adjacent_expand=int(
                retrieval.get("adjacent_expand") or post_cfg.get("adjacent_expand") or 0
            ),
            mmr_enabled=bool(
                retrieval.get("mmr_enabled", post_cfg.get("mmr_enabled", False))
            ),
            rerank=self._rerank_config if rerank_enabled else None,
            query_rewrite_mode=str(
                query_cfg.get("rewrite_mode") or options_cfg.get("query_rewrite_mode") or "off"
            ),
            query_type_routing=bool(
                retrieval.get("query_type_routing", query_cfg.get("query_type_routing", False))
            ),
            route_bm25_boost=float(
                retrieval.get("route_bm25_boost")
                or query_cfg.get("route_bm25_boost")
                or 1.5
            ),
            packing_enabled=bool(
                post_cfg.get("packing_enabled", options_cfg.get("packing_enabled", False))
            ),
            packing_max_chars=int(
                post_cfg.get("packing_max_chars") or options_cfg.get("packing_max_chars") or 0
            ),
            per_doc_max_chars=int(
                post_cfg.get("per_doc_max_chars") or options_cfg.get("per_doc_max_chars") or 1200
            ),
            legacy_expand=expand_context,
        )
        raw_trace: dict[str, Any] = {}
        t0 = time.perf_counter()
        chunks = await retriever.retrieve_for_agent(
            self._agent_id,
            self._owner_user_id,
            str(case.get("question") or ""),
            top_k,
            expand_context=expand_context,
            trace_out=raw_trace,
            options=retrieval_options,
            include_query_text=True,
        )
        total_ms = int((time.perf_counter() - t0) * 1000)
        contexts = [chunk_to_context(chunk, rank) for rank, chunk in enumerate(chunks, start=1)]
        candidate_docs = list(raw_trace.get("candidate_doc_ids") or [])
        if not candidate_docs:
            candidate_docs = list(
                dict.fromkeys(ctx.get("doc_id") for ctx in contexts if ctx.get("doc_id"))
            )
        trace = {
            "eval_target": "production_knowledge",
            "is_production": True,
            "retrieval_applicable": True,
            "context_source": "retrieved",
            "retrieval": {
                "mode": self._mode,
                "embedding_model": self._embed_model,
                "embedding_dim": self._embed_dim,
                "chunk_size": self._chunk_size,
                "chunk_overlap": self._chunk_overlap,
                "chunk_target_tokens": self._chunk_target_tokens,
                "chunk_max_tokens": self._chunk_max_tokens,
                "chunk_overlap_tokens": self._chunk_overlap_tokens,
                "chunker_version": self._chunker_version,
                "parser_version": self._parser_version,
                "include_title": self._include_title,
                "include_section_path": self._include_section_path,
                "index_version": self._index_version,
                "collection": self._collection,
                "bm25_analyzer": self._bm25_analyzer,
                "corpus_docs": len(self._corpus),
                "chunks": self._prepare_stats.get("chunks", 0),
                "top_k": top_k,
                "candidate_k": int(raw_trace.get("candidate_k") or candidate_k or top_k),
                "expand_context": expand_context,
                "prepare": self._prepare_stats,
                "query_embed": query_stats,
                "productions": raw_trace,
                "timings_ms": {"retrieve_total": total_ms, **(raw_trace.get("timings_ms") or {})},
            },
            "query_processing": raw_trace.get("query_processing") or {},
            "rerank": raw_trace.get("rerank") or {"used": False, "fallback": False},
            "packing": raw_trace.get("packing") or {},
            "postprocess": raw_trace.get("postprocess") or {},
            "candidate_doc_ids": candidate_docs,
            "candidate_context_ids": list(raw_trace.get("candidate_context_ids") or []),
            "candidate_chunk_ids": list(raw_trace.get("candidate_chunk_ids") or []),
            "candidate_count": int(raw_trace.get("candidate_count") or 0),
            "pre_rerank_top10": list(raw_trace.get("pre_rerank_top10") or []),
            "rerank_input_count": int(raw_trace.get("rerank_input_count") or 0),
            "rerank_scored_count": int(raw_trace.get("rerank_scored_count") or 0),
            "tenant": {
                "owner_user_id": self._owner_user_id,
                "agent_id": self._agent_id,
                "kb_id": self._kb_id,
            },
        }
        return RetrievalOutcome(
            contexts_by_source={"retrieved": contexts},
            retrieval_contexts=contexts,
            retrieval_applicable=True,
            context_source="retrieved",
            trace=trace,
        )


# ── ProductionMemory（真实 GroupMemoryRetriever / L5；需预先存在 seeded scope） ──


class ProductionMemoryTarget:
    kind = "production_memory"
    is_production = True
    retrieval_applicable = True
    context_source = "retrieved"

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LlmClient,
        vector_store: Any | None,
        spec: dict[str, Any],
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._vector_store = vector_store
        self._spec = spec
        self._store = GroupMemoryStore(session_factory)
        options = spec.get("options") or {}
        memory_cfg = options.get("memory_scope") or options.get("memory") or {}
        self._agent_id = int(memory_cfg.get("agent_id") or 0)
        self._group_id = int(memory_cfg.get("group_id") or 0)
        self._conversation_id = str(memory_cfg.get("conversation_id") or "")
        self._retriever = GroupMemoryRetriever(
            store=self._store,
            settings=settings,
            llm=llm,
            vector_store=vector_store,
        )
        self.prepare_stats: dict[str, Any] = {}

    async def prepare(self) -> None:
        if not (self._agent_id and self._group_id and self._conversation_id):
            raise ValueError(
                "production_memory 目标需要在 run options.memory_scope 指定 agent_id/group_id/conversation_id"
            )

    async def retrieve(self, case: dict[str, Any], spec: dict[str, Any]) -> RetrievalOutcome:
        raw_trace: dict[str, Any] = {}
        t0 = time.perf_counter()
        # 透传真实 L5 召回；返回 evidence_lines/cited/counts/degraded/deep_search
        l5 = await self._retriever.retrieve(
            agent_id=self._agent_id,
            group_id=self._group_id,
            conversation_id=self._conversation_id,
            query=str(case.get("question") or ""),
        )
        total_ms = int((time.perf_counter() - t0) * 1000)
        evidence_lines = list(l5.get("evidence_lines") or [])
        cited = list(l5.get("cited_sources") or [])
        contexts: list[dict[str, Any]] = []
        for idx, line in enumerate(evidence_lines, start=1):
            cited_item = cited[idx - 1] if idx - 1 < len(cited) else {}
            layer = str(cited_item.get("layer") or "memory")
            ref_id = str(cited_item.get("id") or idx)
            contexts.append(
                {
                    "chunk_id": idx,
                    "chunk_index": idx - 1,
                    "title": f"L5:{layer}",
                    "content": line,
                    "score": None,
                    "source_type": "memory_evidence",
                    "source_id": 0,
                    "kb_id": 0,
                    "kb_name": "group_memory",
                    "doc_id": f"{layer}:{ref_id}",
                    "context_id": f"seq:{cited_item.get('seq_from')}..{cited_item.get('seq_to')}",
                    "rank": idx,
                }
            )
        raw_trace.update(
            {
                "l5_counts": l5.get("counts") or {},
                "l5_cited": len(cited),
                "l5_degraded_channels": l5.get("degraded_channels") or [],
                "l5_deep_search_triggered": bool(l5.get("deep_search_triggered")),
                "l5_deep_search_scanned_chunks": int(l5.get("deep_search_scanned_chunks", 0) or 0),
                "timings_ms": {"l5_total": total_ms},
            }
        )
        trace = {
            "eval_target": "production_memory",
            "is_production": True,
            "retrieval_applicable": True,
            "context_source": "retrieved",
            "retrieval": {
                "mode": "l5_memory",
                "prepare": {"agent_id": self._agent_id, "group_id": self._group_id, "conversation_id": self._conversation_id},
                "l5": raw_trace,
                "timings_ms": {"retrieve_total": total_ms},
            },
            "candidate_doc_ids": [str(ctx.get("doc_id")) for ctx in contexts if ctx.get("doc_id")],
        }
        return RetrievalOutcome(
            contexts_by_source={"retrieved": contexts},
            retrieval_contexts=contexts,
            retrieval_applicable=True,
            context_source="retrieved",
            trace=trace,
        )


# ── 目标工厂 ──


def resolve_adapter(requested: str, task: str, dataset: dict[str, Any], cases: list[dict[str, Any]]) -> str:
    adapter = str(requested or "").strip()
    if not adapter:
        if task == "retrieval":
            return "sandbox_baseline"
        if task == "prompt_behavior":
            return "fixed_prompt"
        # rag 自动推导
        if cases and all(case.get("retrieved_contexts") is not None for case in cases):
            return "fixed_prompt"
        if dataset.get("corpus"):
            return "sandbox_baseline"
        return "fixed_prompt"
    if adapter == "end_to_end":
        # end_to_end 是 rag 的别名；解析为底层检索目标 + 生成阶段
        if task != "rag":
            raise ValueError("adapter=end_to_end 仅适用于 task=rag")
        return "end_to_end"
    allowed = {"fixed_prompt", "sandbox_baseline", "production_knowledge", "production_memory"}
    if adapter not in allowed:
        raise ValueError(f"未知评测 adapter: {adapter!r}")
    if task == "retrieval" and adapter == "fixed_prompt":
        raise ValueError("task=retrieval 不能使用 fixed_prompt（固定上下文不评检索）")
    if task == "prompt_behavior" and adapter != "fixed_prompt":
        raise ValueError("task=prompt_behavior 只能使用 fixed_prompt")
    return adapter


def build_target(
    *,
    adapter: str,
    settings: Settings,
    llm: LlmClient,
    fixture: dict[str, Any],
    corpus: list[dict[str, Any]],
    spec: dict[str, Any],
    dataset_slug: str,
    dataset_version: str,
    dataset_seed_hash: str,
    session_factory: async_sessionmaker[AsyncSession] | Any,
    knowledge_repo: KnowledgeBaseRepository | Any,
    agent_repo: AgentRepository | Any,
    knowledge_store: KnowledgeChunkStore | Any,
    group_vector_store: Any | None = None,
) -> Any:
    if adapter == "fixed_prompt":
        corpus_lookup = {str(doc["id"]): doc for doc in corpus if doc.get("id")}
        return FixedPromptTarget(settings=settings, corpus_lookup=corpus_lookup)
    if adapter == "sandbox_baseline":
        return SandboxExactTarget(
            llm=llm, settings=settings, fixture=fixture, corpus=corpus, spec=spec
        )
    if adapter == "production_knowledge":
        return ProductionKnowledgeTarget(
            llm=llm,
            settings=settings,
            session_factory=session_factory,
            knowledge_repo=knowledge_repo,
            agent_repo=agent_repo,
            store=knowledge_store,
            corpus=corpus,
            fixture=fixture,
            spec=spec,
            dataset_slug=dataset_slug,
            dataset_version=dataset_version,
            dataset_seed_hash=dataset_seed_hash,
        )
    if adapter == "production_memory":
        return ProductionMemoryTarget(
            settings=settings,
            session_factory=session_factory,
            llm=llm,
            vector_store=group_vector_store,
            spec=spec,
        )
    if adapter == "end_to_end":
        inner = str((spec.get("options") or {}).get("retrieval_adapter") or "sandbox_baseline")
        target = build_target(
            adapter=inner,
            settings=settings,
            llm=llm,
            fixture=fixture,
            corpus=corpus,
            spec=spec,
            dataset_slug=dataset_slug,
            dataset_version=dataset_version,
            dataset_seed_hash=dataset_seed_hash,
            session_factory=session_factory,
            knowledge_repo=knowledge_repo,
            agent_repo=agent_repo,
            knowledge_store=knowledge_store,
            group_vector_store=group_vector_store,
        )
        return target
    raise ValueError(f"未实现 adapter: {adapter}")


# ── RAG / prompt_behavior 消息构建（使用生产 build_messages，但不含自动 harness 注入） ──


def build_case_messages(
    *,
    case: dict[str, Any],
    instructions: str,
    contexts: list[dict[str, Any]],
    settings: Settings,
    prompt_materials: dict[str, Any] | None = None,
) -> tuple[list[ChatCompletionMessageParam], dict[str, Any]]:
    materials = prompt_materials or {}
    history = list(case.get("history") or [])
    messages = _history_messages(history)
    current_id = len(messages) + 1
    question = str(case.get("question") or "")
    messages.append(
        {
            "id": current_id,
            "seq": current_id,
            "senderId": 1,
            "content": question,
            "type": "text",
        }
    )
    knowledge_chunks = [context_to_chunk(ctx, idx) for idx, ctx in enumerate(contexts)]
    built = build_messages(
        messages,
        asker_id=1,
        instructions=instructions,
        knowledge=knowledge_chunks,
        bot_id=2,
        group_name="评测群",
        member_names={1: "提问者", 2: "群助手"},
        current_message=question,
        current_message_id=current_id,
        current_max_chars=int(getattr(settings, "group_agent_current_max_chars", 3000)),
        current_middle_max_chars=int(getattr(settings, "group_agent_current_middle_max_chars", 1200)),
        current_middle_block_max_chars=int(
            getattr(settings, "group_agent_current_middle_block_max_chars", 400)
        ),
        history_max_messages=int(getattr(settings, "group_agent_history_max_messages", 12)),
        history_max_chars=int(getattr(settings, "group_agent_history_max_chars", 3200)),
        history_message_max_chars=int(
            getattr(settings, "group_agent_history_message_max_chars", 300)
        ),
        knowledge_max_chars=int(getattr(settings, "group_agent_knowledge_max_chars", 3000)),
        knowledge_chunk_max_chars=int(
            getattr(settings, "group_agent_knowledge_chunk_max_chars", 1200)
        ),
        summary_text=materials.get("summary_text") or None,
        summary_max_chars=int(getattr(settings, "group_agent_summary_max_chars", 800)),
        memory_items=materials.get("memory_items"),
        memory_max_chars=int(getattr(settings, "group_agent_memory_max_chars", 600)),
        memory_max_items=int(getattr(settings, "group_agent_memory_max_items", 8)),
        memory_item_max_chars=int(
            getattr(settings, "group_agent_memory_max_chars_per_item", 200)
        ),
        memory_evidence=materials.get("memory_evidence") or (),
        evidence_max_chars=int(getattr(settings, "l5_evidence_max_chars", 2000)),
        evidence_max_items=int(getattr(settings, "l5_evidence_max_items", 12)),
        prompt_max_tokens=int(getattr(settings, "group_agent_prompt_max_tokens", 16000)),
        reserve_output_tokens=int(getattr(settings, "group_agent_reserve_output_tokens", 512)),
    )
    return built, {"harness_context_count": len(contexts)}
