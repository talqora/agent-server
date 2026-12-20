#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261219BEIR检索与召回优化测试 · 可复跑驱动（严格统一 text-embedding-v4）。

说明：本次实际执行时官方 run 由本地探索/验证脚本创建并轮询（run 45/46/49/56/72-78/83-86 等），
未把逐 run 实时日志 tee 到单一文件；本脚本用于充值恢复后按同一配置/纪律复跑或补跑：
- 同一批所有 run 必须使用同一向量模型；脚本创建后核对 eval_spec.index.embedding_model。
- 遇到 429/TPM/Throttling：等待 65 秒后使用相同 payload/model/spec 重试并记录 attempts。
- 遇到欠费/额度耗尽（Arrearage/Free allocated quota/BudgetLimitExceeded 等）：立即停止并保留现场，
  不重试、不换模型、不拿其他模型补齐；等待用户充值。
- 任何 run 出现 RerankQuotaError 视为欠费停止信号。

用法：uv run python 00-测试方案与场景确认/run_benchmark.py [--label ...]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

BASE = "http://localhost:3101/api/internal/agent-eval"
OUT_DIR = Path(__file__).resolve().parent
MANIFEST = OUT_DIR / "run_manifest_rerun.json"
MODEL_EXPECTED = "text-embedding-v4"

RR_QWEN3 = {
    "enabled": True,
    "provider": "dashscope",
    "model": "qwen3-rerank",
    "top_n": 50,
    "timeout_ms": 3000,
    "fail_open": True,
    "concurrency": 4,
}
RR_GTE = {**RR_QWEN3, "model": "gte-rerank-v2"}

CONFIGS: list[dict[str, Any]] = [
    {"label": "bm25", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "bm25", "include_title": False, "query_rewrite_mode": "off"}},
    {"label": "dense", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "dense", "include_title": False, "query_rewrite_mode": "off"}},
    {"label": "hybrid_title", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "query_rewrite_mode": "off"}},
    {"label": "hybrid_title_docagg", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "max_chunks_per_doc": 1, "query_rewrite_mode": "off"}},
    {"label": "hybrid_title_doc_rrf", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 50, "fusion": "doc_rrf", "query_rewrite_mode": "off"}},
    {"label": "rerank_qwen3_k50", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 50, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": RR_QWEN3}},
    {"label": "rerank_qwen3_best", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": RR_QWEN3}},
    {"label": "rerank_gte_k50", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 50, "max_chunks_per_doc": 1, "query_rewrite_mode": "rule", "rerank": RR_GTE}},
    {"label": "rerank_qwen3_doc0", "adapter": "sandbox_baseline", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 20, "query_rewrite_mode": "rule", "rerank": {**RR_QWEN3, "top_n": 20}}},
    {"label": "production_dense", "adapter": "production_knowledge", "dataset_id": 3, "options": {"mode": "dense", "query_rewrite_mode": "off"}},
    {"label": "production_hybrid_title_doc1", "adapter": "production_knowledge", "dataset_id": 3, "options": {"mode": "hybrid", "include_title": True, "candidate_k": 20, "max_chunks_per_doc": 1, "query_rewrite_mode": "off", "index_version": "v2", "bm25_analyzer": "english"}},
    {"label": "zh_bm25_v1", "adapter": "sandbox_baseline", "dataset_id": 9, "options": {"mode": "bm25", "chunker_version": "splitter-v1", "query_rewrite_mode": "off"}},
    {"label": "zh_bm25_v2_title", "adapter": "sandbox_baseline", "dataset_id": 9, "options": {"mode": "bm25", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True, "query_rewrite_mode": "off"}},
    {"label": "zh_bm25_v2_rule", "adapter": "sandbox_baseline", "dataset_id": 9, "options": {"mode": "bm25", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True, "query_rewrite_mode": "rule"}},
    {"label": "zh_bm25_v2_docagg", "adapter": "sandbox_baseline", "dataset_id": 9, "options": {"mode": "bm25", "chunker_version": "splitter-v2", "include_title": True, "include_section_path": True, "query_rewrite_mode": "rule", "max_chunks_per_doc": 1}},
]


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", flush=True)


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def classify_failure(err: str) -> str:
    low = err.lower()
    stop_markers = (
        "arrearage",
        "free allocated quota",
        "budgetlimitexceeded",
        "access denied",
        "account is in good standing",
        "insufficient_balance",
        "余额不足",
        "欠费",
        "rerankquotaerror",
    )
    if any(m in low for m in stop_markers):
        return "STOP_QUOTA_OR_ARREARAGE"
    retry_markers = ("429", "throttl", "rate limit", "insufficient_quota", "too many requests", "overloaded", "resourceexhausted")
    if any(m in low for m in retry_markers):
        return "RETRY_WAIT"
    return "FAIL_OTHER"


