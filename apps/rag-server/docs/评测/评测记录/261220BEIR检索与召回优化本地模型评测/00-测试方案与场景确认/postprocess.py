#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 本地模型 BEIR 对比批次后处理。

读取本记录 archive/run_* 与 261219 归档 API reference run，生成：
- strict_audit.json：本地 18 run 严格性审计（模型统一、配置、rerank 使用/fallback）
- comparisons.json：本地 vs API 同题配对 Bootstrap 对比（20 组）
- analysis_summary.json：全部本地/API run 指标、延迟、token、缓存汇总
- gap_overview.json：分组质量/延迟/成本差距与配置一致性校验
- dataset_snapshot.json：BEIR 数据集文件哈希与统计
- evidence_chain_audit.json：本地 + API 对照逐题证据链摘要
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
SOLVE = RECORD / "00-测试方案与场景确认"
ARCHIVE = RECORD / "archive"
API_RECORD = RECORD.parent / "261219BEIR检索与召回优化测试"
API_ARCHIVE = API_RECORD / "archive"
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
LOCAL_MODEL = "qwen3-embedding:0.6b"
LOCAL_RERANK_MODEL = "Qwen3-Reranker-0.6B"
DIM = 1024
SEED = "0af6ee826e00d764"

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.modules.evals.stats import paired_bootstrap_delta  # noqa: E402


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_dir_rows(record_archive: Path, run_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rep = json.loads((record_archive / f"run_{run_id}_report.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (record_archive / f"run_{run_id}_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return rep, rows


def case_metric(rows: list[dict[str, Any]], metric_name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in rows:
        rm = (row.get("metrics") or {}).get("retrieval_metrics") or {}
        key = str(row.get("caseKey"))
        if metric_name == "ndcg@10":
            val = (rm.get("ndcg") or {}).get("10")
        elif metric_name == "ndcg@5":
            val = (rm.get("ndcg") or {}).get("5")
        elif metric_name == "hit@10":
            val = 1.0 if (rm.get("hit") or {}).get("10") else 0.0
        elif metric_name == "hit@1":
            val = 1.0 if (rm.get("hit") or {}).get("1") else 0.0
        elif metric_name == "hit@3":
            val = 1.0 if (rm.get("hit") or {}).get("3") else 0.0
        elif metric_name == "hit@5":
            val = 1.0 if (rm.get("hit") or {}).get("5") else 0.0
        elif metric_name == "recall@10":
            val = (rm.get("recall") or {}).get("10")
        elif metric_name == "recall@1":
            val = (rm.get("recall") or {}).get("1")
        elif metric_name == "precision@10":
            val = (rm.get("precision") or {}).get("10")
        elif metric_name == "mrr":
            val = rm.get("mrr")
        elif metric_name == "map":
            val = rm.get("map")
        elif metric_name == "evidence_recall@10":
            val = (rm.get("evidence_recall") or {}).get("10")
        elif metric_name == "evidence_precision@10":
            val = (rm.get("evidence_precision") or {}).get("10")
        elif metric_name == "full_recall@10":
            val = (rm.get("full_recall") or {}).get("10")
            if isinstance(val, bool):
                val = 1.0 if val else 0.0
        else:
            val = None
        if isinstance(val, (int, float)):
            out[key] = float(val)
    return out


def run_summary(label: str, run_id: int, report: dict[str, Any], record: str, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    es = report.get("evalSpec") or {}
    m = report.get("metrics") or {}
    rv = m.get("retrieval") or {}
    lat = m.get("latency") or {}
    tok = m.get("tokens") or {}
    opt = m.get("optimization") or {}
    ib = m.get("index_build") or {}
    idx = es.get("index") or {}
    rr = es.get("rerank") or {}
    ret = es.get("retrieval") or {}
    post = es.get("postprocess") or {}
    q = es.get("query") or {}
    tgt = es.get("target") or {}
    return {
        "label": label,
        "record": record,
        "runId": run_id,
        "status": report.get("status"),
        "specHash": es.get("spec_hash"),
        "code": es.get("code"),
        "target": tgt.get("effective_adapter"),
        "mode": ret.get("mode"),
        "candidateK": ret.get("candidate_k"),
        "topK": ret.get("top_k"),
        "fusion": ret.get("fusion"),
        "denseWeight": ret.get("dense_weight"),
        "bm25Weight": ret.get("bm25_weight"),
        "maxChunksPerDoc": post.get("max_chunks_per_doc"),
        "queryRewriteMode": q.get("rewrite_mode"),
        "chunkerVersion": idx.get("chunker_version"),
        "parserVersion": idx.get("parser_version"),
        "includeTitle": idx.get("include_title"),
        "includeSectionPath": idx.get("include_section_path"),
        "indexVersion": idx.get("index_version"),
        "collection": idx.get("collection"),
        "bm25Analyzer": idx.get("bm25_analyzer"),
        "embeddingModel": idx.get("embedding_model"),
        "embeddingDim": idx.get("embedding_dim"),
        "rerankEnabled": bool(rr.get("enabled")),
        "rerankProvider": rr.get("provider") if rr.get("enabled") else None,
        "rerankModel": rr.get("model") if rr.get("enabled") else None,
        "rerankBaseUrl": rr.get("base_url") if rr.get("enabled") else None,
        "rerankTopN": rr.get("top_n") if rr.get("enabled") else None,
        "primaryMetricValue": m.get("primary_metric_value"),
        "ndcg1": (rv.get("ndcg") or {}).get("1"),
        "ndcg3": (rv.get("ndcg") or {}).get("3"),
        "ndcg5": (rv.get("ndcg") or {}).get("5"),
        "ndcg10": (rv.get("ndcg") or {}).get("10"),
        "hit1": (rv.get("hit") or {}).get("1"),
        "hit3": (rv.get("hit") or {}).get("3"),
        "hit5": (rv.get("hit") or {}).get("5"),
        "hit10": (rv.get("hit") or {}).get("10"),
        "recall1": (rv.get("recall") or {}).get("1"),
        "recall3": (rv.get("recall") or {}).get("3"),
        "recall5": (rv.get("recall") or {}).get("5"),
        "recall10": (rv.get("recall") or {}).get("10"),
        "precision10": (rv.get("precision") or {}).get("10"),
        "mrr": rv.get("mrr"),
        "map": rv.get("map"),
        "fullRecall10": (rv.get("full_recall") or {}).get("10"),
        "evidenceRecall10": (rv.get("evidence_recall") or {}).get("10"),
        "evidencePrecision10": (rv.get("evidence_precision") or {}).get("10"),
        "zeroHitCases": (
            sum(1 for v in case_metric(rows or [], "hit@10").values() if v <= 0.0)
            if rows is not None
            else None
        ),
        "slices": m.get("slices"),
        "passRate": m.get("pass_rate"),
        "tokens": tok,
        "latency": lat,
        "optimization": opt,
        "indexBuild": {
            "chunks": ib.get("chunks"),
            "buildMs": ib.get("build_ms"),
            "prepareMs": ib.get("prepare_ms"),
            "embedTotalMs": ib.get("embed_total_ms"),
            "cache": ib.get("cache"),
            "collection": ib.get("collection"),
            "reused": ib.get("reused"),
            "kbId": ib.get("kb_id"),
        },
        "evalSpecOptions": es.get("options"),
        "indexCache": (ib.get("cache") or {}),
    }


def config_fields(es: dict[str, Any]) -> dict[str, Any]:
    idx = es.get("index") or {}
    ret = es.get("retrieval") or {}
    post = es.get("postprocess") or {}
    q = es.get("query") or {}
    rr = es.get("rerank") or {}
    return {
        "target": (es.get("target") or {}).get("effective_adapter"),
        "mode": ret.get("mode"),
        "chunker_version": idx.get("chunker_version"),
        "parser_version": idx.get("parser_version"),
        "chunk_size": idx.get("chunk_size"),
        "chunk_overlap": idx.get("chunk_overlap"),
        "include_title": idx.get("include_title"),
        "include_section_path": idx.get("include_section_path"),
        "index_version": idx.get("index_version"),
        "bm25_analyzer": idx.get("bm25_analyzer"),
        "candidate_k": ret.get("candidate_k"),
        "fusion": ret.get("fusion"),
        "dense_weight": ret.get("dense_weight"),
        "bm25_weight": ret.get("bm25_weight"),
        "query_rewrite_mode": q.get("rewrite_mode"),
        "max_chunks_per_doc": post.get("max_chunks_per_doc"),
        "rerank_enabled": bool(rr.get("enabled")),
        "rerank_top_n": rr.get("top_n") if rr.get("enabled") else None,
        "rerank_timeout_ms": rr.get("timeout_ms") if rr.get("enabled") else None,
        "rerank_fail_open": rr.get("fail_open") if rr.get("enabled") else None,
        "rerank_concurrency": rr.get("concurrency") if rr.get("enabled") else None,
        "rerank_doc_max_chars": rr.get("doc_max_chars") if rr.get("enabled") else None,
    }


def compact_case(row: dict[str, Any], label: str, run_id: int, model: str) -> dict[str, Any]:
    metrics = row.get("metrics") or {}
    rm = metrics.get("retrieval_metrics") or {}
    attr = row.get("attribution") or metrics.get("attribution") or {}
    gd = attr.get("gold_diagnostics") or {}
    trace = row.get("trace") or {}
    ret = trace.get("retrieval") or {}
    prod = ret.get("productions") or {}
    rerank = ret.get("rerank") or trace.get("rerank") or prod.get("rerank") or {}
    qp = ret.get("query_processing") or trace.get("query_processing") or prod.get("query_processing") or {}
    packing = ret.get("packing") or trace.get("packing") or prod.get("packing") or {}
    contexts = row.get("retrievedContexts") or []
    return {
        "runLabel": label,
        "runId": run_id,
        "embeddingModel": model,
        "caseKey": row.get("caseKey"),
        "question": row.get("question"),
        "slices": row.get("slices") or [],
        "goldDocs": gd.get("gold_docs") or [],
        "goldEvidenceCount": gd.get("gold_evidence_count"),
        "retrievalQuery": qp.get("retrieval_query"),
        "queryType": qp.get("query_type"),
        "guardOk": (qp.get("guard_result") or {}).get("ok"),
        "retrieval": {
            "mode": ret.get("mode") or prod.get("mode"),
            "candidateDocIds": ret.get("candidate_doc_ids") or prod.get("candidate_doc_ids"),
            "routeCounts": ret.get("route_counts"),
            "hybridFallback": ret.get("hybrid_fallback"),
        },
        "rerank": {
            "used": rerank.get("used"),
            "fallback": rerank.get("fallback"),
            "model": rerank.get("model"),
            "provider": rerank.get("provider"),
            "calls": rerank.get("calls"),
            "tokens": rerank.get("tokens"),
            "latencyMs": rerank.get("latency_ms"),
            "error": rerank.get("error"),
        },
        "packing": {
            "keptCount": packing.get("kept_count"),
            "docsCovered": packing.get("docs_covered"),
            "dedupDropped": packing.get("dedup_dropped"),
            "docCapDropped": packing.get("doc_cap_dropped"),
            "budgetDropped": packing.get("budget_dropped"),
            "citationBoundsOk": packing.get("citation_bounds_ok"),
        },
        "top10": [
            {
                "rank": idx + 1,
                "doc_id": c.get("doc_id"),
                "chunk_index": c.get("chunk_index"),
                "chunk_id": c.get("chunk_id"),
                "score": c.get("score"),
                "title": c.get("title"),
                "content_chars": len(str(c.get("content") or "")),
                "content_preview": str(c.get("content") or "")[:240],
            }
            for idx, c in enumerate(contexts[:10])
        ],
        "metrics": {
            "ndcg10": (rm.get("ndcg") or {}).get("10"),
            "hit1": (rm.get("hit") or {}).get("1"),
            "hit3": (rm.get("hit") or {}).get("3"),
            "hit5": (rm.get("hit") or {}).get("5"),
            "hit10": (rm.get("hit") or {}).get("10"),
            "recall10": (rm.get("recall") or {}).get("10"),
            "mrr": rm.get("mrr"),
            "map": rm.get("map"),
            "evidenceRecall10": (rm.get("evidence_recall") or {}).get("10"),
            "fullRecall10": (rm.get("full_recall") or {}).get("10"),
        },
        "attribution": {
            "category": attr.get("category"),
            "stage": attr.get("stage"),
            "detail": attr.get("detail"),
            "goldDiagnostics": gd,
        },
        "errorMsg": row.get("errorMsg"),
    }


def main() -> int:
    selected = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    local_entries: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("runs") or []:
        if entry.get("label") and entry.get("finalRunId"):
            local_entries[str(entry["label"])] = entry
    local_cfg = {str(x["label"]): x for x in selected["local_runs"]}

    local_data: dict[str, tuple[int, dict[str, Any], list[dict[str, Any]]]] = {}
    for label, cfg in local_cfg.items():
        ent = local_entries.get(label)
        if not ent:
            raise SystemExit(f"manifest 缺少本地 run: {label}")
        rid = int(ent["finalRunId"])
        rep, rows = load_dir_rows(ARCHIVE, rid)
        local_data[label] = (rid, rep, rows)

    api_ids = sorted({int(p["api_run"]) for p in selected["comparisons"]})
    api_data: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {
        rid: load_dir_rows(API_ARCHIVE, rid) for rid in api_ids
    }

    # 1) strict audit
    audit_runs = []
    all_completed = all_model_match = all_dim_match = all_chunker_match = all_api_provider = all_no_fallback = True
    for label, (rid, rep, rows) in local_data.items():
        es = rep.get("evalSpec") or {}
        idx = es.get("index") or {}
        rr = es.get("rerank") or {}
        m = rep.get("metrics") or {}
        opt = m.get("optimization") or {}
        tok = m.get("tokens") or {}
        emb_model = str(idx.get("embedding_model"))
        emb_dim = int(idx.get("embedding_dim") or 0)
        status = str(rep.get("status"))
        all_completed = all_completed and status == "completed"
        all_model_match = all_model_match and emb_model == LOCAL_MODEL
        all_dim_match = all_dim_match and emb_dim == DIM
        all_chunker_match = all_chunker_match and idx.get("chunker_version") == "splitter-v1" and idx.get("parser_version") == "builtin-v1"
        used = int(opt.get("rerank_used_cases") or 0)
        fb = int(opt.get("rerank_fallback_cases") or 0)
        rr_enabled = bool(rr.get("enabled"))
        if rr_enabled:
            all_api_provider = all_api_provider and rr.get("provider") == "local" and rr.get("model") == LOCAL_RERANK_MODEL
            all_no_fallback = all_no_fallback and fb == 0
        audit_runs.append(
            {
                "label": label,
                "runId": rid,
                "status": status,
                "specHash": es.get("spec_hash"),
                "dataset": (es.get("dataset") or {}).get("slug"),
                "datasetSeedHash": (es.get("dataset") or {}).get("seed_hash"),
                "target": (es.get("target") or {}).get("effective_adapter"),
                "mode": (es.get("retrieval") or {}).get("mode"),
                "chunkerVersion": idx.get("chunker_version"),
                "parserVersion": idx.get("parser_version"),
                "embeddingModel": emb_model,
                "embeddingDim": emb_dim,
                "rerankEnabled": rr_enabled,
                "rerankProvider": rr.get("provider") if rr_enabled else None,
                "rerankModel": rr.get("model") if rr_enabled else None,
                "rerankBaseUrl": rr.get("base_url") if rr_enabled else None,
                "rerankUsedCases": used,
                "rerankFallbackCases": fb,
                "embeddingCalls": int(tok.get("embedding_calls") or 0),
                "embeddingCacheHits": int(tok.get("embedding_cache_hits") or 0),
                "embeddingCacheMisses": int(tok.get("embedding_cache_misses") or 0),
                "embeddingTokens": int(tok.get("embedding_tokens") or 0),
                "rerankCalls": int(tok.get("rerank_calls") or 0),
                "rerankTokens": int(tok.get("rerank_tokens") or 0),
                "code": es.get("code"),
                "cases": len(rows),
                "allCasesCompleted": len(rows) == 300 and all(not r.get("errorMsg") for r in rows),
            }
        )
    strict_audit = {
        "generatedAt": now(),
        "policy": "prompt.md §3.1.1 同批次模型严格统一；本批全部 run 仅使用本地模型：Embedding=qwen3-embedding:0.6b/1024d、Rerank（启用时）=local/Qwen3-Reranker-0.6B；不调用外部模型 API；仅更换模型服务，其他配置与 261219 BEIR 同配置一致",
        "expectedEmbeddingModel": LOCAL_MODEL,
        "expectedEmbeddingDim": DIM,
        "expectedRerankProvider": "local",
        "expectedRerankModel": LOCAL_RERANK_MODEL,
        "expectedChunkerVersion": "splitter-v1",
        "expectedParserVersion": "builtin-v1",
        "localRunCount": len(local_data),
        "allCompleted": all_completed,
        "allEmbeddingModelMatch": all_model_match,
        "allEmbeddingDimMatch": all_dim_match,
        "allChunkerParserMatch": all_chunker_match,
        "allRerankProviderLocalModelMatch": all_api_provider,
        "allRerankNoFallback": all_no_fallback,
        "runs": audit_runs,
        "notes": [
            "非 rerank run 的 evalSpec.rerank 仍为默认未启用字段（enabled=false），不表示调用 DashScope；实际 rerank 调用仅发生在 rerankEnabled=true 的 run。",
            "本地 rerank/token 计数来自 llama-server usage.total_tokens（计算 token 数，不是计费）；本地 embedding token 来自 Ollama usage 字段；无外部计费。",
            "API 对照 run 为 261219 归档数据，未在本批重新调用；其模型/配置见 analysis_summary.api_reference_runs。",
        ],
    }
    (ARCHIVE / "strict_audit.json").write_text(json.dumps(strict_audit, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2) paired comparisons local vs API
    metric_names = [
        "ndcg@10", "ndcg@5", "hit@10", "hit@5", "hit@3", "hit@1",
        "recall@10", "recall@1", "precision@10", "mrr", "map",
        "evidence_recall@10", "full_recall@10",
    ]
    comparisons = []
    pair_groups = {"embedding_only_non_rerank": [], "rerank_vs_qwen3": [], "rerank_vs_gte": [], "bm25_control": []}
    for pair in selected["comparisons"]:
        ll = str(pair["local"])
        api_id = int(pair["api_run"])
        lrid, lrep, lrows = local_data[ll]
        arep, arows = api_data[api_id]
        les = lrep.get("evalSpec") or {}
        aes = arep.get("evalSpec") or {}
        lcfg = config_fields(les)
        acfg = config_fields(aes)
        diffs = {k: {"local": lcfg.get(k), "api": acfg.get(k)} for k in sorted(set(lcfg) | set(acfg)) if lcfg.get(k) != acfg.get(k)}
        metrics_out: dict[str, Any] = {}
        for mn in metric_names:
            cv = case_metric(lrows, mn)
            av = case_metric(arows, mn)
            keys = sorted(set(cv) & set(av))
            if not keys:
                continue
            stats = paired_bootstrap_delta([cv[k] for k in keys], [av[k] for k in keys])
            metrics_out[mn] = {
                "local_mean": round(sum(cv[k] for k in keys) / len(keys), 4),
                "api_mean": round(sum(av[k] for k in keys) / len(keys), 4),
                "paired": stats,
            }
        lh = case_metric(lrows, "hit@10")
        ah = case_metric(arows, "hit@10")
        gains = [k for k in sorted(set(lh) & set(ah)) if lh[k] > ah[k]]
        losses = [k for k in sorted(set(lh) & set(ah)) if lh[k] < ah[k]]
        # ndcg per-case delta top regressions/improvements
        ln = case_metric(lrows, "ndcg@10")
        an = case_metric(arows, "ndcg@10")
        deltas = sorted(((k, round(ln[k] - an[k], 4)) for k in set(ln) & set(an)), key=lambda x: x[1])
        lsum = run_summary(ll, lrid, lrep, "local", lrows)
        asum = run_summary(str(pair["api_label"]), api_id, arep, "261219_api_reference", arows)
        comp = {
            "pairId": pair["pair_id"],
            "localLabel": ll,
            "localRunId": lrid,
            "apiLabel": pair["api_label"],
            "apiRunId": api_id,
            "note": pair.get("note"),
            "datasetSeedMatch": ((les.get("dataset") or {}).get("seed_hash") == (aes.get("dataset") or {}).get("seed_hash") == SEED),
            "configDiffsExpectedOnlyModel": diffs,
            "modelDiffs": {
                "embedding": {
                    "local": (les.get("index") or {}).get("embedding_model"),
                    "api": (aes.get("index") or {}).get("embedding_model"),
                },
                "rerank": {
                    "local": (les.get("rerank") or {}).get("model") if (les.get("rerank") or {}).get("enabled") else None,
                    "api": (aes.get("rerank") or {}).get("model") if (aes.get("rerank") or {}).get("enabled") else None,
                },
            },
            "localConfig": lcfg,
            "apiConfig": acfg,
            "metrics": metrics_out,
            "hit10Transitions": {"gains": len(gains), "losses": len(losses), "gainKeys": gains, "lossKeys": losses},
            "ndcg10CaseDeltas": {"worst5": deltas[:5], "best5": list(reversed(deltas[-5:]))},
            "latencyAndTokens": {
                "local": {k: lsum.get(k) for k in ("latency", "tokens", "indexBuild")},
                "api": {k: asum.get(k) for k in ("latency", "tokens", "indexBuild")},
            },
        }
        comparisons.append(comp)
        # group classification
        if ll == "local_bm25":
            grp = "bm25_control"
        elif not (les.get("rerank") or {}).get("enabled"):
            grp = "embedding_only_non_rerank"
        elif str(pair.get("api_label", "")).startswith("rerank_gte"):
            grp = "rerank_vs_gte"
        else:
            grp = "rerank_vs_qwen3"
        pair_groups[grp].append(comp)

    (ARCHIVE / "comparisons.json").write_text(
        json.dumps({"generatedAt": now(), "comparisons": comparisons}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 3) analysis summary local + api
    summary = {
        "generatedAt": now(),
        "models": {
            "local_embedding": {"model": LOCAL_MODEL, "dim": DIM, "runtime": "Ollama qwen3-embedding:0.6b Q8_0"},
            "local_rerank": {"model": LOCAL_RERANK_MODEL, "runtime": "llama.cpp llama-server /v1/rerank Q8_0"},
            "api_embedding_reference": "text-embedding-v4",
            "api_rerank_reference": ["qwen3-rerank", "gte-rerank-v2"],
        },
        "local_runs": {label: run_summary(label, rid, rep, "local", rows) for label, (rid, rep, rows) in local_data.items()},
        "api_reference_runs": {str(k): run_summary(str(k), k, v[0], "261219_api_reference", v[1]) for k, v in api_data.items()},
    }
    (ARCHIVE / "analysis_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4) gap overview
    def group_avg(comps: list[dict[str, Any]], metric: str) -> dict[str, Any]:
        vals = []
        for c in comps:
            mm = (c["metrics"].get(metric) or {})
            if mm.get("paired"):
                vals.append((c, mm))
        out: dict[str, Any] = {"n_pairs": len(vals)}
        if vals:
            loc = sum(x[1]["local_mean"] for x in vals) / len(vals)
            api = sum(x[1]["api_mean"] for x in vals) / len(vals)
            out.update({
                "avg_local": round(loc, 4),
                "avg_api": round(api, 4),
                "avg_delta": round(loc - api, 4),
                "pairs": [
                    {
                        "pairId": x[0]["pairId"],
                        "local": x[1]["local_mean"],
                        "api": x[1]["api_mean"],
                        "delta": round(x[1]["local_mean"] - x[1]["api_mean"], 4),
                        "p_value": (x[1].get("paired") or {}).get("p_value"),
                    }
                    for x in vals
                ],
            })
        return out

    gap = {
        "generatedAt": now(),
        "qualityGapByGroup": {
            grp: {m: group_avg(comps, m) for m in ("ndcg@10", "hit@10", "hit@1", "recall@10", "mrr", "evidence_recall@10")}
            for grp, comps in pair_groups.items() if comps
        },
        "pairCounts": {k: len(v) for k, v in pair_groups.items()},
        "configComparable": all(c["datasetSeedMatch"] for c in comparisons),
        "pairsWithUnexpectedConfigDiff": [c["pairId"] for c in comparisons if c["configDiffsExpectedOnlyModel"]],
        "bm25ControlDelta": next((c["metrics"]["ndcg@10"]["paired"] for c in comparisons if c["pairId"] == "local_local_bm25_vs_api_72"), None),
    }
    (ARCHIVE / "gap_overview.json").write_text(json.dumps(gap, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5) dataset snapshot
    files = {}
    for name in ("dataset.yaml", "cases.jsonl", "corpus.jsonl", "qrels.tsv", "LICENSE-NOTICE.md"):
        p = DATASETS / name
        if p.exists():
            files[name] = {"bytes": p.stat().st_size, "sha256": sha256(p)}
    ds_snapshot = {
        "generatedAt": now(),
        "dataset": selected.get("dataset"),
        "sourceDir": str(DATASETS),
        "files": files,
        "counts": {"queries": 300, "docs": 5183, "chunks_v1": 12281},
    }
    (ARCHIVE / "dataset_snapshot.json").write_text(json.dumps(ds_snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    # 6) evidence chain audit (local + mapped API)
    groups: dict[str, dict[str, Any]] = {"local": {}, "api_reference": {}}
    for label, (rid, rep, rows) in local_data.items():
        es = rep.get("evalSpec") or {}
        groups["local"][label] = {
            "runId": rid,
            "specHash": es.get("spec_hash"),
            "embeddingModel": (es.get("index") or {}).get("embedding_model"),
            "rerankModel": (es.get("rerank") or {}).get("model") if (es.get("rerank") or {}).get("enabled") else None,
            "cases": [compact_case(r, label, rid, LOCAL_MODEL) for r in rows],
        }
    api_label_by_id = {int(p["api_run"]): str(p["api_label"]) for p in selected["comparisons"]}
    for api_id, (rep, rows) in api_data.items():
        es = rep.get("evalSpec") or {}
        label = api_label_by_id.get(api_id, f"api_{api_id}")
        groups["api_reference"][f"{label}_{api_id}"] = {
            "runId": api_id,
            "specHash": es.get("spec_hash"),
            "embeddingModel": (es.get("index") or {}).get("embedding_model"),
            "rerankModel": (es.get("rerank") or {}).get("model") if (es.get("rerank") or {}).get("enabled") else None,
            "cases": [compact_case(r, f"{label}_{api_id}", api_id, str((es.get("index") or {}).get("embedding_model"))) for r in rows],
        }
    ev_payload = {
        "generatedAt": now(),
        "policy": "逐题证据链:输入/切片/gold → 检索/融合/精排/packing trace → top10 上下文（doc/chunk/score/preview）→ 文档/证据指标 → 确定性归因; 数据全部来自真实归档 results.jsonl",
        "groups": groups,
    }
    (ARCHIVE / "evidence_chain_audit.json").write_text(json.dumps(ev_payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("postprocess ok: local_runs=", len(local_data), "comparisons=", len(comparisons), "gap_groups=", gap["pairCounts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
