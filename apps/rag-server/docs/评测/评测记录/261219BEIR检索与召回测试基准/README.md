# 261219 BEIR 检索与召回测试基准（text-embedding-v4 严格统一重跑）

> 运行日期：2026-12-19 ｜ 数据集：BEIR SciFact v1.1 / schema 3.0（dataset_id=3，seed_hash `0af6ee826e00d764`；300 queries / 5,183 docs / 12,281 chunks）
> 向量模型：**DashScope `text-embedding-v4`（1024 维，cosine）——本批次 5 组 run 严格统一，未换模型**；推理/回答 `deepseek-chat` 与裁判 `qwen-plus` 在 retrieval 任务中均**未调用（仅配置留痕）**
> Target：`sandbox_baseline`（精确余弦/BM25/RRF）与 `production_knowledge`（真实 Milvus+PG+授权 filter，隔离评测租户）
> 运行结果：Run #29–#33 全部 completed（一次成功，**0 次 429/限流重试、0 欠费停止、0 换模型**）；`strict_audit.json`：allCompleted=true、allEmbeddingModelMatch=true
> 规范依据：[`prompt.md`](../prompt.md) §3.1.1（向量模型严格统一 / 限流等待重试 / 欠费停止）｜ 标准目录副本：[`design/evaluation/261219-评测平台v3与BEIR检索召回测试基准/索引.md`](../../../design/evaluation/261219-评测平台v3与BEIR检索召回测试基准/索引.md)
>
> 归档审查修正（2026-12-20）：`archive/analysis_summary.json` 的 `all_runs_miss.cases` 原先仅落盘 30 条（`count=33`），根因是 `tools/summarize_eval_archive.py` 写死了 `allmiss[:30]`；已修复工具并重新生成归档（与补齐 `913/914/975` 后的版本逐字节一致），同步更新 `archive/SHA256SUMS`；所有指标与结论不变。

## 0. 先讲人话：这套流程到底怎么走（以及本次为什么重做）

**上一轮的问题**：评测平台 v3 已经能把检索评测拆成独立 `rag-eval-worker`、冻结 `eval_spec`、输出切片/证据指标/归因；但第一次跑 BEIR 时 DashScope 返回 429，当时临时换成本地 Ollama `qwen3-embedding:0.6b` 补齐了 5 组 run。向量模型一换，绝对值与 261216 Run #14（`text-embedding-v4`）和同批基线都不可比，等于把“算法消融”和“模型差异”混在一起。因此按用户要求**删除上一轮全部文档、归档数据与 qwen3 缓存，清理旧评测 run 与旧评测租户（PG/Milvus），严格按 `.env` 的 `text-embedding-v4` 重做**。

**本次流程（谁在哪把什么变成什么、存到哪里）**：`rag-http`（收到 `POST /api/internal/agent-eval/runs` 后由 `EvalService` 冻结 `eval_spec` 并写 `rag.agent_eval_runs` status=queued）→ Pulsar 独立 topic `rag-eval-runs` → 独立进程 `rag-eval-worker` 消费并执行 `AgentEvalRunner` → 根据 adapter 选择被测目标：`SandboxExactTarget` 在进程内用 `text-embedding-v4` 调 DashScope 生成 query/chunk 向量（向量缓存落 SQLite `storage/eval_cache/embeddings.sqlite3`，索引/BM25 在进程内存）；`ProductionKnowledgeTarget` 在隔离评测租户里把 5,183 docs 切成 12,281 chunks 写入 PostgreSQL `rag.knowledge_base_chunks`（带 `doc_id`）与 Milvus `knowledge_base_chunks`（owner=119 / KB=37 / Agent=44），再走真实 `KnowledgeRetriever.retrieve_for_agent`（Milvus 搜索 + owner/kb 授权 filter + PG 回查）→ 逐题指标/切片/归因写 `rag.agent_eval_results`（`metrics/trace/contexts_by_source/slices`），聚合报告写 `rag.agent_eval_runs.metrics` → `tools/export_eval_runs.py` 导出 `archive/`，`postprocess.py` 调 compare API 生成 `comparisons.json` 与 `strict_audit.json`，`summarize_eval_archive.py`/`generate_evidence.py` 生成汇总与逐题证据链审计 → 本地监控/报告页（真实 API/archive 数据）用 Playwright 截图/录屏 → 文档。执行中严格遵守：**限流（429/TPM）等待 65 秒并原模型/参数/spec 重试；欠费/额度耗尽立即停止等用户处理；任何情况不换模型**；本次实际未触发 429，5 组均一次完成。

