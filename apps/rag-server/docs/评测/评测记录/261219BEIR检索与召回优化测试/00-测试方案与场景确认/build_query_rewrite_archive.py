#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""汇总查询理解与改写（query_processor）的改写前后原始数据与对照分析。

数据来源：
- 30 个官方 run：archive/run_<id>_report.json + archive/run_<id>_results.jsonl
  （sandbox target 的 query_processing 在 trace.retrieval.query_processing；
  production target 在 trace.query_processing）
- 探索/复跑对照 run #59(off)/#60(rule)/#104(rule 复跑)：本地评测 API /runs/{id}

输出：archive/query_rewrite_raw.json（不修改任何原始指标，仅抽取/汇总 trace 原文）。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
OUT = ARCHIVE / "query_rewrite_raw.json"

_MENTION_PREFIX_RE = re.compile(r"^(?:@[^\s@]+\s+)+")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def query_processing(row: dict[str, Any]) -> tuple[dict[str, Any], str]:
    tr = row.get("trace") or {}
    retr = tr.get("retrieval") if isinstance(tr.get("retrieval"), dict) else None
    qp = (retr or {}).get("query_processing") if retr else None
    if isinstance(qp, dict):
        return qp, "trace.retrieval.query_processing"
    qp = tr.get("query_processing")
    if isinstance(qp, dict):
        return qp, "trace.query_processing"
    return {}, "missing"


def change_type(original: str, retrieval: str) -> str:
    if original == retrieval:
        return "unchanged"
    if " ".join(original.split()) == " ".join(retrieval.split()):
        return "whitespace_collapse"
    if _MENTION_PREFIX_RE.sub("", original, count=1) == retrieval:
        return "leading_at_mention_removed"
    if original.strip() == retrieval:
        return "strip_outer_whitespace"
    return "other_rule_normalization"


def top10(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"doc_id": c.get("doc_id"), "chunk_id": c.get("chunk_id"), "rank": c.get("rank")}
        for c in (row.get("retrievedContexts") or [])[:10]
    ]


