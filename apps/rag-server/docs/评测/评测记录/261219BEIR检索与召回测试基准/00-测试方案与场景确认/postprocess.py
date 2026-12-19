#!/usr/bin/env python3
"""261219 BEIR 重跑后处理：严格性校验、compare API 归档、数据集快照与 SHA256 准备。"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

RECORD_DIR = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD_DIR / "archive"
SOLVE_DIR = RECORD_DIR / "00-测试方案与场景确认"
MANIFEST = SOLVE_DIR / "run_manifest.json"
BASE = "http://localhost:3101/api/internal/agent-eval"
DATASET_DIR = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
MODEL = "text-embedding-v4"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def main() -> int:
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runs = manifest.get("runs") or []
    if len(runs) != 5:
        print("manifest runs != 5", len(runs))
        return 1
    for r in runs:
        if not r.get("finalRunId"):
            print("missing finalRunId for", r.get("label"))
            return 1
    headers = {"X-Agent-Token": token()}
    # 1) fetch reports + verify strict model equality & completed
    reports: dict[int, dict[str, Any]] = {}
    with httpx.Client(timeout=120) as client:
        for r in runs:
            rid = int(r["finalRunId"])
            resp = client.get(f"{BASE}/runs/{rid}", headers=headers)
            resp.raise_for_status()
            detail = resp.json()["data"]
            report = detail["run"]
            reports[rid] = report
        # 2) all-pairs compare (candidate later / baseline earlier)
        comparisons = []
        for i, cand in enumerate(runs):
            for base in runs[:i]:
                cr = int(cand["finalRunId"])
                br = int(base["finalRunId"])
                resp = client.get(
                    f"{BASE}/runs/{cr}/compare",
                    headers=headers,
                    params={"baseline_id": br},
                )
                resp.raise_for_status()
                comparisons.append(
                    {
                        "candidateLabel": cand["label"],
                        "baselineLabel": base["label"],
                        "candidateRunId": cr,
                        "baselineRunId": br,
                        "candidateSpecHash": (reports[cr].get("evalSpec") or {}).get("spec_hash"),
                        "baselineSpecHash": (reports[br].get("evalSpec") or {}).get("spec_hash"),
                        "apiResult": resp.json()["data"],
                    }
                )
    # 3) strict audit
    audit = {
        "generatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "expectedEmbeddingModel": MODEL,
        "runCount": len(runs),
        "allCompleted": all(reports[int(r["finalRunId"])].get("status") == "completed" for r in runs),
        "allEmbeddingModelMatch": all(
            ((reports[int(r["finalRunId"])].get("evalSpec") or {}).get("index") or {}).get("embedding_model")
            == MODEL
            for r in runs
        ),
        "runs": [],
        "retryOrInterrupt": [],
    }
    for r in runs:
        rid = int(r["finalRunId"])
        rep = reports[rid]
        es = rep.get("evalSpec") or {}
        audit["runs"].append(
            {
                "label": r["label"],
                "runId": rid,
                "specHash": es.get("spec_hash"),
                "embeddingModel": (es.get("index") or {}).get("embedding_model"),
                "embeddingDim": (es.get("index") or {}).get("embedding_dim"),
                "mode": (es.get("retrieval") or {}).get("mode"),
                "includeTitle": (es.get("index") or {}).get("include_title"),
                "target": (es.get("target") or {}).get("effective_adapter"),
                "attempts": r.get("attempts"),
                "status": rep.get("status"),
            }
        )
        for att in r.get("attempts", []):
            if att.get("attempt", 1) > 1 or att.get("status") == "failed":
                audit["retryOrInterrupt"].append({"label": r["label"], **att})
    (ARCHIVE / "strict_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ARCHIVE / "comparisons.json").write_text(
        json.dumps({"generatedAt": audit["generatedAt"], "comparisons": comparisons}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # 4) dataset snapshot (small files copied + hashes)
    ds_hash = {}
    for name in ("dataset.yaml", "cases.jsonl", "corpus.jsonl", "qrels.tsv", "LICENSE-NOTICE.md"):
        p = DATASET_DIR / name
        if p.exists():
            ds_hash[name] = {"path": str(p), "bytes": p.stat().st_size, "sha256": sha256(p)}
    for name in ("dataset.yaml", "qrels.tsv", "LICENSE-NOTICE.md"):
        src = DATASET_DIR / name
        if src.exists():
            shutil.copy2(src, ARCHIVE / name)
    (ARCHIVE / "dataset_snapshot.json").write_text(
        json.dumps({"dataset": "beir-scifact", "version": "1.1", "files": ds_hash}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # 5) copy driver log + manifest
    shutil.copy2("/tmp/rag261219/benchmark_driver.log", SOLVE_DIR / "run_benchmark.log")
    shutil.copy2(MANIFEST, ARCHIVE / "run_manifest.json")
    print("postprocess ok; comparisons=", len(comparisons), "audit strict=", audit["allEmbeddingModelMatch"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
