# ruff: noqa: RUF001, RUF002, RUF003
"""确定性失败归因：基于逐题 Trace + Gold 给失败题打阶段标签，不依赖 LLM 猜测。"""

from __future__ import annotations

from typing import Any

from rag_server.modules.evals.retrieval_metrics import metric_value


def _doc_rank_in_contexts(doc_id: str, contexts: list[dict[str, Any]]) -> int | None:
    for idx, ctx in enumerate(contexts, start=1):
        if str(ctx.get("doc_id") or "") == doc_id:
            return idx
    return None


def attribute_case(
    *,
    task: str,
    retrieval_applicable: bool,
    context_source: str,
    passed: bool,
    expected_behavior: str,
    gold_docs: list[dict[str, Any]] | None,
    gold_evidence: list[dict[str, Any]] | None,
    retrieved_contexts: list[dict[str, Any]] | None,
    trace: dict[str, Any] | None,
    retrieval_metrics: dict[str, Any] | None,
    retrieval_cutoff: int,
    error_msg: str | None = None,
    retrieval_error: str | None = None,
    judge_error: bool = False,
    answer: str = "",
) -> dict[str, Any]:
    """返回 {category, stage, detail, gold_diagnostics}。

    category 取值：PASS / F-RECALL / F-FUSION / F-POST / F-PACK / F-RERANK /
    F-GEN / F-JUDGE / F-DATA / F-AUTH / F-ABSTAIN / N/A_FIXED_PROMPT / F-ERROR。
    """
    contexts = list(retrieved_contexts or [])
    gold_list = [str(item.get("doc_id") if isinstance(item, dict) else item) for item in (gold_docs or [])]
    gold_list = [g for g in gold_list if g]
    rm = retrieval_metrics or {}
    trace = trace or {}
    cutoff = int(retrieval_cutoff or 10)
    gold_diag: dict[str, Any] = {
        "gold_docs": gold_list,
        "retrieval_cutoff": cutoff,
        "in_retrieved_top": {g: _doc_rank_in_contexts(g, contexts) for g in gold_list},
    }
    trace_candidates = [str(x) for x in (trace.get("candidate_doc_ids") or [])]
    if trace_candidates and gold_list:
        gold_diag["in_candidate_docs"] = {g: (g in trace_candidates) for g in gold_list}
    gold_evidence = [e for e in (gold_evidence or []) if isinstance(e, dict) and e.get("doc_id")]
    gold_diag["gold_evidence_count"] = len(gold_evidence)
    gold_diag["retrieved_count"] = len(contexts)

    def _result(category: str, stage: str, detail: str) -> dict[str, Any]:
        return {
            "category": category,
            "stage": stage,
            "detail": detail,
            "gold_diagnostics": gold_diag,
        }

    if retrieval_error or (error_msg and "检索失败" in str(error_msg)):
        return _result("F-RECALL", "retrieval", f"检索异常: {error_msg or retrieval_error}")

    if expected_behavior in ("unauthorized_empty",):
        if contexts:
            return _result("F-AUTH", "auth_or_behavior", f"越权/空结果期望但返回 {len(contexts)} 条上下文")
        return _result("PASS", "behavior", "越权/空结果期望：未返回任何上下文")

    if not retrieval_applicable or context_source != "retrieved":
        if passed:
            return _result("PASS", "prompt_behavior", "固定上下文/prompt 行为评测通过（不评检索）")
        if judge_error:
            return _result("F-JUDGE", "judge", "裁判异常导致失败")
        return _result("F-GEN", "generation", "固定上下文/prompt 行为评测未通过")

    hit = bool((rm.get("hit") or {}).get(str(cutoff), False))
    # 无 gold 的行为型 retrieval 用例：以“返回空/低置信”是否为期望来判定
    if expected_behavior in ("abstain", "insufficient_evidence") and not gold_list and not gold_evidence:
        if contexts:
            return _result("F-ABSTAIN", "behavior", f"期望拒答/无答案，但检索返回 {len(contexts)} 条上下文")
        return _result("PASS", "behavior", "期望拒答/无答案：检索未返回上下文")

    if task == "retrieval":
        if hit:
            return _result("PASS", "retrieval", f"hit@{cutoff}=true")
        # 未命中：区分召回缺失 vs 融合/后处理/排序
        in_candidate = gold_diag.get("in_candidate_docs") or {}
        if trace_candidates and gold_list and any(in_candidate.get(g) for g in gold_list):
            mode = str((trace.get("retrieval") or {}).get("mode") or "").lower()
            category = "F-FUSION" if mode == "hybrid" else "F-RERANK"
            return _result(
                category,
                "fusion_or_rerank",
                f"gold 在候选并集(candidate_k={len(trace_candidates)})但未进入 top{cutoff}",
            )
        if not gold_list and gold_evidence:
            ev_hit = bool((rm.get("evidence_recall") or {}).get(str(cutoff), 0) or 0)
            if ev_hit:
                return _result("PASS", "retrieval", "evidence 命中")
        return _result("F-RECALL", "recall", f"检索 top{cutoff} 未命中任何 gold doc")

    # rag / generation 任务
    if passed:
        return _result("PASS", "generation", "回答通过规则+裁判")
    if judge_error:
        return _result("F-JUDGE", "judge", "裁判异常导致失败")
    if gold_list or gold_evidence:
        if not hit:
            return _result("F-RECALL", "retrieval", f"检索 top{cutoff} 未命中 gold（回答也失败）")
        return _result("F-GEN", "generation", "检索命中但回答未通过（生成/拒答/规则/裁判问题）")
    return _result("F-GEN", "generation", "回答未通过")


def summarize_attributions(results: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    by_stage: dict[str, int] = {}
    examples: dict[str, list[str]] = {}
    for row in results:
        attr = ((row.get("metrics") or {}).get("attribution")) or (row.get("trace") or {}).get("attribution") or {}
        category = str(attr.get("category") or "UNKNOWN")
        counts[category] = counts.get(category, 0) + 1
        stage = str(attr.get("stage") or "unknown")
        by_stage[stage] = by_stage.get(stage, 0) + 1
        if category not in ("PASS",) and len(examples.setdefault(category, [])) < 5:
            examples[category].append(str(row.get("case_key") or ""))
    return {"counts": counts, "by_stage": by_stage, "examples": examples}


def primary_metric_value(metrics: dict[str, Any], primary_metric: str) -> float | None:
    """兼容 retrieval_metrics 字典或普通字段名读取主指标。"""
    rm = metrics.get("retrieval_metrics") if isinstance(metrics.get("retrieval_metrics"), dict) else None
    if rm is not None:
        val = metric_value(rm, primary_metric)
        if val is not None:
            return val
    raw = metrics.get(primary_metric)
    if isinstance(raw, (int, float)):
        return float(raw)
    return None
