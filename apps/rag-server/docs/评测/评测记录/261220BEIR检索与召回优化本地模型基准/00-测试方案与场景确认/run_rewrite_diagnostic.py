#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""Q3 改写专项诊断执行脚本（独立于官方 BEIR 300 主指标）。

对冻结诊断切片（60 题，4 类扰动各 15）在 B0 同一隔离 KB / 同一真实
KnowledgeRetriever 检索链路下分别跑 query_rewrite_mode = off / rule / llm，
记录改写 trace/守卫/回退/延迟/token/检索指标；llm 模式实际调用本地
Ollama Qwen3.5-4B（temperature 0, max_tokens 512, think=false, timeout 2000ms）。
支持 --smoke 先跑 5 题冒烟（输出 archive/rewrite_llm_smoke.json）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.context import build_core, close_core  # noqa: E402
from rag_server.modules.evals.cache import CachedEmbeddingClient, EmbeddingCache, default_cache_dir  # noqa: E402
from rag_server.modules.evals.retrieval_metrics import compute_retrieval_metrics  # noqa: E402
from rag_server.modules.evals.stats import paired_bootstrap_delta, percentile  # noqa: E402
from rag_server.modules.evals.targets import chunk_to_context  # noqa: E402
from rag_server.modules.knowledge.rerank import build_reranker, rerank_config_from_settings  # noqa: E402
from rag_server.modules.knowledge.repository import KnowledgeBaseRepository  # noqa: E402
from rag_server.modules.knowledge.retriever import KnowledgeRetriever, RetrievalOptions  # noqa: E402
from rag_server.settings import get_settings  # noqa: E402

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = Path(__file__).resolve().parent
CASES_FILE = SOLVE / "rewrite_diagnostic_cases.json"
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_qrels() -> dict[str, list[str]]:
    qrels: dict[str, list[str]] = {}
    for line in (DATASETS / "qrels.tsv").read_text(encoding="utf-8").splitlines()[1:]:
        if not line.strip():
            continue
        qid, doc_id, score = line.split("\t")
        if float(score) > 0:
            qrels.setdefault(qid, []).append(doc_id)
    return qrels


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(percentile(s, p), 2)


