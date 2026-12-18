#!/usr/bin/env python3
"""并行推进 43 个隔离群的群记忆流水线（调用生产 GroupMemoryPipelineService.tick）。

与 worker 内顺序循环使用同一套生产 pipeline/store/LLM 代码，仅把 43 个独立群并行编排，
用于历史数据准备阶段缩短评测等待时间；不修改任何生产逻辑与落库结果。
运行：GROUP_...=... uv run python pipeline_fill.py [--concurrency 6]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import asyncpg

from rag_server.context import build_core, close_core
from rag_server.modules.agents.pipeline import GroupMemoryPipelineService, GroupMemoryStore
from rag_server.modules.agents.repository import AgentRepository
from rag_server.settings import get_settings

HERE = Path(__file__).resolve().parent
RECORD_DIR = HERE.parent
ARCHIVE_DIR = RECORD_DIR / "archive"
PREPARED = HERE / "prepared.json"
BIZ_DSN = "postgresql://postgres:postgres@localhost:5432/our_chat"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
AGENT_ID = 42


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=6)
    args = ap.parse_args()
    prep = json.loads(PREPARED.read_text(encoding="utf-8"))
    settings = get_settings()
    ctx = await build_core(settings)
    store = GroupMemoryStore(ctx.session_factory)
    repo = AgentRepository(ctx.session_factory)
    pipeline = GroupMemoryPipelineService(
        store=store,
        repo=repo,
        llm=ctx.llm,
        biz=ctx.biz_client,
        settings=settings,
        vector_store=getattr(ctx, "group_message_vector_store", None),
    )
    rag = await asyncpg.connect(RAG_DSN)
    sem = asyncio.Semaphore(max(1, args.concurrency))
    started = time.time()
    results: dict[str, Any] = {}

    async def group_done(gid: int, n: int) -> tuple[int, int, int]:
        rows = await rag.fetch(
            "select view, contiguous_seq, status from rag.processing_watermarks "
            "where scope_type='agent_group' and scope_id=$1",
            f"{AGENT_ID}:{gid}",
        )
        wm = {r["view"]: int(r["contiguous_seq"]) for r in rows}
        return wm.get("raw_index", 0), wm.get("threads", 0), wm.get("summary_tree", 0)

    async def run_group(key: str, entry: dict[str, Any]) -> None:
        gid = int(entry["groupId"])
        n = int(entry["history"]["turns"])
        rem = n % 250
        expected_summary = n if (rem == 0 or rem >= 62) else n - rem
        async with sem:
            attempts = 0
            last_error = ""
            while attempts < 12:
                attempts += 1
                try:
                    stats = await pipeline.tick(AGENT_ID, gid)
                    steps = (stats or {}).get("steps") or {}
                    st = steps.get("summary_tree") or {}
                    if st.get("status") == "error":
                        last_error = str(st.get("error") or "")[:200]
                    elif st.get("status") == "pull_error":
                        last_error = str(st.get("error") or "")[:200]
                except Exception as exc:
                    last_error = f"{exc.__class__.__name__}: {exc}"[:200]
                raw, threads, summary = await group_done(gid, n)
                if raw >= n and threads >= n and summary >= expected_summary:
                    results[key] = {
                        "group": gid, "turns": n, "attempts": attempts,
                        "raw": raw, "threads": threads, "summary_tree": summary,
                        "expected_summary": expected_summary,
                        "elapsed_s": round(time.time() - started, 1),
                    }
                    print(f"DONE {key} gid={gid} n={n} attempts={attempts} summary={summary}/{expected_summary} elapsed={results[key]['elapsed_s']}s", flush=True)
                    return
                if attempts >= 4 and raw >= n and threads >= n and summary > 0:
                    # 摘要树个别窗口解析失败不阻塞其余视图；保留真实水位供报告归因
                    results[key] = {
                        "group": gid, "turns": n, "attempts": attempts,
                        "raw": raw, "threads": threads, "summary_tree": summary,
                        "expected_summary": expected_summary, "partial": True,
                        "last_error": last_error, "elapsed_s": round(time.time() - started, 1),
                    }
                    print(f"PARTIAL {key} gid={gid} n={n} attempts={attempts} raw={raw} threads={threads} summary={summary}/{expected_summary} err={last_error}", flush=True)
                    return
                await asyncio.sleep(0.5)
            results[key] = {
                "group": gid, "turns": n, "attempts": attempts,
                "raw": raw, "threads": threads, "summary_tree": summary,
                "expected_summary": expected_summary, "failed": True,
                "last_error": last_error, "elapsed_s": round(time.time() - started, 1),
            }
            print(f"FAILED {key} gid={gid} n={n} attempts={attempts} raw={raw} threads={threads} summary={summary} err={last_error}", flush=True)

    try:
        tasks = [
            asyncio.create_task(run_group(key, entry))
            for key, entry in sorted(prep["cases"].items(), key=lambda kv: kv[1]["index"])
        ]
        await asyncio.gather(*tasks)
    finally:
        await rag.close()
        await close_core(ctx)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    (ARCHIVE_DIR / "pipeline-fill.json").write_text(
        json.dumps({"elapsedSeconds": round(time.time() - started, 1), "cases": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"PIPELINE_FILL_DONE elapsed={round(time.time()-started,1)}s", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
