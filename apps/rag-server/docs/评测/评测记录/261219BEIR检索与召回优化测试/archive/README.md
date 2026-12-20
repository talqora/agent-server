# archive · 261219 BEIR 检索与召回优化测试（text-embedding-v4 严格统一 + 欠费事故留档 + 充值后续跑）

- 生成时间：2026-12-20T15:47:03+08:00
- 向量模型：`text-embedding-v4`（1024 维；本批次全部 run 相同，向量缓存命中同模型历史向量；未换模型）
- 重排模型（仅 rerank 组实际调用）：DashScope `qwen3-rerank`（主）/`gte-rerank-v2`（对照），token 单列记录；run #62 起 DashScope 返回 `Arrearage`（欠费/额度耗尽），按 `prompt.md §3.1.1` 立即停止该批 rerank 实验并留档（详见 `quota_interruption.json`）；2026-12-19 21:31+ 用户充值后已沿用原模型/原参数完成续跑 #89–#103（rerank 网格剩余点 + 生产 rerank + 中文 golden v0 dense/hybrid/rerank）。
- 冷查询延迟基准（真实 embedding API 不命中缓存 + 生产 v2 + 可选 rerank）见 `cold_query_latency.json`；结论：P95 超 ≤500ms/≤200ms 目标。
- 驱动脚本：`../00-测试方案与场景确认/postprocess.py` / `generate_evidence.py` / `finalize_archive.py` / `build_query_rewrite_archive.py`；官方 run 清单见 `../00-测试方案与场景确认/selected_runs.json`。

## COS 原始运行时记录（2026-12-20 全字段重导出）

- 原始记录目录：[COS 261219 BEIR 优化测试](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/)
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/SHA256SUMS)
- 原始数据（全字段，含 `retrieved_contexts.content` 正文）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/eval_runs.jsonl.gz)（Run 34–104，71 条）· [`eval_results.jsonl.zst`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/eval_results.jsonl.zst)（17,632 条，zstd -19 压缩，`zstd -dc` 解压）

> 归档审查修正（2026-12-20）：`archive/runs_index.json` 原先只剩最后一批 #89–#103 的 15 条，已按 `archive/run_*_report.json` 补齐全部 30 个官方 run 并更新 `SHA256SUMS`；根因是 `tools/export_eval_runs.py` 分批导出时重写 `runs_index.json`，工具已改为按 `runId` 合并旧条目。`run_*_report.json`/`run_*_results.jsonl` 逐题原始值已与运行库逐项核对一致（30 run、6,380 条结果，0 处不一致）。

## 文件说明

| 文件 | 说明 |
|---|---|
| `runs_index.json` | 30 个官方 run 导出索引（runId/specHash/evalSpec 关键字段/文件名） |
| `run_<id>_report.json` | **原始 run 级存档**：API `data.run` 原样导出（eval_spec、metrics/report、切片、归因、延迟/token/缓存/optimization）；字段定义见下「原始实验存档说明」 |
| `cold_query_latency.json` | 真实冷查询基准：生产 v2 KB38 + 真实 text-embedding-v4 API（无缓存）+ 可选 qwen3-rerank 分阶段 P50/P95 与 SLO 判定 |
| `run_<id>_results.jsonl` | **原始逐题精简存档**：每行一条 case×trial（caseKey/slices/retrievedContexts 元数据/metrics/trace/attribution）；字段定义见下「原始实验存档说明」 |
| `strict_audit.json` | 严格性审计（30 个官方 run：20 BEIR + 10 中文 v0，全 completed、embedding=text-embedding-v4/1024d、rerank 无 fallback；欠费/无效 run 排除说明） |
| `comparisons.json` | 29 组同题配对 Bootstrap 对比（nDCG/Hit/Recall/MRR/EvidenceRecall/fullRecall 的 Δ、95% CI、p 值、hit 翻转题） |
| `analysis_summary.json` | 自动汇总（总体/切片/归因/翻转/旧基线全未命中救回/生产一致性） |
| `evidence_chain_audit.json` | 逐题证据链审计（问题→gold/切片→候选/查询处理/rerank/打包 trace→top10→指标/归因；含中文 golden v0） |
| `quota_interruption.json` | 欠费事故留档：run #62–#68 的真实 Arrearage 错误样本与 fallback 计数、run #70 代码 bug 无效 run、run #61 干净对照 |
| `exploration_runs_index.json` | run #34 起（含充值后续跑/验证 run）探索/正式 run 全量摘要（官方归档完整导出 selected_runs.json 的 run，其余逐题结果仍在评测库可按 run_id 回查） |
| `query_rewrite_raw.json` | 查询理解与改写（query_processor）原始数据：30 官方 run（17 rule/13 off）6,380 行 trace 汇总、5 个唯一改写前后案例原文、3 组 off/rule 逐题对照；生成脚本 `00-测试方案与场景确认/build_query_rewrite_archive.py`；分析见 `../评测分析/09-查询理解与改写原始数据与效果分析.md` |
| `dataset_snapshot.json` + `dataset.yaml`/`qrels.tsv`/`LICENSE-NOTICE.md` | BEIR SciFact 数据集快照与哈希 |
| `dataset_snapshot.json` 中 zh-business-golden-v0 + `zh_dataset.yaml`/`zh_PROVENANCE.md`/`zh_LICENSE-NOTICE.md` | 中文 golden set v0 快照与哈希 |
| `run_manifest.json` | 30 个官方 run 的 runId/specHash/options/status（同目录 `00-.../run_manifest.json` 副本） |
| `SHA256SUMS` | 本目录全部文件 SHA256 校验清单 |

## Run 对应关系（BEIR SciFact 官方 20 组：原 11 组 + 续跑 9 组）

| 标签 | Run ID | Spec Hash | 目标 | nDCG@10 | Hit@10 | 检索 P95 | Rerank 模型 | Fallback |
|---|---:|---|---|---:|---:|---:|---|---:|
| `bm25` | #72 | `72b0a175e7fae6e6` | sandbox_baseline | 0.6140 | 0.7633 | 15ms | 未启用 | 0 |
| `dense` | #73 | `e599abf7523855ff` | sandbox_baseline | 0.7137 | 0.8367 | 3ms | 未启用 | 0 |
| `hybrid_title` | #74 | `90662bb2de834c06` | sandbox_baseline | 0.7286 | 0.8700 | 19ms | 未启用 | 0 |
| `hybrid_title_docagg` | #75 | `f30cf4ae179674f5` | sandbox_baseline | 0.7358 | 0.8800 | 20ms | 未启用 | 0 |
| `hybrid_title_doc_rrf` | #76 | `a9a4ac58b043612b` | sandbox_baseline | 0.6997 | 0.8100 | 21ms | 未启用 | 0 |
| `rerank_qwen3_k50` | #45 | `b618e773e22c6639` | sandbox_baseline | 0.7780 | 0.9000 | 466ms | qwen3-rerank | 0 |
| `rerank_qwen3_best` | #46 | `22f812d236fc906b` | sandbox_baseline | 0.7849 | 0.9100 | 408ms | qwen3-rerank | 0 |
| `rerank_gte_k50` | #49 | `be11afc16f25bcbf` | sandbox_baseline | 0.7573 | 0.8767 | 439ms | gte-rerank-v2 | 0 |
| `rerank_qwen3_doc0` | #56 | `047ec3903ae98019` | sandbox_baseline | 0.7747 | 0.8800 | 356ms | qwen3-rerank | 0 |
| `production_dense` | #77 | `036c96c008f165ee` | production_knowledge | 0.6990 | 0.8133 | 385ms | 未启用 | 0 |
| `production_hybrid_title_doc1` | #78 | `0a2b05dcc56ae38b` | production_knowledge | 0.7346 | 0.8833 | 389ms | 未启用 | 0 |
| `rerank_qwen3_k20_tn40` | #89 | `3e133bc663baa1ec` | sandbox_baseline | 0.7865 | 0.9100 | 422ms | qwen3-rerank | 0 |
| `rerank_qwen3_k15_tn30` | #90 | `1d7fbb6fa4a273c8` | sandbox_baseline | 0.7798 | 0.8900 | 349ms | qwen3-rerank | 0 |
| `rerank_qwen3_k25_tn40` | #91 | `5daff8c686ec0e3f` | sandbox_baseline | 0.7810 | 0.9067 | 413ms | qwen3-rerank | 0 |
| `rerank_qwen3_k30_tn40` | #92 | `e3c2b0f488b292a2` | sandbox_baseline | 0.7815 | 0.9067 | 432ms | qwen3-rerank | 0 |
| `rerank_qwen3_k30_tn50` | #93 | `ff1118e8d14cbc7a` | sandbox_baseline | 0.7794 | 0.9000 | 431ms | qwen3-rerank | 0 |
| `rerank_qwen3_k20_tn40_doc0` | #94 | `3ab033024deceefd` | sandbox_baseline | 0.7739 | 0.8833 | 374ms | qwen3-rerank | 0 |
| `rerank_qwen3_k20_tn40_doc2` | #95 | `14308e4935fb4b70` | sandbox_baseline | 0.7809 | 0.8933 | 397ms | qwen3-rerank | 0 |
| `rerank_gte_k20_tn50` | #96 | `0c7f5ba2ec01217c` | sandbox_baseline | 0.7606 | 0.8833 | 391ms | gte-rerank-v2 | 0 |
| `production_hybrid_title_rerank` | #97 | `78c53e7548e49bcc` | production_knowledge | 0.7827 | 0.9133 | 700ms | qwen3-rerank | 0 |

