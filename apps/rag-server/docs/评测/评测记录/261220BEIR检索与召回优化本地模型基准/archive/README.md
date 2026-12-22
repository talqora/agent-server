# archive · 261220 BEIR 检索与召回优化本地模型基准

- 生成时间：2026-12-20T22:30:35+08:00
- 范围：BEIR SciFact 300 题 / 5,183 docs / splitter-v2 5,746 chunks（B0）；production_knowledge 真实检索链路（parser=document-ir-v2、splitter-v2、title+section search_text、hybrid dense+BM25、rule/llm 改写、本地 rerank、doc cap/packing）。
- 模型（全本地固定）：Embedding=`qwen3-embedding:0.6b`（Ollama 1024d Q8_0）；Rerank=`Qwen3-Reranker-0.6B`（llama.cpp Q8_0）；Query 改写=`qwen3.5:4b`（Ollama Q4，仅 Q2/Q3 实际调用）；答案生成=`qwen3.5:9b`（未调用，仅配置留痕）；外部 API 0 调用。
- 正式 run：14 个（B0、Q1、R1、R3、R4、R5、C1、C2、C3、S1、S2、S3、S4、Q2），全部 completed；rerank fallback=0；runtime.concurrency=1；gold_evidence 使用 v2 重派生 quote-only 版本（863/863 覆盖，hash 5575dc17eb95bc864b6b438d5ade0d1c3d3b59d449b4b43a2a78351ff4d15380）。
- 严格性审计：allCompleted=True、allModelsUnified=True、allRerankNoFallback=True、allGoldEvidenceOverrideApplied=True、allRuntimeConcurrency1=True、allRuns300Rows=True。
- P0-INGEST 真实摄取一致性门禁：passed=True；样本 docs=40 / queries=20；chunks direct=48 real=48；allDocsChunksEqual=True；allQueriesTop10Equal=True。
- Q3 改写诊断切片（60 题，独立于官方 300 主指标）：off nDCG@10=0.692 / rule=0.7333 / llm=0.7186；llm changed_rate=0.95 fallback_rate=0.15。
- 口径边界：**production_knowledge + 真实 KnowledgeRetriever 代码路径 + P0-INGEST 样本级真实上传/COS/Pulsar/worker 摄取一致性通过；B0 正式 300 题索引由 ProductionKnowledgeTarget 直建（未对 5,183 篇做全量真实上传）**；不能外推中文/生成/端到端/生产 SLA。
- 安全：未归档任何 API key、`.env`、密码或用户私密数据；`services_metadata.json`/`reference_sources.json` 只记录脱敏配置与哈希。

## 1. 正式 run 一览

| 组 | run | 类型 | nDCG@10 | Hit@10 | Recall@10 | EvRecall@10(v2) | 零命中 | rerank top_n | rewrite |
|---|---:|---|---:|---:|---:|---:|---:|---:|---|
| B0 | #127 | baseline | 0.771 | 0.9033 | 0.8977 | 0.7961 | 29 | 40 | rule |
| Q1 | #128 | query_rewrite | 0.7744 | 0.91 | 0.9032 | 0.8018 | 27 | 40 | off |
| R1 | #129 | candidate_rerank | 0.7749 | 0.91 | 0.9043 | 0.8027 | 27 | 50 | rule |
| R3 | #130 | candidate_rerank | 0.7717 | 0.9033 | 0.8966 | 0.797 | 29 | 40 | rule |
| R4 | #131 | diversity | 0.773 | 0.9067 | 0.8988 | 0.8839 | 28 | 40 | rule |
| R5 | #132 | diversity | 0.773 | 0.9067 | 0.8988 | 0.8812 | 28 | 40 | rule |
| C1 | #133 | packing | 0.6908 | 0.75 | 0.7174 | 0.6297 | 75 | 40 | rule |
| C2 | #134 | packing | 0.6451 | 0.6767 | 0.6466 | 0.5628 | 97 | 40 | rule |
| C3 | #135 | diversity | 0.7666 | 0.9033 | 0.8946 | 0.7934 | 29 | 40 | rule |
| S1 | #136 | split | 0.7659 | 0.8967 | 0.8864 | 0.6421 | 31 | 40 | rule |
| S2 | #137 | split | 0.7613 | 0.8867 | 0.8766 | 0.8585 | 34 | 40 | rule |
| S3 | #138 | split | 0.7674 | 0.8967 | 0.8854 | 0.788 | 31 | 40 | rule |
| S4 | #139 | split | 0.7713 | 0.9033 | 0.8966 | 0.797 | 29 | 40 | rule |
| Q2 | #141 | query_rewrite | 0.7804 | 0.9133 | 0.9077 | 0.7977 | 26 | 40 | llm |

## 2. 相对 B0 同题配对对比（nDCG@10，paired Bootstrap 1000 次，BH-FDR）

