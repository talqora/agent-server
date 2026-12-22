#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""导出代表案例的全量逐题结果（含 retrieved_contexts.content 原文摘录）用于证据链文档与报告页。

选取与 generate_pages.py 相同的对比对（Q2/S1/R1/C1/R4 vs B0）的最差退化/最大提升题，
从评测 API 拉取原始完整结果（不修改，仅筛选），写入 archive/representative_cases_full.json。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
BASE = "http://localhost:3101/api/internal/agent-eval"
PAIRS = ("Q2_vs_B0", "S1_vs_B0", "R1_vs_B0", "C1_vs_B0", "R4_vs_B0")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def main() -> int:
    evidence = json.loads((ARCHIVE / "evidence_chain_audit.json").read_text(encoding="utf-8"))["groups"]
    comparisons = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))["comparisons"]
    headers = {"X-Agent-Token": token()}
    cache: dict[int, dict[str, dict[str, Any]]] = {}
    out: dict[str, Any] = {"generatedAt": now(), "policy": "代表案例全字段（来自运行库原始逐题结果）；每对展示最差退化与最大提升各 1 题", "cases": {}}
    with httpx.Client(timeout=180) as client:
        def full_rows(run_id: int) -> dict[str, dict[str, Any]]:
            if run_id in cache:
                return cache[run_id]
            r = client.get(f"{BASE}/runs/{run_id}", headers=headers)
            r.raise_for_status()
            rows = (r.json().get("data") or {}).get("results") or []
            cache[run_id] = {str(x.get("caseKey")): x for x in rows}
            return cache[run_id]

        for pair in comparisons:
            if pair.get("pairId") not in PAIRS:
                continue
            label = pair["label"]
            cand = evidence.get(label)
            base = evidence.get("B0")
            if not cand or not base:
                continue
            cand_id = int(pair["candidateRunId"])
            base_id = int(pair["baselineRunId"])
            cmap = {str(c["caseKey"]): c for c in cand.get("cases") or []}
            bmap = {str(c["caseKey"]): c for c in base.get("cases") or []}
            keys = sorted(set(cmap) & set(bmap))
            if not keys:
                continue
            ranked = sorted(keys, key=lambda k: ((cmap[k]["metrics"].get("ndcg10") or 0) - (bmap[k]["metrics"].get("ndcg10") or 0)))
            picks = [("worst_regression", ranked[0]), ("best_gain", ranked[-1])]
            full_c = full_rows(cand_id)
            full_b = full_rows(base_id)
            for tag, key in picks:
                def compact_full(row: dict[str, Any]) -> dict[str, Any]:
                    trace = row.get("trace") or {}
                    qp = trace.get("query_processing") or {}
                    return {
                        "caseKey": key,
                        "question": row.get("question"),
                        "metrics": row.get("metrics"),
                        "attribution": row.get("attribution"),
                        "slices": row.get("slices"),
                        "queryProcessing": qp,
                        "rerank": trace.get("rerank"),
                        "packing": trace.get("packing"),
                        "candidateDocIds": trace.get("candidate_doc_ids"),
                        "candidateContextIds": trace.get("candidate_context_ids"),
                        "preRerankTop10": trace.get("pre_rerank_top10"),
                        "retrievedContextsFull": [
                            {
                                "rank": c.get("rank"),
                                "doc_id": c.get("doc_id"),
                                "context_id": c.get("context_id"),
                                "chunk_id": c.get("chunk_id"),
                                "chunk_index": c.get("chunk_index"),
                                "title": c.get("title"),
                                "score": c.get("score"),
                                "content": c.get("content"),
                            }
                            for c in (row.get("retrievedContexts") or [])[:10]
                        ],
                        "caseSnapshot": row.get("caseSnapshot"),
                        "errorMsg": row.get("errorMsg"),
                    }
                out["cases"].setdefault(pair["pairId"], {})[f"{tag}:{key}"] = {
                    "label": label,
                    "tag": tag,
                    "caseKey": key,
                    "candidateRunId": cand_id,
                    "baselineRunId": base_id,
                    "candidate": compact_full(full_c.get(key) or {}),
                    "baseline": compact_full(full_b.get(key) or {}),
                }
    (ARCHIVE / "representative_cases_full.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("representative cases written:", sum(len(v) for v in out["cases"].values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
