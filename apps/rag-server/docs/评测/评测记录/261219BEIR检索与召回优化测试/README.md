# 261219 BEIR 检索与召回优化测试（优化实现 + 新一轮评测）

> 运行日期：2026-12-19 ｜ 数据集：BEIR SciFact v1.1 / schema 3.0（dataset_id=3，seed_hash `0af6ee826e00d764`；300 queries / 5,183 docs / 12,281 chunks / slices `entity_abbr=111, negation_polarity=107, multi_gold=23`）
> 向量模型：**DashScope `text-embedding-v4`（1024 维，cosine）——官方 30 组 run（20 BEIR + 10 中文 v0）严格统一，未换模型**；BEIR 续跑索引/查询向量全部命中同模型 SQLite 缓存（`embedding_tokens=0`），中文 v0 真实新嵌入索引 970,357 tokens（#98 418,270 + #99 552,087）+ 查询 844 tokens（#98 781 + #101 3 题 63）；向量确由该模型生成
> 其他模型：**Rerank `qwen3-rerank`（主）/ `gte-rerank-v2`（对照）——BEIR 13 个 rerank run 与中文 #103（共 14 个）均实际调用（fallback=0），token 单列**；推理 `deepseek-chat`、裁判 `qwen-plus`、LLM 改写 `deepseek-chat` **未调用（仅配置留痕）**
> 目标：`sandbox_baseline`（精确余弦/BM25/RRF/rerank/后处理）与 `production_knowledge`（真实 Milvus v2 + PG + 授权 filter，隔离评测租户）
> 额外数据集：`zh-business-golden-v0`（38 题中文探索集，doc 级 gold、无人工证据 span；已补 dense/hybrid/rerank，独立批次不与 BEIR 横比）；另含真实冷查询延迟基准（生产 v2+真实 embedding API）
> 规范依据：[`prompt.md`](../prompt.md) §3.1.1/§5.2/§6/§7 ｜ 结果摘要（充值后续跑后）：**BEIR 最高 #89(k20/tn40) nDCG@10 78.65%、Hit@10 91.00%、Recall@10 90.03%、MRR 75.63%、零命中 9.0%（27/300）**（**以上 BEIR 结果均在 `splitter-v1` 旧切分上取得，不含 `splitter-v2` 收益，见下方“评测业务逻辑”必读**；与 #46 78.49% 差 +0.16pp p=1.0 不显著；相对 #33 基线 72.86% +5.79pp，按逐题结果重算 p=0.001、未列入 29 组 comparisons）；生产 rerank #97 78.27%/Hit 91.33%，**P95 700ms（缓存热查询）超 500ms**；中文 v0 dense_v1 96.86%、hybrid+rerank #103 95.14%/Hit 100%（v2 dense #99 显著低于 v1 -10.31pp p=0.001）；冷查询 P95 792ms（无 rerank）/1000ms（含 rerank）未达 ≤500ms

## 评测业务逻辑与实际生效配置（必读 / 更正）

> **必须先看的边界**：本轮代码新增了 `DocumentIR`（`parser.py`）与 `splitter-v2`（`splitter.py`），但 **BEIR 20 个官方 run（含生产 #77/#78/#97）全部固定使用 `splitter-v1`（800/100 字符，12,281 chunks）**；`index_version=v2`（#78/#97）只是 Milvus 集合 schema/BM25 sparse，**不是** `splitter-v2`。因此 **BEIR #89 78.65% / #97 78.27% 等结果只代表旧 v1 切分上的检索链路优化（hybrid/title/rerank/doc cap/生产接入），不含任何 chunk 切分优化收益**；`splitter-v2` 未在 BEIR 上跑过检索评测（只有离线派生统计 5,746 chunks），这是本轮测试设计缺口。

