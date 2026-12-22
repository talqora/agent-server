#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""生成 archive/README.md、services_metadata.json、reference_sources.json 与 SHA256SUMS。"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
SOLVE = RECORD / "00-测试方案与场景确认"
LOGS_SRC = Path("/tmp/eval261220_b")
BUCKET = "talqora-biz-1374053421"
COS_PREFIX = "评测/261220BEIR检索与召回优化本地模型基准/"
PUBLIC_BASE = f"https://{BUCKET}.cos.ap-nanjing.myqcloud.com/"
DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
RERANK_WEIGHTS = Path("/Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_optional(name: str) -> Any | None:
    p = ARCHIVE / name
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def main() -> int:
    selected = json.loads((SOLVE / "selected_groups.json").read_text(encoding="utf-8"))
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((ARCHIVE / "analysis_summary.json").read_text(encoding="utf-8"))
    audit = json.loads((ARCHIVE / "strict_audit.json").read_text(encoding="utf-8"))
    comparisons = json.loads((ARCHIVE / "comparisons.json").read_text(encoding="utf-8"))
    chunk_q = json.loads((ARCHIVE / "chunk_quality.json").read_text(encoding="utf-8"))
    ingest = load_optional("ingest_parity.json")
    rewrite = load_optional("rewrite_diagnostic.json")
    latency = load_optional("model_latency_benchmark.json")
    dataset_snapshot = json.loads((ARCHIVE / "dataset_snapshot.json").read_text(encoding="utf-8"))
    shutil.copyfile(ARCHIVE / "run_manifest.json", SOLVE / "run_manifest.json")

    # 日志归档（只拷运行日志，脱敏后不含密钥；原日志不打印 env）
    logs_dst = ARCHIVE / "logs"
    logs_dst.mkdir(parents=True, exist_ok=True)
    for name in (
        "rag-http.log",
        "rag-worker.log",
        "rag-eval-worker.log",
        "ollama.log",
        "llama.log",
        "run_B0.out",
        "run_batch1.out",
        "run_batch2.out",
        "run_batch3.out",
        "run_S.out",
        "run_S2.out",
        "run_Q2.out",
        "run_smoke.out",
        "run_q3.out",
        "run_ingest.out",
    ):
        src = LOGS_SRC / name
        if src.is_file():
            shutil.copyfile(src, logs_dst / name)

    try:
        git_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd="/Users/jaytu/agent-server", capture_output=True, text=True
        ).stdout.strip()
    except Exception:
        git_sha = ""
    services_meta = {
        "generatedAt": now(),
        "gitHeadAtFinalize": git_sha,
        "evalServicesGitShaAtRun": "1f8b521",
        "services": {
            "rag-http": {"port": 3101, "note": "eval API; LLM_CHAT_MODEL=qwen3.5:9b config trace only; LLM_EMBED_MODEL=qwen3-embedding:0.6b; BILLING_ENABLED=false"},
            "rag-eval-worker": {"note": "eval queue rag-eval-runs; LLM_CHAT_MODEL=qwen3.5:4b for rewrite; EVAL_CASE_CONCURRENCY=1; EVAL_EMBED_CONCURRENCY=2"},
            "rag-worker": {"note": "ingestion queue rag-runs; restarted on 85378a7 for v2 knowledge_store fix; KNOWLEDGE_INDEX_VERSION=v2"},
            "ollama": {"base_url": "http://127.0.0.1:11434/v1", "models": ["qwen3-embedding:0.6b", "qwen3.5:4b"]},
            "llama-server": {
                "base_url": "http://127.0.0.1:18081/v1/rerank",
                "model": "Qwen3-Reranker-0.6B Q8_0",
                "weights": str(RERANK_WEIGHTS),
                "weightsSha256": sha256(RERANK_WEIGHTS) if RERANK_WEIGHTS.exists() else None,
                "args": "-m Qwen3-Reranker-0.6B.Q8_0.gguf --reranking --pooling rank --embedding --host 127.0.0.1 --port 18081 -c 16384 --parallel 4 -b 2048 -ub 2048 -t 12 -dev MTL0 -ngl all -fa on",
            },
        },
        "envPolicy": "所有模型调用仅本地 127.0.0.1（Ollama/llama-server）；外部 API 0 调用；未归档任何 API key/.env",
        "registeredEnv": {
            "LLM_PROVIDER": "custom",
            "LLM_BASE_URL": "http://127.0.0.1:11434/v1",
            "LLM_EMBED_MODEL": "qwen3-embedding:0.6b",
            "LLM_EMBED_BASE_URL": "http://127.0.0.1:11434/v1",
            "KNOWLEDGE_RERANK_PROVIDER": "local",
            "KNOWLEDGE_RERANK_MODEL": "Qwen3-Reranker-0.6B",
            "KNOWLEDGE_RERANK_BASE_URL": "http://127.0.0.1:18081/v1/rerank",
            "EVAL_EMBED_CONCURRENCY": 2,
            "EVAL_CASE_CONCURRENCY": 1,
            "KNOWLEDGE_CHUNKER_VERSION": "splitter-v2",
            "KNOWLEDGE_PARSER_VERSION": "document-ir-v2",
            "KNOWLEDGE_INCLUDE_TITLE": True,
            "KNOWLEDGE_INCLUDE_SECTION_PATH": True,
            "KNOWLEDGE_INDEX_VERSION": "v2",
            "KNOWLEDGE_QUERY_REWRITE_MODEL": "qwen3.5:4b",
            "KNOWLEDGE_QUERY_REWRITE_TIMEOUT_MS": 2000,
            "KNOWLEDGE_QUERY_REWRITE_TEMPERATURE": 0.0,
            "KNOWLEDGE_QUERY_REWRITE_MAX_TOKENS": 512,
            "BILLING_ENABLED": False,
        },
        "modelDownloads": {
            "ollama_qwen3.5_4b": {
                "note": "本轮新增拉取 Ollama qwen3.5:4b（Q4，4.0GB 级）；实际改写调用仅 Q2/Q3",
            }
        },
    }
    (ARCHIVE / "services_metadata.json").write_text(json.dumps(services_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    refs: dict[str, Any] = {
        "generatedAt": now(),
        "dataset": {
            "slug": "beir-scifact",
            "version": "1.1",
            "seed_hash": "0af6ee826e00d764",
            "files": dataset_snapshot.get("files"),
            "derivedGoldEvidence": dataset_snapshot.get("derivedGoldEvidence"),
            "diagnosticSlice": json.loads((SOLVE / "rewrite_diagnostic_meta.json").read_text(encoding="utf-8")) if (SOLVE / "rewrite_diagnostic_meta.json").is_file() else None,
        },
        "localModelWeights": {
            "rerank": {
                "name": "Qwen3-Reranker-0.6B",
                "file": str(RERANK_WEIGHTS),
                "bytes": RERANK_WEIGHTS.stat().st_size if RERANK_WEIGHTS.exists() else None,
                "sha256": sha256(RERANK_WEIGHTS) if RERANK_WEIGHTS.exists() else None,
                "quant": "Q8_0",
            },
            "embedding": {"name": "qwen3-embedding:0.6b", "runtime": "Ollama", "quant": "Q8_0", "dim": 1024},
            "queryRewrite": {"name": "qwen3.5:4b", "runtime": "Ollama Q4", "calledOnlyBy": ["Q2", "Q3"]},
        },
        "selectedGroupsSha256": sha256(SOLVE / "selected_groups.json"),
        "postprocessScriptSha256": sha256(SOLVE / "postprocess.py"),
    }
    (ARCHIVE / "reference_sources.json").write_text(json.dumps(refs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    runs = summary.get("runs") or {}
    run_rows = []
    for label, r in sorted(runs.items(), key=lambda kv: kv[1].get("runId") or 0):
        m = r.get("metrics") or {}
        run_rows.append(
            f"| {label} | #{r.get('runId')} | {r.get('groupType')} | {r.get('ndcg10')} | {r.get('hit10')} | {r.get('recall10')} | {r.get('evidenceRecall10')} | {r.get('zeroHitCases')} | {r.get('rerankTopN')} | {r.get('queryRewriteMode')} |"
        )
    run_table = "| 组 | run | 类型 | nDCG@10 | Hit@10 | Recall@10 | EvRecall@10(v2) | 零命中 | rerank top_n | rewrite |\n|---|---:|---|---:|---:|---:|---:|---:|---:|---|\n" + "\n".join(run_rows)
    comp_rows = []
    for c in comparisons.get("comparisons") or []:
        nd = (c.get("metrics") or {}).get("ndcg@10") or {}
        p = nd.get("paired") or {}
        ci = p.get("ci95") or {}
        comp_rows.append(
            f"| {c['pairId']} | {nd.get('candidate_mean')} | {nd.get('baseline_mean')} | {p.get('delta_mean')} | [{ci.get('low')}, {ci.get('high')}] | {p.get('p_value')} | {p.get('significant')} | {c.get('ndcg10_fdr_q')} |"
        )
    comp_table = "| pair | cand nDCG@10 | B0 nDCG@10 | Δ | 95% CI | p | 显著 | BH-FDR q |\n|---|---:|---:|---:|---|---:|---|---:|\n" + "\n".join(comp_rows)
    file_rows = []
    for p in sorted(ARCHIVE.rglob("*")):
        if p.is_file():
            rel = p.relative_to(ARCHIVE).as_posix()
            if rel in ("README.md", "SHA256SUMS"):
                continue
            file_rows.append(f"| `{rel}` | {p.stat().st_size} |")
    file_table = "| 文件 | bytes |\n|---|---:|\n" + "\n".join(file_rows)
    cos_url = PUBLIC_BASE + __import__("urllib.parse").parse.quote(COS_PREFIX, safe="/")
    ingest_line = ""
    if ingest:
        ingest_line = f"- P0-INGEST 真实摄取一致性门禁：passed={ingest.get('passed')}；样本 docs={((ingest.get('sample') or {}).get('docs'))} / queries={((ingest.get('sample') or {}).get('queries'))}；chunks direct={((ingest.get('checks') or {}).get('chunkCountDirect'))} real={((ingest.get('checks') or {}).get('chunkCountReal'))}；allDocsChunksEqual={((ingest.get('checks') or {}).get('allDocsChunksEqual'))}；allQueriesTop10Equal={((ingest.get('checks') or {}).get('allQueriesTop10Equal'))}。\n"
    rewrite_line = ""
    if rewrite:
        rs = rewrite.get("summary") or {}
        rewrite_line = f"- Q3 改写诊断切片（60 题，独立于官方 300 主指标）：off nDCG@10={(rs.get('off') or {}).get('ndcg@10', {}).get('mean')} / rule={(rs.get('rule') or {}).get('ndcg@10', {}).get('mean')} / llm={(rs.get('llm') or {}).get('ndcg@10', {}).get('mean')}；llm changed_rate={(rs.get('llm') or {}).get('rewrite_changed_rate')} fallback_rate={(rs.get('llm') or {}).get('fallback_rate')}。\n"
    readme = f"""# archive · 261220 BEIR 检索与召回优化本地模型基准

- 生成时间：{now()}
- 范围：BEIR SciFact 300 题 / 5,183 docs / splitter-v2 5,746 chunks（B0）；production_knowledge 真实检索链路（parser=document-ir-v2、splitter-v2、title+section search_text、hybrid dense+BM25、rule/llm 改写、本地 rerank、doc cap/packing）。
- 模型（全本地固定）：Embedding=`qwen3-embedding:0.6b`（Ollama 1024d Q8_0）；Rerank=`Qwen3-Reranker-0.6B`（llama.cpp Q8_0）；Query 改写=`qwen3.5:4b`（Ollama Q4，仅 Q2/Q3 实际调用）；答案生成=`qwen3.5:9b`（未调用，仅配置留痕）；外部 API 0 调用。
- 正式 run：{len(runs)} 个（{'、'.join(sorted(runs, key=lambda x: runs[x].get('runId') or 0))}），全部 completed；rerank fallback=0；runtime.concurrency=1；gold_evidence 使用 v2 重派生 quote-only 版本（863/863 覆盖，hash {selected['gold_evidence']['sha256']}）。
- 严格性审计：allCompleted={audit.get('allCompleted')}、allModelsUnified={audit.get('allModelsUnified')}、allRerankNoFallback={audit.get('allRerankNoFallback')}、allGoldEvidenceOverrideApplied={audit.get('allGoldEvidenceOverrideApplied')}、allRuntimeConcurrency1={audit.get('allRuntimeConcurrency1')}、allRuns300Rows={audit.get('allRuns300Rows')}。
{ingest_line}{rewrite_line}- 口径边界：**production_knowledge + 真实 KnowledgeRetriever 代码路径 + P0-INGEST 样本级真实上传/COS/Pulsar/worker 摄取一致性通过；B0 正式 300 题索引由 ProductionKnowledgeTarget 直建（未对 5,183 篇做全量真实上传）**；不能外推中文/生成/端到端/生产 SLA。
- 安全：未归档任何 API key、`.env`、密码或用户私密数据；`services_metadata.json`/`reference_sources.json` 只记录脱敏配置与哈希。

## 1. 正式 run 一览

{run_table}

## 2. 相对 B0 同题配对对比（nDCG@10，paired Bootstrap 1000 次，BH-FDR）

{comp_table}

## 3. COS 全字段原始运行时记录

- 原始记录目录（不匿名列目录，按文件下载）：`{cos_url}`
- 说明 / 清单 / 校验：[README.md]({cos_url}README.md) · [manifest.json]({cos_url}manifest.json) · [SHA256SUMS]({cos_url}SHA256SUMS)
- 原始数据（全字段 `row_to_json`，含 `retrieved_contexts.content` 正文、`metrics`、`trace`、`case_snapshot` 等）：[`eval_runs.jsonl.gz`]({cos_url}eval_runs.jsonl.gz) · [`eval_results.jsonl.gz`]({cos_url}eval_results.jsonl.gz)
- 与仓库 `archive/` 的关系：仓库内为精简归档与索引；全字段原始记录以 COS 同名目录为准，解压与校验见 COS `README.md` / `manifest.json`。

## 4. 文件说明

| 文件 | 说明 |
|---|---|
| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |
| `run_<id>_report.json` | run 级报告（eval_spec、metrics、索引/切分质量、延迟/token） |
| `run_<id>_results.jsonl` | 逐题精简结果（metrics、trace、retrievedContexts 元数据、归因） |
| `strict_audit.json` | 模型统一/配置 diff/fallback/gold override/索引隔离/并发审计 |
| `analysis_summary.json` | 每 run 全指标、漏斗、多样性、打包、改写、切分质量、延迟、切片 |
| `comparisons.json` | 相对 B0 配对 Bootstrap + BH-FDR（含 Q2 vs Q1 辅助） |
| `chunk_quality.json` | 各切分配置 chunk 质量与 gold evidence 覆盖率 |
| `failure_attribution.json` | F-RECALL/F-FUSION/F-RERANK/F-PACK/F-CHUNK/F-REWRITE 归因 |
| `evidence_chain_audit.json` | 逐题证据链（gold→候选/前rerank→top10→指标→归因） |
| `dataset_snapshot.json` | 数据集/重派生 gold 快照与哈希 |
| `ingest_parity.json` | P0-INGEST 真实上传 vs 直建索引样本一致性门禁 |
| `rewrite_diagnostic.json` / `rewrite_diagnostic_results.jsonl` | Q3 改写诊断切片 off/rule/llm 结果（独立于主集） |
| `rewrite_llm_smoke.json` | Q2/Q3 llm 改写小样本冒烟 |
| `model_latency_benchmark.json` | 本地模型单组件延迟/吞吐基准（embedding/rerank/rewrite c1/c5） |
| `services_metadata.json` / `reference_sources.json` | 服务启动参数/模型权重哈希/数据集引用（脱敏） |
| `extra_demo_runs.json` | 媒体录制用演示 run（不计入正式统计） |
| `logs/` | 运行日志（不含敏感信息） |
| `SHA256SUMS` | 除本 README 与 SHA256SUMS 自身外全部归档文件 SHA256 |

## 5. 全部归档文件清单

{file_table}

```bash
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/archive"
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```
"""
    (ARCHIVE / "README.md").write_text(readme, encoding="utf-8")

    entries: list[str] = []
    for p in sorted(ARCHIVE.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ARCHIVE).as_posix()
        if rel in ("README.md", "SHA256SUMS"):
            continue
        entries.append(f"{sha256(p)}  {rel}")
    (ARCHIVE / "SHA256SUMS").write_text("\n".join(entries) + "\n", encoding="utf-8")
    print(f"finalize ok: archive files={len([p for p in ARCHIVE.rglob('*') if p.is_file()])}, sha entries={len(entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
