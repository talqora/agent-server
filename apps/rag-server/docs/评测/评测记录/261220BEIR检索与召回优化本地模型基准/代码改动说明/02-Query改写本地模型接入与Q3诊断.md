# 02 · Query 改写 LLM 本地模型接入、参数/守卫修复与 Q3 诊断切片

> 所属评测：[../README.md](../README.md) ｜ 代码提交：`13650ac`（关思考）、`bbf47cf`（token 统计）、`1f8b521`（参数/守卫）｜ 相关文件：`modules/knowledge/query_processor.py`、`modules/evals/cache.py`、`modules/evals/spec.py`、`packages/agent-core/src/agent_core/llm.py`、`00-测试方案与场景确认/{derive_rewrite_diagnostic.py,run_rewrite_diagnostic.py}`

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：评测链路里 `KnowledgeRetriever.retrieve_for_agent` 会调 `query_processor.aprocess_query` 做查询处理。`mode=llm` 时，`llm_rewrite()` 调用注入的 `LlmClient.chat(messages)`：**没有传模型名**（用的是 rag-http/eval-worker 全局 `LLM_CHAT_MODEL` 或默认 `qwen2.5:7b`，不是评测方案要求的本地 `Qwen3.5-4B`）、**没有传 temperature/max_tokens**、也没有关闭思考模式；同时 `LlmClient.chat()` 只返回字符串，`llm_rewrite` 按 `ChatResult` 读取 `prompt_tokens/completion_tokens`，导致真实调用的改写 tokens 恒为 0（只有测试 Fake 才非 0）。更隐蔽的是：当模型正常返回且判定“不需要改写”（`standalone_query` 与原句相同）时，代码把它当成 `fallback_used=True`，把“模型正常判断无需改写”误记为回退。另外 Qwen3.5-4B 在 Ollama 上默认开启 thinking（`ollama show`：thinking default true），实测在 OpenAI 兼容 `/v1/chat/completions` 传顶层 `think:false` **不生效**（返回 `reasoning` 且 `content` 为空，256 tokens 被思考耗尽），必须用 `reasoning_effort: "none"`。

**改动后**：
- `query_processor.llm_rewrite` 通过 `llm.chat_with_usage`（`CachedEmbeddingClient` 也转发该方法，回退 `chat`）调用，按目标函数签名过滤参数，传入 `model`（`knowledge_query_rewrite_model`，本轮显式配置为本地 `qwen3.5:4b`）、`temperature=0.0`、`max_tokens=512`、`extra_body={"reasoning_effort":"none"}`；真实拿回 `prompt_tokens+completion_tokens` 记入 `rewrite_tokens`。
- `KnowledgeRetriever.retrieve` 从 settings 读取改写模型/超时 2000ms/max_chars 300/缓存 3600s/温度/max_tokens/关思考并传给 `aprocess_query`；`ProcessedQuery`/trace 新增 `llm_model` 与 `changed`（`retrieval_query != original`），系统提示词抽为 `LLM_REWRITE_SYSTEM_PROMPT` 并在 `eval_spec.query.rewrite_prompt_sha` 留痕。
- 修正 fallback 分类：只有 `llm_timeout/llm_unavailable/llm_parse_failed/llm_empty_query/llm_too_long/llm_error:*` 或守卫失败才记 `fallback_used=True`；正常返回但无需改写记为 `...llm:unchanged:<reason>`，不计 fallback。
- `LlmClient.chat/chat_with_usage` 增加可选参数 `model` 与 `extra_body`（OpenAI SDK 透传到请求体），不改默认行为；`spec.py` 的 `query` 段冻结 `rewrite_model/timeout_ms/max_chars/history_turns/cache_ttl_s/temperature/max_tokens/disable_thinking/prompt_sha`；`postprocess.py`/分析脚本汇总改写 calls/tokens/changed/fallback/guard/latency。
- 新增冻结诊断切片 `derive_rewrite_diagnostic.py`：从 BEIR 300 题按固定 seed 抽 60 题，4 类扰动各 15（mention/whitespace/long_message/typo），产出 `rewrite_diagnostic_cases.json`（hash `d9d24b3f...e3826`，不混入官方 300 主集）；`run_rewrite_diagnostic.py` 对 B0 同一隔离 KB #41 用真实 `KnowledgeRetriever` 跑 off/rule/llm 三遍（`--smoke` 支持 5 题冒烟），输出去 `archive/rewrite_diagnostic.json` 与 `rewrite_diagnostic_results.jsonl`。

**用户可见效果**（数值见 §4 实测）：Q2 实际调用本地 `qwen3.5:4b` 并记录真实 tokens/延迟/守卫/回退；Q3 诊断切片能量化 off/rule/llm 在 mention/空白/长消息/typo 四类查询上的触发、守卫与检索指标变化。

## 1. 一页速览（先看结论）

