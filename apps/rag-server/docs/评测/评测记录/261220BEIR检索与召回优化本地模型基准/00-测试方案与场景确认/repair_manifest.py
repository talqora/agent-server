#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""重建 archive/run_manifest.json（按 archive run report 与 selected_groups 校验后写入全部正式 run）。"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
SELECTED = SOLVE / "selected_groups.json"
MANIFEST = ARCHIVE / "run_manifest.json"
# 已确认的正式 runId 映射（按执行时间顺序）；R2 为后补可选组
LABEL_TO_RUN = {
    "B0": 127,
    "Q1": 128,
    "R1": 129,
    "R3": 130,
    "R4": 131,
    "R5": 132,
    "C1": 133,
    "C2": 134,
    "C3": 135,
    "S1": 136,
    "S2": 137,
    "S3": 138,
    "S4": 139,
    "Q2": 141,
    "R2": None,
}


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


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


def main() -> int:
    selected = json.loads(SELECTED.read_text(encoding="utf-8"))
    groups = {g["label"]: g for g in selected["groups"]}
    b0_opts = dict(groups["B0"]["options"])
    # 允许从环境/参数覆盖（可编辑本文件 LABEL_TO_RUN 后运行）
    import os

    for label in list(LABEL_TO_RUN):
        override = os.environ.get(f"RUN_{label}")
        if override:
            LABEL_TO_RUN[label] = int(override)
    entries: list[dict[str, Any]] = []
    for label, rid in LABEL_TO_RUN.items():
        if rid is None:
            continue
        rep_path = ARCHIVE / f"run_{rid}_report.json"
        if not rep_path.is_file():
            raise SystemExit(f"缺少 report: {rep_path}")
        report = json.loads(rep_path.read_text(encoding="utf-8"))
        es = report.get("evalSpec") or {}
        group = groups[label]
        expected = merge_options(b0_opts, group.get("options") or {})
        # 校验关键参数与预期一致
        idx = es.get("index") or {}
        ret = es.get("retrieval") or {}
        rr = es.get("rerank") or {}
        post = es.get("postprocess") or {}
        q = es.get("query") or {}
        assert idx.get("chunk_target_tokens") == expected["chunk_target_tokens"], label
        assert idx.get("chunk_max_tokens") == expected["chunk_max_tokens"], label
        assert idx.get("chunk_overlap_tokens") == expected["chunk_overlap_tokens"], label
        assert idx.get("include_section_path") == expected["include_section_path"], label
        assert ret.get("candidate_k") == expected["candidate_k"], label
        assert rr.get("top_n") == expected["rerank"]["top_n"], label
        assert post.get("max_chunks_per_doc") == expected["max_chunks_per_doc"], label
        assert post.get("packing_enabled") == expected["packing_enabled"], label
        assert post.get("packing_max_chars") == expected.get("packing_max_chars", 0) or expected["packing_enabled"], label
        assert q.get("rewrite_mode") == expected["query_rewrite_mode"], label
        m = report.get("metrics") or {}
        ib = m.get("index_build") or {}
        rv = m.get("retrieval") or {}
        entries.append(
            {
                "label": label,
                "type": group.get("type"),
                "purpose": group.get("purpose"),
                "configDiffs": group.get("config_diffs"),
                "payloadOptions": expected,
                "status": report.get("status"),
                "finalRunId": rid,
                "finalSpecHash": es.get("spec_hash"),
                "resultSummary": {
                    "status": report.get("status"),
                    "primaryMetricValue": m.get("primary_metric_value"),
                    "ndcg10": (rv.get("ndcg") or {}).get("10"),
                    "hit10": (rv.get("hit") or {}).get("10"),
                    "recall10": (rv.get("recall") or {}).get("10"),
                    "evidenceRecall10": (rv.get("evidence_recall") or {}).get("10"),
                    "rerankFallbackCases": (m.get("optimization") or {}).get("rerank_fallback_cases"),
                    "indexBuild": {
                        k: ib.get(k) for k in ("chunks", "build_ms", "prepare_ms", "reused", "index_fingerprint", "kb_id")
                    },
                },
            }
        )
    old = {}
    if MANIFEST.is_file():
        try:
            old = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    manifest = {
        "startedAt": old.get("startedAt") or "2026-12-20T20:55:40+08:00",
        "repairedAt": now(),
        "repairReason": "run_groups.py --force --label Q2 清空了 manifest 其它 label 条目（脚本 --force 语义缺陷），按 archive report + selected_groups 校验重建全部正式 run 条目；失败 run #140 记录于 aborted_runs.json",
        "apiBase": "http://localhost:3101/api/internal/agent-eval",
        "dataset": selected.get("dataset"),
        "policy": {
            "embedding": "Ollama qwen3-embedding:0.6b (1024d Q8_0) all runs",
            "rerank": "llama.cpp Qwen3-Reranker-0.6B Q8_0 /v1/rerank for all groups (B0 frozen enabled)",
            "queryRewriteLlm": "Ollama qwen3.5:4b only Q2 + Q3; no external API",
            "noModelSwitch": True,
            "goldEvidenceOverride": selected["gold_evidence"],
        },
        "runs": entries,
        "runIds": [e["finalRunId"] for e in entries],
        "finishedAt": now(),
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("repaired manifest runs:", [(e["label"], e["finalRunId"]) for e in entries])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