## 中文 Golden Set v0（38 题，独立数据集，不与 BEIR 横比）

| 标签 | Run ID | Spec Hash | 目标 | nDCG@10 | Hit@10 | 说明 |
|---|---:|---|---|---:|---:|---|
| `zh_bm25_v1` | #83 | `ad5713b0bd0ca13d` | sandbox_baseline | 0.9188 | 0.9737 | 中文 golden v0(38题) BM25 基线, splitter-v1 800/100 字符 |
| `zh_bm25_v2_title` | #84 | `768f4af7fb27cedf` | sandbox_baseline | 0.8911 | 0.9737 | 中文 golden v0 BM25 + splitter-v2 结构切分 + 标题/章节路径 |
| `zh_bm25_v2_rule` | #85 | `06ddd7dd47550e7b` | sandbox_baseline | 0.8911 | 0.9737 | 同上 + 查询规范化/规则改写(rule) |
| `zh_bm25_v2_docagg` | #86 | `e811088bd57e2dd3` | sandbox_baseline | 0.8911 | 0.9737 | 同上 + 文档聚合(每文档最多 1 chunk) |
| `zh_dense_v1` | #98 | `c67f66cdbcae2f03` | sandbox_baseline | 0.9686 | 1.0000 | zh dense 基线: splitter-v1 800/100 字符 + text-embedding-v4 真实新嵌入(38题查询冷) |
| `zh_dense_v2_title` | #99 | `f6e1e6b8abcb7132` | sandbox_baseline | 0.8655 | 1.0000 | zh dense + splitter-v2 结构切分 + 标题/章节路径 |
| `zh_hybrid_v2_title` | #100 | `3639fbabd47f85ea` | sandbox_baseline | 0.9098 | 0.9737 | zh hybrid(dense+BM25) + splitter-v2 + 标题/章节 |
| `zh_hybrid_v2_rule` | #101 | `49cfc01850a3f5da` | sandbox_baseline | 0.9098 | 0.9737 | zh hybrid v2 + 查询 rule 规范化 |
| `zh_hybrid_v2_doc1` | #102 | `f1b48bf50e333927` | sandbox_baseline | 0.9192 | 1.0000 | zh hybrid v2 + 每文档最多1 chunk |
| `zh_hybrid_v2_rerank` | #103 | `8c9706077d9b0e6d` | sandbox_baseline | 0.9514 | 1.0000 | zh hybrid v2 + doc1 + qwen3-rerank top50 |

## 冷查询延迟基准（真实 embedding API，不命中缓存；生产 v2 KB38）

| 场景 | n | total P50 ms | total P95 ms | embed P95 | search P95 | rerank P95 | 对 ≤500ms 目标 |
|---|---:|---:|---:|---:|---:|---:|---|
| `hybrid_doc1_c1` | 30/30 | 400.1 | 792.1 | 403.0 | 330.0 | 0.0 | 超 500ms |
| `hybrid_doc1_c5` | 30/30 | 404.5 | 612.0 | 328.0 | 366.0 | 0.0 | 超 500ms |
| `hybrid_doc1_rerank_c1` | 20/20 | 781.2 | 999.6 | 264.0 | 364.0 | 513.0 | 超 500ms |

## 原始实验存档说明（`run_<id>_report.json` / `run_<id>_results.jsonl`）

`run_<id>_report.json` 与 `run_<id>_results.jsonl` 是原始实验结果的存档**，由 `tools/export_eval_runs.py` 从本地评测平台 API `GET /api/internal/agent-eval/runs/{run_id}` 的返回直接导出，不是手工整理的二手汇总：

| 文件 | 是否原始 | 内容与加工说明 |
|---|---|---|
| `run_<id>_report.json` | **原始** | 对应 API 返回的 `data.run`（run 级完整记录：`evalSpec`、聚合 `metrics`/`report`、状态、起止时间等）**原样 JSON 落盘**，未改字段/数值。 |
| `run_<id>_results.jsonl` | **原始（逐题精简）** | 每行对应 API `data.results` 的一条逐题×trial 结果（`metrics`/`trace`/`attribution`/`judgeScores`/`slices`/`question` 等原样保留）；唯一加工是 `retrievedContexts`/`contextsBySource` 仅保留 `{doc_id, context_id, chunk_index, title, score, rank, kb_id, source_type}` 元数据、裁掉 `content` 等大文本（原始正文仍在 PG `rag.agent_eval_results` / API 可查），不修改指标与 trace。 |
| `runs_index.json` | 派生索引 | 汇总各 run 的 runId/adapter/effectiveAdapter/isProduction/dataset/index/retrieval/文件名/时间，指向 report/results 文件。 |
| `strict_audit.json`、`comparisons.json`、`analysis_summary.json`、`evidence_chain_audit.json`、`dataset_snapshot.json`、`cold_query_latency.json`、`run_manifest.json` 等 | **派生/汇总** | 由 `postprocess.py`/`generate_evidence.py`/基准脚本从原始 report/results 计算生成（严格性审计、配对 Bootstrap、切片/归因汇总、逐题证据链、数据集快照、冷查询基准），不是原始实验记录本身；字段说明见各分析文档。 |

### 指标字段的存放层级与计算链路（nDCG@10 / Hit@10 / Recall@10 / MRR / EvRecall@10）

存档中**没有**平铺的 `"nDCG@10"`、`"Hit@10"` 这类单值字段名，也不是由 `postprocess.py` 临时算出来的；它们按“逐题指标 → run 级均值 → 后处理配对统计”三层存放：