| 维度 | 本次评测实际执行 | 实际生效的优化代码 / 结论 |
|---|---|---|
| 任务类型 | retrieval-only：不生成答案、不调用裁判、不调用 LLM 改写；逐题计算文档级 + BEIR 证据级检索指标 | 不是端到端问答/生成质量评测 |
| 执行路径 | `sandbox_baseline`：进程内 `SandboxExactTarget`（精确余弦/内存 BM25/RRF/DashScope rerank/packer，读取 SQLite 向量缓存）；`production_knowledge`：隔离评测租户 PG + Milvus v1/v2 集合 + 真实 `KnowledgeRetriever.retrieve_for_agent`（索引由 eval target 写入，未走生产上传/COS/解析/状态机） | 生产目标验证统一 retriever/BM25/rerank 路径；生产 ingestion 全链路未在本轮跑 |
| BEIR 20 组（#72–#78、#45/#46/#49/#56、#89–#97） | 全部 `parser=builtin-v1`、`chunker_version=splitter-v1`、`chunk_size=800/chunk_overlap=100`、12,281 chunks；`include_section_path=false`；`index_version`：sandbox=v1，#78/#97 production=v2（仅 schema/BM25）；rerank 组 query=rule（只规范化极少数题，无 LLM） | **启用并验证**：hybrid/加权融合、title 进 search_text、rerank、doc cap、生产统一检索链路；**未启用**：`DocumentIR`/`splitter-v2` 切分、section_path、生产标题/BM25 全链路摄取 |
| 中文 v0 10 组（#83–#86、#98–#103） | `#83/#98` 为 `splitter-v1`；`#84–#86/#99–#103` 为 `document-ir-v2` + `splitter-v2`（4,816 chunks，含 title+section_path）；其余为 BM25/dense/hybrid/doc cap/rerank 对照 | **实际启用并测试了** `splitter-v2`（仅 38 题中文 v0；#99 dense v2 显著低于 v1 -10.31pp，p=0.001；#103 95.14% 仍低于 #98 96.86%） |
| 不能下结论 | BEIR 上 `splitter-v2`/DocumentIR 的收益或损失；BEIR 上切分+检索组合效果；生产上传摄取链路效果；LLM 改写/回答质量 | **不得把 BEIR 检索提升写成“切分优化收益”**；BEIR 切分优化尚未评测，需按 [chunk切分分析/02 E4](./chunk切分分析/02-chunk切分优化方向与实验方案.md) 补测（v1/v2 独立实验臂、重派生 gold_evidence）；**全部代码改动实际覆盖审计见 [代码改动说明/10-代码改动与实际评测覆盖审计.md](./代码改动说明/10-代码改动与实际评测覆盖审计.md)** |

**为什么这样测（原因与问题）**：原方案为了让 BEIR 20 组与旧基线 #29–#33 逐题可比、复用 v1 向量缓存、沿用由 v1 切分派生的 `gold_evidence`，把 BEIR 全部固定在 `splitter-v1`，只在中文 v0 新数据集上验证 `splitter-v2`（且只测了 38 题，连 BEIR 的 BM25-only v2 都未跑）。保留 v1 作为对照本身合理，但**只测 v1、不设 v2 实验臂**导致切分优化在 BEIR 上完全没有验证；这是设计错误，不能以“保持可比”替代对切分改动的评测。

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（261219 基准基线 #29–#33，`[现状已有]`）**：用户问题进入知识库对话或 Agent 群应答后，生产 `KnowledgeRetriever`（`rag-http`/`rag-worker` 进程内）直接用最后一条消息原文（群应答甚至用长消息的“头+中+尾”展示视图）调 `LlmClient.embed`（DashScope `text-embedding-v4`，1024 维）→ 在 Milvus 单路 dense 搜 top_k=6（`owner_user_id + kb_id` 过滤）→ PostgreSQL `rag.knowledge_base_chunks` 回查正文/标题 → 按分数排序塞进 prompt（预算 3000 字符，citations 在截断前生成）；摄取时 `parser.py` 只给纯文本，`splitter.py` 按 800/100 **字符**切块，只把正文送去 embedding，标题/章节不入检索文本；评测平台 v3 的沙盒只支持 dense/BM25/等权 RRF + `include_title`，生产目标只支持 dense。结果是 #33 最好 nDCG@10 72.86%、MRR 69.88%、零命中 13.0%，且已跑通的收益（标题/混合）只存在于评测沙盒，生产拿不到。

**改动后（`[改造]`/`[新增]`）**：查询先经过新增 `query_processor`（`rag_server/modules/knowledge/query_processor.py`，规则模式默认开启、LLM 模式可灰度）做去 @/空白规范化、长消息问题段抽取、查询类型识别、多轮主题补全与守卫校验；随后 `KnowledgeRetriever` 在 `retriever.py` 统一编排：`retriever.py` 做授权解析 → 并发调用 `KnowledgeChunkStore` 的 dense（`search_authorized`，Milvus 指定 `anns_field=vector`）与 v2 集合的 BM25 sparse（`search_authorized_sparse`，Milvus BM25 Function 从 `text` 字段生成 sparse）→ 在进程内做加权 RRF/可选文档级融合 → PostgreSQL 回查正文并做归属二次校验 → 新增 `rerank.py` 调用 DashScope rerank（超时 3000ms，非欠费错误 fail-open；欠费 `Arrearage` 立即熔断）→ 新增 `packer.py` 做去重、每文档最多 N chunk 聚合、可选相邻扩展/MMR/字符预算打包并只从保留块生成 citations。摄取侧 `parser.py` 新增 DocumentIR、`splitter.py` 新增结构/token-aware `splitter-v2`，`ingestion.py` 把 `search_text=标题+章节路径+正文` 写入 PG 新列（迁移 `j1e4f8a2b3c5`）与 Milvus v2 的 `text` 字段（供 BM25），`content` 仍只用于展示/引用；生产默认配置保持旧行为（新能力靠 feature flag/`eval_spec` 灰度开启）。评测侧 `spec.py/sandbox.py/targets.py/runner.py/report.py` 扩展记录并支持 hybrid 融合权重、文档聚合、rerank、查询处理、v2 索引/标题、分阶段延迟/token/fallback/citation 一致性。

