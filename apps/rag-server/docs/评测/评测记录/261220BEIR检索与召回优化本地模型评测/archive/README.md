# archive · 261220 BEIR 检索与召回优化本地模型评测

- 生成时间：2026-12-20T19:40:53+08:00
- 范围：仅 BEIR SciFact 300 题 / 5,183 docs / 12,281 v1 chunks（`splitter-v1`/`builtin-v1`，与 261219 BEIR 官方 run 同切分）；retrieval-only，无生成/裁判；不调用外部模型 API。
- 本批模型（本地）：Embedding=`qwen3-embedding:0.6b`（Ollama，1024d，Q8_0）；Rerank=`Qwen3-Reranker-0.6B`（llama.cpp `llama-server /v1/rerank`，Q8_0，权重 SHA256 见 `reference_sources.json`）。
- API 对照模型（仅引用 261219 归档数据，未在本批调用）：Embedding=`text-embedding-v4`（1024d）；Rerank=`qwen3-rerank` / `gte-rerank-v2`。
- 本地 runs：18 个（`selected_runs.json`）；本地 vs API 配对比较：20 组；严格性审计：allCompleted=True、allEmbeddingModelMatch=True、allEmbeddingDimMatch=True、allChunkerParserMatch=True、allRerankProviderLocalModelMatch=True、allRerankNoFallback=True。
- 驱动脚本：`../00-测试方案与场景确认/run_local_beir.py` / `postprocess.py` / `generate_pages.py` / `finalize_archive.py`；场景清单 `../00-测试方案与场景确认/selected_runs.json`；判分与业务逻辑见 `../00-测试方案与场景确认/00-测试方案与口径.md`。
- 运行说明：2026-12-20 本机评测服务以本地模型环境变量重启（脱敏配置见 `00-测试方案与口径.md`）；正式 rerank 组实际由 rag-eval-worker 以 `EVAL_CASE_CONCURRENCY=1` 执行（本地 GPU 单流；若沿用 API 批并发 5 会因 3s 超时产生大量 fallback，导致质量失真）。注意 `evalSpec.runtime.concurrency=5`（rag-http 创建 run 的环境，非 worker 实际并发 1），属记录缺口，详见 `../评测分析/05-评测业务逻辑与生产差异.md`。本批仅更换模型服务，未启用 `splitter-v2`/中文集/生成评测。
- 安全：未归档任何 API key、`.env`、密码或用户私密数据；`reference_sources.json` 只记录路径/哈希。

## COS 原始运行时记录（2026-12-20 全字段重导出）

- 原始记录前缀（目录不匿名列举，按文件下载）：`https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/`
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/SHA256SUMS)
- 原始数据（全字段 `row_to_json`，含 `retrieved_contexts.content` 正文、`answer`、`judge_scores`、`metrics`、`trace`、`case_snapshot` 等）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/eval_runs.jsonl.gz)（Run #105–#126，22 条）· [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型评测/eval_results.jsonl.gz)（6,600 条，gzip -dc 解压，约 34.2 MB）
- 校验结论：22 run / 6,600 条与源库一致；6,600 条均含非空 `retrieved_contexts.content`；上传后逐文件公网 GET + SHA256 校验一致。官方 18 run 为 #105–#111/#114–#124；#112/#113 排除 run 与 #125/#126 演示 run 保留在全字段包中但不计入官方统计。
- 与仓库 `archive/` 的关系：本目录（仓库）为精简归档与索引（含 report/results 元数据、审计、配对、日志、媒体说明）；全字段原始记录以 COS 同名目录为准，解压/字段细节见 COS `README.md` 与 `manifest.json`。

## 文件说明

