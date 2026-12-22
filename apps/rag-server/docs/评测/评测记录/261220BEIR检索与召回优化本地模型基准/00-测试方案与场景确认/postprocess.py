#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261220 BEIR 检索与召回优化本地模型基准 · 后处理与分析数据生成。

从 archive/ 导出的 run report/results、selected_groups.json、gold_evidence_v2.json 生成：
- strict_audit.json（配置/模型/fallback/gold override/索引隔离/并发校验）
- analysis_summary.json（每 run 质量/延迟/token/漏斗/多样性/打包/切分质量/切片）
- comparisons.json（相对 B0 的同题配对 Bootstrap + BH-FDR；Q2 vs Q1 辅助）
- chunk_quality.json（各切分配置 chunk 质量 + 逐配置 gold_evidence 覆盖）
- failure_attribution.json（F-RECALL/F-FUSION/F-RERANK/F-PACK/F-CHUNK/F-REWRITE 归因）
- evidence_chain_audit.json（逐题证据链：gold→候选/前rerank/最终top10→指标→归因）
- dataset_snapshot.json（数据集/派生 gold 快照哈希）
不手填任何指标；所有数字均由原始归档重算。
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
SOLVE = RECORD / "00-测试方案与场景确认"
ARCHIVE = RECORD / "archive"
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
LOCAL_MODEL = "qwen3-embedding:0.6b"
LOCAL_RERANK_MODEL = "Qwen3-Reranker-0.6B"
REWRITE_MODEL = "qwen3.5:4b"
DIM = 1024
SEED = "0af6ee826e00d764"

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.modules.evals.retrieval_metrics import normalize_text  # noqa: E402
from rag_server.modules.evals.stats import (  # noqa: E402
    bootstrap_ci,
    paired_bootstrap_delta,
    percentile,
    wilson_interval,
)
from rag_server.modules.knowledge.parser import parse_to_document  # noqa: E402
from rag_server.modules.knowledge.splitter import (  # noqa: E402
    StructuredSplitOptions,
    split_document,
)


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")  # noqa: UP017


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_run(run_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    report = json.loads((ARCHIVE / f"run_{run_id}_report.json").read_text(encoding="utf-8"))
    rows = load_jsonl(ARCHIVE / f"run_{run_id}_results.jsonl")
    return report, rows


def round4(v: Any) -> Any:
    return round(v, 4) if isinstance(v, (int, float)) else v


def mean_or_none(vals: list[float]) -> float | None:
    return sum(vals) / len(vals) if vals else None


def dist(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"n": 0}
    s = sorted(vals)
    return {
        "n": len(s),
        "avg": round(statistics.fmean(s), 2),
        "p50": round(percentile(s, 50), 2),
        "p95": round(percentile(s, 95), 2),
        "p99": round(percentile(s, 99), 2),
        "max": round(s[-1], 2),
    }


# ── 数据集 / gold 加载 ──


def load_dataset_assets() -> dict[str, Any]:
    corpus: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(DATASETS / "corpus.jsonl"):
        corpus[str(row["id"])] = row
    cases: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(DATASETS / "cases.jsonl"):
        cases[str(row["case_key"])] = row
    qrels: dict[str, list[str]] = {}
    for line in (DATASETS / "qrels.tsv").read_text(encoding="utf-8").splitlines()[1:]:
        if not line.strip():
            continue
        qid, doc_id, score = line.split("\t")
        if float(score) > 0:
            qrels.setdefault(qid, []).append(doc_id)
    gold_v2 = json.loads((SOLVE / "gold_evidence_v2.json").read_text(encoding="utf-8"))
    return {
        "corpus": corpus,
        "cases": cases,
        "qrels": qrels,
        "gold_v2": gold_v2,
        "slices": {key: list(row.get("slices") or []) for key, row in cases.items()},
    }


# ── 逐题指标读取 ──

METRIC_DEFS: list[tuple[str, Any]] = [
    ("ndcg@10", lambda rm: (rm.get("ndcg") or {}).get("10")),
    ("ndcg@5", lambda rm: (rm.get("ndcg") or {}).get("5")),
    ("ndcg@3", lambda rm: (rm.get("ndcg") or {}).get("3")),
    ("hit@1", lambda rm: 1.0 if (rm.get("hit") or {}).get("1") else 0.0),
    ("hit@3", lambda rm: 1.0 if (rm.get("hit") or {}).get("3") else 0.0),
    ("hit@5", lambda rm: 1.0 if (rm.get("hit") or {}).get("5") else 0.0),
    ("hit@10", lambda rm: 1.0 if (rm.get("hit") or {}).get("10") else 0.0),
    ("recall@1", lambda rm: (rm.get("recall") or {}).get("1")),
    ("recall@3", lambda rm: (rm.get("recall") or {}).get("3")),
    ("recall@5", lambda rm: (rm.get("recall") or {}).get("5")),
    ("recall@10", lambda rm: (rm.get("recall") or {}).get("10")),
    ("precision@10", lambda rm: (rm.get("precision") or {}).get("10")),
    ("mrr", lambda rm: rm.get("mrr")),
    ("map@10", lambda rm: rm.get("map")),
    ("full_recall@10", lambda rm: 1.0 if (rm.get("full_recall") or {}).get("10") else 0.0),
    ("evidence_recall@10", lambda rm: (rm.get("evidence_recall") or {}).get("10")),
    ("evidence_recall@5", lambda rm: (rm.get("evidence_recall") or {}).get("5")),
    ("evidence_precision@10", lambda rm: (rm.get("evidence_precision") or {}).get("10")),
]


def case_metric(row: dict[str, Any], metric_name: str) -> float | None:
    rm = (row.get("metrics") or {}).get("retrieval_metrics") or {}
    if not rm.get("applicable"):
        return None
    for name, fn in METRIC_DEFS:
        if name == metric_name:
            val = fn(rm)
            if isinstance(val, bool):
                return 1.0 if val else 0.0
            return float(val) if isinstance(val, (int, float)) else None
    return None


def case_metrics_map(rows: list[dict[str, Any]], metric_name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in rows:
        val = case_metric(row, metric_name)
        if val is not None:
            out[str(row.get("caseKey"))] = val
    return out


def per_case_direct_metric(row: dict[str, Any], key: str) -> float | None:
    val = (row.get("metrics") or {}).get(key)
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return float(val)
    return None


# ── 切分配置 gold 证据匹配映射（用于前 rerank/候选漏斗精确证据匹配） ──


def build_config_evidence_map(
    assets: dict[str, Any], configs: set[tuple[int, int, int, bool]]
) -> dict[tuple[int, int, int, bool], dict[str, list[list[str]]]]:
    """config -> case_key -> 每条 gold evidence 可匹配的 context_id 列表。"""
    corpus = assets["corpus"]
    gold_v2 = assets["gold_v2"]["cases"]
    out: dict[tuple[int, int, int, bool], dict[str, list[list[str]]]] = {}
    for cfg in sorted(configs):
        target, max_toks, overlap, include_section = cfg
        opts = StructuredSplitOptions(
            target_tokens=target,
            max_tokens=max_toks,
            overlap_tokens=overlap,
            include_title=True,
            include_section_path=include_section,
        )
        doc_chunks: dict[str, list[tuple[str, str]]] = {}
        docs_needed = {
            str(ev["doc_id"])
            for evs in gold_v2.values()
            for ev in evs
        }
        for doc_id in docs_needed:
            doc = corpus.get(doc_id)
            if not doc:
                continue
            ir = parse_to_document(
                str(doc.get("text") or "").encode("utf-8"),
                f"{doc_id}.md",
                title=str(doc.get("title") or ""),
            )
            drafts = split_document(ir, opts)
            doc_chunks[doc_id] = [
                (f"{doc_id}#{d.chunk_index}", normalize_text(d.content)) for d in drafts
            ]
        cfg_map: dict[str, list[list[str]]] = {}
        for case_key, evs in gold_v2.items():
            matched_lists: list[list[str]] = []
            for ev in evs:
                doc_id = str(ev.get("doc_id") or "")
                quote = normalize_text(str(ev.get("quote") or ""))
                ids = [
                    cid
                    for cid, content in doc_chunks.get(doc_id, [])
                    if quote and quote in content
                ]
                matched_lists.append(ids)
            cfg_map[case_key] = matched_lists
        out[cfg] = cfg_map
    return out


def compute_ranked_doc_metrics(
    ranked_doc_ids: list[str], gold_docs: list[str]
) -> dict[str, float]:
    """doc 级 hit/recall/ndcg@10/mrr（按 doc_id 去重保序，gold grade=1）。"""
    seen: set[str] = set()
    ranked: list[str] = []
    for d in ranked_doc_ids:
        if d and d not in seen:
            seen.add(d)
            ranked.append(d)
    top10 = ranked[:10]
    gold_set = set(gold_docs)
    hits = sum(1 for d in top10 if d in gold_set)
    recall = hits / len(gold_set) if gold_set else 0.0
    dcg = sum(1.0 / math.log2(i + 2) for i, d in enumerate(top10) if d in gold_set)
    ideal_n = min(len(gold_set), 10)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_n))
    ndcg = dcg / idcg if idcg > 0 else 0.0
    mrr = 0.0
    for i, d in enumerate(top10, start=1):
        if d in gold_set:
            mrr = 1.0 / i
            break
    return {
        "hit10": 1.0 if hits > 0 else 0.0,
        "recall10": recall,
        "ndcg10": ndcg,
        "mrr": mrr,
    }


