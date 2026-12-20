# 02 · Rerank 精排与候选池分析

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与指标口径.md) ｜ 关联代码：[05-Rerank精排与候选池](../代码改动说明/05-Rerank精排与候选池.md) ｜ [06-后处理](../代码改动说明/06-召回后处理与预算引用打包.md) ｜ 生产 SLO：[08](./08-生产SLO与最终验收分析.md)
> 证据：`archive/run_45/46/49/56/89..97_report.json`、`archive/comparisons.json`、`archive/analysis_summary.json`、`archive/evidence_chain_audit.json`、`archive/exploration_runs_index.json`

## 0. 先讲人话：这套流程到底怎么走

**实际怎么走**：`rag-eval-worker` 的 `AgentEvalRunner` 执行沙盒 `SandboxExactTarget`（进程内）：300 个问题 → 用 `text-embedding-v4` 缓存查询向量在 12,281 个 v1 chunk 的矩阵里做精确余弦（numpy）→ 内存 BM25（标题+正文检索文本）→ 加权 RRF 融合出候选并集（candidate_k=20/30/50，即最多 20/30/50 条 dense + 同量 BM25 的并集）→ 对融合后候选并集的前 `top_n` 条（运行时 `min(top_n, 并集条数)`）构造 `RerankItem`（`title+section+content`，≤2000 字符）POST 给 DashScope `qwen3-rerank` 或 `gte-rerank-v2`（并发 4、超时 3000ms；429/5xx 退避重试；配额/权限类错误立即熔断不重试）→ 按返回 `relevance_score` 重排 → `packer` 去重并限制每文档最多 1 chunk（doc1 配置）→ top_k=10 作为 contexts；逐题写 metrics/trace 到 PG `rag.agent_eval_results`，导出 `archive/run_*`。生产目标 `ProductionKnowledgeTarget` 走真实 Milvus `knowledge_base_chunks_v2` + PG + 授权 filter；#97 为生产 v2 + qwen3-rerank top50。

**用户可见结果**：最高 nDCG 配置为 `#89`（hybrid+title、candidate_k=20、`qwen3-rerank` top_n=40、doc1）：nDCG@10 **78.65%**、Hit@10 **91.00%**、Recall@10 **90.03%**、MRR **75.63%**、零命中 **27/300（9.0%）**；相比 hybrid+title #74（72.86%/87.00%/69.88%/39 题），nDCG +5.79pp（按逐题结果重算 p=0.001，该对比未列入 `comparisons.json` 的 29 组）、Hit +13/-1；与 #46（k20/top50）78.49% 的 +0.16pp 不显著（p=1.0，候选并集≤40 时两者 rerank 输入相同）。生产 #97 达 nDCG 78.27%、Hit 91.33%、Recall 90.37%、MRR 75.02%，与沙盒 #89 差 -0.38pp（p=0.363 不显著），但 P95 **700ms**（查询向量缓存热）超过 500ms；冷查询含 rerank P95 1000ms（见 08）。模型对比：qwen3-rerank 显著优于 gte-rerank-v2（k20/top50：#46 78.49% vs #96 76.06%，Δ-2.44pp p=0.005；k50/top50：#45 77.80% vs #49 75.73%，Δ-2.07pp p=0.021）。

## 1. 一页速览（结论先行）