**用户可见效果（口径与限制）**：充值后续跑完成后，BEIR SciFact 300 题单 trial 下最高 nDCG 配置为 #89（hybrid+title、candidate_k=20、`qwen3-rerank` top_n=40、doc1）nDCG@10 **78.65%**、Hit@10 91.00%、Recall@10 90.03%、MRR 75.63%，与 #46（k20/top50）78.49% 的 +0.16pp 不显著；生产 v2 + qwen3-rerank #97 达 nDCG 78.27%、Hit 91.33%、Recall 90.37%（与沙盒 #89 差 -0.38pp p=0.363 不显著），但 P95 700ms（查询向量缓存热）已超 500ms。中文 v0 补完 dense/hybrid/rerank：dense_v1 96.86%、v2 dense 86.55%（显著低于 v1，p=0.001）、v2 hybrid 90.98%、+doc1 91.92%、+rerank 95.14%（Hit 100%/MRR 93.42%），六项检索指标门禁在 v0 口径 PASS，但 v0 仍有证据/越权/注入/多轮/人工评估缺口。真实冷查询基准 P95 792ms（无 rerank）/1000ms（含 rerank）、并发 5 为 612ms，含外部 embedding ≤500ms 与纯检索 ≤200ms 目标均未达。限制：① 单数据集英文科学摘要 300 题单 trial + 中文 v0 38 题小样本；② 文档聚合=1 提升文档级覆盖但把 BEIR EvidenceRecall@10 从 79.31% 降到 62.58%（doc0 #94 81.87% 可换回但 Hit 88.33%，权衡见分析 03/08）；③ 欠费事故（#62–#68）与代码 bug #70 已留档排除，充值后续跑 #89–#103 全部 completed/fallback=0，复跑验证 #104 与 #89 差 -0.17pp；④ 生产 rerank 与冷查询延迟未达 SLO，默认仍关闭；⑤ 中文 v2 dense 显著下降的原因未分离，不能写“v2/标题提升中文检索”。

## 1. 一页速览（结论先行）