def conv_metrics(metrics: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    rv = metrics.get("retrieval") or {}
    tok = metrics.get("tokens") or {}
    lat = metrics.get("latency") or {}
    zero = 0
    for row in rows:
        rm = (row.get("metrics") or {}).get("retrieval_metrics") or {}
        if (rm.get("hit") or {}).get("10") is False:
            zero += 1
    return {
        "ndcg10": metrics.get("primary_metric_value"),
        "hit10": (rv.get("hit") or {}).get("10"),
        "recall10": (rv.get("recall") or {}).get("10"),
        "mrr": rv.get("mrr"),
        "evrecall10": (rv.get("evidence_recall") or {}).get("10"),
        "zero_hit_cases": zero,
        "p50_retrieval_latency_ms": lat.get("p50_retrieval_latency_ms"),
        "p95_retrieval_latency_ms": lat.get("p95_retrieval_latency_ms"),
        "embedding_tokens": tok.get("embedding_tokens"),
        "rerank_tokens": tok.get("rerank_tokens"),
        "embedding_cache_hits": tok.get("embedding_cache_hits"),
        "embedding_cache_misses": tok.get("embedding_cache_misses"),
    }


def build_run(
    *,
    rid: int,
    label: str | None,
    dataset: str,
    report: dict[str, Any],
    rows: list[dict[str, Any]],
    source: str,
) -> dict[str, Any]:
    es = report.get("evalSpec") or report.get("eval_spec") or {}
    qcfg = es.get("query") or {}
    target = (es.get("target") or {}).get("effective_adapter") or report.get("targetType") or ""
    reasons: Counter[str] = Counter()
    types: Counter[str] = Counter()
    tags: Counter[str] = Counter()
    trace_paths: Counter[str] = Counter()
    changed_keys: list[str] = []
    changed_records: list[dict[str, Any]] = []
    guard_ok = 0
    guard_total = 0
    llm_used_rows = 0
    rewrite_calls = 0
    rewrite_tokens = 0
    fallback_rows = 0
    history_used_total = 0
    rewrite_latency_ms_total = 0
    orig_eq_question = 0
    norm_eq_retrieval = 0
    missing = 0
    for row in rows:
        qp, path = query_processing(row)
        trace_paths[path] += 1
        if not qp:
            missing += 1
            continue
        original = str(qp.get("original_query") or "")
        normalized = str(qp.get("normalized_query") or "")
        retrieval = str(qp.get("retrieval_query") or "")
        if original == str(row.get("question") or ""):
            orig_eq_question += 1
        if normalized == retrieval:
            norm_eq_retrieval += 1
        reasons[str(qp.get("rewrite_reason") or "")] += 1
        types[str(qp.get("query_type") or "")] += 1
        for tag in qp.get("tags") or []:
            tags[str(tag)] += 1
        gr = qp.get("guard_result") or {}
        guard_total += 1
        if gr.get("ok"):
            guard_ok += 1
        llm_used_rows += 1 if qp.get("llm_used") else 0
        rewrite_calls += int(qp.get("rewrite_calls") or 0)
        rewrite_tokens += int(qp.get("rewrite_tokens") or 0)
        rewrite_latency_ms_total += int(qp.get("rewrite_latency_ms") or 0)
        fallback_rows += 1 if qp.get("fallback_used") else 0
        history_used_total += int(qp.get("history_used") or 0)
        if original != retrieval:
            changed_keys.append(str(row.get("caseKey")))
            rm = (row.get("metrics") or {}).get("retrieval_metrics") or {}
            changed_records.append(
                {
                    "caseKey": row.get("caseKey"),
                    "question": row.get("question"),
                    "original_query": original,
                    "normalized_query": normalized,
                    "retrieval_query": retrieval,
                    "changed": True,
                    "change_type": change_type(original, retrieval),
                    "query_hash": qp.get("query_hash"),
                    "query_type": qp.get("query_type"),
                    "tags": qp.get("tags") or [],
                    "constraints": qp.get("constraints") or {},
                    "rewrite_mode": qp.get("rewrite_mode"),
                    "rewrite_reason": qp.get("rewrite_reason"),
                    "guard_result": gr,
                    "fallback_used": bool(qp.get("fallback_used")),
                    "llm_used": bool(qp.get("llm_used")),
                    "rewrite_calls": int(qp.get("rewrite_calls") or 0),
                    "rewrite_tokens": int(qp.get("rewrite_tokens") or 0),
                    "rewrite_latency_ms": int(qp.get("rewrite_latency_ms") or 0),
                    "history_used": int(qp.get("history_used") or 0),
                    "variants": qp.get("variants") or [],
                    "original_chars": qp.get("original_chars"),
                    "query_chars": qp.get("query_chars"),
                    "case_metrics": {
                        "ndcg10": (rm.get("ndcg") or {}).get("10"),
                        "hit10": (rm.get("hit") or {}).get("10"),
                        "recall10": (rm.get("recall") or {}).get("10"),
                        "mrr": rm.get("mrr"),
                    },
                }
            )
    return {
        "runId": rid,
        "label": label,
        "dataset": dataset,
        "source": source,
        "target": target,
        "query": qcfg,
        "rewrite_mode": qcfg.get("rewrite_mode"),
        "query_type_routing": bool(qcfg.get("query_type_routing")),
        "route_bm25_boost": qcfg.get("route_bm25_boost"),
        "n_cases": len(rows),
        "trace_coverage": len(rows) - missing,
        "trace_paths": dict(trace_paths),
        "missing_trace_rows": missing,
        "n_changed": len(changed_keys),
        "changed_case_keys": changed_keys,
        "original_equals_question_rows": orig_eq_question,
        "normalized_equals_retrieval_rows": norm_eq_retrieval,
        "unchanged_original_equals_retrieval": len(changed_keys) == 0,
        "rewrite_reasons": dict(reasons),
        "query_types": dict(types),
        "tags": dict(tags),
        "guard_ok_rows": guard_ok,
        "guard_total_rows": guard_total,
        "llm_used_rows": llm_used_rows,
        "rewrite_calls_total": rewrite_calls,
        "rewrite_tokens_total": rewrite_tokens,
        "rewrite_latency_ms_total": rewrite_latency_ms_total,
        "fallback_rows": fallback_rows,
        "history_used_total": history_used_total,
        "changed_records": changed_records,
        "run_metrics": conv_metrics(report.get("metrics") or {}, rows),
    }


def compare_pair(
    *,
    pair_id: str,
    description: str,
    dataset: str,
    candidate: dict[str, Any],
    baseline: dict[str, Any],
) -> dict[str, Any]:
    cand_rows = candidate["rows"]
    base_rows = baseline["rows"]
    cand_by = {str(x.get("caseKey")): x for x in cand_rows}
    base_by = {str(x.get("caseKey")): x for x in base_rows}
    keys = sorted(set(cand_by) & set(base_by))
    metric_eq = 0
    metric_diff: list[str] = []
    docs_eq = 0
    docs_diff: list[str] = []
    for key in keys:
        cm = (cand_by[key].get("metrics") or {}).get("retrieval_metrics") or {}
        bm = (base_by[key].get("metrics") or {}).get("retrieval_metrics") or {}
        if cm == bm:
            metric_eq += 1
        else:
            metric_diff.append(key)
        if top10(cand_by[key]) == top10(base_by[key]):
            docs_eq += 1
        else:
            docs_diff.append(key)
    def strip_run(x: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in x.items() if k not in ("rows",)}
    changed_cases = []
    for key in sorted(set(candidate["changed_case_keys"]) | set(baseline["changed_case_keys"]) | set(docs_diff) | set(metric_diff)):
        cr = cand_by.get(key) or {}
        br = base_by.get(key) or {}
        cqp, _ = query_processing(cr)
        bqp, _ = query_processing(br)
        changed_cases.append(
            {
                "caseKey": key,
                "question": cr.get("question") or br.get("question"),
                "candidate": {
                    "original_query": cqp.get("original_query"),
                    "retrieval_query": cqp.get("retrieval_query"),
                    "rewrite_mode": cqp.get("rewrite_mode"),
                    "rewrite_reason": cqp.get("rewrite_reason"),
                    "retrieval_metrics": (cr.get("metrics") or {}).get("retrieval_metrics"),
                    "top10": top10(cr),
                },
                "baseline": {
                    "original_query": bqp.get("original_query"),
                    "retrieval_query": bqp.get("retrieval_query"),
                    "rewrite_mode": bqp.get("rewrite_mode"),
                    "rewrite_reason": bqp.get("rewrite_reason"),
                    "retrieval_metrics": (br.get("metrics") or {}).get("retrieval_metrics"),
                    "top10": top10(br),
                },
                "retrieval_metrics_equal": ((cr.get("metrics") or {}).get("retrieval_metrics") or {}) == ((br.get("metrics") or {}).get("retrieval_metrics") or {}),
                "top10_equal": top10(cr) == top10(br),
            }
        )
    return {
        "pair_id": pair_id,
        "dataset": dataset,
        "description": description,
        "candidate": {**strip_run(candidate), "changed_records": candidate["changed_records"]},
        "baseline": {**strip_run(baseline), "changed_records": baseline["changed_records"]},
        "run_metrics": {
            "candidate": candidate["run_metrics"],
            "baseline": baseline["run_metrics"],
            "ndcg10_delta_pp": round(((candidate["run_metrics"]["ndcg10"] or 0) - (baseline["run_metrics"]["ndcg10"] or 0)) * 100, 4),
        },
        "per_case_comparison": {
            "n_cases": len(keys),
            "retrieval_metrics_equal_cases": metric_eq,
            "retrieval_metrics_diff_case_keys": metric_diff,
            "top10_docs_equal_cases": docs_eq,
            "top10_docs_diff_case_keys": docs_diff,
            "changed_cases": changed_cases,
        },
    }


def fetch_api_run(rid: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import httpx
    from rag_server.settings import get_settings

    settings = get_settings()
    headers = {"X-Agent-Token": settings.agent_internal_token}
    base = "http://localhost:3101/api/internal/agent-eval"
    resp = httpx.get(f"{base}/runs/{rid}", headers=headers, timeout=120)
    resp.raise_for_status()
    data = resp.json()["data"]
    return data["run"], data.get("results") or []


def main() -> int:
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    items: list[tuple[str, int, str]] = [
        ("beir-scifact", int(x["run_id"]), str(x["label"])) for x in cfg["beir_official_runs"]
    ] + [
        ("zh-business-golden-v0", int(x["run_id"]), str(x["label"])) for x in cfg["zh_golden_v0_runs"]
    ]
    official_runs: list[dict[str, Any]] = []
    source_hashes: dict[str, str] = {}
    for dataset, rid, label in items:
        report_path = ARCHIVE / f"run_{rid}_report.json"
        results_path = ARCHIVE / f"run_{rid}_results.jsonl"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        rows = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        source_hashes[report_path.name] = sha256(report_path)
        source_hashes[results_path.name] = sha256(results_path)
        official_runs.append(
            build_run(
                rid=rid,
                label=label,
                dataset=dataset,
                report=report,
                rows=rows,
                source="archive/run_report.json + archive/run_results.jsonl",
            )
        )
    # 唯一改写案例（按 dataset + caseKey 合并多 run 观察）
    unique_map: dict[str, dict[str, Any]] = {}
    for run in official_runs:
        for rec in run["changed_records"]:
            key = f"{run['dataset']}|{rec['caseKey']}"
            item = unique_map.setdefault(
                key,
                {
                    "dataset": run["dataset"],
                    "caseKey": rec["caseKey"],
                    "question": rec["question"],
                    "original_query": rec["original_query"],
                    "normalized_query": rec["normalized_query"],
                    "retrieval_query": rec["retrieval_query"],
                    "change_type": rec["change_type"],
                    "query_hash": rec["query_hash"],
                    "query_type": rec["query_type"],
                    "tags": rec["tags"],
                    "constraints": rec["constraints"],
                    "rewrite_reason": rec["rewrite_reason"],
                    "guard_result": rec["guard_result"],
                    "observed_runs": [],
                },
            )
            item["observed_runs"].append(
                {"runId": run["runId"], "label": run["label"], "rewrite_mode": run["rewrite_mode"]}
            )
    changed_cases_unique = sorted(unique_map.values(), key=lambda x: (x["dataset"], x["caseKey"]))

    # 代表 run 的 query type / tags 分布（按数据集）
    type_dist: dict[str, dict[str, Any]] = {}
    for dataset, rep_rid in (("beir-scifact", 45), ("zh-business-golden-v0", 101)):
        rep = next(x for x in official_runs if x["runId"] == rep_rid)
        type_dist[dataset] = {
            "representative_run": rep_rid,
            "n_cases": rep["n_cases"],
            "query_type": rep["query_types"],
            "tags": rep["tags"],
        }

    # 探索/复跑 run：#59/#60 受控 off/rule 对照 + #104 复跑
    supp: dict[int, dict[str, Any]] = {}
    for rid, label, dataset in (
        (59, "explore_rerank_qwen3_k20_tn20_doc1_off", "beir-scifact"),
        (60, "explore_rerank_qwen3_k20_tn20_doc1_rule", "beir-scifact"),
        (104, "replicate_rerank_qwen3_k20_tn40_rule", "beir-scifact"),
    ):
        run_obj, res = fetch_api_run(rid)
        supp[rid] = build_run(
            rid=rid,
            label=label,
            dataset=dataset,
            report=run_obj,
            rows=res,
            source="local API /api/internal/agent-eval/runs/{id} (补充探索/复跑, 不计入官方 30 组统计)",
        )
        supp[rid]["rows"] = res

    pairs = [
        compare_pair(
            pair_id="beir_59_off_vs_60_rule",
            description="BEIR k20/tn20/doc1 qwen3-rerank 受控 off/rule 对照（探索 run #59/#60，不计入官方 30 组统计）",
            dataset="beir-scifact",
            candidate=supp[60],
            baseline=supp[59],
        ),
    ]
    # 中文 BM25 v2 (#84 off/#85 rule) 与 hybrid v2 (#100 off/#101 rule) 从官方归档加载
    archived_by_id: dict[int, dict[str, Any]] = {}
    for rid in (84, 85, 100, 101):
        report = json.loads((ARCHIVE / f"run_{rid}_report.json").read_text(encoding="utf-8"))
        rows = [json.loads(line) for line in (ARCHIVE / f"run_{rid}_results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        label = next(x[2] for x in items if x[1] == rid)
        run_obj = build_run(
            rid=rid,
            label=label,
            dataset="zh-business-golden-v0",
            report=report,
            rows=rows,
            source="archive/run_report.json + archive/run_results.jsonl",
        )
        run_obj["rows"] = rows
        archived_by_id[rid] = run_obj
    pairs.append(
        compare_pair(
            pair_id="zh_84_off_vs_85_rule",
            description="中文 v0 BM25 v2（#84 off vs #85 rule，同配置仅 rewrite_mode 不同）",
            dataset="zh-business-golden-v0",
            candidate=archived_by_id[85],
            baseline=archived_by_id[84],
        )
    )
    pairs.append(
        compare_pair(
            pair_id="zh_100_off_vs_101_rule",
            description="中文 v0 hybrid v2（#100 off vs #101 rule，同配置仅 rewrite_mode 不同）",
            dataset="zh-business-golden-v0",
            candidate=archived_by_id[101],
            baseline=archived_by_id[100],
        )
    )
    # 补充 run 去掉大 rows 后再输出
    supp_out = []
    for rid in (59, 60, 104):
        s = {k: v for k, v in supp[rid].items() if k != "rows"}
        s["note"] = {
            59: "探索 run：off 基线（仅作 #60 对照，不计入官方 30 组统计）",
            60: "探索 run：rule 与 #59 同配置仅 rewrite_mode 不同（不计入官方 30 组统计）",
            104: "复跑验证 run：配置同官方 #89（rule），不计入官方 30 组统计",
        }[rid]
        supp_out.append(s)

    rule_runs = [x for x in official_runs if x["rewrite_mode"] == "rule"]
    off_runs = [x for x in official_runs if x["rewrite_mode"] == "off"]
    agg = {
        "official_total_runs": len(official_runs),
        "official_total_case_rows": sum(x["n_cases"] for x in official_runs),
        "official_rule_runs": len(rule_runs),
        "official_off_runs": len(off_runs),
        "official_rule_run_ids": [x["runId"] for x in rule_runs],
        "official_off_run_ids": [x["runId"] for x in off_runs],
        "rule_runs_by_dataset": {
            ds: [x["runId"] for x in rule_runs if x["dataset"] == ds]
            for ds in ("beir-scifact", "zh-business-golden-v0")
        },
        "off_runs_by_dataset": {
            ds: [x["runId"] for x in off_runs if x["dataset"] == ds]
            for ds in ("beir-scifact", "zh-business-golden-v0")
        },
        "official_changed_observations": sum(x["n_changed"] for x in official_runs),
        "unique_changed_cases_by_dataset": {
            ds: sorted(x["caseKey"] for x in changed_cases_unique if x["dataset"] == ds)
            for ds in ("beir-scifact", "zh-business-golden-v0")
        },
        "unique_changed_cases_count": len(changed_cases_unique),
        "official_trace_coverage_rows": sum(x["trace_coverage"] for x in official_runs),
        "official_missing_trace_rows": sum(x["missing_trace_rows"] for x in official_runs),
        "official_original_equals_question_rows": sum(x["original_equals_question_rows"] for x in official_runs),
        "official_normalized_equals_retrieval_rows": sum(x["normalized_equals_retrieval_rows"] for x in official_runs),
        "official_guard_ok_rows": sum(x["guard_ok_rows"] for x in official_runs),
        "official_guard_total_rows": sum(x["guard_total_rows"] for x in official_runs),
        "official_llm_used_rows": sum(x["llm_used_rows"] for x in official_runs),
        "official_rewrite_calls_total": sum(x["rewrite_calls_total"] for x in official_runs),
        "official_rewrite_tokens_total": sum(x["rewrite_tokens_total"] for x in official_runs),
        "official_rewrite_latency_ms_total": sum(x["rewrite_latency_ms_total"] for x in official_runs),
        "official_fallback_rows": sum(x["fallback_rows"] for x in official_runs),
        "official_history_used_total": sum(x["history_used_total"] for x in official_runs),
        "official_query_type_routing_enabled_runs": [x["runId"] for x in official_runs if x["query_type_routing"]],
        "rewrite_reason_rows": dict(
            sum((Counter(x["rewrite_reasons"]) for x in official_runs), Counter())
        ),
        "query_type_distribution_representative": type_dist,
    }

    out = {
        "meta": {
            "title": "查询理解与改写（query_processor）改写前后原始数据与对照分析",
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "record": "docs/评测/评测记录/261219BEIR检索与召回优化测试",
            "generator": "00-测试方案与场景确认/build_query_rewrite_archive.py",
            "scope": "30 个官方 run（20 BEIR + 10 中文 v0）+ 补充探索/复跑 #59/#60/#104（不计入官方统计）",
            "trace_field": {
                "sandbox_baseline": "trace.retrieval.query_processing（include_text=True，含 original_query/normalized_query/retrieval_query）",
                "production_knowledge": "trace.query_processing（含 original_query/normalized_query/retrieval_query）",
            },
            "definitions": {
                "original_query": "数据集/消息原始问题（与逐题 question 相同；本批 6380/6380 行一致）",
                "normalized_query": "normalize_query 后文本（去 @mention/控制符、压缩空白；off 模式不主动改写）",
                "retrieval_query": "最终送入 embedding/BM25/rerank 的查询文本；本批所有官方 run normalized_query==retrieval_query",
                "changed": "original_query != retrieval_query；不是 rewritten/LLM 语义改写计数",
                "rule": "L0 确定性规范化（normalize_query + 问题段抽取 + 类型打标 + 守卫）；本轮实际仅触发空白压缩/去 @ 前缀",
                "off": "透传（仅保留原 query）；off_passthrough",
                "llm": "L1 LLM 语义改写（本轮未启用，rewrite_calls=0/rewrite_tokens=0/llm_used=false）",
            },
            "important_notes": [
                "官方 30 组中 17 个 rule（BEIR 12 + 中文 5）、13 个 off（BEIR 8 + 中文 5）；生产 3 个官方 run（#77/#78/#97）均为 off。",
                "rule 组实际只有 5 个唯一问题发生文本变化：BEIR 1395/637 压缩双空格；中文 ZH-T02/T05/T06 去开头 @后端专家 前缀；其余 298/35 题逐字未变。",
                "全部官方 run 的 query_type_routing=false、history_used=0、rewrite_calls=0、rewrite_tokens=0、llm_used=false、fallback_used=false、guard_result.ok=true；rewrite_latency_ms 累计 1ms 来自 #98(off) 的 ZH-G05 计时噪声，rule 规范化本身不调用模型。",
                "原始改写前后文本原本已存在每个 run 的 results.jsonl trace 中，但未集中成独立文件；本文件为抽取汇总，不改动原始 trace/指标。",
                "3 个 off/rule 对照（#59/#60 探索、#84/#85 官方 BM25、#100/#101 官方 hybrid）run 级 nDCG/Hit/Recall/MRR 完全一致；#59/#60 与 #100/#101 逐题 retrieval_metrics 分别 300/300、38/38 完全一致；#84/#85 仅 ZH-T05 的 unique_retrieved_count 由 4→3（top10 文档集合变化），其余排序指标不变；#100→#101 的 P95 3ms→374ms 来自 3 条规范化后查询未命中 embedding 缓存（63 tokens），不是改写质量差异。",
            ],
            "source_sha256": source_hashes,
        },
        "aggregate": agg,
        "changed_cases_unique": changed_cases_unique,
        "off_rule_pairs": pairs,
        "official_runs": official_runs,
        "supplementary_runs": supp_out,
        "verification": {
            "all_official_traces_present": agg["official_missing_trace_rows"] == 0,
            "all_official_guard_ok": agg["official_guard_ok_rows"] == agg["official_guard_total_rows"],
            "no_llm_rewrite": agg["official_llm_used_rows"] == 0 and agg["official_rewrite_calls_total"] == 0 and agg["official_rewrite_tokens_total"] == 0,
            "no_fallback": agg["official_fallback_rows"] == 0,
            "no_history_used": agg["official_history_used_total"] == 0,
            "all_original_equal_question": agg["official_original_equals_question_rows"] == agg["official_total_case_rows"],
            "all_normalized_equal_retrieval": agg["official_normalized_equals_retrieval_rows"] == agg["official_total_case_rows"],
            "pair_run_ndcg_equal": {p["pair_id"]: p["run_metrics"]["ndcg10_delta_pp"] == 0 for p in pairs},
            "pair_per_case_retrieval_metrics_identical": {
                p["pair_id"]: len(p["per_case_comparison"]["retrieval_metrics_diff_case_keys"]) == 0
                for p in pairs
            },
            "pair_per_case_retrieval_metrics_diff": {
                p["pair_id"]: p["per_case_comparison"]["retrieval_metrics_diff_case_keys"]
                for p in pairs
            },
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    print(json.dumps({k: agg[k] for k in (
        "official_total_runs", "official_rule_runs", "official_off_runs",
        "official_total_case_rows", "official_changed_observations", "unique_changed_cases_count",
        "official_guard_ok_rows", "official_rewrite_calls_total", "official_rewrite_tokens_total",
        "official_fallback_rows", "unique_changed_cases_by_dataset",
    )}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
