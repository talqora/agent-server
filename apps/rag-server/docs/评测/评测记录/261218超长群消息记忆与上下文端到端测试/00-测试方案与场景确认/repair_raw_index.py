#!/usr/bin/env python3
"""补跑 raw_index：大历史群在测试提速配置(5000条/tick)下命中 asyncpg 32767 参数上限，
改用 1200 条/tick 逐 tick 补建 L2 分块（复用生产 pipeline），并清理该配置性失败产生的死信。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import asyncpg

from rag_server.context import build_core, close_core
from rag_server.modules.agents.pipeline import GroupMemoryPipelineService, GroupMemoryStore
from rag_server.modules.agents.repository import AgentRepository
from rag_server.settings import get_settings

HERE = Path(__file__).resolve().parent
PREPARED = HERE / "prepared.json"
RAG_DSN = "postgresql://agent:agent@localhost:5433/agent_server"
AGENT_ID = 42


async def main() -> None:
    prep = json.loads(PREPARED.read_text(encoding="utf-8"))
    settings = get_settings()
    settings.group_pipeline_max_messages_per_tick = 1200  # 1200*17=20400 < asyncpg 32767 上限
    ctx = await build_core(settings)
    store = GroupMemoryStore(ctx.session_factory)
    pipeline = GroupMemoryPipelineService(
        store=store, repo=AgentRepository(ctx.session_factory), llm=ctx.llm,
        biz=ctx.biz_client, settings=settings, vector_store=getattr(ctx, "group_message_vector_store", None),
    )
    rag = await asyncpg.connect(RAG_DSN)
    started = time.time()
    try:
        for key, entry in sorted(prep["cases"].items(), key=lambda kv: kv[1]["index"]):
            gid = int(entry["groupId"])
            n = int(entry["history"]["turns"])
            row = await rag.fetchrow(
                "select contiguous_seq, status, coalesce(last_error,'') err from rag.processing_watermarks "
                "where scope_type='agent_group' and scope_id=$1 and view='raw_index'",
                f"{AGENT_ID}:{gid}",
            )
            raw = int(row["contiguous_seq"]) if row else 0
            if raw >= n:
                continue
            print(f"REPAIR {key} gid={gid} raw={raw}/{n}", flush=True)
            await rag.execute(
                "delete from rag.ingest_dead_letters where scope_id=$1 and view='raw_index'",
                f"{AGENT_ID}:{gid}",
            )
            for attempt in range(10):
                stats = await pipeline.tick(AGENT_ID, gid)
                row = await rag.fetchrow(
                    "select contiguous_seq, status, coalesce(last_error,'') err from rag.processing_watermarks "
                    "where scope_type='agent_group' and scope_id=$1 and view='raw_index'",
                    f"{AGENT_ID}:{gid}",
                )
                raw = int(row["contiguous_seq"]) if row else 0
                print(f"  attempt={attempt+1} raw={raw}/{n} status={row['status'] if row else None} err={(row['err'] if row else '')[:120]}", flush=True)
                if raw >= n:
                    break
                if row and row["status"] == "degraded" and not row["err"]:
                    break
            if raw < n:
                raise SystemExit(f"repair failed {key} raw={raw}/{n}")
    finally:
        await rag.close()
        await close_core(ctx)
    print(f"RAW_REPAIR_DONE elapsed={time.time()-started:.1f}s", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