| 项 | 结论 |
|---|---|
| 优化落地 | 11 个优化方向全部落地到代码/配置/测试（注意：落地≠全部被评测覆盖，BEIR 官方 run 未启用 splitter-v2）：DocumentIR+结构切分 v2、查询理解/守卫/LLM 改写接口、加权 RRF/文档级融合、生产 Milvus v2 BM25+标题检索文本、DashScope rerank+欠费熔断、文档聚合/相邻扩展/MMR/预算打包/citations 一致、统一端到端检索流程与 trace、评测平台扩展与延迟/token 可观测、中文 golden v0 与验收脚本、配置开关与灰度默认不变 |
| 质量结果（BEIR 300 题） | dense 71.37%（#73）→ hybrid+title 72.86%（#74）→ +docagg 73.58%（#75）→ qwen3-rerank k50 77.80%（#45）→ k20/top50 78.49%（#46）→ **k20/top40 doc1 78.65%（#89，与 #46 差 +0.16pp p=1.0 不显著）**；优秀线（nDCG≥75/Hit≥88/Recall≥86/MRR≥73/零命中≤10%）全部通过；SOTA 线 MRR（75.63%<76%）与零命中（9.0%>8%）未达 |
| 生产链路 | v2 集合（text+BM25 sparse）+标题+hybrid 并行召回+doc1 #78：73.46%/Hit 88.33%/P95 389ms；+qwen3-rerank #97：**78.27%/Hit 91.33%/Recall 90.37%**（vs #78 +4.82pp p=0.001；vs 沙盒 #89 -0.38pp p=0.363；Hit 决策 295/300 一致），但 **P95 700ms（缓存热查询）超 500ms** |
| 中文 v0 | #98 dense_v1 96.86%/Hit 100%/MRR 96.14%；#99 dense v2+title 86.55%（vs #98 -10.31pp p=0.001 显著下降）；#103 hybrid v2+doc1+rerank 95.14%/Hit 100%/MRR 93.42%/P95 487ms（rerank tokens 183,888）；真实新嵌入索引 970,357 + 查询 844 tokens（#98 781 + #101 3 题 63）；v0 门禁指标 PASS 但证据/越权/注入/多轮/人工失败率未验收 |
| 冷查询 SLO | 真实 cold embedding（不缓存）+生产 KB38：无 rerank P50/P95 400/792ms（并发 1）、405/612ms（并发 5）；含 qwen3-rerank 781/1000ms；search P95 330–366ms + PG 17–29ms；**≤500ms 与 ≤200ms 目标均未达**（归档 `cold_query_latency.json`） |
| 严格性 | `archive/strict_audit.json`：官方 **30 个 run**（20 BEIR + 10 中文 v0）`allCompleted=true`、`allEmbeddingModelMatch=true`、`allEmbeddingDimMatch=true`、`allRerankNoFallback=true`；#62–#68 欠费降级与 #70 无效 run 已排除留档；复跑验证 #104（同 #89 spec）nDCG 78.48%（-0.17pp，±1pp 内） |
| 事故与续跑 | run #62 起 DashScope `400 Arrearage` 立即停止并留档；**2026-12-19 21:31+ 用户充值后**沿用原模型/原参数完成 #89–#103（rerank 网格剩余点、生产 rerank、中文 dense/hybrid/rerank），全部 completed/fallback=0；未再遇 429/欠费 |
| 证据与媒体 | `archive/`（30 run report/JSONL、strict_audit、comparisons 29 组、analysis_summary、evidence_chain、quota_interruption、exploration_runs_index、cold_query_latency、query_rewrite_raw、数据集快照、SHA256SUMS 78 文件）；`screenshots/` 21 张（00–10 欠费前 + 11–20 续跑后）+说明+SHA256SUMS；`videos/` 2 段连续录屏（01 16.8s 第一阶段 + 02 29.44s 充值后真实 rerank 复跑验证 #104→报告页浏览）+元数据+SHA256SUMS |

## 2. 官方 Run 一览（BEIR SciFact，全部 `text-embedding-v4` 1024d）

| 标签 | Run | Spec Hash | 目标/模式 | nDCG@10 | Hit@10 | Recall@10 | MRR | EvRecall@10 | 零命中 | P50/P95 检索 | Rerank 模型/tokens | Fallback |
|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| `bm25` | #72 | `72b0a175e7fae6e6` | sandbox / bm25 | 61.40% | 76.33% | 74.12% | 58.33% | 66.87% | 71 | 9/15ms | 未启用 / 0 | 0 |
| `dense` | #73 | `e599abf7523855ff` | sandbox / dense | 71.37% | 83.67% | 82.16% | 68.72% | 77.63% | 49 | 2/3ms | 未启用 / 0 | 0 |
| `hybrid_title` | #74 | `90662bb2de834c06` | sandbox / hybrid + title | 72.86% | 87.00% | 84.77% | 69.88% | 79.31% | 39 | 12/19ms | 未启用 / 0 | 0 |
| `hybrid_title_docagg` | #75 | `f30cf4ae179674f5` | 沙盒 hybrid + title + doc1 | **73.58%** | 88.00% | 86.64% | 70.04% | 60.85% | 36 | 12/20ms | 未启用 / 0 | 0 |
| `hybrid_title_doc_rrf` | #76 | `a9a4ac58b043612b` | 沙盒 hybrid + title + 文档级 RRF | 69.97% | 81.00% | 78.26% | 68.28% | 77.95% | 57 | 13/21ms | 未启用 / 0 | 0 |
| `rerank_qwen3_k50` | #45 | `b618e773e22c6639` | 沙盒 hybrid+title, k50, qwen3-rerank top_n50, doc1 | 77.80% | 90.00% | 88.92% | 74.85% | 60.84% | 30 | 292/466ms | qwen3-rerank / 2,959,124 | 0 |
| `rerank_qwen3_best` | #46 | `22f812d236fc906b` | 沙盒 hybrid+title, k20, qwen3-rerank top_n50, doc1 | **78.49%** | **91.00%** | **90.03%** | **75.41%** | 62.58% | **27** | 275/408ms | qwen3-rerank / 1,973,964 | 0 |
| `rerank_gte_k50` | #49 | `be11afc16f25bcbf` | 沙盒 hybrid+title, k50, gte-rerank-v2 top_n50, doc1 | 75.73% | 87.67% | 86.29% | 72.84% | 61.61% | 37 | 280/439ms | gte-rerank-v2 / 3,256,466 | 0 |
| `rerank_qwen3_doc0` | #56 | `047ec3903ae98019` | 沙盒 hybrid+title, k20, qwen3-rerank top_n20, doc0 | 77.47% | 88.00% | 86.57% | 75.33% | **81.84%** | 36 | 246/356ms | qwen3-rerank / 1,209,341 | 0 |
| `production_dense` | #77 | `036c96c008f165ee` | production / dense | 69.90% | 81.33% | 79.82% | 67.54% | 75.41% | 56 | 374/385ms | 未启用 / 0 | 0 |
| `production_hybrid_title_doc1` | #78 | `0a2b05dcc56ae38b` | production v2 / hybrid+title+doc1 | 73.46% | 88.33% | 86.78% | 70.07% | 61.68% | 35 | 376/389ms | 未启用 / 0 | 0 |

