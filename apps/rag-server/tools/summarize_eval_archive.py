# ruff: noqa: RUF002
"""从导出的 eval archive 生成分析汇总 JSON（供评测记录文档使用）。"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any


def _load_run(archive: Path, run_id: int) -> dict[str, Any]:
    report = json.loads((archive / f"run_{run_id}_report.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (archive / f"run_{run_id}_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return {"report": report, "rows": rows}


def _hitmap(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        rm = ((row.get("metrics") or {}).get("retrieval_metrics")) or {}
        out[str(row.get("caseKey"))] = {
            "hit10": bool((rm.get("hit") or {}).get("10")),
            "hit1": bool((rm.get("hit") or {}).get("1")),
            "recall10": (rm.get("recall") or {}).get("10"),
            "ndcg10": (rm.get("ndcg") or {}).get("10"),
            "mrr": rm.get("mrr"),
            "evidence_recall10": (rm.get("evidence_recall") or {}).get("10"),
            "question": row.get("question"),
            "slices": row.get("slices") or [],
            "gold_docs": ((row.get("attribution") or {}).get("gold_diagnostics") or {}).get(
                "gold_docs", []
            ),
            "retrieved_docs": [
                ctx.get("doc_id") for ctx in (row.get("retrievedContexts") or [])
            ],
            "attribution": row.get("attribution"),
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True)
    parser.add_argument("--runs", nargs="+", type=int, required=True)
    parser.add_argument("--labels", nargs="+", required=True)
    parser.add_argument("--baseline", type=int, default=None)
    args = parser.parse_args()
    archive = Path(args.archive)
    runs = {rid: _load_run(archive, rid) for rid in args.runs}
    labels = dict(zip(args.runs, args.labels, strict=True))
    overall: dict[str, Any] = {}
    slices: dict[str, Any] = {}
    attribution: dict[str, Any] = {}
    distinct_docs: dict[str, Any] = {}
    hitmaps: dict[int, dict[str, Any]] = {}
    for rid, payload in runs.items():
        label = labels[rid]
        metrics = payload["report"].get("metrics") or {}
        retrieval = metrics.get("retrieval") or {}
        hitmaps[rid] = _hitmap(payload["rows"])
        overall[label] = {
            "runId": rid,
            "specHash": metrics.get("spec_hash"),
            "target": metrics.get("target"),
            "dataset": metrics.get("dataset"),
            "primaryMetric": metrics.get("primary_metric"),
            "primaryMetricValue": metrics.get("primary_metric_value"),
            "primaryMetricCI95": metrics.get("primary_metric_ci95"),
            "passRate": metrics.get("pass_rate"),
            "passRateCI95": metrics.get("pass_rate_ci95"),
            "hit": retrieval.get("hit"),
            "recall": retrieval.get("recall"),
            "precision": retrieval.get("precision"),
            "ndcg": retrieval.get("ndcg"),
            "mrr": retrieval.get("mrr"),
            "map": retrieval.get("map"),
            "fullRecall": retrieval.get("full_recall"),
            "evidenceRecall": retrieval.get("evidence_recall"),
            "evidencePrecision": retrieval.get("evidence_precision"),
            "latency": metrics.get("latency"),
            "tokens": metrics.get("tokens"),
            "indexBuild": metrics.get("index_build"),
            "warnings": metrics.get("warnings"),
        }
        slices[label] = {
            name: {
                "n": value.get("n"),
                "passed": value.get("passed"),
                "pass_rate": value.get("pass_rate"),
                "primary_metric_value": value.get("primary_metric_value"),
                "primary_metric_ci95": value.get("primary_metric_ci95"),
                "pass_rate_ci95": value.get("pass_rate_ci95"),
                "warning": value.get("warning"),
                "retrieval": value.get("retrieval"),
            }
            for name, value in (metrics.get("slices") or {}).items()
        }
        attribution[label] = metrics.get("attribution")
        dd = [
            len({ctx.get("doc_id") for ctx in (row.get("retrievedContexts") or [])})
            for row in payload["rows"]
        ]
        distinct_docs[label] = {
            "mean": round(statistics.mean(dd), 2) if dd else 0,
            "median": statistics.median(dd) if dd else 0,
            "min": min(dd) if dd else 0,
            "max": max(dd) if dd else 0,
        }

    transitions: dict[str, Any] = {}
    for i, rid_a in enumerate(args.runs):
        for rid_b in args.runs[i + 1 :]:
            ha, hb = hitmaps[rid_a], hitmaps[rid_b]
            keys = sorted(set(ha) & set(hb))
            gains = [
                {
                    "caseKey": k,
                    "question": ha[k]["question"],
                    "gold": ha[k]["gold_docs"],
                    "baselineAttribution": (hb[k]["attribution"] or {}).get("category"),
                }
                for k in keys
                if ha[k]["hit10"] and not hb[k]["hit10"]
            ]
            losses = [
                {
                    "caseKey": k,
                    "question": hb[k]["question"],
                    "gold": hb[k]["gold_docs"],
                    "candidateAttribution": (ha[k]["attribution"] or {}).get("category"),
                }
                for k in keys
                if hb[k]["hit10"] and not ha[k]["hit10"]
            ]
            transitions[f"{labels[rid_a]} vs {labels[rid_b]}"] = {
                "gains": len(gains),
                "losses": len(losses),
                "gainExamples": gains[:8],
                "lossExamples": losses[:8],
            }
    allmiss = []
    keys_all = set()
    for rid in args.runs:
        keys_all |= set(hitmaps[rid])
    for key in sorted(keys_all):
        if not any(hitmaps[rid].get(key, {}).get("hit10") for rid in args.runs):
            allmiss.append(
                {
                    "caseKey": key,
                    "question": hitmaps[args.runs[0]][key]["question"],
                    "gold": hitmaps[args.runs[0]][key]["gold_docs"],
                    "slices": hitmaps[args.runs[0]][key]["slices"],
                }
            )
    summary = {
        "runs": {label: rid for rid, label in labels.items()},
        "overall": overall,
        "slices": slices,
        "attribution": attribution,
        "distinct_docs_top10": distinct_docs,
        "transitions": transitions,
        "all_runs_miss": {"count": len(allmiss), "cases": allmiss[:30]},
        "overlap": {
            "cases": len(keys_all),
            "all_runs_hit": sum(
                1
                for key in keys_all
                if all(hitmaps[rid].get(key, {}).get("hit10") for rid in args.runs)
            ),
        },
    }
    (archive / "analysis_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote analysis_summary.json")
    for label, data in overall.items():
        print(
            label,
            "hit@10",
            data["hit"]["10"],
            "ndcg@10",
            data["ndcg"]["10"],
            "ev_recall@10",
            data["evidenceRecall"]["10"],
        )
    print("all_runs_miss", len(allmiss))
    for name, tr in transitions.items():
        print(name, "gains", tr["gains"], "losses", tr["losses"])


if __name__ == "__main__":
    main()
