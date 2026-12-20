"""知识库授权检索唯一出口:查询理解 → 多路召回 → 融合/精排 → 后处理/打包 → PG 回查.

权限不变量:
- retrieve(owner, kb_ids, ...) 先用 owner 过滤候选 kb_ids(丢弃不存在/非本人 KB),
  再调用 store.search_authorized / search_authorized_sparse(写死 Milvus filter),
  PG 回查同样限制 kb_id in allowed 并再次校验命中 owner;
- retrieve_for_agent 从 agent_knowledge_grants 解析授权集合(同 owner + permission=query),
  未授权返回空,绝不访问 Milvus;
- AgentResponder / 知识库对话 / 评测真实 Agent 目标全部复用本出口.

261219 优化方向 11 统一端到端流程:
查询规范化/改写(L0/L1) → 查询 embedding → dense/hybrid 候选召回(同 filter) →
加权 RRF / 文档级融合 → PG hydrate + 归属校验 → Rerank(top_n, 超时 fail-open) →
相邻扩展/去重/文档聚合(每文档最多 N chunk)/预算打包 → 返回 kept chunks 与 trace。
默认配置(dense、无 rerank、candidate_k=0、max_chunks_per_doc=0)保持旧行为。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agent_core.llm import LlmClient

from rag_server.modules.knowledge.packer import PackerOptions, pack_chunks
from rag_server.modules.knowledge.query_processor import ProcessedQuery, aprocess_query
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.rerank import (
    RerankConfig,
    Reranker,
    RerankItem,
    RerankQuotaError,
    build_reranker,
    rerank_config_from_settings,
)
from rag_server.modules.knowledge.store import KnowledgeChunkStore, KnowledgeHit
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.knowledge.retriever")


def _lexical_terms(text: str) -> set[str]:
    """检索扩展用的轻量词项: 英文/数字词(按非字母数字切分,含下划线拆分) + CJK 2-gram。"""
    low = str(text or "").lower()
    terms: set[str] = set()
    for match in re.findall(r"[a-z0-9]+", low):
        if len(match) >= 2:
            terms.add(match)
    for run in re.findall(r"[\u4e00-\u9fff]+", low):
        for i in range(len(run) - 1):
            terms.add(run[i : i + 2])
    return terms


def _lexical_overlap(query_terms: set[str], content: str, title: str) -> int:
    """标题词命中权重 4、正文命中权重 1;命中标题的插件官方文档优先于教程/示例分片。"""
    if not query_terms:
        return 0
    title_terms = _lexical_terms(title)
    content_terms = _lexical_terms(content)
    return 4 * len(query_terms & title_terms) + len(query_terms & content_terms)


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    chunk_index: int
    content: str
    score: float
    source_type: str
    source_id: int
    title: str
    kb_id: int
    kb_name: str
    # 评测用稳定标识: 沙盒 corpus 文档 ID 与切片上下文 ID(doc_id#chunk_idx); 真实知识库可留空
    doc_id: str = ""
    context_id: str = ""
    section_path: str = ""
    chunk_type: str = ""
    rerank_score: float | None = None


@dataclass
class RetrievalOptions:
    """单次检索的可选配置;默认值=旧 dense 行为。"""

    mode: str = "dense"
    candidate_k: int = 0
    rrf_k: int = 60
    dense_weight: float = 1.0
    bm25_weight: float = 1.0
    fusion: str = "rrf"  # rrf | doc_rrf
    max_chunks_per_doc: int = 0
    adjacent_expand: int = 0
    mmr_enabled: bool = False
    rerank: RerankConfig | None = None
    query_rewrite_mode: str | None = None
    query_type_routing: bool = False
    route_bm25_boost: float = 1.5
    packing_enabled: bool = False
    packing_max_chars: int = 0
    per_doc_max_chars: int = 1200
    legacy_expand: bool = False

    def to_trace(self) -> dict[str, Any]:
        rerank_cfg = self.rerank.to_spec() if self.rerank is not None else {"enabled": False}
        return {
            "mode": self.mode,
            "candidate_k": int(self.candidate_k),
            "rrf_k": int(self.rrf_k),
            "dense_weight": float(self.dense_weight),
            "bm25_weight": float(self.bm25_weight),
            "fusion": self.fusion,
            "max_chunks_per_doc": int(self.max_chunks_per_doc),
            "adjacent_expand": int(self.adjacent_expand),
            "mmr_enabled": bool(self.mmr_enabled),
            "rerank": rerank_cfg,
            "query_rewrite_mode": self.query_rewrite_mode,
            "query_type_routing": bool(self.query_type_routing),
            "packing_enabled": bool(self.packing_enabled),
            "packing_max_chars": int(self.packing_max_chars),
        }


@dataclass
class _Candidate:
    hit: KnowledgeHit
    row: Any
    doc_id: str
    route: str = "dense"
    fused_score: float = 0.0
    dense_rank: int | None = None
    bm25_rank: int | None = None


class KnowledgeRetriever:
    def __init__(
        self,
        *,
        repo: KnowledgeBaseRepository,
        llm: LlmClient,
        store: KnowledgeChunkStore,
        settings: Settings | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._store = store
        self._settings = settings
        self._reranker = reranker
        if self._reranker is None and settings is not None and bool(
            getattr(settings, "knowledge_rerank_enabled", False)
        ):
            self._reranker = build_reranker(rerank_config_from_settings(settings))

    def _options_from_settings(self, expand_context: bool) -> RetrievalOptions:
        s = self._settings
        if s is None:
            return RetrievalOptions(legacy_expand=bool(expand_context))
        rerank_cfg = rerank_config_from_settings(s)
        rerank_cfg = RerankConfig(**{**rerank_cfg.__dict__, "enabled": bool(getattr(s, "knowledge_rerank_enabled", False))})
        return RetrievalOptions(
            mode=str(getattr(s, "knowledge_retrieval_mode", "dense") or "dense"),
            candidate_k=int(getattr(s, "knowledge_candidate_k", 0) or 0),
            rrf_k=int(getattr(s, "knowledge_rrf_k", 60) or 60),
            dense_weight=float(getattr(s, "knowledge_dense_weight", 1.0) or 1.0),
            bm25_weight=float(getattr(s, "knowledge_bm25_weight", 1.0) or 1.0),
            fusion=str(getattr(s, "knowledge_fusion", "rrf") or "rrf"),
            max_chunks_per_doc=int(getattr(s, "knowledge_max_chunks_per_doc", 0) or 0),
            mmr_enabled=bool(getattr(s, "knowledge_mmr_enabled", False)),
            rerank=rerank_cfg if rerank_cfg.enabled else None,
            query_rewrite_mode=str(getattr(s, "knowledge_query_rewrite_mode", "off") or "off"),
            query_type_routing=bool(getattr(s, "knowledge_query_type_routing", False)),
            route_bm25_boost=float(getattr(s, "knowledge_query_route_bm25_boost", 1.5) or 1.5),
            packing_enabled=bool(getattr(s, "knowledge_packing_enabled", False)),
            packing_max_chars=int(getattr(s, "knowledge_packing_max_chars", 0) or 0),
            per_doc_max_chars=int(getattr(s, "knowledge_packing_per_doc_max_chars", 1200) or 1200),
            legacy_expand=bool(expand_context),
        )

    # 【RAG-38】在已验证的知识库范围内做一次授权检索并回查 PG 正文与来源标题。
    #
    # 【执行流程】空 query/无 kb 返回空 → 用 owner 过滤候选 kb_ids → 查询处理(规范化/可选改写/类型路由) →
    # embed 查询向量 → dense(及 hybrid 时 BM25 sparse) 同 filter 召回 → PG 回查并二次校验归属 →
    # 加权 RRF/文档级融合 → 可选 rerank(超时 fail-open) → 相邻扩展/去重/文档聚合/预算打包 → 返回 top_k。
    async def retrieve(
        self,
        owner_user_id: int,
        kb_ids: Sequence[int],
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
        trace_out: dict[str, Any] | None = None,
        options: RetrievalOptions | None = None,
        history: Sequence[dict[str, Any]] | None = None,
        include_query_text: bool = False,
    ) -> list[RetrievedChunk]:
        """在当前用户自己的知识库范围内检索;非本人/未授权 KB 自动被过滤.

        expand_context=True 保留旧相邻分片扩展(+词面重排)行为;新链路通过 options
        开启 hybrid/rerank/文档聚合/预算打包。trace_out 非空时原地写入诊断(不含正文)。
        """
        original_query = str(query or "")
        opts = options if options is not None else self._options_from_settings(expand_context)
        text = original_query.strip()
        trace = trace_out if trace_out is not None else {}
        t_start = time.perf_counter()
        if top_k <= 0 or not kb_ids or (not text and not (history and opts.query_rewrite_mode == "llm")):
            trace["timings_ms"] = {"total": int((time.perf_counter() - t_start) * 1000)}
            trace["candidates"] = 0
            trace["hydrated"] = 0
            return []

        # 0) 查询理解(保留原 query 作为回退;默认 settings 模式=rule)
        t_rewrite = time.perf_counter()
        rewrite_mode = (
            opts.query_rewrite_mode
            if opts.query_rewrite_mode is not None
            else "off"
        )
        processed: ProcessedQuery = await aprocess_query(
            text,
            history=history,
            mode=rewrite_mode,
            llm=self._llm if rewrite_mode == "llm" else None,
            timeout_ms=int(getattr(self._settings, "knowledge_query_rewrite_timeout_ms", 1500) or 1500),
            max_chars=int(getattr(self._settings, "knowledge_query_rewrite_max_chars", 300) or 300),
            history_turns=int(getattr(self._settings, "knowledge_query_rewrite_history_turns", 4) or 4),
            cache_ttl_s=int(getattr(self._settings, "knowledge_query_rewrite_cache_ttl_s", 3600) or 3600),
            llm_model=str(getattr(self._settings, "knowledge_query_rewrite_model", "") or ""),
            temperature=float(
                getattr(self._settings, "knowledge_query_rewrite_temperature", 0.0)
                if getattr(self._settings, "knowledge_query_rewrite_temperature", 0.0) is not None
                else 0.0
            ),
            max_tokens=int(getattr(self._settings, "knowledge_query_rewrite_max_tokens", 512) or 512),
            disable_thinking=bool(
                getattr(self._settings, "knowledge_query_rewrite_disable_thinking", True)
            ),
        )
        retrieval_query = processed.retrieval_query.strip() or text
        rewrite_ms = int((time.perf_counter() - t_rewrite) * 1000)
        trace["query_processing"] = processed.to_trace(include_text=include_query_text)
        if not retrieval_query:
            trace["timings_ms"] = {"rewrite": rewrite_ms, "total": int((time.perf_counter() - t_start) * 1000)}
            trace["candidates"] = 0
            trace["hydrated"] = 0
            return []

        # 1) 授权解析(最先做;未授权不访问 Milvus/LLM)
        allowed = await self._repo.list_owned_kb_ids(owner_user_id, kb_ids)
        trace["auth"] = {"owner_user_id": int(owner_user_id), "kb_ids": list(allowed), "authorized_kb_ids": list(allowed)}
        if not allowed:
            trace["timings_ms"] = {
                "rewrite": rewrite_ms,
                "total": int((time.perf_counter() - t_start) * 1000),
            }
            trace["candidates"] = 0
            trace["hydrated"] = 0
            return []

        mode = str(opts.mode or "dense").lower()
        if mode not in ("dense", "hybrid"):
            mode = "dense"
        candidate_k = int(opts.candidate_k or 0)
        if mode == "hybrid":
            dense_limit = max(int(top_k), candidate_k or 20)
            sparse_limit = max(int(top_k), candidate_k or 20)
        else:
            dense_limit = max(int(top_k), candidate_k) if candidate_k > 0 else int(top_k)
            sparse_limit = 0

        # 2) 查询向量化
        t_embed = time.perf_counter()
        embed_out = self._llm.embed([retrieval_query])
        embed_result: Any = await embed_out if hasattr(embed_out, "__await__") else embed_out
        vector = embed_result[0]
        embed_ms = int((time.perf_counter() - t_embed) * 1000)

        # 3) 多路候选召回(同 owner+kb filter;hybrid 时 dense/sparse 并行,BM25 失败 fail-open 回退 dense)
        async def _timed_search(
            name: str, coro: Any
        ) -> tuple[str, list[KnowledgeHit] | None, int, Exception | None]:
            t0 = time.perf_counter()
            try:
                result = await coro
                return name, list(result), int((time.perf_counter() - t0) * 1000), None
            except Exception as exc:
                return name, None, int((time.perf_counter() - t0) * 1000), exc

        t_search = time.perf_counter()
        bm25_hits: list[KnowledgeHit] = []
        bm25_error: str | None = None
        dense_hits: list[KnowledgeHit] = []
        dense_search_ms = 0
        bm25_search_ms = 0
        if mode == "hybrid" and sparse_limit > 0:
            search_outcomes = await asyncio.gather(
                _timed_search(
                    "dense",
                    self._store.search_authorized(owner_user_id, allowed, vector, dense_limit),
                ),
                _timed_search(
                    "bm25",
                    self._store.search_authorized_sparse(
                        owner_user_id, allowed, retrieval_query, sparse_limit
                    ),
                ),
            )
            for name, hits, elapsed_ms, exc in search_outcomes:
                if name == "dense":
                    dense_search_ms = elapsed_ms
                    if exc is not None:
                        raise exc
                    dense_hits = hits or []
                else:
                    bm25_search_ms = elapsed_ms
                    if exc is not None:
                        bm25_error = f"{exc.__class__.__name__}: {exc}"[:200]
                        logger.warning(
                            "BM25 检索失败,降级为 dense 单路: %s", bm25_error, exc_info=True
                        )
                    else:
                        bm25_hits = hits or []
        else:
            dense_hits = await self._store.search_authorized(
                owner_user_id, allowed, vector, dense_limit
            )
            dense_search_ms = int((time.perf_counter() - t_search) * 1000)
        search_ms = int((time.perf_counter() - t_search) * 1000)
        if not dense_hits and not bm25_hits:
            trace["timings_ms"] = {
                "rewrite": rewrite_ms,
                "embed": embed_ms,
                "search": search_ms,
                "search_dense": dense_search_ms,
                "search_bm25": bm25_search_ms,
                "total": int((time.perf_counter() - t_start) * 1000),
            }
            trace["candidates"] = 0
            trace["hydrated"] = 0
            trace["mode"] = mode
            trace["candidate_k"] = dense_limit if mode == "dense" else max(dense_limit, sparse_limit)
            trace["route_counts"] = {"dense": len(dense_hits), "bm25": len(bm25_hits)}
            trace["hybrid_fallback"] = bm25_error is not None
            if bm25_error:
                trace["bm25_error"] = bm25_error
            return []

        # 4) PG hydrate(先回查候选并集,再基于 doc_id 融合)
        t_pg = time.perf_counter()
        allowed_set = set(allowed)
        all_hits: list[KnowledgeHit] = []
        seen_hit_chunk: set[int] = set()
        for hit in [*dense_hits, *bm25_hits]:
            if hit.chunk_id in seen_hit_chunk:
                continue
            seen_hit_chunk.add(hit.chunk_id)
            all_hits.append(hit)
        chunk_ids = [h.chunk_id for h in all_hits]
        rows = await self._repo.get_chunks_by_ids(kb_ids=allowed, chunk_ids=chunk_ids)
        by_id = {int(row.id): row for row in rows}
        titles: dict[tuple[str, int], str] = {}
        for source_type in ("text", "doc"):
            source_ids = [
                int(row.source_id) for row in by_id.values() if row.source_type == source_type
            ]
            if source_ids:
                mapping = await self._repo.get_source_titles(
                    kb_ids=allowed, source_type=source_type, source_ids=source_ids
                )
                for source_id, title in mapping.items():
                    titles[(source_type, source_id)] = title
        kb_names = await self._repo.get_kb_names(allowed)
        pg_ms = int((time.perf_counter() - t_pg) * 1000)

        def _to_chunk(row: Any, score: float, *, rerank_score: float | None = None) -> RetrievedChunk:
            doc_id = str(getattr(row, "doc_id", "") or "")
            return RetrievedChunk(
                chunk_id=int(row.id),
                chunk_index=int(row.chunk_index),
                content=row.content,
                score=float(score),
                source_type=row.source_type,
                source_id=int(row.source_id),
                title=titles.get((row.source_type, int(row.source_id)), ""),
                kb_id=int(row.kb_id),
                kb_name=kb_names.get(int(row.kb_id), ""),
                doc_id=doc_id,
                context_id=f"{doc_id}#{int(row.chunk_index)}" if doc_id else "",
                section_path=str(getattr(row, "section_path", "") or ""),
                chunk_type=str(getattr(row, "chunk_type", "") or ""),
                rerank_score=rerank_score,
            )

        dropped_guard = 0
        candidate_by_chunk: dict[int, _Candidate] = {}
        dense_ordered: list[int] = []
        bm25_ordered: list[int] = []
        for route_name, ordered_hits in (("dense", dense_hits), ("bm25", bm25_hits)):
            ordered_chunk_ids: list[int] = []
            for hit in ordered_hits:
                if hit.owner_user_id != int(owner_user_id) or hit.kb_id not in allowed_set:
                    dropped_guard += 1
                    continue
                row = by_id.get(hit.chunk_id)
                if row is None or int(row.kb_id) != hit.kb_id:
                    dropped_guard += 1
                    continue
                ordered_chunk_ids.append(hit.chunk_id)
                if hit.chunk_id not in candidate_by_chunk:
                    candidate_by_chunk[hit.chunk_id] = _Candidate(
                        hit=hit,
                        row=row,
                        doc_id=str(getattr(row, "doc_id", "") or f"src:{row.kb_id}:{row.source_type}:{row.source_id}"),
                        route=route_name,
                    )
            if route_name == "dense":
                dense_ordered = ordered_chunk_ids
            else:
                bm25_ordered = ordered_chunk_ids

        # 5) 加权 RRF / 文档级融合
        t_fusion = time.perf_counter()
        rrf_k = max(1, int(opts.rrf_k or 60))
        dense_weight = max(0.0, float(opts.dense_weight if opts.dense_weight is not None else 1.0))
        bm25_weight = max(0.0, float(opts.bm25_weight if opts.bm25_weight is not None else 1.0))
        routed = False
        if opts.query_type_routing and processed.query_type in ("entity_abbr", "negation_polarity"):
            bm25_weight = bm25_weight * max(1.0, float(opts.route_bm25_boost or 1.5))
            routed = True
        if mode == "dense":
            ordered_candidates: list[_Candidate] = []
            for rank, cid in enumerate(dense_ordered, start=1):
                cand = candidate_by_chunk.get(cid)
                if cand is None:
                    continue
                cand.dense_rank = rank
                cand.fused_score = float(cand.hit.score)
                ordered_candidates.append(cand)
        else:
            for rank, cid in enumerate(dense_ordered, start=1):
                if cid in candidate_by_chunk:
                    candidate_by_chunk[cid].dense_rank = rank
            for rank, cid in enumerate(bm25_ordered, start=1):
                if cid in candidate_by_chunk:
                    candidate_by_chunk[cid].bm25_rank = rank
            if not bm25_ordered:
                # BM25 无结果或失败:只用 dense 分数/名次
                for rank, cid in enumerate(dense_ordered, start=1):
                    cand = candidate_by_chunk.get(cid)
                    if cand is None:
                        continue
                    cand.fused_score = dense_weight / (rrf_k + rank) if dense_weight else 1.0 / (rrf_k + rank)
                ordered_candidates = [
                    candidate_by_chunk[cid] for cid in dense_ordered if cid in candidate_by_chunk
                ]
            elif str(opts.fusion or "rrf").lower() == "doc_rrf":
                # 文档级融合:先按文档首位排名算 doc RRF,再按文档顺序展开其 chunk
                doc_rank_dense: dict[str, int] = {}
                for rank, cid in enumerate(dense_ordered, start=1):
                    cand = candidate_by_chunk.get(cid)
                    if cand and cand.doc_id not in doc_rank_dense:
                        doc_rank_dense[cand.doc_id] = rank
                doc_rank_bm25: dict[str, int] = {}
                for rank, cid in enumerate(bm25_ordered, start=1):
                    cand = candidate_by_chunk.get(cid)
                    if cand and cand.doc_id not in doc_rank_bm25:
                        doc_rank_bm25[cand.doc_id] = rank
                doc_scores: dict[str, float] = {}
                for doc_id in set(doc_rank_dense) | set(doc_rank_bm25):
                    score = 0.0
                    if doc_id in doc_rank_dense:
                        score += dense_weight / (rrf_k + doc_rank_dense[doc_id])
                    if doc_id in doc_rank_bm25:
                        score += bm25_weight / (rrf_k + doc_rank_bm25[doc_id])
                    doc_scores[doc_id] = score
                # 文档内 chunk 按 chunk 级 RRF 排序
                chunks_by_doc: dict[str, list[_Candidate]] = {}
                for cand in candidate_by_chunk.values():
                    chunk_score = 0.0
                    if cand.dense_rank is not None:
                        chunk_score += dense_weight / (rrf_k + cand.dense_rank)
                    if cand.bm25_rank is not None:
                        chunk_score += bm25_weight / (rrf_k + cand.bm25_rank)
                    cand.fused_score = chunk_score
                    chunks_by_doc.setdefault(cand.doc_id, []).append(cand)
                doc_order = sorted(doc_scores.items(), key=lambda kv: (-kv[1], kv[0]))
                ordered_candidates = []
                for doc_id, doc_score in doc_order:
                    doc_chunks = sorted(
                        chunks_by_doc.get(doc_id, []),
                        key=lambda c: (-c.fused_score, c.hit.chunk_id),
                    )
                    for idx, cand in enumerate(doc_chunks):
                        cand.fused_score = doc_score if idx == 0 else doc_score * 0.99
                        ordered_candidates.append(cand)
            else:
                for cand in candidate_by_chunk.values():
                    score = 0.0
                    if cand.dense_rank is not None:
                        score += dense_weight / (rrf_k + cand.dense_rank)
                    if cand.bm25_rank is not None:
                        score += bm25_weight / (rrf_k + cand.bm25_rank)
                    cand.fused_score = score
                ordered_candidates = sorted(
                    candidate_by_chunk.values(),
                    key=lambda c: (-c.fused_score, c.hit.chunk_id),
                )
        fusion_ms = int((time.perf_counter() - t_fusion) * 1000)

        candidate_doc_ids = list(dict.fromkeys(c.doc_id for c in ordered_candidates))
        candidate_context_ids = [
            (
                f"{c.doc_id}#{int(c.row.chunk_index)}"
                if getattr(c.row, "doc_id", "")
                else f"src:{c.row.kb_id}:{c.row.source_type}:{c.row.source_id}#{int(c.row.chunk_index)}"
            )
            for c in ordered_candidates
        ]
        candidate_chunk_ids = [int(c.hit.chunk_id) for c in ordered_candidates]
        candidate_count = len(ordered_candidates)
        pre_rerank_top10 = [
            {
                "chunk_id": int(c.hit.chunk_id),
                "doc_id": c.doc_id,
                "context_id": (
                    f"{c.doc_id}#{int(c.row.chunk_index)}"
                    if getattr(c.row, "doc_id", "")
                    else ""
                ),
                "score": round(float(c.fused_score), 6),
            }
            for c in ordered_candidates[: max(1, int(top_k))]
        ]
        fused_top = [
            {
                "chunk_id": c.hit.chunk_id,
                "doc_id": c.doc_id,
                "context_id": f"{c.doc_id}#{int(c.row.chunk_index)}" if getattr(c.row, "doc_id", "") else "",
                "score": round(float(c.fused_score), 6),
                "dense_rank": c.dense_rank,
                "bm25_rank": c.bm25_rank,
            }
            for c in ordered_candidates[:20]
        ]

        # 6) Rerank(仅对授权并回查成功的候选;超时/失败 fail-open)
        t_rerank = time.perf_counter()
        rerank_trace: dict[str, Any] = {"used": False, "fallback": False, "error": None}
        rerank_score_by_id: dict[int, float] = {}
        rerank_input_count = 0
        rerank_scored_count = 0
        reranker = self._reranker
        rerank_cfg = opts.rerank
        if reranker is None and rerank_cfg is not None and rerank_cfg.enabled:
            reranker = build_reranker(rerank_cfg)
        if reranker is not None and rerank_cfg is not None and rerank_cfg.enabled and ordered_candidates:
            rerank_items: list[RerankItem] = []
            top_n = max(1, int(rerank_cfg.top_n or len(ordered_candidates)))
            rerank_pool = ordered_candidates[:top_n]
            rerank_input_count = len(rerank_pool)
            orig_positions = {id(cand): idx for idx, cand in enumerate(ordered_candidates)}
            for cand in rerank_pool:
                row = cand.row
                rerank_items.append(
                    RerankItem(
                        chunk_id=cand.hit.chunk_id,
                        doc_id=cand.doc_id,
                        title=titles.get((row.source_type, int(row.source_id)), ""),
                        content=str(row.content or ""),
                        section_path=str(getattr(row, "section_path", "") or ""),
                    )
                )
            try:
                outcome = await reranker.rerank(retrieval_query, rerank_items, top_n=top_n)
                order_map = {cid: idx for idx, cid in enumerate(outcome.ordered_chunk_ids)}
                rerank_score_by_id = dict(outcome.scores)
                rerank_scored_count = len(rerank_score_by_id)
                reranked_pool = sorted(
                    rerank_pool,
                    key=lambda c: (
                        order_map.get(c.hit.chunk_id, len(order_map) + orig_positions.get(id(c), 0)),
                        orig_positions.get(id(c), 0),
                    ),
                )
                remaining = ordered_candidates[top_n:]
                ordered_candidates = reranked_pool + remaining
                rerank_trace = {
                    **outcome.to_trace(),
                    "used": True,
                    "fallback": False,
                }
            except RerankQuotaError:
                # 欠费/额度耗尽:按 prompt.md §3.1.1 立即中止,不 fail-open 掩盖
                raise
            except Exception as exc:
                error_text = f"{exc.__class__.__name__}: {exc}"[:300]
                fail_open = bool(rerank_cfg.fail_open)
                rerank_trace = {
                    "used": False,
                    "fallback": fail_open,
                    "error": error_text,
                    "provider": rerank_cfg.provider,
                    "model": rerank_cfg.model,
                    "latency_ms": int((time.perf_counter() - t_rerank) * 1000),
                    "tokens": 0,
                    "calls": 0,
                }
                logger.warning("rerank 失败(%s): %s", "fail-open 回退融合序" if fail_open else "直接报错", error_text)
                if not fail_open:
                    raise
        rerank_ms = int((time.perf_counter() - t_rerank) * 1000)

        # 7) 构造结果;相邻扩展(新链路) + 后处理打包
        results: list[RetrievedChunk] = []
        for cand in ordered_candidates:
            score = rerank_score_by_id.get(cand.hit.chunk_id, cand.fused_score)
            rerank_score = rerank_score_by_id.get(cand.hit.chunk_id)
            results.append(_to_chunk(cand.row, float(score), rerank_score=rerank_score))

        t_pack = time.perf_counter()
        expand_trace: dict[str, Any] = {}
        if opts.adjacent_expand and opts.adjacent_expand > 0 and results:
            # 新链路相邻扩展:对前 4 个来源做 ±N 扩展,锚点分数 *0.95,随后由 packer 文档聚合
            source_groups: dict[tuple[int, str, int], list[RetrievedChunk]] = {}
            for item in results:
                key = (item.kb_id, item.source_type, item.source_id)
                source_groups.setdefault(key, []).append(item)
            expanded_map: dict[int, RetrievedChunk] = {item.chunk_id: item for item in results}
            added = 0
            for source_key in list(source_groups)[:4]:
                kb_id, source_type, source_id = source_key
                try:
                    source_chunks = await self._repo.list_chunks_by_source(
                        kb_id=kb_id, source_type=source_type, source_id=source_id
                    )
                except Exception:
                    logger.warning("相邻分片扩展失败 source=%s", source_key, exc_info=True)
                    continue
                hit_indexes = {item.chunk_index for item in source_groups[source_key]}
                anchor_score = max((item.score for item in source_groups[source_key]), default=0.0)
                for row in source_chunks:
                    idx = int(row.chunk_index)
                    if int(row.id) not in expanded_map and any(
                        abs(idx - hit_idx) <= opts.adjacent_expand for hit_idx in hit_indexes
                    ):
                        expanded_map[int(row.id)] = _to_chunk(row, anchor_score * 0.95)
                        added += 1
            # 保持原序,新增扩展块插在各自来源锚点后(按 chunk_index 邻近)
            expanded_results: list[RetrievedChunk] = []
            expanded_seen: set[int] = set()
            by_source: dict[tuple[int, str, int], list[RetrievedChunk]] = {}
            for item in expanded_map.values():
                by_source.setdefault((item.kb_id, item.source_type, item.source_id), []).append(item)
            for item in results:
                key = (item.kb_id, item.source_type, item.source_id)
                group = sorted(by_source.get(key, []), key=lambda c: c.chunk_index)
                for cand_chunk in group:
                    if cand_chunk.chunk_id in expanded_seen:
                        continue
                    if abs(cand_chunk.chunk_index - item.chunk_index) <= opts.adjacent_expand:
                        expanded_results.append(cand_chunk)
                        expanded_seen.add(cand_chunk.chunk_id)
            for item in expanded_map.values():
                if item.chunk_id not in expanded_seen:
                    expanded_results.append(item)
                    expanded_seen.add(item.chunk_id)
            results = expanded_results
            expand_trace = {"enabled": True, "radius": int(opts.adjacent_expand), "added": added}

        packer_opts = PackerOptions(
            dedup_enabled=True,
            max_chunks_per_doc=max(0, int(opts.max_chunks_per_doc or 0)),
            mmr_enabled=bool(opts.mmr_enabled),
            budget_max_chars=int(opts.packing_max_chars) if opts.packing_enabled else 0,
            per_doc_max_chars=int(opts.per_doc_max_chars or 1200),
        )
        packed = pack_chunks(results, packer_opts)
        packed_before_top_k = len(packed.chunks)
        results = list(packed.chunks[: max(1, int(top_k))])
        if expand_context and opts.adjacent_expand == 0 and results:
            query_terms = _lexical_terms(retrieval_query)
            source_groups = {}
            for item in results:
                key = (item.kb_id, item.source_type, item.source_id)
                source_groups.setdefault(key, []).append(item)
            expanded_old: dict[int, RetrievedChunk] = {item.chunk_id: item for item in results}
            for source_key in list(source_groups)[:4]:
                kb_id, source_type, source_id = source_key
                try:
                    source_chunks = await self._repo.list_chunks_by_source(
                        kb_id=kb_id, source_type=source_type, source_id=source_id
                    )
                except Exception:
                    logger.warning("相邻分片扩展失败 source=%s", source_key, exc_info=True)
                    continue
                hit_indexes = {item.chunk_index for item in source_groups[source_key]}
                for row in source_chunks:
                    idx = int(row.chunk_index)
                    if (
                        int(row.id) not in expanded_old
                        and any(abs(idx - hit_idx) <= 3 for hit_idx in hit_indexes)
                    ):
                        anchor_score = max(
                            (item.score for item in source_groups[source_key]),
                            default=0.0,
                        )
                        expanded_old[int(row.id)] = _to_chunk(row, anchor_score * 0.95)
            if expanded_old:
                reranked = list(expanded_old.values())
                reranked.sort(
                    key=lambda item: (
                        _lexical_overlap(query_terms, item.content, item.title),
                        item.score,
                    ),
                    reverse=True,
                )
                results = reranked[: max(top_k, 1)]
        pack_ms = int((time.perf_counter() - t_pack) * 1000)
        if (
            opts.rerank is None
            and mode == "dense"
            and opts.max_chunks_per_doc == 0
            and not expand_context
            and not opts.adjacent_expand
        ):
            results.sort(key=lambda item: item.score, reverse=True)
        pack_trace = packed.to_trace()
        pack_trace["returned_chunk_ids"] = [int(c.chunk_id) for c in results]
        pack_trace["packed_before_top_k"] = int(packed_before_top_k)
        pack_trace["truncated_by_top_k"] = max(0, int(packed_before_top_k) - len(results))
        pack_trace["returned_chars"] = sum(len(str(c.content or "")) for c in results)
        pack_trace["citation_count"] = len(packed.citations)

        # 8) trace 汇总(保留旧字段名,新增分阶段与降级字段)
        trace["timings_ms"] = {
            "rewrite": rewrite_ms,
            "embed": embed_ms,
            "search": search_ms,
            "search_dense": dense_search_ms,
            "search_bm25": bm25_search_ms,
            "fusion": fusion_ms,
            "pg": pg_ms,
            "rerank": rerank_ms,
            "pack": pack_ms,
            "total": int((time.perf_counter() - t_start) * 1000),
        }
        trace["mode"] = mode
        trace["candidate_k"] = dense_limit if mode == "dense" else max(dense_limit, sparse_limit)
        trace["rrf_k"] = rrf_k
        trace["weights"] = {
            "dense": dense_weight,
            "bm25": bm25_weight,
            "query_type_routed": routed,
        }
        trace["fusion"] = str(opts.fusion or "rrf")
        trace["route_counts"] = {"dense": len(dense_hits), "bm25": len(bm25_hits)}
        trace["fused_top"] = fused_top
        trace["candidate_doc_ids"] = candidate_doc_ids
        trace["candidate_context_ids"] = candidate_context_ids
        trace["candidate_chunk_ids"] = candidate_chunk_ids
        trace["candidate_count"] = int(candidate_count)
        trace["pre_rerank_top10"] = pre_rerank_top10
        trace["rerank_input_count"] = int(rerank_input_count)
        trace["rerank_scored_count"] = int(rerank_scored_count)
        trace["hybrid_fallback"] = bm25_error is not None
        if bm25_error:
            trace["bm25_error"] = bm25_error
        trace["rerank"] = rerank_trace
        trace["postprocess"] = {
            **expand_trace,
            "packer": packer_opts.to_spec(),
            "returned_count": len(results),
            "docs_covered": len({(c.kb_id, c.source_type, c.source_id) for c in results}),
        }
        trace["packing"] = pack_trace
        trace["candidates"] = len(all_hits)
        trace["hydrated"] = len(results)
        trace["dropped_by_hydrate_guard"] = dropped_guard
        trace["top_scores"] = [round(float(h.score), 4) for h in dense_hits[: min(10, len(dense_hits))]]
        trace["filter"] = {
            "owner_user_id": int(owner_user_id),
            "allowed_kb_ids": list(allowed),
            "applied": True,
        }
        trace["degraded"] = {
            "degraded": bool(bm25_error or rerank_trace.get("fallback") or processed.fallback_used),
            "reasons": [
                reason
                for reason, flag in (
                    ("bm25_error", bm25_error is not None),
                    ("rerank_fallback", bool(rerank_trace.get("fallback"))),
                    ("rewrite_fallback", bool(processed.fallback_used)),
                )
                if flag
            ],
        }
        return results

    # 【RAG-89】按 Agent 的显式授权知识库检索。
    #
    # 【执行流程】查 agent_knowledge_grants(同 owner+query)得 kb_ids;无授权直接返回空不访问 LLM/Milvus,否则走 retrieve。
    async def retrieve_for_agent(
        self,
        agent_id: int,
        owner_user_id: int,
        query: str,
        top_k: int,
        *,
        expand_context: bool = False,
        trace_out: dict[str, Any] | None = None,
        options: RetrievalOptions | None = None,
        history: Sequence[dict[str, Any]] | None = None,
        include_query_text: bool = False,
    ) -> list[RetrievedChunk]:
        """按 Agent 的显式授权知识库检索;无授权返回空,不访问 Milvus/LLM."""
        kb_ids = await self._repo.get_agent_authorized_kb_ids(
            agent_id=agent_id, owner_user_id=owner_user_id
        )
        if trace_out is not None:
            trace_out["auth"] = {
                "agent_id": int(agent_id),
                "owner_user_id": int(owner_user_id),
                "kb_ids": list(kb_ids),
            }
        if not kb_ids:
            return []
        return await self.retrieve(
            owner_user_id,
            kb_ids,
            query,
            top_k,
            expand_context=expand_context,
            trace_out=trace_out,
            options=options,
            history=history,
            include_query_text=include_query_text,
        )
