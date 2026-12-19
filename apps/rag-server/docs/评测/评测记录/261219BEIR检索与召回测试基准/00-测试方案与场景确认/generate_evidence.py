#!/usr/bin/env python3
"""从导出的逐题归档生成机器可读证据链审计 archive/evidence_chain_audit.json。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
MANIFEST = RECORD / "00-测试方案与场景确认" / "run_manifest.json"


def compact_case(row: dict[str, Any], label: str, run_id: int) -> dict[str, Any]:
    metrics = row.get("metrics") or {}
    rm = metrics.get("retrieval_metrics") or {}
    attr = row.get("attribution") or metrics.get("attribution") or {}
    gd = attr.get("gold_diagnostics") or {}
    trace = row.get("trace") or {}
    ret = trace.get("retrieval") or {}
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
            }
            for ctx in contexts[:10]
        ],
        "hit10": (rm.get("hit") or {}).get("10"),
        "hit1": (rm.get("hit") or {}).get("1"),
        "recall10": (rm.get("recall") or {}).get("10"),
        "ndcg10": (rm.get("ndcg") or {}).get("10"),
        "mrr": rm.get("mrr"),
        "evidenceRecall10": (rm.get("evidence_recall") or {}).get("10"),
        "attribution": {
            "category": attr.get("category"),
            "stage": attr.get("stage"),
            "detail": attr.get("detail"),
        },
        "goldDiagnostics": gd,
        "traceSummary": {
            "mode": ret.get("mode"),
            "includeTitle": ret.get("include_title"),
            "candidateK": ret.get("candidate_k"),
            "rrfK": ret.get("rrf_k"),
            "index": ret.get("index"),
            "prepare": ret.get("prepare"),
            "queryEmbed": ret.get("query_embed"),
            "timingsMs": ret.get("timings_ms"),
            "candidateDocCount": len(trace.get("candidate_doc_ids") or []),
        },
    }


def main() -> int:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runs = manifest.get("runs") or []
    out_runs = []
    hit_by_label: dict[str, set[str]] = {}
    for entry in runs:
        label = entry["label"]
        run_id = int(entry["finalRunId"])
        rows = [
            json.loads(line)
            for line in (ARCHIVE / f"run_{run_id}_results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        cases = [compact_case(r, label, run_id) for r in rows]
        hit_by_label[label] = {str(c["caseKey"]) for c in cases if c.get("hit10")}
        all_keys = {str(c["caseKey"]) for c in cases}
        out_runs.append(
            {
                "label": label,
                "runId": run_id,
                "specHash": entry.get("finalSpecHash"),
                "totalCases": len(cases),
                "hit10Cases": len(hit_by_label[label]),
                "miss10Cases": len(all_keys - hit_by_label[label]),
                "cases": cases,
            }
        )
    if hit_by_label:
        common_hit = set.intersection(*hit_by_label.values())
        keys = set()
        for entry in runs:
            rid = int(entry["finalRunId"])
            rows = [
                json.loads(line)
                for line in (ARCHIVE / f"run_{rid}_results.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            keys |= {str(r.get("caseKey")) for r in rows}
        all_miss = sorted(k for k in keys if not any(k in hit_by_label[lbl] for lbl in hit_by_label))
        summary = {
            "runCount": len(out_runs),
            "caseCount": len(keys),
            "allRunsHitCases": len(common_hit),
            "allRunsMissCases": len(all_miss),
            "allRunsMissKeys": all_miss[:100],
            "perRunHit10": {lbl: len(v) for lbl, v in hit_by_label.items()},
        }
    else:
        summary = {}
    payload = {
        "policy": "证据链字段：原始问题/切片/gold → 检索 top10/候选 trace → 指标与确定性归因；数据全部来自真实归档逐题 JSONL",
        "summary": summary,
        "runs": out_runs,
    }
    (ARCHIVE / "evidence_chain_audit.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote evidence_chain_audit.json", summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
