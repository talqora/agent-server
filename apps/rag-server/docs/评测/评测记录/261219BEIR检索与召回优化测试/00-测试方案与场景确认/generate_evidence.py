#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""从真实归档逐题 JSONL 生成机器可读证据链审计 `archive/evidence_chain_audit.json`。

每道题保留五环可核对证据:
1) 输入/原始事实:caseKey/question/slices/goldDocs/goldEvidence;
2) 检索/融合/精排/打包 trace:query_processing(含 retrieval_query/query_type/guard)、
   candidate_k/route_counts/candidate_doc_ids、rerank(used/fallback/model/tokens)、
   packing(kept_chunk_ids/citation_bounds_ok/docs_covered);
3) 可观察输出:retrievedContexts(top10: rank/doc_id/context_id/chunk_index/title/score);
4) 指标:Hit/Recall/nDCG/MRR/EvidenceRecall/full_recall;
5) 判定与确定性归因:attribution(category/stage/detail + gold_diagnostics)。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"


def _load(run_id: int) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in (ARCHIVE / f"run_{run_id}_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def compact_case(row: dict[str, Any], label: str, run_id: int) -> dict[str, Any]:
    metrics = row.get("metrics") or {}
    rm = metrics.get("retrieval_metrics") or {}
    attr = row.get("attribution") or metrics.get("attribution") or {}
    gd = attr.get("gold_diagnostics") or {}
    trace = row.get("trace") or {}
    ret = trace.get("retrieval") or {}
    prod = ret.get("productions") or {}
    rerank = ret.get("rerank") or trace.get("rerank") or prod.get("rerank") or {}
    qp = ret.get("query_processing") or trace.get("query_processing") or prod.get("query_processing") or {}
    packing = ret.get("packing") or trace.get("packing") or prod.get("packing") or {}
    timings = ret.get("timings_ms") or {}
    contexts = row.get("retrievedContexts") or []
    return {
        "runLabel": label,
        "runId": run_id,
        "caseKey": row.get("caseKey"),
        "question": row.get("question"),
        "slices": row.get("slices") or [],
        "goldDocs": gd.get("gold_docs") or [],
        "retrievedTop": [
            {
                "rank": ctx.get("rank"),
                "docId": ctx.get("doc_id"),
                "contextId": ctx.get("context_id"),
                "chunkIndex": ctx.get("chunk_index"),
                "title": ctx.get("title"),
                "score": ctx.get("score"),
                "sourceType": ctx.get("source_type"),
            }
            for ctx in contexts[:10]
        ],
        "hit10": (rm.get("hit") or {}).get("10"),
        "hit1": (rm.get("hit") or {}).get("1"),
        "recall10": (rm.get("recall") or {}).get("10"),
        "ndcg10": (rm.get("ndcg") or {}).get("10"),
        "mrr": rm.get("mrr"),
        "evidenceRecall10": (rm.get("evidence_recall") or {}).get("10"),
        "fullRecall10": (rm.get("full_recall") or {}).get("10"),
        "attribution": {
            "category": attr.get("category"),
            "stage": attr.get("stage"),
            "detail": attr.get("detail"),
        },
        "goldDiagnostics": gd,
        "traceSummary": {
            "mode": ret.get("mode") or prod.get("mode"),
            "includeTitle": ret.get("include_title"),
            "chunkerVersion": ret.get("chunker_version"),
            "candidateK": ret.get("candidate_k"),
            "rrfK": ret.get("rrf_k"),
            "weights": ret.get("weights") or prod.get("weights"),
            "fusion": ret.get("fusion"),
            "routeCounts": ret.get("route_counts") or prod.get("route_counts"),
            "candidateDocCount": len(trace.get("candidate_doc_ids") or []),
            "candidateDocHitGold": bool(
                set(str(x) for x in (trace.get("candidate_doc_ids") or []))
                & set(str(x) for x in (gd.get("gold_docs") or []))
            ),
            "queryProcessing": qp,
            "rerank": rerank,
            "packing": {
                k: packing.get(k)
                for k in (
                    "kept_count",
                    "docs_covered",
                    "citation_bounds_ok",
                    "dedup_dropped",
                    "doc_cap_dropped",
                    "budget_dropped",
                    "returned_chunk_ids",
                )
            }
            if packing
            else {},
            "timingsMs": timings,
        },
    }


def main() -> int:
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    out_groups: dict[str, Any] = {"beir_official": [], "zh_golden_v0": []}
    hit_by_run: dict[str, set[str]] = {}
    all_keys: set[str] = set()
    for item in cfg["beir_official_runs"]:
        label = item["label"]
        rid = int(item["run_id"])
        rows = _load(rid)
        cases = [compact_case(r, label, rid) for r in rows]
        keys = {str(c["caseKey"]) for c in cases}
        all_keys |= keys
        hit_by_run[label] = {str(c["caseKey"]) for c in cases if c.get("hit10")}
        out_groups["beir_official"].append(
            {
                "label": label,
                "runId": rid,
                "description": item.get("description"),
                "totalCases": len(cases),
                "hit10Cases": len(hit_by_run[label]),
                "miss10Cases": len(keys - hit_by_run[label]),
                "cases": cases,
            }
        )
    for item in cfg["zh_golden_v0_runs"]:
        label = item["label"]
        rid = int(item["run_id"])
        rows = _load(rid)
        cases = [compact_case(r, label, rid) for r in rows]
        keys = {str(c["caseKey"]) for c in cases}
        out_groups["zh_golden_v0"].append(
            {
                "label": label,
                "runId": rid,
                "description": item.get("description"),
                "totalCases": len(cases),
                "hit10Cases": len({c["caseKey"] for c in cases if c.get("hit10")}),
                "miss10Cases": len(keys - {c["caseKey"] for c in cases if c.get("hit10")}),
                "cases": cases,
            }
        )
    base_labels = ["bm25", "dense", "hybrid_title"]
    common_hit = set.intersection(*(hit_by_run[l] for l in base_labels if l in hit_by_run))
    all_miss_base = sorted(k for k in all_keys if all(k not in hit_by_run.get(l, set()) for l in base_labels))
    # 最佳 run 动态取 BEIR 官方 run 中 nDCG@10 最高者(并列/差异不显著时仍标注真实最高)
    best_label = "rerank_qwen3_best"
    try:
        _summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
        _beir_labels = [str(x["label"]) for x in cfg["beir_official_runs"]]
        best_label = max(
            _beir_labels,
            key=lambda lbl: float((_summary["runs"].get(lbl) or {}).get("primaryMetricValue") or 0.0),
        )
    except Exception:
        best_label = "rerank_qwen3_best"
    best_miss = sorted(k for k in all_keys if k not in hit_by_run.get(best_label, set()))
    summary = {
        "beirRunCount": len(out_groups["beir_official"]),
        "zhRunCount": len(out_groups["zh_golden_v0"]),
        "caseCount": len(all_keys),
        "baselineAllMissCount": len(all_miss_base),
        "baselineAllMissKeys": all_miss_base,
        "bestRunLabel": best_label,
        "bestRunMissCount": len(best_miss),
        "bestRunRescuedFromBaselineAllMiss": sorted(k for k in all_miss_base if k in hit_by_run.get(best_label, set())),
        "perRunHit10": {l: len(v) for l, v in hit_by_run.items()},
        "baseCommonHitCount": len(common_hit),
    }
    payload = {
        "policy": "证据链字段:原始问题/切片/gold → 检索/融合/精排/打包 trace → top10 与指标 → 确定性归因;数据全部来自真实归档逐题 JSONL",
        "summary": summary,
        **out_groups,
    }
    (ARCHIVE / "evidence_chain_audit.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote evidence_chain_audit.json", {k: summary[k] for k in ("beirRunCount", "zhRunCount", "baselineAllMissCount", "bestRunMissCount", "bestRunRescuedFromBaselineAllMiss")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
