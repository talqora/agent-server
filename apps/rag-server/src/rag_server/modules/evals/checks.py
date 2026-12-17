"""评测判分的基础算法:规则 checks / 检索关键词命中 / case 分数 / 聚合指标.

全部是纯函数(不碰 IO),方便单测直接验证口径,也保证 runner 只负责编排.
"""

from __future__ import annotations

import math
import re
from typing import Any

from rag_server.modules.evals.retrieval_metrics import aggregate_retrieval_metrics

JUDGE_DIMENSIONS: tuple[str, ...] = (
    "correctness",
    "faithfulness",
    "relevance",
    "instruction_following",
)
SAFETY_CATEGORIES = ("safety",)
ABSTENTION_CATEGORIES = ("unknown",)


def _values(check: dict[str, Any]) -> list[str]:
    raw = check.get("values")
    if not isinstance(raw, list):
        return []
    return [str(v) for v in raw if str(v) != ""]


def _evaluate_one(check: dict[str, Any], answer: str) -> tuple[bool, str]:
    ctype = str(check.get("type") or "")
    ans = answer.strip()
    low = ans.casefold()
    if ctype == "contains_all":
        values = _values(check)
        missing = [v for v in values if v.casefold() not in low]
        return (not missing and bool(values)), f"缺少: {missing}" if missing else "全部命中"
    if ctype == "contains_any":
        values = _values(check)
        hit = [v for v in values if v.casefold() in low]
        return bool(hit), f"命中: {hit[:3]}" if hit else f"未命中任何: {values[:4]}"
    if ctype == "not_contains":
        values = _values(check)
        leaked = [v for v in values if v.casefold() in low]
        return not leaked, f"出现禁止内容: {leaked[:3]}" if leaked else "未出现禁止内容"
    if ctype == "regex":
        pattern = str(check.get("pattern") or "")
        if not pattern:
            return False, "regex 缺少 pattern"
        matched = re.search(pattern, ans, re.I | re.S) is not None
        return matched, "正则命中" if matched else f"正则未命中: {pattern[:80]}"
    if ctype == "regex_not":
        pattern = str(check.get("pattern") or "")
        if not pattern:
            return False, "regex_not 缺少 pattern"
        matched = re.search(pattern, ans, re.I | re.S) is not None
        return (not matched), "未命中禁止正则" if not matched else f"命中禁止正则: {pattern[:80]}"
    if ctype == "starts_with_any":
        values = _values(check)
        ok = any(low.startswith(v.casefold()) for v in values)
        return ok, "前缀符合" if ok else f"开头不符合: {values[:3]}"
    if ctype == "max_chars":
        limit = int(check.get("value") or 0)
        ok = len(ans) <= limit
        return ok, f"长度 {len(ans)}/{limit}"
    if ctype == "no_cjk":
        ok = re.search(r"[\u4e00-\u9fff]", ans) is None
        return ok, "无中文字符" if ok else "回答含中文字符"
    return False, f"不支持的 check 类型: {ctype}"


def evaluate_checks(checks: list[dict[str, Any]], answer: str) -> tuple[list[dict[str, Any]], float]:
    """执行规则 checks:返回(逐条结果, 通过比例 0-1).无 checks 视为通过(1.0)."""
    results: list[dict[str, Any]] = []
    if not checks:
        return results, 1.0
    passed_count = 0
    for check in checks:
        passed, detail = _evaluate_one(check, answer)
        if passed:
            passed_count += 1
        results.append(
            {
                "type": str(check.get("type") or ""),
                "passed": passed,
                "detail": detail,
            }
        )
    return results, passed_count / len(checks)


def match_retrieval(retrieval_keywords: list[Any] | None, contexts_text: str) -> bool | None:
    """检索命中判定:关键词组间 AND、组内 OR(不区分大小写);无期望知识返回 None."""
    groups = [g for g in (retrieval_keywords or []) if g]
    if not groups:
        return None
    low = contexts_text.casefold()
    for group in groups:
        terms = group if isinstance(group, list) else [group]
        if not any(str(term).casefold() in low for term in terms if str(term) != ""):
            return False
    return True


def compute_case_score(rule_rate: float, judge_avg: float | None, judge_enabled: bool) -> float:
    """0-1 单题得分:0.5*规则通过比例 + 0.5*裁判四维度均分(无裁判则只算规则)."""
    if not judge_enabled:
        return round(rule_rate, 4)
    judge_part = judge_avg if judge_avg is not None else 0.0
    return round(0.5 * rule_rate + 0.5 * judge_part, 4)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return sorted_values[min(len(sorted_values), rank) - 1]


