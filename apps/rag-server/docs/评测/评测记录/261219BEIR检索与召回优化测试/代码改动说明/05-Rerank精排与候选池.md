# 05 · Rerank 精排与候选池优化

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与前后效果对比.md) ｜ 对照优化方向：[02-Rerank精排与候选池优化](../../261219BEIR检索与召回测试基准/优化方向/02-Rerank精排与候选池优化.md) ｜ [06-后处理](./06-召回后处理与预算引用打包.md)
> 代码事实：`modules/knowledge/rerank.py`、`retriever.py`、`evals/sandbox.py`、`evals/targets.py`、`evals/spec.py`、`evals/runner.py`、`evals/report.py`；单测 `tests/test_knowledge_optimizations.py`

> **评测覆盖与更正（必读）**：本文件是欠费中断阶段写的初稿。充值后续跑已完成 #89–#96（BEIR rerank 网格）与 #97 生产 rerank、中文 #103；**最终官方 BEIR rerank 为 13 个 run（#45/#46/#49/#56 + #89–#96，qwen3 12/gte 2）+ 中文 #103，共 14 个，fallback=0**；最终最高是 #89（78.65%），#46 为 78.49%，两者同 k20 候选输入、差异 +0.16pp p=1.0 不显著。真实欠费事故 #62–#68/#70 发生在探索期、不入官方统计；官方 run 验证的是 rerank 成功路径，超时/fail-open/429 重试/欠费熔断/`fail_open=false`/`LexicalReranker` 仍只有单测或探索事故证据；`doc_max_chars=2000` 截断未消融。生产 rerank #97 P95 700ms（缓存热）超 SLO，默认关闭。完整覆盖见 [10-审计](./10-代码改动与实际评测覆盖审计.md)。

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（`[现状已有]`）**：生产与沙盒都没有 rerank：召回（dense 或 dense+BM25 RRF）后直接按向量/融合分数取 top_k。BEIR 上 Dense/RRF 有 14/13 题 gold 在候选里却排不进 top10（F-RERANK/F-FUSION），多金标 nDCG 低，MRR 69.88%。

**改动后（`[新增]`/`[改造]`）**：新增 `modules/knowledge/rerank.py`，定义可插拔 `Reranker` 协议与 `RerankConfig/RerankItem/RerankOutcome`：`DashScopeReranker` 把 query 与**已授权并 PG 回查后**的候选文本（`title + section_path + content`，单条截断 2000 字符）POST 到 DashScope text-rerank 端点（支持 `qwen3-rerank`/`gte-rerank-v2`），按返回 `relevance_score` 排序并记录 `usage.total_tokens`/耗时/attempts；`LexicalReranker` 提供本地确定性兜底/测试。`KnowledgeRetriever.retrieve`（`evals/sandbox.py` 同逻辑）在融合后对候选池 top_n 调 rerank，把分数/顺序带入后处理；`RerankConfig{enabled,provider,model,top_n,timeout_ms,fail_open,concurrency,doc_max_chars}` 冻结进 `eval_spec.rerank`，trace 记录 `used/fallback/error/model/latency_ms/tokens/calls/attempts`；`runner/report` 把 `rerank_tokens/rerank_calls/rerank_latency_ms/rerank_fallback/rerank_used` 写入逐题 metrics 并聚合 P50/P95 与 fallback 计数。

**异常与纪律**：超时/网络/5xx 自动退避重试（最多 3 次），仍失败时默认 `fail_open=true` 回退融合序并标记 `fallback=true`；**欠费/额度耗尽（400 `Arrearage` / `Free allocated quota` / `BudgetLimitExceeded` 等）不重试、不 fail-open、不换模型**——`DashScopeReranker` 立即置熔断标志并抛 `RerankQuotaError`，retriever/sandbox 透传该异常，`runner` 将整轮 run 标 failed 并保留已落盘进度（`STOP_QUOTA_OR_ARREARAGE`）。本次评测 run #62 起真实触发该事故：已按规范停止并留档（事后续跑见顶部更正：官方最终含 #45/#46/#49/#56 + #89–#96 + 中文 #103，共 14 个 rerank run，fallback=0；事故 run 不入统计）。

**效果（充值前阶段记录，最终结论见顶部更正）**：BEIR 300 题上当时 `qwen3-rerank` 最佳 #46（hybrid+title、candidate_k=20、top_n=50、doc1）nDCG@10 **78.49%**（最终 #89 78.65% 最高，#89/#46 同候选输入差异 p=1.0 不显著）（vs #74 72.86%，Δ+5.63pp，p=0.001）、Hit@10 **91.00%**（+13 gain/1 loss）、Recall 90.03%、MRR 75.41%、零命中 27/300；较 k50 配置 #45（77.80%，配对 p=0.071 未显著）更省 token（1.97M vs 2.96M）；`gte-rerank-v2` 同配置 #49 为 75.73%（qwen3 显著更优 p=0.021）。延迟：rerank 组 P95 检索耗时 356–466ms（含 rerank 网络 331–452ms），满足 ≤500ms（查询向量缓存命中前提）。