| 项 | 结论 |
|---|---|
| 主结论 | qwen3-rerank 是本次最大收益项：最高 #89 nDCG 78.65%（vs #74 +5.79pp（重算，未列入 comparisons 29 组）；vs #75 +5.07pp p=0.001；vs #46 +0.16pp p=1.0 不显著），优秀线全部通过（nDCG≥75/Hit≥88/Recall≥86/MRR≥73/零命中≤10%）；SOTA 线 MRR（<76%）与零命中（9.0%>8%）未达 |
| 候选配置 | k20（并集≤40）+ qwen3-rerank top_n≥40 + doc1：#89(tn40) 78.65% 与 #46(tn50) 78.49% 同输入；k50 为 #45 77.80%（vs #89 -0.85pp p=0.013 显著，token 多 50%）；k15/tn30 #90 77.98%、k25/tn40 #91 78.10%、k30/tn40 #92 78.15%、k30/tn50 #93 77.94%；k100/tn100 探索 77.75% 无增益（5.92M tokens） |
| 模型对比 | qwen3-rerank > gte-rerank-v2：k20/top50 #46 78.49% vs #96 76.06%（p=0.005）；k50/top50 #45 77.80% vs #49 75.73%（p=0.021）；探索 k20/top20 qwen3 #60 77.87% vs gte #58 76.08% |
| 证据覆盖权衡 | doc1 #89 EvRecall 62.58%；doc0 #94（k20/tn40）nDCG 77.39%、Hit 88.33%、**EvRecall 81.87%**；doc2 #95 nDCG 78.09%、Hit 89.33%、EvRecall 77.41%；#56 doc0 77.47%/Hit 88.00%/Ev 81.84% |
| 生产 rerank | #97 生产 v2 hybrid+title+k20/doc1+qwen3 top50：nDCG 78.27%/Hit 91.33%/Recall 90.37%，vs #78 +4.82pp p=0.001，vs #89 -0.38pp p=0.363，Hit 决策 295/300 一致；rerank tokens 1,948,362；**P95 700ms（缓存热）超 500ms** |
| 延迟/成本 | 沙盒官方 rerank run P95 349–466ms；rerank tokens 1.21M–3.26M（#89 1.97M、#45 2.96M、#46 1.97M、#49 3.26M、#97 1.95M、#103 0.18M）；13 个 BEIR rerank run 300/300 调用、fallback=0（含中文 #103 共 14 个 rerank run） |
| 统计边界 | 300 题单 trial；切片 n=23 仅趋势；#89 vs #46、#46 vs #45（p=0.071）均不显著；不把 qwen3 结论外推到中文/其他领域 |

## 2. 检查点与判定口径

- 数据：BEIR SciFact v1.1 300 题（seed_hash `0af6ee826e00d764`），12,281 v1 chunks（800/100 字符，含标题检索文本时 `title+"\n"+content`）；rerank 输入只传授权并回查后的 chunk 文本（title+section+content ≤2000 字符），不传题面/答案。
- 候选并集：加权 RRF（等权 k=60）融合 dense top-k 与 BM25 top-k 的并集；rerank 的 `top_n` 作用于融合后候选并集的前 `min(top_n, 并集条数)`，因此 k20/tn40 与 k20/tn50 实际候选输入相同。
- 指标：doc 级 Hit/Recall/nDCG/MRR（按 `doc_id` 去重）、EvidenceRecall@10（v1 派生 gold_evidence）；配对 Bootstrap 1000 次（固定 seed）；延迟/token 分列；fallback 必须为 0 才认为 rerank 实际生效（used=300）。
- 通过条件：nDCG 相对基线显著提升、优秀线通过、rerank fallback=0；生产 vs 沙盒 nDCG 差≤2pp；P95 目标含外部 embedding≤500ms（本批生产 rerank 未达，如实记录）；不得因 #89/#46 微小差异宣称 tn40 更优。

## 3. 实际执行流程与证据

### 3.1 流程与落点

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | `rag-http` | `EvalService.create_run`→`build_eval_spec` | datasetId=3 + options(rerank/candidate_k/top_n/doc_cap) | eval_spec（rerank model/top_n/timeout/fail_open/concurrency 脱敏）+queued run | PG `rag.agent_eval_runs`；Pulsar `rag-eval-runs` | 400/409 |
| 2 | `rag-eval-worker` | `SandboxRetriever.build_index` | corpus+切分 | 12,281 chunks 向量（缓存命中 0 新 tokens）+内存 BM25 | 进程内存；SQLite `storage/eval_cache/embeddings.sqlite3` | 缓存未命中才调 embedding；本批 BEIR 0 miss |
| 3 | 同上 | `SandboxRetriever.retrieve_with_trace` | 300 问题 | 候选并集（candidate_k）→ `rerank` top_n → doc cap → top10 | 内存 → PG `rag.agent_eval_results` | rerank 失败 fail-open 记 trace；本批 0 fallback |
| 4 | 外部 | DashScope rerank API（qwen3-rerank / gte-rerank-v2） | query+候选文本 | relevance_score + usage.total_tokens | 无（响应仅内存回写 trace/metrics） | 429/5xx 退避重试≤3；额度耗尽类错误立即熔断不重试 |
| 5 | 同上 | `packer.pack_chunks`→`report.aggregate_results`/`attribute_case` | 排序结果+gold | 去重/doc cap/预算打包/citations；逐题指标/trace/切片/归因 | PG run/results；导出 `archive/run_*` | citation_bounds_ok 校验；本批 1.0 |
| 6 | `rag-eval-worker` | `ProductionKnowledgeTarget`（#97） | 生产 KB38 + agent44 授权 | Milvus v2 dense+sparse 并发召回→PG hydrate→qwen3-rerank→doc1→top10 | PG+Milvus v2；归档 `run_97` | 与沙盒同 reranker 配置；授权 filter 前置 |
| 7 | 本机 | `export_eval_runs.py`/`postprocess.py`/`generate_evidence.py` | 30 run 归档 | comparisons/summary/evidence/pages | `archive/*.json`、`/tmp/rag261219opt/pages` | 失败中止 |

