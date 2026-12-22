#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""交付前独立数据/分析/文档/归档审查（prompt.md §5.4）。"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
DATE = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from rag_server.modules.evals.stats import paired_bootstrap_delta  # noqa: E402

LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{16,}|AKID[A-Za-z0-9]{16,}|S3_SECRET_KEY\s*[:=]\s*\S{16,})")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def mean(vals: list[float]) -> float:
    return sum(vals) / len(vals) if vals else 0.0


def main() -> int:
    checks: dict[str, Any] = {"generatedAt": DATE, "ok": True, "issues": []}

    def issue(msg: str) -> None:
        checks["ok"] = False
        checks["issues"].append(msg)

    # 1) JSON/JSONL 可解析与计数
    json_files = 0
    for p in sorted(ARCHIVE.rglob("*.json")):
        try:
            json.loads(p.read_text(encoding="utf-8"))
            json_files += 1
        except Exception as exc:
            issue(f"JSON 解析失败 {p}: {exc}")
    jsonl_rows: dict[str, int] = {}
    for p in sorted(ARCHIVE.glob("run_*_results.jsonl")):
        n = 0
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    json.loads(line)
                    n += 1
        except Exception as exc:
            issue(f"JSONL 解析失败 {p}: {exc}")
        jsonl_rows[p.name] = n
    checks["jsonFilesParsed"] = json_files
    checks["runResultsRows"] = jsonl_rows

    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    comparisons = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))
    runs = summary["runs"]
    official_ids = {label: int(r["runId"]) for label, r in runs.items()}

    # 2) 每个 run 300 行、独立重算核心指标与 summary/report 对照
    metric_fns = {
        "ndcg@10": lambda rm: (rm.get("ndcg") or {}).get("10"),
        "hit@10": lambda rm: 1.0 if (rm.get("hit") or {}).get("10") else 0.0,
        "recall@10": lambda rm: (rm.get("recall") or {}).get("10"),
        "evidence_recall@10": lambda rm: (rm.get("evidence_recall") or {}).get("10"),
        "mrr": lambda rm: rm.get("mrr"),
    }
    recomputed: dict[str, dict[str, Any]] = {}
    mismatches: list[dict[str, Any]] = []
    total_evidence = 0
    for label, rid in official_ids.items():
        rows = [json.loads(l) for l in (ARCHIVE / f"run_{rid}_results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(rows) != 300:
            issue(f"{label} run={rid} 结果行数 {len(rows)} != 300")
        report = json.loads((ARCHIVE / f"run_{rid}_report.json").read_text(encoding="utf-8"))
        per_metric: dict[str, float] = {}
        ev_gold_sum = 0
        for mn, fn in metric_fns.items():
            vals = [float(fn((r.get("metrics") or {}).get("retrieval_metrics") or {})) for r in rows]
            m = round(mean(vals), 4)
            per_metric[mn] = m
            reported = (runs[label]["metrics"].get(mn) or {}).get("mean")
            if reported is None or abs(float(reported) - m) > 0.00011:
                mismatches.append({"label": label, "metric": mn, "recomputed": m, "summary": reported})
            rep_val = {
                "ndcg@10": ((report["metrics"].get("retrieval") or {}).get("ndcg") or {}).get("10"),
                "hit@10": ((report["metrics"].get("retrieval") or {}).get("hit") or {}).get("10"),
                "recall@10": ((report["metrics"].get("retrieval") or {}).get("recall") or {}).get("10"),
                "evidence_recall@10": ((report["metrics"].get("retrieval") or {}).get("evidence_recall") or {}).get("10"),
                "mrr": (report["metrics"].get("retrieval") or {}).get("mrr"),
            }[mn]
            if rep_val is None or abs(float(rep_val) - m) > 0.00011:
                mismatches.append({"label": label, "metric": mn, "recomputed": m, "report": rep_val})
        for r in rows:
            ev_gold_sum += int(((r.get("metrics") or {}).get("retrieval_metrics") or {}).get("evidence_gold_count") or 0)
        total_evidence += ev_gold_sum
        recomputed[label] = {"runId": rid, "rows": len(rows), "metrics": per_metric, "evidence_gold_entries_sum": ev_gold_sum}
    checks["recomputedRunMetrics"] = recomputed
    checks["recomputeMismatches"] = mismatches
    if mismatches:
        issue(f"独立重算不一致 {len(mismatches)} 处: {mismatches[:3]}")
    checks["totalEvidenceGoldEntriesAcrossRuns"] = total_evidence
    checks["expectedEvidenceGoldEntriesPerRun"] = 863
    # 3) 配对对比独立重算（R4 vs B0 nDCG@10）
    if "R4" in runs and "B0" in runs:
        def per_case(label: str, mn: str) -> dict[str, float]:
            rid = official_ids[label]
            rows = [json.loads(l) for l in (ARCHIVE / f"run_{rid}_results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            out = {}
            for r in rows:
                rm = (r.get("metrics") or {}).get("retrieval_metrics") or {}
                if mn == "ndcg@10":
                    out[str(r["caseKey"])] = float((rm.get("ndcg") or {}).get("10") or 0)
            return out
        c, b = per_case("R4", "ndcg@10"), per_case("B0", "ndcg@10")
        keys = sorted(set(c) & set(b))
        stats = paired_bootstrap_delta([c[k] for k in keys], [b[k] for k in keys])
        comp = next((x for x in comparisons["comparisons"] if x["pairId"] == "R4_vs_B0"), None)
        comp_stats = ((comp or {}).get("metrics") or {}).get("ndcg@10", {}).get("paired")
        checks["pairedRecomputeR4vsB0"] = {"recomputed": stats, "comparisons": comp_stats}
        if not comp_stats or abs(stats["delta_mean"] - comp_stats["delta_mean"]) > 1e-6 or abs(stats["p_value"] - comp_stats["p_value"]) > 1e-6:
            issue("R4 vs B0 配对对比重算与 comparisons.json 不一致")
    # 4) strict audit flags
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    for flag in ("allCompleted", "allModelsUnified", "allRerankNoFallback", "allGoldEvidenceOverrideApplied", "allRuntimeConcurrency1", "allRuns300Rows"):
        if not audit.get(flag):
            issue(f"strict_audit.{flag} != true")
    # 5) SHA256SUMS 校验
    sha_path = ARCHIVE / "SHA256SUMS"
    bad_sha = []
    if sha_path.is_file():
        listed = set()
        for line in sha_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            want, rel = line.split("  ", 1)
            listed.add(rel)
            p = ARCHIVE / rel
            if not p.is_file():
                bad_sha.append(f"missing:{rel}")
                continue
            got = sha256(p)
            if got != want:
                bad_sha.append(f"mismatch:{rel}")
        actual = {
            p.relative_to(ARCHIVE).as_posix()
            for p in ARCHIVE.rglob("*")
            if p.is_file() and p.relative_to(ARCHIVE).as_posix() not in ("README.md", "SHA256SUMS")
        }
        for rel in actual - listed:
            bad_sha.append(f"unlisted:{rel}")
    else:
        issue("archive/SHA256SUMS 缺失")
    checks["archiveShaIssues"] = bad_sha
    if bad_sha:
        issue(f"archive SHA 校验问题: {bad_sha[:5]}")
    # 6) 文档相对链接检查
    md_files = list(RECORD.rglob("*.md"))
    broken_links: list[dict[str, str]] = []
    secret_hits: list[str] = []
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        if SECRET_RE.search(text):
            secret_hits.append(str(md.relative_to(RECORD)))
        for m in LINK_RE.finditer(text):
            target = m.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0]
            if not target:
                continue
            from urllib.parse import unquote

            resolved = (md.parent / unquote(target)).resolve()
            if not resolved.exists():
                broken_links.append({"doc": str(md.relative_to(RECORD)), "link": target})
    checks["markdownFiles"] = len(md_files)
    checks["brokenLinks"] = broken_links
    checks["secretPatternHits"] = secret_hits
    if broken_links:
        issue(f"相对链接失效 {len(broken_links)} 处: {broken_links[:5]}")
    if secret_hits:
        issue(f"文档疑似包含密钥模式: {secret_hits}")
    # 7) 日志/归档不含敏感信息
    log_hits = []
    for p in sorted((ARCHIVE / "logs").glob("*")) if (ARCHIVE / "logs").is_dir() else []:
        if p.is_file() and SECRET_RE.search(p.read_text(encoding="utf-8", errors="ignore")):
            log_hits.append(p.name)
    checks["logSecretHits"] = log_hits
    if log_hits:
        issue(f"日志疑似含密钥: {log_hits}")
    # 8) 可选：证明 Q3/ingest 文件存在
    for name in ("ingest_parity.json", "rewrite_diagnostic.json", "chunk_quality.json", "failure_attribution.json", "evidence_chain_audit.json"):
        if not (ARCHIVE / name).is_file():
            issue(f"缺少归档文件 {name}")
    if "--no-write" not in sys.argv:
        (ARCHIVE / "data_review.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": checks["ok"], "issues": checks["issues"], "recomputeMismatches": len(mismatches), "brokenLinks": len(broken_links), "shaIssues": len(bad_sha)}, ensure_ascii=False, indent=2))
    return 0 if checks["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