## 1. 一页速览（先看结论）

| 项 | 内容 |
|---|---|
| 改了什么 | 新增 `rerank.py`（协议/DashScope/Lexical/配置/欠费熔断）；retriever/sandbox 接入候选池→rerank→后处理；spec/targets 记录 rerank 配置；runner/report 聚合 rerank 指标与延迟 |
| 改前痛点 | 无 rerank，候选内 gold 排不进 top10（F-RERANK/F-FUSION），MRR/nDCG 天花板低 |
| 改后效果 | #46 nDCG 78.49%（+5.63pp 显著）、Hit 91.00%、MRR 75.41%；P95 408ms；rerank fallback=0；qwen3 优于 gte（同配置） |
| 证据 | `archive/run_45/46/49/56_report.json`、`comparisons.json`、`analysis_summary.json`；`archive/quota_interruption.json`；单测 rerank mock/退避/超时/欠费熔断/传播 |
| 能说明 | DashScope rerank 能显著改善排序；候选池/模型选择有实测差异；异常/欠费纪律已代码化+单测验证 |
| 不能说明 | 不能说明所有数据/语言上 rerank 都 +5pp（BEIR 英文科学摘要单 trial）；不能说明所有数据/语言/生产均有效（完整网格与生产 P95 见边界）；rerank 外发数据合规未评估（生产默认关闭） |

## 2. 改动前的问题

| # | 问题 | 证据 | 影响 |
|---:|---|---|---|
| 1 | 无 rerank 模块与配置 | 旧 `retriever.py`/`sandbox.py` 无任何重排调用 | 候选已含 gold 却排不进 top10（Dense 14 题 F-RERANK、Hybrid 13 题 F-FUSION） |
| 2 | 无候选池参数与精排 top_n 分离 | 旧生产只取 top_k；沙盒候选固定 20 | 无法用更大候选池给精排；无法按延迟/成本权衡 |
| 3 | 无失败/超时/限流/欠费处理 | 新领域无实现 | 外部 rerank 故障会拖垮或静默污染检索；欠费可能循环烧接口 |
| 4 | 无 rerank 用量与延迟观测 | 旧 eval_spec/trace/report 无 rerank 字段 | 无法计费/评估 P95/证明 fallback=0 |

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart TD
  subgraph RET["rag-http/rag-worker KnowledgeRetriever 或 沙盒 SandboxRetriever"]
    A1["融合后有序候选<br/>(candidate_k 并集)"]
    A2["截取 top_n → RerankItem<br/>(chunk_id/doc_id/title/section/content, 2000字截断)"]
    A3["DashScopeReranker.rerank<br/>POST text-rerank (qwen3-rerank/gte-rerank-v2)<br/>并发信号量=4, timeout=3000ms, 429/5xx退避≤3次"]
    A4{"成功?"}
    A5["按 relevance_score 重排 → 更新 score/order"]
    A6["fail-open: 保持融合序<br/>fallback=true + error 写 trace"]
    A7["欠费 400 Arrearage → RerankQuotaError<br/>实例熔断(后续不再发HTTP), 不 fail-open"]
  end
  subgraph OUT["输出与证据"]
    B1["packer 文档聚合/预算 → top_k contexts"]
    B2[("trace.retrieval.rerank:<br/>used/fallback/error/model/latency_ms/tokens/calls/attempts<br/>+ eval_spec.rerank")]
    B3[("PG agent_eval_results.metrics →<br/>run metrics.tokens.rerank_*/latency/optimization")]
  end
  subgraph EXT["外部"]
    D1["DashScope Rerank API<br/>(配额/欠费/429 错误码)"]
  end
  A1 --> A2 --> A3 --> D1
  A3 --> A4
  A4 -->|正常| A5 --> B1
  A4 -->|超时/网络/5xx| A6 --> B1
  A4 -->|Arrearage/额度耗尽| A7 -->|"runner 检出任一 RerankQuotaError → run failed 保留进度"| STOP["STOP_QUOTA_OR_ARREARAGE"]
  A5 --> B2
  A6 --> B2
  A5 --> B3