## 0.1 评测逻辑速览：哪些走项目代码、哪些是评测沙盒（必读）

> 详细说明见 [评测分析 04 · 评测逻辑与代码边界说明](./评测分析/04-评测逻辑与代码边界说明.md)；沙盒源码逻辑快照见 [`archive/sandbox_snapshot/`](./archive/sandbox_snapshot/README.md)。

| 环节 | BM25/Dense/Hybrid/Hybrid+Title（#29/#30/#31/#33） | Production Dense（#32） |
|---|---|---|
| 切分 chunk | **复用项目生产函数** `knowledge.splitter.split_text`（800/100），但直接读 BEIR `corpus.jsonl` 文本，跳过生产 COS/解析/`ingestion.py` | 同样用生产 `split_text`，但索引由评测 target 直接写 PG+Milvus，跳过生产摄取前半段 |
| 生成向量 | **复用项目生产 `LlmClient`** 调 `text-embedding-v4`（1024d）+ 评测 SQLite 向量缓存 | 同样用 `LlmClient`+v4，索引写前复用同模型缓存 |
| 召回/排序 | **评测沙盒专用** `modules/evals/sandbox.py::SandboxRetriever`：进程内精确余弦 / 内存 BM25 / chunk 级 RRF / `include_title`；无 Milvus、无权限过滤、无 PG 回查、TOP10 | **真实生产 `KnowledgeRetriever.retrieve_for_agent`**：Milvus 搜索 + owner/kb 授权 filter + PG hydrate 回查（隔离租户 owner=119/KB=37/Agent=44） |
| 结果能说明 | 同模型/同语料/同切分下的算法消融方向；Dense 与 261216 Run #14 逐项一致证明 dense 口径可复现 | 真实生产检索器相对沙盒的近似损耗（nDCG -0.66pp，p=0.187 不显著） |
| 不能说明 | **不能当作生产链路效果**：Hybrid/Title 目前只存在于评测沙盒，生产检索与摄取尚未实现这两项能力 | 仍非生产完整摄取/解析端到端；生产目标仅支持 dense |

**用户可见结果（核心数字）**：
- **Dense v4（Run #30）与 261216 Run #14 完全对齐**：Hit@10 **83.67%**、Recall@10 **82.16%**、nDCG@10 **71.37%**、MRR **68.72%**、Hit@1 **62.00%**、零命中 49/300——证明平台 v3 与旧平台在相同模型/同口径下结果可复现。
- **Hybrid（Run #31）**：Hit@10 提升到 **85.33%**（+1.66pp，gains 11/losses 6）、Recall@10 82.94%，但 nDCG@10 **70.67%**（-0.70pp，p=0.563 不显著）、MRR 67.49%（-1.23pp）；覆盖提升、排序略降。
- **Hybrid+Title（Run #33）最佳**：Hit@10 **87.00%**、Recall@10 **84.77%**、nDCG@10 **72.86%**、MRR **68.98%**、EvidenceRecall@10 **79.31%**；相对 Hybrid：nDCG@10 **+2.20pp**（95% CI [0.55, 3.96]，p=0.013 显著）、Hit@10 +1.67pp（gains 8/losses 3）；相对 Dense：nDCG +1.50pp（p=0.259，单 trial 不显著）、Hit@10 +3.33pp（gains 15/losses 5）。
- **Production Dense（Run #32）**：Hit@10 82.67%、Recall@10 80.99%、nDCG@10 70.71%、MRR 68.35%；相对 Sandbox Dense：nDCG -0.66pp（p=0.187 不显著）、Hit@10 -1.00pp（gains 0/losses 3），P50 延迟 372ms（查询 embedding 命中缓存，仅含 Milvus+PG 检索）。
- **切片**：Hybrid+Title 在 `negation_polarity`（Hit@10 87.85%、nDCG 72.43%）与 `entity_abbr`（85.59%、73.11%）均优于 Hybrid（85.98%/69.86%、83.78%/70.41%）；`multi_gold`（n=23 小样本）Hit@10 100% 但 nDCG 仅 57.52%（低于 Dense 65.93%），RRF 对多金标排序仍有损失。
- **33/300 题在全部 5 组 run 均未命中 top10**（如 820/821、913/914 等成对相反断言，以及 1278；其相反断言 1279 仅 #33 Hybrid+Title 命中、不在 33 题内）；Hit@10 与 EvidenceRecall@10 有 6.0–9.5pp 差距（BM25 9.46pp，其余 6.0–7.8pp），文档命中不等于完整证据覆盖。

