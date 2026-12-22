# 261220 BEIR 检索与召回优化本地模型对比评测

> 运行日期：2026-12-20 ｜ 数据集：仅 BEIR SciFact v1.1 / schema 3.0（dataset_id=3，seed_hash `0af6ee826e00d764`，300 queries / 5,183 docs / 12,281 v1 chunks）
> 模型（本地）：Embedding = **Ollama `qwen3-embedding:0.6b`**（1024d，Q8_0，`http://127.0.0.1:11434/v1`）；Rerank = **llama.cpp `Qwen3-Reranker-0.6B`**（Q8_0，`http://127.0.0.1:18081/v1/rerank`）；**本批未调用任何外部 API 模型**（回答/裁判/LLM 改写均未调用）
> 对照数据（API 归档，未重跑）：261219 BEIR 官方 20 run 的 `text-embedding-v4`（1024d）+ `qwen3-rerank`/`gte-rerank-v2`
> 规范：[prompt.md](../prompt.md) ｜ 对照记录：[261219 BEIR 检索与召回优化测试](../261219BEIR检索与召回优化测试/README.md) ｜ 调研依据：[23-本地Embedding与Rerank组合调研.md](../../../research/eval/23-本地Embedding与Rerank组合调研.md) 第 27 行
> 结果摘要：本地 18 个 run 全部 completed、rerank fallback=0；相对 261219 API 同配置对照（20 组，各组检索配置不同，**不做分组均值**）：仅换 Embedding 的 6 组中纯 dense 显著退化（#106 vs #73 -6.25pp p=0.001；#110 vs #77 -6.33pp p=0.001），hybrid+title 4 组 -0.61~-1.54pp 不显著；rerank 11 组 vs qwen3-rerank 逐对均更低（-1.34~-3.07pp，6/11 组 p<0.05；最佳生产 #124 0.7662 vs API #97 0.7827 -1.65pp p=0.101；k50 #114 0.7646 vs #45 0.7780 -1.34pp p=0.200）；vs gte-rerank-v2 2 组逐对 +0.73pp（p=0.496）/-0.24pp（p=0.826）均不显著；BM25 对照与 API #72 完全一致（0 差异）。逐对明细见 [总览 5.1/5.2](./评测分析/00-总览与指标口径.md)。

## 0. 先讲人话：这套流程到底怎么走

本记录只做一件事：**把 261219 的 BEIR 检索评测里的外部 API 模型换成 23 号调研文档第 27 行推荐的本地组合（Qwen3-Embedding-0.6B + Qwen3-Reranker-0.6B），在完全相同的数据/场景/评测逻辑下，量出本地模型与 API 模型的质量、延迟和成本差距。**

