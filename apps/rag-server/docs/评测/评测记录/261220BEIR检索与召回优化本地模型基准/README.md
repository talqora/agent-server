# 261220 BEIR 检索与召回优化本地模型基准

> 运行日期：2026-12-20 ｜ 数据集：BEIR SciFact v1.1 / schema 3.0（dataset_id=3，seed_hash `0af6ee826e00d764`，300 queries / 5,183 docs；splitter-v2 B0 5,746 chunks；**自建派生** v2 gold_evidence 863/863 quote（非官方/人工证据金标；来源为 v1 gold 文档块前 80 字符 quote，口径见 `评测分析/00-配置参数与名词口径.md` §1.4），SHA256 `5575dc17...d15380`）
> 评测目标：`production_knowledge` + 真实 `KnowledgeRetriever.retrieve_for_agent`（禁止 sandbox）；最新完整链路 = parser `document-ir-v2` + `splitter-v2` + title/section `search_text` + hybrid dense+BM25 + query 改写（off/rule/llm）+ 本地 rerank + doc cap/packing
> 模型（全本地固定，外部 API 0 调用）：Embedding=`Qwen3-Embedding-0.6B`（Ollama `qwen3-embedding:0.6b`，Q8_0，1024d）；Rerank=`Qwen3-Reranker-0.6B`（llama.cpp `llama-server /v1/rerank`，Q8_0，权重 SHA256 `6ddab39a...f34d55`）；Query 改写=`Qwen3.5-4B`（Ollama `qwen3.5:4b`，nvfp4，仅 Q2/Q3 实际调用）；答案生成=`Qwen3.5-9B`（**未调用，仅配置留痕** `eval_spec.generation.answer_model`）；裁判=无（retrieval-only）
> 正式 run：14 个（B0、S1–S4、Q1/Q2、R1/R3/R4/R5、C1–C3）全部 completed、rerank fallback=0；失败/中止 run #140（Q2 首次 token 统计 bug）与 #142（R2 top100 超时 fallback）保留在 `archive/aborted_runs.json`，不计入正式统计
> 规范：[prompt.md](../prompt.md) ｜ 冻结方案：[评测方案.md](./评测方案.md) / [00-测试方案与口径.md](./00-测试方案与场景确认/00-测试方案与口径.md) ｜ 归档：[archive/README.md](./archive/README.md) ｜ 截图/录屏：[screenshots/README.md](./screenshots/README.md) / [videos/README.md](./videos/README.md)

## 0. 先讲人话：这套流程到底怎么走

这轮评测回答：“项目最新的完整检索链路（结构化文档解析 + splitter-v2 切分 + 标题/章节检索文本 + dense+BM25 混合召回 + 查询改写 + 本地 rerank + 文档上限/预算打包）在 BEIR SciFact 300 题上效果如何？每个参数取多少最优？”