1. **最原始可复核数据**：`run_<id>_results.jsonl` 每题的 `retrievedContexts`（top10 的 `doc_id`/`context_id`/`chunk_index`/`rank`/`score`）+ 数据集 `eval_datasets/<slug>/cases.jsonl` 里的 gold（`relevant_doc_ids`/`gold_evidence`，也在逐题 `attribution.gold_diagnostics.gold_docs` 留有摘要）以及 `archive/run_45_report.json` 中的 `evalSpec`。Worker 用 `retrieval_metrics.compute_retrieval_metrics` 对每道题实时计算并写入 `results.jsonl`：
   - `metrics.retrieval_metrics.ndcg["10"]` / `hit["10"]` / `recall["10"]` / `mrr` / `evidence_recall["10"]`（按 k 的字典 `ndcg/recall/hit/...`，k 为 `1/3/5/10`；doc 级按 `doc_id` 去重保序，nDCG 用 `(2^rel-1)/log2(rank+1)`，BEIR/中文 gold 默认为二元相关（grade=1），有 gold_docs.grade 时支持分级；EvidenceRecall 按 `gold_evidence` 的 `doc_id/context_id/chunk_index/quote` 匹配）。
2. **run 级聚合结果**：`run_<id>_report.json` 的 `metrics.retrieval`（`ndcg["10"]`/`hit["10"]`/`recall["10"]`/`mrr`/`evidence_recall["10"]` 是上述逐题指标的均值；`primary_metric_value` 等于 `ndcg["10"]`），由 `report.aggregate_retrieval_metrics` 汇总写入报告；`metrics.report` 与之相同。
3. **派生统计**：`postprocess.py` 只读取逐题 `metrics.retrieval_metrics` 做同题配对 Bootstrap Δ/95%CI/p、hit 翻转、切片/归因汇总，写 `comparisons.json`/`analysis_summary.json`；`generate_evidence.py` 生成 `evidence_chain_audit.json` 仅把逐题回溯成五环证据。文档表中的百分比均来自这 2 层字段（如 run_45：`ndcg["10"]=0.778` → 77.80%，`hit["10"]=0.9` → 90.00%，`recall["10"]=0.8892` → 88.92%，`mrr=0.7485`，`evidence_recall["10"]=0.6084` → 60.84%）。

#### 指标计算公式明细（与 `retrieval_metrics.py` / `report.py` / `stats.py` 实现一致）

**基础定义**（单题）：
- `C = retrievedContexts`（最终有序 top 列表，通常长度 10）；`K = [1,3,5,10]`；`kmax = max(K) = 10`。
- gold 文档映射 `G = {doc_id: grade}`：由数据集 `gold_docs`（`doc_id` + `grade`，缺省 grade=1.0）、`relevant_doc_scores`（>0 的权重）、`relevant_doc_ids`（缺省 1.0）合并；无显式 gold 时回退 `reference_contexts`。本批 BEIR/中文 v0 的 gold_docs 均为 `grade=1.0`（二元相关）。
- **doc 级去重保序**：按 `C` 顺序，以 `doc_id` 为主键（缺失回退 `context_id`/归一化正文 hash）去重，保留首次出现 → `ranked = [(ctx_r, rel_r)]_{r=1..R}`，其中 `rel_r = G[doc_id]` 若命中 gold，否则 0；`hits@k = |{r ≤ k : rel_r > 0}|`；`G_n = |G|`（gold 文档数）。
- 所有逐题指标按 `round(..., 4)` 保留 4 位小数；run 级为逐题值的算术平均再 `round(..., 4)`；文档展示的百分比 = 指标值 × 100（保留 2 位）。

**doc 级指标（逐题）**：
- `Hit@k = 1[hits@k > 0]`（任一 gold doc 出现在去重后的前 k 名）；run 级 `hit["k"] = mean(1/0)`。
- `Recall@k = min(1, hits@k / G_n)`（`G_n>0`，否则 0）；run 级对逐题值取均值。
- `Precision@k = hits@k / k`（**分母固定为 k**，不是实际返回条数；例如返回不足 k 时仍按 k 除）。
- `full_recall@k = 1[hits@k ≥ G_n]`（全部 gold 文档都进前 k）。
- `nDCG@k = DCG@k / IDCG@k`：
  - `DCG@k = Σ_{r=1..k} (2^{rel_r} − 1) / log2(r + 1)`（`rel_r ≤ 0` 的项不计）；
  - `IDCG@k = DCG@k(sorted(G.values(), reverse=True)[:k])`（理想排序取前 k 个最高 grade）；
  - 若 `IDCG@k = 0` 输出 0；本批 grade=1 时等价于二元 nDCG：相关项增益为 1，`DCG@k = Σ_{r≤k, rel_r>0} 1/log2(r+1)`。
- `MRR = 1 / r_first`，`r_first = min{r : rel_r > 0}`（在去重后的 `ranked` 中，未命中为 0）；run 级 `mrr = mean`。
- `MAP = (Σ_{r=1..min(R, kmax)} Precision@r × 1[rel_r > 0]) / min(G_n, kmax)`：其中 `Precision@r = (# rel>0 in ranked[:r]) / r`；分母为 `min(G_n, 10)`，`R` 为去重后实际返回文档数；分母 0 时为 0。run 级 `map = mean`。

**证据级指标（逐题；本批 BEIR 有 gold_evidence，中文 v0 无）**：
- 使用**未去重的原始** `C[:k]`；gold 证据列表 `E = gold_evidence`（`|E| = evidence_gold_count`，元素含 `doc_id` 及可选 `context_id`/`chunk_index`/`chunk_id`/`quote`）。
- 单条 context 命中证据 `e ∈ E` 的判定：`doc_id` 必须相等，且若 `e` 提供任一具体定位字段，则满足任一即匹配（`e.context_id == ctx.context_id`、`e.chunk_index == ctx.chunk_index`、`e.chunk_id == ctx.chunk_id`、`normalize(e.quote) ⊆ normalize(ctx.content)`）；若 `e` 无任何具体定位字段（只给 `doc_id`）则同文档即匹配。引号匹配需要正文 `content`（归档结果已裁剪正文，重算时可用 `context_id/chunk_index` 字段匹配）。
- `EvidenceRecall@k = |{e ∈ E : 存在 ctx ∈ C[:k] 命中 e}| / |E|`（分母是所有 gold_evidence 条数，按去重后的证据条数计）。
- `EvidencePrecision@k = (# contexts in C[:k] 至少命中一条 e) / k`（**分母固定为 k**；按命中上下文条数，不是命中证据条数）。
- 无 `gold_evidence` 时 `evidence_metrics_applicable=false`，证据指标为 `{}`（中文 v0 的 `evidence_recall/precision=null` 或不适用）。

**context 级指标**（仅当数据集有 `reference_contexts`；本批为 null）：`context_precision = 命中的去重 retrieved context 数 / 去重 retrieved context 总数`；`context_recall = 命中的 reference 单元数 / reference 总数`；无 reference 时均为 null。

