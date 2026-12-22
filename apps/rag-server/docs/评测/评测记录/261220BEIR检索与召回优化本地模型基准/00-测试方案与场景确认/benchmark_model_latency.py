#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""本地模型单组件延迟/吞吐基准（embedding c1/c5、rerank c1/c5、query rewrite c1）。

- 直接调用 Ollama http://127.0.0.1:11434/v1 与 llama-server http://127.0.0.1:18081/v1/rerank；
- 不混入质量 run 延迟；embedding 查询文本加唯一后缀避免缓存；rerank 用真实 BEIR 查询/文档片段；
- rewrite 用本地 qwen3.5:4b（若未安装则记录 skipped，不换模型）；
- 记录模型/权重 SHA/服务启动参数/内存占用（若 ps 可读）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
DATASET = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
OLLAMA_BASE = "http://127.0.0.1:11434/v1"
RERANK_URL = "http://127.0.0.1:18081/v1/rerank"
EMBED_MODEL = "qwen3-embedding:0.6b"
RERANK_MODEL = "Qwen3-Reranker-0.6B"
REWRITE_MODEL = "qwen3.5:4b"
RERANK_WEIGHTS = Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, round((p / 100.0) * (len(s) - 1))))
    return round(s[idx], 1)


def dist(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"n": 0}
    return {
        "n": len(vals),
        "avg": round(statistics.fmean(vals), 1),
        "p50": pct(vals, 50),
        "p95": pct(vals, 95),
        "p99": pct(vals, 99),
        "max": round(max(vals), 1),
    }


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def run_embedding(client: httpx.AsyncClient, queries: list[str]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for conc in (1, 5):
        texts = [f"{q} [latency-probe-{conc}-{i}-{time.time_ns()}]" for i, q in enumerate(queries)]
        lat: list[float] = []
        sem = asyncio.Semaphore(conc)
        tokens = 0

        async def one(text: str) -> None:
            nonlocal tokens
            async with sem:
                t = time.perf_counter()
                r = await client.post(
                    f"{OLLAMA_BASE}/embeddings",
                    json={"model": EMBED_MODEL, "input": [text]},
                    timeout=60,
                )
                r.raise_for_status()
                lat.append(round((time.perf_counter() - t) * 1000, 1))
                tokens += int((r.json().get("usage") or {}).get("prompt_tokens", 0) or 0)

        t0 = time.perf_counter()
        await asyncio.gather(*(one(t) for t in texts))
        wall_ms = round((time.perf_counter() - t0) * 1000, 1)
        res[f"concurrency_{conc}"] = {
            "requests": len(texts),
            "latency_ms": dist(lat),
            "wall_ms": wall_ms,
            "qps": round(len(texts) / (wall_ms / 1000.0), 2),
            "tokens_total": tokens,
            "tokens_per_s": round(tokens / (wall_ms / 1000.0), 1) if wall_ms > 0 else None,
        }
    return res


async def run_rerank(client: httpx.AsyncClient, queries: list[str], docs: list[str]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for conc, top_n in ((1, 40), (5, 40), (1, 100)):
        sem = asyncio.Semaphore(conc)
        lat: list[float] = []
        tokens = 0

        async def one(query: str) -> None:
            nonlocal tokens
            async with sem:
                t = time.perf_counter()
                r = await client.post(
                    RERANK_URL,
                    json={"model": RERANK_MODEL, "query": query, "documents": docs[:top_n], "top_n": top_n},
                    timeout=120,
                )
                r.raise_for_status()
                lat.append(round((time.perf_counter() - t) * 1000, 1))
                tokens += int((r.json().get("usage") or {}).get("total_tokens", 0) or 0)

        t0 = time.perf_counter()
        await asyncio.gather(*(one(q) for q in queries))
        wall_ms = round((time.perf_counter() - t0) * 1000, 1)
        res[f"concurrency_{conc}_top{top_n}_docs{len(docs[:top_n])}"] = {
            "requests": len(queries),
            "latency_ms": dist(lat),
            "wall_ms": wall_ms,
            "qps": round(len(queries) / (wall_ms / 1000.0), 2),
            "tokens_total": tokens,
            "tokens_per_req": round(tokens / len(queries), 1) if queries else None,
        }
    return res


async def run_rewrite(client: httpx.AsyncClient, queries: list[str]) -> dict[str, Any]:
    tags = await client.get(f"{OLLAMA_BASE.replace('/v1', '')}/api/tags", timeout=10)
    tags.raise_for_status()
    names = [m.get("name") for m in (tags.json().get("models") or [])]
    if REWRITE_MODEL not in names:
        return {"skipped": True, "reason": f"model {REWRITE_MODEL} not installed", "installed": names}
    system = (
        "你是检索查询改写器。只输出 JSON,不要解释。规则:保留否定词/数字/实体/引号;"
        "不得引入原文没有的事实;仅当需要消解指代/口语/错别字/跨语言时改写;"
        '输出格式:{"query_type":"...","standalone_query":"...","variants":[],'
        '"constraints":{"negations":[],"entities":[],"numbers":[]},"reason":"...","confidence":0.0}'
    )
    lat: list[float] = []
    tokens = 0
    ok = 0
    for q in queries:
        t = time.perf_counter()
        r = await client.post(
            f"{OLLAMA_BASE}/chat/completions",
            json={
                "model": REWRITE_MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": f"历史:\n(无)\n当前问题:\n{q}"},
                ],
                "temperature": 0.0,
                "max_tokens": 512,
                "reasoning_effort": "none",
                "stream": False,
            },
            timeout=30,
        )
        r.raise_for_status()
        lat.append(round((time.perf_counter() - t) * 1000, 1))
        body = r.json()
        tokens += int((body.get("usage") or {}).get("total_tokens", 0) or 0)
        try:
            content = body["choices"][0]["message"]["content"] or ""
            json.loads(content[content.find("{") : content.rfind("}") + 1])
            ok += 1
        except Exception:
            pass
    return {
        "model": REWRITE_MODEL,
        "requests": len(queries),
        "json_parse_ok": ok,
        "latency_ms": dist(lat),
        "tokens_total": tokens,
        "tokens_per_req": round(tokens / len(queries), 1) if queries else None,
    }


async def main_async() -> int:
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
    queries = [str(c.get("question") or "") for c in cases[:20]]
    docs = [(str(r.get("title") or "") + "\n" + str(r.get("text") or ""))[:700] for r in corpus[:100]]
    out: dict[str, Any] = {
        "generatedAt": now(),
        "endpoints": {"ollama": OLLAMA_BASE, "rerank": RERANK_URL},
        "models": {
            "embedding": {"model": EMBED_MODEL, "dim": 1024, "runtime": "Ollama"},
            "rerank": {
                "model": RERANK_MODEL,
                "runtime": "llama.cpp llama-server /v1/rerank",
                "weightsPath": str(RERANK_WEIGHTS),
                "weightsSha256": sha256_file(RERANK_WEIGHTS),
            },
            "queryRewrite": {"model": REWRITE_MODEL, "runtime": "Ollama"},
        },
        "boundary": "直接模型组件基准（非生产质量 run 延迟）；embedding 加唯一后缀避开缓存；rerank 为真实 BEIR 文本；不混入质量 run",
    }
    async with httpx.AsyncClient(timeout=120) as client:
        for name, coro in (
            ("embedding", run_embedding(client, queries)),
            ("rerank", run_rerank(client, queries, docs)),
            ("query_rewrite", run_rewrite(client, queries[:10])),
        ):
            try:
                out[name] = await coro
            except Exception as exc:
                out[name] = {"error": f"{exc.__class__.__name__}: {exc}"}
    # 进程/内存快照（脱敏）
    try:
        ps_out = subprocess.run(
            ["ps", "-axo", "pid,rss,command"], capture_output=True, text=True, timeout=10
        ).stdout
        procs = []
        for line in ps_out.splitlines():
            if any(k in line for k in ("llama-server", "ollama serve")) and "grep" not in line:
                parts = line.strip().split(None, 2)
                if len(parts) == 3:
                    procs.append({"pid": int(parts[0]), "rssMB": round(int(parts[1]) / 1024, 1), "command": parts[2][:300]})
        out["processes"] = procs
    except Exception:
        out["processes"] = []
    (ARCHIVE / "model_latency_benchmark.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k in ("embedding", "rerank", "query_rewrite")}, ensure_ascii=False, indent=2)[:2500])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