- **建库（输入 → 存储/切分）**：BEIR 语料与 300 题已在评测数据集 `beir-scifact`（`eval_datasets/` 同步进 PostgreSQL `rag.agent_eval_datasets/cases/corpus`）。评测 worker `rag-eval-worker` 的 `ProductionKnowledgeTarget.prepare` 逐篇调用 `parser.py` 生成 DocumentIR，再由 `splitter.py:split_document`（splitter-v2）按 eval_spec 冻结的 target/max/overlap 切块，产出 `content`（展示正文）和 `search_text=标题+章节+正文`（检索用）；用本机 Ollama `qwen3-embedding:0.6b` 生成 1024 维向量（SQLite 缓存），把 chunk 正文/元数据写 PostgreSQL `rag.knowledge_base_chunks`/`knowledge_base_documents`，把向量+BM25 稀疏文本写 Milvus `knowledge_base_chunks_v2`（english analyzer）。不同切分配置有独立 `index_fingerprint` 与隔离 KB（`rag.knowledge_bases`），Q/R/C 组复用 B0 KB #41。真实上传路径（`upload_document` → LocalStack S3/COS → Pulsar `rag-runs` → `rag-worker` `ingest_document` → 同 parser/splitter-v2/embedding → PG/Milvus）由 P0-INGEST 在 40 篇样本上做一致性验证（并修复了 worker 在 v2 配置写 v1 集合的缺陷）。
- **执行（每道题怎么查）**：驱动脚本 `run_groups.py` 调 `rag-http` 的 `/api/internal/agent-eval/runs` 创建 run；`EvalService` 冻结 `eval_spec`（全部切分/检索/rerank/改写/后处理参数、gold evidence override 路径、代码版本）写入 PostgreSQL `rag.agent_eval_runs`，经 Pulsar `rag-eval-runs` 交给 `rag-eval-worker`。worker 逐题调用真实 `KnowledgeRetriever.retrieve_for_agent`：`query_processor`（off/rule/llm + 否定/数字/实体/引号守卫 + 超时/失败回退）→ query embedding → Milvus dense/BM25（owner/kb 授权 filter，candidate_k）→ PostgreSQL 回查正文 → 加权 RRF 融合 → 本机 `llama-server`（Qwen3-Reranker-0.6B，top_n）→ `packer`（去重、max_chunks_per_doc、可选 MMR、字符预算、citations）→ top10 上下文与 `retrieval_metrics`/`trace` 写 PostgreSQL `rag.agent_eval_results`（run 聚合写 `rag.agent_eval_runs.metrics`）。
- **判分与分析（证据链闭环）**：导出归档后 `postprocess.py` 从逐题结果独立重算主指标：doc 级 nDCG@10（主指标）、Hit@1/3/5/10、Recall@1/3/5/10、Precision@10、MRR、MAP@10、full_recall@10、零命中；证据级用按 splitter-v2 重派生的 **quote-only** 金标（863/863 覆盖）算 EvidenceRecall@10/5、EvidencePrecision@10；再从 trace 算候选→融合→rerank→packing 漏斗、rerank 前后同候选集收益、多样性、改写/切分/延迟/token；每候选组与 B0 做 300 题同题配对 Bootstrap 1000 次（Δ、95% CI、p）并对网格主指标做 BH-FDR；Q3 改写诊断用独立 60 题切片（4 类扰动各 15）验证 off/rule/llm。**不跨配置取分组均值，不用回答文本/事后产物当证据。**
- **用户可见结果**：B0 最新链路 nDCG@10 **77.10%**、Hit@10 90.33%、v2 证据召回 79.61%、零命中 29/300；**R4(doc0)/R5(doc2) 放开每文档块数使证据召回显著 +8.78/+8.51pp（p=0.001）且文档级指标无损**，是唯一显著的正面改进（代价 top10 不同文档 10→9.42/9.44）；C1/C2 3000/2000 字符打包在 v2 块长下显著断崖下降 nDCG -8.02/-12.59pp；S1 小块证据召回显著 -15.40pp、S2 大块 Recall@10 显著 -2.11pp；Q2 本地 LLM 改写 nDCG +0.94pp 不显著且延迟 +1.3s/回退 21.3%；R1/R3/S3/S4/C3/Q1 均不显著；真实上传样本一致性门禁 PASS，但正式 300 题索引为直建（未做全量真实上传）。

## 1. 结论先行（能说明 / 不能说明）

