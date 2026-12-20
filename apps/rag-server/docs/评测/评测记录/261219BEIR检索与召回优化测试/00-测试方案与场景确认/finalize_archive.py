#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""生成 archive/README.md 与 archive/SHA256SUMS（真实归档文件清单与哈希）。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    lines = [
        "# archive · 261219 BEIR 检索与召回优化测试（text-embedding-v4 严格统一 + 欠费事故留档 + 充值后续跑）",
        "",
        f"- 生成时间：{datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')}",
        "- 向量模型：`text-embedding-v4`（1024 维；本批次全部 run 相同，向量缓存命中同模型历史向量；未换模型）",
        "- 重排模型（仅 rerank 组实际调用）：DashScope `qwen3-rerank`（主）/`gte-rerank-v2`（对照），token 单列记录；"
        "run #62 起 DashScope 返回 `Arrearage`（欠费/额度耗尽），按 `prompt.md §3.1.1` 立即停止该批 rerank 实验并留档（详见 `quota_interruption.json`）；"
        "2026-12-19 21:31+ 用户充值后已沿用原模型/原参数完成续跑 #89–#103（rerank 网格剩余点 + 生产 rerank + 中文 golden v0 dense/hybrid/rerank）。",
        "- 冷查询延迟基准（真实 embedding API 不命中缓存 + 生产 v2 + 可选 rerank）见 `cold_query_latency.json`；结论：P95 超 ≤500ms/≤200ms 目标。",
        "- 驱动脚本：`../00-测试方案与场景确认/postprocess.py` / `generate_evidence.py` / `finalize_archive.py` / `build_query_rewrite_archive.py`；官方 run 清单见 `../00-测试方案与场景确认/selected_runs.json`。",
        "",
        "## 文件说明",
        "",
        "| 文件 | 说明 |",
        "|---|---|",
        "| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |",
        "| `run_<id>_report.json` | **原始 run 级存档**：API `data.run` 原样导出（eval_spec、metrics/report、切片、归因、延迟/token/缓存/optimization）；字段定义见下「原始实验存档说明」 |",
        "| `cold_query_latency.json` | 真实冷查询基准：生产 v2 KB38 + 真实 text-embedding-v4 API（无缓存）+ 可选 qwen3-rerank 分阶段 P50/P95 与 SLO 判定 |",
        "| `run_<id>_results.jsonl` | **原始逐题精简存档**：每行一条 case×trial（caseKey/slices/retrievedContexts 元数据/metrics/trace/attribution）；字段定义见下「原始实验存档说明」 |",
        "| `strict_audit.json` | 严格性审计（30 个官方 run：20 BEIR + 10 中文 v0，全 completed、embedding=text-embedding-v4/1024d、rerank 无 fallback；欠费/无效 run 排除说明） |",
        "| `comparisons.json` | 29 组同题配对 Bootstrap 对比（nDCG/Hit/Recall/MRR/EvidenceRecall/fullRecall 的 Δ、95% CI、p 值、hit 翻转题） |",
        "| `analysis_summary.json` | 自动汇总（总体/切片/归因/翻转/旧基线全未命中救回/生产一致性） |",
        "| `evidence_chain_audit.json` | 逐题证据链审计（问题→gold/切片→候选/查询处理/rerank/打包 trace→top10→指标/归因；含中文 golden v0） |",
        "| `quota_interruption.json` | 欠费事故留档：run #62–#68 的真实 Arrearage 错误样本与 fallback 计数、run #70 代码 bug 无效 run、run #61 干净对照 |",
        "| `exploration_runs_index.json` | run #34 起（含充值后续跑/验证 run）探索/正式 run 全量摘要（官方归档完整导出 selected_runs.json 的 run，其余逐题结果仍在评测库可按 run_id 回查） |",
        "| `query_rewrite_raw.json` | 查询理解与改写（query_processor）原始数据：30 官方 run（17 rule/13 off）6,380 行 trace 汇总、5 个唯一改写前后案例原文、3 组 off/rule 逐题对照；生成脚本 `00-测试方案与场景确认/build_query_rewrite_archive.py`；分析见 `../评测分析/09-查询理解与改写原始数据与效果分析.md` |",
        "| `dataset_snapshot.json` + `dataset.yaml`/`qrels.tsv`/`LICENSE-NOTICE.md` | BEIR SciFact 数据集快照与哈希 |",
        "| `dataset_snapshot.json` 中 zh-business-golden-v0 + `zh_dataset.yaml`/`zh_PROVENANCE.md`/`zh_LICENSE-NOTICE.md` | 中文 golden set v0 快照与哈希 |",
        f"| `run_manifest.json` | {len(cfg['beir_official_runs']) + len(cfg['zh_golden_v0_runs'])} 个官方 run 的 runId/specHash/options/status（同目录 `00-.../run_manifest.json` 副本） |",
        "| `SHA256SUMS` | 本目录全部文件 SHA256 校验清单 |",
        "",
        f"## Run 对应关系（BEIR SciFact 官方 {len(cfg['beir_official_runs'])} 组：原 11 组 + 续跑 9 组）",
        "",
        "| 标签 | Run ID | Spec Hash | 目标 | nDCG@10 | Hit@10 | 检索 P95 | Rerank 模型 | Fallback |",
        "|---|---:|---|---|---:|---:|---:|---|---:|",
    ]
    for item in cfg["beir_official_runs"]:
        label = item["label"]
        rid = int(item["run_id"])
        row = summary["runs"][label]
        audit_row = next(r for r in audit["runs"] if r["runId"] == rid)
        lines.append(
            f"| `{label}` | #{rid} | `{row['specHash']}` | {row['adapter']} | "
            f"{row['primaryMetricValue']:.4f} | {row['hit'].get('10', 0):.4f} | "
            f"{row['latency'].get('p95_retrieval_latency_ms')}ms | "
            f"{audit_row['rerankModel'] if audit_row['rerankEnabled'] else '未启用'} | "
            f"{audit_row['rerankFallbackCases']} |"
        )
    lines += [
        "",
        "## 中文 Golden Set v0（38 题，独立数据集，不与 BEIR 横比）",
        "",
        "| 标签 | Run ID | Spec Hash | 目标 | nDCG@10 | Hit@10 | 说明 |",
        "|---|---:|---|---|---:|---:|---|",
    ]
    for item in cfg["zh_golden_v0_runs"]:
        label = item["label"]
        rid = int(item["run_id"])
        row = summary["runs"][label]
        lines.append(
            f"| `{label}` | #{rid} | `{row['specHash']}` | {row['adapter']} | "
            f"{row['primaryMetricValue']:.4f} | {row['hit'].get('10', 0):.4f} | {item.get('description', '')} |"
        )
    lat_path = ARCHIVE / "cold_query_latency.json"
    if lat_path.exists():
        cold = json.loads(lat_path.read_text(encoding="utf-8"))
        lines += [
            "",
            "## 冷查询延迟基准（真实 embedding API，不命中缓存；生产 v2 KB38）",
            "",
            "| 场景 | n | total P50 ms | total P95 ms | embed P95 | search P95 | rerank P95 | 对 ≤500ms 目标 |",
            "|---|---:|---:|---:|---:|---:|---:|---|",
        ]
        for key, sc in (cold.get("scenarios") or {}).items():
            t = sc.get("total_ms") or {}
            verdict = "≤500ms" if float(t.get("p95") or 0) <= 500 else "超 500ms"
            lines.append(
                f"| `{key}` | {sc.get('ok')}/{sc.get('n')} | {t.get('p50')} | {t.get('p95')} | "
                f"{(sc.get('embed') or {}).get('p95')} | {(sc.get('search') or {}).get('p95')} | "
                f"{(sc.get('rerank') or {}).get('p95')} | {verdict} |"
            )
    fields_md = SOLVE / "archive_fields.md"
    if fields_md.exists():
        lines += ["", fields_md.read_text(encoding="utf-8").rstrip()]
    lines += [
        "",
        "> 本目录由 `tools/export_eval_runs.py` + `00-测试方案与场景确认/postprocess.py` + `generate_evidence.py` 从真实评测库/API 与归档逐题 JSONL 生成；未手工改写指标数字。",
        "> 严格性：官方 30 个 run（20 BEIR + 10 中文 v0）全部 completed、embedding=text-embedding-v4/1024d、rerank fallback=0；所有指标由评测平台原始计算并归档。",
        "",
    ]
    (ARCHIVE / "README.md").write_text("\n".join(lines), encoding="utf-8")
    contents = []
    for p in sorted(ARCHIVE.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS":
            rel = p.relative_to(ARCHIVE).as_posix()
            contents.append(f"{sha256(p)}  {rel}")
    (ARCHIVE / "SHA256SUMS").write_text("\n".join(contents) + "\n", encoding="utf-8")
    print(f"wrote archive/README.md and SHA256SUMS ({len(contents)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