- **输入与数据**：BEIR SciFact 300 题 / 5,183 篇文档 / 12,281 个 v1 chunk（`splitter-v1` 800/100 字符，与 261219 BEIR 官方 run 相同；**未启用 `splitter-v2`/DocumentIR**；未用中文集）。
- **执行**：`00-测试方案与场景确认/run_local_beir.py` 调真实评测平台 API 创建 18 个本地 run → `rag-eval-worker` 沙盒（精确余弦/内存 BM25/RRF）或生产目标（隔离评测 KB 的 PG+Milvus + 真实 `KnowledgeRetriever`）→ 用本地 Ollama 生成 1024d 向量、需要重排时调本机 `llama-server /v1/rerank` → top10 contexts 与 metrics 写 PG → 导出 `archive/`。
- **判分与对照**：`postprocess.py` 用与 261219 相同的 doc 级/证据级指标和同题 1000 次配对 Bootstrap，逐题比较本地 run 与 261219 同配置 API run（20 组 comparisons）；配置一致性校验除模型服务外全部一致（BM25 对照 0 差异验证流程未漂移）。
- **用户可见结果**：本地 Embedding 单查询更快（冷查询 P50 18.7ms vs API 149ms），但质量较弱（纯 dense -6.25pp nDCG）；本地 Reranker 能带来 +4.4~+4.7pp 的指定同 Embedding 基线配对增益，但同配置 rerank 逐对 nDCG@10 仍比 API qwen3-rerank 低 1.34~3.07pp（6/11 组显著），且冷 rerank 延迟 P95 ~1.45s，明显慢于 API 的 0.36~0.47s。
- **运行时差异（已留档）**：本地 rerank GPU 单流，rerank 组 `EVAL_CASE_CONCURRENCY=1`（避免并发 5 下 3000ms 超时 fallback；已排除的 #112/#113 人工要求中止，DB `error_msg=ABORTED` 但最终落库 300/300 且 296/298 条 fallback（见 `archive/aborted_runs.json`））；本地 rerank provider 有进程内确定性分数缓存（trace `cache_hits/computed_docs` 记录），质量不变但后 10 个 rerank run 的延迟/tokens 偏热，冷口径以 #114 与直接基准为准。
- **边界**：只回答本地 vs API 模型的 BEIR 检索差距；不代表中文/生成/端到端/生产上传摄取/生产默认启用已完成；本批不调用外部模型 API，也不把结果当 `splitter-v2` 切分优化复测。**配置记录缺口**：`evalSpec.runtime.concurrency` 全部为 5（rag-http 创建 run 的环境），但 rerank 组实际由 rag-eval-worker 以 `EVAL_CASE_CONCURRENCY=1` 执行（详见 05）。

## 1. 结论先行（能说明 / 不能说明）

| 项 | 结论 |
|---|---|
| 本地组合整体 | **按同配置逐对比较质量弱于 261219 API 组合：纯 dense -6.25/-6.33pp、hybrid+title -0.61~-1.54pp、rerank 逐对 -1.34~-3.07pp（6/11 显著）；不做跨配置均值。本地 Embedding 质量较弱，本地 Reranker 在 2 个 vs gte 配对中无显著差异、在 11 个 vs qwen3 配对中全部更低；延迟上本地 embedding 更快、本地 rerank 更慢** |
| 校准 | BM25-only 本地 #105 vs API #72 全部指标 0 差异；18 本地 run 配置除模型服务外与对应 API run 完全一致（`configDiffsExpectedOnlyModel={}`）；`strict_audit` 全绿（18/18 completed、模型/维度/切分/parser 统一、rerank local/Qwen3-Reranker-0.6B、fallback=0） |
| 本地最佳 | 生产 rerank #124（hybrid+title+doc1+rerank）nDCG@10 **76.62%**、Hit@10 89.33%、Recall@10 88.31%；沙盒最佳 #114（k50/tn50）76.46% |
| 与 API 最佳差值 | API #89 78.65%（同配置本地 #117 75.82%，-2.83pp p=0.008）；本地 #124 vs API #97 78.27%（-1.65pp p=0.101）；本地 #114 vs API #45 77.80%（-1.34pp p=0.200） |
| 能说明 | 本机 M5 Pro / 48GB / Q8_0 / Ollama+llama.cpp 下的真实 BEIR 本地模型质量、延迟、tokens 差距；评测流程与 261219 一致（BM25 对照 0 差异）；全部证据可复现/可查 |
| 不能说明 | 不能说本地模型应上线/不上线（仅当前模型与量化/硬件）；不能精确拆分 rerank 组的 Embedding/Reranker 各自贡献（仅 pure embedding 组是单变量）；不能外推中文/生成/端到端/生产并发；不是 `splitter-v2` 切分优化复测 |

## 2. 关键数字速览

**Non-rerank（只换 Embedding，6 个同配置配对；各组配置不同，不取均值）**：
- 纯 dense 显著退化：`local_dense` 0.6512 vs API #73 0.7137（**-6.25pp，p=0.001**）；`local_production_dense` 0.6357 vs #77 0.6990（**-6.33pp，p=0.001**）。
- hybrid+title 4 组：`local_hybrid_title` 0.7138 vs #74 0.7286（-1.48pp，p=0.103）；docagg 0.7237 vs 0.7358（-1.21pp，p=0.210）；doc_rrf 0.6936 vs 0.6997（-0.61pp，p=0.461）；生产 hybrid+title 0.7192 vs 0.7346（-1.54pp，p=0.103）。
- BM25 对照 0.6140 vs 0.6140（0 差异，p=1.0）。