| 项 | 结论 |
|---|---|
| 主指标基线 B0 | nDCG@10 **77.10%**、Hit@1 65.00%、Hit@10 90.33%、Recall@10 89.77%、v2 EvRecall@10 79.61%、MRR 0.7353、MAP@10 0.7260、零命中 29/300（9.67%）；Rerank 相对融合前 uplift：nDCG@10 70.75%→77.10%（+6.35pp），EvRecall 84.36%→79.61%（-4.75pp，rerank 优化 doc 排序但 doc cap1 下牺牲部分证据覆盖） |
| 唯一显著正面改进 | **R4 max_chunks_per_doc=0**：EvRecall@10 88.39%（**+8.78pp，CI [+5.90,+11.83]pp，p=0.001**）；**R5 max_chunks_per_doc=2**：88.12%（**+8.51pp，CI [+5.66,+11.62]pp，p=0.001**）；两者 nDCG@10 77.30%（+0.20pp，p=0.678 不显著）、Hit@10 90.67%、Recall@10 89.88%，护栏均无显著下降；代价 distinct_docs@10 10→9.42/9.44。**决策：推荐配置仍为 B0（无任何组 nDCG@10 显著提升）；R5 作为“证据覆盖优先”的灰度候选，需 3 trials 复验后再决定。** |
| 显著负面/放弃 | C1 packing3000 nDCG -8.02pp（p=0.001，FDR q=0.0065）、C2 packing2000 -12.59pp（q=0.0065），平均只返回 2.42/1.68 块（预算与 v2 块长不匹配）；S1 小块 EvRecall -15.40pp（p=0.001）；S2 大块 Recall@10 -2.11pp（p=0.030）但 EvRecall +6.24pp；R2 top100 因 rerank 超时 fallback 按规则中止（#142） |
| 不显著（不采纳为优于 B0） | Q1 off +0.34pp p=0.43；Q2 llm +0.94pp p=0.118（FDR q=0.383；fallback 64/300=21.3%，改写 P50 1452ms）；R1 +0.39pp p=0.42；R3 +0.07pp p=0.90；S3 -0.37pp p=0.35；S4 +0.03pp p=0.96；C3 MMR -0.44pp p=0.38 |
| Q3 改写诊断（独立 60 题） | off nDCG@10 69.20% / rule 73.33%（**+4.13pp，p=0.017**）/ llm 71.86%（+2.66pp p=0.273 不显著，低于 rule；fallback 9/60，guard_failed 6，changed_vs_normalized 90%）；rule 对 mention/空白/长消息有显著修复，llm 对 typo 无帮助（60.48% vs off 64.28%，n=15 仅趋势） |
| P0-INGEST 真实摄取门禁 | **passed=true**：40 篇样本/48 chunks 逐字段签名一致、20 查询 top10/指标完全一致；修复 worker 写 v1 集合缺陷（commit `85378a7`）。**边界：正式 300 题索引由 `ProductionKnowledgeTarget` 直建，未对 5,183 篇做全量真实上传/COS/ingestion** |
| 能说明 | 本机 M5 Pro/48GB、Ollama/llama.cpp 固定本地模型与 BEIR 英文摘要、隔离评测 KB 下的最新链路质量/延迟/成本；R4/R5 的证据覆盖收益；C1/C2/S1/S2 的显著权衡/退化；Q2/Q3 改写真实触发、守卫回退与延迟 token；真实上传样本与直建一致 |
| 不能说明 | 不能外推中文业务 golden、多轮群聊、越权/注入/安全、生成/回答质量/裁判（另立批次）；不能代表 H1 修复版 splitter-v2 上限；不能把样本 P0-INGEST 当 5,183 篇全量生产摄取验收；不能把缓存热 run 的延迟当冷模型/SLA；不能把非显著差异说成“无差异”（单 trial） |

## 2. 关键数字速览