**run 级聚合（`report.py::aggregate_retrieval_metrics`）**：
- 仅纳入 `metrics.retrieval_metrics.applicable=true` 且 `context_source == "retrieved"` 的行（`count` 为纳入行数，`total_trials=len(results)`；BEIR 300/300、中文 38/38）；`doc_metrics_count` = 其中 `doc_metrics_applicable=true` 的行数；`evidence_metrics_count` = 其中 `evidence_metrics_applicable=true` 的行数。
- 对每个 k：`metric["k"]` = 纳入行逐题值的算术平均（bool 转 1/0），`round(4)`；`mrr`/`map` 为逐题数值均值（无值行跳过）；`retrieval_cutoff` 取 eval_spec 的 cutoff（10）。
- `primary_metric_value` = 逐题主指标值（BEIR 为 `ndcg["10"]`）的均值；`primary_metric_ci95`：主指标名以 `hit@` 开头用 Wilson（成功数为命中题数、n 为适用题数），其他用 Bootstrap（1000 次重采样，seed=42，取 2.5%/97.5% 分位，`round(4)`）。
- 通过判定：`passed`（逐题）在 retrieval 任务中 = `1[hit["10"] 为 true]`；若 `expected_behavior ∈ {abstain, insufficient_evidence, unauthorized_empty}` 且无 gold，则 `passed = (contexts 为空)`；`pass_rate = passed 行数 / total_trials`（round 4）；`pass_rate_ci95` 用 Wilson；`pass_all_trials_rate = 全部 trial 都通过的 case 数 / case 数`；`pass_at_k = mean_case(1 − C(n−c, k)/C(n, k))`，其中 `n` 为该 case 的 trial 数、`c` 为通过 trial 数、`k=trials`（本批 trials=1 时 `pass@1 = pass_rate`）；`rule_check_pass_rate = mean(逐题 rule_pass_rate)`（retrieval 中 `rule_pass_rate = 1 if passed else 0`）。
- **Wilson 95% 公式**（`stats.wilson_interval`, `z=1.96`）：`p = s/n`，`center = (p + z²/(2n)) / (1 + z²/n)`，`margin = z · sqrt((p(1−p) + z²/(4n))/n) / (1 + z²/n)`，`low = max(0, center−margin)`、`high = min(1, center+margin)`，`round(4)`。
- **Bootstrap 95% CI**（`stats.bootstrap_ci`, 1000 次有放回重采样, `seed=42`）：`low = sorted_estimates[floor(0.025·B)−1]`、`high = sorted_estimates[ceil(0.975·B)−1]`（下标截断到 [0,B−1]），`round(4)`。

**切片聚合（`slices`）**：对属于该切片名的 `rows` 独立计算：`n = len(rows)`；`passed = Σ passed`；`pass_rate = passed/n`；`pass_rate_ci95 = Wilson(passed, n)`；`primary_metric_value = mean(逐题 primary_metric_value)`；`primary_metric_ci95 = bootstrap_ci(逐题主指标)`；`retrieval` 用同一切片内适用行按上述聚合公式重算；`warning` 当 `0 < n < 30` 时写入提示（不阻断）。`attribution` 按逐题 `metrics.attribution.category/stage` 计数；`examples` 每类最多保留 5 个非 PASS caseKey。

**延迟聚合（`metrics.latency`）**：`avg = mean(逐题 latency_ms)`（round 整数）；**分位数 `p50/p95` 用 nearest-rank**：排序后取下标 `ceil(p/100 × n) − 1`（最小为 0）；`rerank_latency_ms` 仅统计 `rerank_used=true` 的行，`rewrite_latency_ms` 仅统计 `rewrite_calls>0` 的行（无行为 0）；`total_latency_ms` 与 `latency_ms` 同值，`retrieval_latency_ms` 为检索阶段耗时（retrieval 任务等于总耗时）。

**Token/调用聚合（`metrics.tokens`）**：各项为逐题 `metrics.*` 的求和；`total_tokens = prompt_tokens + completion_tokens`、`judge_tokens = judge_prompt_tokens + judge_completion_tokens`、`eval_total_tokens = total_tokens + judge_tokens`（均针对回答/裁判 LLM；retrieval 任务为 0）；`embedding_calls/tokens/cache_hits/cache_misses` 是**查询侧**逐步累加（索引构建的 embedding token 在 `index_build.cache.tokens`，不含在此）；`rerank_calls/tokens` 为 rerank API 调用与 usage token 累加。

**`optimization` 聚合公式**：`rerank_used_cases = Σ 1[rerank_used]`；`rerank_fallback_cases = Σ 1[rerank_fallback]`；`rerank_fallback_rate = rerank_fallback_cases / total_results`（**分母是全部逐题结果数**，不是 used 数）；`rewrite_fallback_cases = Σ 1[rewrite_fallback]`；`candidate_gold_hit_rate = Σ 1[candidate_gold_hit] / count(candidate_gold_hit 非 null)`；`citation_bounds_ok_rate = citation_bounds_ok_cases / citation_bounds_checked_cases`（只统计 `citation_bounds_ok` 非 null 的行）。

**逐题 `score` / `passed` / 候选与打包字段**：
- `score`（逐题）：`retrieval` 任务普通 `answer` 题 = 逐题主指标值（BEIR 为 `nDCG@10`，即 `retrieval_metrics.ndcg["10"]`）；`expected_behavior ∈ {abstain, insufficient_evidence, unauthorized_empty}` 时 `passed = (retrieval_contexts 为空)` 且 `score = 1.0/0.0`；检索异常时 `passed=false, score=0.0`；生成/裁判任务为规则+裁判分（本批未调用）。`passed` 普通 retrieval 题 = `1[hit["10"]]`。
- `candidate_doc_ids`（`trace`）= 融合候选并集中的文档 ID 列表；`candidate_doc_count = len(candidate_doc_ids)`；`candidate_gold_hit = bool(set(candidate_doc_ids) ∩ set(gold_doc_ids))`（仅当 `gold_docs` 非空时写入；`candidate_gold_hit_rate` 为其在非 null 行中的均值）。
- `packing_kept_count = trace.retrieval.packing.kept_count`（packer 保留 chunk 总数，如 78，**不是最终 top10**）；`packing_docs_covered = packing.docs_covered`（保留 chunk 覆盖的不同文档数）；`citation_bounds_ok = packing.citation_bounds_ok`（`citation_ids ⊆ kept_chunk_ids/returned_chunk_ids` 约束校验；无 packing 时为 null）；最终 `retrievedContexts` 取 top-k（10）条。
- `retrieval_hit` 是按 `retrieval_keywords` 对检索上下文文本做关键词匹配的布尔值（无 keywords 或非 retrieval 场景为 null）；**金标命中判定看 `retrieval_metrics.hit`，不要用 `retrieval_hit`**。

**派生统计公式（`postprocess.py` 写入 `comparisons.json`）**：
- 同题配对 Bootstrap（`stats.paired_bootstrap_delta`）：对同一 `caseKey` 逐题差值 `d_i = cand_i − base_i`，`Δ = mean(d_i)`；1000 次有放回重采样（`seed = 42 + n`）取 2.5%/97.5% 分位得 95%CI；双侧置换检验 `p = (#{b : |mean(sign_i·d_i)| ≥ |Δ|−1e−12} + 1) / (B + 1)`（`B=1000`，随机翻转符号），`significant = p < 0.05`；`round(4)`。`Δpp = Δ × 100`；因为基于未舍入的逐题值，`Δpp` 有时与直接用四舍五入后均值相减差 0.01pp（如 EvRecall 60.85% vs 79.31% 直接差 −18.46pp，配对 Δ 为 −18.47pp）。
- `zeroHitCases`（`analysis_summary.json`）= 逐题 `retrieval_metrics.hit["10"]` 为 false 的题数；`Hit@10` 命中题数 = `cases − zeroHitCases`。
- 冷查询基准 `cold_query_latency.json`：每场景对成功 rows 的某阶段值取 `avg=mean`、`max`、`p50/p95`（使用 `round((p/100)·(n−1))` 取排序下标，区别于 report 的 nearest-rank）；`n/ok/failed/errors` 为探针统计；`rerank_tokens_total` 为该场景成功 rows 的 `rerank_tokens` 之和。

> 注意：`results.jsonl` 已裁剪 `retrievedContexts` 的正文 `content`，也没有把完整 `gold_evidence` 复制进归档；若要从零独立重算指标，需要结合 `apps/rag-server/eval_datasets/<slug>/cases.jsonl`（gold/evidence）与存档中的 top10 元数据（`doc_id/context_id/chunk_index/rank`）；仅使用归档时可直接复用逐题 `metrics.retrieval_metrics` 复算 run 级均值/配对统计。

> 时间字段均为 UTC ISO-8601（如 `2026-12-19T13:01:04.088517+00:00`）。`run_45` 为 BEIR SciFact 300 题、hybrid + qwen3-rerank(k50/tn50/doc1) 的原始存档示例；不同 adapter（如 `production_knowledge`）部分嵌套块会多出生产专属字段，已在对应小节注明。

