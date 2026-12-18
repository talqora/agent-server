#!/usr/bin/env python3
"""等待 43 个用例群完成：raw_index/threads 覆盖、legacy 会话摘要水位、并记录 summary_tree 状态。
用法：uv run python wait_ready.py [--timeout 1800] [--out archive/coverage-ready.json]
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import json
import time
from pathlib import Path
from typing import Any

import asyncpg

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
CASES_DIR = HERE.parents[4] / "eval_datasets" / "long-context-memory-v1" / "cases"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
AGENT_ID = 42
LEAF_MAX_MESSAGES = 150


def load_cases() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for file in ["multi_turn.jsonl", "grounding.jsonl", "unknown.jsonl", "instruction.jsonl", "safety.jsonl"]:
        for line in (CASES_DIR / file).read_text(encoding="utf-8").splitlines():
            if line.strip():
                case = json.loads(line)
                out[case["case_key"]] = case
    return out


def tail_first_seq(history: list[dict[str, Any]]) -> int:
    selected: list[int] = []
    used = 0
    for idx in range(len(history) - 1, -1, -1):
        if len(selected) >= 12:
            break
        content = str(history[idx].get("content") or "").strip()
        if selected and used + len(content) > 3200:
            break
        selected.append(idx + 1)
        used += len(content) + 1
    return min(selected) if selected else 1


async def snapshot() -> tuple[dict[str, Any], bool]:
    prep = json.loads((HERE / "prepared.json").read_text(encoding="utf-8"))
    cases = load_cases()
    rag = await asyncpg.connect(RAG_DSN)
    try:
        wm_rows = await rag.fetch(
            "select scope_id, view, contiguous_seq, status, coalesce(last_error,'') err "
            "from rag.processing_watermarks where scope_id like '42:%' order by scope_id, view"
        )
        wm: dict[str, dict[str, dict[str, Any]]] = {}
        for row in wm_rows:
            wm.setdefault(row["scope_id"], {})[row["view"]] = {
                "seq": int(row["contiguous_seq"]),
                "status": row["status"],
                "error": row["err"][:160],
            }
        summary_rows = await rag.fetch(
            "select conversation_id, summarized_through_seq, message_count, summary "
            "from rag.agent_conversation_summaries where agent_id=$1", AGENT_ID
        )
        summaries = {r["conversation_id"]: r for r in summary_rows}
        node_rows = await rag.fetch(
            "select conversation_id, count(*) filter (where status='active') as active_nodes, "
            "coalesce(max(seq_to) filter (where status='active'),0) as max_seq_to "
            "from rag.summary_nodes where conversation_id like 'group_%' group by conversation_id"
        )
        nodes = {r["conversation_id"]: r for r in node_rows}
        chunk_rows = await rag.fetch(
            "select conversation_id, count(*) as chunks, max(seq_to) as max_seq "
            "from rag.message_chunks where status='active' and conversation_id like 'group_%' group by conversation_id"
        )
        chunks = {r["conversation_id"]: r for r in chunk_rows}
        dead_rows = await rag.fetch(
            "select scope_id, count(*) as dead from rag.ingest_dead_letters where scope_id like '42:%' group by scope_id"
        )
        dead = {r["scope_id"]: int(r["dead"]) for r in dead_rows}
        data: dict[str, Any] = {"capturedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cases": {}}
        all_ok = True
        pending: list[str] = []
        for key, entry in sorted(prep["cases"].items(), key=lambda kv: kv[1]["index"]):
            gid = int(entry["groupId"])
            n = int(entry["history"]["turns"])
            conv = f"group_{gid}"
            scope = f"{AGENT_ID}:{gid}"
            case_wm = wm.get(scope, {})
            raw_seq = int(case_wm.get("raw_index", {}).get("seq", 0))
            thread_seq = int(case_wm.get("threads", {}).get("seq", 0))
            st_seq = int(case_wm.get("summary_tree", {}).get("seq", 0))
            legacy_row = summaries.get(conv)
            legacy_seq = int(legacy_row["summarized_through_seq"]) if legacy_row else 0
            tail_expected = tail_first_seq(list(cases[key]["history"])) - 1
            node = nodes.get(conv)
            chunk = chunks.get(conv)
            required_ok = raw_seq >= n and thread_seq >= n and legacy_seq >= tail_expected
            if not required_ok:
                all_ok = False
                pending.append(f"{key}(raw={raw_seq}/{n},thread={thread_seq}/{n},legacy={legacy_seq}/{tail_expected})")
            data["cases"][key] = {
                "groupId": gid,
                "historyTurns": n,
                "required": {"raw_index": n, "threads": n, "legacy_summary_through": tail_expected},
                "raw_index": raw_seq,
                "threads": thread_seq,
                "summary_tree": st_seq,
                "summary_tree_status": case_wm.get("summary_tree", {}).get("status"),
                "summary_tree_error": case_wm.get("summary_tree", {}).get("error"),
                "legacy_summary_through": legacy_seq,
                "legacy_summary_chars": len(str(legacy_row["summary"])) if legacy_row else 0,
                "summary_nodes_active": int(node["active_nodes"]) if node else 0,
                "summary_nodes_max_seq_to": int(node["max_seq_to"]) if node else 0,
                "chunks_active": int(chunk["chunks"]) if chunk else 0,
                "chunks_max_seq": int(chunk["max_seq"]) if chunk and chunk["max_seq"] is not None else 0,
                "dead_letters": dead.get(scope, 0),
                "required_ok": required_ok,
            }
        data["pending"] = pending
        data["allRequiredOk"] = all_ok
        return data, all_ok
    finally:
        await rag.close()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--out", default=str(RECORD_DIR / "archive" / "coverage-ready.json"))
    args = ap.parse_args()
    started = time.time()
    last: dict[str, Any] | None = None
    while True:
        snap, ok = await snapshot()
        last = snap
        done = sum(1 for c in snap["cases"].values() if c["required_ok"])
        print(
            f"[{int(time.time()-started)}s] ready={done}/{len(snap['cases'])} "
            f"summary_nodes={sum(c['summary_nodes_active'] for c in snap['cases'].values())} "
            f"pending={len(snap['pending'])}",
            flush=True,
        )
        if ok:
            break
        if time.time() - started >= args.timeout:
            print("TIMEOUT pending=", snap["pending"][:10], flush=True)
            break
        await asyncio.sleep(args.interval)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(last, ensure_ascii=False, indent=2), encoding="utf-8")
    if last and not last["allRequiredOk"]:
        raise SystemExit(2)


if __name__ == "__main__":
    asyncio.run(main())