**主网格（相对 B0，paired Bootstrap 1000 次，n=300；完整见 [评测分析/00-总览与指标口径.md](./评测分析/00-总览与指标口径.md) §4）**：
- 14 正式 run 总表与全指标（含 CI/切片/延迟/token/漏斗/多样性/打包/改写/切分质量）在 `archive/analysis_summary.json`；所有逐对 Δ/CI/p/翻转在 `archive/comparisons.json`。**不跨配置取均值**。
- 唯一显著提升：R4/R5 EvRecall@10 +8.78/+8.51pp（p=0.001）；反例/代价：top10 不同文档 10→9.42/9.44、单文档最多块 1→1.38/1.36。
- 显著下降：C1 nDCG -8.02pp / EvRecall -16.63pp；C2 -12.59pp / -23.33pp；S1 EvRecall -15.40pp；S2 Recall@10 -2.11pp（EvRecall +6.24pp）。
- Q2 改写：300 次调用、63,078 tokens、273/300 llm_used、228/300 changed（76.0%）、64/300 fallback（21.33%：timeout 27 + guard_failed 37）、guard 拦截含否定/极性/数字/实体/引号丢失；检索 P50/P95 2860/3460ms vs B0 1544/1823ms；nDCG +0.94pp p=0.118 不显著。
- Q3 诊断：60 题（独立），rule 显著优于 off（+4.13pp p=0.017），llm 不显著优于 off（+2.66pp p=0.273），详见 [评测分析/01-Query改写与Q3诊断.md](./评测分析/01-Query改写与Q3诊断.md)。
- 延迟基准（单组件直接调模型，非质量 run）：Embedding c1 P50/P95 18.9/20.0ms、c5 77.2/79.8ms；Rerank top40 c1 847.9/914.7ms、c5 4201.9/4365.2ms；top100 c1 2170.4/2300.8ms；Rewrite P50/P95 1489/2751ms、JSON 10/10。B0 检索冷 P50/P95/P99 1544/1823/1974ms（rerank P50 1221ms）；后续复用缓存 run（Q1/R3/R4/R5/C3/S4）的延迟/tokens 为热缓存口径，不代表冷启动。
- 真实摄取门禁：40 篇样本（33 单块+6 双块+1 三块）48 chunks 双侧全字段一致，20 查询 top10 与指标全等，`passed=true`（详见 [评测分析/05-真实摄取一致性.md](./评测分析/05-真实摄取一致性.md)）。
- 与 261219 历史对比：本轮 B0 77.10% vs 261219 生产完整链路 #97（API 模型+v1 切分+rerank）78.27%（Δ-1.17pp p=0.229 不显著；跨批混杂 embedding/rerank/切分，不能归因 splitter-v2）；vs 261219 生产无 rerank #78 73.46% 为 +3.64pp p=0.004；261219 未启用的 packing/MMR/LLM改写/真实摄取在本轮补测（C1/C2 显著下降、C3 无收益、Q2 不显著、P0-INGEST 通过），但本轮未复测沙盒/中文v0/冷SLO。详见 [评测分析/00-与261219历史评测对比.md](./评测分析/00-与261219历史评测对比.md)。

## 3. 文档与文档索引

