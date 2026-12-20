# ruff: noqa: RUF002
"""把评测平台 run 结果导出为归档（报告 JSON + 逐题精简 JSONL）。

用法：
  uv run python tools/export_eval_runs.py --out docs/评测/评测记录/<dir>/archive --runs 24 25 26 27
环境变量/参数：
  --base http://localhost:3101/api/internal/agent-eval  --token <X-Agent-Token>
精简逐题结果保留：caseKey/slices/passed/score/metrics/trace/attribution/
retrievedContexts(doc_id,context_id,chunk_index,title,score,rank)/judgeScores/errorMsg；
去掉 answer 正文与候选 chunk 大文本，避免归档膨胀。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _token(explicit: str | None) -> str:
    if explicit:
        return explicit
    env_token = os.environ.get("AGENT_INTERNAL_TOKEN")
    if env_token:
        return env_token
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


def _compact_context(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": ctx.get("doc_id"),
        "context_id": ctx.get("context_id"),
        "chunk_index": ctx.get("chunk_index"),
        "title": ctx.get("title"),
        "score": ctx.get("score"),
        "rank": ctx.get("rank"),
        "kb_id": ctx.get("kb_id"),
        "source_type": ctx.get("source_type"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:3101/api/internal/agent-eval")
    parser.add_argument("--token", default=None)
    parser.add_argument("--out", required=True)
    parser.add_argument("--runs", nargs="+", type=int, required=True)
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"X-Agent-Token": _token(args.token)}
    index: list[dict[str, Any]] = []
    for run_id in args.runs:
        resp = httpx.get(f"{args.base}/runs/{run_id}", headers=headers, timeout=120)
        resp.raise_for_status()
        detail = resp.json()["data"]
        run = detail["run"]
        report_name = f"run_{run_id}_report.json"
        results_name = f"run_{run_id}_results.jsonl"
        (out_dir / report_name).write_text(
            json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with (out_dir / results_name).open("w", encoding="utf-8") as fh:
            for row in detail["results"]:
                compact = {
                    "caseKey": row.get("caseKey"),
                    "caseName": row.get("caseName"),
                    "category": row.get("category"),
                    "orderIndex": row.get("orderIndex"),
                    "trialIndex": row.get("trialIndex"),
                    "passed": row.get("passed"),
                    "score": row.get("score"),
                    "slices": row.get("slices"),
                    "question": row.get("question"),
                    "attribution": row.get("attribution"),
                    "errorMsg": row.get("errorMsg"),
                    "metrics": row.get("metrics"),
                    "trace": row.get("trace"),
                    "judgeScores": row.get("judgeScores"),
                    "retrievedContexts": [
                        _compact_context(ctx) for ctx in (row.get("retrievedContexts") or [])
                    ],
                    "contextsBySource": {
                        source: [_compact_context(ctx) for ctx in ctxs]
                        for source, ctxs in (row.get("contextsBySource") or {}).items()
                    },
                }
                fh.write(json.dumps(compact, ensure_ascii=False) + "\n")
        eval_spec = run.get("evalSpec") or {}
        index.append(
            {
                "runId": run_id,
                "status": run.get("status"),
                "targetType": run.get("targetType"),
                "specHash": eval_spec.get("spec_hash"),
                "adapter": (eval_spec.get("target") or {}).get("adapter"),
                "effectiveAdapter": (eval_spec.get("target") or {}).get("effective_adapter"),
                "isProduction": (eval_spec.get("target") or {}).get("is_production"),
                "task": eval_spec.get("task"),
                "dataset": eval_spec.get("dataset"),
                "retrieval": eval_spec.get("retrieval"),
                "index": eval_spec.get("index"),
                "embedding": eval_spec.get("index"),
                "report": report_name,
                "results": results_name,
                "createdAt": run.get("createdAt"),
                "finishedAt": run.get("finishedAt"),
            }
        )
    index_path = out_dir / "runs_index.json"
    merged: dict[int, dict[str, Any]] = {}
    if index_path.exists():
        try:
            for item in json.loads(index_path.read_text(encoding="utf-8")):
                if isinstance(item, dict) and item.get("runId") is not None:
                    merged[int(item["runId"])] = item
        except Exception:
            merged = {}
    exported = len(index)
    for item in index:
        merged[int(item["runId"])] = item
    index = [merged[rid] for rid in sorted(merged)]
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"exported {exported} runs to {out_dir} (runs_index now {len(index)} runs)")


if __name__ == "__main__":
    main()
