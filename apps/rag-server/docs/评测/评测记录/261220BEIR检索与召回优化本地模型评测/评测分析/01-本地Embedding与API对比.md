# 01 · 本地 Embedding 与 API Embedding 对比（仅换 Embedding 组）

> 所属：[README](../README.md) ｜ 总览：[00-总览与指标口径](./00-总览与指标口径.md) ｜ 测试方案：[../00-测试方案与场景确认/00-测试方案与口径.md](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ 原始归档：[../archive/README.md](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

本分篇只回答：**在 BEIR SciFact 上，把向量模型从 API `text-embedding-v4` 换成本地 Ollama `qwen3-embedding:0.6b`，检索质量差多少**。

流程：本机 `run_local_beir.py` 创建非 rerank 本地 run（`local_bm25`/`local_dense`/`local_hybrid_title`/`local_hybrid_title_docagg`/`local_hybrid_title_doc_rrf`/`local_production_dense`/`local_production_hybrid_title_doc1`）→ `rag-eval-worker` 在 BEIR 12,281 个 v1 chunks 上用本地 Ollama 重新生成向量（首次真实调用，后续同文本 SQLite 缓存命中）→ 按 261219 同配置做 dense/BM25/等权 RRF/doc_rrf/doc1 → top10 写 PG → 导出 archive；与 261219 对应 API run（同数据集/同切分/同参数，仅 Embedding 模型不同）逐题配对比较。

**结论**：本地 Embedding 在纯 dense 上显著弱于 API（nDCG@10 0.6512 vs 0.7137，-6.25pp，p=0.001），在生产 dense 上也一致（-6.33pp，p=0.001）；加上 BM25 与标题后差距缩小到 -0.61~-1.54pp、统计不显著（p=0.10–0.46）；BM25-only 对照完全一致（0 差异）。本地 Embedding 的冷查询延迟明显优于 API（P50 18.7ms vs 149ms），但首次全量建索引耗时 ~5 分钟/套。

## 1. 一页速览（结论先行）

| 项 | 内容 |
|---|---|
| 检查点 | 仅替换 Embedding 模型（不启用 rerank）时，BEIR 文档级/证据级检索差距 |
| 通过标准 | 无硬性通过线；要求同配置配对对照，报告 Δ/95%CI/p、切片与失败案例，不能外推 |
| 结论 | 本地 Embedding 纯 dense 显著退化（-6.25pp nDCG，p=0.001；-6.33pp 生产 dense）；hybrid+title 系列差距缩小到 -0.61~-1.54pp 且不显著；6 个非 rerank 配对配置各异，**不做均值**，逐对见 3.1/3.2 |
| 能说明 | 本地 Qwen3-Embedding-0.6B（Q8_0/Ollama/1024d）相对 text-embedding-v4 在 BEIR 英文科学摘要上的纯向量的差距及标题/BM25 的弥补程度 |
| 不能说明 | 不能说明本地模型在中文/其他语料同样差距；不能说明 Reranker 对差距的贡献（见 02）；不能把 API 缓存热的 0 token 成本当在线成本 |

## 2. 检查点与判定口径

- 数据：BEIR SciFact 300 题 / 5,183 docs / 12,281 v1 chunks（`splitter-v1` 800/100 字符）；切片 entity_abbr=111、negation_polarity=107、multi_gold=23。
- 指标：doc 级 nDCG@10、Hit@1/@10、Recall@10、MRR、MAP、零命中；证据级 EvidenceRecall@10；同题 300 题 paired bootstrap 1000 次（Δ=local−api，95% CI，p）。
- 控制变量：同配置（仅 embedding_model 不同）；`local_bm25` 不调用 embedding，作为平台/流程对照；模型端点/维度：本地 `qwen3-embedding:0.6b`（1024d，Ollama）vs API `text-embedding-v4`（1024d）。
- 延迟/索引口径：本地首次真实嵌入 tokens/耗时来自 `index_build.cache` 与 `metrics.tokens`（Ollama usage）；API BEIR 索引因历史缓存命中 tokens=0，二者索引耗时不可直接当作冷模型对比；模型单组件延迟另见 `archive/local_model_latency_benchmark.json`。

## 3. 实际执行流程与证据

### 3.1 场景与结果对照（与 261219 API 同配置）

| 本地 run | API 对照 | 配置 | nDCG@10 local / API (Δ) | p | Hit@10 local / API | Recall@10 local / API | MRR local / API | EvRecall@10 local / API | 零命中 local / API |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| local_bm25 (#105) | #72 | BM25，无 title | 0.6140 / 0.6140 (0.00pp) | 1.0 | 0.7633 / 0.7633 | 0.7412 / 0.7412 | 0.5833 / 0.5833 | 0.6687 / 0.6687 | 71 / 71 |
| local_dense (#106) | #73 | dense 无 title | 0.6512 / 0.7137 (**-6.25pp**) | **0.001** | 0.7733 / 0.8367 | 0.7641 / 0.8216 | 0.6182 / 0.6872 | 0.7042 / 0.7763 | 68 / 49 |
| local_hybrid_title (#107) | #74 | hybrid+title | 0.7138 / 0.7286 (-1.48pp) | 0.1029 | 0.8333 / 0.8700 | 0.8153 / 0.8477 | 0.6886 / 0.6988 | 0.7770 / 0.7931 | 50 / 39 |
| local_hybrid_title_docagg (#108) | #75 | hybrid+title+doc1 | 0.7237 / 0.7358 (-1.21pp) | 0.2098 | 0.8533 / 0.8800 | 0.8436 / 0.8664 | 0.6909 / 0.7004 | 0.5923 / 0.6085 | 44 / 36 |
| local_hybrid_title_doc_rrf (#109) | #76 | hybrid+title+doc_rrf | 0.6936 / 0.6997 (-0.61pp) | 0.4605 | 0.8133 / 0.8100 | 0.7874 / 0.7826 | 0.6718 / 0.6828 | 0.7804 / 0.7795 | 56 / 57 |
| local_production_dense (#110) | #77 | production dense v1 | 0.6357 / 0.6990 (**-6.33pp**) | **0.001** | 0.7567 / 0.8133 | 0.7413 / 0.7982 | 0.6057 / 0.6754 | 0.6865 / 0.7541 | 73 / 56 |
| local_production_hybrid_title_doc1 (#111) | #78 | production hybrid+title+doc1 | 0.7192 / 0.7346 (-1.54pp) | 0.1029 | 0.8567 / 0.8833 | 0.8459 / 0.8678 | 0.6851 / 0.7007 | 0.6048 / 0.6168 | 43 / 35 |

### 3.2 逐对差异与切片（不做分组均值）

- 6 个非 rerank（不含 BM25）配对覆盖 dense/hybrid+title/doc1/doc_rrf/production，**检索配置不同，不能取分组均值**；逐对 nDCG@10 为：dense #106 -6.25pp（p=0.001）、生产 dense #110 -6.33pp（p=0.001）、#107 -1.48pp（p=0.103）、#108 -1.21pp（p=0.210）、#109 -0.61pp（p=0.461）、#111 -1.54pp（p=0.103）；完整每项指标见上表 3.1 与总览 5.1/5.2。
- 纯 dense 的差距显著且系统（dense：-6.25pp / p=0.001；production dense：-6.33pp / p=0.001）；混合检索+标题后差距大幅缩小（-0.61~-1.54pp 且不显著），说明本地 embedding 的语义排序较弱，但 BM25+标题可将部分差距弥补。
- 切片（代表 run）：
  - `local_dense` vs #73：multi_gold nDCG 0.5936 vs 0.6593（Hit@10 0.8696 vs 0.9565）；entity_abbr 0.6615 vs 0.6799（Hit@10 0.7748 vs 0.8018）；negation_polarity 0.6360 vs 0.6809（Hit@10 0.7477 vs 0.8037）。三个切片本地均落后。
  - `local_hybrid_title` vs #74：multi_gold nDCG 0.5789 vs 0.5752（Hit@10 0.9130 vs 1.0000）；entity_abbr 0.6997 vs 0.7311（Hit@10 0.7928 vs 0.8559）；negation 0.7002 vs 0.7243（Hit@10 0.8318 vs 0.8785）。差距集中在 entity/negation Hit@10。
  - `local_production_dense` vs #77：三个切片均落后（multi_gold nDCG 0.5955 vs 0.6593；entity 0.6310 vs 0.6799；negation 0.6012 vs 0.6612）。
  - `local_production_hybrid_title_doc1` vs #78：multi_gold nDCG 0.6349 vs 0.6233（本地略高），entity 0.7086 vs 0.7137，negation 0.7195 vs 0.7387。
- 逐题翻转（hit10）：`local_dense` vs #73 具体哪些题降/升见 `archive/evidence_chain_audit.json` 与 03 分篇；dense 生产/沙盒退化均 p=0.001。

### 3.3 延迟与索引成本（与质量分开看）

| 指标 | 本地（qwen3-embedding:0.6b） | API 261219 参考（text-embedding-v4） | 说明 |
|---|---|---|---|
| 冷查询单次（直接 API 基准） | c1 P50/P95 **18.7 / 23.6ms**（首调冷加载 max 2.6s）；c5 P50/P95 78.3 / 79.9ms（wall 473ms） | 冷查询 c1 P50/P95 149 / 403ms；c5 P50/P95 159 / 328ms（`archive/cold_query_latency.json`） | 本地 warm embedding 明显更快；首调有 2.6s 模型加载冷启动 |
| Sandbox dense 单 run 检索延迟 | P50/P95 49/54ms（含 300 条查询真实冷嵌入 6,251 tokens） | P50/P95 2/3ms（261219 BEIR 查询缓存热） | 不是同缓存口径；API BEIR 查询向量缓存命中 0 tokens |
| 索引首次构建（12,281 chunks） | dense：build 295.2s，embed tokens 1,765,310（183 chunks/s，本地无计费）；hybrid title：build 294.7s，tokens 2,034,783 | BEIR 261219 索引全命中历史 SQLite 缓存：build ~1.0–1.4s、tokens=0 | API 为缓存热复用，不可与本地冷建索引直接比延迟；本地 18 run 后续同模型缓存命中 build ~1.0–1.5s |
| 本批 embedding 调用 | 首次：索引 3,800,093 + 查询 6,251 tokens；其余 run cache hits 300/300 | 全部 261219 BEIR runs 查询/索引缓存 0 新 tokens | 本地 tokens 来自 Ollama usage，非计费 |

## 4. 失败案例与归因（代表）

- **case 768（local_dense vs #73）**：问题“Mercaptopurine is anabolized into the inactive methylmercaptopurine by thiopurine methyltrasnferase (TPMT)”，gold=6421792；本地 top10 未命中（ndcg 0），API rank1 命中（ndcg 1）；本地 top1 为 12622860（score .5385），API top1 为 gold（.5584）。归因类别：本地 F-RERANK（gold 在候选并集但未进 top10）；说明是向量排序问题而非候选缺失。
- **case 535（local_dense vs #73）**：gold=39368721；本地 F-RECALL（top10 未命中），API rank1 命中；本地 top1 27428509（.5941），API top1 gold（.5443）。例：语义相关性上 API 向量更能拉近 gold。
- **case 388 为本地相对 API 的正例**：local ndcg 0.6309 vs API 0；本地 top3 找到 gold 1148122，API 未进 top10（F-RERANK）。
- **case 690（local_hybrid_title vs #74）**：gold=18750453；本地 F-FUSION（候选并集有但 top10 未进），API rank1 .0295 命中；说明融合后排序本地仍弱。
- 正例：**case 185** 本地 hybrid ndcg 0.6309 vs API 0（API F-FUSION）；本地 top2 命中 18340282。
- 归因边界：这些逐题差异是本地 vs API Embedding 的模型差异，不涉及 chunk 切分（v1 同切分）、也不涉及 reranker（这些 run 无 rerank）。

## 5. 限制、反例与下一步

1. 仅 BEIR 英文科学摘要 300 题；不能外推中文业务；`multi_gold` n=23 仅趋势。
2. API 对照为 261219 归档；其索引/查询向量多数缓存命中（tokens=0），索引成本/延迟只作流程对照；冷延迟见直接基准。
3. 本地 Embedding Q8_0/Ollama；首调 2.6s 加载冷启动；Ollama 目前占用约 5.8GB 内存（32K ctx），生产需评估上下文/内存配置。
4. 下一步：若要追平 API 质量，优先测试 Qwen3-Embedding-4B（Q4/MLX）或更大模型/其他本地 embedding，保持同 BEIR 评测口径；中文/其他语料需独立扩题验证。
