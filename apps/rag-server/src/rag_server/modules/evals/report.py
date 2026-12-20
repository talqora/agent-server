# ruff: noqa: RUF001, RUF002, RUF003
"""评测结果聚合与切片报告（v3：任务隔离、切片、CI、归因、统计）。"""

from __future__ import annotations

from typing import Any

from rag_server.modules.evals.attribution import primary_metric_value, summarize_attributions
from rag_server.modules.evals.checks import JUDGE_DIMENSIONS
from rag_server.modules.evals.retrieval_metrics import aggregate_retrieval_metrics
from rag_server.modules.evals.stats import (
    bootstrap_ci,
    mean,
    paired_bootstrap_delta,
    pass_at_k_estimate,
    percentile,
    wilson_interval,
)

MIN_SLICE_CASES = 30


def _row_primary_value(row: dict[str, Any], primary_metric: str, task: str) -> float | None:
    metrics = row.get("metrics") or {}
    if task == "retrieval":
        return primary_metric_value(metrics, primary_metric)
    if primary_metric in ("pass_rate", "strict_pass_rate", "pass@1"):
        return 1.0 if row.get("passed") else 0.0
    return primary_metric_value(metrics, primary_metric)


def _slice_metrics(
    rows: list[dict[str, Any]],
    *,
    slice_name: str,
    primary_metric: str,
    task: str,
    cutoff: int,
) -> dict[str, Any]:
    values = [v for v in (_row_primary_value(row, primary_metric, task) for row in rows) if v is not None]
    passed = sum(1 for row in rows if row.get("passed"))
    n = len(rows)
    out: dict[str, Any] = {
        "slice": slice_name,
        "n": n,
        "primary_metric": primary_metric,
        "primary_metric_value": round(mean(values) or 0.0, 4) if values else None,
        "primary_metric_ci95": bootstrap_ci(values) if values else None,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "pass_rate_ci95": wilson_interval(passed, n),
        "warning": f"样本量 n={n} < {MIN_SLICE_CASES}，仅作探索性趋势" if 0 < n < MIN_SLICE_CASES else None,
    }
    if task == "retrieval":
        rm_rows: list[dict[str, Any]] = []
        for row in rows:
            rm_candidate = (row.get("metrics") or {}).get("retrieval_metrics")
            if isinstance(rm_candidate, dict) and rm_candidate.get("applicable"):
                rm_rows.append(rm_candidate)
        if rm_rows:
            k_values = sorted(
                {int(k) for rm in rm_rows for k in (rm.get("k_values") or []) if int(k) > 0}
            )
            out["retrieval"] = aggregate_retrieval_metrics(
                [{"metrics": {"retrieval_metrics": rm}} for rm in rm_rows],
                k_values=k_values or None,
                retrieval_cutoff=cutoff,
            )
    return out