**Rerank（本地 Embedding+本地 Rerank，11 个 vs API qwen3 的同配置配对；不做均值）**：
- 逐对 nDCG@10 全部更低（**-1.34~-3.07pp**），其中 6 组显著：#46→#115 0.7582 vs 0.7849（-2.67pp，p=0.011）；#56→#116 0.7440 vs 0.7747（-3.07pp，p=0.006）；#89→#117 0.7582 vs 0.7865（-2.83pp，p=0.008）；#90→#118 -2.48pp p=0.015；#94→#122 -2.55pp p=0.017；#95→#123 -2.60pp p=0.019。
- 5 组不显著：#45→#114 -1.34pp p=0.200；#91→#119 -1.85pp p=0.077；#92→#120 -1.84pp p=0.080；#93→#121 -1.54pp p=0.134；生产 #97→#124 -1.65pp p=0.101。
- **vs API gte-rerank-v2（2 个配对，不做均值）**：#49→#114 0.7646 vs 0.7573（+0.73pp，p=0.496）；#96→#115 0.7582 vs 0.7606（-0.24pp，p=0.826）；两者均不显著，仅说明这两个配置下未见显著差异。
- **本地 rerank 相对同 Embedding 指定基线的配对增益**：#107 hybrid_title 0.7138 → #117 k20/tn40 0.7582（**+4.44pp，p=0.001**）；#111 生产 hybrid+title 0.7192 → #124 0.7662（**+4.69pp，p=0.001**）；#108 docagg 0.7237 → #117 0.7582（+3.45pp，p=0.012）。doc1 同时压低 EvidenceRecall（#107 0.7770 → #117 0.6042，-17.28pp p=0.001；doc0 #122 0.8053 / doc2 #123 0.7690，与 API 同模式）。

**延迟/成本（直接模型基准与冷 run）**：
- Embedding 冷查询：本地 Ollama c1 P50/P95 **18.7/23.6ms**（首调冷加载 max 2.6s），c5 78.3/79.9ms；API 261219 冷 embedding c1 149/403ms、c5 159/328ms。本地暖查询明显更快。
- 本地首次建索引：dense build 295.2s / 1,765,310 tokens；hybrid title build 294.7s / 2,034,783 tokens；同模型缓存命中后 build ~1.0–1.5s。
- 本地 rerank 直接基准（40 docs ≤700字，9,492 tokens/req）：c1 P50/P95 **838.6/899.3ms**；c5 P50/P95 4159.9/4276.8ms（排队）。API 冷 rerank c1 P50/P95 300/513ms。
- 冷 run #114（k50/tn50）：rerank P50/P95 **1242/1448ms**，检索 P50/P95 **1262/1476ms**；API #45 检索 P95 466ms。本地 rerank 缓存命中后 #115–#123 多数 P95 17–73ms（不代表冷模型）。
- 全批 rerank 汇总：683 calls、4,252,264 tokens、cache_hits 101,080、computed_docs 16,642、fallback=0。

## 3. 文档与文档索引

