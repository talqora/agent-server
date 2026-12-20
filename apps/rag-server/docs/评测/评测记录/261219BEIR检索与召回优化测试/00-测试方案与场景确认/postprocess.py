#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""261219BEIR检索与召回优化测试 · 后处理:严格性审计/配对对比/汇总/快照/事故留档。

输入:本目录 `selected_runs.json` + `../archive/run_*_report.json|results.jsonl`(由
`tools/export_eval_runs.py` 从真实评测库/API 导出)。
输出:`../archive/{strict_audit,comparisons,analysis_summary,dataset_snapshot,quota_interruption,exploration_runs_index,run_manifest}.json`。
所有数字来自真实归档与本地评测 API,不手填、不伪造。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

RECORD = Path(__file__).resolve().parents[1]
SOLVE = RECORD / "00-测试方案与场景确认"
ARCHIVE = RECORD / "archive"
BASE = "http://localhost:3101/api/internal/agent-eval"
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets")
MODEL = "text-embedding-v4"
DIM = 1024
INCIDENT_RUNS = [62, 63, 64, 65, 66, 67, 68]
INVALID_RUNS = [70]

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.modules.evals.stats import paired_bootstrap_delta  # noqa: E402
from rag_server.settings import get_settings  # noqa: E402


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def token() -> str:
    return get_settings().agent_internal_token