### 3.2 候选池/精排深度/模型/文档上限完整结果

| 配置 | Run | 状态来源 | nDCG@10 | Hit@10 | Recall@10 | MRR | EvRecall@10 | rerank tokens | P95 | 备注 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| k10/tn10 doc1 qwen3 | #52 | 探索 | 76.15% | 86.67% | 85.12% | 74.29% | 58.39% | 607,428 | 312ms | 候选过小 |
| k15/tn15 doc1 qwen3 | #53 | 探索 | 77.32% | 87.33% | 86.11% | 75.32% | 59.14% | 909,211 | 321ms | — |
| k20/tn20 doc1 qwen3 | #60 | 探索 | 77.87% | 88.67% | 87.66% | 75.43% | 60.22% | 1,209,341 | 299ms | rule=off #59 同结果 |
| k25/tn25 doc1 qwen3 | #54 | 探索 | 77.89% | 88.67% | 87.93% | 75.32% | 60.43% | 1,511,987 | 408ms | — |
| k30/tn30 doc1 qwen3 | #55 | 探索 | 77.97% | 90.33% | 89.43% | 74.92% | 61.95% | 1,789,395 | 431ms | — |
| k20/tn30 doc1 qwen3 | #61 | 探索 | 78.20% | 90.33% | 89.43% | 75.30% | 62.13% | 1,768,399 | 446ms | — |
| k15/tn30 doc1 qwen3 | #90 | 官方 | 77.98% | 89.00% | 88.16% | 75.38% | 60.44% | 1,485,442 | 349ms | — |
| **k20/tn40 doc1 qwen3** | **#89** | 官方 | **78.65%** | **91.00%** | **90.03%** | **75.63%** | 62.58% | 1,973,960 | 422ms | **最高 nDCG** |
| k20/tn50 doc1 qwen3 | #46 | 官方 | 78.49% | 91.00% | 90.03% | 75.41% | 62.58% | 1,973,964 | 408ms | 与 #89 同候选输入 |
| k25/tn40 doc1 qwen3 | #91 | 官方 | 78.10% | 90.67% | 89.70% | 74.99% | 61.81% | 2,307,289 | 413ms | — |
| k30/tn40 doc1 qwen3 | #92 | 官方 | 78.15% | 90.67% | 89.87% | 74.98% | 61.90% | 2,371,593 | 432ms | — |
| k30/tn50 doc1 qwen3 | #93 | 官方 | 77.94% | 90.00% | 89.20% | 74.89% | 61.06% | 2,847,731 | 431ms | — |
| k50/tn50 doc1 qwen3 | #45 | 官方 | 77.80% | 90.00% | 88.92% | 74.85% | 60.84% | 2,959,124 | 466ms | 候选更大无增益、token 高 |
| k100/tn100 doc1 qwen3 | #51 | 探索 | 77.75% | 90.33% | 89.09% | 74.76% | 60.59% | 5,918,794 | 448ms | token 5.92M 无增益 |
| k20/tn40 doc0 qwen3 | #94 | 官方 | 77.39% | 88.33% | 86.87% | 75.04% | **81.87%** | 1,974,076 | 374ms | 证据覆盖优先 |
| k20/tn40 doc2 qwen3 | #95 | 官方 | 78.09% | 89.33% | 88.20% | 75.45% | 77.41% | 1,973,844 | 397ms | 折中 |
| k20/tn20 doc0 qwen3 | #56 | 官方 | 77.47% | 88.00% | 86.57% | 75.33% | 81.84% | 1,209,341 | 356ms | 证据覆盖优先 |
| k20/tn50 doc1 gte | #96 | 官方 | 76.06% | 88.33% | 86.96% | 73.08% | 62.28% | 2,167,659 | 391ms | gte 模型对照 |
| k50/tn50 doc1 gte | #49 | 官方 | 75.73% | 87.67% | 86.29% | 72.84% | 61.61% | 3,256,466 | 439ms | gte 模型对照 |
| k20/tn20 doc1 gte | #58 | 探索 | 76.08% | 87.67% | 86.59% | 73.15% | 61.79% | 1,302,731 | 322ms | — |
| production v2 + qwen3 top50 | #97 | 官方 | 78.27% | 91.33% | 90.37% | 75.02% | 62.20% | 1,948,362 | 700ms | 生产目标；query=off；**P95 超 500ms** |

