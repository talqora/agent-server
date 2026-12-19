"""沙盒评测适配/参数冻结片段快照（仅评测胶水代码，非生产检索代码）。

来源（项目仓库路径，未整仓归档，只保存与沙盒运行直接相关的片段）：
- apps/rag-server/src/rag_server/modules/evals/targets.py: 59-103（chunk_to_context/context_to_chunk/RetrievalOutcome）
- apps/rag-server/src/rag_server/modules/evals/targets.py: 419-479（SandboxExactTarget）
- apps/rag-server/src/rag_server/modules/evals/spec.py: 56-145（build_eval_spec 参数冻结）
生成时间：2026-12-19T20:06:57+08:00
"""


# ==== targets.py:59-103 ====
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



# ==== targets.py:419-479 ====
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


# ==== spec.py:56-145 ====
def build_eval_spec(
    *,
    dataset_row: Any,
    fixture: dict[str, Any],
    cases: list[Any],
    adapter: str,
    effective_adapter: str,
    options: dict[str, Any],
    trials: int,
    llm: Any,
    settings: Settings,
) -> dict[str, Any]:
    task = str(getattr(dataset_row, "task", "rag") or "rag")
    retrieval_cfg = dict(fixture.get("retrieval") or {})
    k_values = sorted(
        {int(k) for k in (retrieval_cfg.get("k_values") or [1, 3, 5, 10]) if int(k) > 0}
    )
    cutoff_raw = retrieval_cfg.get("retrieval_cutoff") or retrieval_cfg.get("pass_k") or 10
    cutoff = max(1, int(cutoff_raw))
    k_values = sorted(set(k_values) | {cutoff})
    mode = str(options.get("mode") or "dense")
    include_title = bool(options.get("include_title", False))
    chunk_size = int(options.get("chunk_size") or getattr(settings, "chunk_size", 800) or 800)
    chunk_overlap = int(options.get("chunk_overlap") or getattr(settings, "chunk_overlap", 100) or 100)
    candidate_k = int(options.get("candidate_k") or 20)
    rrf_k = int(options.get("rrf_k") or 60)
    top_k_default = max(k_values) if task == "retrieval" else int(getattr(settings, "rag_top_k", 6))
    top_k = int(options.get("top_k") or top_k_default)
    if task == "retrieval":
        top_k = max(top_k, cutoff, max(k_values))
    primary_metric = str(fixture.get("primary_metric") or (
        f"hit@{cutoff}" if task == "retrieval" else "strict_pass_rate"
    ))
    is_production = effective_adapter in ("production_knowledge", "production_memory")
    target_adapter = adapter
    if adapter == "end_to_end":
        target_adapter = "end_to_end"
    target: dict[str, Any] = {
        "adapter": target_adapter,
        "effective_adapter": effective_adapter,
        "is_production": is_production,
        "retrieval_applicable": effective_adapter != "fixed_prompt" and task != "prompt_behavior",
    }
    if adapter == "end_to_end":
        target["retrieval_adapter"] = effective_adapter
    spec: dict[str, Any] = {
        "spec_version": "3",
        "task": task,
        "dataset": {
            "slug": str(dataset_row.slug),
            "version": str(dataset_row.version),
            "schema_version": str(getattr(dataset_row, "schema_version", "3.0") or "3.0"),
            "seed_hash": str(fixture.get("seed_hash") or ""),
            "status": str(getattr(dataset_row, "status", "regression") or "regression"),
            "language": str(getattr(dataset_row, "language", "zh-CN") or "zh-CN"),
            "primary_metric": primary_metric,
            "total_cases": len(cases),
            "total_docs": int(fixture.get("corpus_count") or 0),
            "quality_report": dict(fixture.get("quality_report") or {}),
        },
        "target": target,
        "retrieval": {
            "mode": mode,
            "candidate_k": candidate_k,
            "rrf_k": rrf_k,
            "top_k": top_k,
            "metric_k": k_values,
            "retrieval_cutoff": cutoff,
            "expand_context": bool(options.get("expand_context", False)),
        },
        "index": {
            "embedding_model": str(getattr(llm, "embed_model", "") or ""),
            "embedding_dim": int(getattr(settings, "milvus_vector_size", 1024) or 1024),
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "chunker_version": "splitter-v1",
            "parser_version": "builtin-v1",
            "include_title": include_title,
            "collection": str(getattr(settings, "milvus_collection", "") or ""),
        },
        "generation": {
            "answer_model": str(getattr(llm, "chat_model", "") or ""),
            "temperature": float(getattr(settings, "eval_answer_temperature", 0.0) or 0.0),
            "prompt_version": "group-agent-v1",
            "max_tokens": None,
        },
        "judge": _judge_config(settings, llm),
        "code": _code_version(),
        "runtime": {
            "concurrency": int(getattr(settings, "eval_case_concurrency", 3) or 3),