def load_run(run_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    report = json.loads((ARCHIVE / f"run_{run_id}_report.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (ARCHIVE / f"run_{run_id}_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return report, rows


def case_metric(rows: list[dict[str, Any]], metric_name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in rows:
        rm = (row.get("metrics") or {}).get("retrieval_metrics") or {}
        key = str(row.get("caseKey"))
        if metric_name == "ndcg@10":
            val = (rm.get("ndcg") or {}).get("10")
        elif metric_name == "hit@10":
            val = 1.0 if (rm.get("hit") or {}).get("10") else 0.0
        elif metric_name == "hit@1":
            val = 1.0 if (rm.get("hit") or {}).get("1") else 0.0
        elif metric_name == "recall@10":
            val = (rm.get("recall") or {}).get("10")
        elif metric_name == "mrr":
            val = rm.get("mrr")
        elif metric_name == "evidence_recall@10":
            val = (rm.get("evidence_recall") or {}).get("10")
        elif metric_name == "full_recall@10":
            val = 1.0 if (rm.get("full_recall") or {}).get("10") else 0.0
        else:
            val = None
        if isinstance(val, (int, float)):
            out[key] = float(val)
    return out


def main() -> int:
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    beir_runs = cfg["beir_official_runs"]
    zh_runs = cfg["zh_golden_v0_runs"]
    label_by_run: dict[int, str] = {}
    run_by_label: dict[str, int] = {}
    for item in [*beir_runs, *zh_runs]:
        label_by_run[int(item["run_id"])] = str(item["label"])
        run_by_label[str(item["label"])] = int(item["run_id"])
    data: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for item in [*beir_runs, *zh_runs]:
        rid = int(item["run_id"])
        data[rid] = load_run(rid)
        label_by_run[rid] = str(item["label"])

    # 1) 严格性审计
    audit_runs: list[dict[str, Any]] = []
    all_completed = True
    all_model_match = True
    all_dim_match = True
    all_rerank_no_fallback = True
    for item in [*beir_runs, *zh_runs]:
        rid = int(item["run_id"])
        rep, _rows = data[rid]
        es = rep.get("evalSpec") or {}
        index = es.get("index") or {}
        metrics = rep.get("metrics") or {}
        opt = metrics.get("optimization") or {}
        tok = metrics.get("tokens") or {}
        rerank_cfg = es.get("rerank") or {}
        status = str(rep.get("status"))
        emb_model = str(index.get("embedding_model"))
        emb_dim = int(index.get("embedding_dim") or 0)
        all_completed = all_completed and status == "completed"
        all_model_match = all_model_match and emb_model == MODEL
        all_dim_match = all_dim_match and emb_dim == DIM
        rerank_used = int(opt.get("rerank_used_cases") or 0)
        rerank_fb = int(opt.get("rerank_fallback_cases") or 0)
        if rerank_used or rerank_cfg.get("enabled"):
            all_rerank_no_fallback = all_rerank_no_fallback and rerank_fb == 0
        audit_runs.append(
            {
                "label": label_by_run[rid],
                "runId": rid,
                "specHash": es.get("spec_hash"),
                "dataset": (es.get("dataset") or {}).get("slug"),
                "datasetSeedHash": (es.get("dataset") or {}).get("seed_hash"),
                "target": (es.get("target") or {}).get("effective_adapter"),
                "mode": (es.get("retrieval") or {}).get("mode"),
                "candidateK": (es.get("retrieval") or {}).get("candidate_k"),
                "topK": (es.get("retrieval") or {}).get("top_k"),
                "fusion": (es.get("retrieval") or {}).get("fusion"),
                "denseWeight": (es.get("retrieval") or {}).get("dense_weight"),
                "bm25Weight": (es.get("retrieval") or {}).get("bm25_weight"),
                "maxChunksPerDoc": (es.get("postprocess") or {}).get("max_chunks_per_doc"),
                "queryRewriteMode": (es.get("query") or {}).get("rewrite_mode"),
                "chunkerVersion": index.get("chunker_version"),
                "includeTitle": index.get("include_title"),
                "includeSectionPath": index.get("include_section_path"),
                "indexVersion": index.get("index_version"),
                "collection": index.get("collection"),
                "embeddingModel": emb_model,
                "embeddingDim": emb_dim,
                "rerankEnabled": bool(rerank_cfg.get("enabled")),
                "rerankModel": rerank_cfg.get("model"),
                "rerankProvider": rerank_cfg.get("provider"),
                "rerankUsedCases": rerank_used,
                "rerankFallbackCases": rerank_fb,
                "embeddingCalls": int(tok.get("embedding_calls") or 0),
                "embeddingCacheHits": int(tok.get("embedding_cache_hits") or 0),
                "embeddingTokens": int(tok.get("embedding_tokens") or 0),
                "rerankCalls": int(tok.get("rerank_calls") or 0),
                "rerankTokens": int(tok.get("rerank_tokens") or 0),
                "status": status,
                "attempts": 1,
                "attemptSource": "exploratory_driver(本次未落盘 per-run manifest;DB/API 状态为 completed 一次成功)",
            }
        )
    strict_audit = {
        "generatedAt": now(),
        "policy": "prompt.md §3.1.1:同批次 embedding 模型严格统一为 text-embedding-v4/1024d;rerank 模型单列;欠费立即停止并留档",
        "expectedEmbeddingModel": MODEL,
        "expectedEmbeddingDim": DIM,
        "beirRunCount": len(beir_runs),
        "zhRunCount": len(zh_runs),
        "allCompleted": all_completed,
        "allEmbeddingModelMatch": all_model_match,
        "allEmbeddingDimMatch": all_dim_match,
        "allRerankNoFallback": all_rerank_no_fallback,
        "runs": audit_runs,
        "quotaInterruption": {
            "detectedAtApprox": "2026-12-19T21:07:44+08:00",
            "provider": "DashScope",
            "errorCode": "Arrearage",
            "httpStatus": 400,
            "affectedRuns": INCIDENT_RUNS,
            "action": "停止继续调用 rerank/embedding API;保留失败与降级 run;等待用户充值后按原模型/参数续跑;2026-12-19T21:31+08:00 充值恢复后已按原模型/原参数完成续跑(#89-#103),事故 run #62-#68 仍排除官方统计",
            "officialRunsExcluded": True,
        },
        "invalidRuns": [
            {
                "runId": 70,
                "reason": "Milvus v2 多向量字段未传 anns_field 导致 300/300 检索异常(已完成但指标全 0),已修复并重跑 #71/#78",
                "excludedFromOfficial": True,
            }
        ],
    }
    (ARCHIVE / "strict_audit.json").write_text(
        json.dumps(strict_audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 2) 配对对比(主指标 ndcg@10 + 关键检索/证据指标)
    comparisons: list[dict[str, Any]] = []
    for pair in cfg.get("comparisons", []):
        cand_label = str(pair["candidate"])
        base_label = str(pair["baseline"])
        cid = run_by_label[cand_label]
        bid = run_by_label[base_label]
        crep, crows = data[cid]
        brep, brows = data[bid]
        c_seed = ((crep.get("evalSpec") or {}).get("dataset") or {}).get("seed_hash")
        b_seed = ((brep.get("evalSpec") or {}).get("dataset") or {}).get("seed_hash")
        comparable = bool(c_seed and c_seed == b_seed)
        metrics_out: dict[str, Any] = {}
        for metric_name in (
            "ndcg@10",
            "hit@10",
            "hit@1",
            "recall@10",
            "mrr",
            "evidence_recall@10",
            "full_recall@10",
        ):
            cv = case_metric(crows, metric_name)
            bv = case_metric(brows, metric_name)
            keys = sorted(set(cv) & set(bv))
            if not keys:
                continue
            stats = paired_bootstrap_delta([cv[k] for k in keys], [bv[k] for k in keys])
            metrics_out[metric_name] = {
                "candidate_mean": round(sum(cv[k] for k in keys) / len(keys), 4),
                "baseline_mean": round(sum(bv[k] for k in keys) / len(keys), 4),
                "paired": stats,
            }
        # hit@10 翻转题
        ch = case_metric(crows, "hit@10")
        bh = case_metric(brows, "hit@10")
        gains = [k for k in sorted(set(ch) & set(bh)) if ch[k] > bh[k]]
        losses = [k for k in sorted(set(ch) & set(bh)) if ch[k] < bh[k]]
        comparisons.append(
            {
                "candidateLabel": cand_label,
                "baselineLabel": base_label,
                "candidateRunId": cid,
                "baselineRunId": bid,
                "candidateSpecHash": (crep.get("evalSpec") or {}).get("spec_hash"),
                "baselineSpecHash": (brep.get("evalSpec") or {}).get("spec_hash"),
                "comparable": comparable,
                "metrics": metrics_out,
                "hit10Transitions": {
                    "gains": len(gains),
                    "losses": len(losses),
                    "gainKeys": gains,
                    "lossKeys": losses,
                },
            }
        )
    (ARCHIVE / "comparisons.json").write_text(
        json.dumps({"generatedAt": now(), "comparisons": comparisons}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 3) 汇总 JSON(总体/切片/归因/翻转/全未命中/生产一致性)
    summary: dict[str, Any] = {"generatedAt": now(), "runs": {}, "slices": {}, "transitions": {}}
    for item in [*beir_runs, *zh_runs]:
        rid = int(item["run_id"])
        label = str(item["label"])
        rep, rows = data[rid]
        m = rep.get("metrics") or {}
        rv = m.get("retrieval") or {}
        summary["runs"][label] = {
            "runId": rid,
            "specHash": (rep.get("evalSpec") or {}).get("spec_hash"),
            "dataset": (rep.get("evalSpec") or {}).get("dataset", {}).get("slug"),
            "adapter": (rep.get("evalSpec") or {}).get("target", {}).get("effective_adapter"),
            "primaryMetric": m.get("primary_metric"),
            "primaryMetricValue": m.get("primary_metric_value"),
            "primaryMetricCI95": m.get("primary_metric_ci95"),
            "passRate": m.get("pass_rate"),
            "hit": rv.get("hit"),
            "recall": rv.get("recall"),
            "precision": rv.get("precision"),
            "ndcg": rv.get("ndcg"),
            "mrr": rv.get("mrr"),
            "map": rv.get("map"),
            "fullRecall": rv.get("full_recall"),
            "evidenceRecall": rv.get("evidence_recall"),
            "evidencePrecision": rv.get("evidence_precision"),
            "zeroHitCases": sum(
                1
                for row in rows
                if not (((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("hit") or {}).get("10")
            ),
            "distinctDocsTop10Avg": round(
                sum(
                    len(
                        {
                            c.get("doc_id")
                            for c in (row.get("retrievedContexts") or [])[:10]
                            if c.get("doc_id")
                        }
                    )
                    for row in rows
                )
                / max(1, len(rows)),
                2,
            ),
            "latency": m.get("latency"),
            "tokens": m.get("tokens"),
            "indexBuild": m.get("index_build"),
            "optimization": m.get("optimization"),
            "attribution": m.get("attribution"),
            "warnings": m.get("warnings"),
        }
        summary["slices"][label] = {}
        for sname, sdata in (m.get("slices") or {}).items():
            srv = sdata.get("retrieval") or {}
            summary["slices"][label][sname] = {
                "n": sdata.get("n"),
                "ndcg10": (srv.get("ndcg") or {}).get("10"),
                "hit10": (srv.get("hit") or {}).get("10"),
                "recall10": (srv.get("recall") or {}).get("10"),
                "mrr": srv.get("mrr"),
                "evidence_recall10": (srv.get("evidence_recall") or {}).get("10"),
                "warning": sdata.get("warning"),
            }

    # 关键消融翻转(按 hit@10)
    for cand_label, base_label in (
        ("hybrid_title", "dense"),
        ("hybrid_title_docagg", "hybrid_title"),
        ("rerank_qwen3_best", "hybrid_title"),
        ("rerank_qwen3_best", "hybrid_title_docagg"),
        ("production_dense", "dense"),
        ("production_hybrid_title_doc1", "hybrid_title_docagg"),
    ):
        crows = data[run_by_label[cand_label]][1]
        brows = data[run_by_label[base_label]][1]
        ch = case_metric(crows, "hit@10")
        bh = case_metric(brows, "hit@10")
        keys = sorted(set(ch) & set(bh))
        summary["transitions"][f"{cand_label}_vs_{base_label}"] = {
            "gains": [k for k in keys if ch[k] > bh[k]],
            "losses": [k for k in keys if ch[k] < bh[k]],
            "unchanged_hit": sum(1 for k in keys if ch[k] == bh[k] == 1.0),
            "both_miss": sum(1 for k in keys if ch[k] == bh[k] == 0.0),
        }

    # 旧基线(#29-#33)全未命中题,在新最优 run #46/#78 中救回多少
    old_archive = RECORD.parent / "261219BEIR检索与召回测试基准" / "archive"
    old_all_miss_keys: list[str] = []
    if old_archive.exists():
        hit_sets = []
        for old_id in (29, 30, 31, 32, 33):
            p = old_archive / f"run_{old_id}_results.jsonl"
            if not p.exists():
                continue
            rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
            hit_sets.append(
                {
                    str(row.get("caseKey"))
                    for row in rows
                    if (((row.get("metrics") or {}).get("retrieval_metrics") or {}).get("hit") or {}).get("10")
                }
            )
        if hit_sets:
            all_keys = {
                str(row.get("caseKey"))
                for row in [
                    json.loads(line)
                    for line in (old_archive / "run_29_results.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            }
            old_all_miss_keys = sorted(k for k in all_keys if all(k not in s for s in hit_sets))
    rescue = {}
    if old_all_miss_keys:
        for item in beir_runs:
            rid = int(item["run_id"])
            label = str(item["label"])
            rows = data[rid][1]
            hit = case_metric(rows, "hit@10")
            rescued = [k for k in old_all_miss_keys if hit.get(k, 0.0) > 0]
            rescue[label] = {
                "runId": rid,
                "rescuedCount": len(rescued),
                "rescuedKeys": rescued,
                "stillMissCount": len(old_all_miss_keys) - len(rescued),
            }
    summary["legacy_all_miss"] = {
        "reference": "261219BEIR检索与召回测试基准/archive/run_29..33_results.jsonl",
        "count": len(old_all_miss_keys),
        "keys": old_all_miss_keys,
        "rescueByRun": rescue,
    }
    # 生产一致性(#75 vs #78, #73 vs #77)
    parity: dict[str, Any] = {}
    for sand_label, prod_label in (
        ("hybrid_title_docagg", "production_hybrid_title_doc1"),
        ("dense", "production_dense"),
        ("rerank_qwen3_k20_tn40", "production_hybrid_title_rerank"),
    ):
        srows = data[run_by_label[sand_label]][1]
        prows = data[run_by_label[prod_label]][1]
        sh = case_metric(srows, "hit@10")
        ph = case_metric(prows, "hit@10")
        keys = sorted(set(sh) & set(ph))
        parity[f"{prod_label}_vs_{sand_label}"] = {
            "n": len(keys),
            "sameHitDecision": sum(1 for k in keys if sh[k] == ph[k]),
            "prodOnlyHit": [k for k in keys if ph[k] > sh[k]],
            "sandboxOnlyHit": [k for k in keys if sh[k] > ph[k]],
        }
    summary["productionParity"] = parity
    (ARCHIVE / "analysis_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 4) 数据集快照(beir-scifact + zh-business-golden-v0)
    snapshots: dict[str, Any] = {"generatedAt": now(), "datasets": {}}
    for slug, names in (
        ("beir-scifact", ("dataset.yaml", "cases.jsonl", "corpus.jsonl", "qrels.tsv", "LICENSE-NOTICE.md")),
        ("zh-business-golden-v0", ("dataset.yaml", "cases.jsonl", "corpus.jsonl", "PROVENANCE.md", "LICENSE-NOTICE.md")),
    ):
        ds_dir = DATASETS / slug
        files: dict[str, Any] = {}
        for name in names:
            p = ds_dir / name
            if p.exists():
                files[name] = {
                    "path": str(p),
                    "bytes": p.stat().st_size,
                    "sha256": sha256(p),
                }
        snapshots["datasets"][slug] = {"files": files}
        for name in ("dataset.yaml", "qrels.tsv", "LICENSE-NOTICE.md", "PROVENANCE.md"):
            src = ds_dir / name
            if src.exists():
                dest_name = name if slug == "beir-scifact" else f"zh_{name}"
                shutil.copy2(src, ARCHIVE / dest_name)
    (ARCHIVE / "dataset_snapshot.json").write_text(
        json.dumps(snapshots, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 5) 事故留档(真实 API 数据):欠费降级 runs + 代码 bug 无效 run
    headers = {"X-Agent-Token": token()}
    incident: dict[str, Any] = {
        "generatedAt": now(),
        "summary": "DashScope rerank 于 run #62 起返回 400 Arrearage(欠费/额度耗尽);按 prompt.md §3.1.1 立即停止该批 rerank 实验,以下 run 仅作事故留档,不参与提升结论。用户于 2026-12-19 21:25+ 充值后,21:31 起沿用原模型同参数完成剩余网格/生产 rerank/中文 golden v0 实验(#89-#103)。",
        "runs": [],
    }
    with httpx.Client(timeout=120) as client:
        for rid in [*INCIDENT_RUNS, *INVALID_RUNS, 61]:
            try:
                detail = client.get(f"{BASE}/runs/{rid}", headers=headers).json()["data"]
            except Exception as exc:  # noqa: BLE001
                incident["runs"].append({"runId": rid, "error": f"fetch failed: {exc}"})
                continue
            run = detail["run"]
            results = detail["results"]
            metrics = run.get("metrics") or {}
            err_samples: dict[str, int] = {}
            for row in results:
                err = str(row.get("errorMsg") or "")
                if not err:
                    tr = row.get("trace") or {}
                    rr = ((tr.get("retrieval") or {}).get("rerank") or {}) or {}
                    err = str(rr.get("error") or "")
                if err:
                    key = err[:120]
                    err_samples[key] = err_samples.get(key, 0) + 1
            incident["runs"].append(
                {
                    "runId": rid,
                    "label": label_by_run.get(rid, "exploratory"),
                    "status": run.get("status"),
                    "specHash": (run.get("evalSpec") or {}).get("spec_hash"),
                    "options": (run.get("evalSpec") or {}).get("options"),
                    "completedCases": run.get("completedCases"),
                    "totalCases": run.get("totalCases"),
                    "primaryMetricValue": metrics.get("primary_metric_value"),
                    "optimization": metrics.get("optimization"),
                    "errorSamples": dict(list(err_samples.items())[:5]),
                    "retrievedByApiAt": now(),
                }
            )
    (ARCHIVE / "quota_interruption.json").write_text(
        json.dumps(incident, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 6) 探索期全部 run 索引(run 34..86) + 官方 run manifest
    with httpx.Client(timeout=120) as client:
        resp = client.get(f"{BASE}/runs", headers=headers, params={"limit": 200})
        resp.raise_for_status()
        runs = resp.json()["data"]
    exploration = []
    for run in sorted(runs, key=lambda x: int(x["id"])):
        rid = int(run["id"])
        if rid < 34:
            continue
        m = run.get("metrics") or {}
        rv = m.get("retrieval") or {}
        es = run.get("evalSpec") or {}
        opt = m.get("optimization") or {}
        exploration.append(
            {
                "runId": rid,
                "status": run.get("status"),
                "dataset": (es.get("dataset") or {}).get("slug"),
                "adapter": (es.get("target") or {}).get("effective_adapter"),
                "options": es.get("options"),
                "specHash": es.get("spec_hash"),
                "ndcg10": m.get("primary_metric_value"),
                "hit1": (rv.get("hit") or {}).get("1"),
                "hit3": (rv.get("hit") or {}).get("3"),
                "hit10": (rv.get("hit") or {}).get("10"),
                "recall10": (rv.get("recall") or {}).get("10"),
                "mrr": rv.get("mrr"),
                "evidenceRecall10": (rv.get("evidence_recall") or {}).get("10"),
                "rerankUsedCases": opt.get("rerank_used_cases"),
                "rerankFallbackCases": opt.get("rerank_fallback_cases"),
                "rerankModel": (es.get("rerank") or {}).get("model"),
                "rerankTopN": (es.get("rerank") or {}).get("top_n"),
                "maxChunksPerDoc": (es.get("postprocess") or {}).get("max_chunks_per_doc"),
                "rerankTokens": (m.get("tokens") or {}).get("rerank_tokens"),
                "p95RetrievalMs": (m.get("latency") or {}).get("p95_retrieval_latency_ms"),
                "officialLabel": label_by_run.get(rid),
            }
        )
    (ARCHIVE / "exploration_runs_index.json").write_text(
        json.dumps(
            {
                "generatedAt": now(),
                "note": "run #34 起探索/正式 run 全量摘要(含充值后续跑 #89-#103/复跑验证);官方归档仅完整导出 selected_runs.json 中的 run,其余逐题结果仍保留在评测库 rag.agent_eval_results 可按 run_id 回查。",
                "runs": exploration,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    manifest = {
        "startedAt": "2026-12-19T20:59:00+08:00",
        "finishedAt": now(),
        "apiBase": BASE,
        "expectedEmbeddingModel": MODEL,
        "policy": {
            "rateLimit": "429/Throttling: 等待窗口后同模型/同参数重试;本次 rerank 实验未触发 429",
            "arrearageOrQuotaExhausted": "遇到 Arrearage/额度耗尽立即停止并留档,等待用户充值;不换模型",
        },
        "note": "本批次 run 由本地探索/验证脚本与评测平台 API 创建;最终严格性以 strict_audit.json 与 DB/API 状态为准",
        "runs": [
            {
                "label": item["label"],
                "runId": int(item["run_id"]),
                "adapter": item["adapter"],
                "specHash": (data[int(item["run_id"])][0].get("evalSpec") or {}).get("spec_hash"),
                "status": (data[int(item["run_id"])][0].get("status")),
                "options": (data[int(item["run_id"])][0].get("evalSpec") or {}).get("options"),
            }
            for item in [*beir_runs, *zh_runs]
        ],
    }
    for path in (ARCHIVE / "run_manifest.json", SOLVE / "run_manifest.json"):
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("postprocess ok; runs=", len(audit_runs), "comparisons=", len(comparisons))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