## 1. 本轮 run 一览

| 标签 | Run | Spec Hash | 目标/模式 | 向量模型（实际） | 状态 / 尝试 | Hit@10 | Recall@10 | nDCG@10 | MRR | EvidenceRecall@10 |
|---|---:|---|---|---|---|---:|---:|---:|---:|---:|
| `bm25` | #29 | `c4ee037a722404bb` | sandbox_baseline / bm25 | v4 配置，**不调用** embedding | completed / 1 | 76.33% | 74.12% | 61.40% | 58.33% | 66.87% |
| `dense` | #30 | `941323dd39375ada` | sandbox_baseline / dense | `text-embedding-v4`（索引 cache hits 11,590 / misses 691 + query miss 300） | completed / 1 | 83.67% | 82.16% | 71.37% | 68.72% | 77.63% |
| `hybrid` | #31 | `130714fc0690107e` | sandbox_baseline / hybrid（RRF k=60） | `text-embedding-v4`（索引/查询全命中缓存） | completed / 1 | 85.33% | 82.94% | 70.67% | 67.49% | 77.55% |
| `production_dense` | #32 | `7aeb9862af60a7a6` | production_knowledge / dense | `text-embedding-v4`（隔离租户 kb=37/agent=44） | completed / 1 | 82.67% | 80.99% | 70.71% | 68.35% | 76.64% |
| `hybrid_title` | #33 | `7461296fca7a8d90` | sandbox_baseline / hybrid + include_title | `text-embedding-v4`（标题文本新嵌入 12,281 条） | completed / 1 | **87.00%** | **84.77%** | **72.86%** | **68.98%** | **79.31%** |

> 完整 @k、Precision/MAP/full_recall/CI/切片/归因/延迟/token 见 `archive/run_*_report.json` 与 [评测分析 00](./评测分析/00-总览与指标口径.md)；配对检验见 `archive/comparisons.json`。

## 2. 严格性、数据处理与规范执行

- **旧数据清理（本次执行）**：删除旧 261219 文档/归档目录内容与标准副本索引引用；删除数据库旧评测 run #20–#28 及 2,400 条逐题结果、旧评测租户 user=118 / KB=36 / Agent=43 及其 PG 12,281 chunks、5,183 docs 与 Milvus 向量；SQLite 缓存删除全部 `qwen3-embedding:0.6b` 的 24,862 条，仅保留同模型 `text-embedding-v4` 11,590 条（Run #21 同模型历史完成向量；Dense 引用的同模型缓存 miss 691、query miss 300；无跨模型复用）。
- **模型统一**：全部 5 组 run 的 `evalSpec.index.embedding_model` 均为 `text-embedding-v4`、dim=1024；`archive/strict_audit.json` 记录 `allCompleted=true`、`allEmbeddingModelMatch=true`、`runCount=5`、`retryOrInterrupt=[]`。BM25 不调用 embedding（calls/tokens=0），配置留痕一致。
- **限流 / 欠费策略**：`run_benchmark.py` 遇到 429/Throttling/TPM/insufficient_quota → 等待 65s 后相同 payload/模型/spec 重试并记录 attempts；遇到 403 Arrearage / Free allocated quota exceeded / BudgetLimitExceeded → 立即停止等用户处理。本次运行 `EVAL_EMBED_CONCURRENCY=2`，全程无 429、无重试、无异常中断（见 `00-测试方案与场景确认/run_benchmark.log`、`run_manifest.json`）。
- **模型/成本口径**：`text-embedding-v4` 索引构建 embedding tokens 记录在 `index_build.cache.tokens`（Dense 新增 691 chunks=97,122 tokens；Hybrid+Title 新增 12,281 chunks=2,034,782 tokens，耗时 214.5s；Hybrid 索引 0 新 token），查询 embedding tokens 记录在 `tokens.embedding_tokens`（Dense 300 次新查询=6,251 tokens；其余 run 查询全部命中缓存=0 tokens）；chat/judge 模型未调用，其 tokens=0 **不代表零成本**。

