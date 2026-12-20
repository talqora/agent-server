#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""本地模型单组件延迟基准（embedding 冷查询 + rerank 单请求），与 261219 API 冷查询基准对照。"""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
API_COLD = RECORD.parent / "261219BEIR检索与召回优化测试" / "archive" / "cold_query_latency.json"
DATASET = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
OLLAMA = "http://127.0.0.1:11434/v1/embeddings"
RERANK = "http://127.0.0.1:18081/v1/rerank"
EMB_MODEL = "qwen3-embedding:0.6b"
RERANK_MODEL = "Qwen3-Reranker-0.6B"


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def dist(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {}
    return {
        "n": len(vals),
        "avg": round(statistics.fmean(vals), 1),
        "p50": pct(vals, 50),
        "p95": pct(vals, 95),
        "max": round(max(vals), 1),
    }


def main() -> int:
    cases = [
        json.loads(line)
        for line in (DATASET / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    corpus = [
        json.loads(line)
        for line in (DATASET / "corpus.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    queries = [str(c.get("question") or c.get("case_name") or c.get("caseKey")) for c in cases[:30]]
    docs = []
    for i in range(40):
        row = corpus[i % len(corpus)]
        title = str(row.get("title") or "")
        text = str(row.get("text") or "")
        docs.append((title + "\n" + text)[:700])

    async def embed_batch(client: httpx.AsyncClient, inputs: list[str]) -> tuple[list[float], int]:
        t = time.perf_counter()
        r = await client.post(OLLAMA, json={"model": EMB_MODEL, "input": inputs}, timeout=60)
        r.raise_for_status()
        dt = (time.perf_counter() - t) * 1000
        usage = (r.json().get("usage") or {}).get("prompt_tokens", 0)
        return [round(dt, 1)], int(usage)

    async def rerank_one(client: httpx.AsyncClient, query: str) -> dict[str, Any]:
        t = time.perf_counter()
        r = await client.post(
            RERANK,
            json={"model": RERANK_MODEL, "query": query, "documents": docs, "top_n": 40},
            timeout=60,
        )
        r.raise_for_status()
        dt = (time.perf_counter() - t) * 1000
        body = r.json()
        scores = [x.get("relevance_score") for x in (body.get("results") or [])]
        return {
            "latency_ms": round(dt, 1),
            "tokens": int((body.get("usage") or {}).get("total_tokens", 0)),
            "results": len(scores),
            "max_score": max([s for s in scores if isinstance(s, (int, float))], default=None),
            "min_score": min([s for s in scores if isinstance(s, (int, float))], default=None),
        }

    async def main_async() -> dict[str, Any]:
        out: dict[str, Any] = {"generatedAt": now(), "embedding": {}, "rerank": {}}
        async with httpx.AsyncClient(timeout=120) as client:
            # embedding: unique suffix => no cross-run cache (direct Ollama, unique text per query)
            for conc in (1, 5):
                texts = [f"{q} [cold-{conc}-{i}-{time.time_ns()}]" for i, q in enumerate(queries)]
                lat: list[float] = []
                tokens = 0
                sem = asyncio.Semaphore(conc)

                async def one(t: str) -> None:
                    nonlocal tokens
                    async with sem:
                        vals, tok = await embed_batch(client, [t])
                        lat.extend(vals)
                        tokens += tok

                t0 = time.perf_counter()
                await asyncio.gather(*(one(t) for t in texts))
                wall_ms = round((time.perf_counter() - t0) * 1000, 1)
                out["embedding"][f"concurrency_{conc}"] = {
                    "n": len(lat),
                    "latency_ms": dist(lat),
                    "wall_ms": wall_ms,
                    "tokens_total": tokens,
                    "note": f"Ollama {EMB_MODEL} 1024d direct /v1/embeddings; unique suffix avoids cache",
                }
            # warm a single embedding request to include model loaded state
            # rerank: 30 queries x 40 docs (truncated 700 chars), concurrency 1 and 5
            for conc, n in ((1, 20), (5, 20)):
                sem = asyncio.Semaphore(conc)
                rows: list[dict[str, Any]] = []

                async def one_r(q: str) -> None:
                    async with sem:
                        rows.append(await rerank_one(client, q))

                t0 = time.perf_counter()
                await asyncio.gather(*(one_r(q) for q in queries[:n]))
                wall_ms = round((time.perf_counter() - t0) * 1000, 1)
                out["rerank"][f"concurrency_{conc}"] = {
                    "n": len(rows),
                    "latency_ms": dist([r["latency_ms"] for r in rows]),
                    "wall_ms": wall_ms,
                    "tokens_total": sum(r["tokens"] for r in rows),
                    "tokens_per_req": round(sum(r["tokens"] for r in rows) / max(1, len(rows)), 1),
                    "top1_score_range": [min([r["max_score"] for r in rows if r["max_score"] is not None] or [0]), max([r["max_score"] for r in rows if r["max_score"] is not None] or [0])],
                    "note": f"llama-server {RERANK_MODEL} /v1/rerank; {len(docs)} docs x <=700 chars, top_n=40; no client-side cache (直接 HTTP)",
                }
            return out

    result = asyncio.run(main_async())
    if API_COLD.exists():
        api = json.loads(API_COLD.read_text(encoding="utf-8"))
        sc = api.get("scenarios") or {}
        result["api_reference_261219_cold_latency"] = {
            k: {
                "n": (sc.get(k) or {}).get("n"),
                "total_ms": (sc.get(k) or {}).get("total_ms"),
                "embed_ms": (sc.get(k) or {}).get("embed"),
                "rerank_ms": (sc.get(k) or {}).get("rerank"),
            }
            for k in ("hybrid_doc1_c1", "hybrid_doc1_c5", "hybrid_doc1_rerank_c1")
            if k in sc
        }
        result["api_reference_note"] = "API 冷查询基准来自 261219BEIR检索与召回优化测试/archive/cold_query_latency.json（生产 KB38 + 真实 text-embedding-v4/qwen3-rerank，无缓存）"
    (ARCHIVE / "local_model_latency_benchmark.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2)[:2500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
