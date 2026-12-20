# archive · 261219 BEIR SciFact 重跑（text-embedding-v4 严格统一）

- 生成时间：2026-12-19T20:08:12+08:00
- 向量模型：`text-embedding-v4`（1024 维，全部 run 一致；BM25 run 不调用 embedding）
- 驱动脚本：`../00-测试方案与场景确认/run_benchmark.py` ｜ 严格性审计：`strict_audit.json`

## COS 原始运行时记录（2026-12-20 全字段重导出）

- 原始记录目录：[COS 261219 BEIR 测试基准](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/)
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/SHA256SUMS)
- 原始数据（全字段，含 `retrieved_contexts.content` 正文）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/eval_runs.jsonl.gz)（Run 29–33，5 条）· [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回测试基准/eval_results.jsonl.gz)（1,500 条）

## 文件说明

| 文件 | 说明 |
|---|---|
| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |
| `run_<id>_report.json` | 单个 run 完整报告（eval_spec、metrics、切片、归因、引用、token/延迟/缓存） |
| `run_<id>_results.jsonl` | 单个 run 逐题精简结果（caseKey/slices/retrievedContexts/metrics/trace/attribution） |
| `comparisons.json` | 同题配对 Bootstrap 对比（10 组，Δ/95% CI/p 值/significant） |
| `analysis_summary.json` | 自动汇总（overall/slices/attribution/transitions/all_runs_miss/distinct_docs） |
| `evidence_chain_audit.json` | 逐题证据链审计（问题→gold/切片→检索 top10 与 trace→指标/归因） |
| `strict_audit.json` | 严格性审计（5 run 均 completed、embedding_model 全等于 text-embedding-v4、重试/中断记录） |
| `dataset_snapshot.json` + `dataset.yaml`/`qrels.tsv`/`LICENSE-NOTICE.md` | 数据集版本/快照与语料/用例哈希 |
| `run_manifest.json` | 驱动 manifest（payload、runId、尝试次数、最终 specHash） |
| `sandbox_snapshot/` | **沙盒代码逻辑快照**：`sandbox.py`/`cache.py` 完整副本、适配与参数片段、`run_configs.json`、`source_manifest.json`、`README.md`（沙盒切分/BM25/余弦/RRF/include_title/缓存逻辑；项目仓库代码不整仓归档，仅记录指纹） |
| `SHA256SUMS` | 本目录（含 `sandbox_snapshot/` 子目录）文件 SHA256 校验清单 |

## Run 对应关系

| 标签 | Run ID | Spec Hash | 向量模型 | 模式 | 状态 |
|---|---:|---|---|---|---|
| bm25 | 29 | c4ee037a722404bb | `text-embedding-v4` | bm25 | completed |
| dense | 30 | 941323dd39375ada | `text-embedding-v4` | dense | completed |
| hybrid | 31 | 130714fc0690107e | `text-embedding-v4` | hybrid | completed |
| production_dense | 32 | 7aeb9862af60a7a6 | `text-embedding-v4` | dense | completed |
| hybrid_title | 33 | 7461296fca7a8d90 | `text-embedding-v4` | hybrid | completed |

> 本目录由 `tools/export_eval_runs.py` + `00-测试方案与场景确认/postprocess.py` + `tools/summarize_eval_archive.py` + `generate_evidence.py` 从真实评测库/API 生成；未手工改写指标数字。