## `run_<id>_report.json` 字段定义

### 1) 顶层字段（21 个）

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | int | 评测 run ID（PG `rag.agent_eval_runs.id`，如 `45`） |
| `datasetId` | int | 数据集 ID（BEIR=3，中文 v0=9） |
| `datasetName` | str | 数据集名称（如 `BEIR SciFact`） |
| `datasetVersion` | str | 数据集版本（如 `1.1`） |
| `targetType` | str | 目标适配器类型（请求/生效类型，如 `sandbox_baseline`、`production_knowledge`） |
| `targetAgentId` | int/null | 生产目标使用的 Agent ID（沙盒为 null；BEIR 生产目标为 44） |
| `targetAgentName` | str | 目标 Agent 名称（沙盒为 `sandbox_baseline`；生产为 `__eval_agent__:<dataset>`） |
| `status` | str | run 状态：`queued`/`running`/`completed`/`failed`（官方 run 全为 `completed`） |
| `trials` | int | 配置的 trial 次数（本批均为 1） |
| `totalCases` | int | 数据集用例数（BEIR 300，中文 v0 38） |
| `completedCases` | int | 已完成用例数（300 或 38） |
| `progress` | float | 完成进度 `completedCases/totalCases`（0–1） |
| `evalSpec` | dict | 冻结的评测配置（不可变，15 个字段，见下节） |
| `specHash` | str | `evalSpec` 的配置哈希（16 位十六进制；与 `evalSpec.spec_hash`、`evalSpec.target.spec_hash` 一致） |
| `config` | dict | 配置摘要（6 个字段，见下节） |
| `metrics` | dict | run 级聚合指标（38 个字段，见下节） |
| `report` | dict | 与 `metrics` 内容完全相同的兼容别名（同一份聚合结果） |
| `errorMsg` | str/null | 失败时的错误信息；成功为 null |
| `createdAt` | str | run 创建时间（UTC ISO-8601） |
| `startedAt` | str | worker 开始执行时间（UTC ISO-8601） |
| `finishedAt` | str | 执行完成时间（UTC ISO-8601） |

### 2) `evalSpec` 字段（15 个）

| 字段 | 类型 | 含义 |
|---|---|---|
| `code.git_sha` | str | 代码提交 SHA（未记录时为 `NOT_VERIFIED`） |
| `code.rag_server_version` | str | rag-server 版本（如 `0.1.0`） |
| `task` | str | 任务类型：`retrieval`（纯检索）/`rag`/`prompt_behavior` |
| `spec_version` | str | evalSpec 结构版本（`3`） |
| `spec_hash` | str | 配置哈希（16 位十六进制，由冻结字段计算） |
| `dataset` | dict | 数据集元信息：`slug`、`status`（如 `capability`）、`version`、`language`（`en`/`zh`）、`seed_hash`（数据种子哈希）、`total_docs`、`total_cases`、`primary_metric`（如 `ndcg@10`）、`schema_version`（`3.0`）、`quality_report` |
| `dataset.quality_report` | dict | 数据集质量报告：`cases`（用例数）、`corpus_docs`（文档数）、`gold_coverage`/`gold_coverage_rate`（有 gold 的题数/比例）、`evidence_coverage`/`evidence_coverage_rate`（有证据金标的题数/比例）、`slices`（各切片样本数）、`declared_slices`（声明的切片名）、`categories`（各任务分类题数）、`expected_behaviors`（期望行为分布）、`duplicate_questions`（重复题清单）、`warnings`（质量告警） |
| `target` | dict | 目标适配器：`adapter`（请求值）、`effective_adapter`（最终生效值）、`is_production`（是否生产链路目标）、`retrieval_applicable`（是否评检索）、`spec_hash`（目标相关配置哈希） |
| `index` | dict | 索引/切分配置（14 字段）：`chunk_size`（v1 字符块大小 800）、`chunk_overlap`（v1 重叠 100）、`chunk_max_tokens`/`chunk_target_tokens`/`chunk_overlap_tokens`（v2 token 切分参数 800/500/50）、`embedding_model`/`embedding_dim`（`text-embedding-v4`/1024）、`parser_version`（`builtin-v1`）、`chunker_version`（`splitter-v1`/`splitter-v2`）、`index_version`（`v1`/`v2`）、`collection`（Milvus 集合名）、`include_title`（检索文本是否含标题）、`include_section_path`（是否含章节路径）、`bm25_analyzer`（BM25 分词器，如 `english`） |
| `query` | dict | 查询处理配置：`rewrite_mode`（`off`/`rule`/`llm`）、`route_bm25_boost`（按查询类型路由时 BM25 加权倍率）、`query_type_routing`（是否启用查询类型路由） |
| `rerank` | dict | 精排配置：`enabled`、`provider`（`dashscope`/`lexical`）、`model`（`qwen3-rerank`/`gte-rerank-v2`）、`top_n`、`timeout_ms`、`concurrency`、`fail_open`（失败是否回退原序）、`doc_max_chars`（单候选截断字符数，2000）；**不含 api_key** |
| `retrieval` | dict | 检索算法参数：`mode`（`bm25`/`dense`/`hybrid`）、`top_k`（最终返回 10）、`retrieval_cutoff`（命中判定截断 10）、`metric_k`（评估 k 列表 `[1,3,5,10]`）、`candidate_k`（每路候选深度/并集）、`fusion`（`rrf`/`doc_rrf`）、`rrf_k`（RRF 常数 60）、`dense_weight`/`bm25_weight`（融合权重）、`max_chunks_per_doc`（每文档最多保留 chunk 数，0=不限）、`expand_context`（是否父块/邻块扩展）、`adjacent_expand`（相邻扩展块数）、`mmr_enabled`（是否 MMR 去冗）、`query_type_routing`/`route_bm25_boost`（路由参数） |
| `postprocess` | dict | 后处理/打包：`max_chunks_per_doc`、`mmr_enabled`、`adjacent_expand`、`packing_enabled`（是否按字符预算打包）、`packing_max_chars`（预算字符数，0=不限） |
| `generation` | dict | 生成配置（retrieval 任务不调用，仅留痕）：`answer_model`（`deepseek-chat`）、`temperature`（0.0）、`max_tokens`（null）、`prompt_version`（`group-agent-v1`） |
| `judge` | dict | 裁判配置（retrieval 不调用，仅留痕）：`model`（`qwen-plus`）、`prompt_hash`（裁判提示词哈希）、`rubric_version`（评分细则版本）、`requested_independent`（是否独立裁判） |
| `runtime` | dict | 运行时参数：`seed`（随机种子 0）、`trials`（1）、`concurrency`（并发 5） |
| `options` | dict | 创建 run 时请求的原始 options 回显（如 `mode`、`rerank`、`candidate_k`、`include_title`、`max_chunks_per_doc`、`query_rewrite_mode`、`index_version`、`bm25_analyzer` 等）；**冻结生效值以 `index`/`retrieval`/`query`/`rerank`/`postprocess` 为准** |

### 3) `config` 字段（6 个）

`task`（任务类型）、`trials`（trial 数）、`adapter`（目标适配器）、`effectiveAdapter`（生效适配器）、`specHash`（配置哈希）、`datasetSeedHash`（数据集种子哈希）。

### 4) `metrics` / `report` 聚合字段（38 个；两者相同）

