#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 BEIR 检索与召回优化 · 本地模型对比批次驱动。

流程与 261219 BEIR 官方 run 一致：同一 BEIR SciFact 300 题 / 5,183 docs / 12,281
v1 chunks、同一 eval API/worker/platform、同题单 trial；仅将模型服务替换为：
- Embedding: Ollama qwen3-embedding:0.6b (1024d)
- Rerank: llama.cpp Qwen3-Reranker-0.6B (/v1/rerank)

不换模型凑数、不掩盖失败；每个 run 记录 evalSpec 与真实 runId。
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
SOLVE = Path(__file__).resolve().parent
RECORD = SOLVE.parent
ARCHIVE = RECORD / "archive"
ARCHIVE.mkdir(parents=True, exist_ok=True)
(ARCHIVE / "logs").mkdir(parents=True, exist_ok=True)
SELECTED = SOLVE / "selected_runs.json"
MANIFEST = ARCHIVE / "run_manifest.json"
LOG_FILE = ARCHIVE / "logs" / "run_local_beir.log"
EXPECTED_EMBED_MODEL = "qwen3-embedding:0.6b"
EXPECTED_RERANK_MODEL = "Qwen3-Reranker-0.6B"
EXPECTED_RERANK_PROVIDER = "local"


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{now()}] {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def save_manifest(data: dict[str, Any]) -> None:
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_services(selected: dict[str, Any]) -> dict[str, Any]:
    info: dict[str, Any] = {"checkedAt": now(), "ollama": None, "rerank": None}
    with httpx.Client(timeout=15) as c:
        r = c.get("http://127.0.0.1:11434/api/tags")
        r.raise_for_status()
        names = [m.get("name") for m in (r.json().get("models") or [])]
        info["ollama"] = {"models": names}
        if EXPECTED_EMBED_MODEL not in names:
            raise SystemExit(f"Ollama 缺少 embedding 模型 {EXPECTED_EMBED_MODEL}: {names}")
        rh = c.get("http://127.0.0.1:18081/health")
        rh.raise_for_status()
        info["rerank"] = {"health": rh.json(), "base_url": "http://127.0.0.1:18081/v1/rerank"}
    return info


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", action="append", help="只跑指定 label（可多次）")
    parser.add_argument("--force", action="store_true", help="忽略 manifest 已完成记录重跑")
    args = parser.parse_args()

    selected = json.loads(SELECTED.read_text(encoding="utf-8"))
    configs = selected["local_runs"]
    if args.label:
        wanted = set(args.label)
        configs = [c for c in configs if c["label"] in wanted]
        if not configs:
            raise SystemExit(f"未找到指定 label: {sorted(wanted)}")

    headers = {"X-Agent-Token": token(), "Content-Type": "application/json"}
    services = check_services(selected)
    old: dict[str, Any] = {}
    if MANIFEST.exists():
        try:
            data = json.loads(MANIFEST.read_text(encoding="utf-8"))
            old = {str(x.get("label")): x for x in (data.get("runs") or []) if x.get("label")}
            log(f"RESUME existing manifest entries={len(old)}")
        except Exception:
            old = {}
    manifest: dict[str, Any] = {
        "startedAt": old.get("_startedAt") if isinstance(old, dict) else None,
        "apiBase": BASE,
        "expectedEmbeddingModel": EXPECTED_EMBED_MODEL,
        "expectedRerankModel": EXPECTED_RERANK_MODEL,
        "expectedRerankProvider": EXPECTED_RERANK_PROVIDER,
        "services": services,
        "dataset": selected.get("dataset"),
        "policy": {
            "requestedScope": "BEIR SciFact 300 queries, same eval logic/flow/configs as 261219 official BEIR; only model service replaced",
            "embedding": "Ollama qwen3-embedding:0.6b (1024 dims)",
            "rerank": "llama.cpp Qwen3-Reranker-0.6B /v1/rerank",
            "noModelMix": True,
            "noSilentRetryWithOtherModel": True,
            "rerankFailOpenTrace": True,
        },
        "runs": [],
    }
    # preserve previous entries not in current selection
    preserved: list[dict[str, Any]] = []
    if not args.force:
        preserved = [v for k, v in old.items() if str(v.get("label")) not in {c["label"] for c in configs}]
    manifest["runs"] = preserved
    if not manifest.get("startedAt"):
        manifest["startedAt"] = now()
    save_manifest(manifest)

    with httpx.Client(timeout=60) as client:
        for cfg in configs:
            label = cfg["label"]
            prev = old.get(label) if not args.force else None
            if prev and prev.get("status") == "completed" and prev.get("finalRunId"):
                entry = prev
                if entry not in manifest["runs"]:
                    manifest["runs"].append(entry)
                log(f"SKIP {label} already completed run={entry.get('finalRunId')}")
                save_manifest(manifest)
                continue
            payload = {
                "datasetId": int(cfg.get("dataset_id") or 3),
                "adapter": cfg["adapter"],
                "trials": 1,
                "options": cfg.get("options") or {},
            }
            entry: dict[str, Any] = {
                "label": label,
                "mapsToApiRun": cfg.get("maps_to_api_run"),
                "mapsToApiLabel": cfg.get("maps_to_api_label"),
                "payload": payload,
                "attempts": [],
                "status": "pending",
            }
            # replace previous entry for same label
            manifest["runs"] = [x for x in manifest["runs"] if x.get("label") != label]
            manifest["runs"].append(entry)
            save_manifest(manifest)

            t0 = time.time()
            log(f"CREATE {label} adapter={cfg['adapter']} rerank={'local' if (payload['options'].get('rerank') or {}).get('enabled') else 'off'}")
            try:
                resp = client.post(f"{BASE}/runs", headers=headers, json=payload)
            except Exception as exc:
                entry.update({"status": "failed", "errorMsg": f"create exception: {type(exc).__name__}: {exc}"})
                save_manifest(manifest)
                raise SystemExit(f"create failed for {label}: {exc}") from exc
            if resp.status_code != 201:
                err = resp.text[:1000]
                entry["attempts"].append({"attempt": 1, "createStatus": resp.status_code, "error": err, "at": now()})
                entry.update({"status": "failed", "errorMsg": err[:500]})
                save_manifest(manifest)
                raise SystemExit(f"create failed for {label}: {resp.status_code} {err}")
            run = resp.json().get("data") or {}
            run_id = int(run["id"])
            es = run.get("evalSpec") or {}
            idx = es.get("index") or {}
            rr = es.get("rerank") or {}
            observed = {
                "runId": run_id,
                "specHash": es.get("spec_hash"),
                "embeddingModel": idx.get("embedding_model"),
                "embeddingDim": idx.get("embedding_dim"),
                "chunkerVersion": idx.get("chunker_version"),
                "parserVersion": idx.get("parser_version"),
                "indexVersion": idx.get("index_version"),
                "includeTitle": idx.get("include_title"),
                "includeSectionPath": idx.get("include_section_path"),
                "rerankEnabled": rr.get("enabled"),
                "rerankProvider": rr.get("provider"),
                "rerankModel": rr.get("model"),
                "rerankBaseUrl": rr.get("base_url"),
                "queryRewriteMode": (es.get("query") or {}).get("rewrite_mode"),
                "createdAt": now(),
            }
            entry["attempts"].append({"attempt": 1, **observed})
            entry["finalRunId"] = run_id
            entry["finalSpecHash"] = observed["specHash"]
            entry["observations"] = observed
            save_manifest(manifest)
            log(f"CREATED {label} run={run_id} spec={observed['specHash']} embed={observed['embeddingModel']} chunker={observed['chunkerVersion']} rerank={observed['rerankProvider']}/{observed['rerankModel']}")
            if observed["embeddingModel"] != EXPECTED_EMBED_MODEL:
                raise SystemExit(
                    f"embedding model mismatch for {label} run={run_id}: {observed['embeddingModel']!r} != {EXPECTED_EMBED_MODEL!r}；请检查 rag-http/eval-worker 环境"
                )
            if idx.get("chunker_version") != "splitter-v1" or idx.get("parser_version") != "builtin-v1":
                raise SystemExit(
                    f"chunker/parser mismatch for {label} run={run_id}: {idx.get('chunker_version')}/{idx.get('parser_version')}"
                )
            if rr.get("enabled"):
                if rr.get("provider") != EXPECTED_RERANK_PROVIDER or rr.get("model") != EXPECTED_RERANK_MODEL:
                    raise SystemExit(
                        f"rerank config mismatch for {label} run={run_id}: {rr.get('provider')}/{rr.get('model')}"
                    )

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
                raise SystemExit(f"run failed for {label} run={run_id}: {entry.get('errorMsg','')[:500]}")

    manifest["finishedAt"] = now()
    manifest["runIds"] = [r.get("finalRunId") for r in manifest["runs"] if r.get("finalRunId") is not None]
    save_manifest(manifest)
    log(f"ALL_DONE runs={manifest['runIds']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