| 项 | 结论 |
|---|---|
| 改了什么 | 改写 LLM 参数完整透传（model/temperature/max_tokens/关思考）、token 真实统计、fallback 分类修正、trace/spec 留痕、Q3 冻结诊断切片与执行脚本 |
| 改动前痛点 | 实际可能走默认模型/API；tokens 恒 0；正常“无需改写”被算回退；qwen3.5 思考模式导致空 content/超时 |
| 改后效果 | 所有正式 run `eval_spec.query.rewrite_model=qwen3.5:4b`、`timeout_ms=2000`、`disable_thinking=true`、`rewrite_prompt_sha` 记录；Q2 逐题 trace 有真实 `llm_model/rewrite_tokens/rewrite_latency_ms/changed/fallback/guard_result`；Q3 冒烟与全量结果单独归档 |
| 证据 | `archive/run_141_report.json`、`archive/rewrite_llm_smoke.json`、`archive/rewrite_diagnostic.json`、`archive/rewrite_diagnostic_results.jsonl`、单元测试 `test_llm_rewrite_passes_model_params_and_unchanged_is_not_fallback` |
| 能说明 | 本地 4B 实际调用可审计；超时/守卫/回退/延迟/token 真实记录；诊断切片验证不同扰动下的改写行为 |
| 不能说明 | 不能外推到中文口语/多轮指代真实业务（诊断切片是英文摘要+合成扰动）；单 trial 60 题仅趋势；不把改写结果当回答质量 |

## 2. 改动前的问题（代码事实）

1. `llm_rewrite()` 调 `llm.chat([...])` 不传 model/temperature/max_tokens；`knowledge_query_rewrite_model` 设置未生效。
2. 真实 `LlmClient.chat()` 返回 `str`，`getattr(chat_out,"prompt_tokens",0)=0`；即使传 `model`/`temperature`，`LlmClient` 也没有这些参数。
3. `aprocess_query` 把 `rewritten == segment` 且 `rewrite_reason != "no_rewrite_rule_matched"` 一律置 `fallback_used=True`，覆盖正常“无需改写”场景。
4. `qwen3.5:4b` 默认 thinking=true，OpenAI 兼容端点 `think:false` 不被识别（已实测）；关闭需 `reasoning_effort:"none"`。
5. 没有冻结的改写专项子集，BEIR 300 题 rule 模式几乎无触发，无法验证 mention/空白/长消息/typo 下的真实触发与守卫。

## 3. 改了什么

```mermaid
flowchart TD
  Q1["用户问题（BEIR/诊断切片）"] --> Q2["KnowledgeRetriever.retrieve → aprocess_query<br/>读取 settings: rewrite_mode / model=qwen3.5:4b / timeout=2000ms / max_chars=300 / cache=3600s"]
  Q2 --> Q3["normalize_query 去 @mention/压缩空白/抽问题句<br/>detect_query_types + extract_constraints"]
  Q3 --> Q4{"mode"}
  Q4 -->|off| Q5["原样 query"]
  Q4 -->|rule| Q6["rule_rewrite（多轮指代补主题）+ check_guard"]
  Q4 -->|llm| Q7["llm_rewrite → CachedEmbeddingClient.chat_with_usage<br/>model=qwen3.5:4b, temperature=0, max_tokens=512, extra_body.reasoning_effort=none<br/>Ollama http://127.0.0.1:11434/v1/chat/completions"]
  Q7 --> Q8["_parse_llm_json → standalone_query/variants"]
  Q8 --> Q9["check_guard（否定/数字/实体/引号必须保持）"]
  Q9 -->|ok| Q10["retrieval_query=改写; 记 changed/tokens/latency/llm_model"]
  Q9 -->|守卫失败/超时/解析失败| Q11["fallback_used=true 回退原 query 并记 reason"]
  Q10 --> Q12["query embedding → 检索…"]
  Q11 --> Q12
```

| 步骤 | 在哪处理 | 谁处理 | 输入 | 输出/产物 | 存到哪里 | 异常/降级 | 状态 |
|---:|---|---|---|---|---|---|---|
| 1 | `rag-eval-worker` | `KnowledgeRetriever.retrieve` → `aprocess_query` | settings 改写参数 + question | ProcessedQuery | trace.query_processing | 超时/异常回退原 query | 改造 |
| 2 | `rag-eval-worker` | `llm_rewrite` → `LlmClient.chat_with_usage` | system prompt + query | JSON → rewritten/variants/tokens/calls | 内存；trace | 超时 2s/解析失败/守卫失败 → fallback | 改造 |
| 3 | `rag-eval-worker` | `runner._stage_metrics_from_trace` | trace.query_processing | rewrite_* 逐题 metrics | PG `rag.agent_eval_results.metrics` | 无 | 改造 |
| 4 | 本机脚本 | `derive_rewrite_diagnostic.py` | BEIR cases.jsonl 300 | 60 题诊断切片 JSON + hash | `00-测试方案与场景确认/rewrite_diagnostic_cases.json` | 固定 seed 可复跑 | 新增 |
| 5 | 本机脚本 | `run_rewrite_diagnostic.py` | 诊断切片 + B0 KB #41 | off/rule/llm 逐题结果与汇总 | `archive/rewrite_diagnostic.json/results.jsonl`、`archive/rewrite_llm_smoke.json` | 失败/超时单列 | 新增 |

