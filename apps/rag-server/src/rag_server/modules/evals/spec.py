# ruff: noqa: RUF002
"""评测规格（eval_spec）构建与指纹。"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from rag_server.settings import Settings


def _code_version() -> dict[str, str]:
    return {
        "git_sha": str(os.environ.get("GIT_SHA") or os.environ.get("CODE_VERSION") or "NOT_VERIFIED"),
        "rag_server_version": _package_version(),
    }


def _package_version() -> str:
    try:
        from rag_server import __version__

        return str(__version__)
    except Exception:
        return "unknown"


def _judge_config(settings: Settings, llm: Any) -> dict[str, Any]:
    from rag_server.modules.evals.judge import JUDGE_SYSTEM_PROMPT

    judge_model = str(getattr(settings, "eval_judge_model", "") or "")
    answer_model = str(getattr(llm, "chat_model", "") or "")
    independent = bool(
        judge_model
        and judge_model != answer_model
        and (settings.eval_judge_base_url or settings.resolved_llm_base_url)
        and (settings.eval_judge_api_key or settings.llm_api_key)
    )
    return {
        "model": judge_model or answer_model,
        "requested_independent": independent,
        "prompt_hash": hashlib.sha256(JUDGE_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:16],
        "rubric_version": "v1",
    }


def compute_spec_hash(spec: dict[str, Any]) -> str:
    payload = {k: v for k, v in spec.items() if k not in ("spec_hash",)}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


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
            "trials": int(trials),
            "seed": int(options.get("seed") or 0),
        },
        "options": dict(options),
    }
    spec["spec_hash"] = compute_spec_hash(spec)
    spec["target"]["spec_hash"] = spec["spec_hash"]
    return spec
