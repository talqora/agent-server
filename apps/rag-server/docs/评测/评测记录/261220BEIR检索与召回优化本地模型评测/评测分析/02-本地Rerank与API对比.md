# 02 · 本地 Rerank 与 API Rerank 对比

> 所属：[README](../README.md) ｜ 总览：[00-总览与指标口径](./00-总览与指标口径.md) ｜ 测试方案：[../00-测试方案与场景确认/00-测试方案与口径.md](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ 原始归档：[../archive/README.md](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

本分篇回答：**在 261219 的 BEIR rerank 场景矩阵里，把 API 组合（text-embedding-v4 + qwen3-rerank/gte-rerank-v2）换成本地组合（qwen3-embedding:0.6b + Qwen3-Reranker-0.6B）后，rerank 场景的质量/延迟差多少。**

流程：`run_local_beir.py` 创建 11 个本地 rerank run（sandbox hybrid+title，k15/k20/k25/k30/k50 候选，top_n 20/30/40/50，doc0/1/2，以及 production hybrid+title+doc1）→ `rag-eval-worker` 用本地 embedding 建向量、按原配置融合候选，再调本机 llama-server `/v1/rerank` 的 `Qwen3-Reranker-0.6B` 对候选池 top_n 打分 → top10 写 PG → 导出 archive；`postprocess.py` 对 261219 同配置 API run（qwen3-rerank 为主，另有 gte-rerank-v2 两个模型对照槽位）做同题配对 Bootstrap。本地 reranker 按 query/doc 做进程内确定性缓存，跨 run 重复 query/doc 时不再调模型，trace `cache_hits/computed_docs` 记录；质量打分与全量一致，但延迟/调用量需分成冷请求（#114）与缓存命中 run。

**结论**：本地 reranker 对同 Embedding 的指定本地基线有显著增益（#107→#117 +4.44pp、#111→#124 +4.69pp，p=0.001），但 11 个 vs API qwen3-rerank 的同配置配对 nDCG@10 全部更低（-1.34~-3.07pp，其中 6 组 p<0.05，k20 五组全部显著）；相对 API gte-rerank-v2 的 2 个配对逐对为 +0.73pp（p=0.496）/-0.24pp（p=0.826），均不显著；本地最佳为生产 rerank #124 76.62%（对应 API #97 78.27%，-1.65pp，p=0.101 不显著）。延迟上本地 rerank 冷请求 P95 ~1.45s，明显高于 API rerank run P95 356–466ms。**各组检索配置不同，不做分组均值。**

## 1. 一页速览（结论先行）

| 项 | 内容 |
|---|---|
| 检查点 | 本地 rerank 场景矩阵 vs 261219 API rerank 场景的质量/延迟差距 |
| 通过标准 | 无硬性通过线；同配置同题配对，报告 Δ/CI/p、候选/top_n/doc cap 网格、切片与失败案例 |
| 结论 | 本地 rerank 对同 Embedding 指定基线 +4.44~+4.69pp 显著；vs API qwen3 的 11 个同配置配对逐对 -1.34~-3.07pp（6 组显著，k20 五组均显著）；vs API gte 仅 2 个同配置配对，+0.73pp（p=0.496）/-0.24pp（p=0.826）均不显著；**不做分组均值** |
| 能说明 | Qwen3-Reranker-0.6B（Q8_0/llama.cpp）能显著改善本地候选排序；在 2 个 vs gte 配对中差异不显著，在 11 个 vs qwen3 同配置配对中逐对低 -1.34~-3.07pp（6 组显著）；不能用一个均值概括 |
| 不能说明 | 不能精确拆出“reranker 单独差多少”（rerank 组同时换了 embedding；见 01 的纯 embedding 组）；不能把单个 grid 点差异当普遍规律；不能代表中文/生产并发 |

## 2. 检查点与判定口径

- 数据/切分：BEIR SciFact 300 题 / 5,183 docs / 12,281 v1 chunks（与 261219 一致；`splitter-v1`/`builtin-v1` 未改）。
- Rerank 输入：融合后候选并集排序取 `min(top_n, 并集)` 个，按 `title+section+content` ≤2000 字符发送本地 `/v1/rerank`；`fail_open=true`、`timeout_ms=3000`、`concurrency=4`（option 与 261219 一致；本地评测运行时 `EVAL_CASE_CONCURRENCY=1` 防止单流 GPU 排队超时，见 04）。
- 指标：nDCG@10、Hit@1/@3/@5/@10、Recall@10、MRR、MAP、EvidenceRecall@10、零命中；paired bootstrap 1000 次（local−api）。
- 配置一致性：除 `provider/model/base_url` 与 `embedding_model` 外，20 组比较 config 完全一致（`configDiffsExpectedOnlyModel={}`）；#49/#96 是 API gte 专用槽位，映射到同配置本地 #114/#115 做对照；本地只有一个 rerank 模型，无法复现 qwen3-vs-gte 模型间对照，但可分别与两者对照。

## 3. 实际执行流程与证据

### 3.1 11 组本地 vs API qwen3 对照

| 本地 run（config） | API 对照 | nDCG@10 local / API (Δ) | p | Hit@10 L/A | Recall@10 L/A | MRR L/A | EvRecall@10 L/A | 零命中 L/A |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| local_rerank_k50_tn50_doc1 (#114) | #45 rerank_qwen3_k50 | 0.7646 / 0.7780 (-1.34pp) | 0.1998 | 0.8933 / 0.9000 | 0.8852 / 0.8892 | 0.7315 / 0.7485 | 0.6161 / 0.6084 | 32 / 30 |
| local_rerank_k20_tn50_doc1 (#115) | #46 rerank_qwen3_best | 0.7582 / 0.7849 (-2.67pp) | **0.011** | 0.8767 / 0.9100 | 0.8674 / 0.9003 | 0.7291 / 0.7541 | 0.6042 / 0.6258 | 37 / 27 |
| local_rerank_k20_tn20_doc0 (#116) | #56 rerank_qwen3_doc0 | 0.7440 / 0.7747 (-3.07pp) | **0.006** | 0.8533 / 0.8800 | 0.8391 / 0.8657 | 0.7202 / 0.7533 | 0.7998 / 0.8184 | 44 / 36 |
| local_rerank_k20_tn40_doc1 (#117) | #89 k20_tn40 | 0.7582 / 0.7865 (-2.83pp) | **0.008** | 0.8767 / 0.9100 | 0.8674 / 0.9003 | 0.7291 / 0.7563 | 0.6042 / 0.6258 | 37 / 27 |
| local_rerank_k15_tn30_doc1 (#118) | #90 k15_tn30 | 0.7550 / 0.7798 (-2.48pp) | **0.015** | 0.8700 / 0.8900 | 0.8614 / 0.8816 | 0.7261 / 0.7538 | 0.6012 / 0.6044 | 39 / 33 |
| local_rerank_k25_tn40_doc1 (#119) | #91 k25_tn40 | 0.7625 / 0.7810 (-1.85pp) | 0.0769 | 0.8833 / 0.9067 | 0.8752 / 0.8970 | 0.7316 / 0.7499 | 0.6099 / 0.6181 | 35 / 28 |
| local_rerank_k30_tn40_doc1 (#120) | #92 k30_tn40 | 0.7631 / 0.7815 (-1.84pp) | 0.0799 | 0.8867 / 0.9067 | 0.8786 / 0.8987 | 0.7314 / 0.7498 | 0.6133 / 0.6190 | 34 / 28 |
| local_rerank_k30_tn50_doc1 (#121) | #93 k30_tn50 | 0.7640 / 0.7794 (-1.54pp) | 0.1339 | 0.8900 / 0.9000 | 0.8819 / 0.8920 | 0.7317 / 0.7489 | 0.6136 / 0.6106 | 33 / 30 |
| local_rerank_k20_tn40_doc0 (#122) | #94 k20_tn40_doc0 | 0.7484 / 0.7739 (-2.55pp) | **0.017** | 0.8567 / 0.8833 | 0.8418 / 0.8687 | 0.7257 / 0.7504 | 0.8053 / 0.8187 | 43 / 35 |
| local_rerank_k20_tn40_doc2 (#123) | #95 k20_tn40_doc2 | 0.7549 / 0.7809 (-2.60pp) | **0.019** | 0.8700 / 0.8933 | 0.8584 / 0.8820 | 0.7280 / 0.7545 | 0.7690 / 0.7741 | 39 / 32 |
| local_production_hybrid_title_rerank (#124) | #97 production_hybrid_title_rerank | **0.7662** / 0.7827 (-1.65pp) | 0.1009 | 0.8933 / 0.9133 | 0.8831 / 0.9037 | 0.7352 / 0.7502 | 0.6159 / 0.6220 | 32 / 26 |

> 注：11 个 rerank 配置的 candidate_k/top_n/doc cap 不同，**不做均值汇总**；上表逐对列出同配置 API 与本地指标。

### 3.2 vs API gte-rerank-v2 对照

| 本地 run | API 对照 | nDCG@10 local / API (Δ) | p | Hit@10 L/A | Recall@10 L/A | MRR L/A | EvRecall@10 L/A |
|---|---|---:|---:|---:|---:|---:|---:|
| local_rerank_k50_tn50_doc1 (#114) | #49 rerank_gte_k50 | 0.7646 / 0.7573 (**+0.73pp**) | 0.4955 | 0.8933 / 0.8767 | 0.8852 / 0.8629 | 0.7315 / 0.7284 | 0.6161 / 0.6161 |
| local_rerank_k20_tn50_doc1 (#115) | #96 rerank_gte_k20_tn50 | 0.7582 / 0.7606 (-0.24pp) | 0.8262 | 0.8767 / 0.8833 | 0.8674 / 0.8696 | 0.7291 / 0.7308 | 0.6042 / 0.6228 |

> 注：两个配对的候选/top_n 配置不同，**不做均值汇总**。

> 本地 Qwen3-Reranker-0.6B 与 API gte-rerank-v2 的两个配对都无显著差异（p=0.50/0.83）：#114 vs #49 +0.73pp、#115 vs #96 -0.24pp；两个配置方向相反，不能平均成“整体持平”，只能说明这两个配置下未观察到显著差异。vs API qwen3-rerank 的 11 个同配置配对逐对低 -1.34~-3.07pp（6 组显著）。

### 3.3 本地 rerank 对本地基线的增益（同 Embedding）

| 基线 → 候选 | nDCG@10 基线→候选 (Δ, p) | Hit@10 Δ (p) | MRR Δ (p) | EvRecall@10 Δ (p) |
|---|---|---|---|---|
| local_hybrid_title (#107) → local_rerank_k20_tn40_doc1 (#117) | 0.7138 → 0.7582 (**+4.44pp**, 0.001) | +4.33pp (0.007) | +4.04pp (0.011) | **-17.28pp (0.001)** |
| local_hybrid_title_docagg (#108) → #117 | 0.7237 → 0.7582 (**+3.45pp**, 0.012) | +2.33pp (0.157) | +3.82pp (0.018) | +1.19pp (0.378) |
| local_production_hybrid_title_doc1 (#111) → local_production_hybrid_title_rerank (#124) | 0.7192 → 0.7662 (**+4.69pp**, 0.001) | +3.67pp (0.007) | +5.01pp (0.003) | +1.11pp (0.434) |

- 与 261219 API 结果同样的权衡：doc1 去重提升文档级排序但压低 EvidenceRecall（#107 无 doc cap 0.7770 → #117 doc1 0.6042，-17.28pp p=0.001；doc0 本地 #122 EvRecall 0.8053、doc2 #123 0.7690，与 API 同模式）；#124 生产 doc1 的 EvRecall 0.6159 vs 本地生产 no-rerank #111 0.6048（+1.11pp 不显著）。
- 本地 rerank grid 内部：k50/tn50 #114 0.7646、k30/tn50 #121 0.7640、k30/tn40 #120 0.7631、k25/tn40 #119 0.7625、k20/tn50 #115 / k20/tn40 #117 0.7582；本地模型下 k30/k50 候选池略好，但本地 grid 内部未做配对显著性（探索性）；#121/#114 差异很小。

### 3.4 切片与案例

- 代表切片：
  - `local_rerank_k20_tn40_doc1` (#117) vs API #89：multi_gold nDCG 0.7237 vs 0.7212（Hit@10 均 1.0）、entity_abbr 0.7442 vs 0.7597（Hit@10 0.8739 vs 0.8919）、negation_polarity 0.7626 vs 0.7902（Hit@10 0.9065 vs 0.9252）。multi_gold 本地略好，但实体/否定切片落后。
  - `local_production_hybrid_title_rerank` (#124) vs API #97：multi_gold 0.7151 vs 0.7249（Hit@10 1.0）、entity 0.7435 vs 0.7590、negation 0.7700 vs 0.7973；本地生产 rerank 也在实体/否定切片落后。
  - `local_rerank_k50_tn50_doc1` (#114) vs API #45：multi_gold 0.7325 vs 0.7194（本地 +1.31pp）、entity 0.7539 vs 0.7518、negation 0.7614 vs 0.7854；与整体差距模式一致（negation 差距最大）。
- 代表逐题案例（详见 [03-逐题差异与失败案例归因](./03-逐题差异与失败案例归因.md) 与 `archive/evidence_chain_audit.json`）：
  - case 1278（#117 vs #89）：问题“The treatment of cancer patients with co-IR blockade does not cause any adverse autoimmune events.”，gold=11335781；本地 rank 未进 top10（ndcg=0，F-RECALL），API rank1（ndcg=1）；本地 top1 为 49432306（score 0.82），API top1 为 gold（0.3894）。
  - case 268（#124 vs #97）：本地 ndcg=1.0（gold 970012 rank1，score 0.9974）vs API 0.3869（gold rank5）；本地更好。
  - case 859（#124 vs #97）：本地 gold rank1（0.991）vs API rank2，ndcg 1.0 vs 0.6309。

### 3.5 调用量、缓存与延迟

- 本地 rerank 全批（11 个 run）汇总：真实模型调用 `rerank_calls=683`，模型 tokens 4,252,264，trace `cache_hits=101,080`、`computed_docs=16,642`，`rerank_fallback=0`（`archive/local_rerank_cache_summary.json`）。
- 冷 run #114（k50/tn50）：300/300 题调用本地模型，`computed_docs=15,000`（平均 50 doc/query）、tokens 3,828,632、trace `cache_hits=0`；rerank 延迟 P50/P95=1242/1448ms，检索 P50/P95=1262/1476ms（含缓存热 query embed）；对比 API #45 检索 P50/P95=292/466ms。
- 缓存命中 run 如 #115/#117 `cache_hits=10,190 / computed_docs=0`，延迟 P95 19–20ms；#121 `computed_docs=177`、tokens 45,186、P95 73ms；#124 `cache_hits=8,583 / computed_docs=1,465`、tokens 378,446、检索 P95 617ms（rerank avg 120ms）。这些 run 的延迟/tokens 不代表冷模型单请求延迟；质量打分不受缓存影响（确定性分数）。
- 直接模型基准（无客户端缓存，40 docs ≤700 chars，top_n=40，9,492 tokens/req）：本地 llama-server c1 P50/P95=838.6/899.3ms，c5 P50/P95=4159.9/4276.8ms（排队、吞吐不增加）；API 261219 冷查询 rerank（c1，20 probes）P50/P95=300/513ms（`archive/local_model_latency_benchmark.json`）。本地 rerank 单请求约慢 1.7–2.8 倍，且高并发排队更明显。

## 4. 失败案例与归因

- 本地 rerank 场景退化主要集中在 `entity_abbr` / `negation_polarity` 切片的 Hit@10；可见本地 reranker 对实体/否定语义的区分弱于 qwen3-rerank。案例 1278（否定题“does not cause any adverse autoimmune events”）本地完全未命中 top10，API 命中；与 negation 切片差距一致。
- **不能全部归因于 reranker**：rerank 组同时更换了 Embedding（01 表明纯 Embedding 逐对 dense -6.25/-6.33pp、hybrid+title -0.61~-1.54pp，且各组配置不同不做均值），所以本地 vs API qwen3 的 11 个配对逐对差距（-1.34~-3.07pp）是“本地 embedding 较弱 + 本地 reranker 相对 qwen3 较弱”的合成效果；本地 reranker 相对同 Embedding 指定基线的 +4.44~+4.69pp 增益是同一 Embedding 下的净效果。
- 与 gte 的两组逐对不显著（+0.73pp / -0.24pp），只能说明这两个配对配置下未见显著差异（不能平均或外推为“所有配置同档”）；由于同时换 Embedding，不能下“本地 reranker 强于/弱于 gte”的严格单变量结论。

## 5. 限制、反例与下一步

1. **混杂因素**：rerank 组的逐对差距（-1.34~-3.07pp）无法拆分 embedding/reranker 各自占比；需另设“本地 Embedding + API qwen3-rerank”或“API Embedding + 本地 reranker”的桥接对照（受外部 API 额度/离线条件限制，本批未做）。
2. **缓存影响延迟口径**：本地进程内缓存使后 10 个 rerank run 的延迟/tokens 多数为缓存命中口径；冷模型质量结论不受影响，延迟请以 #114 冷 run、直接基准与说明为准。
3. **并发/超时**：API 原批次 concurrency=5、timeout=3000ms；本地单流 GPU 下并发 5 会排队超时（#113 曾出现 rerank timeout after 3000ms fallback，人工中止），故本地 rerank 组运行时 `EVAL_CASE_CONCURRENCY=1`；本批不对本地模型做高并发生产承诺。
4. **下一步**：若本地模型要替代 API，优先尝试更强本地模型（Embedding-4B / Reranker-4B 或更高精度/其他框架），并在相同 BEIR 评测口径与直接冷延迟基准上复验；本地 rerank 的调用缓存、并发队列与硬件资源需单独做容量测试；中文/生成/端到端另开记录。