| `rerank_qwen3_k20_tn40` | **#89** | `3e133bc663baa1ec` | 续跑 sandbox hybrid+title, k20, qwen3-rerank top_n40, doc1 | **78.65%** | **91.00%** | **90.03%** | **75.63%** | 62.58% | **27** | 271/422ms | qwen3-rerank / 1,973,960 | 0 |
| `rerank_qwen3_k15_tn30` | #90 | `1d7fbb6fa4a273c8` | 续跑 sandbox k15/tn30 doc1 | 77.98% | 89.00% | 88.16% | 75.38% | 60.44% | 33 | 239/349ms | qwen3-rerank / 1,485,442 | 0 |
| `rerank_qwen3_k25_tn40` | #91 | `5daff8c686ec0e3f` | 续跑 sandbox k25/tn40 doc1 | 78.10% | 90.67% | 89.70% | 74.99% | 61.81% | 28 | 252/413ms | qwen3-rerank / 2,307,289 | 0 |
| `rerank_qwen3_k30_tn40` | #92 | `e3c2b0f488b292a2` | 续跑 sandbox k30/tn40 doc1 | 78.15% | 90.67% | 89.87% | 74.98% | 61.90% | 28 | 269/432ms | qwen3-rerank / 2,371,593 | 0 |
| `rerank_qwen3_k30_tn50` | #93 | `ff1118e8d14cbc7a` | 续跑 sandbox k30/tn50 doc1 | 77.94% | 90.00% | 89.20% | 74.89% | 61.06% | 30 | 272/431ms | qwen3-rerank / 2,847,731 | 0 |
| `rerank_qwen3_k20_tn40_doc0` | #94 | `3ab033024deceefd` | 续跑 sandbox k20/tn40 doc0 | 77.39% | 88.33% | 86.87% | 75.04% | **81.87%** | 35 | 262/374ms | qwen3-rerank / 1,974,076 | 0 |
| `rerank_qwen3_k20_tn40_doc2` | #95 | `14308e4935fb4b70` | 续跑 sandbox k20/tn40 doc2 | 78.09% | 89.33% | 88.20% | 75.45% | 77.41% | 32 | 265/397ms | qwen3-rerank / 1,973,844 | 0 |
| `rerank_gte_k20_tn50` | #96 | `0c7f5ba2ec01217c` | 续跑 sandbox k20/tn50 gte | 76.06% | 88.33% | 86.96% | 73.08% | 62.28% | 35 | 253/391ms | gte-rerank-v2 / 2,167,659 | 0 |
| `production_hybrid_title_rerank` | #97 | `78c53e7548e49bcc` | 续跑 production v2 hybrid+title+doc1+qwen3-rerank top50 | 78.27% | 91.33% | 90.37% | 75.02% | 62.20% | 26 | 586/700ms | qwen3-rerank / 1,948,362 | 0 |
> 完整 @k/CI/切片/归因/延迟/token 见 `archive/run_*_report.json`、`archive/analysis_summary.json`；配对检验见 `archive/comparisons.json`；完整 spec hash 以 `archive/runs_index.json` 为准。

## 3. 中文 Golden Set v0（独立批次，不与 BEIR 横比；充值后续跑完成 dense/hybrid/rerank）