def save_manifest(data: dict[str, Any]) -> None:
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", action="append", help="只跑指定 label（可多次）")
    args = parser.parse_args()
    selected = [c for c in CONFIGS if not args.label or c["label"] in set(args.label)]
    headers = {"X-Agent-Token": token(), "Content-Type": "application/json"}
    manifest: dict[str, Any] = {
        "startedAt": now(),
        "apiBase": BASE,
        "expectedEmbeddingModel": MODEL_EXPECTED,
        "policy": {"rateLimit": "wait 65s then retry same payload/model/spec", "arrearageOrQuotaExhausted": "stop immediately and wait for user; never switch model"},
        "runs": [],
    }
    save_manifest(manifest)
    with httpx.Client(timeout=180) as client:
        for cfg in selected:
            label = cfg["label"]
            payload = {"datasetId": cfg["dataset_id"], "adapter": cfg["adapter"], "trials": 1, "options": cfg["options"]}
            entry: dict[str, Any] = {"label": label, "payload": payload, "attempts": []}
            manifest["runs"].append(entry)
            final_run: dict[str, Any] | None = None
            for attempt in range(1, 5):
                log(f"CREATE {label} attempt={attempt}")
                resp = client.post(f"{BASE}/runs", headers=headers, json=payload)
                if resp.status_code != 201:
                    err = resp.text[:1000]
                    entry["attempts"].append({"attempt": attempt, "createStatus": resp.status_code, "error": err})
                    save_manifest(manifest)
                    if resp.status_code == 409:
                        log(f"CONFLICT 已有进行中 run: {label}")
                        break
                    raise SystemExit(f"create failed for {label}: {resp.status_code} {err}")
                run = resp.json().get("data") or {}
                run_id = int(run["id"])
                es = run.get("evalSpec") or {}
                model = (es.get("index") or {}).get("embedding_model")
                attempt_info: dict[str, Any] = {
                    "attempt": attempt,
                    "runId": run_id,
                    "specHash": es.get("spec_hash"),
                    "embeddingModel": model,
                    "status": run.get("status"),
                }
                entry["attempts"].append(attempt_info)
                save_manifest(manifest)
                if model != MODEL_EXPECTED:
                    raise SystemExit(f"embedding model mismatch for {label} run={run_id}: {model!r}")
                last_print = 0.0
                while True:
                    time.sleep(2)
                    r = client.get(f"{BASE}/runs?limit=100", headers=headers)
                    r.raise_for_status()
                    runs = r.json().get("data") or []
                    detail = next((x for x in runs if int(x.get("id") or 0) == run_id), None)
                    if detail is None:
                        continue
                    status = str(detail.get("status") or "")
                    if time.time() - last_print >= 15 or status in ("completed", "failed"):
                        log(f"POLL {label} run={run_id} status={status} progress={detail.get('completedCases')}/{detail.get('totalCases')}")
                        last_print = time.time()
                    if status == "completed":
                        attempt_info["status"] = "completed"
                        attempt_info["finishedAt"] = now()
                        save_manifest(manifest)
                        final_run = detail
                        break
                    if status == "failed":
                        err = str(detail.get("errorMsg") or "")
                        kind = classify_failure(err)
                        attempt_info.update({"status": "failed", "errorMsg": err[:500], "failureClass": kind, "finishedAt": now()})
                        save_manifest(manifest)
                        log(f"FAILED {label} run={run_id} class={kind} error={err[:300]}")
                        if kind == "STOP_QUOTA_OR_ARREARAGE":
                            log("STOP: 欠费/额度耗尽,立即停止并保留现场,等待用户充值;不换模型/不重试")
                            return 2
                        if kind == "RETRY_WAIT" and attempt < 4:
                            log("WAIT 65s 后使用相同 payload/model/spec 重试")
                            time.sleep(65)
                            break
                        raise SystemExit(f"run failed unexpectedly: {err}")
                if final_run is not None:
                    break
            if final_run is None:
                log(f"SKIP {label}: 无 completed run")
                continue
            entry["finalRunId"] = int(final_run["id"])
            entry["finalSpecHash"] = (final_run.get("evalSpec") or {}).get("spec_hash")
            save_manifest(manifest)
            log(f"DONE {label} run_id={entry['finalRunId']} specHash={entry['finalSpecHash']}")
    manifest["finishedAt"] = now()
    manifest["runIds"] = [r["finalRunId"] for r in manifest["runs"] if r.get("finalRunId") is not None]
    save_manifest(manifest)
    log(f"ALL_DONE runs={manifest['runIds']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
