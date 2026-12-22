# 03 · 候选池、Rerank 输入与文档多样性（R1/R2/R3/R4/R5）

> 所属评测：[../README.md](../README.md) ｜ 相关组：B0（#127）vs R1（#129）R2（中止 #142）R3（#130）R4（#131）R5（#132）｜ 原始数据：`archive/run_*_{report.json,results.jsonl}`、`archive/comparisons.json`、`archive/failure_attribution.json`、`archive/aborted_runs.json`

## 0. 先讲人话：这套流程到底怎么走

这一篇检查“召回多少候选、rerank 看多少条、同一文档最多保留几块”对最终 top10 的影响。每道题进入 `rag-eval-worker` 后，`KnowledgeRetriever.retrieve_for_agent` 先用本地 Ollama `qwen3-embedding:0.6b` 把查询向量化，在 Milvus `knowledge_base_chunks_v2` 同时取 dense 与 BM25 各 `candidate_k` 条候选（带 owner/kb 授权过滤），回到 PostgreSQL `rag.knowledge_base_chunks` 查正文并做加权 RRF 融合；然后取融合序前 `rerank.top_n` 条交给本机 llama-server（`Qwen3-Reranker-0.6B`）打分重排；最后由 `packer.py` 按 `max_chunks_per_doc` 限制每篇文档最多保留块数、去重并取 top10。**R1** 把 candidate_k 和 top_n 都扩到 50，**R3** 只扩 candidate_k 到 50、top_n 保持 40，**R4** 允许每文档最多 0（不限）块，**R5** 改为最多 2 块；其他参数全部与 B0 一致（同一隔离 KB #41、同一 300 题、同一 v2 证据金标）。由 `postprocess.py` 从逐题 trace 中的 `candidate_doc_ids/candidate_context_ids/pre_rerank_top10/rerank_input_count/rerank_scored_count/packing` 重算漏斗、rerank 前后收益与配对 Bootstrap 显著性。
**最终看到什么**：扩候选池（R1/R3）把候选命中率从 93.0% 提到 95.3%，但最终 top10 的 nDCG@10 提升都不显著（+0.39pp p=0.42 / +0.07pp p=0.90），100 候选的 R2 因单请求 tokens 过大在 3000ms 超时下触发 fallback 而中止（#142，见 §5）；真正显著的是放开每文档块数（R4/R5）：证据召回 +8.78/+8.51pp（p=0.001），文档级 nDCG/Recall 无损（+0.20pp p=0.68），代价是 top10 不同文档数从 10 降到 9.42/9.44、单文档最多块从 1 升到 1.38/1.36。

## 1. 一页速览（结论先行）

| 检查点 | 判定 | 关键数字（vs B0，300 题配对） |
|---|---|---|
| R1 candidate_k=50 / top_n=50 | **不采纳为默认**（候选覆盖变好但最终指标不显著提升，成本更高） | nDCG@10 77.49% vs 77.10%（+0.39pp，CI [-0.36,+1.35]pp，p=0.418）；Hit@10 +0.67pp（p=0.69）；EvRecall@10 +0.67pp（p=0.69）；candidate_gold_hit 95.33% vs 93.00%；candidate_count_avg 84.59 vs 33.72、rerank_input 50.0 vs 33.72；Hit@10 翻转 4/2 |
| R3 candidate_k=50 / top_n=40 | **不采纳**（仅候选变多，不显著） | nDCG@10 77.17% vs 77.10%（+0.07pp，p=0.904）；Hit@10 0pp；EvRecall@10 +0.09pp（p=1.0）；candidate_gold_hit 95.33%；rerank_input 40.0；Hit@10 翻转 3/3 |
| R4 max_chunks_per_doc=0 | **显著提升证据召回，可作为候选（需灰度/复验）** | EvRecall@10 88.39% vs 79.61%（**+8.78pp，CI [+5.90,+11.83]pp，p=0.001**）；nDCG@10 77.30% vs 77.10%（+0.20pp，p=0.678）；Recall@10 +0.11pp；distinct_docs@10 9.42 vs 10.00；max_chunks/doc 1.38；Hit@10 翻转 3/2 |
| R5 max_chunks_per_doc=2 | **显著提升证据召回，且保留多样性上限（推荐候选）** | EvRecall@10 88.12% vs 79.61%（**+8.51pp，CI [+5.66,+11.62]pp，p=0.001**）；nDCG@10 77.30%（+0.20pp，p=0.678）；distinct_docs@10 9.44；max_chunks/doc 1.36；Hit@10 翻转 3/2 |
| 护栏/可靠性 | 通过 | 全组 rerank fallback=0；Hit@10/Recall@10 无显著下降（各 p>0.6）；无超时/错误 |

