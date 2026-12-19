#!/usr/bin/env python3
"""261219 BEIR SciFact 检索基准重跑驱动（严格统一 text-embedding-v4）。

规范要求（docs/评测/评测记录/prompt.md §3.1.1）：
- 同一批次所有 run 必须使用同一向量模型；本脚本不修改模型配置，只调用当前服务（.env 中 text-embedding-v4）。
- 限流（429/TPM/RPM/并发/突发保护）：等待 65 秒后继续，使用相同 payload（同模型/同参数/同 spec）。
- 欠费/额度耗尽（403 Arrearage / Free allocated quota exceeded / BudgetLimitExceeded 等）：立即停止，等待用户处理。
- 每次尝试都记录到 manifest 与日志，不静默覆盖失败记录。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

BASE = "http://localhost:3101/api/internal/agent-eval"
OUT_DIR = Path(__file__).resolve().parent
MANIFEST = OUT_DIR / "run_manifest.json"
MODEL_EXPECTED = "text-embedding-v4"

CONFIGS: list[dict[str, Any]] = [
    {
        "label": "bm25",
        "payload": {
            "datasetId": 3,
            "adapter": "sandbox_baseline",
            "trials": 1,
            "options": {"mode": "bm25", "include_title": False},
        },
    },
    {
        "label": "dense",
        "payload": {
            "datasetId": 3,
            "adapter": "sandbox_baseline",
            "trials": 1,
            "options": {"mode": "dense", "include_title": False},
        },
    },
    {
        "label": "hybrid",
        "payload": {
            "datasetId": 3,
            "adapter": "sandbox_baseline",
            "trials": 1,
            "options": {"mode": "hybrid", "include_title": False},
        },
    },
    {
        "label": "production_dense",
        "payload": {
            "datasetId": 3,
            "adapter": "production_knowledge",
            "trials": 1,
            "options": {"mode": "dense"},
        },
    },
    {
        "label": "hybrid_title",
        "payload": {
            "datasetId": 3,
            "adapter": "sandbox_baseline",
            "trials": 1,
            "options": {"mode": "hybrid", "include_title": True},
        },
    },
]


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", flush=True)


def token() -> str:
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
    )
    if any(m in low for m in stop_markers):
        return "STOP_QUOTA_OR_ARREARAGE"
    retry_markers = (
        "429",
        "throttl",
        "rate limit",
        "insufficient_quota",
        "exceeded your current quota",
        "too many requests",
        "request rate increased too quickly",
        "overloaded",
        "resourceexhausted",
    )
    if any(m in low for m in retry_markers):
        return "RETRY_WAIT"
    return "FAIL_OTHER"


def save_manifest(data: dict[str, Any]) -> None:
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    headers = {"X-Agent-Token": token(), "Content-Type": "application/json"}
    manifest: dict[str, Any] = {
        "startedAt": now(),
        "apiBase": BASE,
        "expectedEmbeddingModel": MODEL_EXPECTED,
        "policy": {
            "rateLimit": "wait 65s then retry same payload/model/spec",
            "arrearageOrQuotaExhausted": "stop immediately and wait for user",
        },
        "runs": [],
    }
    save_manifest(manifest)
    with httpx.Client(timeout=120) as client:
        for cfg in CONFIGS:
            label = cfg["label"]
            payload = cfg["payload"]
            entry: dict[str, Any] = {"label": label, "payload": payload, "attempts": []}
            manifest["runs"].append(entry)
            final_run: dict[str, Any] | None = None
            for attempt in range(1, 5):
                log(f"CREATE {label} attempt={attempt} payload={json.dumps(payload, ensure_ascii=False)}")
                resp = client.post(f"{BASE}/runs", headers=headers, json=payload)
                log(f"CREATE response status={resp.status_code}")
                if resp.status_code != 201:
                    err = resp.text[:1000]
                    log(f"CREATE failed label={label} status={resp.status_code} body={err}")
                    entry["attempts"].append(
                        {"attempt": attempt, "createStatus": resp.status_code, "error": err}
                    )
                    save_manifest(manifest)
                    if resp.status_code == 409:
                        raise SystemExit(f"conflict (existing queued/running) for {label}: {err}")
                    raise SystemExit(f"create failed for {label}: {resp.status_code} {err}")
                body = resp.json()
                run = body.get("data") or {}
                run_id = int(run["id"])
                log(f"CREATED {label} run_id={run_id} specHash={((run.get('evalSpec') or {}).get('spec_hash'))}")
                attempt_info: dict[str, Any] = {
                    "attempt": attempt,
                    "runId": run_id,
                    "createdStatus": run.get("status"),
                    "specHash": (run.get("evalSpec") or {}).get("spec_hash"),
                    "embeddingModel": ((run.get("evalSpec") or {}).get("index") or {}).get("embedding_model"),
                }
                entry["attempts"].append(attempt_info)
                save_manifest(manifest)
                # 校验模型严格一致
                model = attempt_info["embeddingModel"]
                if model != MODEL_EXPECTED:
                    raise SystemExit(
                        f"embedding model mismatch for {label} run={run_id}: {model!r} != {MODEL_EXPECTED!r}"
                    )
                last_print = 0.0
                while True:
                    time.sleep(2)
                    r = client.get(f"{BASE}/runs?limit=50", headers=headers)
                    r.raise_for_status()
                    runs = r.json().get("data") or []
                    detail = next((x for x in runs if int(x.get("id") or 0) == run_id), None)
                    if detail is None:
                        log(f"POLL {label} run_id={run_id} not found in list yet")
                        continue
                    status = str(detail.get("status") or "")
                    completed = int(detail.get("completedCases") or 0)
                    total = int(detail.get("totalCases") or 0)
                    now_ts = time.time()
                    if status in ("completed", "failed") or now_ts - last_print >= 15:
                        log(f"POLL {label} run_id={run_id} status={status} progress={completed}/{total}")
                        last_print = now_ts
                    if status == "completed":
                        attempt_info["status"] = "completed"
                        attempt_info["finishedAt"] = now()
                        attempt_info["completedCases"] = completed
                        save_manifest(manifest)
                        final_run = detail
                        break
                    if status == "failed":
                        err = str(detail.get("errorMsg") or "")
                        attempt_info["status"] = "failed"
                        attempt_info["finishedAt"] = now()
                        attempt_info["errorMsg"] = err
                        kind = classify_failure(err)
                        attempt_info["failureClass"] = kind
                        save_manifest(manifest)
                        log(f"FAILED {label} run_id={run_id} class={kind} error={err[:500]}")
                        if kind == "STOP_QUOTA_OR_ARREARAGE":
                            log("STOP: 欠费/额度耗尽，按规范立即停止，等待用户处理；不切换模型")
                            return 2
                        if kind == "RETRY_WAIT" and attempt < 4:
                            log("WAIT: 限流/TPM，等待 65 秒后使用相同模型/参数/spec 重试")
                            time.sleep(65)
                            break
                        raise SystemExit(f"run failed unexpectedly: {err}")
                if final_run is not None:
                    break
            if final_run is None:
                raise SystemExit(f"no completed run for {label}")
            entry["finalRunId"] = int(final_run["id"])
            entry["finalSpecHash"] = (final_run.get("evalSpec") or {}).get("spec_hash")
            save_manifest(manifest)
            log(f"DONE {label} run_id={entry['finalRunId']} specHash={entry['finalSpecHash']}")
    manifest["finishedAt"] = now()
    manifest["runIds"] = [
        r["finalRunId"] for r in manifest["runs"] if r.get("finalRunId") is not None
    ]
    save_manifest(manifest)
    log(f"ALL_DONE runs={manifest['runIds']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