**数据落点**：改写配置冻结在 `rag.agent_eval_runs.eval_spec.query`；逐题改写 trace/metrics 在 `rag.agent_eval_results.trace.query_processing` 与 `metrics`（导出 `archive/run_*_results.jsonl`，全字段 context 正文在 COS）；诊断切片 JSON 在记录目录与 archive；不改动 BEIR 数据集。**代码位置**：`query_processor.py`（`LLM_REWRITE_SYSTEM_PROMPT` line 24、`_filter_chat_kwargs` line 330、`llm_rewrite` line 344、`aprocess_query` line 523）、`cache.py`（`CachedEmbeddingClient.chat_with_usage`）、`packages/agent-core/src/agent_core/llm.py`（`chat_with_usage/chat` 新增 `model/extra_body`）、`spec.py`（`query.rewrite_*` 留痕）、`settings.py`（temperature/max_tokens/disable_thinking 三个配置）。

## 4. 改动前后效果对比

- **单测**：`test_llm_rewrite_passes_model_params_and_unchanged_is_not_fallback` 断言 model/temperature/max_tokens/extra_body 传递、正常无需改写不算 fallback、tokens 真实 `10`；全量目标单测 30 passed。
- **真实调用验证**：直接以 `LlmClient` + `aprocess_query(mode=llm)` 调本机 Ollama `qwen3.5:4b`：单次延迟 1.16–1.80s，tokens/prompt+completion 约 198–244；normal return 且无需改写时 `fallback_used=False`；守卫失败（如 `polarity_lost:reduces`）回退原 query；OpenAI 兼容端点 `reasoning_effort:none` 下 `content` 为 JSON、无 `reasoning`，而顶层 `think:false` 仍会思考导致空 content。
- **Q2（BEIR 300 主集，run #141）实测摘要**：`rewrite_mode=llm`、实际模型 `qwen3.5:4b`；calls=300、tokens=63,078（约 210/题）、llm_used=273/300、changed=228/300（76.0%）、fallback=64/300（21.33%：timeout 27 + guard_failed 37，无 parse/error）、guard_failed_cases=37（12.33%）；改写延迟 P50/P95/P99=1452/2001/2002ms；检索总 P50/P95=2860/3460ms（B0 1544/1823ms）。质量：nDCG@10 78.04% vs B0 77.10%（+0.94pp，CI [-0.22,+2.16]pp，p=0.118，BH-FDR q=0.383 不显著）；Hit@10 91.33% vs 90.33%（p=0.50）；EvRecall@10 79.77% vs 79.61%（p=0.92）；vs Q1(off) nDCG +0.60pp p=0.252 不显著。按判据不采纳为默认。
- **Q2 vs Q1（off）辅助对比** 与 **Q3 诊断切片（60 题）**：见 [`../评测分析/01-Query改写与Q3诊断.md`](../评测分析/01-Query改写与Q3诊断.md) 与 `archive/rewrite_diagnostic.json`。
- **Q2 执行异常留痕**：首次 Q2 run #140 因旧 `chat()` 返回 str 导致 `rewrite_tokens=0` 被人工中止（DB error_msg=ABORTED，30/300 行），修复 commit `bbf47cf` 后用相同模型/参数/`eval_spec` 重跑得到 #141；#140 记录在 `archive/aborted_runs.json`，不计入正式统计。

## 5. 边界与未覆盖项

- `Qwen3.5-4B` 本地用 Ollama `qwen3.5:4b`（`nvfp4` 量化，4.5B 参数、约 6.8GB 驻留，实际由 Ollama MLX runner 运行），与方案所称“Q4”量化口径存在差异（以实际安装的 Ollama tag 为准，记录在 `services_metadata.json`）；本机 2000ms 超时下仍有部分查询超时回退，该现象如实报告。
- 改写模型只配了 `Qwen3.5-4B`，未调用 `Qwen3.5-9B`（答案模型仅配置留痕）；未做外部 API 对照。
- Q3 诊断切片是合成扰动（mention/空白/长消息/typo 各 15 题，<30 仅趋势），不等于中文业务多轮改写质量；LLM 改写 prompt 未针对中文/多轮专门调优。
- 改写缓存是进程内 `_REWRITE_CACHE`（TTL 3600s），多副本不共享；本轮单 worker 串行，缓存命中表现为 0 calls/0 tokens，不代表未调用模型。