def summarize_mode(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = ["ndcg@10", "hit@10", "recall@10", "evidence_recall@10"]
    out: dict[str, Any] = {"n": len(rows)}
    for m in metrics:
        vals = [float(r["metrics"][m]) for r in rows if r["metrics"].get(m) is not None]
        out[m] = {
            "mean": round(statistics.fmean(vals), 4) if vals else None,
            "ci95": None,
        }
    out.update(
        {
            "rewrite_changed_cases": sum(1 for r in rows if r["rewrite"].get("changed")),
            "rewrite_changed_rate": round(sum(1 for r in rows if r["rewrite"].get("changed")) / len(rows), 4) if rows else 0.0,
            "changed_vs_normalized_cases": sum(1 for r in rows if r.get("changedVsNormalized")),
            "changed_vs_normalized_rate": round(sum(1 for r in rows if r.get("changedVsNormalized")) / len(rows), 4) if rows else 0.0,
            "rewrite_calls": sum(int(r["rewrite"].get("rewrite_calls") or 0) for r in rows),
            "rewrite_tokens": sum(int(r["rewrite"].get("rewrite_tokens") or 0) for r in rows),
            "llm_used_cases": sum(1 for r in rows if r["rewrite"].get("llm_used")),
            "fallback_cases": sum(1 for r in rows if r["rewrite"].get("fallback_used")),
            "fallback_rate": round(sum(1 for r in rows if r["rewrite"].get("fallback_used")) / len(rows), 4) if rows else 0.0,
            "fallback_reasons": {},
            "guard_pass_rate": round(
                sum(1 for r in rows if "guard_failed" not in str(r["rewrite"].get("rewrite_reason") or "")) / len(rows), 4
            ) if rows else 0.0,
            "guard_failed_cases": sum(1 for r in rows if "guard_failed" in str(r["rewrite"].get("rewrite_reason") or "")),
            "latency_ms": {
                "avg": round(statistics.fmean([float(r["rewrite"].get("rewrite_latency_ms") or 0) for r in rows]), 2),
                "p50": pct([float(r["rewrite"].get("rewrite_latency_ms") or 0) for r in rows], 50),
                "p95": pct([float(r["rewrite"].get("rewrite_latency_ms") or 0) for r in rows], 95),
                "p99": pct([float(r["rewrite"].get("rewrite_latency_ms") or 0) for r in rows], 99),
            },
        }
    )
    reasons: dict[str, int] = {}
    fallback_cats: dict[str, int] = {}
    guard_failed = 0
    for r in rows:
        reason = str(r["rewrite"].get("rewrite_reason") or "")
        if "guard_failed" in reason:
            guard_failed += 1
        if r["rewrite"].get("fallback_used"):
            key = reason
            reasons[key] = reasons.get(key, 0) + 1
            if "llm_timeout" in reason:
                cat = "timeout"
            elif "guard_failed" in reason:
                cat = "guard_failed"
            elif "llm_parse_failed" in reason:
                cat = "parse_failed"
            elif "llm_error" in reason or "llm_unavailable" in reason:
                cat = "error"
            else:
                cat = "other"
            fallback_cats[cat] = fallback_cats.get(cat, 0) + 1
    out["fallback_reasons"] = reasons
    out["fallback_categories"] = fallback_cats
    out["guard_failed_cases"] = guard_failed
    out["guard_pass_rate"] = round((len(rows) - guard_failed) / len(rows), 4) if rows else 0.0
    return out


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = list(payload["cases"])
    if args.smoke:
        cases = cases[:5]
    qrels = load_qrels()
    b0_report = json.loads((ARCHIVE / "run_127_report.json").read_text(encoding="utf-8"))
    ib = (b0_report.get("metrics") or {}).get("index_build") or {}
    kb_id = int(ib["kb_id"])
    agent_id = int(ib["agent_id"])
    owner_id = int(ib["owner_user_id"])
    ctx = await build_core(settings)
    try:
        repo = KnowledgeBaseRepository(ctx.session_factory)
        cache = EmbeddingCache(
            default_cache_dir(settings) / "embeddings.sqlite3",
            embed_model=str(settings.llm_embed_model),
            dim=int(settings.milvus_vector_size),
        )
        cached_llm = CachedEmbeddingClient(ctx.llm, cache=cache)
        rerank_cfg = rerank_config_from_settings(
            settings,
            overrides={
                "enabled": True,
                "provider": "local",
                "model": "Qwen3-Reranker-0.6B",
                "base_url": "http://127.0.0.1:18081/v1/rerank",
                "top_n": 40,
                "timeout_ms": 3000,
                "fail_open": True,
                "concurrency": 4,
                "doc_max_chars": 2000,
            },
        )
        reranker = build_reranker(rerank_cfg)
        modes = ["llm"] if args.smoke else ["off", "rule", "llm"]
        results: dict[str, list[dict[str, Any]]] = {}
        smoke_rows: list[dict[str, Any]] = []
        for mode in modes:
            retriever = KnowledgeRetriever(
                repo=repo, llm=cached_llm, store=ctx.knowledge_store, settings=settings, reranker=reranker
            )
            options = RetrievalOptions(
                mode="hybrid",
                candidate_k=20,
                rrf_k=60,
                dense_weight=1.0,
                bm25_weight=1.0,
                fusion="rrf",
                max_chunks_per_doc=1,
                adjacent_expand=0,
                mmr_enabled=False,
                rerank=rerank_cfg,
                query_rewrite_mode=mode,
                packing_enabled=False,
                packing_max_chars=0,
                per_doc_max_chars=1200,
            )
            mode_rows: list[dict[str, Any]] = []
            for case in cases:
                trace: dict[str, Any] = {}
                t0 = time.perf_counter()
                chunks = await retriever.retrieve_for_agent(
                    agent_id,
                    owner_id,
                    str(case["question"]),
                    10,
                    trace_out=trace,
                    options=options,
                    include_query_text=True,
                )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                contexts = [chunk_to_context(c, rank) for rank, c in enumerate(chunks, start=1)]
                rm = compute_retrieval_metrics(
                    retrieved_contexts=contexts,
                    relevant_doc_ids=qrels.get(str(case["source_case_key"]), []),
                    gold_evidence=case.get("gold_evidence_v2") or [],
                    k_values=[1, 3, 5, 10],
                )
                qp = trace.get("query_processing") or {}
                row = {
                    "mode": mode,
                    "diagKey": case["diag_key"],
                    "sourceCaseKey": case["source_case_key"],
                    "transform": case["transform"],
                    "originalQuestion": case["original_question"],
                    "inputQuestion": case["question"],
                    "normalizedQuery": qp.get("normalized_query"),
                    "retrievalQuery": qp.get("retrieval_query"),
                    "changedVsOriginal": bool((qp.get("retrieval_query") or "") != case["original_question"]),
                    "changedVsNormalized": bool(
                        (qp.get("retrieval_query") or "") != (qp.get("normalized_query") or "")
                    ),
                    "rewrite": {
                        "rewrite_mode": qp.get("rewrite_mode"),
                        "rewrite_reason": qp.get("rewrite_reason"),
                        "changed": qp.get("changed"),
                        "fallback_used": qp.get("fallback_used"),
                        "llm_used": qp.get("llm_used"),
                        "llm_model": qp.get("llm_model"),
                        "rewrite_calls": qp.get("rewrite_calls"),
                        "rewrite_tokens": qp.get("rewrite_tokens"),
                        "rewrite_latency_ms": qp.get("rewrite_latency_ms"),
                        "guard_result": qp.get("guard_result"),
                        "query_type": qp.get("query_type"),
                    },
                    "metrics": {
                        "ndcg@10": (rm.get("ndcg") or {}).get("10"),
                        "hit@10": 1.0 if (rm.get("hit") or {}).get("10") else 0.0,
                        "recall@10": (rm.get("recall") or {}).get("10"),
                        "evidence_recall@10": (rm.get("evidence_recall") or {}).get("10"),
                    },
                    "latencyMs": latency_ms,
                    "top10DocIds": [c.get("doc_id") for c in contexts],
                    "traceRerank": trace.get("rerank"),
                    "traceTimingsMs": trace.get("timings_ms"),
                }
                # trace query_processing has replacement key retrieval_query only if include_text=True
                if qp.get("retrieval_query") is None:
                    row["retrievalQuery"] = None
                mode_rows.append(row)
                if args.smoke:
                    smoke_rows.append(row)
            results[mode] = mode_rows
            if not args.smoke:
                print(f"mode={mode} done n={len(mode_rows)}", flush=True)
        if args.smoke:
            out = {
                "generatedAt": now(),
                "smoke": True,
                "model": settings.knowledge_query_rewrite_model,
                "cases": smoke_rows,
                "summary": summarize_mode(smoke_rows),
                "boundary": "llm 模式小样本冒烟（5 题），验证不超时/JSON 可解析/守卫/延迟与 token 可记录；不计入 Q3 全量结果",
            }
            (ARCHIVE / "rewrite_llm_smoke.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(out["summary"], ensure_ascii=False, indent=2))
            return 0
        summary = {mode: summarize_mode(rows) for mode, rows in results.items()}
        # 按 transform 分组
        by_transform: dict[str, dict[str, Any]] = {}
        for mode, rows in results.items():
            for tr in ("mention", "whitespace", "long_message", "typo"):
                sub = [r for r in rows if r["transform"] == tr]
                by_transform.setdefault(tr, {})[mode] = summarize_mode(sub)
        # 配对对比 rule/llm vs off
        comparisons: dict[str, Any] = {}
        for cand in ("rule", "llm"):
            crows = {r["diagKey"]: r for r in results[cand]}
            brows = {r["diagKey"]: r for r in results["off"]}
            keys = sorted(set(crows) & set(brows))
            comp: dict[str, Any] = {}
            for m in ("ndcg@10", "hit@10", "recall@10", "evidence_recall@10"):
                cv = [float(crows[k]["metrics"][m]) for k in keys if crows[k]["metrics"].get(m) is not None]
                bv = [float(brows[k]["metrics"][m]) for k in keys if brows[k]["metrics"].get(m) is not None]
                if len(cv) == len(bv) and cv:
                    comp[m] = paired_bootstrap_delta(cv, bv)
            comparisons[f"{cand}_vs_off"] = comp
        out = {
            "generatedAt": now(),
            "version": payload["version"],
            "datasetFile": str(CASES_FILE),
            "datasetSha256": __import__("hashlib").sha256(CASES_FILE.read_bytes()).hexdigest(),
            "kb": {"kbId": kb_id, "agentId": agent_id, "ownerUserId": owner_id, "fromB0RunId": 127},
            "model": {
                "embedding": settings.llm_embed_model,
                "rerank": "Qwen3-Reranker-0.6B",
                "query_rewrite": settings.knowledge_query_rewrite_model,
                "rewrite_params": {
                    "timeout_ms": settings.knowledge_query_rewrite_timeout_ms,
                    "max_chars": settings.knowledge_query_rewrite_max_chars,
                    "history_turns": settings.knowledge_query_rewrite_history_turns,
                    "cache_ttl_s": settings.knowledge_query_rewrite_cache_ttl_s,
                    "temperature": settings.knowledge_query_rewrite_temperature,
                    "max_tokens": settings.knowledge_query_rewrite_max_tokens,
                    "disable_thinking": settings.knowledge_query_rewrite_disable_thinking,
                },
            },
            "summary": summary,
            "byTransform": by_transform,
            "comparisons": comparisons,
            "rows": results,
            "boundary": "独立冻结诊断切片（60 题，各扰动 15 题 <30 仅趋势），不混入官方 BEIR 300 主指标；llm 模式改写调用本地 Qwen3.5-4B",
        }
        (ARCHIVE / "rewrite_diagnostic.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with (ARCHIVE / "rewrite_diagnostic_results.jsonl").open("w", encoding="utf-8") as fh:
            for mode, rows in results.items():
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(json.dumps({"summary": {k: {kk: vv for kk, vv in v.items() if kk in ("n", "ndcg@10", "hit@10", "changed_rate", "rewrite_changed_rate", "fallback_rate", "rewrite_calls", "rewrite_tokens", "latency_ms")} for k, v in summary.items()}, "comparisons": comparisons}, ensure_ascii=False, indent=2))
        return 0
    finally:
        await close_core(ctx)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    raise SystemExit(asyncio.run(main_async(ap.parse_args())))