```

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | `rag-http`/`rag-worker`/`rag-eval-worker` | `RetrievalOptions` + `rerank_config_from_settings` | `eval_spec.rerank` 或 settings | `RerankConfig`（含 api_key 兜底 `llm_embed_api_key`，不写 spec） | 内存；`eval_spec.rerank` 脱敏字段（无 key） | 未知 provider 构造时报错 |
| 2 | 同上 | `retriever.py` / `sandbox.py` | 融合后候选、query | `RerankItem` 列表 top_n | 内存 | 空候选直接跳过 |
| 3 | 同上（async httpx + Semaphore） | `DashScopeReranker.rerank` | query + 文档文本 | `RerankOutcome(ordered_chunk_ids, scores, tokens, latency_ms, attempts)` | 内存；trace | 429/5xx/超时/网络：退避 0.3~2s 重试≤3；空/非法结果按错误处理 |
| 4 | 同上 | `DashScopeReranker` 错误分类 | HTTP status/body | 正常/失败/`RerankQuotaError` | 实例 `_quota_error` 熔断位 | **欠费立即 raise 并熔断；后续请求直接 raise 不发 HTTP** |
| 5 | 同上 | retriever/sandbox 重排 | outcome | 重排候选 + score | 内存 | 非欠费错误且 `fail_open=true` → 融合序 + `fallback=true`；`fail_open=false` 或无 fail-open 需求时 raise；**`RerankQuotaError` 永不 fail-open** |
| 6 | `rag-eval-worker` | `runner._stage_metrics_from_trace` + run 末尾检查 | trace/metrics | 逐题 `rerank_*`；任一 `error_msg` 含 `RerankQuotaError` → 整轮 failed | PG `rag.agent_eval_results.metrics`、`rag.agent_eval_runs` | 整轮 failed 时保留已落盘结果，供充值后续跑 |
| 7 | `rag-eval-worker`（汇总） | `report._stage_latency_metrics/_optimization_summary` | 逐题 results | `latency.avg/p50/p95_rerank_latency_ms`、`optimization.rerank_used_cases/rerank_fallback_cases/rate`、`tokens.rerank_*` | PG `agent_eval_runs.metrics`；归档 report | 无 rerank 时填 0 |

### 3.2 数据落点表

| 产物 | 落点 | 说明 |
|---|---|---|
| Rerank 配置（脱敏） | `eval_spec.rerank = {enabled,provider,model,top_n,timeout_ms,fail_open,concurrency,doc_max_chars}` | api_key 仅运行时从 settings 取，不写 spec/归档 |
| Rerank 请求/响应 | 仅网络与进程内存 | 输入为已授权并回查成功的 chunk 文本，不传题目答案/评测题面 |
| 逐题 rerank 审计 | PG `rag.agent_eval_results.trace.retrieval.rerank` + `metrics.rerank_*` | 含 used/fallback/error/model/latency_ms/tokens/calls/attempts |
| Run 级聚合 | PG `rag.agent_eval_runs.metrics.tokens.rerank_tokens/rerank_calls`、`latency.*rerank*`、`optimization.rerank_*` | 本次 4 个官方 rerank run：calls=300/300，fallback=0 |
| 事故留档 | `archive/quota_interruption.json`（从 API 逐题错误提取） | 真实 Arrearage 错误样本、fallback 计数 |
| 默认开关 | `settings.knowledge_rerank_enabled=false`、provider=dashscope、model=qwen3-rerank、top_n=50、timeout_ms=2000、fail_open=true、concurrency=4、doc_max_chars=2000 | 生产默认关闭；评测由 options.rerank 开启 |

### 3.3 文件/函数与关键实现

- `rerank.py`：`RerankQuotaError`(L46)/`RerankError`(L42)；`RerankConfig`(L51) `to_spec`(L66) 不含 key；`RerankItem.text_for_rerank`(L90)；`RerankOutcome.to_trace`(L112)；`LexicalReranker`(L149)；`DashScopeReranker.__init__`(L202，含 `_quota_error` 熔断位)、`_classify_http_error`（quota markers → 不可重试 QuotaError；429/5xx/Throttling → 可重试）、`rerank`（Semaphore 并发、httpx 超时、`usage.total_tokens` 累加、`output.results` index 越界/重复/NaN 防御、排序 tie 保原序）；`build_reranker`、`rerank_config_from_settings`、`rerank_items_from_chunks`。
- `retriever.py`：`RetrievalOptions.rerank`；retriever 重排段在融合与 pack 之间；`except RerankQuotaError: raise` 位于通用 fail-open 之前；trace 写 `rerank` 及降级原因。`sandbox.py` 同逻辑（候选池来自融合全量 top_n）。
- `targets.py`：`SandboxExactTarget`/`ProductionKnowledgeTarget` 构造共享 `Reranker` 实例（保持并发信号量与熔断位跨 case 生效）；`spec.py` 生成 `rerank` 与 `query/postprocess` 段。
- `runner.py`：`_stage_metrics_from_trace`(L140) 提取 rerank/rewrite/packing/citation 指标；run 结束检测 `RerankQuotaError` → 抛 `STOP_QUOTA_OR_ARREARAGE` 使 run failed。`report.py`：`_stage_latency_metrics`(L72)、`_optimization_summary`(L94) 聚合 rerank 延迟/fallback/usage。
- 单测：`test_lexical_reranker_and_dashscope_mock_transport`（排序/越界 index 忽略/tokens）、`test_dashscope_rerank_retry_quota_and_timeout`（429 重试成功、403 Arrearage 不重试抛 QuotaError、超时 RerankError）、`test_dashscope_rerank_quota_trips_circuit_breaker`（熔断后不再发 HTTP）、`test_retriever_rerank_fail_open_and_fail_closed`、`test_retriever_propagates_quota_error_even_with_fail_open`。

## 4. 改动前后效果对比

| 验证 | 改动前 | 改动后 | 证据 |
|---|---|---|---|
| BEIR nDCG@10 | 基线 #74 72.86% | #45 77.80%（k50/top50, Δ+4.93pp p=0.001）；**#46 78.49%**（k20/top50, Δ+5.63pp p=0.001）；#49 gte 75.73% | `archive/comparisons.json` |
| Hit@10 / MRR / 零命中 | 87.00% / 69.88% / 39 | #46：**91.00% / 75.41% / 27**（相对 #74 +13/-1 hit；#46 vs #56 doc0 Hit 互有 9题差） | `archive/run_46_report.json` |
| Rerank 模型对照（同 k50/top50） | — | qwen3 #45 77.80% vs gte #49 75.73%（Δ-2.07pp p=0.021 显著）；同 k20/top20 探索 #60 77.87% vs #58 76.08% | `comparisons.json`、`exploration_runs_index.json` |
| 延迟（P95 检索，含 rerank） | 无 rerank #74 19ms | #46 408ms（rerank P95 396ms）；#45 466ms；#49 439ms；#56 356ms；均≤500ms（查询向量缓存命中） | `analysis_summary.json` |
| Token 用量 | 0 | #46 rerank_tokens 1,973,964（300 calls）；#45 2,959,124；#49 3,256,466；#56 1,209,341；均 fallback=0 | `archive/strict_audit.json` |
| 异常处理单测 | 无 | 429 重试/超时/非法结果/欠费熔断/透传/缓存命中 全过 | 单测 245 passed |
| 真实欠费事故 | 无机制 | run #62 起 Arrearage：#62–#68 fallback 129/173/241/300/300/300/300，排除统计；#61 干净对照 78.20% | `archive/quota_interruption.json` |

## 5. 边界与未覆盖项

1. **充值后续跑已补齐**：欠费中断的 k20/tn40(#89 78.65% 最高)、k15/tn30(#90 77.98%)、k25/tn40(#91 78.10%)、k30/tn40(#92 78.15%)、k30/tn50(#93 77.94%)、doc0(#94 77.39%/Ev 81.87%)、doc2(#95 78.09%/Ev 77.41%) 与 gte k20/tn50(#96 76.06%) 均完成且 fallback=0；#89 vs #46 +0.16pp p=1.0 不显著，不得宣称 tn40 更优；gte 显著弱于 qwen3（#96 vs #46 -2.44pp p=0.005）；#62–#68 仍不可用于结论。
2. **数据外发合规**：DashScope rerank 会把 query 与候选 chunk 发到第三方；生产启用前需按租户/数据分级评估或换本地 cross-encoder（`Reranker` 协议已可插拔，本地实现未接入）。
3. **统计**：300 题单 trial、英文科学摘要；#46 vs #45 的 +0.70pp p=0.071 不显著（不能说 k20 一定优于 k50，只能说更省 token 且不劣）；切片 n=23 仅趋势。
4. **延迟口径**：P95 408/422ms 含缓存热查询 embedding（0 API 调用）+ 本地精确检索 + rerank 网络；充值后已测真实冷查询（`cold_query_latency.json`）：生产 v2 含 qwen3-rerank 并发1 P95 1000ms（embed 264 + search 364 + PG 29 + rerank 513），无 rerank P95 792ms/并发5 612ms；生产 rerank #97 缓存热 P95 700ms；在线 ≤500ms 未达标，生产 rerank 默认关闭。
5. **rerank 输入截断**：单文档 2000 字符上限；超长 chunk/表格可能被截断，未单独消融；`fail_open=false` 场景单测覆盖但生产未配置。
6. **默认关闭**：`knowledge_rerank_enabled=false`，生产需灰度/预算审批；本次仅证明离线 BEIR 收益与工程契约。
