#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""真实冷查询延迟基准：生产 v2 集合（KB38）+ 真实 LlmClient(text-embedding-v4，无向量缓存)。

目的：补齐此前生产 P95 389ms 仅含缓存热 query embedding 的口径缺口，测量：
- 并发 1 / 并发 5 的 hybrid+title+doc1（无 rerank）分阶段延迟 embed/search_dense/search_bm25/pg/pack/total；
- 并发 1 的 hybrid+title+doc1 + qwen3-rerank 分阶段延迟与 rerank tokens。
探针为 BEIR 问题 + 唯一后缀（避免命中缓存；指标语义不作质量口径，仅测延迟）。
输出：/tmp/rag261219opt/cold_latency.json
"""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_core.db import make_engine, make_session_factory
from agent_core.llm import LlmClient

from rag_server.modules.knowledge.rerank import build_reranker, rerank_config_from_settings
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievalOptions
from rag_server.modules.knowledge.store import KnowledgeChunkStore
from rag_server.settings import get_settings

OUT = Path("/tmp/rag261219opt/cold_latency.json")
OWNER_ID = 119
KB_ID = 38  # production v2 集合 knowledge_base_chunks_v2 (12,281 points)
RERANK_QUERIES = 40


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


def summarize(rows: list[dict[str, Any]], stages: list[str]) -> dict[str, Any]:
    ok = [r for r in rows if r.get("ok")]
    out: dict[str, Any] = {
        "n": len(rows),
        "ok": len(ok),
        "failed": len(rows) - len(ok),
        "errors": sorted({str(r.get("error")) for r in rows if not r.get("ok")})[:5],
    }
    for stage in stages:
        vals = [float(r.get(stage) or 0) for r in ok]
        if not vals:
            continue
        out[stage] = {
            "avg": round(statistics.fmean(vals), 1),
            "p50": percentile(vals, 50),
            "p95": percentile(vals, 95),
            "max": round(max(vals), 1),
        }
    if "rerank_tokens" in rows[0] if rows else False:
        out["rerank_tokens_total"] = sum(int(r.get("rerank_tokens") or 0) for r in ok)
    return out


async def main() -> int:
    s = get_settings()
    engine = make_engine(s.database_url)
    sf = make_session_factory(engine)
    llm = LlmClient(
        base_url=s.resolved_llm_base_url,
        api_key=s.llm_api_key,
        chat_model=s.llm_chat_model,
        embed_model=s.llm_embed_model,
        timeout_s=s.llm_timeout_seconds,
        embed_base_url=s.llm_embed_base_url,
        embed_api_key=s.llm_embed_api_key,
    )
    store = KnowledgeChunkStore(
        address=s.milvus_address,
        token=s.milvus_token,
        collection=s.milvus_collection + "_v2",
        vector_size=int(s.milvus_vector_size),
        schema_version=2,
        analyzer="english",
    )
    repo = KnowledgeBaseRepository(sf)
    rerank_cfg = rerank_config_from_settings(
        s,
        overrides={
            "enabled": True,
            "provider": "dashscope",
            "model": "qwen3-rerank",
            "top_n": 50,
            "timeout_ms": 3000,
            "fail_open": True,
            "concurrency": 4,
        },
    )
    reranker = build_reranker(rerank_cfg)
    base_retriever = KnowledgeRetriever(repo=repo, llm=llm, store=store, settings=s)
    rerank_retriever = KnowledgeRetriever(
        repo=repo, llm=llm, store=store, settings=s, reranker=reranker
    )
    cases = [
        json.loads(line)
        for line in (Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact/cases.jsonl"))
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    questions = [str(c["question"]) for c in cases[:RERANK_QUERIES]]

    script_t0 = time.time()

    async def one_call(
        retriever: KnowledgeRetriever,
        query: str,
        options: RetrievalOptions,
        tag: str,
    ) -> dict[str, Any]:
        trace: dict[str, Any] = {}
        t0 = time.perf_counter()
        try:
            chunks = await retriever.retrieve(
                OWNER_ID, [KB_ID], query, 10, trace_out=trace, options=options
            )
            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            timings = trace.get("timings_ms") or {}
            rr = trace.get("rerank") or {}
            row = {
                "tag": tag,
                "query_chars": len(query),
                "ok": True,
                "returned": len(chunks),
                "total_ms": total_ms,
                "embed": timings.get("embed", 0),
                "search": timings.get("search", 0),
                "search_dense": timings.get("search_dense", 0),
                "search_bm25": timings.get("search_bm25", 0),
                "pg": timings.get("pg", 0),
                "rerank": timings.get("rerank", 0),
                "pack": timings.get("pack", 0),
                "rerank_used": bool(rr.get("used")),
                "rerank_fallback": bool(rr.get("fallback")),
                "rerank_tokens": int(rr.get("tokens") or 0),
                "route_counts": trace.get("route_counts"),
            }
        except Exception as exc:  # noqa: BLE001
            row = {
                "tag": tag,
                "query_chars": len(query),
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        return row

    stages = ["total_ms", "embed", "search", "search_dense", "search_bm25", "pg", "rerank", "pack"]
    no_rr_opts = RetrievalOptions(
        mode="hybrid", candidate_k=20, max_chunks_per_doc=1, query_rewrite_mode="off"
    )
    rr_opts = RetrievalOptions(
        mode="hybrid",
        candidate_k=20,
        max_chunks_per_doc=1,
        query_rewrite_mode="off",
        rerank=rerank_cfg,
    )

    # warmup（不记录）
    await one_call(base_retriever, "warmup unique query 20261219 latency probe", no_rr_opts, "warmup")
    rows: list[dict[str, Any]] = []

    # 场景 A：hybrid+title+doc1 并发1，30 条
    a_rows = []
    for i, q in enumerate(questions[:30]):
        row = await one_call(
            base_retriever, f"{q} [cold-probe-c1-{i}-20261219]", no_rr_opts, "hybrid_doc1_c1"
        )
        a_rows.append(row)
        rows.append(row)
        if not row.get("ok") and "Arrearage" in str(row.get("error")):
            break
    # 场景 B：并发5，30 条
    sem = asyncio.Semaphore(5)

    async def b_call(i: int, q: str) -> dict[str, Any]:
        async with sem:
            return await one_call(
                base_retriever, f"{q} [cold-probe-c5-{i}-20261219]", no_rr_opts, "hybrid_doc1_c5"
            )

    b_rows = list(await asyncio.gather(*(b_call(i, q) for i, q in enumerate(questions[:30]))))
    rows.extend(b_rows)
    # 场景 C：并发1 + qwen3-rerank，20 条
    c_rows = []
    for i, q in enumerate(questions[:20]):
        row = await one_call(
            rerank_retriever,
            f"{q} [cold-probe-rr-{i}-20261219]",
            rr_opts,
            "hybrid_doc1_rerank_c1",
        )
        c_rows.append(row)
        rows.append(row)
        if not row.get("ok") and "Arrearage" in str(row.get("error")):
            break

    result = {
        "generatedAt": now(),
        "elapsedSec": round(time.time() - script_t0, 1),
        "environment": {
            "target": "production_knowledge v2 real Milvus + PG + KnowledgeRetriever",
            "ownerUserId": OWNER_ID,
            "kbId": KB_ID,
            "collection": s.milvus_collection + "_v2",
            "embeddingModel": s.llm_embed_model,
            "embeddingDim": int(s.milvus_vector_size),
            "embed_api_base": s.llm_embed_base_url,
            "rerankModel": rerank_cfg.model,
            "query_embedding": "cold_real_api_no_cache",
            "query_rewrite_mode": "off",
            "candidate_k": 20,
            "max_chunks_per_doc": 1,
            "top_k": 10,
            "note": "探针=BEIR 问题+唯一后缀，强制走真实 embedding API；仅用于延迟口径，不用于检索质量指标。",
        },
        "scenarios": {
            "hybrid_doc1_c1": summarize(a_rows, stages),
            "hybrid_doc1_c5": summarize(b_rows, stages),
            "hybrid_doc1_rerank_c1": summarize(c_rows, stages),
        },
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"scenarios": result["scenarios"], "elapsedSec": result["elapsedSec"]}, ensure_ascii=False, indent=2), flush=True)
    await llm.close()
    await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
