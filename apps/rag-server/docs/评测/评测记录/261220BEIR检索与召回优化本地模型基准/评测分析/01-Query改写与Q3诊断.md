# 01 · Query 改写（off / rule / llm）与 Q3 诊断切片

> 所属评测：[../README.md](../README.md) ｜ 相关组：B0（rule,#127）、Q1（off,#128）、Q2（llm,#141）；Q3 诊断切片独立（60 题）｜ 原始数据：`archive/run_{127,128,141}_*.json`、`archive/comparisons.json`、`archive/rewrite_diagnostic.json`、`archive/rewrite_diagnostic_results.jsonl`、`archive/rewrite_llm_smoke.json`

## 0. 先讲人话：这套流程到底怎么走

这一篇检查“查询改写”这一环。每道题进入 `rag-eval-worker` 后，`KnowledgeRetriever.retrieve_for_agent` 先调 `query_processor.aprocess_query` 把用户问题处理成检索 query：`off` 原样使用（不做任何规范化）；`rule` 会去掉 @提及/控制符、压缩空白、长消息抽尾部问题句、多轮指代按规则补主题，并做否定/数字/实体/引号约束守卫；`llm` 会调用本机 Ollama `qwen3.5:4b`（temperature 0、max_tokens 512、`reasoning_effort=none` 关思考、2s 超时）按严格 JSON 输出 `standalone_query/variants`，再经同一守卫校验，守卫失败/超时/解析失败就回退原 query 并记录原因。改写后的 query 才进入 embedding、dense/BM25 召回、RRF 融合、本地 rerank、doc cap1，最终结果写 PG `rag.agent_eval_results`（trace 的 `query_processing` 留存 original/normalized/retrieval_query、guard、fallback、tokens、延迟、llm_model）。主集比较 B0(rule) / Q1(off) / Q2(llm) 三个 run 的 300 题同题配对 Bootstrap；另用一套**不改官方 300 题**的 60 题诊断切片（mention/whitespace/long_message/typo 各 15 题）跑 off/rule/llm 三遍，验证各类扰动的真实触发与收益。
**最终看到什么**：BEIR 300 题上 rule 与 off 几乎等价（只有 2 题空白规范化，nDCG@10 差 +0.34pp，p=0.43 不显著）；本地 4B llm 改写让 nDCG@10 从 77.10% 提到 78.04%（+0.94pp），但 95% CI 含 0、p=0.118、BH-FDR q=0.383 不显著，同时 76% 查询被改写（多为大小写/标点/改写措辞）、21.3% 触发回退（9.0% 超时 + 12.3% 守卫拦截否定/极性/数字/实体/引号丢失）、检索 P50 从 1544ms 升到 2860ms（改写 P50 1452ms、tokens 63,078）；诊断切片上 rule 显著优于 off（nDCG@10 +4.13pp，p=0.017，主要修复 mention/空白/长消息），llm 与 off 差异不显著且低于 rule、对 typo 无帮助（0.6048 vs 0.6428）。结论：Q2 不采纳为默认；rule 保留为默认。

## 1. 一页速览（结论先行）