**能说明**：候选池扩大只提高候选覆盖率，在当前 rerank top40~50 能力下未转化为显著最终质量；同文档多块（doc0/doc2）能在不牺牲文档级排序指标前提下显著提升证据级召回，是把“文档级排序”和“证据覆盖”解耦的直接收益。
**不能说明**：不能证明 R4/R5 在其他数据集/模型上同样无损；不能把 R1/R3 的非显著理解为“扩大候选一定无收益”（本批单 trial、nDCG 方差下 less than 1pp 需要多 trial/更大样本）；R2 因 fallback 中止（#142），无质量结论（见 §5）。

## 2. 检查点与判定口径

- 变量：R1/R3 的 `candidate_k`（20→50）与 `rerank.top_n`（40→50/40）；R4/R5 的 `max_chunks_per_doc`（1→0/2）。其余同 B0。
- 漏斗字段：`candidate_doc_ids`（融合去重候选文档）、`candidate_context_ids`（候选块 context_id）、`rerank_input_count/rerank_scored_count`（trace）；`pre_rerank_top10`（融合后 rerank 前 top10）重算同候选集 nDCG@10/Recall@10/Hit@10/EvRecall@10；`rerank_uplift = post − pre`；`hit10_transitions` gains/losses。
- 多样性：`distinct_docs@10`、`max_chunks_per_doc@10`、`duplicate_chunk_rate@10`；打包丢弃原因见 `packing`（dedup/doc_cap/budget）。
- 判据：nDCG@10 同题配对 Bootstrap 1000 次 + BH-FDR；护栏为 Hide/Recall/EvRecall 不显著下降；rerank fallback=0。延迟口径受 LocalReranker 进程内确定性分数缓存影响（详见 §4 边界）。

## 3. 实际执行流程与证据

- 执行路径：`run_groups.py` → `POST /api/internal/agent-eval/runs`（options 合并 B0+delta）→ PG `rag.agent_eval_runs`（eval_spec 冻结）→ Pulsar `rag-eval-runs` → `rag-eval-worker` `AgentEvalRunner` → `ProductionKnowledgeTarget.retrieve` → `KnowledgeRetriever.retrieve_for_agent` → Milvus dense+BM25（owner/kb filter）→ PG hydrate → RRF → `llama-server /v1/rerank` → `packer` → PG `rag.agent_eval_results`。所有 R 组共用 B0 KB #41（`index_build.reused=true` / fingerprint `4e9e40db335f5e78`），没有重建索引。
- 逐题证据链：`archive/evidence_chain_audit.json.groups.{R1,R3,R4,R5}.cases[*]` 记录每题 `candidateDocIds`、`preRerankTop10`、`rerank`（used/fallback/calls/tokens/cache_hits/scored_count）、`packing`（kept/drops）、最终 `top10`（doc_id/context_id/chunk_index/score）、`metrics` 与 `attribution`；代表案例全文摘录见 `archive/representative_cases_full.json`。

| 组 | run | 关键变量 | candidate_gold_hit | 候选doc recall均值 | nDCG@10 | Hit@10 | Recall@10 | EvRecall@10 | distinct_docs@10 | max块/文档 | rerank fallback |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B0 | 127 | k20/tn40/doc1 | 93.00% | 0.930 | 77.10% | 90.33% | 89.77% | 79.61% | 10.00 | 1.00 | 0 |
| R1 | 129 | k50/tn50/doc1 | 95.33% | 0.9533 | 77.49% | 91.00% | 90.43% | 80.27% | 10.00 | 1.00 | 0 |
| R3 | 130 | k50/tn40/doc1 | 95.33% | 0.9533 | 77.17% | 90.33% | 89.66% | 79.70% | 10.00 | 1.00 | 0 |
| R4 | 131 | k20/tn40/doc0 | 93.33% | 0.9322 | 77.30% | 90.67% | 89.88% | **88.39%** | 9.42 | 1.38 | 0 |
| R5 | 132 | k20/tn40/doc2 | 93.33% | 0.9322 | 77.30% | 90.67% | 89.88% | **88.12%** | 9.44 | 1.36 | 0 |