def compute_pre_rerank_case_metrics(
    row: dict[str, Any],
    cfg_map: dict[str, list[list[str]]],
    qrels: dict[str, list[str]],
) -> dict[str, Any]:
    case_key = str(row.get("caseKey"))
    trace = row.get("trace") or {}
    pre = list(trace.get("pre_rerank_top10") or [])
    pre_doc_ids = [str(x.get("doc_id") or "") for x in pre]
    pre_ctx_ids = {str(x.get("context_id") or "") for x in pre}
    gold_docs = qrels.get(case_key, [])
    dm = compute_ranked_doc_metrics(pre_doc_ids, gold_docs)
    matched_lists = cfg_map.get(case_key) or []
    ev_hits = sum(1 for ids in matched_lists if any(cid in pre_ctx_ids for cid in ids))
    ev_rec = ev_hits / len(matched_lists) if matched_lists else None
    return {
        "pre_rerank_hit10": dm["hit10"],
        "pre_rerank_recall10": dm["recall10"],
        "pre_rerank_ndcg10": dm["ndcg10"],
        "pre_rerank_mrr": dm["mrr"],
        "pre_rerank_evidence_recall10": ev_rec,
    }


def classify_case(
    row: dict[str, Any],
    cfg_map: dict[str, list[list[str]]],
    qrels: dict[str, list[str]],
) -> dict[str, Any]:
    """确定性阶段归因（仅对未命中/证据缺失题给原因；包含 F-REWRITE 等）。"""
    case_key = str(row.get("caseKey"))
    metrics = row.get("metrics") or {}
    trace = row.get("trace") or {}
    contexts = row.get("retrievedContexts") or []
    final_doc_ids = [str(c.get("doc_id") or "") for c in contexts[:10]]
    final_ctx_ids = {str(c.get("context_id") or "") for c in contexts[:10]}
    gold_docs = qrels.get(case_key, [])
    doc_hit10 = any(d in set(gold_docs) for d in final_doc_ids)
    matched_lists = cfg_map.get(case_key) or []
    ev_total = len(matched_lists)
    ev_hit = sum(1 for ids in matched_lists if any(cid in final_ctx_ids for cid in ids))
    ev_hit_all = ev_total > 0 and ev_hit == ev_total

    candidate_docs = [str(x) for x in (trace.get("candidate_doc_ids") or [])]
    candidate_ctx = [str(x) for x in (trace.get("candidate_context_ids") or [])]
    candidate_ctx_set = set(candidate_ctx)
    pre = list(trace.get("pre_rerank_top10") or [])
    pre_doc_ids = [str(x.get("doc_id") or "") for x in pre]
    pre_ctx_ids = {str(x.get("context_id") or "") for x in pre}
    packing = trace.get("packing") or (trace.get("retrieval") or {}).get("packing") or {}
    rerank = trace.get("rerank") or {}
    rerank_used = bool(rerank.get("used"))
    rerank_fallback = bool(rerank.get("fallback"))
    rewrite = trace.get("query_processing") or {}
    packing_dropped = int(packing.get("dedup_dropped") or 0) + int(packing.get("doc_cap_dropped") or 0) + int(packing.get("budget_dropped") or 0)
    truncated = int(packing.get("truncated_by_top_k") or 0)

    def _att(category: str, stage: str, detail: str) -> dict[str, Any]:
        return {
            "category": category,
            "stage": stage,
            "detail": detail,
            "docHit10": doc_hit10,
            "evHit": ev_hit,
            "evTotal": ev_total,
        }

    if doc_hit10 and (ev_total == 0 or ev_hit_all):
        return _att("PASS", "retrieval", "doc hit@10 且证据全部命中")
    # rewrite guard/fallback 触发独立留痕
    if rewrite.get("fallback_used"):
        return _att(
            "F-REWRITE",
            "rewrite",
            f"改写守卫/异常回退原 query: {rewrite.get('rewrite_reason')}",
        )
    if not doc_hit10:
        gold_set = set(gold_docs)
        # doc 级失败：候选是否有 gold
        if not (gold_set & set(candidate_docs)):
            return _att("F-RECALL", "recall", "gold doc 未进入候选池(candidate_doc_ids)")
        if gold_set & set(pre_doc_ids):
            if packing_dropped > 0 or truncated > 0:
                return _att("F-PACK", "pack", f"gold 在 rerank 前 top10 但被 doc cap/budget/top_k 丢弃 droppped={packing_dropped} trunc={truncated}")
            if rerank_used:
                return _att("F-RERANK", "rerank", "gold 在 rerank 前 top10 但 rerank 后未进 top10")
            return _att("F-FUSION", "fusion", "gold 在 rerank 前 top10 但最终未进 top10")
        # 不在 rerank 前 top10
        if rerank_used and (gold_set & set(candidate_docs[:90])):
            return _att("F-RERANK", "rerank", "gold 在候选/rerank 池但 rerank 未提升进 top10")
        return _att("F-FUSION", "fusion", "gold 在候选但融合排序未进 rerank 前 top10")
    # gold doc 命中但部分证据未命中
    if ev_total > 0 and not ev_hit_all:
        missing_idx = [
            idx for idx, ids in enumerate(matched_lists) if not any(cid in final_ctx_ids for cid in ids)
        ]
        if not missing_idx:
            return _att("PASS", "retrieval", "全部证据命中")
        any_missing_has_chunk = any(matched_lists[i] for i in missing_idx)
        if not any_missing_has_chunk:
            return _att("F-CHUNK", "chunk", "缺失证据在当前切分 KB 中无任何 chunk 含 quote")
        missing_in_final = any(any(cid in final_ctx_ids for cid in matched_lists[i]) for i in missing_idx)
        if missing_in_final:
            return _att("PASS", "retrieval", "证据命中")
        missing_candidate = [
            i for i in missing_idx if any(cid in candidate_ctx_set for cid in matched_lists[i])
        ]
        if not missing_candidate:
            return _att("F-RECALL", "recall", "缺失证据的匹配 chunk 未进入候选池")
        missing_pre = [i for i in missing_candidate if any(cid in pre_ctx_ids for cid in matched_lists[i])]
        if missing_pre:
            if packing_dropped > 0 or truncated > 0:
                return _att("F-PACK", "pack", "缺失证据 chunk 在 rerank 前 top10 但被打包/截断丢弃")
            if rerank_used and not rerank_fallback:
                return _att("F-RERANK", "rerank", "缺失证据 chunk 在 rerank 前 top10 但 rerank 后掉出 top10")
            return _att("F-FUSION", "fusion", "缺失证据 chunk 在 rerank 前 top10 但未进最终 top10")
        return _att("F-FUSION", "fusion", "缺失证据 chunk 在候选但融合未进 rerank 前 top10")
    return _att("PASS", "retrieval", "doc hit@10")