| 检查点 | 判定 | 关键数字 |
|---|---|---|
| Q1 vs B0（off vs rule，主集 300） | **无显著差异；rule 保留为默认** | nDCG@10 77.44% vs 77.10%（+0.34pp，CI [-0.23,+1.11]pp，p=0.431，FDR q=0.622）；Hit@10 +0.67pp（p=0.63）；EvRecall +0.57pp（p=0.63）；rule 仅改变 2 题（0.67% 空白规范化） |
| Q2 vs B0（llm vs rule，主集 300） | **不显著、成本高、回退多，不采纳为默认** | nDCG@10 78.04% vs 77.10%（+0.94pp，CI [-0.22,+2.16]pp，p=0.118，FDR q=0.383 不显著）；Hit@10 +1.00pp（p=0.50）；Recall@10 +1.00pp（p=0.50）；EvRecall +0.16pp（p=0.92）；零命中 26 vs 29；检索 P50 2860ms vs 1544ms（+1316ms）；改写 P50 1452ms/P95 2001ms |
| Q2 vs Q1（llm vs off，辅助） | 不显著 | nDCG@10 +0.60pp（CI [-0.42,+1.59]pp，p=0.252）；EvRecall -0.41pp（p=0.67） |
| Q2 改写审计 | 实际调用本地 qwen3.5:4b，有回退/守卫拦截，可追溯 | calls=300、tokens=63,078（约 210/题）、llm_used=273 题、changed=228 题（76.0%）、fallback=64 题（21.33%：timeout 27 + guard_failed 37，无 parse/error）；guard_failed 37 类含 polarity_lost/negation_lost/entity_lost/number_lost/quoted_lost/negation_added/polarity_added；`eval_spec.query.rewrite_model=qwen3.5:4b`、timeout=2000、disable_thinking=true、prompt_sha=`cac5f8ca7138372e` |
| Q3 诊断切片（60 题，独立） | rule 显著优于 off；llm 不显著优于 off 且不如 rule | off nDCG@10 69.20% / rule 73.33%（**+4.13pp，p=0.017**）/ llm 71.86%（vs off +2.66pp，p=0.273 不显著）；llm changed_vs_normalized=90%、fallback=9/60（15.0%：timeout 3 + guard_failed 6）、token 13,345、改写 P50 1442ms/P95 1977ms |

**能说明**：在 BEIR 干净单轮英文科学陈述上，rule 与 off 等价；本地 4B llm 改写带来的 nDCG 小涨不显著、不满足“显著提升”判据且引入约 +1.3s 延迟、21% 回退与 76% 改写率，不能称为最优；诊断切片证明 rule 的 L0 规范化（去 mention/空白/长消息抽问题句）对脏查询有显著收益，llm 在 typo 等扰动上未显示出额外收益（且守卫拦截了约束丢失）。
**不能说明**：不能外推到中文口语/多轮指代业务（诊断切片是英文摘要+合成扰动，60 题每类 15 题仅趋势）；不能拿 Q2 的 +0.94pp 说“llm 改写无效”（CI 上界 +2.16pp 未排除小收益，需更大样本/多 trial 复验）；不能证明本地 4B 在其他 prompt/超时/量化下同样表现。

## 2. 检查点与判定口径

- Q1/Q2 变量：`query_rewrite_mode` = off / rule / llm（其余全部同 B0：同 KB #41、hybrid k20/rrf60、rerank top40、doc cap1、v2 gold 金标）。
- 改写指标口径：`rewrite_calls`/`rewrite_tokens`（Ollama usage 真实统计，修复了 chat 返回 str tokens=0 的 bug）；`llm_used`（成功调用且非 timeout/error）；`changed`（`retrieval_query != original_query`）；`fallback_used`（守卫失败或超时/解析失败/空/过长/error/不可用；正常返回且判定无需改写（standalone_query 与原句相同）不算 fallback，本轮修复）；`guard_failed_cases` = reason 含 `guard_failed` 的题（由 `check_guard` 确定性校验否定/极性/数字/实体/引号保留与长度）；延迟 P50/P95/P99 来自逐题 `rewrite_latency_ms`。
- Q3 诊断口径：`derive_rewrite_diagnostic.py` 固定 seed=20261220 从 300 题抽 60（mention/whitespace/long_message/typo 各 15，版本 `rewrite-diag-60-seed20261220`，文件 SHA256 `d9d24b3f...e3826`）；同一 B0 KB #41、同 B0 检索参数跑 off/rule/llm；输出 `changed_vs_normalized`（相对 L0 规范化后是否变化）与 fallback/guard/延迟/token，并用 60 题配对 Bootstrap（仅诊断，不混入官方主指标）。

## 3. 实际执行流程与证据