## 3. 文档与证据索引

| 文件/目录 | 内容 |
|---|---|
| [00-测试方案与场景确认/00-测试方案与口径.md](./00-测试方案与场景确认/00-测试方案与口径.md) | 冻结测试方案、模型清单、数据口径、严格性/限流/欠费策略、流程与落点、5 组 run 配置、验收标准 |
| [00-测试方案与场景确认/run_benchmark.py](./00-测试方案与场景确认/run_benchmark.py) / `postprocess.py` / `generate_evidence.py` / `generate_pages.py` / `finalize_archive.py` | 驱动（严格模型校验/429 等待重试/欠费停止）、后处理、证据链、报告页、归档校验脚本 |
| [代码改动说明/00-总览与前后效果对比.md](./代码改动说明/00-总览与前后效果对比.md) | 评测平台 v3 改动总览、前后效果、旧代码/旧数据清理、验证与边界 |
| [代码改动说明/01-评测执行与目标适配器改动.md](./代码改动说明/01-评测执行与目标适配器改动.md) | 独立队列/worker、Target Adapters、沙盒/缓存、runner、API/DB、生产检索 trace、`embed_with_usage` |
| [代码改动说明/02-指标统计归因与数据集v3改动.md](./代码改动说明/02-指标统计归因与数据集v3改动.md) | 指标口径、统计/切片/归因、checks、schema v3、`eval_spec`、工具/测试 |
| [评测分析/00-总览与指标口径.md](./评测分析/00-总览与指标口径.md) | 指标口径、模型/数据清单、总体结果表、执行时间线、证据与边界 |
| [评测分析/01-检索算法消融与切片归因分析.md](./评测分析/01-检索算法消融与切片归因分析.md) | BM25/Dense/Hybrid/Hybrid+Title 消融、切片、归因、配对检验、逐题证据链与失败案例 |
| [评测分析/02-生产链路与成本缓存分析.md](./评测分析/02-生产链路与成本缓存分析.md) | Production Dense vs Sandbox Dense、隔离租户、延迟/token/缓存/索引构建 |
| [评测分析/03-与261216历史对照分析.md](./评测分析/03-与261216历史对照分析.md) | 与 261216 Run #14/#13、261218 对照；同模型复现验证；优化方向落地状态与补测计划 |
| [评测分析/04-评测逻辑与代码边界说明.md](./评测分析/04-评测逻辑与代码边界说明.md) | 沙盒 vs 项目代码逐环节边界、沙盒内部 dense/BM25/RRF/include_title/缓存逻辑、Hybrid+Title 来源、快照存档与复现方法 |
| [archive/sandbox_snapshot/README.md](./archive/sandbox_snapshot/README.md) | 沙盒代码逻辑快照说明（含 `sandbox.py`/`cache.py` 完整副本、参数片段、run_configs、source_manifest） |
| [优化方向/00-总体差距诊断与优化路线图.md](./优化方向/00-总体差距诊断与优化路线图.md) | 对照 `业界基准数据与生产级目标要求.md` 的差距诊断与 P0–P2 优化路线图；2026-12-19 审查确认三大主缺陷（语义改写/Chunk 切分解析/端到端检索流程），含 01–11 分篇 |
| [优化方向/05-查询理解与查询改写-否定极性多跳跨语言.md](./优化方向/05-查询理解与查询改写-否定极性多跳跨语言.md) | 主缺陷专题：语义改写/Query Rewrite 分层、触发矩阵、守卫回退、多轮/否定/实体/跨语言/多跳 |
| [优化方向/10-chunk切分与文档解析结构改造.md](./优化方向/10-chunk切分与文档解析结构改造.md) | 主缺陷专题：parser→DocumentIR、结构/token-aware 切分、标题孤块/中文句界/表格/FAQ、父子块、chunk 质量门禁与版本化 |
| [优化方向/11-检索召回端到端流程与工程落点改造.md](./优化方向/11-检索召回端到端流程与工程落点改造.md) | 主缺陷专题：两入口统一、查询理解→多路召回→rerank→后处理→预算/引用契约、模块接口/trace/灰度验收 |
| [优化方向/业界主流前沿方案/00-业界前沿生产级检索召回方案与指标全景.md](./优化方向/业界主流前沿方案/00-业界前沿生产级检索召回方案与指标全景.md) | 2026-12-19 业界调研：生产级检索召回共性架构、Azure/Bedrock/OpenAI/Google/Cohere/Elastic/Vespa/Qdrant/Weaviate/Milvus/Dify/RAGFlow 做法、Anthropic Contextual/Late Chunking/Qwen3/BGE-M3/ColPali/Agentic/GraphRAG 指标、公开延迟成本与 261219 落点建议 |
| [archive/README.md](./archive/README.md) + `archive/SHA256SUMS` | 归档文件说明与 SHA256（report/逐题 JSONL/comparisons/summary/证据链/严格审计/数据集快照） |
| [screenshots/README.md](./screenshots/README.md) + `SHA256SUMS` | 10 张真实运行/报告/逐题/归档截图说明与哈希 |
| [videos/README.md](./videos/README.md) + `video-metadata.json` + `SHA256SUMS` | 2 段连续录屏（实时监控 5 组 run；配置/总览/逐题/归档浏览）元数据与哈希 |

