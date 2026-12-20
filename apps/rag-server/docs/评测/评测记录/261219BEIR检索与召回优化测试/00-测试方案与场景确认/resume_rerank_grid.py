#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""充值后续跑：重跑欠费中断的 rerank 候选/top_n/doc 网格 + 生产 rerank 验证。

严格沿用中断前原模型（qwen3-rerank / gte-rerank-v2）、原参数与 eval_spec 口径；
若再遇欠费(Arrearage)立即停止（不重试/不换模型）。结果写入 stdout 与
`/tmp/rag261219opt/resume_rerank_results.json`（含每次创建/轮询/完成）。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from rag_server.settings import get_settings

BASE = "http://localhost:3101/api/internal/agent-eval"
OUT = Path("/tmp/rag261219opt/resume_rerank_results.json")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def rr(model: str = "qwen3-rerank", top_n: int = 40, timeout_ms: int = 3000) -> dict:
    return {
        "enabled": True,
        "provider": "dashscope",
        "model": model,
        "top_n": top_n,
        "timeout_ms": timeout_ms,
        "fail_open": True,
        "concurrency": 4,
    }


CONFIGS = [
    ("rerank_qwen3_k20_tn40", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 40)}),
    ("rerank_qwen3_k15_tn30", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 15, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 30)}),
    ("rerank_qwen3_k25_tn40", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 25, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 40)}),
    ("rerank_qwen3_k30_tn40", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 30, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 40)}),
    ("rerank_qwen3_k30_tn50", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 30, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 50)}),
    ("rerank_qwen3_k20_tn40_doc0", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 20, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 40)}),
    ("rerank_qwen3_k20_tn40_doc2", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 2, "query_rewrite_mode": "rule", "rerank": rr("qwen3-rerank", 40)}),
    ("rerank_gte_k20_tn50", "sandbox_baseline", {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": rr("gte-rerank-v2", 50)}),
    ("production_hybrid_title_rerank", "production_knowledge", {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 1, "query_rewrite_mode": "off", "index_version": "v2", "bm25_analyzer": "english", "rerank": rr("qwen3-rerank", 50)}),
]


def main() -> int:
    s = get_settings()
    headers = {"X-Agent-Token": s.agent_internal_token, "Content-Type": "application/json"}
    results = []
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60) as client:
        for label, adapter, opts in CONFIGS:
            print(f"[{now()}] CREATE {label}", flush=True)
            r = client.post(f"{BASE}/runs", headers=headers, json={"datasetId": 3, "adapter": adapter, "trials": 1, "options": opts})
            if r.status_code != 201:
                print("CREATE_FAILED", label, r.status_code, r.text[:300], flush=True)
                results.append({"label": label, "status": "create_failed", "http": r.status_code, "body": r.text[:500]})
                OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
                continue
            rid = int(r.json()["data"]["id"])
            t0 = time.time()
            last = 0.0
            final = None
            while True:
                time.sleep(2)
                d = client.get(f"{BASE}/runs", headers=headers, params={"limit": 200}).json()["data"]
                item = next((x for x in d if int(x["id"]) == rid), None)
                if item and (time.time() - last > 15 or item["status"] in ("completed", "failed")):
                    print(f"[{now()}] POLL {label} run={rid} status={item['status']} {item.get('completedCases')}/{item.get('totalCases')} {time.time()-t0:.1f}s", flush=True)
                    last = time.time()
                if item and item["status"] in ("completed", "failed"):
                    final = item
                    break
            if final["status"] != "completed":
                print("FAILED", label, rid, final.get("errorMsg"), flush=True)
                results.append({"label": label, "runId": rid, "status": "failed", "errorMsg": final.get("errorMsg")})
                OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
                if "Arrearage" in str(final.get("errorMsg")) or "QUOTA" in str(final.get("errorMsg")):
                    print("STOP_QUOTA_OR_ARREARAGE", flush=True)
                    return 2
                continue
            m = final.get("metrics") or {}
            rv = m.get("retrieval") or {}
            opt = m.get("optimization") or {}
            lat = m.get("latency") or {}
            tok = m.get("tokens") or {}
            row = {
                "label": label,
                "runId": rid,
                "adapter": adapter,
                "options": opts,
                "status": "completed",
                "specHash": final.get("specHash") or (final.get("evalSpec") or {}).get("spec_hash"),
                "createdAt": final.get("createdAt"),
                "finishedAt": final.get("finishedAt"),
                "elapsedSec": round(time.time() - t0, 1),
                "ndcg10": m.get("primary_metric_value"),
                "hit10": (rv.get("hit") or {}).get("10"),
                "hit1": (rv.get("hit") or {}).get("1"),
                "recall10": (rv.get("recall") or {}).get("10"),
                "mrr": rv.get("mrr"),
                "evRecall10": (rv.get("evidence_recall") or {}).get("10"),
                "fullRecall10": (rv.get("full_recall") or {}).get("10"),
                "zeroHit": sum(1 for _ in []) if not (rv.get("count")) else None,
                "rerankUsed": opt.get("rerank_used_cases"),
                "rerankFallback": opt.get("rerank_fallback_cases"),
                "rerankTokens": tok.get("rerank_tokens"),
                "rerankCalls": tok.get("rerank_calls"),
                "rerankModel": (final.get("evalSpec") or {}).get("rerank", {}).get("model"),
                "p50": lat.get("p50_retrieval_latency_ms"),
                "p95": lat.get("p95_retrieval_latency_ms"),
                "rerankP50": lat.get("p50_rerank_latency_ms"),
                "rerankP95": lat.get("p95_rerank_latency_ms"),
            }
            results.append(row)
            OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"[{now()}] DONE {label} run#{rid} ndcg={row['ndcg10']} hit10={row['hit10']} rec10={row['recall10']} "
                f"mrr={row['mrr']} ev={row['evRecall10']} fb={row['rerankFallback']} used={row['rerankUsed']} "
                f"tok={row['rerankTokens']} p50={row['p50']} p95={row['p95']}",
                flush=True,
            )
    print("ALL_DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