- **链路**：见 [`../00-测试方案与场景确认/00-测试方案与口径.md`](../00-测试方案与场景确认/00-测试方案与口径.md) §2 与 [`../代码改动说明/02-Query改写本地模型接入与Q3诊断.md`](../代码改动说明/02-Query改写本地模型接入与Q3诊断.md)。关键落点：改写配置/提示词哈希在 `rag.agent_eval_runs.eval_spec.query`；逐题改写 trace 在 `rag.agent_eval_results.trace.query_processing`（含 `original_query/normalized_query/retrieval_query/guard_result/fallback_used/changed/llm_used/llm_model/rewrite_calls/rewrite_tokens/rewrite_latency_ms/rewrite_reason`），逐题指标在 `metrics.rewrite_*`；归档在 `archive/run_141_results.jsonl`（精简）与 COS `eval_results.jsonl.gz`（全字段）。
- **主集配对对比**（`archive/comparisons.json`）：
  - Q1_vs_B0：nDCG@10 Δ+0.34pp CI [-0.23,+1.11]pp p=0.4306 q=0.622；EvRecall Δ+0.57pp p=0.6304；Hit 翻转见 comparisons。
  - Q2_vs_B0：nDCG@10 Δ+0.94pp CI [-0.22,+2.16]pp p=0.1179 q=0.3832（FDR 后不显著）；Hit@10 0.9133 vs 0.9033；Recall@10 0.9077 vs 0.8977；EvRecall@10 0.7977 vs 0.7961；MRR 0.7439 vs 0.7353；MAP@10 0.7362 vs 0.7260；full_recall@10 0.900 vs 0.890；零命中 26 vs 29；`hit10Transitions` 与逐题 delta 见 comparisons。
  - Q2_vs_Q1（辅助，不参与主网格 FDR）：nDCG@10 +0.60pp CI [-0.42,+1.59]pp p=0.2517；EvRecall -0.41pp p=0.6703。
- **Q2 改写行为抽检**：`archive/run_141_results.jsonl` 中 `rewrite_changed=true` 228 题；抽检前 5 例多为大小写/标点/小幅措辞简化（如 `"0-dimensional biomaterials show inductive properties." → "0-dimensional biomaterials show inductive properties"`、`"All hematopoietic stem cells segregate their chromosomes randomly." → "hematopoietic stem cells segregate chromosomes randomly"`），未出现中文输出（CJK 检索 query 计数 0）；guard_failed 37 题包括否定丢失（`negation_lost:not/no`）、极性丢失（`polarity_lost:increases/decreases/increased/decreased`）、新增否定/极性（`negation_added/polarity_added`）、实体/数字/引号丢失（如 `entity_lost:α/β/BAT/IR/γ/AIDS`、`number_lost:7489/10%/0/000,1`、`quoted_lost:...`）——这些都被守卫拦截回退原 query，未送入检索。
- **Q2 延迟/token 证据**：`archive/analysis_summary.json.runs.Q2.latency`：总检索 P50/P95/P99 = 2860/3460/3636ms（B0 1544/1823/1974ms）；阶段 P50：rewrite 1452ms、embed 21ms、search_dense 289ms、search_bm25 286ms、pg 20ms、rerank 1075ms、pack 0ms；`tokens.rewrite_tokens=63,078`、`rerank_tokens=3,965,625`、embedding_calls 300（cache hits 88 / misses 212，改写后 query 向量与缓存不一致）。
- **Q3 诊断结果**（`archive/rewrite_diagnostic.json`，独立于主集）：

| 模式 | n | nDCG@10 | Hit@10 | Recall@10 | EvRecall@10 | changed_vs_normalized | fallback | guard_failed | tokens | 改写 P50/P95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| off | 60 | 69.20% | 85.00% | 83.06% | 77.15% | 0% | 0% | 0 | 0 | 0 |
| rule | 60 | 73.33% | 91.67% | 90.28% | 83.61% | 25.00% | 0% | 0 | 0 | 0 |
| llm | 60 | 71.86% | 90.00% | 88.61% | 81.94% | 90.00% | 15.0%（timeout 3 + guard 6） | 6 | 13,345 | 1442/1977ms |