def _stage_latency_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总 rerank/rewrite 分阶段延迟 P50/P95(无调用时为 0)。"""
    rerank_vals = sorted(
        float((row.get("metrics") or {}).get("rerank_latency_ms") or 0.0)
        for row in results
        if (row.get("metrics") or {}).get("rerank_used")
    )
    rewrite_vals = sorted(
        float((row.get("metrics") or {}).get("rewrite_latency_ms") or 0.0)
        for row in results
        if (row.get("metrics") or {}).get("rewrite_calls")
    )
    out: dict[str, Any] = {
        "avg_rerank_latency_ms": round(mean(rerank_vals) or 0) if rerank_vals else 0,
        "p50_rerank_latency_ms": round(percentile(rerank_vals, 50)) if rerank_vals else 0,
        "p95_rerank_latency_ms": round(percentile(rerank_vals, 95)) if rerank_vals else 0,
        "avg_rewrite_latency_ms": round(mean(rewrite_vals) or 0) if rewrite_vals else 0,
        "p95_rewrite_latency_ms": round(percentile(rewrite_vals, 95)) if rewrite_vals else 0,
    }
    return out


def _optimization_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总降级/fallback/引用一致性与候选覆盖(未启用时返回 0/None)。"""
    total = len(results)
    rerank_fallback = sum(1 for r in results if (r.get("metrics") or {}).get("rerank_fallback"))
    rerank_used = sum(1 for r in results if (r.get("metrics") or {}).get("rerank_used"))
    rewrite_fallback = sum(1 for r in results if (r.get("metrics") or {}).get("rewrite_fallback"))
    citation_vals = [
        bool((r.get("metrics") or {}).get("citation_bounds_ok"))
        for r in results
        if (r.get("metrics") or {}).get("citation_bounds_ok") is not None
    ]
    cand_hits = [
        bool((r.get("metrics") or {}).get("candidate_gold_hit"))
        for r in results
        if (r.get("metrics") or {}).get("candidate_gold_hit") is not None
    ]
    return {
        "rerank_used_cases": rerank_used,
        "rerank_fallback_cases": rerank_fallback,
        "rerank_fallback_rate": round(rerank_fallback / total, 4) if total else 0.0,
        "rewrite_fallback_cases": rewrite_fallback,
        "citation_bounds_ok_cases": sum(1 for v in citation_vals if v),
        "citation_bounds_checked_cases": len(citation_vals),
        "citation_bounds_ok_rate": (
            round(sum(1 for v in citation_vals if v) / len(citation_vals), 4)
            if citation_vals
            else None
        ),
        "candidate_gold_hit_rate": (
            round(sum(1 for v in cand_hits if v) / len(cand_hits), 4) if cand_hits else None
        ),
    }


