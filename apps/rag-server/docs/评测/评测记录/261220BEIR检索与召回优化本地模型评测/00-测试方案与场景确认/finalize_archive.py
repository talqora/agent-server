#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""生成 archive/README.md、reference_sources.json 与 SHA256SUMS（真实归档清单与哈希）。"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
API_ARCHIVE = RECORD.parent / "261219BEIR检索与召回优化测试" / "archive"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    selected = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    gap = json.loads((ARCHIVE / "gap_overview.json").read_text(encoding="utf-8"))

    # copy manifest to solve dir for convenience
    shutil.copyfile(ARCHIVE / "run_manifest.json", SOLVE / "run_manifest.json")

    # reference sources hashes (261219 API archive + local model weights)
    refs: dict[str, Any] = {
        "generatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "local_model_weights": {
            "embedding": {"name": "qwen3-embedding:0.6b", "runtime": "Ollama", "dim": 1024, "quant": "Q8_0"},
            "rerank": {
                "name": "Qwen3-Reranker-0.6B",
                "file": "/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf",
                "bytes": Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf").stat().st_size if Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf").exists() else None,
                "sha256": sha256(Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf")) if Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf").exists() else None,
                "quant": "Q8_0",
            },
        },
        "api_reference_runs": [],
    }
    api_ids = sorted({int(p["api_run"]) for p in selected["comparisons"]})
    for rid in api_ids:
        rep = API_ARCHIVE / f"run_{rid}_report.json"
        res = API_ARCHIVE / f"run_{rid}_results.jsonl"
        refs["api_reference_runs"].append(
            {
                "runId": rid,
                "reportPath": str(rep),
                "reportSha256": sha256(rep) if rep.exists() else None,
                "resultsPath": str(res),
                "resultsSha256": sha256(res) if res.exists() else None,
            }
        )
    (ARCHIVE / "reference_sources.json").write_text(json.dumps(refs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # SHA256SUMS over all files except README.md and SHA256SUMS itself (stable)
    entries: list[str] = []
    for p in sorted(ARCHIVE.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ARCHIVE).as_posix()
        if rel in ("README.md", "SHA256SUMS"):
            continue
        entries.append(f"{sha256(p)}  {rel}")
    (ARCHIVE / "SHA256SUMS").write_text("\n".join(entries) + "\n", encoding="utf-8")

    file_rows = []
    for p in sorted(ARCHIVE.rglob("*")):
        if p.is_file():
            rel = p.relative_to(ARCHIVE).as_posix()
            file_rows.append(f"| `{rel}` | {p.stat().st_size} |")
    file_table = "| 文件 | bytes |\n|---|---:|\n" + "\n".join(file_rows)
    readme = f"""# archive · 261220 BEIR 检索与召回优化本地模型评测

- 生成时间：{datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')}
- 范围：仅 BEIR SciFact 300 题 / 5,183 docs / 12,281 v1 chunks（`splitter-v1`/`builtin-v1`，与 261219 BEIR 官方 run 同切分）；retrieval-only，无生成/裁判；不调用外部模型 API。
- 本批模型（本地）：Embedding=`qwen3-embedding:0.6b`（Ollama，1024d，Q8_0）；Rerank=`Qwen3-Reranker-0.6B`（llama.cpp `llama-server /v1/rerank`，Q8_0，权重 SHA256 见 `reference_sources.json`）。
- API 对照模型（仅引用 261219 归档数据，未在本批调用）：Embedding=`text-embedding-v4`（1024d）；Rerank=`qwen3-rerank` / `gte-rerank-v2`。
- 本地 runs：{len(selected['local_runs'])} 个（`selected_runs.json`）；本地 vs API 配对比较：{len(selected['comparisons'])} 组；严格性审计：allCompleted={audit.get('allCompleted')}、allEmbeddingModelMatch={audit.get('allEmbeddingModelMatch')}、allEmbeddingDimMatch={audit.get('allEmbeddingDimMatch')}、allChunkerParserMatch={audit.get('allChunkerParserMatch')}、allRerankProviderLocalModelMatch={audit.get('allRerankProviderLocalModelMatch')}、allRerankNoFallback={audit.get('allRerankNoFallback')}。
- 驱动脚本：`../00-测试方案与场景确认/run_local_beir.py` / `postprocess.py` / `generate_pages.py` / `finalize_archive.py`；场景清单 `../00-测试方案与场景确认/selected_runs.json`；判分与业务逻辑见 `../00-测试方案与场景确认/00-测试方案与口径.md`。
- 运行说明：2026-12-20 本机评测服务以本地模型环境变量重启（脱敏配置见 `00-测试方案与口径.md`）；正式 rerank 组实际由 rag-eval-worker 以 `EVAL_CASE_CONCURRENCY=1` 执行（本地 GPU 单流；若沿用 API 批并发 5 会因 3s 超时产生大量 fallback，导致质量失真）。注意 `evalSpec.runtime.concurrency=5`（rag-http 创建 run 的环境，非 worker 实际并发 1），属记录缺口，详见 `../评测分析/05-评测业务逻辑与生产差异.md`。本批仅更换模型服务，未启用 `splitter-v2`/中文集/生成评测。
- 安全：未归档任何 API key、`.env`、密码或用户私密数据；`reference_sources.json` 只记录路径/哈希。

## 文件说明

| 文件 | 说明 |
|---|---|
| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |
| `run_<id>_report.json` | 原始 run 级报告（eval_spec、metrics、延迟/Token/索引/优化统计） |
| `run_<id>_results.jsonl` | 原始逐题精简结果（case/slices/metrics/trace/retrievedContexts 元数据） |
| `strict_audit.json` | 本地模型统一性/配置/rerank fallback/逐 run 审计 |
| `comparisons.json` | 本地 vs API 同题配对 Bootstrap 对比（20 组，含配置差异/hit10 翻转/逐题 ndcg 变化） |
| `analysis_summary.json` | 本地与 API 对照全部 run 指标、延迟、Token、缓存、切片汇总 |
| `gap_overview.json` | 分组质量差距（embedding-only / rerank vs qwen3 / rerank vs gte / BM25 control）与配置一致性校验 |
| `dataset_snapshot.json` | BEIR 数据集文件大小/SHA256 快照 |
| `evidence_chain_audit.json` | 本地 + API 对照逐题证据链（问题/gold → trace → top10 → 指标 → 归因） |
| `reference_sources.json` | 本地模型权重文件与 261219 API 佐证归档路径/SHA256（只读引用，未复制） |
| `local_model_latency_benchmark.json` | 本地 embedding 冷查询 / rerank 单组件直接延迟基准 + 261219 API 冷查询对照 |
| `aborted_runs.json` | 过程中中止的 #112/#113 及原因（不纳入官方 18 run；避免隐藏失败） |
| `extra_demo_runs.json` | 媒体采集中通过 monitor 页真实创建/轮询的演示 run #125/#126（不计入官方 18 run） |
| `local_rerank_gain.json` / `local_rerank_cache_summary.json` | 本地 rerank 相对本地基线的配对增益、全批 rerank 缓存/调用汇总 |
| `run_manifest.json` | 本地批次 run 创建/轮询/配置观察/耗时清单 |
| `logs/` | 本地模型服务/rag 服务/runner 运行日志（不含敏感信息） |
| `SHA256SUMS` | 除本 README 与 SHA256SUMS 自身外全部归档文件 SHA256 |

## 全部退出/归档文件清单

{file_table}

```bash
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型评测/archive"
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```

> 说明：本批本地 rerank 服务内置按 `(base_url, model, query, doc_text)` 的进程内确定性分数缓存，跨 run 复用相同 query/doc 时会跳过重复模型计算；trace 的 `cache_hits/computed_docs` 记录真实缓存命中，质量打分与全量调用一致，但延迟/token 的跨 run 对比须区分冷请求与缓存命中（详见评测分析/延迟分析）。
"""
    (ARCHIVE / "README.md").write_text(readme, encoding="utf-8")
    print(f"finalize ok: archive files={len([p for p in ARCHIVE.rglob('*') if p.is_file()])}, sha entries={len(entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