| pair | cand nDCG@10 | B0 nDCG@10 | Δ | 95% CI | p | 显著 | BH-FDR q |
|---|---:|---:|---:|---|---:|---|---:|
| R1_vs_B0 | 0.7749 | 0.771 | 0.0039 | [-0.0036, 0.0135] | 0.4176 | False | 0.622 |
| R3_vs_B0 | 0.7717 | 0.771 | 0.0007 | [-0.0072, 0.0096] | 0.9041 | False | 0.964 |
| C3_vs_B0 | 0.7666 | 0.771 | -0.0044 | [-0.013, 0.005] | 0.3816 | False | 0.622 |
| R4_vs_B0 | 0.773 | 0.771 | 0.002 | [-0.0043, 0.0099] | 0.6783 | False | 0.8016 |
| R5_vs_B0 | 0.773 | 0.771 | 0.002 | [-0.0043, 0.0099] | 0.6783 | False | 0.8016 |
| C1_vs_B0 | 0.6908 | 0.771 | -0.0802 | [-0.1012, -0.0608] | 0.001 | True | 0.0065 |
| C2_vs_B0 | 0.6451 | 0.771 | -0.1259 | [-0.1536, -0.1016] | 0.001 | True | 0.0065 |
| Q1_vs_B0 | 0.7744 | 0.771 | 0.0034 | [-0.0023, 0.0111] | 0.4306 | False | 0.622 |
| Q2_vs_B0 | 0.7804 | 0.771 | 0.0094 | [-0.0022, 0.0216] | 0.1179 | False | 0.3832 |
| S1_vs_B0 | 0.7659 | 0.771 | -0.0051 | [-0.0162, 0.0063] | 0.3906 | False | 0.622 |
| S2_vs_B0 | 0.7613 | 0.771 | -0.0097 | [-0.0212, 0.0006] | 0.0929 | False | 0.3832 |
| S3_vs_B0 | 0.7674 | 0.771 | -0.0037 | [-0.0107, 0.0037] | 0.3467 | False | 0.622 |
| S4_vs_B0 | 0.7713 | 0.771 | 0.0003 | [-0.0063, 0.0079] | 0.964 | False | 0.964 |
| Q2_vs_Q1 | 0.7804 | 0.7744 | 0.006 | [-0.0042, 0.0159] | 0.2517 | False | None |

## 3. COS 全字段原始运行时记录

- 原始记录目录（不匿名列目录，按文件下载）：`https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/`
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/SHA256SUMS)
- 原始数据（全字段 `row_to_json`，含 `retrieved_contexts.content` 正文、`metrics`、`trace`、`case_snapshot` 等）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/eval_runs.jsonl.gz) · [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/%E8%AF%84%E6%B5%8B/261220BEIR%E6%A3%80%E7%B4%A2%E4%B8%8E%E5%8F%AC%E5%9B%9E%E4%BC%98%E5%8C%96%E6%9C%AC%E5%9C%B0%E6%A8%A1%E5%9E%8B%E5%9F%BA%E5%87%86/eval_results.jsonl.gz)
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

| 文件 | bytes |
|---|---:|
| `aborted_runs.json` | 1842 |
| `analysis_summary.json` | 246381 |
| `chunk_quality.json` | 9321 |
| `comparisons.json` | 112642 |
| `data_review.json` | 5090 |
| `dataset_snapshot.json` | 1980 |
| `evidence_chain_audit.json` | 29399140 |
| `extra_demo_runs.json` | 849 |
| `failure_attribution.json` | 11526 |
| `ingest_parity.json` | 62033 |
| `logs/llama.log` | 18438001 |
| `logs/ollama.log` | 5011115 |
| `logs/rag-eval-worker.log` | 2995 |
| `logs/rag-http.log` | 148352 |
| `logs/rag-worker.log` | 37751 |
| `logs/run_B0.out` | 2423 |
| `logs/run_Q2.out` | 3025 |
| `logs/run_S.out` | 6443 |
| `logs/run_batch1.out` | 6459 |
| `logs/run_groups.log` | 18735 |
| `logs/run_ingest.out` | 2530 |
| `logs/run_q3.out` | 3086 |
| `logs/run_smoke.out` | 680 |
| `model_latency_benchmark.json` | 3546 |
| `reference_sources.json` | 3017 |
| `representative_cases_full.json` | 572272 |
| `rewrite_diagnostic.json` | 522968 |
| `rewrite_diagnostic_results.jsonl` | 353106 |
| `rewrite_llm_smoke.json` | 12757 |
| `run_127_report.json` | 42156 |
| `run_127_results.jsonl` | 7257694 |
| `run_128_report.json` | 41636 |
| `run_128_results.jsonl` | 7198143 |
| `run_129_report.json` | 41660 |
| `run_129_results.jsonl` | 8581462 |
| `run_130_report.json` | 41652 |
| `run_130_results.jsonl` | 8574740 |
| `run_131_report.json` | 41642 |
| `run_131_results.jsonl` | 7210676 |
| `run_132_report.json` | 41642 |
| `run_132_results.jsonl` | 7211010 |
| `run_133_report.json` | 41630 |
| `run_133_results.jsonl` | 5795020 |
| `run_134_report.json` | 41694 |
| `run_134_results.jsonl` | 5682295 |
| `run_135_report.json` | 41718 |
| `run_135_results.jsonl` | 7187866 |
| `run_136_report.json` | 42142 |
| `run_136_results.jsonl` | 7183468 |
| `run_137_report.json` | 42120 |
| `run_137_results.jsonl` | 7271528 |
| `run_138_report.json` | 42100 |
| `run_138_results.jsonl` | 7249984 |
| `run_139_report.json` | 42096 |
| `run_139_results.jsonl` | 7241177 |
| `run_140_report.json` | 5968 |
| `run_140_results.jsonl` | 727990 |
| `run_141_report.json` | 42376 |
| `run_141_results.jsonl` | 7307294 |
| `run_142_report.json` | 5920 |
| `run_142_results.jsonl` | 400296 |
| `run_manifest.json` | 31442 |
| `runs_index.json` | 46210 |
| `services_metadata.json` | 2457 |
| `strict_audit.json` | 25311 |

```bash
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/archive"
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```