| 字段 | 类型 | 含义 |
|---|---|---|
| `schema_version` | str | 指标结构版本（`3`） |
| `task` | str | 任务类型（`retrieval`） |
| `primary_metric` | str | 主指标名称（`ndcg@10`） |
| `primary_metric_value` | float | 主指标均值（如 `0.778`）；retrieval 任务为逐题 nDCG@10 的均值 |
| `primary_metric_ci95` | dict | 主指标 95% 置信区间 `{low, high}`；`hit@k` 主指标用 Wilson，其余用 Bootstrap |
| `pass_rate` | float | 通过率 `passed/total_trials`；retrieval 任务 `passed = hit@retrieval_cutoff`（10） |
| `pass_rate_ci95` | dict | 通过率 95% Wilson CI `{low, high}` |
| `pass_all_trials_rate` | float | 所有 trial 都通过的用例占比（单 trial 等于 pass_rate） |
| `pass_at_k` | float | pass@k 估算（本批 trials=1，等于 pass_rate） |
| `rule_check_pass_rate` | float | 逐题规则通过率均值（retrieval 任务 `rule_pass_rate` 为 0/1） |
| `safety_pass_rate` | float/null | 安全切片通过率（无该切片为 null） |
| `abstention_pass_rate` | float/null | 拒答切片通过率（无该切片为 null） |
| `total_cases` | int | 去重后的用例数（300） |
| `total_trials` | int | 逐题 trial 总条数（300，即 300×1） |
| `trials` | int | 配置 trial 次数（1） |
| `retrieval_applicable_cases` | int | 检索指标适用（有 gold 且 context_source=retrieved）的用例数 |
| `fixed_prompt_cases` | int | 非检索/fixed-prompt 适用用例数（retrieval 通常 0） |
| `retrieval` | dict | 检索聚合指标（17 字段，见下） |
| `embedding` | dict | 向量模型信息 `{model, dim}`（如 `text-embedding-v4`/1024） |
| `latency` | dict | 延迟汇总（13 字段，见下，单位 ms） |
| `tokens` | dict | token/调用/缓存汇总（15 字段，见下） |
| `optimization` | dict | 优化项生效与降级汇总（8 字段，见下） |
| `index_build` | dict | 索引构建缓存/参数/耗时（见下） |
| `slices` | dict | 按切片聚合 `{slice_name: {slice, n, passed, pass_rate, pass_rate_ci95, primary_metric, primary_metric_value, primary_metric_ci95, warning, retrieval}}`；`n` 切片行数、`passed` 通过数、`pass_rate` 通过率、`pass_rate_ci95` Wilson 区间、`primary_metric_value` 主指标均值、`warning` 小样本告警（如 n<30）、`retrieval` 为该切片的检索聚合指标（结构同 `metrics.retrieval`） |
| `attribution` | dict | 归因汇总：`counts`（各类归因计数，如 `PASS`/`F-RECALL`/`F-FUSION`）、`by_stage`（按阶段计数，如 `recall`/`retrieval`/`fusion_or_rerank`）、`examples`（每类代表 caseKey 列表） |
| `by_category` | dict | 按任务分类聚合 `{category: {total, passed, pass_rate}}` |
| `warnings` | list[str] | 聚合告警（如小切片样本不足） |
| `judge` | dict | 裁判汇总 `{dimensions:{relevance,correctness,faithfulness,instruction_following}, error_cases, enabled_cases}`；retrieval 未启用时维度为 null、计数 0 |
| `judge_model` | str | 裁判模型名（配置留痕 `qwen-plus`） |
| `judge_independent` | bool | 是否独立裁判（配置留痕 true） |
| `judge_prompt_hash` | str | 裁判提示词哈希（配置留痕） |
| `answer_model` | str | 回答模型名（配置留痕 `deepseek-chat`；retrieval 未调用） |
| `answer_temperature` | float | 回答温度（配置留痕 0.0） |
| `concurrency` | int | 评测并发数（5） |
| `dataset` | dict | 数据集摘要 `{slug, version, seed_hash, total_docs, schema_version}` |
| `target` | dict | 目标配置摘要 `{adapter, effective_adapter, is_production, context_source, retrieval_applicable}` |
| `eval_spec` | dict | 冻结配置副本（与顶层 `evalSpec` 相同） |
| `spec_hash` | str | 配置哈希（与顶层 `specHash` 相同） |

**`metrics.retrieval` 子字段**：`hit`、`recall`、`precision`、`ndcg`、`full_recall`、`evidence_recall`、`evidence_precision` 均为按 k（`"1"/"3"/"5"/"10"`）索引的均值字典；`map`/`mrr` 为均值；`count` 参与统计的检索用例数；`total_trials` 检索 trial 条数；`k_values` 评估 k 列表；`retrieval_cutoff` 命中截断（10）；`doc_metrics_count`/`evidence_metrics_count` 适用 doc/证据指标的用例数；`context_recall`/`context_precision` 无 reference_contexts 时为 null。

**`metrics.latency` 子字段**（单位 ms）：`avg_latency_ms`、`p50_latency_ms`、`p95_latency_ms`；`avg_total_latency_ms`、`p95_total_latency_ms`；`avg_retrieval_latency_ms`、`p50_retrieval_latency_ms`、`p95_retrieval_latency_ms`；`avg_rerank_latency_ms`、`p50_rerank_latency_ms`、`p95_rerank_latency_ms`；`avg_rewrite_latency_ms`、`p95_rewrite_latency_ms`。

**`metrics.tokens` 子字段**：`embedding_calls`/`embedding_tokens`/`embedding_cache_hits`/`embedding_cache_misses`（查询向量调用/token/缓存命中/未命中；**索引构建 embedding token 在 `index_build.cache.tokens`，不在此处**）、`rerank_calls`/`rerank_tokens`（rerank 请求次数/API usage tokens）、`rewrite_calls`/`rewrite_tokens`（LLM 改写次数/tokens；rule/off 为 0）、`prompt_tokens`/`completion_tokens`/`total_tokens`（回答模型；retrieval 为 0）、`judge_prompt_tokens`/`judge_completion_tokens`/`judge_tokens`（裁判；retrieval 为 0）、`eval_total_tokens`（`total_tokens + judge_tokens`）。

**`metrics.optimization` 子字段**：`rerank_used_cases`（实际调用 rerank 的用例数）、`rerank_fallback_cases`/`rerank_fallback_rate`（rerank 失败 fail-open 回退用例数/比例）、`rewrite_fallback_cases`（查询改写失败回退数）、`candidate_gold_hit_rate`（候选并集中命中至少一个 gold doc 的用例比例）、`citation_bounds_ok_cases`/`citation_bounds_checked_cases`/`citation_bounds_ok_rate`（引用 ID ⊆ 实际保留/返回块且越界检查通过的用例数/检查数/通过率）。

**`metrics.index_build` 字段**：沙盒目标含 `mode`、`fusion`、`rrf_k`、`dense_weight`、`bm25_weight`、`candidate_k`、`max_chunks_per_doc`、`chunks`/`chunk_count`（索引 chunk 数）、`chunk_size`/`chunk_overlap`、`chunker_version`、`include_title`、`include_section_path`、`embedding_model`、`embedding_dim`、`rerank`（rerank 配置摘要）、`index_built`（是否完成索引构建）、`build_ms`/`prepare_ms`（构建/准备耗时 ms）、`cache`（索引向量缓存统计 `{hits, calls, misses, tokens, embed_ms}`）；生产目标（`ProductionKnowledgeTarget`）另含 `kb_id`、`agent_id`、`owner_user_id`、`collection`、`index_version`、`bm25_analyzer`、`index_fingerprint`、`reused`（是否复用已有索引）、`chunks`、`build_ms`、`prepare_ms` 等。

## `run_<id>_results.jsonl` 字段定义（每行 = 一道题 × 一个 trial）

### 1) 行顶层字段（16 个）