| 文档 | 内容 |
|---|---|
| [00-测试方案与场景确认/00-测试方案与口径.md](./00-测试方案与场景确认/00-测试方案与口径.md) | 冻结方案：目标、数据/模型清单、B0/S/Q/R/C 分组、指标口径、流程图/步骤明细/数据落点、P0 门禁、边界 |
| [00-测试方案与场景确认/selected_groups.json](./00-测试方案与场景确认/selected_groups.json) | 14 正式组 + H1(blocked)/H2(not_run)/R2(aborted) 参数、预期、gold override hash、模型 |
| [00-测试方案与场景确认/gold_evidence_v2.json](./00-测试方案与场景确认/gold_evidence_v2.json) | **自建派生**（非官方/人工证据金标）v2 quote-only 证据金标：来源 v1 gold 文档块 quote（`cases.jsonl` 863 条=gold 文档 v1 全部 863 块的前 80 字符，见 `tools/enrich_beir_v3.py`；v2 匹配 863/863，coverage=1.0，版本 `v2-splitter-500-800-50-20261220`，SHA256 `5575dc17...d15380`） |
| [代码改动说明/00-总览与前后效果对比.md](./代码改动说明/00-总览与前后效果对比.md) | 本轮生产代码改动总览、文件/提交清单、前后效果与边界 |
| [代码改动说明/01-P0参数接线与gold证据重派生.md](./代码改动说明/01-P0参数接线与gold证据重派生.md) | 切分参数从 eval_spec 接线/索引指纹隔离/chunk 质量统计/gold v2 重派生与 runner override |
| [代码改动说明/02-Query改写本地模型接入与Q3诊断.md](./代码改动说明/02-Query改写本地模型接入与Q3诊断.md) | 改写 LLM model/temp/max_tokens/关思考、token 统计、fallback 分类修复、Q3 诊断切片 |
| [代码改动说明/03-评测指标补齐与真实摄取一致性门禁.md](./代码改动说明/03-评测指标补齐与真实摄取一致性门禁.md) | 候选/pre-rerank/rerank/packing/改写阶段指标、context v2 集合修复、P0-INGEST 门禁与数据审查 |
| [评测分析/00-总览与指标口径.md](./评测分析/00-总览与指标口径.md) | 总览：指标口径、全 14 run 表、配对对比、漏斗/切片/归因/延迟/token/生产差异/限制/归档链接 |
| [评测分析/01-Query改写与Q3诊断.md](./评测分析/01-Query改写与Q3诊断.md) | off/rule/llm 主集对比、Q2 真实调用/守卫/回退/延迟/token、Q3 60 题诊断切片 |
| [评测分析/02-切分参数.md](./评测分析/02-切分参数.md) | S1–S4 切分参数、chunk 质量、gold 覆盖、证据召回/Recall 权衡与归因 |
| [评测分析/03-候选与Rerank.md](./评测分析/03-候选与Rerank.md) | R1/R3/R4/R5/R2(中止) 候选池、rerank 前后收益、多样性与成本 |
| [评测分析/04-后处理与Packing.md](./评测分析/04-后处理与Packing.md) | C1/C2 packing 预算断崖根因、C3 MMR 无收益、裁剪/引用校验证据 |
| [评测分析/05-真实摄取一致性.md](./评测分析/05-真实摄取一致性.md) | P0-INGEST 真实上传/COS/Pulsar/worker vs 直建 40 篇样本逐环证据与边界 |
| [评测分析/06-逐题失败与归因.md](./评测分析/06-逐题失败与归因.md) | 交付前审查、代表案例五环证据链（含正文摘录）、确定性阶段归因与限制 |
| [评测分析/00-与261219历史评测对比.md](./评测分析/00-与261219历史评测对比.md) | 与 261219 历史评测（生产链路已打通但未启用 splitter-v2/LLM改写/packing/MMR/真实摄取等功能）对比：跨批配对、能力覆盖映射、切分/rerank/文档聚合差异与不可比边界 |
| [评测分析/00-配置参数与名词口径.md](./评测分析/00-配置参数与名词口径.md) | 00 子文档：DocumentIR/IR、splitter-v1/v2、index_version v1/v2 等名词解释；B0 冻结参数逐项；14 正式组 + 非正式项具体配置/生效逻辑/结果；261219 对照配置与口径陷阱 |
| [archive/README.md](./archive/README.md) + [archive/SHA256SUMS](./archive/SHA256SUMS) | 归档文件说明/全字段原始数据 COS 链接/SHA256 校验；`archive/` 内其余 JSON/JSONL/日志由脚本生成 |
| [screenshots/README.md](./screenshots/README.md) + `screenshots/SHA256SUMS` | 17 张真实运行截图说明与 SHA256（monitor 创建/轮询演示 run、报告各页、代表案例） |
| [videos/README.md](./videos/README.md) + `videos/video-metadata.json` + `videos/SHA256SUMS` | 连续录屏 WebM（真实创建/轮询 #144 + 连续浏览报告页）、时长/分辨率/解码验证/SHA256 |

## 4. 复现与校验