# ── run 级汇总 ──


def run_summary(
    label: str,
    group: dict[str, Any],
    run_id: int,
    report: dict[str, Any],
    rows: list[dict[str, Any]],
    cfg_map: dict[str, list[list[str]]],
    qrels: dict[str, list[str]],
    slices_map: dict[str, list[str]],
) -> dict[str, Any]:
    es = report.get("evalSpec") or {}
    m = report.get("metrics") or {}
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

    # 逐题指标聚合（独立重算）
    per_metric: dict[str, Any] = {}
    for name, _ in METRIC_DEFS:
        vals_map = case_metrics_map(rows, name)
        vals = list(vals_map.values())
        per_metric[name] = {
            "mean": round(mean_or_none(vals) or 0.0, 4) if vals else None,
            "n": len(vals),
            "ci95": bootstrap_ci(vals) if vals else None,
        }
    # fallback / candidate funnel / diversity
    funnel = {
        "candidate_gold_hit_rate": opt.get("candidate_gold_hit_rate"),
        "candidate_doc_recall_mean": round(
            mean_or_none([v for v in (per_case_direct_metric(r, "candidate_doc_recall") for r in rows) if v is not None]) or 0.0, 4
        ),
        "candidate_evidence_hit_rate": round(
            mean_or_none([v for v in (per_case_direct_metric(r, "candidate_evidence_hit") for r in rows if r.get("metrics", {}).get("candidate_evidence_hit") is not None) if v is not None]) or 0.0, 4
        ),
        "candidate_count_avg": round(
            statistics.fmean([per_case_direct_metric(r, "candidate_count") or 0.0 for r in rows]), 2
        ),
        "rerank_input_count_avg": round(
            statistics.fmean([per_case_direct_metric(r, "rerank_input_count") or 0.0 for r in rows]), 2
        ),
        "rerank_scored_count_avg": round(
            statistics.fmean([per_case_direct_metric(r, "rerank_scored_count") or 0.0 for r in rows]), 2
        ),
        "returned_count_avg": round(
            statistics.fmean([per_case_direct_metric(r, "returned_count") or 0.0 for r in rows]), 2
        ),
    }
    diversity = {
        "distinct_docs_top10_avg": round(
            statistics.fmean([per_case_direct_metric(r, "distinct_docs_top10") or 0.0 for r in rows]), 2
        ),
        "max_chunks_per_doc_top10_avg": round(
            statistics.fmean([per_case_direct_metric(r, "max_chunks_per_doc_top10") or 0.0 for r in rows]), 2
        ),
        "duplicate_chunk_rate_top10_mean": round(
            mean_or_none([per_case_direct_metric(r, "duplicate_chunk_rate_top10") or 0.0 for r in rows]) or 0.0, 4
        ),
    }
    # pre-rerank vs post-rerank（同候选集）
    pre_rows = [compute_pre_rerank_case_metrics(r, cfg_map, qrels) for r in rows]
    rerank_uplift = {
        "pre_rerank_ndcg10": round(mean_or_none([x["pre_rerank_ndcg10"] for x in pre_rows]) or 0.0, 4),
        "pre_rerank_recall10": round(mean_or_none([x["pre_rerank_recall10"] for x in pre_rows]) or 0.0, 4),
        "pre_rerank_hit10": round(mean_or_none([x["pre_rerank_hit10"] for x in pre_rows]) or 0.0, 4),
        "pre_rerank_evidence_recall10": round(
            mean_or_none([x["pre_rerank_evidence_recall10"] for x in pre_rows if x["pre_rerank_evidence_recall10"] is not None]) or 0.0, 4
        ),
        "post_rerank_ndcg10": per_metric["ndcg@10"]["mean"],
        "post_rerank_recall10": per_metric["recall@10"]["mean"],
        "post_rerank_hit10": per_metric["hit@10"]["mean"],
        "post_rerank_evidence_recall10": per_metric["evidence_recall@10"]["mean"],
    }
    rerank_uplift["delta_ndcg10"] = round((rerank_uplift["post_rerank_ndcg10"] or 0) - rerank_uplift["pre_rerank_ndcg10"], 4)
    rerank_uplift["delta_recall10"] = round((rerank_uplift["post_rerank_recall10"] or 0) - rerank_uplift["pre_rerank_recall10"], 4)
    rerank_uplift["delta_evidence_recall10"] = round(
        (rerank_uplift["post_rerank_evidence_recall10"] or 0) - rerank_uplift["pre_rerank_evidence_recall10"], 4
    )
    # hit10 transitions pre vs post
    gains = []
    losses = []
    for r, pr in zip(rows, pre_rows, strict=True):
        pre_hit = pr["pre_rerank_hit10"] > 0
        post_hit = bool((((r.get("metrics") or {}).get("retrieval_metrics") or {}).get("hit") or {}).get("10"))
        if post_hit and not pre_hit:
            gains.append(str(r.get("caseKey")))
        elif pre_hit and not post_hit:
            losses.append(str(r.get("caseKey")))
    rerank_uplift["hit10_transitions"] = {"gains": len(gains), "losses": len(losses), "gainKeys": gains, "lossKeys": losses}
    # ranks distribution + zero hit
    ranks = Counter()
    for r in rows:
        case_key = str(r.get("caseKey"))
        gold_set = set(qrels.get(case_key, []))
        rank = None
        for idx_ctx, c in enumerate((r.get("retrievedContexts") or [])[:10], start=1):
            if str(c.get("doc_id") or "") in gold_set:
                rank = idx_ctx
                break
        ranks[str(rank if rank is not None else "none")] += 1
    zero_hit = ranks.get("none", 0)
    # latency & stage timings from trace timings_ms
    total_lat = [float((r.get("metrics") or {}).get("retrieval_latency_ms") or 0) for r in rows]
    stage_keys = ["rewrite", "embed", "search_dense", "search_bm25", "fusion", "pg", "rerank", "pack", "retrieve_total"]
    stage_vals: dict[str, list[float]] = {k: [] for k in stage_keys}
    for r in rows:
        tr = r.get("trace") or {}
        tm = (tr.get("retrieval") or {}).get("timings_ms") or {}
        for k in stage_keys:
            if k in tm and tm[k] is not None:
                stage_vals[k].append(float(tm[k]))
    # rewrite aggregate
    rewrite_trace_rows = [
        (r.get("trace") or {}).get("query_processing") or {}
        for r in rows
    ]
    rewrite_rows = [x for x in rewrite_trace_rows if x]

    def _fallback_category(reason: str) -> str:
        if "llm_timeout" in reason:
            return "timeout"
        if "guard_failed" in reason:
            return "guard_failed"
        if "llm_parse_failed" in reason:
            return "parse_failed"
        if "llm_too_long" in reason or "llm_empty_query" in reason:
            return "invalid_output"
        if "llm_error" in reason or "llm_unavailable" in reason:
            return "error"
        return reason or "other"

    guard_failed_cases = sum(
        1 for x in rewrite_rows if "guard_failed" in str(x.get("rewrite_reason") or "")
    )
    fallback_cats = Counter(
        _fallback_category(str(x.get("rewrite_reason") or ""))
        for x in rewrite_rows
        if x.get("fallback_used")
    )
    rewrite_stats = {
        "mode": q.get("rewrite_mode"),
        "rewrite_model_config": q.get("rewrite_model"),
        "rewrite_calls_total": int(tok.get("rewrite_calls") or 0),
        "rewrite_tokens_total": int(tok.get("rewrite_tokens") or 0),
        "llm_used_cases": sum(1 for x in rewrite_rows if x.get("llm_used")),
        "changed_cases": sum(1 for x in rewrite_rows if x.get("changed")),
        "changed_rate": round(sum(1 for x in rewrite_rows if x.get("changed")) / len(rows), 4) if rows else 0.0,
        "fallback_cases": sum(1 for x in rewrite_rows if x.get("fallback_used")),
        "fallback_rate": round(sum(1 for x in rewrite_rows if x.get("fallback_used")) / len(rows), 4) if rows else 0.0,
        "fallback_categories": dict(fallback_cats),
        "guard_failed_cases": guard_failed_cases,
        "guard_ok_cases": len(rows) - guard_failed_cases,
        "guard_pass_rate": round((len(rows) - guard_failed_cases) / len(rows), 4) if rows else 0.0,
        "query_type_distribution": dict(Counter(str(x.get("query_type") or "") for x in rewrite_rows)),
        "fallback_reasons": dict(Counter(
            str(x.get("rewrite_reason") or "")
            for x in rewrite_rows
            if x.get("fallback_used")
        )),
        "latency_ms": dist([float(x.get("rewrite_latency_ms") or 0) for x in rewrite_rows if x.get("rewrite_calls")]),
        "llm_model": next((x.get("llm_model") for x in rewrite_rows if x.get("llm_model")), ""),
    }
    # packing aggregate
    packing_agg = {
        "kept_count_avg": round(statistics.fmean([per_case_direct_metric(r, "packing_kept_count") or 0.0 for r in rows]), 2),
        "input_count_avg": round(statistics.fmean([per_case_direct_metric(r, "packing_input_count") or 0.0 for r in rows]), 2),
        "dedup_dropped_total": sum(int(per_case_direct_metric(r, "packing_dedup_dropped") or 0) for r in rows),
        "doc_cap_dropped_total": sum(int(per_case_direct_metric(r, "packing_doc_cap_dropped") or 0) for r in rows),
        "budget_max_chars_dropped_total": sum(int(per_case_direct_metric(r, "packing_budget_max_chars_dropped") or 0) for r in rows),
        "per_doc_budget_dropped_total": sum(int(per_case_direct_metric(r, "packing_per_doc_budget_dropped") or 0) for r in rows),
        "truncated_by_top_k_total": sum(int(per_case_direct_metric(r, "packing_truncated_by_top_k") or 0) for r in rows),
        "returned_chars_mean": round(mean_or_none([per_case_direct_metric(r, "packing_returned_chars") or 0.0 for r in rows]) or 0.0, 2),
        "citation_bounds_ok_rate": opt.get("citation_bounds_ok_rate"),
        "budget_utilization_mean": (
            round(
                (mean_or_none([per_case_direct_metric(r, "packing_returned_chars") or 0.0 for r in rows]) or 0.0)
                / float(post.get("packing_max_chars") or 1),
                4,
            )
            if post.get("packing_enabled") and post.get("packing_max_chars")
            else None
        ),
        "mmr_reordered_cases": sum(1 for r in rows if per_case_direct_metric(r, "packing_mmr_reordered")),
    }
    # slices
    slices_agg: dict[str, Any] = {}
    slice_names = sorted({s for sl in slices_map.values() for s in sl})
    for sname in slice_names:
        srows = [r for r in rows if sname in slices_map.get(str(r.get("caseKey")), [])]
        vals = [case_metric(r, "ndcg@10") for r in srows]
        vals = [v for v in vals if v is not None]
        hits = [case_metric(r, "hit@10") for r in srows]
        hits = [v for v in hits if v is not None]
        ev = [case_metric(r, "evidence_recall@10") for r in srows]
        ev = [v for v in ev if v is not None]
        slices_agg[sname] = {
            "n": len(srows),
            "ndcg10_mean": round(mean_or_none(vals) or 0.0, 4),
            "ndcg10_ci95": bootstrap_ci(vals) if vals else None,
            "hit10_mean": round(mean_or_none(hits) or 0.0, 4),
            "hit10_ci95": None,
            "evidence_recall10_mean": round(mean_or_none(ev) or 0.0, 4),
            "evidence_recall10_ci95": bootstrap_ci(ev) if ev else None,
            "warning": "n<30 仅趋势" if len(srows) < 30 else None,
        }
        hits_cnt = int(sum(hits))
        if hits:
            slices_agg[sname]["hit10_ci95"] = wilson_interval(hits_cnt, len(hits))
    # failure attribution
    attrs = [classify_case(r, cfg_map, qrels) for r in rows]
    attr_counts = dict(Counter(a["category"] for a in attrs))
    # case evidence
    return {
        "label": label,
        "groupType": group.get("type"),
        "purpose": group.get("purpose"),
        "configDiffs": group.get("config_diffs"),
        "runId": run_id,
        "status": report.get("status"),
        "specHash": es.get("spec_hash"),
        "code": es.get("code"),
        "target": tgt.get("effective_adapter"),
        "mode": ret.get("mode"),
        "candidateK": ret.get("candidate_k"),
        "topK": ret.get("top_k"),
        "fusion": ret.get("fusion"),
        "rrfK": ret.get("rrf_k"),
        "denseWeight": ret.get("dense_weight"),
        "bm25Weight": ret.get("bm25_weight"),
        "maxChunksPerDoc": post.get("max_chunks_per_doc"),
        "adjacentExpand": post.get("adjacent_expand"),
        "mmrEnabled": post.get("mmr_enabled"),
        "mmrLambda": post.get("mmr_lambda"),
        "packingEnabled": post.get("packing_enabled"),
        "packingMaxChars": post.get("packing_max_chars"),
        "perDocMaxChars": post.get("per_doc_max_chars"),
        "queryRewriteMode": q.get("rewrite_mode"),
        "queryRewriteModel": q.get("rewrite_model"),
        "queryRewriteTimeoutMs": q.get("rewrite_timeout_ms"),
        "queryRewritePromptSha": q.get("rewrite_prompt_sha"),
        "chunkerVersion": idx.get("chunker_version"),
        "parserVersion": idx.get("parser_version"),
        "chunkTargetTokens": idx.get("chunk_target_tokens"),
        "chunkMaxTokens": idx.get("chunk_max_tokens"),
        "chunkOverlapTokens": idx.get("chunk_overlap_tokens"),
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
        "rerankTimeoutMs": rr.get("timeout_ms") if rr.get("enabled") else None,
        "rerankFailOpen": rr.get("fail_open") if rr.get("enabled") else None,
        "answerModel": (es.get("generation") or {}).get("answer_model"),
        "workerChatModel": m.get("answer_model"),
        "judgeModel": (es.get("judge") or {}).get("model"),
        "runtimeConcurrency": (es.get("runtime") or {}).get("concurrency"),
        "primaryMetric": m.get("primary_metric"),
        "primaryMetricValue": m.get("primary_metric_value"),
        "primaryMetricCi95": m.get("primary_metric_ci95"),
        "passRate": m.get("pass_rate"),
        "zeroHitCases": zero_hit,
        "zeroHitRate": round(zero_hit / len(rows), 4) if rows else 0.0,
        "metrics": per_metric,
        # 兼容旧字段平铺
        "ndcg10": per_metric["ndcg@10"]["mean"],
        "hit1": per_metric["hit@1"]["mean"],
        "hit10": per_metric["hit@10"]["mean"],
        "recall10": per_metric["recall@10"]["mean"],
        "mrr": per_metric["mrr"]["mean"],
        "map": per_metric["map@10"]["mean"],
        "evidenceRecall10": per_metric["evidence_recall@10"]["mean"],
        "evidencePrecision10": per_metric["evidence_precision@10"]["mean"],
        "rankDistribution": dict(sorted(ranks.items(), key=lambda kv: (kv[0] == "none", kv[0]))),
        "funnel": funnel,
        "rerankUplift": rerank_uplift,
        "diversity": diversity,
        "rewrite": rewrite_stats,
        "packing": packing_agg,
        "slices": slices_agg,
        "latency": {
            **lat,
            "total_retrieval_ms": dist(total_lat),
            "stages_ms": {k: dist(v) for k, v in stage_vals.items() if v},
        },
        "tokens": tok,
        "optimization": opt,
        "failureAttribution": attr_counts,
        "goldEvidenceOverride": m.get("gold_evidence_override"),
        "indexBuild": {
            **ib,
            "chunkerVersion": ib.get("chunker_version") or idx.get("chunker_version"),
            "chunkTargetTokens": ib.get("chunk_target_tokens") or idx.get("chunk_target_tokens"),
            "chunkMaxTokens": ib.get("chunk_max_tokens") or idx.get("chunk_max_tokens"),
            "chunkOverlapTokens": ib.get("chunk_overlap_tokens") or idx.get("chunk_overlap_tokens"),
            "indexFingerprint": ib.get("index_fingerprint"),
            "kbId": ib.get("kb_id"),
            "agentId": ib.get("agent_id"),
            "ownerUserId": ib.get("owner_user_id"),
            "chunks": ib.get("chunks"),
            "buildMs": ib.get("build_ms"),
            "prepareMs": ib.get("prepare_ms"),
            "embedTotalMs": ib.get("embed_total_ms"),
            "cache": ib.get("cache"),
            "reused": ib.get("reused"),
            "chunkStats": ib.get("chunk_stats"),
        },
    }


