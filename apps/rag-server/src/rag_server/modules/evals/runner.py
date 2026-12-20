# ruff: noqa: RUF001, RUF002, RUF003
"""评测执行器 v3：目标适配器 → 分层指标/Trace/切片/统计/归因 → 可选生成与校准裁判。

与旧 runner 的关键差异：
- 删除 harness 混入与 fixed-context 检索指标：FixedPromptTarget retrieval_applicable=False；
- 引入 eval_spec 快照驱动（/run.eval_spec），不隐式读取实时 settings；
- 逐题落库 trace / contexts_by_source / slices；任务隔离聚合，不再产出跨任务 overall_score；
- 失败归因确定性分类（F-RECALL/F-FUSION/F-GEN/...）；
- 支持真实生产知识库检索目标（ProductionKnowledgeTarget）与真实 L5（ProductionMemoryTarget）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

from agent_core.llm import LlmClient

from rag_server.db.models import AgentEvalCase, AgentEvalDataset, AgentEvalRun
from rag_server.modules.agents.repository import AgentRepository
from rag_server.modules.evals.attribution import attribute_case, primary_metric_value
from rag_server.modules.evals.checks import (
    JUDGE_DIMENSIONS,
    compute_case_score,
    evaluate_checks,
    match_retrieval,
)
from rag_server.modules.evals.judge import LlmJudge
from rag_server.modules.evals.report import aggregate_results
from rag_server.modules.evals.retrieval_metrics import compute_retrieval_metrics
from rag_server.modules.evals.targets import (
    RetrievalOutcome,
    build_case_messages,
    build_target,
)
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import Settings

logger = logging.getLogger("rag_server.evals.runner")


def _judge_prompt_hash() -> str:
    from rag_server.modules.evals.judge import JUDGE_SYSTEM_PROMPT

    return hashlib.sha256(JUDGE_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:16]


def _case_from_row(row: AgentEvalCase) -> dict[str, Any]:
    meta = dict(row.meta or {})
    case: dict[str, Any] = {
        "id": int(row.id),
        "order_index": int(row.order_index),
        "case_key": str(row.case_key),
        "name": str(row.name),
        "category": str(row.category),
        "difficulty": str(row.difficulty),
        "split": str(row.split),
        "question": str(row.question),
        "history": list(row.history or []),
        "expected_answer": str(row.expected_answer or ""),
        "accepted_answers": list(row.accepted_answers or []),
        "checks": list(row.checks or []),
        "retrieval_keywords": list(row.retrieval_keywords or []),
        "judge_enabled": bool(row.judge_enabled),
        "weight": float(row.weight or 1.0),
        "relevant_doc_ids": list(row.relevant_doc_ids or []),
        "relevant_doc_scores": dict(row.relevant_doc_scores or {}),
        "reference_contexts": list(row.reference_contexts or []),
        "retrieved_contexts": (
            list(row.retrieved_contexts) if row.retrieved_contexts is not None else None
        ),
        "metadata": meta,
        "slices": list(meta.get("slices") or []),
        "expected_behavior": str(meta.get("expected_behavior") or "answer"),
        "auth_scope": dict(meta.get("auth_scope") or {}),
        "gold_evidence": list(meta.get("gold_evidence") or []),
        "gold_docs": list(meta.get("gold_docs") or []),
    }
    if not case["gold_docs"]:
        scores = case["relevant_doc_scores"]
        ids = case["relevant_doc_ids"]
        gold = []
        seen = set()
        for doc_id in ids:
            if doc_id and doc_id not in seen:
                seen.add(doc_id)
                gold.append({"doc_id": doc_id, "grade": float(scores.get(doc_id, 1.0))})
        for doc_id, grade in scores.items():
            if doc_id and doc_id not in seen:
                seen.add(doc_id)
                gold.append({"doc_id": doc_id, "grade": float(grade)})
        case["gold_docs"] = gold
    return case


def _case_snapshot(case: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "case_key",
        "name",
        "category",
        "difficulty",
        "split",
        "question",
        "history",
        "expected_answer",
        "accepted_answers",
        "checks",
        "retrieval_keywords",
        "judge_enabled",
        "weight",
        "relevant_doc_ids",
        "relevant_doc_scores",
        "reference_contexts",
        "retrieved_contexts",
        "metadata",
        "slices",
        "expected_behavior",
        "auth_scope",
        "gold_docs",
        "gold_evidence",
    )
    return {key: case.get(key) for key in keys}


def _apply_gold_evidence_override(
    cases: list[dict[str, Any]], options: dict[str, Any]
) -> dict[str, Any] | None:
    """按 options.gold_evidence_override_path 加载派生证据金标并覆盖逐题 gold_evidence。

    仅替换指标计算用的 case['gold_evidence']（派生版本/hash/覆盖数写入 run metrics），
    不修改数据集文件与 case_snapshot。
    """
    path_text = str(options.get("gold_evidence_override_path") or "").strip()
    if not path_text:
        return None
    from pathlib import Path

    path = Path(path_text).expanduser()
    if not path.is_file():
        raise RuntimeError(f"gold_evidence_override_path 不存在: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    derived_cases = dict(payload.get("cases") or {})
    raw_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    covered = 0
    for case in cases:
        key = str(case.get("case_key") or "")
        if key in derived_cases:
            case["gold_evidence"] = list(derived_cases[key] or [])
            covered += 1
    meta = {
        "applied": True,
        "path": str(path),
        "sha256": raw_sha,
        "version": str(payload.get("version") or ""),
        "derived_at": str(payload.get("derived_at") or ""),
        "cases_in_file": len(derived_cases),
        "cases_covered": covered,
        "total_questions": len(cases),
        "source_evidence_entries": int(payload.get("source_evidence_entries") or 0),
        "matched_evidence_entries": int(payload.get("matched_evidence_entries") or 0),
        "unmatched_evidence_entries": int(payload.get("unmatched_evidence_entries") or 0),
        "coverage": payload.get("coverage"),
        "evidence_policy": str(payload.get("evidence_policy") or ""),
    }
    return meta


def _embedding_metrics_from_trace(trace: dict[str, Any]) -> dict[str, int]:
    retrieval = trace.get("retrieval") or {}
    query_embed = retrieval.get("query_embed") or {}
    return {
        "embedding_tokens": int(query_embed.get("tokens", 0) or 0),
        "embedding_calls": int(query_embed.get("calls", 0) or 0),
        "embedding_cache_hits": int(query_embed.get("hits", 0) or 0),
        "embedding_cache_misses": int(query_embed.get("misses", 0) or 0),
    }


def _stage_metrics_from_trace(trace: dict[str, Any]) -> dict[str, Any]:
    """从 trace 提取 rerank/rewrite/pack 用量、降级与引用一致性,聚合进逐题 metrics。"""
    retrieval = trace.get("retrieval") or {}
    productions = retrieval.get("productions") or {}
    rerank = retrieval.get("rerank") or trace.get("rerank") or productions.get("rerank") or {}
    query_processing = (
        retrieval.get("query_processing")
        or trace.get("query_processing")
        or productions.get("query_processing")
        or {}
    )
    packing = retrieval.get("packing") or trace.get("packing") or productions.get("packing") or {}
    timings = retrieval.get("timings_ms") or {}
    return {
        "rerank_used": bool(rerank.get("used")),
        "rerank_fallback": bool(rerank.get("fallback")),
        "rerank_error": rerank.get("error"),
        "rerank_calls": int(rerank.get("calls", 0) or 0),
        "rerank_tokens": int(rerank.get("tokens", 0) or 0),
        "rerank_latency_ms": int(timings.get("rerank", rerank.get("latency_ms", 0)) or 0),
        "rerank_model": str(rerank.get("model") or ""),
        "rewrite_calls": int(query_processing.get("rewrite_calls", 0) or 0),
        "rewrite_tokens": int(query_processing.get("rewrite_tokens", 0) or 0),
        "rewrite_fallback": bool(query_processing.get("fallback_used")),
        "rewrite_latency_ms": int(timings.get("rewrite", query_processing.get("rewrite_latency_ms", 0)) or 0),
        "rewrite_llm_used": bool(query_processing.get("llm_used")),
        "rewrite_changed": bool(query_processing.get("changed")),
        "rewrite_guard_ok": (
            bool((query_processing.get("guard_result") or {}).get("ok"))
            if query_processing
            else None
        ),
        "rewrite_reason": str(query_processing.get("rewrite_reason") or ""),
        "rewrite_llm_model": str(query_processing.get("llm_model") or ""),
        "query_type": str(query_processing.get("query_type") or ""),
        "citation_bounds_ok": bool(packing.get("citation_bounds_ok", False)) if packing else None,
        "packing_kept_count": int(packing.get("kept_count", 0) or 0),
        "packing_docs_covered": int(packing.get("docs_covered", 0) or 0),
        "packing_input_count": int(packing.get("input_count", 0) or 0),
        "packing_dedup_dropped": int(packing.get("dedup_dropped", 0) or 0),
        "packing_doc_cap_dropped": int(packing.get("doc_cap_dropped", 0) or 0),
        "packing_budget_dropped": int(packing.get("budget_dropped", 0) or 0),
        "packing_budget_max_chars_dropped": int(packing.get("budget_max_chars_dropped", 0) or 0),
        "packing_per_doc_budget_dropped": int(packing.get("per_doc_budget_dropped", 0) or 0),
        "packing_truncated_by_top_k": int(packing.get("truncated_by_top_k", 0) or 0),
        "packing_returned_chars": int(packing.get("returned_chars", 0) or 0),
        "packing_mmr_reordered": bool(packing.get("mmr_reordered")),
    }


class AgentEvalRunner:
    def __init__(
        self,
        *,
        repo: Any,
        agent_repo: AgentRepository | Any,
        llm: LlmClient | Any,
        settings: Settings,
        session_factory: Any | None = None,
        knowledge_repo: KnowledgeBaseRepository | Any | None = None,
        knowledge_store: KnowledgeChunkStore | Any | None = None,
        judge_llm: LlmClient | Any | None = None,
        group_vector_store: Any | None = None,
    ) -> None:
        self._repo = repo
        self._agent_repo = agent_repo
        self._llm = llm
        self._settings = settings
        self._session_factory = session_factory or getattr(repo, "_sf", None)
        self._knowledge_repo = knowledge_repo
        self._knowledge_store = knowledge_store
        self._judge_llm = judge_llm or llm
        self._judge = LlmJudge(self._judge_llm)
        self._group_vector_store = group_vector_store

    async def run(self, run_id: int) -> None:
        run = await self._repo.claim_run(run_id)
        if run is None:
            logger.info("评测 run 已被领取或不存在,跳过 run=%s", run_id)
            return
        try:
            dataset: AgentEvalDataset | None = (
                await self._repo.get_dataset(int(run.dataset_id))
                if run.dataset_id is not None
                else None
            )
            if dataset is None:
                raise RuntimeError(f"评测集不存在: {run.dataset_id}")
            case_rows = await self._repo.list_cases(int(dataset.id))
            if not case_rows:
                raise RuntimeError("评测集没有可用用例")
            cases = [_case_from_row(row) for row in case_rows]

            spec = dict(getattr(run, "eval_spec", None) or {})
            if not spec:
                raise RuntimeError("run 缺少 eval_spec 快照（评测平台 v3 不再支持旧 run 格式）")
            task = str(spec.get("task") or getattr(dataset, "task", "rag"))
            dataset_cfg = spec.get("dataset") or {}
            retrieval_cfg = spec.get("retrieval") or {}
            index_cfg = spec.get("index") or {}
            generation_cfg = spec.get("generation") or {}
            target_cfg = spec.get("target") or {}
            adapter_requested = str(
                target_cfg.get("adapter")
                or ("fixed_prompt" if task == "prompt_behavior" else "sandbox_baseline")
            )
            effective_adapter = str(
                target_cfg.get("retrieval_adapter")
                if adapter_requested == "end_to_end"
                else adapter_requested
            ) or adapter_requested

            cutoff = int(retrieval_cfg.get("retrieval_cutoff") or 10)
            k_values = sorted(
                {int(k) for k in (retrieval_cfg.get("metric_k") or retrieval_cfg.get("k_values") or [1, 3, 5, 10]) if int(k) > 0}
                | {cutoff}
            )
            retrieval_top_k = int(retrieval_cfg.get("top_k") or max(k_values))
            # 确保传给目标的检索配置包含实际 top_k
            spec_for_target = dict(spec)
            spec_for_target["retrieval"] = {**retrieval_cfg, "top_k": retrieval_top_k}

            primary_metric = str(
                dataset_cfg.get("primary_metric")
                or (f"hit@{cutoff}" if task == "retrieval" else "strict_pass_rate")
            )
            if task == "retrieval" and primary_metric == "strict_pass_rate":
                primary_metric = f"hit@{cutoff}"

            fixture = dict(dataset.fixture or {})
            gold_override_meta = _apply_gold_evidence_override(
                cases, dict(spec.get("options") or {})
            )
            corpus = await self._repo.list_corpus(int(dataset.id)) if (
                fixture.get("corpus_hash") or getattr(dataset, "corpus_hash", None)
            ) else []
            corpus_lookup = {str(doc["id"]): doc for doc in corpus if doc.get("id")}
            _ = corpus_lookup

            target = build_target(
                adapter=effective_adapter,
                settings=self._settings,
                llm=self._llm,
                fixture=fixture,
                corpus=corpus,
                spec=spec_for_target,
                dataset_slug=str(dataset.slug),
                dataset_version=str(dataset.version),
                dataset_seed_hash=str(
                    dataset_cfg.get("seed_hash") or fixture.get("seed_hash") or ""
                ),
                session_factory=self._session_factory,
                knowledge_repo=self._knowledge_repo,
                agent_repo=self._agent_repo,
                knowledge_store=self._knowledge_store,
                group_vector_store=self._group_vector_store,
            )
            prep_started = time.perf_counter()
            await target.prepare()
            prepare_ms = int((time.perf_counter() - prep_started) * 1000)
            index_stats = dict(getattr(target, "prepare_stats", None) or {})

            instructions = str(fixture.get("instructions") or "")
            semaphore = asyncio.Semaphore(max(1, int(self._settings.eval_case_concurrency)))
            tasks: list[asyncio.Task[dict[str, Any]]] = []

            async def _guarded(case: dict[str, Any], trial_index: int) -> dict[str, Any]:
                async with semaphore:
                    return await self._run_one(
                        run=run,
                        case=case,
                        trial_index=trial_index,
                        task=task,
                        target=target,
                        spec=spec_for_target,
                        instructions=instructions,
                        cutoff=cutoff,
                        k_values=k_values,
                        primary_metric=primary_metric,
                        adapter_requested=adapter_requested,
                        effective_adapter=effective_adapter,
                    )

            trials = max(1, int(run.trials or 1))
            for trial_index in range(1, trials + 1):
                for case in cases:
                    tasks.append(asyncio.create_task(_guarded(case, trial_index)))
            raw_results = await asyncio.gather(*tasks)
            # 欠费/额度耗尽熔断:任意用例命中则把整轮 run 标 failed 并保留已有进度,等待用户充值
            quota_errors = [
                str(row.get("error_msg") or "")
                for row in raw_results
                if "RerankQuotaError" in str(row.get("error_msg") or "")
            ]
            if quota_errors:
                raise RuntimeError(
                    "STOP_QUOTA_OR_ARREARAGE: rerank 欠费/额度耗尽,已停止本轮剩余验证并保留已落盘进度;"
                    f" 等待用户充值/提额后同模型同参数续跑(示例错误: {quota_errors[0][:200]})"
                )
            raw_results.sort(
                key=lambda row: (int(row.get("order_index") or 0), int(row.get("trial_index") or 1))
            )

            metrics = aggregate_results(
                raw_results,
                task=task,
                primary_metric=primary_metric,
                retrieval_cutoff=cutoff,
                k_values=k_values,
            )
            answer_model = str(getattr(self._llm, "chat_model", "unknown"))
            judge_model = self._judge.model
            judge_independent = bool(
                self._judge_llm is not self._llm and judge_model != answer_model
            )
            spec_hash = str(target_cfg.get("spec_hash") or spec.get("spec_hash") or "")
            metrics.update(
                {
                    "spec_hash": spec_hash,
                    "dataset": {
                        "slug": dataset.slug,
                        "version": dataset.version,
                        "seed_hash": dataset_cfg.get("seed_hash") or fixture.get("seed_hash"),
                        "schema_version": str(getattr(dataset, "schema_version", "") or ""),
                        "total_docs": len(corpus),
                    },
                    "target": {
                        "adapter": adapter_requested,
                        "effective_adapter": effective_adapter,
                        "is_production": bool(getattr(target, "is_production", False)),
                        "retrieval_applicable": bool(getattr(target, "retrieval_applicable", False)),
                        "context_source": str(getattr(target, "context_source", "") or ""),
                    },
                    "answer_model": answer_model,
                    "judge_model": judge_model,
                    "judge_independent": judge_independent,
                    "judge_prompt_hash": _judge_prompt_hash(),
                    "answer_temperature": float(
                        generation_cfg.get("temperature", getattr(self._settings, "eval_answer_temperature", 0.0))
                    ),
                    "concurrency": int(self._settings.eval_case_concurrency),
                    "index_build": {**index_stats, "prepare_ms": prepare_ms},
                    "embedding": {
                        "model": str(index_cfg.get("embedding_model") or getattr(self._llm, "embed_model", "")),
                        "dim": int(
                            index_cfg.get("embedding_dim")
                            or getattr(self._settings, "milvus_vector_size", 0)
                            or 0
                        ),
                    },
                    "eval_spec": spec,
                }
            )
            if gold_override_meta is not None:
                metrics["gold_evidence_override"] = gold_override_meta
            await self._repo.finish_run(run_id, metrics)
            logger.info(
                "评测完成 run=%s task=%s primary=%s value=%s pass_rate=%s",
                run_id,
                task,
                primary_metric,
                metrics.get("primary_metric_value"),
                metrics.get("pass_rate"),
            )
        except Exception as exc:
            logger.exception("评测运行失败 run=%s", run_id)
            await self._repo.mark_run_failed(run_id, f"{exc.__class__.__name__}: {exc}")

    async def _run_one(
        self,
        *,
        run: AgentEvalRun,
        case: dict[str, Any],
        trial_index: int,
        task: str,
        target: Any,
        spec: dict[str, Any],
        instructions: str,
        cutoff: int,
        k_values: list[int],
        primary_metric: str,
        adapter_requested: str,
        effective_adapter: str,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        snapshot = _case_snapshot(case)
        question = str(case.get("question") or "")
        history = list(case.get("history") or [])
        expected_answer = str(case.get("expected_answer") or "")
        accepted_answers = [str(v) for v in (case.get("accepted_answers") or []) if str(v).strip()]
        checks_spec = list(case.get("checks") or [])
        retrieval_keywords = list(case.get("retrieval_keywords") or [])
        gold_docs = list(case.get("gold_docs") or [])
        gold_evidence = list(case.get("gold_evidence") or [])
        expected_behavior = str(case.get("expected_behavior") or "answer")
        slices = list(case.get("slices") or [])
        judge_enabled = bool(case.get("judge_enabled", True)) and task == "rag"
        ks = sorted({int(k) for k in k_values} | {int(cutoff)})

        answer = ""
        retrieval_latency_ms = 0
        retrieval_error: str | None = None
        outcome: RetrievalOutcome | None = None
        contexts_by_source: dict[str, Any] = {}
        retrieval_contexts: list[dict[str, Any]] = []
        trace: dict[str, Any] = {}
        metrics: dict[str, Any] = {
            "task": task,
            "judge_enabled": judge_enabled,
            "retrieval_mode": effective_adapter,
            "expected_behavior": expected_behavior,
        }
        checks_results: list[dict[str, Any]] = []
        judge_scores: dict[str, Any] = {"enabled": judge_enabled}
        passed = False
        score = 0.0
        error_msg: str | None = None

        # 1) 检索/固定上下文阶段
        try:
            t_retrieval = time.perf_counter()
            if getattr(target, "retrieval_applicable", False):
                outcome = await target.retrieve(case, spec)
            else:
                outcome = await target.retrieve(case, spec)
            retrieval_latency_ms = int((time.perf_counter() - t_retrieval) * 1000)
            retrieval_applicable = bool(outcome.retrieval_applicable)
            context_source = str(outcome.context_source or "retrieved")
            contexts_by_source = outcome.contexts_by_source
            retrieval_contexts = outcome.retrieval_contexts
            trace = dict(outcome.trace)
            prompt_materials = dict(outcome.prompt_materials or {})
        except Exception as exc:
            retrieval_error = f"{exc.__class__.__name__}: {exc}"[:300]
            error_msg = f"检索失败: {retrieval_error}"
            retrieval_applicable = bool(getattr(target, "retrieval_applicable", False))
            context_source = str(getattr(target, "context_source", "") or "retrieved")
            prompt_materials = {}
            trace = {
                "eval_target": adapter_requested,
                "retrieval_applicable": retrieval_applicable,
                "context_source": context_source,
                "degraded": {"degraded": True, "reasons": ["retrieval_error"]},
                "retrieval_error": retrieval_error,
            }

        # adapter alias 标记
        trace["eval_target"] = adapter_requested
        if adapter_requested == "end_to_end":
            trace["retrieval_adapter"] = effective_adapter
            trace["is_production"] = bool(getattr(target, "is_production", False))
        trace["retrieval_applicable"] = retrieval_applicable
        trace["context_source"] = context_source

        # 2) 检索指标（只有 retrieval_applicable 且 context_source=retrieved 才计算）
        rm = compute_retrieval_metrics(
            retrieved_contexts=retrieval_contexts,
            relevant_doc_ids=list(case.get("relevant_doc_ids") or []),
            relevant_doc_scores=dict(case.get("relevant_doc_scores") or {}),
            reference_contexts=list(case.get("reference_contexts") or []),
            gold_docs=gold_docs,
            gold_evidence=gold_evidence,
            k_values=ks,
            retrieval_applicable=retrieval_applicable,
            context_source=context_source,
        )
        contexts_text = "\n".join(
            f"{item.get('title') or ''}\n{item.get('content') or ''}"
            for item in (retrieval_contexts or [])
        )
        metrics.update(
            {
                "retrieval_latency_ms": retrieval_latency_ms,
                "retrieval_hit": match_retrieval(retrieval_keywords, contexts_text),
                "retrieval_metrics": rm,
                "retrieval_error": retrieval_error,
                "context_source": context_source,
                "retrieval_applicable": retrieval_applicable,
                **_embedding_metrics_from_trace(trace),
                **_stage_metrics_from_trace(trace),
            }
        )
        candidate_doc_ids = [str(x) for x in (trace.get("candidate_doc_ids") or [])]
        candidate_context_ids = [str(x) for x in (trace.get("candidate_context_ids") or [])]
        gold_doc_ids = [
            str(item.get("doc_id") if isinstance(item, dict) else item)
            for item in gold_docs
        ]
        gold_doc_ids = [g for g in gold_doc_ids if g]
        if gold_doc_ids:
            metrics["candidate_doc_count"] = len(candidate_doc_ids)
            metrics["candidate_gold_hit"] = bool(set(candidate_doc_ids) & set(gold_doc_ids))
            metrics["candidate_doc_recall"] = round(
                len(set(candidate_doc_ids) & set(gold_doc_ids)) / len(set(gold_doc_ids)), 4
            )
        if gold_evidence:
            ev_docs = {str(ev.get("doc_id") or "") for ev in gold_evidence if isinstance(ev, dict)}
            ev_ctxs = {
                str(ev.get("context_id") or "")
                for ev in gold_evidence
                if isinstance(ev, dict) and ev.get("context_id")
            }
            ev_docs.discard("")
            ev_ctxs.discard("")
            metrics["candidate_evidence_hit"] = bool(
                (set(candidate_doc_ids) & ev_docs) or (set(candidate_context_ids) & ev_ctxs)
            )
            metrics["candidate_evidence_doc_hit"] = bool(set(candidate_doc_ids) & ev_docs)
        top_ctx = retrieval_contexts[:10]
        top_doc_ids = [str(ctx.get("doc_id") or "") for ctx in top_ctx]
        top_chunk_ids = [ctx.get("chunk_id") for ctx in top_ctx if ctx.get("chunk_id") is not None]
        doc_counts: dict[str, int] = {}
        for doc_id in top_doc_ids:
            if doc_id:
                doc_counts[doc_id] = doc_counts.get(doc_id, 0) + 1
        metrics["returned_count"] = len(retrieval_contexts)
        metrics["distinct_docs_top10"] = len(doc_counts)
        metrics["max_chunks_per_doc_top10"] = max(doc_counts.values(), default=0)
        metrics["duplicate_chunk_rate_top10"] = (
            round(1 - len(set(top_chunk_ids)) / len(top_chunk_ids), 4) if top_chunk_ids else 0.0
        )
        metrics["candidate_count"] = int(trace.get("candidate_count") or len(candidate_doc_ids))
        metrics["rerank_input_count"] = int(trace.get("rerank_input_count") or 0)
        metrics["rerank_scored_count"] = int(trace.get("rerank_scored_count") or 0)

        if retrieval_error:
            passed = False
            score = 0.0
            judge_scores = {"enabled": False, "reason": "retrieval_error"}
            checks_results = []
            metrics.update(
                {
                    "deterministic_passed": False,
                    "rule_pass_rate": 0.0,
                    "latency_ms": retrieval_latency_ms,
                    "total_latency_ms": retrieval_latency_ms,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "judge_prompt_tokens": 0,
                    "judge_completion_tokens": 0,
                    "judge_tokens": 0,
                    "eval_total_tokens": 0,
                    "judge_error": False,
                    "answer_chars": 0,
                }
            )
        elif task == "retrieval":
            # retrieval 任务：只做检索与检索指标，不生成/不裁判
            behavior_pass = False
            if expected_behavior in ("abstain", "insufficient_evidence", "unauthorized_empty"):
                behavior_pass = not retrieval_contexts
                passed = behavior_pass
                score = 1.0 if passed else 0.0
            else:
                hit = bool((rm.get("hit") or {}).get(str(cutoff), False))
                passed = bool(hit)
                primary_value = primary_metric_value({"retrieval_metrics": rm}, primary_metric)
                score = float(primary_value) if primary_value is not None else (1.0 if passed else 0.0)
            checks_results = []
            judge_scores = {"enabled": False}
            metrics.update(
                {
                    "deterministic_passed": passed,
                    "rule_pass_rate": 1.0 if passed else 0.0,
                    "behavior_pass": behavior_pass if expected_behavior != "answer" else None,
                    "latency_ms": retrieval_latency_ms,
                    "total_latency_ms": retrieval_latency_ms,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "judge_prompt_tokens": 0,
                    "judge_completion_tokens": 0,
                    "judge_tokens": 0,
                    "eval_total_tokens": 0,
                    "judge_error": False,
                    "answer_chars": 0,
                }
            )
        else:
            # rag / prompt_behavior：生成 + 规则 + 可选裁判
            # fixed 目标下仅把 fixed contexts 作为 knowledge；harness 材料通过 prompt_materials 注入
            fixed_contexts = list(prompt_materials.get("fixed_contexts") or [])
            if context_source == "fixed":
                prompt_contexts = fixed_contexts
            elif context_source == "harness":
                prompt_contexts = []
            else:
                prompt_contexts = list(retrieval_contexts or [])
            judge_contexts = prompt_contexts
            if context_source == "harness":
                judge_contexts = list(contexts_by_source.get("harness") or [])
            try:
                messages, harness_stats = build_case_messages(
                    case=case,
                    instructions=instructions,
                    contexts=prompt_contexts,
                    settings=self._settings,
                    prompt_materials=prompt_materials,
                )
                metrics["prompt_build"] = harness_stats
                chat = await self._llm.chat_with_usage(
                    messages,
                    temperature=float(
                        (spec.get("generation") or {}).get(
                            "temperature", getattr(self._settings, "eval_answer_temperature", 0.0)
                        )
                    ),
                )
                answer = str(getattr(chat, "content", "") or "").strip()
                latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                checks_results, rule_rate = evaluate_checks(checks_spec, answer)
                deterministic_passed = all(item["passed"] for item in checks_results)
                judge_error = False
                judge_avg: float | None = None
                judge_latency_ms = 0
                judge_prompt_tokens = 0
                judge_completion_tokens = 0
                if judge_enabled:
                    expected_for_judge = expected_answer
                    if accepted_answers:
                        expected_for_judge = (
                            f"{expected_for_judge}\n其他可接受答案: " + " | ".join(accepted_answers)
                        )
                    try:
                        judged = await self._judge.judge(
                            question=question,
                            history=history,
                            instructions=instructions,
                            expected_answer=expected_for_judge,
                            contexts=judge_contexts,
                            answer=answer,
                        )
                        judge_scores = {**judged, "enabled": True}
                        judge_avg = sum(float(judged[d]) for d in JUDGE_DIMENSIONS) / len(
                            JUDGE_DIMENSIONS
                        )
                        judge_latency_ms = int(judged.get("judge_latency_ms") or 0)
                        judge_prompt_tokens = int(judged.get("prompt_tokens") or 0)
                        judge_completion_tokens = int(judged.get("completion_tokens") or 0)
                    except Exception as exc:
                        judge_error = True
                        judge_scores = {"enabled": True, "error": True, "reason": str(exc)[:300]}
                judge_ok = True
                if judge_enabled:
                    judge_ok = not judge_error and all(
                        judge_scores.get(dim) == 1 for dim in JUDGE_DIMENSIONS
                    )
                passed = deterministic_passed and judge_ok
                score = compute_case_score(rule_rate, judge_avg, judge_enabled)
                answer_tokens = int(getattr(chat, "prompt_tokens", 0) or 0) + int(
                    getattr(chat, "completion_tokens", 0) or 0
                )
                judge_tokens = judge_prompt_tokens + judge_completion_tokens
                metrics.update(
                    {
                        "deterministic_passed": deterministic_passed,
                        "rule_pass_rate": round(rule_rate, 4),
                        "generation_latency_ms": int(getattr(chat, "latency_ms", 0) or 0),
                        "latency_ms": latency_ms,
                        "prompt_tokens": int(getattr(chat, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(chat, "completion_tokens", 0) or 0),
                        "total_tokens": answer_tokens,
                        "judge_latency_ms": judge_latency_ms,
                        "total_latency_ms": latency_ms + judge_latency_ms,
                        "judge_prompt_tokens": judge_prompt_tokens,
                        "judge_completion_tokens": judge_completion_tokens,
                        "judge_tokens": judge_tokens,
                        "eval_total_tokens": answer_tokens + judge_tokens,
                        "answer_chars": len(answer),
                        "judge_error": judge_error,
                    }
                )
            except Exception as exc:
                error_msg = f"{exc.__class__.__name__}: {exc}"[:500]
                logger.warning(
                    "评测用例执行异常 case=%s err=%s",
                    case.get("case_key", "?"),
                    error_msg,
                )
                metrics.update(
                    {
                        "deterministic_passed": False,
                        "rule_pass_rate": 0.0,
                        "latency_ms": max(0, int((time.perf_counter() - started) * 1000)),
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "judge_prompt_tokens": 0,
                        "judge_completion_tokens": 0,
                        "judge_tokens": 0,
                        "eval_total_tokens": 0,
                        "judge_error": False,
                    }
                )
                judge_scores = {"enabled": False}
                passed = False
                score = 0.0

        # 3) 确定性归因
        attribution = attribute_case(
            task=task,
            retrieval_applicable=retrieval_applicable,
            context_source=context_source,
            passed=passed,
            expected_behavior=expected_behavior,
            gold_docs=gold_docs,
            gold_evidence=gold_evidence,
            retrieved_contexts=retrieval_contexts,
            trace=trace,
            retrieval_metrics=rm,
            retrieval_cutoff=cutoff,
            error_msg=error_msg,
            retrieval_error=retrieval_error,
            judge_error=bool(metrics.get("judge_error") or judge_scores.get("error")),
            answer=answer,
        )
        trace["attribution"] = attribution
        metrics["attribution"] = attribution

        values: dict[str, Any] = {
            "run_id": int(run.id),
            "case_id": int(case.get("id") or 0) or None,
            "case_key": str(case.get("case_key") or ""),
            "case_name": str(case.get("name") or ""),
            "category": str(case.get("category") or ""),
            "order_index": int(case.get("order_index") or 0),
            "question": question,
            "trial_index": int(trial_index),
            "passed": bool(passed),
            "score": round(float(score), 4),
            "answer": answer,
            "retrieved_contexts": retrieval_contexts,
            "deterministic_checks": checks_results,
            "judge_scores": judge_scores,
            "metrics": metrics,
            "trace": trace,
            "contexts_by_source": contexts_by_source,
            "slices": slices,
            "case_snapshot": snapshot,
            "error_msg": error_msg,
        }
        await self._repo.insert_result(**values)
        await self._repo.increment_progress(int(run.id))
        return values
