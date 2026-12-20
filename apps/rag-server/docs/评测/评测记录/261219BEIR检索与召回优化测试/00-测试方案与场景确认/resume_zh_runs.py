#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""充值后续跑：中文 golden v0 的 dense / hybrid / rerank 对比（严格同 text-embedding-v4 + qwen3-rerank）。

只对中文集 38 题/155 docs 建索引（新增 embedding 文本约 6,283 条），不换模型；
若遇欠费立即停止。结果写 /tmp/rag261219opt/resume_zh_results.json。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from rag_server.settings import get_settings

BASE = "http://localhost:3101/api/internal/agent-eval"
OUT = Path("/tmp/rag261219opt/resume_zh_results.json")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rr() -> dict:
    return {
        "enabled": True,
        "provider": "dashscope",
        "model": "qwen3-rerank",
        "top_n": 50,
        "timeout_ms": 3000,
        "fail_open": True,
        "concurrency": 4,
    }


CONFIGS = [
    ("zh_dense_v1", {"mode": "dense", "query_rewrite_mode": "off", "chunker_version": "splitter-v1"}),
    ("zh_dense_v2_title", {"mode": "dense", "query_rewrite_mode": "off", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True}),
    ("zh_hybrid_v2_title", {"mode": "hybrid", "query_rewrite_mode": "off", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True}),
    ("zh_hybrid_v2_rule", {"mode": "hybrid", "query_rewrite_mode": "rule", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True}),
    ("zh_hybrid_v2_doc1", {"mode": "hybrid", "query_rewrite_mode": "rule", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True, "max_chunks_per_doc": 1}),
    ("zh_hybrid_v2_rerank", {"mode": "hybrid", "query_rewrite_mode": "rule", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True, "candidate_k": 20, "max_chunks_per_doc": 1, "rerank": rr()}),
]


def main() -> int:
    s = get_settings()
    headers = {"X-Agent-Token": s.agent_internal_token, "Content-Type": "application/json"}
    results = []
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60) as client:
        ds = client.get(f"{BASE}/datasets", headers=headers).json()["data"]
        zh = next(d for d in ds if d["slug"] == "zh-business-golden-v0")
        dataset_id = int(zh["id"])
        print(f"[{now()}] zh dataset_id={dataset_id} cases={zh.get('caseCount')}", flush=True)
        for label, opts in CONFIGS:
            print(f"[{now()}] CREATE {label}", flush=True)
            r = client.post(
                f"{BASE}/runs",
                headers=headers,
                json={"datasetId": dataset_id, "adapter": "sandbox_baseline", "trials": 1, "options": opts},
            )
            if r.status_code != 201:
                print("CREATE_FAILED", label, r.status_code, r.text[:300], flush=True)
                results.append({"label": label, "status": "create_failed", "body": r.text[:500]})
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
                if item and (time.time() - last > 20 or item["status"] in ("completed", "failed")):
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
            ib = m.get("index_build") or {}
            row = {
                "label": label,
                "runId": rid,
                "options": opts,
                "status": "completed",
                "specHash": final.get("specHash") or (final.get("evalSpec") or {}).get("spec_hash"),
                "elapsedSec": round(time.time() - t0, 1),
                "ndcg10": m.get("primary_metric_value"),
                "hit1": (rv.get("hit") or {}).get("1"),
                "hit3": (rv.get("hit") or {}).get("3"),
                "hit5": (rv.get("hit") or {}).get("5"),
                "hit10": (rv.get("hit") or {}).get("10"),
                "recall10": (rv.get("recall") or {}).get("10"),
                "mrr": rv.get("mrr"),
                "chunks": ib.get("chunks"),
                "p50": lat.get("p50_retrieval_latency_ms"),
                "p95": lat.get("p95_retrieval_latency_ms"),
                "embeddingCalls": tok.get("embedding_calls"),
                "embeddingCacheHits": tok.get("embedding_cache_hits"),
                "embeddingTokens": tok.get("embedding_tokens"),
                "rerankTokens": tok.get("rerank_tokens"),
                "rerankUsed": opt.get("rerank_used_cases"),
                "rerankFallback": opt.get("rerank_fallback_cases"),
            }
            results.append(row)
            OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"[{now()}] DONE {label} run#{rid} ndcg={row['ndcg10']} hit3={row['hit3']} hit10={row['hit10']} rec10={row['recall10']} "
                f"mrr={row['mrr']} chunks={row['chunks']} emb_tok={row['embeddingTokens']} rr_tok={row['rerankTokens']} p95={row['p95']}",
                flush=True,
            )
    print("ALL_DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