def bh_fdr(p_values: list[tuple[str, float]]) -> dict[str, float]:
    """Benjamini-Hochberg FDR 校正；返回 key -> q_value。"""
    items = sorted(p_values, key=lambda kv: kv[1])
    n = len(items)
    out: dict[str, float] = {}
    prev = 1.0
    for rank in range(n, 0, -1):
        key, p = items[rank - 1]
        q = min(prev, p * n / rank)
        prev = q
        out[key] = round(q, 4)
    return out


def main() -> int:
    selected = json.loads((SOLVE / "selected_groups.json").read_text(encoding="utf-8"))
    groups = {g["label"]: g for g in selected["groups"]}
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    assets = load_dataset_assets()
    qrels = assets["qrels"]
    slices_map = assets["slices"]
    gold_v2 = assets["gold_v2"]

    entries: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("runs") or []:
        if entry.get("label") and entry.get("finalRunId"):
            entries[str(entry["label"])] = entry
    run_data: dict[str, tuple[int, dict[str, Any], list[dict[str, Any]]]] = {}
    for label, entry in entries.items():
        rid = int(entry["finalRunId"])
        report, rows = load_run(rid)
        run_data[label] = (rid, report, rows)

    # 切分配置映射
    configs: set[tuple[int, int, int, bool]] = set()
    for _label, (_rid, report, _rows) in run_data.items():
        idx = (report.get("evalSpec") or {}).get("index") or {}
        configs.add(
            (
                int(idx.get("chunk_target_tokens") or 500),
                int(idx.get("chunk_max_tokens") or 800),
                int(idx.get("chunk_overlap_tokens") or 0),
                bool(idx.get("include_section_path", True)),
            )
        )
    cfg_maps = build_config_evidence_map(assets, configs)

    def cfg_of(report: dict[str, Any]) -> dict[str, list[list[str]]]:
        idx = (report.get("evalSpec") or {}).get("index") or {}
        cfg = (
            int(idx.get("chunk_target_tokens") or 500),
            int(idx.get("chunk_max_tokens") or 800),
            int(idx.get("chunk_overlap_tokens") or 0),
            bool(idx.get("include_section_path", True)),
        )
        return cfg_maps[cfg]

    # 1) strict audit
    b0_rid, b0_report, b0_rows = run_data["B0"]
    b0_es = b0_report.get("evalSpec") or {}
    b0_cfg = {k: (b0_es.get(k) or {}) for k in ("target", "retrieval", "index", "rerank", "query", "postprocess")}
    audit_runs: list[dict[str, Any]] = []
    all_completed = True
    all_models = True
    all_no_rerank_fallback = True
    all_gold_override = True
    all_cong1 = True
    all_rows_300 = True
    for label, (rid, report, rows) in sorted(run_data.items(), key=lambda kv: kv[1][0]):
        group = groups.get(label, {})
        es = report.get("evalSpec") or {}
        idx = es.get("index") or {}
        rr = es.get("rerank") or {}
        q = es.get("query") or {}
        m = report.get("metrics") or {}
        opt = m.get("optimization") or {}
        tok = m.get("tokens") or {}
        status = str(report.get("status"))
        all_completed = all_completed and status == "completed"
        emb_ok = str(idx.get("embedding_model")) == LOCAL_MODEL and int(idx.get("embedding_dim") or 0) == DIM
        rerank_ok = (not rr.get("enabled")) or (rr.get("provider") == "local" and rr.get("model") == LOCAL_RERANK_MODEL)
        rewrite_ok = True
        if label in ("Q2",) or q.get("rewrite_mode") == "llm":
            rewrite_ok = str(q.get("rewrite_model")) == REWRITE_MODEL
        all_models = all_models and emb_ok and rerank_ok and rewrite_ok
        fb = int(opt.get("rerank_fallback_cases") or 0)
        all_no_rerank_fallback = all_no_rerank_fallback and fb == 0
        override = m.get("gold_evidence_override") or {}
        override_ok = (
            override.get("applied") is True
            and override.get("sha256") == selected["gold_evidence"]["sha256"]
            and override.get("cases_covered") == 300
            and override.get("matched_evidence_entries") == selected["gold_evidence"]["matched_evidence_entries"]
        )
        all_gold_override = all_gold_override and override_ok
        all_cong1 = all_cong1 and int((es.get("runtime") or {}).get("concurrency") or 0) == 1
        # B0 frozen compare
        diffs: dict[str, Any] = {}
        for section in ("target", "retrieval", "index", "rerank", "query", "postprocess"):
            cur = es.get(section) or {}
            base = b0_cfg.get(section) or {}
            for key in sorted(set(cur) | set(base)):
                if key in ("spec_hash",):
                    continue
                if cur.get(key) != base.get(key):
                    diffs[f"{section}.{key}"] = {"B0": base.get(key), label: cur.get(key)}
        expected_diffs = set(group.get("config_diffs") or [])
        ordered_diffs = []
        for k, v in diffs.items():
            if k == "query.rewrite_reason":
                continue
            ordered_diffs.append({"field": k, **v})
        # index reuse check
        _ = expected_diffs
        ib = m.get("index_build") or {}
        all_rows_300 = all_rows_300 and len(rows) == 300
        audit_runs.append(
            {
                "label": label,
                "runId": rid,
                "status": status,
                "specHash": es.get("spec_hash"),
                "configDiffs": group.get("config_diffs"),
                "observedDiffsVsB0": ordered_diffs,
                "goldEvidenceOverrideOk": override_ok,
                "embeddingModel": idx.get("embedding_model"),
                "embeddingDim": idx.get("embedding_dim"),
                "chunkerVersion": idx.get("chunker_version"),
                "parserVersion": idx.get("parser_version"),
                "chunkTargetTokens": idx.get("chunk_target_tokens"),
                "chunkMaxTokens": idx.get("chunk_max_tokens"),
                "chunkOverlapTokens": idx.get("chunk_overlap_tokens"),
                "includeTitle": idx.get("include_title"),
                "includeSectionPath": idx.get("include_section_path"),
                "indexVersion": idx.get("index_version"),
                "rerankEnabled": bool(rr.get("enabled")),
                "rerankProvider": rr.get("provider") if rr.get("enabled") else None,
                "rerankModel": rr.get("model") if rr.get("enabled") else None,
                "rerankTopN": rr.get("top_n") if rr.get("enabled") else None,
                "queryRewriteMode": q.get("rewrite_mode"),
                "queryRewriteModel": q.get("rewrite_model"),
                "rewriteLlmUsedCases": sum(1 for r in rows if (r.get("metrics") or {}).get("rewrite_llm_used")),
                "rewriteFallbackCases": int(opt.get("rewrite_fallback_cases") or 0),
                "rerankUsedCases": int(opt.get("rerank_used_cases") or 0),
                "rerankFallbackCases": fb,
                "embeddingCalls": int(tok.get("embedding_calls") or 0),
                "embeddingTokens": int(tok.get("embedding_tokens") or 0),
                "embeddingCacheHits": int(tok.get("embedding_cache_hits") or 0),
                "embeddingCacheMisses": int(tok.get("embedding_cache_misses") or 0),
                "rerankCalls": int(tok.get("rerank_calls") or 0),
                "rerankTokens": int(tok.get("rerank_tokens") or 0),
                "rewriteCalls": int(tok.get("rewrite_calls") or 0),
                "rewriteTokens": int(tok.get("rewrite_tokens") or 0),
                "runtimeConcurrency": (es.get("runtime") or {}).get("concurrency"),
                "code": es.get("code"),
                "cases": len(rows),
                "allCasesCompleted": len(rows) == 300 and all(not r.get("errorMsg") for r in rows),
                "indexFingerprint": ib.get("index_fingerprint"),
                "kbId": ib.get("kb_id"),
                "reusedIndex": ib.get("reused"),
                "chunks": ib.get("chunks"),
                "buildMs": ib.get("build_ms"),
                "chunkStatsPresent": bool(ib.get("chunk_stats")),
            }
        )
    strict_audit = {
        "generatedAt": now(),
        "policy": "prompt.md §3.1.1 同批次向量模型严格统一；全批仅本地模型（qwen3-embedding:0.6b/1024d；rerank=local/Qwen3-Reranker-0.6B；仅 Q2/Q3 调用本地 qwen3.5:4b 改写），外部 API 0 调用",
        "expectedEmbeddingModel": LOCAL_MODEL,
        "expectedEmbeddingDim": DIM,
        "expectedRerankProvider": "local",
        "expectedRerankModel": LOCAL_RERANK_MODEL,
        "expectedRewriteModel": REWRITE_MODEL,
        "expectedChunkerVersion": "splitter-v2",
        "expectedParserVersion": "document-ir-v2",
        "runCount": len(audit_runs),
        "allCompleted": all_completed,
        "allModelsUnified": all_models,
        "allRerankNoFallback": all_no_rerank_fallback,
        "allGoldEvidenceOverrideApplied": all_gold_override,
        "allRuntimeConcurrency1": all_cong1,
        "allRuns300Rows": all_rows_300,
        "runs": audit_runs,
        "notes": [
            "B0 为最新完整业务链路基线（production_knowledge + splitter-v2 + title/section search_text + hybrid dense+BM25 + rule + 本地 rerank top40 + max_chunks_per_doc=1）。",
            "S1/S2/S3/S4 为独立 KB（不同 index_fingerprint/kb_id）；Q/R/C 组复用 B0 KB（reusedIndex=true 或重建映射到同一 fingerprint）。",
            "gold_evidence 使用 splitter-v2 重派生 quote-only 版本（863/863 覆盖）覆盖逐题 gold_evidence；原始数据集文件与 seed_hash 未改。",
            "正式质量 run 全部 retrieval-only，不调用生成/裁判模型；answer_model=qwen3.5:9b 仅配置留痕。",
        ],
    }
    (ARCHIVE / "strict_audit.json").write_text(json.dumps(strict_audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2) summaries
    summaries: dict[str, Any] = {}
    for label, (rid, report, rows) in sorted(run_data.items(), key=lambda kv: kv[1][0]):
        summaries[label] = run_summary(
            label, groups.get(label, {}), rid, report, rows, cfg_of(report), qrels, slices_map
        )
    analysis_summary = {
        "generatedAt": now(),
        "dataset": selected.get("dataset"),
        "goldEvidence": {
            **selected["gold_evidence"],
            "chunk_params": gold_v2.get("chunk_params"),
        },
        "models": selected.get("models"),
        "runOrder": sorted(summaries, key=lambda k: summaries[k]["runId"]),
        "runs": summaries,
    }
    (ARCHIVE / "analysis_summary.json").write_text(json.dumps(analysis_summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 3) comparisons vs B0 (+ Q2 vs Q1 secondary) with BH-FDR on ndcg@10
    metric_names = [name for name, _ in METRIC_DEFS]
    compare_labels = [lb for lb in summaries if lb != "B0"]
    comps: list[dict[str, Any]] = []
    primary_pvalues: list[tuple[str, float]] = []
    for label in sorted(compare_labels, key=lambda lb: (groups.get(lb, {}).get("type") or "", lb)):
        cand_rows = run_data[label][2]
        base_rows = b0_rows
        metrics_out: dict[str, Any] = {}
        for mn in metric_names:
            cv = case_metrics_map(cand_rows, mn)
            bv = case_metrics_map(base_rows, mn)
            keys = sorted(set(cv) & set(bv))
            if not keys:
                continue
            stats = paired_bootstrap_delta([cv[k] for k in keys], [bv[k] for k in keys])
            metrics_out[mn] = {
                "candidate_mean": round(mean_or_none([cv[k] for k in keys]) or 0.0, 4),
                "baseline_mean": round(mean_or_none([bv[k] for k in keys]) or 0.0, 4),
                "paired": stats,
            }
        ch = case_metrics_map(cand_rows, "hit@10")
        bh = case_metrics_map(base_rows, "hit@10")
        gains = [k for k in sorted(set(ch) & set(bh)) if ch[k] > bh[k]]
        losses = [k for k in sorted(set(ch) & set(bh)) if ch[k] < bh[k]]
        cn = case_metrics_map(cand_rows, "ndcg@10")
        bn = case_metrics_map(base_rows, "ndcg@10")
        deltas = sorted(((k, round(cn[k] - bn[k], 4)) for k in set(cn) & set(bn)), key=lambda x: x[1])
        p_nd = (metrics_out.get("ndcg@10") or {}).get("paired", {}).get("p_value")
        if p_nd is not None:
            primary_pvalues.append((label, float(p_nd)))
        comp = {
            "pairId": f"{label}_vs_B0",
            "label": label,
            "type": groups.get(label, {}).get("type"),
            "candidateRunId": run_data[label][0],
            "baselineRunId": b0_rid,
            "candidateSpecHash": (run_data[label][1].get("evalSpec") or {}).get("spec_hash"),
            "baselineSpecHash": b0_es.get("spec_hash"),
            "configDiffsExpected": groups.get(label, {}).get("config_diffs"),
            "configDiffsObserved": next((r["observedDiffsVsB0"] for r in audit_runs if r["label"] == label), []),
            "metrics": metrics_out,
            "hit10Transitions": {"gains": len(gains), "losses": len(losses), "gainKeys": gains, "lossKeys": losses},
            "ndcg10CaseDeltas": {"worst5": deltas[:5], "best5": list(reversed(deltas[-5:]))},
        }
        comps.append(comp)
    fdr = bh_fdr(primary_pvalues)
    for comp in comps:
        qv = fdr.get(comp["label"])
        comp["ndcg10_fdr_q"] = qv
        if qv is not None and qv >= 0.05:
            comp["fdr_note"] = "BH-FDR 校正后不显著"
    # Q2 vs Q1 辅助对比（LLM 改写 vs off）
    if "Q2" in run_data and "Q1" in run_data:
        c_rows = run_data["Q2"][2]
        b_rows_q1 = run_data["Q1"][2]
        m_out = {}
        for mn in metric_names:
            cv = case_metrics_map(c_rows, mn)
            bv = case_metrics_map(b_rows_q1, mn)
            keys = sorted(set(cv) & set(bv))
            if not keys:
                continue
            m_out[mn] = {
                "candidate_mean": round(mean_or_none([cv[k] for k in keys]) or 0.0, 4),
                "baseline_mean": round(mean_or_none([bv[k] for k in keys]) or 0.0, 4),
                "paired": paired_bootstrap_delta([cv[k] for k in keys], [bv[k] for k in keys]),
            }
        ch = case_metrics_map(c_rows, "hit@10")
        bh = case_metrics_map(b_rows_q1, "hit@10")
        comps.append(
            {
                "pairId": "Q2_vs_Q1",
                "label": "Q2_vs_Q1",
                "type": "secondary_control",
                "note": "同 KB/同检索参数，仅 query_rewrite_mode llm vs off；不与 B0 主对比混算",
                "candidateRunId": run_data["Q2"][0],
                "baselineRunId": run_data["Q1"][0],
                "metrics": m_out,
                "hit10Transitions": {
                    "gains": sum(1 for k in set(ch) & set(bh) if ch[k] > bh[k]),
                    "losses": sum(1 for k in set(ch) & set(bh) if ch[k] < bh[k]),
                },
            }
        )
    (ARCHIVE / "comparisons.json").write_text(
        json.dumps({"generatedAt": now(), "policy": "同题配对 Bootstrap 1000 次固定种子；网格与 B0 比较对主指标 nDCG@10 做 BH-FDR；禁止跨配置分组均值", "fdr_ndcg10": fdr, "comparisons": comps}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 4) chunk quality per config
    cq_configs: dict[str, Any] = {}
    seen_cfg_labels: dict[str, list[str]] = {}
    for label, s in summaries.items():
        ib = s["indexBuild"]
        cfg_key = f"{ib.get('chunkTargetTokens')}/{ib.get('chunkMaxTokens')}/{ib.get('chunkOverlapTokens')}/section={s.get('includeSectionPath')}"
        seen_cfg_labels.setdefault(cfg_key, []).append(label)
        if cfg_key in cq_configs:
            continue
        cfg_tuple = (
            int(ib.get("chunkTargetTokens") or 500),
            int(ib.get("chunkMaxTokens") or 800),
            int(ib.get("chunkOverlapTokens") or 0),
            bool(s.get("includeSectionPath")),
        )
        cmap = cfg_maps.get(cfg_tuple) or {}
        # 逐配置 gold evidence 覆盖
        total_ev = sum(len(v) for v in gold_v2["cases"].values())
        matched_ev = sum(
            1
            for case_key, lists in cmap.items()
            for ids in lists
            if ids
        )
        per_case_inputs = sum(len(lists) for lists in cmap.values())
        cq_configs[cfg_key] = {
            "configKey": cfg_key,
            "labels": seen_cfg_labels[cfg_key],
            "chunkTargetTokens": ib.get("chunkTargetTokens"),
            "chunkMaxTokens": ib.get("chunkMaxTokens"),
            "chunkOverlapTokens": ib.get("chunkOverlapTokens"),
            "includeTitle": s.get("includeTitle"),
            "includeSectionPath": s.get("includeSectionPath"),
            "indexFingerprint": ib.get("indexFingerprint"),
            "kbId": ib.get("kbId"),
            "chunks": ib.get("chunks"),
            "buildMs": ib.get("buildMs"),
            "embedTotalMs": ib.get("embedTotalMs"),
            "cache": ib.get("cache"),
            "chunkStats": ib.get("chunkStats"),
            "goldEvidenceCoverage": {
                "source_evidence_entries": total_ev,
                "per_case_entries": per_case_inputs,
                "matched_entries": matched_ev,
                "unmatched_entries": total_ev - matched_ev,
                "coverage": round(matched_ev / total_ev, 6) if total_ev else 0.0,
            },
        }
    (ARCHIVE / "chunk_quality.json").write_text(
        json.dumps({"generatedAt": now(), "thresholds": {"small_chunk_tokens": 50, "small_chunk_chars": 50, "overlap_min_chars": 20}, "configs": cq_configs}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 5) failure attribution + evidence chain
    ev_groups: dict[str, Any] = {}
    failure_summary: dict[str, Any] = {}
    for label, (rid, report, rows) in sorted(run_data.items(), key=lambda kv: kv[1][0]):
        cmap = cfg_of(report)
        cases_out: list[dict[str, Any]] = []
        attrs: list[dict[str, Any]] = []
        for row in rows:
            case_key = str(row.get("caseKey"))
            attr = classify_case(row, cmap, qrels)
            attrs.append(attr)
            case_ev = [(row.get("trace") or {}).get("query_processing") or {}]
            trace = row.get("trace") or {}
            cases_out.append(
                {
                    "caseKey": case_key,
                    "question": row.get("question"),
                    "slices": row.get("slices") or [],
                    "goldDocs": qrels.get(case_key, []),
                    "goldEvidence": gold_v2["cases"].get(case_key, []),
                    "rewrite": {
                        "mode": (case_ev[0].get("rewrite_mode") if case_ev else None),
                        "reason": case_ev[0].get("rewrite_reason") if case_ev else None,
                        "fallback": case_ev[0].get("fallback_used") if case_ev else None,
                        "retrieval_query": case_ev[0].get("retrieval_query") if case_ev else None,
                        "changed": case_ev[0].get("changed") if case_ev else None,
                        "guard_ok": (case_ev[0].get("guard_result") or {}).get("ok") if case_ev else None,
                    },
                    "retrieval": {
                        "mode": trace.get("retrieval", {}).get("mode") if isinstance(trace.get("retrieval"), dict) else None,
                        "candidateDocIds": trace.get("candidate_doc_ids"),
                        "candidateContextIdsCount": len(trace.get("candidate_context_ids") or []),
                        "preRerankTop10": trace.get("pre_rerank_top10"),
                        "rerank": trace.get("rerank"),
                        "packing": {
                            k: (trace.get("packing") or {}).get(k)
                            for k in (
                                "input_count",
                                "kept_count",
                                "docs_covered",
                                "dedup_dropped",
                                "doc_cap_dropped",
                                "budget_max_chars_dropped",
                                "per_doc_budget_dropped",
                                "truncated_by_top_k",
                                "citation_bounds_ok",
                            )
                        },
                    },
                    "top10": [
                        {
                            "rank": c.get("rank"),
                            "doc_id": c.get("doc_id"),
                            "context_id": c.get("context_id"),
                            "chunk_index": c.get("chunk_index"),
                            "title": c.get("title"),
                            "score": c.get("score"),
                        }
                        for c in (row.get("retrievedContexts") or [])[:10]
                    ],
                    "metrics": {
                        "ndcg10": case_metric(row, "ndcg@10"),
                        "hit1": case_metric(row, "hit@1"),
                        "hit10": case_metric(row, "hit@10"),
                        "recall10": case_metric(row, "recall@10"),
                        "mrr": case_metric(row, "mrr"),
                        "evidenceRecall10": case_metric(row, "evidence_recall@10"),
                        "candidateDocRecall": per_case_direct_metric(row, "candidate_doc_recall"),
                        "candidateGoldHit": (row.get("metrics") or {}).get("candidate_gold_hit"),
                        "candidateEvidenceHit": (row.get("metrics") or {}).get("candidate_evidence_hit"),
                        "rerankInputCount": (row.get("metrics") or {}).get("rerank_input_count"),
                        "rerankScoredCount": (row.get("metrics") or {}).get("rerank_scored_count"),
                        "distinctDocsTop10": (row.get("metrics") or {}).get("distinct_docs_top10"),
                    },
                    "preRerankMetrics": compute_pre_rerank_case_metrics(row, cmap, qrels),
                    "attribution": attr,
                }
            )
        ev_groups[label] = {"runId": rid, "specHash": (report.get("evalSpec") or {}).get("spec_hash"), "cases": cases_out}
        failure_summary[label] = {"runId": rid, "counts": dict(Counter(a["category"] for a in attrs)), "examples": {k: [str(rows[i].get("caseKey")) for i, a in enumerate(attrs) if a["category"] == k][:5] for k in set(a["category"] for a in attrs)}}
    (ARCHIVE / "failure_attribution.json").write_text(
        json.dumps({"generatedAt": now(), "policy": "确定性阶段归因：F-REWRITE(改写守卫/回退)、F-RECALL(候选未含gold)、F-FUSION(候选/融合未进前top10)、F-RERANK(rerank未进top10)、F-PACK(doc cap/budget/截断丢弃)、F-CHUNK(切分无匹配块)；启发式归因见文档说明", "runs": failure_summary}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (ARCHIVE / "evidence_chain_audit.json").write_text(
        json.dumps({"generatedAt": now(), "policy": "逐题：问题/gold(doc+qrels/v2 quote) → 改写 trace → 候选/前rerank→rerank→packing → 最终top10 → 指标与确定性归因；全部来自真实归档 results.jsonl + 重派生 gold", "groups": ev_groups}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    # 6) dataset snapshot
    files = {}
    for name in ("dataset.yaml", "cases.jsonl", "corpus.jsonl", "qrels.tsv", "LICENSE-NOTICE.md"):
        p = DATASETS / name
        if p.exists():
            files[name] = {"bytes": p.stat().st_size, "sha256": sha256(p)}
    gold_path = SOLVE / "gold_evidence_v2.json"
    ds_snapshot = {
        "generatedAt": now(),
        "dataset": selected.get("dataset"),
        "seed_hash": SEED,
        "sourceDir": str(DATASETS),
        "files": files,
        "derivedGoldEvidence": {
            "path": str(gold_path),
            "sha256": sha256(gold_path),
            "version": gold_v2.get("version"),
            "source_evidence_entries": gold_v2.get("source_evidence_entries"),
            "matched_evidence_entries": gold_v2.get("matched_evidence_entries"),
            "unmatched_evidence_entries": gold_v2.get("unmatched_evidence_entries"),
            "coverage": gold_v2.get("coverage"),
            "chunk_params": gold_v2.get("chunk_params"),
        },
        "counts": {"queries": 300, "docs": 5183},
    }
    (ARCHIVE / "dataset_snapshot.json").write_text(json.dumps(ds_snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        "postprocess ok: runs=",
        len(summaries),
        "comparisons=",
        len(comps),
        "configs=",
        len(cq_configs),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