- Q3 按扰动分组（每类 15 题，n<30 仅趋势，详见 `archive/rewrite_diagnostic.json.byTransform`）：
  - mention：off 85.30% / rule 86.82% / llm 86.68%；rule 去 @mention 与 llm 接近；
  - whitespace：off 60.67% / rule 65.97% / llm 64.44%；rule 归一空格显著改善，llm 不如 rule；
  - long_message：off 66.55% / rule 76.25% / llm 75.83%；规则问题段抽取/模型改写均大幅改善；
  - typo：off 64.28% / rule 64.28%（rule 不纠错）/ llm 60.48%（llm 改写了 80% 但未提升该组，且有 20% fallback）——合成 typo 未显示 llm 收益。
- **Q3 冒烟**：`archive/rewrite_llm_smoke.json` 5 题 llm 模式全部 top10 命中（nDCG 100% 为在 5 个 mention 题上），5 次调用 976 tokens、延迟 avg 1653ms/P95 2001ms、1 次 timeout + 1 次守卫失败（polarity_lost:increases），验证 JSON 可解析与守卫/回退可记录。

## 4. 失败案例与归因（改写维度）

- **Q2 主要失败/风险不在检索下降而是成本与可靠性**：27 题（9.0%）2s 超时回退、37 题（12.3%）守卫拦截约束丢失回退原 query；合计 64 题（21.3%）最终使用原 query 检索（`archive/failure_attribution.json.runs.Q2.counts` 中 `F-REWRITE=15` 仅统计最终 hit 失败且被归类改写的题，回退总数以 `analysis_summary.runs.Q2.rewrite.fallback_cases=64` 为准）。回退保证不把坏改写送入检索，但让 Q2 实际生效改写比例只有 76% 左右，且改写延迟把检索 P50 推高约 1.3s。
- **Q2 改写未改词**：228/300 changed 中多数是标点/大小写/轻微措辞差异（如去掉句号、All→省略），这类改写对检索指标影响有限，解释 +0.94pp 不显著；不存在模型把查询翻译成中文进入检索的情况（CJK=0），但仍需注意 LLM 改写可能引入限定/丢细节（被守卫拦截 37 题）。
- **Q3 typo 组 llm 下降（60.48% vs off 64.28%，n=15 仅趋势）**：改写改变了拼写/措辞后未命中正确文档且未保留足够实体；部分被守卫拦截（6 题）回退原 query，其余可能引入偏差；样本太小不能定论，但不支持“llm 一定提升 typo 查询”的假设。
- **Q3 llm 与 rule 差距**：llm changed_vs_normalized 90% 但 nDCG 低于 rule，说明对这类英文查询规则规范化更稳；llm 只在长消息/mention 上与 rule 接近，无显著增量。

## 5. 限制、反例与下一步

- 本地 `qwen3.5:4b`（Ollama nvfp4/MLX runner）在 2s 超时下 P95 已顶到 2000ms（超时阈值），若放宽超时可能提高 llm 生效比例但也增加延迟；本批按方案冻结 timeout=2000ms，不事后调参凑结果。
- 单 trial、300 题主集下 1pp 级别差异不显著；Q2 CI 上界 +2.16pp 提示可能的小收益未被排除，如需决策应做多 trial 复验（仅当延迟/回退可接受时）。
- Q3 诊断切片为 BEIR 英文摘要+合成扰动（4×15 题），不是中文业务多轮口语；规则词表对中文多轮指代/否定覆盖有限，中文 golden 改写需另立批次验证。
- 未做：LLM 改写 `variants` 多查询融合实验（当前只使用 standalone_query）；改写 prompt 调优；RAGAS 类回答忠实性（本批 retrieval-only）。