| 文档 | 内容 |
|---|---|
| [00-测试方案与场景确认/00-测试方案与口径.md](./00-测试方案与场景确认/00-测试方案与口径.md) | 冻结方案：业务逻辑、数据、18 场景映射、模型/端点/参数、指标、流程、媒体与边界 |
| [00-测试方案与场景确认/selected_runs.json](./00-测试方案与场景确认/selected_runs.json) | 18 个本地 run 的完整 payload/options + 20 组 local↔API 对照映射 + 模型/权重信息 |
| [评测分析/00-总览与指标口径.md](./评测分析/00-总览与指标口径.md) | 本次总览：模型全量清单、指标口径、总体表/配对差距、结论、生产差异、限制与索引 |
| [评测分析/01-本地Embedding与API对比.md](./评测分析/01-本地Embedding与API对比.md) | 只换 Embedding 的 7 组对照（BM25 控制 + dense/hybrid/prod）、切片、索引/latency/tokens、失败案例 |
| [评测分析/02-本地Rerank与API对比.md](./评测分析/02-本地Rerank与API对比.md) | 11 组 rerank vs qwen3 + 2 组 vs gte、本地 rerank 净增益、缓存/延迟、失败与归因边界 |
| [评测分析/03-逐题差异与失败案例归因.md](./评测分析/03-逐题差异与失败案例归因.md) | 代表题完整证据链（case 535/768/690/185/1278/268/859）与 F-RECALL/F-RERANK/F-FUSION 归因 |
| [评测分析/04-延迟成本与本地资源配置分析.md](./评测分析/04-延迟成本与本地资源配置分析.md) | 直接模型延迟、冷 run 延迟、索引构建、缓存/并发、aborted #112/#113、资源占用 |
| [评测分析/05-评测业务逻辑与生产差异.md](./评测分析/05-评测业务逻辑与生产差异.md) | 实际生效配置/流程/落点、与生产环境差异、不能说明项与自检 |
| [代码改动说明/00-总览与前后效果对比.md](./代码改动说明/00-总览与前后效果对比.md) | 本轮代码/脚本改动总览（01 产品代码；02 评测脚本） |
| [代码改动说明/01-本地Rerank Provider与缓存支持.md](./代码改动说明/01-本地Rerank%20Provider与缓存支持.md) | `LocalReranker`、`/v1/rerank` 协议、缓存、trace、`eval_spec.rerank.base_url`、单测 |
| [代码改动说明/02-本地模型BEIR对比评测流程与脚本.md](./代码改动说明/02-本地模型BEIR对比评测流程与脚本.md) | selected_runs/驱动/后处理/延迟基准/报告页/录屏/归档脚本 |
| [archive/README.md](./archive/README.md) + [archive/SHA256SUMS](./archive/SHA256SUMS) | 归档说明与全部文件 SHA256（58 文件；含 18 run report/results、审计/配对/汇总/证据链/延迟/日志/中止与演示 run）；全字段原始数据（Run 105–126，22 run/6,600 条，含 context 正文）已按 prompt.md §6.5 上传 COS，直链见 archive/README.md COS 节 |
| [screenshots/README.md](./screenshots/README.md) + `screenshots/SHA256SUMS` | 14 张真实截图说明/哈希（总览/差距/延迟/模型/最佳 run/逐题证据/配对明细/归档/监控） |
| [videos/README.md](./videos/README.md) + `videos/video-metadata.json` + `videos/SHA256SUMS` | 1 段连续录屏（22.6s，1440×900，真实创建/轮询本地验证 run #126 + 报告/归档浏览） |

## 4. 复现与校验

```bash
# 1) 本地模型服务（本批实际）
ollama serve   # qwen3-embedding:0.6b 已安装
llama-server -m /Users/jaytu/models/Qwen3-Reranker-0.6B.Q8_0.gguf \
  --reranking --pooling rank --embedding --host 127.0.0.1 --port 18081 \
  -c 16384 --parallel 4 -b 2048 -ub 2048 -t 12 -dev MTL0 -ngl all -fa on
# 2) 评测服务（本地模型 env，脱敏；详见 00-测试方案与口径.md；运行完恢复 .env 默认 API 配置）
#    LLM_EMBED_MODEL=qwen3-embedding:0.6b LLM_EMBED_BASE_URL=http://127.0.0.1:11434/v1
#    KNOWLEDGE_RERANK_PROVIDER=local KNOWLEDGE_RERANK_MODEL=Qwen3-Reranker-0.6B
#    KNOWLEDGE_RERANK_BASE_URL=http://127.0.0.1:18081/v1/rerank
#    EVAL_EMBED_CONCURRENCY=2；正式 rerank 组 EVAL_CASE_CONCURRENCY=1
# 3) 运行 18 本地 run（manifest 可 resume）
cd /Users/jaytu/agent-server
uv run python "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型评测/00-测试方案与场景确认/run_local_beir.py"
# 4) 导出 18 run（ids 见 archive/run_manifest.json）
uv run python apps/rag-server/tools/export_eval_runs.py \
  --out "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型评测/archive" \
  --runs 105 106 107 108 109 110 111 114 115 116 117 118 119 120 121 122 123 124
# 5) 后处理/延迟基准/归档/报告页
cd "apps/rag-server/docs/评测/评测记录/261220BEIR检索与召回优化本地模型评测"
uv run python 00-测试方案与场景确认/postprocess.py
uv run python 00-测试方案与场景确认/benchmark_local_models.py
uv run python 00-测试方案与场景确认/finalize_archive.py
uv run python 00-测试方案与场景确认/generate_pages.py
# 6) 归档校验
cd archive && shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```