### 3.3 配对对比（`archive/comparisons.json`）

| 对比 | nDCG@10 Δ (95%CI, p) | Hit@10 翻转 | 结论 |
|---|---|---|---|
| #89 vs #75 | +5.07pp [2.77, 7.57], p=0.001 显著 | +10 / -1 | rerank 相对 hybrid+title+doc1 显著提升 |
| #89 vs #45 | +0.85pp [0.20, 1.59], p=0.013 显著 | +4 / -1 | k20/tn40 优于 k50/tn50 且省 token |
| #89 vs #46 | +0.16pp [-0.03, 0.50], p=1.0 不显著 | +0 / -0 | 同候选输入，不应宣称 tn40 更优 |
| #46 vs #74 | +5.63pp [3.18, 8.16], p=0.001 显著 | +13 / -1 | rerank 相对 hybrid+title 显著提升 |
| #46 vs #96 | +2.44pp [0.78, 4.04], p=0.005 显著 | +1 / -9 | qwen3 显著优于 gte（同 k20/top50） |
| #45 vs #49 | +2.07pp [0.30, 3.73], p=0.021 显著 | +2 / -9 | qwen3 显著优于 gte（同 k50/top50） |
| #94 vs #89 | -1.26pp（doc0 低于 doc1，描述性） | Hit -8 题 | 换 EvRecall 81.87% vs 62.58%（+19.29pp；未列入配对 Bootstrap） |
| #56 vs #46 | -1.03pp [-2.40, 0.10], p=0.111 不显著 | Hit -9 题 | doc0 vs doc1：EvRecall 81.84% vs 62.58%（+19.26pp p=0.001） |
| #97 vs #78 | +4.82pp [2.41, 7.06], p=0.001 显著 | +10 / -1 | 生产 rerank 显著提升 |
| #97 vs #89 | -0.38pp [-1.28, 0.40], p=0.363 不显著 | +3 / -2 | 生产 vs 沙盒差≤2pp；Hit 决策 295/300 一致 |

切片（#89）：entity_abbr(n=111) nDCG 75.97%/Hit 89.19%；negation_polarity(n=107) 79.02%/Hit 92.52%；multi_gold(n=23) 72.12%/Hit 100%/MRR 74.64%。相对 #75，entity 73.55→75.97%、negation 73.29→79.02%、multi_gold 62.27→72.12%。

### 3.4 逐题证据链与代表案例

`archive/evidence_chain_audit.json` 保留每题：原始问题/切片/gold → 候选并集/查询处理→rerank used/fallback/model/tokens→packing kept/citation_bounds_ok→top10 contexts→指标→归因。代表案例：`case 1278`（co-IR blockade 否定题，旧全未命中→#89 命中）、`case 1179`（MDA5 缩写题）、`case 324`（Raptor 减少 G-CSF 极性题，#97 同样命中）、`case 544`（#74 命中但 #46 rerank 排掉）。旧基线 33 道全未命中题中救回 7 道：1179/1278/1280/324/475/508/783。

## 4. 失败案例与归因

