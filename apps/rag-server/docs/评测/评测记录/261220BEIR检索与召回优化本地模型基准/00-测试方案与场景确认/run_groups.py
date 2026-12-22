#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 BEIR 检索与召回优化本地模型基准 · 分组驱动脚本。

按 selected_groups.json 合并 B0 冻结参数与单组 delta，调用真实评测平台 API
POST /api/internal/agent-eval/runs 创建 run，轮询到完成，记录 manifest。
不换模型、不中途改向量模型；失败保留痕迹并中止。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

BASE = "http://localhost:3101/api/internal/agent-eval"
SOLVE = Path(__file__).resolve().parent
RECORD = SOLVE.parent
ARCHIVE = RECORD / "archive"
LOGS = ARCHIVE / "logs"
ARCHIVE.mkdir(parents=True, exist_ok=True)
LOGS.mkdir(parents=True, exist_ok=True)
SELECTED = SOLVE / "selected_groups.json"
MANIFEST = ARCHIVE / "run_manifest.json"
LOG_FILE = LOGS / "run_groups.log"
EXPECTED_EMBED_MODEL = "qwen3-embedding:0.6b"
EXPECTED_RERANK_MODEL = "Qwen3-Reranker-0.6B"
EXPECTED_RERANK_PROVIDER = "local"


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{now()}] {msg}"
    print(line, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def merge_options(base: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in delta.items():
        if key == "rerank" and isinstance(value, dict):
            merged = dict(out.get("rerank") or {})
            merged.update(value)
            out["rerank"] = merged
        else:
            out[key] = copy.deepcopy(value)
    return out


def save_manifest(data: dict[str, Any]) -> None:
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", action="append", help="只跑指定 label（可多次）")
    parser.add_argument("--force", action="store_true", help="忽略已完成 manifest 重跑")
    args = parser.parse_args()

    selected = json.loads(SELECTED.read_text(encoding="utf-8"))
    groups = {g["label"]: g for g in selected["groups"]}
    b0 = dict(groups["B0"]["options"])
    if args.label:
        labels = args.label
        missing = [x for x in labels if x not in groups]
        if missing:
            raise SystemExit(f"未知 label: {missing}")
    else:
        labels = [g["label"] for g in selected["groups"] if g.get("status") not in ("blocked", "not_run")]

    old: dict[str, Any] = {}
    if MANIFEST.exists():
        try:
            raw = json.loads(MANIFEST.read_text(encoding="utf-8"))
            old = {str(x.get("label")): x for x in (raw.get("runs") or []) if x.get("label")}
        except Exception:
            old = {}
    manifest: dict[str, Any] = {
        "startedAt": (json.loads(MANIFEST.read_text(encoding="utf-8")).get("startedAt") if MANIFEST.exists() else None) or now(),
        "apiBase": BASE,
        "dataset": selected.get("dataset"),
        "selectedGroupsSha256": __import__("hashlib").sha256(SELECTED.read_bytes()).hexdigest(),
        "policy": {
            "embedding": "Ollama qwen3-embedding:0.6b (1024d Q8_0) all runs",
            "rerank": "llama.cpp Qwen3-Reranker-0.6B Q8_0 /v1/rerank for all groups (B0 frozen enabled)",
            "queryRewriteLlm": "Ollama qwen3.5:4b only Q2 + Q3; no external API",
            "noModelSwitch": True,
            "goldEvidenceOverride": selected["gold_evidence"],
        },
        "runs": [],
    }
    preserved = [v for k, v in old.items() if k not in labels] if not args.force else []
    manifest["runs"] = preserved

    headers = {"X-Agent-Token": token(), "Content-Type": "application/json"}
    with httpx.Client(timeout=60) as client:
        for label in labels:
            group = groups[label]
            if group.get("status") in ("blocked", "not_run"):
                log(f"SKIP {label} status={group.get('status')}")
                continue
            prev = old.get(label) if not args.force else None
            if prev and prev.get("status") == "completed" and prev.get("finalRunId"):
                if prev not in manifest["runs"]:
                    manifest["runs"].append(prev)
                log(f"SKIP {label} already completed run={prev.get('finalRunId')}")
                save_manifest(manifest)
                continue
            options = merge_options(b0, group.get("options") or {})
            payload = {
                "datasetId": int(group.get("dataset_id") or 3),
                "adapter": group["adapter"],
                "trials": 1,
                "options": options,
            }
            entry: dict[str, Any] = {
                "label": label,
                "type": group.get("type"),
                "purpose": group.get("purpose"),
                "configDiffs": group.get("config_diffs"),
                "payloadOptions": options,
                "attempts": [],
                "status": "pending",
            }
            manifest["runs"] = [x for x in manifest["runs"] if x.get("label") != label]
            manifest["runs"].append(entry)
            save_manifest(manifest)
            t0 = time.time()
            log(f"CREATE {label} adapter={group['adapter']} diffs={group.get('config_diffs')}")
            try:
                resp = client.post(f"{BASE}/runs", headers=headers, json=payload)
            except Exception as exc:
                entry.update({"status": "failed", "errorMsg": f"create exception: {type(exc).__name__}: {exc}"})
                save_manifest(manifest)
                raise SystemExit(f"create failed {label}: {exc}") from exc
            if resp.status_code != 201:
                err = resp.text[:1000]
                entry["attempts"].append({"attempt": 1, "createStatus": resp.status_code, "error": err, "at": now()})
                entry.update({"status": "failed", "errorMsg": err[:500]})
                save_manifest(manifest)
                raise SystemExit(f"create failed {label}: {resp.status_code} {err}")
            run = resp.json().get("data") or {}
            run_id = int(run["id"])
            es = run.get("evalSpec") or {}
            idx = es.get("index") or {}
            rr = es.get("rerank") or {}
            q = es.get("query") or {}
            post = es.get("postprocess") or {}
            observed = {
                "runId": run_id,
                "specHash": es.get("spec_hash"),
                "embeddingModel": idx.get("embedding_model"),
                "embeddingDim": idx.get("embedding_dim"),
                "chunkerVersion": idx.get("chunker_version"),
                "parserVersion": idx.get("parser_version"),
                "chunkTargetTokens": idx.get("chunk_target_tokens"),
                "chunkMaxTokens": idx.get("chunk_max_tokens"),
                "chunkOverlapTokens": idx.get("chunk_overlap_tokens"),
                "includeTitle": idx.get("include_title"),
                "includeSectionPath": idx.get("include_section_path"),
                "indexVersion": idx.get("index_version"),
                "collection": idx.get("collection"),
                "rerankEnabled": rr.get("enabled"),
                "rerankProvider": rr.get("provider"),
                "rerankModel": rr.get("model"),
                "rerankTopN": rr.get("top_n"),
                "candidateK": (es.get("retrieval") or {}).get("candidate_k"),
                "maxChunksPerDoc": (es.get("retrieval") or {}).get("max_chunks_per_doc"),
                "queryRewriteMode": q.get("rewrite_mode"),
                "queryRewriteModel": q.get("rewrite_model"),
                "packingEnabled": post.get("packing_enabled"),
                "packingMaxChars": post.get("packing_max_chars"),
                "perDocMaxChars": post.get("per_doc_max_chars"),
                "mmrEnabled": post.get("mmr_enabled"),
                "runtimeConcurrency": (es.get("runtime") or {}).get("concurrency"),
                "codeGitSha": (es.get("code") or {}).get("git_sha"),
                "createdAt": now(),
            }
            entry["attempts"].append({"attempt": 1, **observed})
            entry["finalRunId"] = run_id
            entry["finalSpecHash"] = observed["specHash"]
            entry["observations"] = observed
            save_manifest(manifest)
            log(f"CREATED {label} run={run_id} spec={observed['specHash']} chunker={observed['chunkerVersion']} chunk={observed['chunkTargetTokens']}/{observed['chunkMaxTokens']}/{observed['chunkOverlapTokens']} rerank={observed['rerankTopN']} rewrite={observed['queryRewriteMode']}")
            if observed["embeddingModel"] != EXPECTED_EMBED_MODEL or int(observed["embeddingDim"] or 0) != 1024:
                raise SystemExit(f"embedding mismatch {label} run={run_id}: {observed['embeddingModel']}/{observed['embeddingDim']}")
            if idx.get("chunker_version") != "splitter-v2" or idx.get("parser_version") != "document-ir-v2":
                raise SystemExit(f"chunker/parser mismatch {label} run={run_id}: {idx.get('chunker_version')}/{idx.get('parser_version')}")
            if rr.get("enabled") and (rr.get("provider") != EXPECTED_RERANK_PROVIDER or rr.get("model") != EXPECTED_RERANK_MODEL):
                raise SystemExit(f"rerank mismatch {label} run={run_id}: {rr.get('provider')}/{rr.get('model')}")

            last_print = 0.0
            final_status = ""
            while True:
                time.sleep(3)
                try:
                    r = client.get(f"{BASE}/runs", headers=headers, params={"limit": 100})
                    r.raise_for_status()
                except Exception as exc:
                    log(f"POLL_ERR {label} run={run_id} {type(exc).__name__}: {exc}")
                    continue
                runs = r.json().get("data") or []
                detail = next((x for x in runs if int(x.get("id") or 0) == run_id), None)
                if detail is None:
                    continue
                status = str(detail.get("status") or "")
                completed = detail.get("completedCases")
                total = detail.get("totalCases")
                if time.time() - last_print >= 30 or status in ("completed", "failed"):
                    log(f"POLL {label} run={run_id} status={status} progress={completed}/{total} elapsed={int(time.time()-t0)}s")
                    last_print = time.time()
                entry["status"] = status
                entry["elapsedSeconds"] = round(time.time() - t0, 1)
                save_manifest(manifest)
                if status in ("completed", "failed"):
                    final_status = status
                    if status == "failed":
                        err = str(detail.get("errorMsg") or "")
                        entry["errorMsg"] = err[:1000]
                        log(f"FAILED {label} run={run_id} error={err[:400]}")
                    else:
                        log(f"DONE {label} run={run_id} elapsed={entry['elapsedSeconds']}s")
                    break
            entry["finishedAt"] = now()
            if final_status != "completed":
                save_manifest(manifest)
                raise SystemExit(f"run failed {label} run={run_id}: {entry.get('errorMsg','')[:500]}")
            # 记录完成时 run 关键 metrics 摘要
            try:
                detail_resp = client.get(f"{BASE}/runs/{run_id}", headers=headers)
                if detail_resp.status_code == 200:
                    run_detail = (detail_resp.json().get("data") or {}).get("run") or {}
                    m = run_detail.get("metrics") or {}
                    rv = m.get("retrieval") or {}
                    entry["resultSummary"] = {
                        "status": run_detail.get("status"),
                        "primaryMetricValue": m.get("primary_metric_value"),
                        "ndcg10": (rv.get("ndcg") or {}).get("10"),
                        "hit10": (rv.get("hit") or {}).get("10"),
                        "recall10": (rv.get("recall") or {}).get("10"),
                        "evidenceRecall10": (rv.get("evidence_recall") or {}).get("10"),
                        "rerankFallbackCases": (m.get("optimization") or {}).get("rerank_fallback_cases"),
                        "indexBuild": {
                            k: (m.get("index_build") or {}).get(k)
                            for k in ("chunks", "build_ms", "prepare_ms", "reused", "index_fingerprint", "kb_id")
                        },
                    }
                    save_manifest(manifest)
            except Exception:
                pass
    manifest["finishedAt"] = now()
    manifest["runIds"] = [r.get("finalRunId") for r in manifest["runs"] if r.get("finalRunId") is not None]
    save_manifest(manifest)
    log(f"ALL_DONE runs={manifest['runIds']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