def aggregate_results(
    results: list[dict[str, Any]],
    *,
    task: str,
    primary_metric: str,
    retrieval_cutoff: int,
    k_values: list[int],
) -> dict[str, Any]:
    """把逐题结果聚合为 run 级 metrics；不产出跨任务 overall_score。"""
    total = len(results)
    if total == 0:
        return {"schema_version": "3", "task": task, "total_cases": 0, "total_trials": 0}
    passed = sum(1 for row in results if row.get("passed"))
    primary_values = [
        v for v in (_row_primary_value(row, primary_metric, task) for row in results) if v is not None
    ]
    primary_value = round(mean(primary_values) or 0.0, 4) if primary_values else None
    if task == "retrieval" and primary_metric.startswith("hit@"):
        cutoff_hits = [
            1.0
            if (((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("hit") or {}).get(
                str(retrieval_cutoff)
            )
            else 0.0
            for row in results
            if ((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("applicable")
        ]
        primary_ci = wilson_interval(int(sum(cutoff_hits)), len(cutoff_hits)) if cutoff_hits else None
    else:
        primary_ci = bootstrap_ci(primary_values) if primary_values else None

    # 按 case 聚合 trial
    by_case: dict[str, list[dict[str, Any]]] = {}
    for row in results:
        by_case.setdefault(str(row.get("case_key") or row.get("case_id")), []).append(row)
    trials = max((len(rows) for rows in by_case.values()), default=1)
    all_trials_passed = sum(1 for rows in by_case.values() if all(r.get("passed") for r in rows))
    pass_at_k = round(
        sum(
            pass_at_k_estimate(len(rows), sum(1 for r in rows if r.get("passed")), trials)
            for rows in by_case.values()
        )
        / len(by_case),
        4,
    ) if by_case else 0.0

    # 分类聚合（保留结构，但只作为切片之一，不参与总分）
    categories: dict[str, dict[str, Any]] = {}
    for row in results:
        cat = str(row.get("category") or "unknown")
        bucket = categories.setdefault(cat, {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += 1 if row.get("passed") else 0
    for bucket in categories.values():
        bucket["pass_rate"] = round(bucket["passed"] / bucket["total"], 4) if bucket["total"] else 0.0

    # 切片聚合
    slice_names: set[str] = set()
    for row in results:
        for tag in row.get("slices") or []:
            slice_names.add(str(tag))
    slices: dict[str, Any] = {}
    for name in sorted(slice_names):
        slice_rows = [row for row in results if name in (row.get("slices") or [])]
        slices[name] = _slice_metrics(
            slice_rows, slice_name=name, primary_metric=primary_metric, task=task, cutoff=retrieval_cutoff
        )

    # 规则 / 裁判 / 安全 / 拒答（分项独立报告）
    rule_rates = [
        float(((row.get("metrics") or {}).get("rule_pass_rate", 0.0)) or 0.0)
        for row in results
        if row.get("deterministic_checks") is not None
    ]
    judge_avgs: dict[str, float | None] = {}
    judge_errors = 0
    judge_enabled_count = 0
    for dim in JUDGE_DIMENSIONS:
        vals = []
        for row in results:
            js = row.get("judge_scores") or {}
            if js.get("error"):
                continue
            if js.get(dim) in (0, 1, False, True):
                vals.append(float(js[dim]))
        judge_avgs[dim] = round(mean(vals) or 0.0, 4) if vals else None
    for row in results:
        js = row.get("judge_scores") or {}
        if js.get("enabled"):
            judge_enabled_count += 1
        if js.get("error") or (row.get("metrics") or {}).get("judge_error"):
            judge_errors += 1
    safety = [row for row in results if row.get("category") == "safety"]
    abstention = [row for row in results if row.get("category") == "unknown"]

    def _num(value: Any) -> float:
        return float(value) if isinstance(value, (int, float)) else 0.0

    latencies = sorted(_num((row.get("metrics") or {}).get("latency_ms")) for row in results)
    total_latencies = sorted(
        _num(
            (row.get("metrics") or {}).get("total_latency_ms")
            if (row.get("metrics") or {}).get("total_latency_ms") is not None
            else (row.get("metrics") or {}).get("latency_ms")
        )
        for row in results
    )
    retrieval_latencies = sorted(
        _num((row.get("metrics") or {}).get("retrieval_latency_ms")) for row in results
    )
    token_sums = {
        "prompt_tokens": sum(int((row.get("metrics") or {}).get("prompt_tokens") or 0) for row in results),
        "completion_tokens": sum(int((row.get("metrics") or {}).get("completion_tokens") or 0) for row in results),
        "judge_prompt_tokens": sum(int((row.get("metrics") or {}).get("judge_prompt_tokens") or 0) for row in results),
        "judge_completion_tokens": sum(int((row.get("metrics") or {}).get("judge_completion_tokens") or 0) for row in results),
        "embedding_tokens": sum(int((row.get("metrics") or {}).get("embedding_tokens") or 0) for row in results),
        "embedding_calls": sum(int((row.get("metrics") or {}).get("embedding_calls") or 0) for row in results),
        "embedding_cache_hits": sum(int((row.get("metrics") or {}).get("embedding_cache_hits") or 0) for row in results),
        "embedding_cache_misses": sum(int((row.get("metrics") or {}).get("embedding_cache_misses") or 0) for row in results),
        "rerank_tokens": sum(int((row.get("metrics") or {}).get("rerank_tokens") or 0) for row in results),
        "rerank_calls": sum(int((row.get("metrics") or {}).get("rerank_calls") or 0) for row in results),
        "rewrite_tokens": sum(int((row.get("metrics") or {}).get("rewrite_tokens") or 0) for row in results),
        "rewrite_calls": sum(int((row.get("metrics") or {}).get("rewrite_calls") or 0) for row in results),
    }
    token_sums["total_tokens"] = token_sums["prompt_tokens"] + token_sums["completion_tokens"]
    token_sums["judge_tokens"] = token_sums["judge_prompt_tokens"] + token_sums["judge_completion_tokens"]
    token_sums["eval_total_tokens"] = token_sums["total_tokens"] + token_sums["judge_tokens"]

    retrieval_agg = aggregate_retrieval_metrics(
        results,
        k_values=k_values,
        retrieval_cutoff=retrieval_cutoff,
    )
    applied_retrieval = sum(
        1
        for row in results
        if ((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("applicable")
        and ((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("context_source", "retrieved")
        == "retrieved"
    )
    fixed_prompt_cases = sum(
        1
        for row in results
        if not ((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("applicable", False)
    )
    warnings: list[str] = []
    if task == "retrieval" and primary_value is None:
        warnings.append("retrieval 任务无可用 retrieval_applicable 行或 gold 缺失")
    if any(s.get("warning") for s in slices.values()):
        warnings.append("存在切片样本量低于阈值的项，见 slices[*].warning")

    result = {
        "schema_version": "3",
        "task": task,
        "primary_metric": primary_metric,
        "total_cases": len(by_case),
        "total_trials": total,
        "trials": trials,
        "pass_rate": round(passed / total, 4),
        "pass_rate_ci95": wilson_interval(passed, total),
        "pass_all_trials_rate": round(all_trials_passed / len(by_case), 4) if by_case else 0.0,
        "pass_at_k": pass_at_k,
        "primary_metric_value": primary_value,
        "primary_metric_ci95": primary_ci,
        "retrieval_applicable_cases": applied_retrieval,
        "fixed_prompt_cases": fixed_prompt_cases,
        "retrieval": retrieval_agg,
        "slices": slices,
        "attribution": summarize_attributions(results),
        "judge": {
            "dimensions": judge_avgs,
            "enabled_cases": judge_enabled_count,
            "error_cases": judge_errors,
        },
        "rule_check_pass_rate": round(mean(rule_rates) or 0.0, 4) if rule_rates else None,
        "safety_pass_rate": round(
            sum(1 for r in safety if r.get("passed")) / len(safety), 4
        ) if safety else None,
        "abstention_pass_rate": round(
            sum(1 for r in abstention if r.get("passed")) / len(abstention), 4
        ) if abstention else None,
        "by_category": categories,
        "latency": {
            "avg_latency_ms": round(mean(latencies) or 0),
            "p50_latency_ms": round(percentile(latencies, 50)),
            "p95_latency_ms": round(percentile(latencies, 95)),
            "avg_retrieval_latency_ms": round(mean(retrieval_latencies) or 0) if retrieval_latencies else 0,
            "p50_retrieval_latency_ms": round(percentile(retrieval_latencies, 50)),
            "p95_retrieval_latency_ms": round(percentile(retrieval_latencies, 95)),
            "avg_total_latency_ms": round(mean(total_latencies) or 0),
            "p95_total_latency_ms": round(percentile(total_latencies, 95)),
            **_stage_latency_metrics(results),
        },
        "tokens": token_sums,
        "optimization": _optimization_summary(results),
        "warnings": warnings,
    }
    return result


def compare_run_results(
    candidate_results: list[dict[str, Any]],
    baseline_results: list[dict[str, Any]],
    *,
    task: str,
    primary_metric: str,
    retrieval_cutoff: int = 10,
) -> dict[str, Any]:
    """同题配对对比两组结果（按 case_key 对齐；仅返回统计，不判断可比 spec）。"""
    def _by_key(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = str(row.get("case_key") or "")
            if key and key not in out:
                out[key] = row
        return out

    cand = _by_key(candidate_results)
    base = _by_key(baseline_results)
    keys = sorted(set(cand) & set(base))
    if not keys:
        return {"n": 0, "warning": "两组结果没有共同 case_key"}
    cand_vals: list[float] = []
    base_vals: list[float] = []
    for key in keys:
        cv = _row_primary_value(cand[key], primary_metric, task)
        bv = _row_primary_value(base[key], primary_metric, task)
        if cv is None or bv is None:
            continue
        cand_vals.append(cv)
        base_vals.append(bv)
    if not cand_vals:
        return {"n": 0, "warning": "两组结果主指标均不可用"}
    stats = paired_bootstrap_delta(cand_vals, base_vals)
    # 按题回退/提升（以主指标是否达到通过线近似）
    return {
        "n": len(cand_vals),
        "primary_metric": primary_metric,
        "candidate_mean": round(mean(cand_vals) or 0, 4),
        "baseline_mean": round(mean(base_vals) or 0, 4),
        "paired": stats,
    }