1. **候选并集过小/过大两端收益递减**：k10/tn10 仅 76.15%；k50→k100 达 2.96M→5.92M tokens，nDCG 77.80%→77.75% 无增益；k30 系列（78.10–78.15%）也未超过 k20。候选并集≤40 + top_n≥40 是成本/效果甜点，但 #89/#46 差异不显著，不能过度解读 tn40。
2. **gte-rerank-v2 排序能力弱于 qwen3**：两档配置一致显著落后（k20 -2.44pp p=0.005；k50 -2.07pp p=0.021），保持 qwen3 为主选。
3. **doc cap 权衡**：doc1 文档级指标最佳但 EvRecall 62.58%；doc0 #94 81.87% 但 Hit 88.33%；doc2 #95 折中（nDCG 78.09%/Hit 89.33%/Ev 77.41%）；应按证据完整性/文档覆盖场景配置，不单以 Hit 宣称后处理全面最优。
4. **rerank 仍丢 hit 的案例**：如 #46 相对 #74 唯一丢失 case 544（gold 在候选但未排进 top10）；#89 仍 27 题未命中（26 题候选池也无 gold、1 题融合/排序失败），瓶颈以召回为主（26/27）。
5. **生产 rerank 延迟超 SLO**：#97 P95 700ms（Milvus+PG 约 385ms + rerank P50 250/P95 353ms），即使查询向量缓存热也超过 500ms；冷查询含 rerank P95 1000ms（见 08）。生产 rerank 应保持默认关闭，按难度分级/链路优化后评估。
6. **中文 v0 外推限制**：中文沙盒 #103（hybrid v2+doc1+rerank）95.14% 仍低于 dense v1 96.86%；BEIR rerank 增益不能直接外推到中文数据（见 06）。

## 5. 限制、反例与下一步

- 限制：单数据集 300 题单 trial；切片 n=23 仅趋势；BEIR 缓存查询向量（延迟为缓存热口径）；候选 `top_n` 大于并集时被截断为并集条数导致 tn40/tn50 等价；rerank 输入截断 2000 字符（长文档尾部信息可能丢失）；未验证其他 rerank 模型（如 BGE/Cohere/local cross-encoder）；未做 listwise 难例重排（P2）。
- 反例/注意：不能以 #89 vs #46 不显著宣称 tn40 提升；不能以 BEIR 结果推断中文/生产已达标；不能以缓存热 P95 422ms 宣称在线 P95≤500ms（冷查询 1000ms）；生产 #97 78.27% 不代表生产 rerank 可默认开启（P95 700ms）。
- 下一步：① 生产 SLO 优化（按难度/置信度分级 rerank、缩小候选/top_n 降 token、Milvus 检索加速、query embedding 缓存/批处理、超时与降级）；② 中文 v0 单独调参并扩题（rerank 模型/候选/top_n 重新搜索，不照搬 BEIR 配置）；③ 文档聚合按场景配置 doc cap 或父块扩展；④ 多 trial 稳定性 + 生产 shadow replay；⑤ 探索 local cross-encoder/Contextual Retrieval（合规前提）。

## 6. 与生产环境差异及影响

| 维度 | 本次 rerank 评测 | 生产 | 影响 |
|---|---|---|---|
| 召回实现 | 沙盒精确余弦+内存 BM25；候选并集≤40/60/100 | Milvus v2 ANN+BM25 sparse + PG 回查 + 授权 filter | 生产 #97 vs 沙盒 #89 差 -0.38pp 不显著；ANN 近似有少量 hit 翻转（prodOnly 715/820/821；sandboxOnly 1179/623） |
| 查询向量 | 缓存命中（0 API，0ms） | 在线每次实时调 embedding API | 官方 P95 422ms（#89）/700ms（#97）低估在线延迟；冷查询含 rerank P95 1000ms |
| rerank 默认状态 | eval_spec 显式开启 qwen3-rerank top40/50 | 默认 `knowledge_rerank_enabled=false` | 不灰度开启则线上无收益；生产开启前需先解决 P95 700ms>500ms |
| 成本 | tokens 1.21M–3.26M/300 题（#97 1.95M，#103 0.18M/38题） | 按量计费、无预算告警 | token 随候选/top_n 近线性增长；需预算/限额/分级启用 |
| 数据合规 | 候选文本（title+section+content）发外部 DashScope | 外部 API 数据出域需合规评估 | 内部文档需评估出域或改本地交叉编码器 |
| 可观测 | trace 记录 rerank used/fallback/error/model/tokens/latency | 线上指标/告警/降级未接 | 生产需补 fallback 率/延迟告警与按租户开关 |