## 4. 关联文档

- 评测规范：[`prompt.md`](../prompt.md)（含新增 §3.1.1 向量模型严格统一与限流/欠费处理）
- 设计依据：[检索与召回链路评测架构目标设计](../../../design/evaluation/检索与召回链路评测架构目标设计.md) ｜ 目标架构：[架构 09](../../../architecture/09-存储检索与召回目标架构设计.md)
- 前次评测：[261216 结果与优化方向](../261216/本次评测数据列表与结果分析.md) ｜ [261218 群记忆端到端测试](../261218超长群消息记忆与上下文端到端测试/README.md)
- 标准目录副本（带 front matter/source）：[索引](../../../design/evaluation/261219-评测平台v3与BEIR检索召回测试基准/索引.md)

## 5. 本次重跑的边界

1. 300 题单 trial；主指标 nDCG@10；仅 BEIR SciFact 英文科学摘要检索，不外推到中文业务/其他领域。
2. 仅 retrieval，不生成、不裁判；回答/裁判模型只做配置留痕。
3. Production 目标仅 `dense`（生产检索算法尚未接入 hybrid/rerank/后处理）；`ProductionKnowledgeTarget` 在隔离评测租户执行，不覆盖真实用户 KB 数据与生产入口限流。
4. 延迟不可跨 run 直接比较：Dense 的 300 条查询 embedding 为未命中（冷查询），Hybrid/Production/Hybrid+Title 的查询 embedding 命中缓存（0 次 API 调用）；生产目标还受 Milvus/回查流程影响（详见 [评测分析 02](./评测分析/02-生产链路与成本缓存分析.md)）。
5. 旧管理端（`talqora /admin/evals`）未适配 v3 报告字段，本次截图/录屏使用**由真实 API/归档数据渲染的本地监控页/报告页**；页面数字与 `archive/` 一致，不手填、不伪造。
6. 媒体说明：`videos/01-live-monitor-all-runs.webm` 从 Dense #30 运行中开始记录（BM25 #29 与 Dense #30 创建在录制开始前，证据见 `run_benchmark.log`/`run_manifest.json`/`02-dashboard-running.png`），其他 4 组创建/轮询/完成过程与全部结果在连续录屏中；录屏未裁剪/拼接/遮盖。