- **配对检验**（`archive/comparisons.json`，1000 次固定种子，配对同 300 题）：
  - R1 vs B0：nDCG@10 Δ+0.39pp，CI [-0.36,+1.35]pp，p=0.4176，FDR q 见 comparisons；EvRecall +0.67pp p=0.69；Hit@10 翻转 gains/losses 见 comparisons。
  - R3 vs B0：nDCG@10 Δ+0.07pp，CI [-0.72,+0.96]pp，p=0.9041；EvRecall +0.09pp p≈1.0。
  - R4 vs B0：nDCG@10 Δ+0.20pp，CI [-0.43,+0.99]pp，p=0.6783；EvRecall@10 Δ+8.78pp，CI [+5.90,+11.83]pp，p=0.001（显著）；Recall@10 +0.11pp p≈1.0。
  - R5 vs B0：nDCG@10 Δ+0.20pp（同上）；EvRecall@10 Δ+8.51pp，CI [+5.66,+11.62]pp，p=0.001（显著）。
- **rerank 前后同候选集**：见 `archive/analysis_summary.json.runs.*.rerankUplift`（由 trace `pre_rerank_top10` 重算前 rerank 指标）；R 组均 `rerank.used=true`，B0/S 组 `rerank.fallback=false` 且每 run `rerank_calls=300`（trace 级 `calls` 受本地缓存影响，见边界）。
- **延迟/成本口径**：R1 冷/热混合：`metrics.latency.p50_retrieval_latency_ms=828ms/P95=1224ms`（部分候选命中 B0 rerank 缓存，`rerank_tokens=1,788,622`）；R3/R4/R5 与 B0 共用完全相同的 query/候选 doc 文本，命中 `LocalReranker._score_cache`，`rerank_tokens=0/reports.optimization.rerank_used_cases=300`、检索 P50≈380ms 是**热缓存口径**，不代表冷 rerank 成本。冷 rerank 成本以 B0（冷 P50 1544ms、P95 1823ms、rerank P50 1221ms、tokens 3,986,255）与 `archive/model_latency_benchmark.json` 的 top40/top100 c1/c5 直接基准为准。

## 4. 失败案例与归因（候选/rerank 维度）

- **R1/R3 候选扩大但最终无显著提升**：候选命中率 93%→95.33% 说明确实多召回了 gold doc，但这些新增 gold 未被 rerank/融合排进 top10（`failure_attribution.json` 中 `F-RERANK`/`F-FUSION` 计数与 `comparisons.json.hit10Transitions` gains/losses 可核对）；在 top_n=40/50 的 rerank 能力下，扩大候选池收益有限。不能把“候选命中涨了 2.33pp”说成“最终质量提升”。
- **R4/R5 证据召回提升但 top10 不同文档下降**：`distinct_docs@10` 9.42/9.44 vs 10.00、`max_chunks_per_doc@10` 1.38/1.36：每题平均不到 0.6 个重复文档块，换来了 +8.8pp 证据召回；这是明确权衡而非单边最优。doc0 与 doc2 结果近似（EvRecall 88.39% vs 88.12%，差异未单测显著），建议优先 doc2（保留上限更可控）。
- **无 rerank fallback/超时**：300 题 × 全组 fallback=0；`strict_audit.allRerankNoFallback=true`。

## 5. 限制、反例与下一步

- **R2（candidate_k=100/top_n=100）**：作为可选追加组执行到 11/300 题即出现 4/10 查询 rerank 超时（B0 冻结 `timeout_ms=3000`；真实 BEIR 文档截断 2000 字符后每请求约 24k–33k tokens，直接基准 top100/700字 c1 P50 2170ms/P95 2301ms，真实更长文本超过 3s 触发重试+fallback），按方案 §5.4“fallback>0 立即停止该组”人工中止并标 failed（#142，`error_msg=ABORTED`，见 `archive/aborted_runs.json` 与 `archive/run_142_*`）；该组不产生质量结论，不伪造指标；扩候选池结论由 R1/R3 覆盖，100 候选成本上限以 `model_latency_benchmark.json` 直接基准为准。
- **本地 rerank 缓存**：`LocalReranker` 按 `(base_url, model, query, doc_text)` 做进程内确定性分数缓存；同 query/doc 文本跨 run 会跳过模型计算（trace `cache_hits/computed_docs` 记录），质量分数与全量一致，但延迟/token 不能用于跨组冷启动对比。冷启动成本以 B0 冷 run 与 `model_latency_benchmark.json` 为准。
- 单 trial 网格：非显著差异不能当成“无差异”证明；R1 的 +0.39pp 置信区间含 0，按方案判定不采纳为最优。若后续做 3 trials 复验候选，建议选 R5（doc2）与 B0 复验。
- 不外推中文/其他 rerank 模型；top_n=100 冷延迟很高（直接基准见 `model_latency_benchmark.json`），生产启用前需 SLO 评审。