```bash
# 0) 模型服务（本地固定）
ollama serve  # OLLAMA_CONTEXT_LENGTH=4096；qwen3-embedding:0.6b + qwen3.5:4b
llama-server -m /Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf \
  --reranking --pooling rank --embedding --host 127.0.0.1 --port 18081 \
  -c 16384 --parallel 4 -b 2048 -ub 2048 -t 12 -dev MTL0 -ngl all -fa on
# 1) 评测服务（本地模型 env；脱敏配置见 archive/services_metadata.json；GIT_SHA=1f8b521）
#    LLM_EMBED_MODEL=qwen3-embedding:0.6b LLM_EMBED_BASE_URL=http://127.0.0.1:11434/v1
#    KNOWLEDGE_RERANK_PROVIDER=local KNOWLEDGE_RERANK_MODEL=Qwen3-Reranker-0.6B
#    KNOWLEDGE_RERANK_BASE_URL=http://127.0.0.1:18081/v1/rerank
#    KNOWLEDGE_CHUNKER_VERSION=splitter-v2 KNOWLEDGE_PARSER_VERSION=document-ir-v2
#    KNOWLEDGE_INCLUDE_TITLE=true KNOWLEDGE_INCLUDE_SECTION_PATH=true KNOWLEDGE_INDEX_VERSION=v2
#    KNOWLEDGE_QUERY_REWRITE_MODEL=qwen3.5:4b KNOWLEDGE_QUERY_REWRITE_TIMEOUT_MS=2000
#    EVAL_EMBED_CONCURRENCY=2 EVAL_CASE_CONCURRENCY=1 BILLING_ENABLED=false
#    注：rag-eval-worker 需加载 commits 85378a7/13650ac/bbf47cf（改写/token/摄取修复）
# 2) 生成 gold v2 与冻结组
cd apps/rag-server
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/derive_gold_evidence_v2.py"
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/derive_rewrite_diagnostic.py"
# 3) 跑 14 正式 run（--label 可指定；注意 --force 曾清空 manifest 的脚本缺陷已通过 repair_manifest.py 重建）
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/run_groups.py"
# 4) Q3 冒烟/全量、P0-INGEST、单组件基准
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/run_rewrite_diagnostic.py" --smoke
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/run_rewrite_diagnostic.py"
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/ingest_parity.py"
uv run python "docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/benchmark_model_latency.py"
# 5) 导出归档 + 后处理 + 代表案例 + 报告页 + 截图录屏 + 元数据
cd /Users/jaytu/agent-server
uv run python apps/rag-server/tools/export_eval_runs.py \
  --out "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/archive" \
  --runs 127 128 129 130 131 132 133 134 135 136 137 138 139 141 140 142
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认"
uv run python repair_manifest.py
uv run python postprocess.py
uv run python compare_261219.py
uv run python export_representative_cases.py
uv run python generate_pages.py
uv run python serve_pages.py --pages /tmp/rag261220bench/pages --port 8765 &
node capture_media.js "$(cd .. && pwd)"
uv run python make_media_metadata.py
# 6) COS 全字段原始数据导出+上传+校验（凭据从本机密文，不写入仓库），归档清单与数据审查
uv run python export_cos.py
uv run python finalize_archive.py
uv run python verify_data.py
```

- **归档核验**：`archive/` 共 67 个文件，`archive/SHA256SUMS` 65 条覆盖除 `README.md`/`SHA256SUMS` 自身外全部归档文件并通过（`shasum -a 256 -c SHA256SUMS --quiet` ok；详见 `archive/data_review.json`）；全字段原始数据（含 `retrieved_contexts.content`、`metrics`、`trace`、`case_snapshot`）18 run/4,841 行 gzip 导出（59,095,870 bytes，SHA256 `6ca0e7fa...`)上传 COS 并回读 SHA256 校验一致，链接见 `archive/README.md` §3 与 COS `manifest.json`。
- **媒体核验**：截图 17 张有说明 + `screenshots/SHA256SUMS`；录屏 WebM 由 `verify_video.js` Chromium 解码校验（duration 119.08s、readyState=4、error=None、1440×900）并记录于 `videos/video-metadata.json` + `SHA256SUMS`；演示 run #144（录屏用）与 #143（首次录制脚本超时 bug 后留下的完成演示 run）记录在 `archive/extra_demo_runs.json`，不计入正式统计。
- **数据与文档审查**：`verify_data.py --no-write` 校验 14 run 各 300 行并重算 run 级均值（基于逐题已存储 `retrieval_metrics` 与 report/summary 对照，nDCG@10/Hit@10/Recall@10/EvRecall@10/MRR，0 处超容差差异；**不是**从 qrels 重算逐题指标）、R4 vs B0 配对对比重算一致、14×300 行 JSONL 可解析、每 run `evidence_gold_count` 合计 863、JSON/JSONL 解析 0 失败、文档相对链接 0 失效、archive SHA 全通过、无密钥模式命中，结果写入 `archive/data_review.json`（`ok=true, issues=[]`）；**另行独立复核**：用独立脚本从 `qrels.tsv` + 归档 `retrievedContexts` 重算 doc 级 8 项指标（nDCG@10/Hit@1/Hit@10/Recall@10/MRR/MAP@10/Precision@10/full_recall@10），14 run×300 题逐题 0 不符（未做第三方 IR 库外部交叉）。
- **测试与静态检查**：`test_knowledge_optimizations.py` 20 + `test_eval_platform_v3.py` 10 + `test_knowledge_ingestion.py` 5 + `test_parser.py` + `test_splitter.py` 共 47 passed；改动的生产文件（spec/targets/runner/cache/query_processor/retriever/packer/context/settings/llm/测试）`ruff check` All checks passed；`uv run python apps/rag-server/tools/check_docs.py` 通过（157 篇文档、1811 个相对链接；`评测/` 目录按规范跳过 front matter 校验，其相对链接由 `verify_data.py` 单独校验 0 失效）。