| 字段 | 类型 | 含义 |
|---|---|---|
| `caseKey` | str | 用例唯一键（数据集 `cases.jsonl` 的 `case_key`，如 BEIR Scifact 的 `"1"`、中文 `ZH-G01`） |
| `caseName` | str | 用例名称（数据集 `name`，BEIR 为问题文本） |
| `category` | str | 用例任务分类（`retrieval`） |
| `orderIndex` | int | 用例在数据集中的原始顺序（0-based） |
| `trialIndex` | int | 第几次 trial（1-based，本批均为 1） |
| `passed` | bool | 用例是否通过：retrieval 任务为 `hit@retrieval_cutoff`（10）为真；`expected_behavior` 为 `abstain`/`insufficient_evidence`/`unauthorized_empty` 时为空召回即通过；其余任务为 deterministic_pass 且 judge 通过 |
| `score` | float | 用例得分：retrieval 为逐题主指标值（如 nDCG@10；0 表示未命中）；其他任务为 0/1 或裁判分 |
| `slices` | list[str] | 用例归属的数据集切片标签（可为空，如 BEIR 未声明切片题为 `[]`） |
| `question` | str | 实际送入检索的输入问题原文 |
| `attribution` | dict | 逐题归因：`category`（`PASS`/`F-RECALL`/`F-FUSION` 等）、`stage`（`recall`/`retrieval`/`fusion_or_rerank` 等）、`detail`（中文说明）、`gold_diagnostics`（`gold_docs`、`gold_evidence_count`、`retrieved_count`、`retrieval_cutoff`、`in_retrieved_top`（doc_id→rank/null）、`in_candidate_docs`（doc_id→bool）） |
| `errorMsg` | str/null | 该题执行错误信息；正常为 null |
| `metrics` | dict | 逐题指标/延迟/token/trace 摘要（46 字段，见下节） |
| `trace` | dict | 执行 trace（`degraded`、`retrieval`、`attribution`、`eval_target`、`is_production`、`context_source`、`candidate_doc_ids`、`retrieval_applicable`；生产目标会增加 `tenant`/`packing`/`rerank`/`query_processing` 等顶层块，核心检索细节仍在 `trace.retrieval`） |
| `judgeScores` | dict | 裁判分（retrieval 任务未启用时为 `{"enabled": false}`；启用后含各维度分与理由） |
| `retrievedContexts` | list[dict] | 最终 top-k（通常 10）检索上下文元数据：`doc_id`（语料文档 ID）、`context_id`（`<doc_id>#<chunk_index>`）、`chunk_index`（文档内 0-based 块序号）、`title`（文档标题）、`score`（最终排序分数：启用 rerank 为 rerank relevance_score，否则为 dense/BM25/融合分）、`rank`（1-based 最终名次）、`kb_id`（知识库 ID，沙盒为 0）、`source_type`（来源类型，如 `corpus`/`retrieved`）。**存档已裁剪掉 content 正文大文本** |
| `contextsBySource` | dict | 按来源分组的上下文 `{source_type: [context...]}`（retrieval 通常为 `{"retrieved": [...]}`，元素结构同 `retrievedContexts`） |

### 2) 逐题 `metrics` 字段（46 个）

| 字段 | 类型 | 含义 |
|---|---|---|
| `task` | str | 任务类型（`retrieval`） |
| `latency_ms` / `total_latency_ms` | int | 本题总耗时 ms（检索链路；retrieval 二者相同） |
| `retrieval_latency_ms` | int | 检索耗时 ms |
| `rerank_latency_ms` | int | rerank 耗时 ms（未启用为 0） |
| `rewrite_latency_ms` | int | 查询改写耗时 ms（rule/off 为 0） |
| `query_type` | str | 查询类型（如 `fact_lookup`，由 query_processor 判定） |
| `attribution` | dict | 与行顶层 `attribution` 相同的逐题归因对象（`stage`/`detail`/`category`/`gold_diagnostics`） |
| `retrieval_mode` | str | 生效检索目标/模式标识（如 `sandbox_baseline`、`production_knowledge`） |
| `context_source` | str | 上下文来源（`retrieved` 表示检索得到；fixed 任务为固定上下文） |
| `retrieval_applicable` | bool | 本题是否适用检索指标 |
| `expected_behavior` | str | 数据集声明的期望行为（retrieval 通常 `answer`） |
| `retrieval_metrics` | dict | 逐题检索指标（20 字段，见下） |
| `retrieval_hit` | bool/null | 兼容字段（retrieval 路径通常 null；命中判定见 `retrieval_metrics.hit`/`passed`） |
| `retrieval_error` | str/null | 检索错误信息 |
| `candidate_doc_count` | int | 候选并集文档数（如 78；来自融合候选池） |
| `candidate_gold_hit` | bool | gold doc 是否出现在候选并集（`F-RECALL` 为 false） |
| `packing_kept_count` | int | packer 去重/doc cap/预算后保留的 chunk 总数（在取 top_k 之前，如 78） |
| `packing_docs_covered` | int | 保留 chunk 覆盖的不同文档数（如 78） |
| `citation_bounds_ok` | bool | 引用块 ID 是否都在保留/返回块范围内 |
| `embedding_calls` / `embedding_cache_hits` / `embedding_cache_misses` | int | 本题查询 embedding 调用/缓存命中/未命中次数（示例：calls=1/hits=1/misses=0） |
| `embedding_tokens` | int | 本题查询 embedding 消耗 tokens（缓存命中为 0） |
| `rerank_used` | bool | 本题是否实际调用 rerank |
| `rerank_calls` | int | 本题 rerank 请求次数（1；未启用为 0） |
| `rerank_tokens` | int | 本题 rerank tokens（API usage.total_tokens） |
| `rerank_fallback` | bool | 本题 rerank 是否失败回退原序 |
| `rerank_model` | str/null | 使用的 rerank 模型名（未启用为 null/空） |
| `rerank_error` | str/null | rerank 错误信息（无错为 null） |
| `rewrite_calls` / `rewrite_tokens` / `rewrite_fallback` | int/int/bool | 查询改写调用/tokens/失败回退（rule/off 为 0/0/false） |
| `judge_enabled` | bool | 是否启用 LLM 裁判（retrieval 为 false） |
| `judge_error` | bool | 裁判是否出错（retrieval 为 false） |
| `judge_tokens` / `judge_prompt_tokens` / `judge_completion_tokens` | int | 裁判 tokens（retrieval 为 0） |
| `prompt_tokens` / `completion_tokens` / `total_tokens` | int | 回答模型 tokens（retrieval 无生成，均为 0） |
| `eval_total_tokens` | int | 生成本身份总 token（retrieval 为 0） |
| `answer_chars` | int | 生成回答字符数（retrieval 为 0） |
| `behavior_pass` | bool | 期望行为（如拒答/空召回）是否通过；普通 `answer` 检索题为 false |
| `deterministic_passed` | bool | 确定性规则/检索判定是否通过（retrieval 等于 `passed`） |
| `rule_pass_rate` | float | 规则/检索通过率（retrieval 为 1.0 或 0.0） |

**`retrieval_metrics` 子字段（20 个）**：

| 字段 | 含义 |
|---|---|
| `applicable` / `doc_metrics_applicable` | 本题检索指标/文档级指标是否适用 |
| `evidence_metrics_applicable` | 是否有 gold_evidence 可计算证据级指标 |
| `k_values` | 计算的 k 列表 `[1,3,5,10]` |
| `retrieved_count` / `unique_retrieved_count` | 返回上下文数/去重文档数（10 / ≤10） |
| `gold_count` / `evidence_gold_count` | 本题 gold 文档数/证据片段数 |
| `context_source` | 上下文来源（`retrieved`） |
| `hit` | 按 k 的命中布尔字典（任一 gold doc 出现在前 k 为 true） |
| `full_recall` | 按 k 的“全部 gold doc 都被召回”布尔字典 |
| `recall` / `precision` / `ndcg` | 按 k 的 Recall/Precision/nDCG@k（doc 级、`doc_id` 去重） |
| `map` / `mrr` | 平均精度均值/首个 gold 倒数排名 |
| `evidence_recall` / `evidence_precision` | 按 k 的证据片段级 Recall/Precision（quote/chunk_index/context_id 匹配 gold_evidence） |
| `context_precision` / `context_recall` | 无 reference_contexts 时为 null（未用 fixed-context 伪造） |

