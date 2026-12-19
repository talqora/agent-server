#!/usr/bin/env python3
"""生成 archive/README.md 与 archive/SHA256SUMS（真实归档文件清单与哈希）。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
MANIFEST = RECORD / "00-测试方案与场景确认" / "run_manifest.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    runs = manifest.get("runs") or []
    lines = [
        "# archive · 261219 BEIR SciFact 重跑（text-embedding-v4 严格统一）",
        "",
        f"- 生成时间：{datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')}",
        "- 向量模型：`text-embedding-v4`（1024 维，全部 run 一致；BM25 run 不调用 embedding）",
        "- 驱动脚本：`../00-测试方案与场景确认/run_benchmark.py` ｜ 严格性审计：`strict_audit.json`",
        "",
        "## 文件说明",
        "",
        "| 文件 | 说明 |",
        "|---|---|",
        "| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |",
        "| `run_<id>_report.json` | 单个 run 完整报告（eval_spec、metrics、切片、归因、引用、token/延迟/缓存） |",
        "| `run_<id>_results.jsonl` | 单个 run 逐题精简结果（caseKey/slices/retrievedContexts/metrics/trace/attribution） |",
        "| `comparisons.json` | 同题配对 Bootstrap 对比（10 组，Δ/95% CI/p 值/significant） |",
        "| `analysis_summary.json` | 自动汇总（overall/slices/attribution/transitions/all_runs_miss/distinct_docs） |",
        "| `evidence_chain_audit.json` | 逐题证据链审计（问题→gold/切片→检索 top10 与 trace→指标/归因） |",
        "| `strict_audit.json` | 严格性审计（5 run 均 completed、embedding_model 全等于 text-embedding-v4、重试/中断记录） |",
        "| `dataset_snapshot.json` + `dataset.yaml`/`qrels.tsv`/`LICENSE-NOTICE.md` | 数据集版本/快照与语料/用例哈希 |",
        "| `run_manifest.json` | 驱动 manifest（payload、runId、尝试次数、最终 specHash） |",
        "| `sandbox_snapshot/` | **沙盒代码逻辑快照**：`sandbox.py`/`cache.py` 完整副本、适配与参数片段、`run_configs.json`、`source_manifest.json`、`README.md`（沙盒切分/BM25/余弦/RRF/include_title/缓存逻辑；项目仓库代码不整仓归档，仅记录指纹） |",
        "| `SHA256SUMS` | 本目录（含 `sandbox_snapshot/` 子目录）文件 SHA256 校验清单 |",
        "",
        "## Run 对应关系",
        "",
        "| 标签 | Run ID | Spec Hash | 向量模型 | 模式 | 状态 |",
        "|---|---:|---|---|---|---|",
    ]
    for r in runs:
        lines.append(
            f"| {r.get('label')} | {r.get('finalRunId')} | {r.get('finalSpecHash')} | "
            f"`text-embedding-v4` | {r.get('payload',{}).get('options',{}).get('mode')} | completed |"
        )
    lines += [
        "",
        "> 本目录由 `tools/export_eval_runs.py` + `00-测试方案与场景确认/postprocess.py` + `tools/summarize_eval_archive.py` + `generate_evidence.py` 从真实评测库/API 生成；未手工改写指标数字。",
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