## 5. 关键边界与未覆盖项

1. **只测 BEIR SciFact**：未测中文业务 golden v0/扩题、多轮群聊、越权/注入/安全、跨语言、生成/裁判/LLM 回答；不能外推中文业务验收或端到端回答质量。
2. **正式索引为直建 + 样本级真实摄取门禁**：`production_knowledge` 真实 `KnowledgeRetriever` 检索路径；40 篇/20 查询真实上传→COS→Pulsar→rag-worker→PG/Milvus 与直建一致（`ingest_parity.json passed=true`），但未对 5,183 篇做全量真实上传；且真实上传 chunk `doc_id` 为 NULL（`source_id` 映射后一致）。
3. **模型固定**：Qwen3-Embedding-0.6B（Ollama Q8_0）、Qwen3-Reranker-0.6B（llama.cpp Q8_0）、Qwen3.5-4B（Ollama nvfp4 量化，实测非方案文字所称 Q4；4.5B 参数、约 6.8GB 驻留）；答案 Qwen3.5-9B 未调用仅配置留痕；外部 API 0 调用；单机 M5 Pro 48GB 结论不外推其他硬件/量化/服务化。
4. **单 trial / 不显著**：主网格单 trial；R1/Q2 等小提升不显著不得称提升；R4/R5 虽证据召回显著提升但 nDCG 不显著，只作灰度候选，需 3 trials 复验；H1 修复版 splitter-v2 未实现（blocked）、H2 未执行、R2 因 fallback 中止（#142）未纳入正式统计。
5. **延迟缓存口径**：`LocalReranker` 进程内确定性分数缓存导致后续复用 query/doc 的 run（Q1/R3/R4/R5/C3/S4 等）rerank calls/tokens/延迟偏低（热缓存），质量不受影响但延迟对比以 B0 冷 run 与 `model_latency_benchmark.json` 为准；单流 `EVAL_CASE_CONCURRENCY=1` 不代表线上并发。
6. **打包预算结论限定**：C1/C2 的显著下降来自 3000/2000 字符预算与 v2 块长（avg 1274 字符）不匹配（保留 2.42/1.68 块），不是“packing 永远无用”；未测试大预算档位。
7. **执行留痕/脚本故障**：Q2 首次 run #140 因 token 统计 bug 人工中止并同 spec 重跑为 #141；`run_groups.py --force --label Q2` 曾清空 `run_manifest.json` 其它条目，已按各 run report+selected_groups 校验重建（见 manifest `repairReason`）；#142 R2 中止；均保留在 `archive/aborted_runs.json` 与导出 report/results 中，不隐藏失败。

## 6. COS 原始运行时记录与链接

- COS 目录：`https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/`
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/SHA256SUMS)
- 原始数据：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/eval_runs.jsonl.gz)（全部导出 run 全列）· [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261220BEIR检索与召回优化本地模型基准/eval_results.jsonl.gz)（逐题全字段，含 `retrieved_contexts.content` 正文、`metrics`、`trace`、`case_snapshot`；`gzip -dc` 解压）
- 归档清单/校验：`archive/README.md`（文件说明与链接）、`archive/SHA256SUMS`；仓库精简归档与 COS 全字段原始包互补，不把精简归档冒充全字段原始记录。
- 媒体与演示 run：`screenshots/README.md`、`videos/video-metadata.json`、`archive/extra_demo_runs.json`；`archive/aborted_runs.json` 记录 #140/#142。
