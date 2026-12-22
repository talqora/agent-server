#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 本轮 vs 261219 历史评测（生产链路但未启用部分功能）对比数据生成。

只读双方 archive 的 run report / results.jsonl 与 261220 analysis_summary，
输出 00-测试方案与场景确认/comparison_with_261219.json，不手填任何指标。

口径：
- doc 级指标（nDCG@10/Hit@10/Recall@10/MRR）在相同 BEIR SciFact 300 题/同 qrels 上做
  同题配对 Bootstrap（stats.paired_bootstrap_delta，1000 次固定 seed）。
- 跨批证据指标不做对比：261219 gold_evidence 为 splitter-v1 派生（862/863），
  261220 为 splitter-v2 quote-only 重派生（863/863），口径不同。
- 跨批差异包含 embedding 模型、rerank 模型、切分、query mode 等混合差异，
  不能单因归因；本脚本只输出匹配观测与统计，不输出因果结论。
"""
from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
SOLVE = Path(__file__).resolve().parent
OUT = SOLVE / "comparison_with_261219.json"
OLD_RECORD = RECORD.parent / "261219BEIR检索与召回优化测试"
OLD_ARCHIVE = OLD_RECORD / "archive"
NEW_ARCHIVE = RECORD / "archive"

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


def load_rows(archive: Path, run_id: int) -> list[dict[str, Any]]:
    p = archive / f"run_{run_id}_results.jsonl"
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def case_metrics(rows: list[dict[str, Any]], *, with_evidence: bool) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for r in rows:
        rm = ((r.get("metrics") or {}).get("retrieval_metrics") or {})
        item = {
            "ndcg10": float((rm.get("ndcg") or {}).get("10") or 0.0),
            "hit10": 1.0 if (rm.get("hit") or {}).get("10") else 0.0,
            "recall10": float((rm.get("recall") or {}).get("10") or 0.0),
            "mrr": float(rm.get("mrr") or 0.0),
        }
        if with_evidence:
            item["evidenceRecall10"] = float((rm.get("evidence_recall") or {}).get("10") or 0.0)
        out[str(r.get("caseKey"))] = item
    return out


def distinct_docs_mean(rows: list[dict[str, Any]]) -> float:
    vals: list[int] = []
    for r in rows:
        ctxs = r.get("retrievedContexts") or r.get("retrieved_contexts") or []
        docs = {str(c.get("doc_id")) for c in ctxs[:10] if c.get("doc_id")}
        vals.append(len(docs))
    return round(sum(vals) / len(vals), 3) if vals else 0.0


def get_path(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    cur: Any = d
    for key in keys:
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return default
    return cur


def run_snapshot(archive: Path, run_id: int, *, old: bool) -> dict[str, Any]:
    rep = json.loads((archive / f"run_{run_id}_report.json").read_text(encoding="utf-8"))
    m = rep.get("metrics") or {}
    es = rep.get("evalSpec") or rep.get("eval_spec") or {}
    rows = load_rows(archive, run_id)
    rv = m.get("retrieval") or {}
    lat = m.get("latency") or {}
    tok = m.get("tokens") or {}
    idx = es.get("index") or {}
    ret = es.get("retrieval") or {}
    rr = es.get("rerank") or {}
    post = es.get("postprocess") or {}
    q = es.get("query") or {}
    ib = m.get("index_build") or {}
    return {
        "runId": run_id,
        "specHash": es.get("spec_hash"),
        "adapter": es.get("adapter") or es.get("effective_adapter"),
        "status": rep.get("status"),
        "datasetSlug": get_path(es, "dataset", "slug"),
        "config": {
            "embeddingModel": idx.get("embedding_model"),
            "embeddingDim": idx.get("embedding_dim"),
            "chunkerVersion": idx.get("chunker_version"),
            "parserVersion": idx.get("parser_version"),
            "chunkSize": idx.get("chunk_size"),
            "chunkOverlap": idx.get("chunk_overlap"),
            "chunkTargetTokens": idx.get("chunk_target_tokens"),
            "chunkMaxTokens": idx.get("chunk_max_tokens"),
            "chunkOverlapTokens": idx.get("chunk_overlap_tokens"),
            "includeTitle": idx.get("include_title"),
            "includeSectionPath": idx.get("include_section_path"),
            "indexVersion": idx.get("index_version"),
            "collection": idx.get("collection"),
            "retrievalMode": ret.get("mode"),
            "denseWeight": ret.get("dense_weight"),
            "bm25Weight": ret.get("bm25_weight"),
            "fusion": ret.get("fusion"),
            "rrfK": ret.get("rrf_k"),
            "candidateK": ret.get("candidate_k"),
            "topK": ret.get("top_k"),
            "maxChunksPerDoc": ret.get("max_chunks_per_doc"),
            "adjacentExpand": ret.get("adjacent_expand"),
            "rerankEnabled": rr.get("enabled"),
            "rerankProvider": rr.get("provider"),
            "rerankModel": rr.get("model"),
            "rerankTopN": rr.get("top_n"),
            "rerankTimeoutMs": rr.get("timeout_ms"),
            "queryRewriteMode": q.get("rewrite_mode"),
            "queryTypeRouting": q.get("query_type_routing"),
            "packingEnabled": post.get("packing_enabled"),
            "packingMaxChars": post.get("packing_max_chars"),
            "mmrEnabled": post.get("mmr_enabled"),
            "perDocMaxChars": post.get("per_doc_max_chars"),
        },
        "metrics": {
            "n": len(rows),
            "ndcg10": rv.get("ndcg", {}).get("10"),
            "ndcg5": rv.get("ndcg", {}).get("5"),
            "hit1": rv.get("hit", {}).get("1"),
            "hit10": rv.get("hit", {}).get("10"),
            "recall10": rv.get("recall", {}).get("10"),
            "mrr": rv.get("mrr"),
            "map10": rv.get("map", {}).get("10") if isinstance(rv.get("map"), dict) else None,
            "precision10": rv.get("precision", {}).get("10") if isinstance(rv.get("precision"), dict) else None,
            "fullRecall10": rv.get("full_recall", {}).get("10") if isinstance(rv.get("full_recall"), dict) else None,
            "evidenceRecall10": rv.get("evidence_recall", {}).get("10"),
            "zeroHitCases": (len(rows) - sum(1 for r in rows if ((r.get("metrics") or {}).get("retrieval_metrics") or {}).get("hit", {}).get("10"))) if rows else None,
            "distinctDocsTop10Mean": distinct_docs_mean(rows),
            "candidateGoldHitRate": (m.get("optimization") or {}).get("candidate_gold_hit_rate"),
        },
        "latency": {
            "p50RetrievalMs": lat.get("p50_retrieval_latency_ms"),
            "p95RetrievalMs": lat.get("p95_retrieval_latency_ms"),
            "p50RerankMs": lat.get("p50_rerank_latency_ms"),
            "p95RerankMs": lat.get("p95_rerank_latency_ms"),
        },
        "tokens": {
            "embeddingCalls": tok.get("embedding_calls"),
            "embeddingTokens": tok.get("embedding_tokens"),
            "embeddingCacheHits": tok.get("embedding_cache_hits"),
            "embeddingCacheMisses": tok.get("embedding_cache_misses"),
            "rerankCalls": tok.get("rerank_calls"),
            "rerankTokens": tok.get("rerank_tokens"),
            "rewriteCalls": tok.get("rewrite_calls"),
            "rewriteTokens": tok.get("rewrite_tokens"),
        },
        "indexBuild": {
            "chunks": ib.get("chunks"),
            "buildMs": ib.get("build_ms"),
            "reused": ib.get("reused"),
            "kbId": ib.get("kb_id"),
            "indexFingerprint": ib.get("index_fingerprint"),
        },
        "evidenceGoldNote": "v1 派生 (261219)" if old else "v2 quote-only 重派生 (261220)",
    }


def paired(
    new_m: dict[str, dict[str, float]],
    old_m: dict[str, dict[str, float]],
    metric: str,
) -> dict[str, Any]:
    keys = sorted(set(new_m) & set(old_m))
    a = [new_m[k][metric] for k in keys]
    b = [old_m[k][metric] for k in keys]
    st = paired_bootstrap_delta(a, b)
    return {
        "n": len(keys),
        "candidateMean": round(sum(a) / len(a), 6),
        "baselineMean": round(sum(b) / len(b), 6),
        "deltaMean": round(st["delta_mean"], 6),
        "ci95": st["ci95"],
        "pValue": st["p_value"],
        "significant": st["significant"],
    }


def main() -> int:
    old_runs = {
        "old72_bm25": 72,
        "old73_dense": 73,
        "old74_hybrid_title": 74,
        "old75_hybrid_title_doc1": 75,
        "old77_prod_dense": 77,
        "old78_prod_hybrid_title_doc1": 78,
        "old89_sandbox_hybrid_title_rerank": 89,
        "old94_sandbox_rerank_doc0": 94,
        "old95_sandbox_rerank_doc2": 95,
        "old97_prod_hybrid_title_rerank": 97,
    }
    new_runs = {
        "B0": 127,
        "Q1": 128,
        "Q2": 141,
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
    }
    old_meta = {k: run_snapshot(OLD_ARCHIVE, rid, old=True) for k, rid in old_runs.items()}
    new_meta = {k: run_snapshot(NEW_ARCHIVE, rid, old=False) for k, rid in new_runs.items()}
    old_cm = {k: case_metrics(load_rows(OLD_ARCHIVE, rid), with_evidence=True) for k, rid in old_runs.items()}
    new_cm = {k: case_metrics(load_rows(NEW_ARCHIVE, rid), with_evidence=True) for k, rid in new_runs.items()}

    cross_pairs = [
        ("B0", "old97_prod_hybrid_title_rerank", "本轮 B0(全本地+splitter-v2) vs 261219 生产完整链路+API rerank #97"),
        ("B0", "old78_prod_hybrid_title_doc1", "本轮 B0 vs 261219 生产链路(未启用 rerank) #78"),
        ("B0", "old77_prod_dense", "本轮 B0 vs 261219 生产 dense(v1 无标题无rerank) #77"),
        ("B0", "old89_sandbox_hybrid_title_rerank", "本轮 B0 vs 261219 沙盒最高 #89"),
        ("Q1", "old97_prod_hybrid_title_rerank", "本轮 Q1(off) vs 261219 生产完整 #97(query off)"),
        ("Q2", "old97_prod_hybrid_title_rerank", "本轮 Q2(llm) vs 261219 生产完整 #97"),
        ("Q2", "old89_sandbox_hybrid_title_rerank", "本轮 Q2(llm) vs 261219 沙盒最高 #89"),
        ("R4", "old94_sandbox_rerank_doc0", "本轮 R4(doc0) vs 261219 doc0 #94"),
        ("R5", "old95_sandbox_rerank_doc2", "本轮 R5(doc2) vs 261219 doc2 #95"),
        ("S1", "old97_prod_hybrid_title_rerank", "本轮 S1 小块 vs 261219 生产完整 #97"),
        ("S2", "old97_prod_hybrid_title_rerank", "本轮 S2 大块 vs 261219 生产完整 #97"),
        ("C1", "old97_prod_hybrid_title_rerank", "本轮 C1 packing3000 vs 261219 生产完整 #97"),
        ("C2", "old97_prod_hybrid_title_rerank", "本轮 C2 packing2000 vs 261219 生产完整 #97"),
    ]
    cross_rows: list[dict[str, Any]] = []
    for n_label, o_label, desc in cross_pairs:
        nm, om = new_cm[n_label], old_cm[o_label]
        keys = sorted(set(nm) & set(om))
        hit_gains = sum(1 for k in keys if nm[k]["hit10"] > om[k]["hit10"])
        hit_losses = sum(1 for k in keys if nm[k]["hit10"] < om[k]["hit10"])
        row = {
            "pairId": f"new_{n_label}_vs_{o_label}",
            "description": desc,
            "candidateLabel": n_label,
            "baselineLabel": o_label,
            "n": len(keys),
            "hit10Transitions": {"gains": hit_gains, "losses": hit_losses},
            "metrics": {
                m: paired(nm, om, m) for m in ("ndcg10", "hit10", "recall10", "mrr")
            },
            "evidenceCompared": False,
            "evidenceNote": "跨批 gold_evidence 口径不同(v1 派生 vs v2 quote-only)，不做跨批 EvidenceRecall 配对比较",
        }
        cross_rows.append(row)

    within_pairs = [
        ("old", "old89_sandbox_hybrid_title_rerank", "old94_sandbox_rerank_doc0", "261219 #94 doc0 vs #89 doc1（同批 v1）"),
        ("old", "old89_sandbox_hybrid_title_rerank", "old95_sandbox_rerank_doc2", "261219 #95 doc2 vs #89 doc1（同批 v1）"),
        ("old", "old94_sandbox_rerank_doc0", "old95_sandbox_rerank_doc2", "261219 #95 doc2 vs #94 doc0（同批 v1）"),
        ("old", "old74_hybrid_title", "old75_hybrid_title_doc1", "261219 #75 doc1 vs #74 doc0（无 rerank）"),
        ("old", "old78_prod_hybrid_title_doc1", "old97_prod_hybrid_title_rerank", "261219 #97 生产+rerank vs #78 生产无rerank"),
        ("old", "old74_hybrid_title", "old89_sandbox_hybrid_title_rerank", "261219 #89 rerank vs #74 hybrid+title 无rerank"),
        ("new", "B0", "R4", "261220 R4 doc0 vs B0 doc1"),
        ("new", "B0", "R5", "261220 R5 doc2 vs B0 doc1"),
        ("new", "R4", "R5", "261220 R5 doc2 vs R4 doc0"),
        ("new", "B0", "Q1", "261220 Q1 off vs B0 rule"),
        ("new", "B0", "Q2", "261220 Q2 llm vs B0 rule"),
    ]
    within_rows: list[dict[str, Any]] = []
    for batch, a_label, b_label, desc in within_pairs:
        cm = old_cm if batch == "old" else new_cm
        a_m, b_m = cm[a_label], cm[b_label]
        keys = sorted(set(a_m) & set(b_m))
        hit_gains = sum(1 for k in keys if a_m[k]["hit10"] > b_m[k]["hit10"])
        hit_losses = sum(1 for k in keys if a_m[k]["hit10"] < b_m[k]["hit10"])
        within_rows.append(
            {
                "batch": batch,
                "pairId": f"{a_label}_vs_{b_label}",
                "description": desc,
                "candidateLabel": a_label,
                "baselineLabel": b_label,
                "n": len(keys),
                "hit10Transitions": {"gains": hit_gains, "losses": hit_losses},
                "metrics": {
                    m: paired(a_m, b_m, m)
                    for m in ("ndcg10", "hit10", "recall10", "mrr", "evidenceRecall10")
                },
                "evidenceGoldNote": "v1 派生" if batch == "old" else "v2 quote-only",
            }
        )

    payload = {
        "generatedAt": now(),
        "purpose": "261220 本轮（全本地模型+splitter-v2+功能开关逐项验证）对比 261219 历史评测（生产链路已打通但 BEIR 未启用 splitter-v2/section/LLM改写/packing/MMR/真实摄取等）",
        "methodology": {
            "dataset": "BEIR SciFact v1.1 schema 3.0 dataset_id=3 seed_hash=0af6ee826e00d764 300 queries",
            "crossBatch": "同题配对 Bootstrap 1000 次（stats.paired_bootstrap_delta），仅 doc 级 nDCG@10/Hit@10/Recall@10/MRR；不对比跨批 EvidenceRecall",
            "causalWarning": "跨批同时改变 embedding 模型、rerank 模型、切分粒度、query rewrite 等，差异是系统组合差异，不能单因归因；261220 无同模型 v1 对照臂",
            "evidenceGold": {
                "old261219": "splitter-v1 派生 gold_evidence（261219 README 记录 862/863）",
                "new261220": "splitter-v2 B0 quote-only 重派生（863/863，SHA256 5575dc17eb95bc864b6b438d5ade0d1c3d3b59d449b4b43a2a78351ff4d15380）",
            },
            "withinBatchOnlyEvidence": True,
        },
        "sources": {
            "old261219": {
                "record": str(OLD_RECORD),
                "archiveResultsSha256": {
                    label: sha256(OLD_ARCHIVE / f"run_{rid}_results.jsonl")
                    for label, rid in old_runs.items()
                },
                "archiveReportSha256": {
                    label: sha256(OLD_ARCHIVE / f"run_{rid}_report.json")
                    for label, rid in old_runs.items()
                },
            },
            "new261220": {
                "record": str(RECORD),
                "archiveResultsSha256": {
                    label: sha256(NEW_ARCHIVE / f"run_{rid}_results.jsonl")
                    for label, rid in new_runs.items()
                },
                "archiveReportSha256": {
                    label: sha256(NEW_ARCHIVE / f"run_{rid}_report.json")
                    for label, rid in new_runs.items()
                },
            },
        },
        "oldRuns": old_meta,
        "newRuns": new_meta,
        "crossBatchComparisons": cross_rows,
        "withinBatchComparisons": within_rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(OUT), "sha256": sha256(OUT), "crossPairs": len(cross_rows), "withinPairs": len(within_rows)}, ensure_ascii=False))
    for row in cross_rows:
        m = row["metrics"]["ndcg10"]
        print(row["pairId"], "ndcg", m["candidateMean"], "vs", m["baselineMean"], "d", m["deltaMean"], "p", m["pValue"], "hitT", row["hit10Transitions"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