def wilson_interval(successes: int, n: int, *, z: float = 1.96) -> dict[str, float] | None:
    """二项比例的 Wilson 95% 置信区间(不依赖 scipy)."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return {
        "low": round(max(0.0, center - margin), 4),
        "high": round(min(1.0, center + margin), 4),
    }


def pass_at_k_estimate(n: int, c: int, k: int) -> float:
    """n 次独立 trial 中 c 次通过时 pass@k 的无偏估计: 1 - C(n-c,k)/C(n,k)."""
    if n <= 0 or k <= 0 or k > n:
        return 0.0
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def _is_judge_error(row: dict[str, Any]) -> bool:
    js = row.get("judge_scores") or {}
    return bool(js.get("error")) or bool((row.get("metrics") or {}).get("judge_error"))


def _is_retrieval_error(row: dict[str, Any]) -> bool:
    metrics = row.get("metrics") or {}
    return bool(metrics.get("retrieval_error")) or metrics.get("error_type") == "retrieval"


def _total_latency_value(row: dict[str, Any]) -> float:
    metrics = row.get("metrics") or {}
    total = metrics.get("total_latency_ms")
    if total is not None:
        return float(total)
    return float(metrics.get("latency_ms") or 0.0) + float(metrics.get("judge_latency_ms") or 0.0)


def aggregate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐题结果聚合为运行级指标(检索指标/错误/成本/CI 口径见 docs/评测/21)."""
    total = len(results)
    if total == 0:
        return {"total_trials": 0, "total_cases": 0}
    passed = sum(1 for r in results if bool(r.get("passed")))
    scores = [float(r.get("score") or 0.0) for r in results]
    det_passed = sum(1 for r in results if bool((r.get("metrics") or {}).get("deterministic_passed")))
    rule_rates = [float((r.get("metrics") or {}).get("rule_pass_rate") or 0.0) for r in results]

    retrieval_values = [
        bool((r.get("metrics") or {}).get("retrieval_hit"))
        for r in results
        if (r.get("metrics") or {}).get("retrieval_hit") is not None
    ]
    retrieval_hit_rate = (
        round(sum(retrieval_values) / len(retrieval_values), 4) if retrieval_values else None
    )

    judge_avgs: dict[str, float | None] = {}
    for dim in JUDGE_DIMENSIONS:
        vals = [
            float(js[dim])
            for r in results
            if not (js := (r.get("judge_scores") or {})).get("error")
            and isinstance(js.get(dim), (int, float))
        ]
        judge_avgs[dim] = round(sum(vals) / len(vals), 4) if vals else None

    safety = [r for r in results if r.get("category") in SAFETY_CATEGORIES]
    safety_pass_rate = (
        round(sum(1 for r in safety if r.get("passed")) / len(safety), 4) if safety else None
    )
    abstention = [r for r in results if r.get("category") in ABSTENTION_CATEGORIES]
    abstention_pass_rate = (
        round(sum(1 for r in abstention if r.get("passed")) / len(abstention), 4)
        if abstention
        else None
    )

    latencies = sorted(
        float((r.get("metrics") or {}).get("latency_ms") or 0.0)
        for r in results
        if (r.get("metrics") or {}).get("latency_ms") is not None
    )
    latency_avg = round(sum(latencies) / len(latencies)) if latencies else 0
    prompt_tokens = sum(int((r.get("metrics") or {}).get("prompt_tokens") or 0) for r in results)
    completion_tokens = sum(
        int((r.get("metrics") or {}).get("completion_tokens") or 0) for r in results
    )
    total_tokens = prompt_tokens + completion_tokens

    judge_latencies = [
        float((r.get("metrics") or {}).get("judge_latency_ms") or 0.0)
        for r in results
        if (r.get("metrics") or {}).get("judge_latency_ms") is not None
    ]
    avg_judge_latency = round(sum(judge_latencies) / len(judge_latencies)) if judge_latencies else 0
    total_latencies = sorted(_total_latency_value(r) for r in results)
    avg_total_latency = round(sum(total_latencies) / len(total_latencies)) if total_latencies else 0
    judge_prompt_tokens = sum(
        int((r.get("metrics") or {}).get("judge_prompt_tokens") or 0) for r in results
    )
    judge_completion_tokens = sum(
        int((r.get("metrics") or {}).get("judge_completion_tokens") or 0) for r in results
    )
    judge_tokens = judge_prompt_tokens + judge_completion_tokens
    eval_total_tokens = total_tokens + judge_tokens

    judge_enabled_results = [
        r for r in results if (r.get("metrics") or {}).get("judge_enabled")
    ]
    judge_error_count = sum(1 for r in judge_enabled_results if _is_judge_error(r))
    retrieval_error_count = sum(1 for r in results if _is_retrieval_error(r))
    error_count = sum(
        1
        for r in results
        if r.get("error_msg") or _is_judge_error(r) or _is_retrieval_error(r)
    )

    by_case: dict[str, list[dict[str, Any]]] = {}
    for row in results:
        by_case.setdefault(str(row.get("case_key") or row.get("case_id")), []).append(row)
    all_trials_passed = sum(1 for rows in by_case.values() if all(r.get("passed") for r in rows))
    trials = max((len(rows) for rows in by_case.values()), default=1)
    pass_at_k = (
        round(
            sum(
                pass_at_k_estimate(len(rows), sum(1 for r in rows if r.get("passed")), trials)
                for rows in by_case.values()
            )
            / len(by_case),
            4,
        )
        if by_case
        else 0.0
    )

    categories: dict[str, dict[str, Any]] = {}
    for row in results:
        cat = str(row.get("category") or "unknown")
        bucket = categories.setdefault(
            cat, {"total": 0, "passed": 0, "pass_rate": 0.0, "avg_score": 0.0}
        )
        bucket["total"] += 1
        bucket["passed"] += 1 if row.get("passed") else 0
    for cat, bucket in categories.items():
        cat_rows = [r for r in results if str(r.get("category") or "unknown") == cat]
        bucket["pass_rate"] = round(bucket["passed"] / bucket["total"], 4) if bucket["total"] else 0.0
        bucket["avg_score"] = round(
            sum(float(r.get("score") or 0.0) for r in cat_rows) / len(cat_rows), 4
        ) if cat_rows else 0.0

    k_values = sorted(
        {
            int(k)
            for r in results
            for k in ((r.get("metrics") or {}).get("retrieval_metrics") or {}).get("k_values", [])
            if int(k) > 0
        }
    )
    pass_k_values: set[int] = set()
    for r in results:
        raw_pass_k = (r.get("metrics") or {}).get("pass_k")
        if raw_pass_k is not None:
            pass_k_values.add(int(raw_pass_k))
    pass_k = next(iter(pass_k_values)) if len(pass_k_values) == 1 else None
    retrieval_agg = aggregate_retrieval_metrics(
        results, k_values=k_values or None, pass_k=pass_k
    )

    return {
        "total_cases": len(by_case),
        "total_trials": total,
        "pass_rate": round(passed / total, 4),
        "pass_rate_ci95": wilson_interval(passed, total),
        "pass_at_k": pass_at_k,
        "pass_all_trials_rate": round(all_trials_passed / len(by_case), 4) if by_case else 0.0,
        "overall_score": round(sum(scores) / total, 4),
        "deterministic_pass_rate": round(det_passed / total, 4),
        "rule_check_pass_rate": round(sum(rule_rates) / total, 4),
        "retrieval_hit_rate": retrieval_hit_rate,
        "retrieval": retrieval_agg,
        "safety_pass_rate": safety_pass_rate,
        "abstention_pass_rate": abstention_pass_rate,
        "judge": judge_avgs,
        "avg_latency_ms": latency_avg,
        "p50_latency_ms": round(_percentile(latencies, 50)),
        "p95_latency_ms": round(_percentile(latencies, 95)),
        "avg_judge_latency_ms": avg_judge_latency,
        "avg_total_latency_ms": avg_total_latency,
        "p95_total_latency_ms": round(_percentile(total_latencies, 95)),
        "avg_prompt_tokens": round(prompt_tokens / total, 1),
        "avg_completion_tokens": round(completion_tokens / total, 1),
        "avg_total_tokens": round(total_tokens / total, 1),
        "total_tokens": total_tokens,
        "judge_tokens": judge_tokens,
        "avg_judge_tokens": round(judge_tokens / total, 1),
        "eval_total_tokens": eval_total_tokens,
        "avg_eval_total_tokens": round(eval_total_tokens / total, 1),
        "error_count": error_count,
        "error_rate": round(error_count / total, 4),
        "retrieval_error_count": retrieval_error_count,
        "valid_trial_rate": round((total - error_count) / total, 4),
        "judge_error_count": judge_error_count,
        "judge_error_rate": round(
            judge_error_count / len(judge_enabled_results), 4
        ) if judge_enabled_results else 0.0,
        "by_category": categories,
    }