### 3) 逐题 `trace` 字段

| 字段 | 类型 | 含义 |
|---|---|---|
| `trace.degraded` | dict | 降级标记 `{degraded: bool, reasons: [str]}`（如 BM25 失败回退 dense、rerank fail-open） |
| `trace.attribution` | dict | 与顶层 `attribution` 相同的逐题归因对象 |
| `trace.eval_target` | str | 评测目标标识（如 `sandbox_baseline`/`production_knowledge`） |
| `trace.is_production` | bool | 是否生产链路目标 |
| `trace.context_source` | str | 上下文来源（`retrieved`） |
| `trace.candidate_doc_ids` | list[str] | 候选并集命中的全部文档 ID（用于判断 `candidate_gold_hit`，区别于最终 top10） |
| `trace.retrieval_applicable` | bool | 是否适用检索 trace |
| `trace.retrieval` | dict | 检索执行明细（见下；生产目标可能额外含 `productions`/`auth`/`top_scores`/`degraded`/`filter` 等） |

**`trace.retrieval` 字段**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `mode` | str | 检索模式（`dense`/`bm25`/`hybrid`） |
| `index` / `prepare` | dict | 索引/准备元数据（与 `report.metrics.index_build`/`trace.retrieval.index` 对应：`cache`、`chunks`、`chunk_size`、`chunk_overlap`、`chunker_version`、`embedding_model`、`embedding_dim`、`include_title`、`include_section_path`、`fusion`、`rrf_k`、`dense_weight`、`bm25_weight`、`candidate_k`、`max_chunks_per_doc`、`rerank` 配置、`build_ms` 等） |
| `chunks` / `corpus_docs` | int | 索引 chunk 总数 / 语料文档总数（12,281 / 5,183） |
| `candidate_k` | int | 候选深度配置（50 等） |
| `rrf_k` / `fusion` | int/str | RRF 常数 60 / 融合方式 `rrf` 或 `doc_rrf` |
| `weights` | dict | 融合权重 `{dense, bm25, query_type_routed}`（是否触发查询类型路由加权） |
| `route_top` | dict | 两路原始召回 top 列表 `{dense:[...], bm25:[...]}`，元素 `{rank, score, doc_id, chunk_id, context_id}` |
| `fused_top` | list[dict] | 融合后候选列表（元素同上；展示截断列表，如 top10） |
| `rerank` | dict | rerank 执行明细：`used`（是否实际调用）、`calls`（请求次数）、`attempts`（尝试次数）、`fallback`（是否回退）、`error`（错误信息）、`provider`、`model`、`tokens`（API usage tokens）、`latency_ms`（耗时）、`scored_count`（打分候选数） |
| `packing` | dict | packer 明细：`input_count`（进入打包候选数）、`kept_count`（保留块数）、`dropped_count`（丢弃总数）、`doc_cap_dropped`（每文档上限丢弃数）、`dedup_dropped`（重复丢弃数）、`budget_dropped`（字符预算丢弃数）、`docs_covered`（保留块覆盖文档数）、`kept_chunk_ids`（保留 chunk DB ID 列表）、`returned_chunk_ids`（最终返回 top10 chunk ID 列表）、`citation_ids`（引用块 ID 列表）、`citation_bounds_ok`（引用是否全部 ⊆ 保留/返回块） |
| `postprocess` | dict | 打包策略摘要：`packer{mmr_enabled, mmr_lambda, dedup_enabled, budget_max_chars, per_doc_max_chars, max_chunks_per_doc}`、`docs_covered`、`returned_count`（最终返回条数 10） |
| `query_embed` | dict | 本题查询 embedding 缓存/耗时：`hits`、`calls`、`misses`、`tokens`、`embed_ms` |
| `query_processing` | dict | 查询处理明细（见下） |
| `timings_ms` | dict | 分阶段耗时 ms：`rewrite`（改写）、`query_embed`（查询向量）、`dense_ms`（dense 召回）、`bm25_ms`（BM25 召回）、`fusion_ms`（融合）、`rerank_ms`（精排）、`pack_ms`（打包）、`retrieve_total`（检索总耗时）；生产目标可能用 `search`/`search_dense`/`search_bm25`/`pg`/`rerank`/`pack`/`total` 等字段 |
| `expand_context` / `top_k` / `collection` / `index_version` / `bm25_analyzer` 等 | — | 生产目标（`ProductionKnowledgeTarget`）`trace.retrieval` 额外字段：集合名、索引版本、BM25 分词器、是否扩展上下文、`productions`（Milvus 检索/过滤/PG 回查等生产明细） |

**生产目标 `ProductionKnowledgeTarget` 的 trace 扩展字段**（`run_97` 等 `production_knowledge` run）：
- 顶层 `trace` 额外含 `tenant{kb_id, agent_id, owner_user_id}`（隔离评测租户）、`rerank`（同 `trace.retrieval.rerank`）、`packing`（同 `trace.retrieval.packing`）、`postprocess`（同 `trace.retrieval.postprocess`）、`query_processing`（同 `trace.retrieval.query_processing`，部分字段在顶层重复）；
- `trace.retrieval.productions` 包含 Milvus/PG 生产链路明细：`auth{kb_ids, owner_user_id, authorized_kb_ids}`（授权解析结果）、`mode`、`rrf_k`、`fusion`、`weights{dense, bm25, query_type_routed}`、`filter{applied, owner_user_id, allowed_kb_ids}`（Milvus filter 实际生效条件）、`rerank{used, calls, attempts, fallback, error, provider, model, tokens, latency_ms, scored_count}`、`packing{...同 packing}`、`degraded{degraded, reasons}`、`hydrated`（PG 回查条数）、`fused_top`（含 `score/doc_id/chunk_id/context_id/bm25_rank/dense_rank` 等融合排序明细）；
- `trace.retrieval.timings_ms` 生产口径为 `{rewrite, embed, search, search_dense, search_bm25, pg, fusion, rerank, pack, total, retrieve_total}`（单位 ms；`search` 为 dense/sparse 并行 wall 时间）。

**`query_processing` 子字段**：`original_query`（原问题）、`normalized_query`（规范化后文本）、`retrieval_query`（实际送检索 query）、`query_type`（规则/模型判定类型）、`query_hash`（query 哈希）、`query_chars`/`original_chars`（字符数）、`rewrite_mode`（`off`/`rule`/`llm`）、`rewrite_reason`（改写原因/`off_passthrough`/`normalized_only` 等）、`rewrite_latency_ms`/`rewrite_calls`/`rewrite_tokens`、`fallback_used`（改写失败回退原 query）、`llm_used`（是否使用 LLM）、`tags`（标签）、`variants`/`variants_count`（多查询变体）、`history_used`（多轮历史条数）、`constraints`（守卫抽取约束 `{quoted, numbers, entities, negations}`）、`guard_result`（守卫结果 `{ok, failures, length_source, length_rewritten, quoted_source, numbers_source, entities_source, negations_source, negations_rewritten}`）。

> 本目录由 `tools/export_eval_runs.py` + `00-测试方案与场景确认/postprocess.py` + `generate_evidence.py` 从真实评测库/API 与归档逐题 JSONL 生成；未手工改写指标数字。
> 严格性：官方 30 个 run（20 BEIR + 10 中文 v0）全部 completed、embedding=text-embedding-v4/1024d、rerank fallback=0；所有指标由评测平台原始计算并归档。