| 标签 | Run | 配置 | nDCG@10 | Hit@3 | Hit@10 | Recall@10 | MRR | 零命中 | P95 | 说明 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| `zh_bm25_v1` | #83 | BM25 v1 | 91.88% | 94.74% | 97.37% | 97.37% | 90.79% | 1 | 1ms | 800/100 字符基线，1,467 chunks |
| `zh_dense_v1` | #98 | dense v1，真实 API 新嵌入 | **96.86%** | 97.37% | **100%** | **100%** | **96.14%** | 0 | 277ms | 索引 418,270 tokens，1,467 chunks |
| `zh_dense_v2_title` | #99 | dense v2+标题/章节，真实新嵌入 | 86.55% | 97.37% | 100% | 100% | 81.67% | 0 | 3ms | 索引 552,087 tokens，4,816 chunks；vs #98 -10.31pp p=0.001 |
| `zh_hybrid_v2_title` | #100 | hybrid v2+标题/章节 | 90.98% | 97.37% | 97.37% | 97.37% | 89.04% | 1 | 3ms | 缓存命中（0 新 tokens） |
| `zh_hybrid_v2_rule` | #101 | +rule query | 90.98% | 97.37% | 97.37% | 97.37% | 89.04% | 1 | 374ms | 3 题查询冷嵌入（63 tokens，去 @ 规范化） |
| `zh_hybrid_v2_doc1` | #102 | +每文档 1 chunk | 91.92% | 97.37% | 100% | 100% | 89.47% | 0 | 3ms | — |
| `zh_hybrid_v2_rerank` | #103 | +qwen3-rerank top50 | **95.14%** | **100%** | **100%** | **100%** | **93.42%** | 0 | 487ms | rerank tokens 183,888（38/38 调用，fallback=0） |
| `zh_bm25_v2_title` | #84 | BM25 v2+标题/章节 | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 3ms | 历史 BM25 对照 |
| `zh_bm25_v2_rule` | #85 | BM25 v2+rule | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 2ms | 历史 |
| `zh_bm25_v2_docagg` | #86 | BM25 v2+doc1 | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 3ms | 历史 |

> 门禁（v0 口径）：#98/#102/#103 在 Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、nDCG@10≥0.80、零命中≤2% 六项检索指标均 PASS，`citation_bounds_ok_rate=1.0`；但 v0 仍为 38 题探索集（doc 级 gold、无人工证据 span、无多轮/越权/注入切片、multi_gold 仅 2 题），越权攻击集/top20 人工失败率/EvidenceRecall 未验收，不能宣称生产验收全部通过。**重要反例**：v2 结构切分+标题在 dense 上显著差于 v1（#99 vs #98 -10.31pp，p=0.001）；沿 v2 链路加 hybrid/doc1/rerank 回升到 95.14%，但仍未超过 dense v1 96.86%，因此不得宣称 v2/标题改善中文检索。

## 4. 文档与证据索引