- **归档核验**：58 个文件、56 条 SHA256（README/SHA 自身除外）全部通过；18 个本地 run 归档 report/results 与 API 导出工具一致；API 对照源文件哈希记录在 `archive/reference_sources.json`。
- **媒体核验**：14 张截图有说明+SHA256；WebM 录屏 22.6s/1440×900/5.2MB，Chromium 解码验证 duration=22.6s、readyState=4、无错误；未裁剪/拼接；演示 run #125/#126 记录在 `archive/extra_demo_runs.json`，不计入官方 18 run。
- **文档校验**：本记录相对链接 0 失效；`check_docs.py` 通过（157 篇、1811 相对链接）。
- **代码单测**：`test_knowledge_optimizations.py` 16 passed；ruff 通过；代码改动在 `rerank.py`/`spec.py`/`settings.py`/测试，评测脚本在本记录 `00-测试方案与场景确认/`；评测时 `code.git_sha=c791a15-dirty`（工作区改动未提交，已记录在归档），对应代码与记录随后已提交（具体 commit 以仓库历史为准）。

## 5. 关键边界与未覆盖项

1. **仅 BEIR SciFact**：未测中文 golden v0/扩题、多轮、越权/注入、跨语言、生成/裁判/LLM 回答；不能外推中文业务验收。
2. **只换模型服务**：数据集/题数/v1 切分/融合/doc cap/rerank 参数/query 模式与 261219 对应 BEIR 场景一致；**未启用 `splitter-v2`/DocumentIR**；未重跑 API 对照（引用 261219 archive，源哈希在 `archive/reference_sources.json`）。
3. **本地模型配置**：Qwen3-Embedding-0.6B（Ollama Q8_0）与 Qwen3-Reranker-0.6B（llama.cpp Q8_0）；单机 M5 Pro 48GB；Q8 量化/运行时/硬件决定本批结果，不代表更强本地模型（4B/MLX/vLLM）或生产服务等级。
4. **并发与缓存口径**：#112/#113 人工要求中止后排除（CPU/并发超时；DB `error_msg=ABORTED`，最终 300/300 条中 296/298 条 fallback）；正式 rerank 组 `EVAL_CASE_CONCURRENCY=1`；本地 rerank 进程内分数缓存使 #115–#123 延迟/tokens 多为热缓存口径；冷延迟以 #114 与 `local_model_latency_benchmark.json` 为准；API 原批次并发 5 且缓存热。
5. **生产差异**：15/18 是 sandbox（不是生产）；3/18 production_knowledge 由 eval target 直接写隔离 KB，不走生产上传/COS/parser/ingestion 状态机；未做生产默认启用/灰度/回滚/线上压测；线上默认仍 `knowledge_rerank_enabled=false` 等旧配置。
6. **下一步建议**：本地同配置逐对落后（dense -6.25/-6.33pp、hybrid+title -0.61~-1.54pp、rerank -1.34~-3.07pp），rerank 延迟 ~2–3× API；若考虑本地替代，另开独立批次验证 Qwen3-Embedding-4B / Reranker-4B 或 MLX/vLLM/Q4 方案与本地硬件容量；不要用本批结果代表中文/生产验收。