| 文件 | 说明 |
|---|---|
| `runs_index.json` | 导出 run 索引（runId/specHash/evalSpec 关键字段/文件名） |
| `run_<id>_report.json` | 原始 run 级报告（eval_spec、metrics、延迟/Token/索引/优化统计） |
| `run_<id>_results.jsonl` | 原始逐题精简结果（case/slices/metrics/trace/retrievedContexts 元数据） |
| `strict_audit.json` | 本地模型统一性/配置/rerank fallback/逐 run 审计 |
| `comparisons.json` | 本地 vs API 同题配对 Bootstrap 对比（20 组，含配置差异/hit10 翻转/逐题 ndcg 变化） |
| `analysis_summary.json` | 本地与 API 对照全部 run 指标、延迟、Token、缓存、切片汇总 |
| `gap_overview.json` | 历史派生文件：含分组质量均值与配置一致性校验；**分组均值因各组检索配置不同不具可解释性，已废弃，不作为结论**；逐对结果以 `comparisons.json` 与总览 5.1/5.2 为准 |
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

## 全部归档文件清单

| 文件 | bytes |
|---|---:|
| `README.md` | 8706 |
| `SHA256SUMS` | 4918 |
| `aborted_runs.json` | 993 |
| `analysis_summary.json` | 366179 |
| `comparisons.json` | 218290 |
| `dataset_snapshot.json` | 1082 |
| `evidence_chain_audit.json` | 59063362 |
| `extra_demo_runs.json` | 653 |
| `gap_overview.json` | 29210 |
| `local_model_latency_benchmark.json` | 3151 |
| `local_rerank_cache_summary.json` | 107 |
| `local_rerank_gain.json` | 7631 |
| `logs/local_dense.stdout.log` | 1477 |
| `logs/rag-eval-worker-local.log` | 7083 |
| `logs/rag-http-local.log` | 62247 |
| `logs/rag-worker-local.log` | 13228 |
| `logs/run_all.stdout.log` | 15396 |
| `logs/run_local_beir.log` | 17414 |
| `reference_sources.json` | 11001 |
| `run_105_report.json` | 33025 |
| `run_105_results.jsonl` | 4491605 |
| `run_106_report.json` | 33103 |
| `run_106_results.jsonl` | 4501605 |
| `run_107_report.json` | 33113 |
| `run_107_results.jsonl` | 5191013 |
| `run_108_report.json` | 33194 |
| `run_108_results.jsonl` | 5148097 |
| `run_109_report.json` | 33277 |
| `run_109_results.jsonl` | 5511451 |
| `run_110_report.json` | 32664 |
| `run_110_results.jsonl` | 4574864 |
| `run_111_report.json` | 33510 |
| `run_111_results.jsonl` | 5180461 |
| `run_114_report.json` | 34968 |
| `run_114_results.jsonl` | 5587165 |
| `run_115_report.json` | 34896 |
| `run_115_results.jsonl` | 5316645 |
| `run_116_report.json` | 34793 |
| `run_116_results.jsonl` | 5362374 |
| `run_117_report.json` | 34896 |
| `run_117_results.jsonl` | 5316643 |
| `run_118_report.json` | 34774 |
| `run_118_results.jsonl` | 4968468 |
| `run_119_report.json` | 34898 |
| `run_119_results.jsonl` | 5362545 |
| `run_120_report.json` | 34906 |
| `run_120_results.jsonl` | 5406563 |
| `run_121_report.json` | 34888 |
| `run_121_results.jsonl` | 5407846 |
| `run_122_report.json` | 34805 |
| `run_122_results.jsonl` | 5365495 |
| `run_123_report.json` | 34866 |
| `run_123_results.jsonl` | 5353035 |
| `run_124_report.json` | 34201 |
| `run_124_results.jsonl` | 5245884 |
| `run_manifest.json` | 38734 |
| `runs_index.json` | 51695 |
| `strict_audit.json` | 18717 |

```bash
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型评测/archive"
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```

> 说明：本批本地 rerank 服务内置按 `(base_url, model, query, doc_text)` 的进程内确定性分数缓存，跨 run 复用相同 query/doc 时会跳过重复模型计算；trace 的 `cache_hits/computed_docs` 记录真实缓存命中，质量打分与全量调用一致，但延迟/token 的跨 run 对比须区分冷请求与缓存命中（详见 [评测分析 04-延迟成本与本地资源配置分析](../评测分析/04-延迟成本与本地资源配置分析.md)）。