| 文件/目录 | 内容 |
|---|---|
| [00-测试方案与场景确认/00-测试方案与口径.md](./00-测试方案与场景确认/00-测试方案与口径.md) | 冻结测试方案、模型全量清单、数据列表、严格性/限流/欠费策略与事故记录、流程与落点、官方 run 配置、验收与边界 |
| [00-测试方案与场景确认/run_benchmark.py](./00-测试方案与场景确认/run_benchmark.py) / `resume_rerank_grid.py` / `resume_zh_runs.py` / `benchmark_cold_latency.py` / `postprocess.py` / `generate_evidence.py` / `generate_pages.py` / `finalize_archive.py` / `capture_media.js` / `capture_media_resume.js` | 可复跑驱动、充值后续跑脚本（rerank 网格/中文 dense+rerank/冷查询基准）、后处理、证据链、报告页、归档、两阶段截图录屏脚本与日志 |
| [代码改动说明/00-总览与前后效果对比.md](./代码改动说明/00-总览与前后效果对比.md) | 全部改动总览、效果对比、文件清单、统一边界 |
| [代码改动说明/01-结构解析与Chunk切分改造.md](./代码改动说明/01-结构解析与Chunk切分改造.md) | DocumentIR、splitter-v2、表格/FAQ/代码保护、标题孤块修复、chunk 元数据与版本 |
| [代码改动说明/02-查询理解与语义改写.md](./代码改动说明/02-查询理解与语义改写.md) | 规范化/长消息问题段/类型路由/多轮 standalone/守卫/LLM 改写缓存与回退、两入口接入 |
| [代码改动说明/03-混合检索融合调权与生产BM25.md](./代码改动说明/03-混合检索融合调权与生产BM25.md) | 加权 RRF/文档级融合、Milvus v2 sparse BM25 Function、同 filter 授权检索 |
| [代码改动说明/04-标题路径与检索文本富化.md](./代码改动说明/04-标题路径与检索文本富化.md) | search_text=标题+章节+正文、content/search_text 分离、缓存/版本兼容 |
| [代码改动说明/05-Rerank精排与候选池.md](./代码改动说明/05-Rerank精排与候选池.md) | Reranker 抽象、DashScope qwen3-rerank/gte-rerank-v2、超时/fail-open、欠费熔断、trace/token |
| [代码改动说明/06-召回后处理与预算引用打包.md](./代码改动说明/06-召回后处理与预算引用打包.md) | 去重/文档聚合/MMR/相邻扩展/字符预算、citations 只来自 kept、chat.py 修复 |
| [代码改动说明/07-生产检索接入与配置灰度.md](./代码改动说明/07-生产检索接入与配置灰度.md) | KnowledgeRetriever 统一流程、并发召回、v2 集合与迁移、配置开关默认不变、灰度/回滚 |
| [代码改动说明/08-评测平台指标与可观测性扩展.md](./代码改动说明/08-评测平台指标与可观测性扩展.md) | eval_spec 新字段、runner/report 的 rerank/rewrite/pack/citation 指标与延迟、sandbox/production target |
| [代码改动说明/09-中文业务GoldenSet与验收体系.md](./代码改动说明/09-中文业务GoldenSet与验收体系.md) | zh-business-golden-v0 构建脚本、schema v3、质量告警与验收门禁边界 |
| [代码改动说明/10-代码改动与实际评测覆盖审计.md](./代码改动说明/10-代码改动与实际评测覆盖审计.md) | **代码改动 vs 官方 30 组实际启用/验证覆盖矩阵（A/B/C/D/E 分级）与所有口径歧义/过时表述更正** |
| [评测分析/00-总览与指标口径.md](./评测分析/00-总览与指标口径.md) | 指标口径、模型/数据清单、总体表、执行时间线、证据链总览与边界 |
| [评测分析/00-名词与公式口径.md](./评测分析/00-名词与公式口径.md) | 00 子文档：结果表每个名词/配置缩写/指标/统计量/门禁的精确含义与计算公式对照 |
| [评测分析/01-检索算法消融与融合调权分析.md](./评测分析/01-检索算法消融与融合调权分析.md) | BM25/Dense/Hybrid+Title/文档聚合/文档级 RRF 消融、权重组、切片与归因 |
| [评测分析/02-Rerank精排与候选池分析.md](./评测分析/02-Rerank精排与候选池分析.md) | qwen3-rerank vs gte-rerank-v2、候选深度/top_n、切片、失败与回归案例、延迟/token |
| [评测分析/03-文档聚合与证据覆盖权衡分析.md](./评测分析/03-文档聚合与证据覆盖权衡分析.md) | max_chunks_per_doc=0/1/2 的文档级指标 vs EvidenceRecall/full_recall 权衡 |
| [评测分析/04-生产链路v2与延迟成本分析.md](./评测分析/04-生产链路v2与延迟成本分析.md) | 生产 dense vs 沙盒 dense、生产 hybrid_title vs 沙盒、P95/并发/ANN 差异与缓存口径 |
| [评测分析/05-查询理解与结构切分单测验证.md](./评测分析/05-查询理解与结构切分单测验证.md) | 245 项单测覆盖的查询守卫/熔断/结构切分/打包/融合，中文 golden BM25 验证与边界 |
| [评测分析/06-中文GoldenSet-v0评测分析.md](./评测分析/06-中文GoldenSet-v0评测分析.md) | 38 题中文集数据/切片、BM25/dense/hybrid/rerank 结果、门禁对照与失败归因 |
| [评测分析/07-数据完整性与证据链审计.md](./评测分析/07-数据完整性与证据链审计.md) | 严格性审计、29 组配对统计、逐题证据链、归档/媒体 SHA256 完整性与审计缺口 |
| [评测分析/08-生产SLO与最终验收分析.md](./评测分析/08-生产SLO与最终验收分析.md) | 真实冷查询延迟/并发基准、生产 rerank P95、独立复跑稳定性与最终验收结论/下一步 |
| [评测分析/09-查询理解与改写原始数据与效果分析.md](./评测分析/09-查询理解与改写原始数据与效果分析.md) | rule/off 改写前后原始数据（5 个唯一变更案例）、30 官方 run 覆盖、3 组 off/rule 配对对照、类型/守卫分布与边界 |
| [chunk切分分析/README.md](./chunk切分分析/README.md) | DB 原始数据导出（评测数据集/结果/KB37/38 chunks，COS archive/db_raw 102.8MB；仓库仅留 README 索引）+ chunk 切分专项分析（BEIR KB37/38、中文 v1/v2 全量统计、#98 vs #99 退化证据）与优化实验方案 |
| [优化方向/00-总览与优化路线图.md](./优化方向/00-总览与优化路线图.md) | 后续优化总览：基线记分卡、下一轮 Exit Criteria、阶段路线、优先级与反模式 |
| [优化方向/01-延迟与SLO治理.md](./优化方向/01-延迟与SLO治理.md) | 冷查询/生产 P95 分阶段归因、阶段预算、Milvus/embedding/缓存/deadline/rerank 预算与压测计划 |
| [优化方向/02-候选召回瓶颈攻坚与检索质量优化.md](./优化方向/02-候选召回瓶颈攻坚与检索质量优化.md) | 26 个 F-RECALL 归因、查询扩展/LLM 改写、BEIR 切分/字段/analyzer 单因素消融、融合/新模型 PoC |
| [优化方向/03-证据覆盖与Rerank成本优化.md](./优化方向/03-证据覆盖与Rerank成本优化.md) | 证据感知打包、budget packing、rerank top_n/裁剪 Pareto、选择性 rerank、本地模型 PoC 与成本治理 |
| [优化方向/04-中文GoldenSet扩题与v2切分调优.md](./优化方向/04-中文GoldenSet扩题与v2切分调优.md) | 中文 v2 dense -10.31pp 单因素归因、生产中文 analyzer、zh-business-golden-v1 扩题/人工证据/安全切片与门禁 |
| [优化方向/05-生产灰度摄取链路与权限安全.md](./优化方向/05-生产灰度摄取链路与权限安全.md) | v2 backfill/双写/alias/shadow/回滚、摄取状态机 E2E、越权/注入/文档投毒攻击集、线上 telemetry 与成本告警 |
| [优化方向/06-评测体系与实验治理.md](./优化方向/06-评测体系与实验治理.md) | 预注册模板、统计/FDR/holdout、多 trial/复跑、`git_sha`/环境/成本快照、CI 与发布前检查 |
| [archive/README.md](./archive/README.md) + `archive/SHA256SUMS` | 归档文件说明与 SHA256（30 official run report/JSONL、审计/对比 29 组/汇总/证据链/事故/探索索引/冷查询基准/数据集快照/查询改写原始数据，78 文件） |
| [screenshots/README.md](./screenshots/README.md) + `SHA256SUMS` | 21 张真实截图说明与哈希（00–10 欠费前第一阶段 11 张，11–20 充值续跑第二阶段 10 张） |
| [videos/README.md](./videos/README.md) + `video-metadata.json` + `SHA256SUMS` | 2 段连续录屏：01 第一阶段 16.8s + 02 充值续跑 29.44s（真实 rerank 复跑验证 #104→更新报告页）元数据与哈希 |

## 5. 关联文档与边界

- 评测规范：[`prompt.md`](../prompt.md)（§3.1.1 向量模型严格统一/限流/欠费处理；§5.2 证据链；§6 截图+录屏；§7 文档结构）
- 文档规范：[`文档规范.md`](../../../文档规范.md)（本记录位于 `评测/` 暂缓目录，按用户指定路径创建，沿用评测记录目录结构；未改动标准目录现行设计）
- 优化方向输入：[`261219BEIR检索与召回测试基准/优化方向/00-总体差距诊断与优化路线图.md`](../261219BEIR检索与召回测试基准/优化方向/00-总体差距诊断与优化路线图.md) 及分篇 01–11
- 基准对照：[`261219BEIR检索与召回测试基准/README.md`](../261219BEIR检索与召回测试基准/README.md)（#29–#33 基线，旧 archive 可交叉核对 33 道全未命中题）
- 本次边界：① 仅 BEIR SciFact 英文科学摘要 300 题单 trial + 中文 v0 38 题探索集（doc 级 gold/无人工证据 span），不外推业务全量；② retrieval 任务无生成/裁判；③ BEIR 官方 30 run 的 embedding 向量全部命中同模型缓存（`embedding_tokens=0`），不能声称“零成本”，缓存命中也不代表在线 embedding 延迟；中文 v0 真实新嵌入索引 970,357 + 查询 844 tokens（#98 781 + #101 3 题 63）；④ 生产 Milvus ANN 结果受索引/段状态影响（#77 vs #73 7 题差异；#97 vs #89 -0.38pp 不显著）；⑤ 欠费事故与续跑完整留档：事故 #62–#68/#70 排除，充值后 #89–#103 已完成，未再遇欠费；⑥ SLO 缺口：生产 rerank #97 P95 700ms（缓存热），冷查询 P95 792ms（无 rerank）/1000ms（含 rerank），纯检索 search P95 330–366ms，均未达 ≤500ms/≤200ms；⑦ 中文 v2 dense 显著下降原因未分离，v0 越权/注入/多轮/证据金标/top20 人工失败率仍未验收；生产默认开关未变（dense/v1/无 rerank），新能力需灰度开启；⑧ **BEIR 20 个官方 run 全部固定 `splitter-v1`，没有任何 BEIR run 验证 `splitter-v2`/DocumentIR，BEIR 指标不能归因于切分优化——这是本轮测试设计缺口，必须补做 BEIR v2 对照并重派生 gold_evidence**。
