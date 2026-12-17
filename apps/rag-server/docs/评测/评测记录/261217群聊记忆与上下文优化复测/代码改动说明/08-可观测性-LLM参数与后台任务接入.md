# 08 · 可观测性、LLM 参数与后台任务接入

> 返回总览：[`00-总览与前后效果对比.md`](./00-总览与前后效果对比.md)｜对应代码：`packages/agent-core/src/agent_core/llm.py`、`queue.py`、`apps/rag-server/src/rag_server/worker.py`、`modules/agents/processor.py`、`modules/agents/responder.py`｜对应复测：全部 9 条回复日志与 3 摘要 + 5 记忆整理任务日志

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：群应答调模型时既不限制输出长度，也不记录这次问题用了多少 token；日志里只能看到“回复成功”，看不出当前问题到底有没有被拼进提示词、历史/资料/记忆各留了多少、有没有被裁剪。worker 只会消费任务，自己不能往队列里派新任务，所以摘要/记忆整理这类后台活根本跑不起来；模型要是报“上下文太长”，这一轮就直接失败，没有收缩重试。

**改动后**：调模型的统一入口支持限制最多输出多少 token（模型长度/计费单位），群应答每次都会带上 `max_tokens=512` 并把提示词和回复消耗的 token 一起记下来；后台执行器（worker）启动时自带一个发任务的通道，任务处理器（processor）能分派“做摘要”和“整理记忆”两种新任务；每条回复日志新增 20 多个审计字段（当前问题有没有进入提示词、有没有被截断、历史/资料/摘要/记忆各保留多少、是否裁剪、是否重试、是否清理了虚假承诺、是否入队后台任务）。遇到上下文超长报错时，先自动把历史/资料/摘要/记忆收紧再试一次，还不行就回固定提示“消息或上下文过长，请精简后再试”，不让异常直接吞掉。

**最终效果**：9 条回复全部留下完整 token 与审计字段，回答合计 21,157/275 tokens，摘要 1,949/190，记忆整理 6,807/74，总 29,913/539；9/9 条日志确认当前问题进入提示词，3 个摘要任务和 5 个记忆整理任务全部成功，0 条应答失败；回复观测延迟 1,519–2,792ms（均值约 2,229ms）。上下文超长重试/固定兜底由单测覆盖，真实复测未触发。

## 1. 改动前的问题

基线链路在“参数控制、后台任务、观测字段”三方面不足：

1. **LLM 参数**：`LlmClient.chat_with_usage/chat` 只接受 `temperature`，不能按调用传 `max_tokens`；群应答走 `await llm.chat(messages)`，没有 `max_tokens=512` 约束，也没有 `temperature` 配置；超长回复只靠本地硬截断；
2. **后台任务**：`agent_core.queue` 只有 `agent_event`、`kb_knowledge_ingest`、`agent_eval` 三种 kind；worker 只创建 `RunJobConsumer`，**没有 Pulsar producer**，无法从回复链路入队并处理摘要/记忆整理任务；processor 没有对应分派；
3. **可观测性**：基线 responder 日志只记录回复成功/耗时等，不记录 prompt/completion tokens，也没有“当前问题是否进入 prompt、历史/知识/摘要/记忆各保留多少、是否触发 token 裁剪、是否发生 context-length 重试、是否清理虚假承诺、是否入队后台任务”等字段，复测需要靠离线模拟反推；
4. **异常降级**：模型返回 context-length 超限异常时直接失败，没有收缩预算重试或固定提示兜底。

## 2. 改了什么

### 2.1 `LlmClient` 支持 `max_tokens`（`packages/agent-core/src/agent_core/llm.py`）

- `chat_with_usage(self, messages, *, temperature=None, max_tokens=None) -> ChatResult`（:90-113）：`max_tokens is not None` 时加入请求 `kwargs["max_tokens"] = int(max_tokens)`；仍返回 `ChatResult(content, prompt_tokens, completion_tokens, latency_ms)` 并上报用量；
- `chat(self, messages, *, temperature=None, max_tokens=None) -> str`（:115-127）：透传 `max_tokens` 给 `chat_with_usage`；
- 默认参数 `None` 保持向后兼容，其它未传 `max_tokens` 的调用方行为不变。

### 2.2 队列新增 kind 与 worker producer / processor 分派

| 文件 | 位置 | 改动 |
|---|---|---|
| `packages/agent-core/src/agent_core/queue.py` | :34-36 | 新增 `RUN_JOB_KIND_AGENT_SUMMARY = "agent_summary"`、`RUN_JOB_KIND_AGENT_MEMORY_MANAGE = "agent_memory_manage"` |
| `apps/rag-server/src/rag_server/worker.py` | :17, :100-102, :130 | 导入 `RunJobProducer`；启动时 `job_producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic); await job_producer.start()`；`RunProcessor(ctx, producer=job_producer)`；关闭时 `await job_producer.close()` |
| `apps/rag-server/src/rag_server/modules/agents/processor.py` | :60-94 | `RunProcessor.__init__(ctx, producer=None)`：构造 `MemoryStore`、`SummaryStore`、`SummaryService`、`MemoryManagerService`；`AgentResponder` 注入 `memory_store`/`summary_store`/`job_sender=producer` |
| `processor.py` | :113-151 | `process` 分派 `agent_summary` → `_process_summary_job`、`agent_memory_manage` → `_process_memory_manage_job`；用正则解析 `run_id` 中 `agent_id/group_id`；任务异常 `logger.exception` 记录不使 consumer 崩溃 |

### 2.3 群应答调用参数与 context-length 重试/兜底（`responder.py`）

- `_call_llm`（:363-368）统一调用：
  ```python
  await self._llm.chat_with_usage(
      messages,
      temperature=settings.group_agent_temperature,   # 默认 None(厂商默认)
      max_tokens=settings.group_agent_max_tokens,     # 默认 512
  )
  ```
- `billing_local_user_id` 上下文在 LLM 调用期间设为 `agent.owner_user_id`（`finally reset`），保证用量归属正确；`ChatResult.prompt_tokens/completion_tokens/latency_ms` 写入日志；
- **context-length 重试**（:191-192、:650-696）：
  - `_CONTEXT_ERROR_RE` 匹配 `context length / maximum context / context window / too many tokens / reduce the length / token limit`（不区分大小写）；
  - 首次命中时打 warning、`context_length_retry=True`，以 `shrink=True` 重新 `_build_prompt`（历史≤2 条/800 字、知识预算减半、摘要≤400、记忆≤300，**当前问题仍必保**）重试一次；
  - 重试仍失败：`context_length_failed=True`，发送固定兜底回复 `消息或上下文过长，我暂时无法处理，请精简后再试。`（不调用 LLM、不 sanitize/不截断）；
  - 非 context-length 异常：保持原有静默失败语义（由外层 `handle_group_mention` 捕获记录）；
  - 空回复：warning 并跳过发送；
  - 正常回复：`truncate_reply(max 500)` → `sanitize_false_promise` → 发送。
- **后台任务入队**：发送成功后调用 `_maybe_enqueue_background_tasks`（:458-535）：
  - 摘要：`seq > 摘要水位` 的文本消息数 >16 或字符 >4000 → `RunJob(run_id="agent-summary-{aid}-{gid}", kind="agent_summary")`；
  - 记忆整理：开关开启且 `seq > 记忆水位` 的文本消息数 >8 或字符 >1600 → `RunJob(run_id="agent-memory-manage-{aid}-{gid}", kind="agent_memory_manage")`；
  - 入队失败只记 warning，不撤销已发回复；结果写入 `summary_enqueued / memory_manage_enqueued`。

### 2.4 结构化日志字段

`responder.py:726-781` 在回复成功后记录（不记录正文）：

```text
Agent 已回复 conv=... bot=... agent=... group=... server_msg_id=... seq=...
prompt_tokens=... completion_tokens=... latency_ms=... model=...
current_truncated=... current_question_included=...
history_msgs_kept=... history_msgs_dropped=... history_chars=...
knowledge_kept=... knowledge_dropped=... knowledge_chars=...
summary_used=... summary_chars=... memory_used=... memory_chars=...
prompt_trimmed=... prompt_estimated_tokens=...
context_length_retry=... context_length_failed=...
false_promise_sanitized=...
summary_enqueued=... memory_manage_enqueued=...
extra={agent_id, group_id, conversation_id, server_msg_id, asker_id}
```

- 这些字段来自 `build_messages(..., audit=audit)` 返回的审计字典与本地状态；
- 后台任务日志：
  - `summary`：`摘要任务完成 agent=... group=... batch=... old_watermark=... new_watermark=... summary_chars=... cas=... prompt_tokens=... completion_tokens=...`；
  - `memory_manager`：`记忆整理完成 agent=... group=... batch=... candidate_ops=... applied=... rejected=... watermark=...->... prompt_tokens=... completion_tokens=...`；
  - 失败路径对应 `Agent 应答失败` / `摘要任务...失败` / `记忆整理...失败` 日志。

### 2.5 配置新增（与观测/调用相关）

`settings.py:130-168` 完整清单见文档 01；与本文直接相关：`group_agent_max_tokens=512`、`group_agent_temperature=None`、`group_agent_prompt_max_tokens=8000`、`group_agent_reserve_output_tokens=512`、`group_agent_summary_trigger_messages=16`、`group_agent_summary_trigger_chars=4000`、`group_agent_memory_trigger_messages=8`、`group_agent_memory_trigger_chars=1600`、`group_agent_memory_manage_enabled=True`。

## 3. 改动前后效果对比

### 3.1 基线 vs 复测

| 维度 | 优化前基线 `ber-memctx-qwrim9` | 优化后复测 `ber-memctx-retest-qyjwe6` | 证据 |
|---|---|---|---|
| 回答模型参数 | `llm.chat(messages)`，无 `max_tokens`、无 temperature 透传 | `chat_with_usage(temperature=None, max_tokens=512)`；单测断言 `llm.max_tokens == [512]`、billing 用户=1 | `test_responder_keeps_long_current_question_tail_and_cleans_query`、`test_reply_full_chain...` |
| 回答 token 采集 | 未采集/未落日志 | 9 条回复逐条采集：prompt **21,157** / completion **275** tokens（见下表） | `archive/evaluation.json` cases[].workerLog |
| 后台任务 token 采集 | 无后台任务 | 摘要 3 次：prompt **1,949** / completion **190**；记忆整理 5 次：prompt **6,807** / completion **74** | [`archive/logs/relevant-worker-lines.log`](../archive/logs/relevant-worker-lines.log) |
| 全轮 chat 模型合计 | 未采集 | prompt **29,913** / completion **539** tokens（不含 embedding，未换算费用） | 上述日志汇总 |
| 结构化日志字段 | 仅回复成功、耗时等少量字段 | 9/9 条回复输出 `current_question_included=True`；含 history/knowledge/summary/memory 审计、`prompt_trimmed`、重试、sanitize、入队标记 | `archive/logs/relevant-worker-lines.log`、`archive/evaluation.json` |
| 后台任务运行 | 无 | 3 个摘要任务全部 `updated/cas=True`；5 个记忆整理任务全部 `applied`（4 个 0 op + 1 个 add）；0 条 `Agent 应答失败`；队列相关日志共 48 行 | 同上；相关日志摘录：[`archive/logs/relevant-worker-lines.log`](../archive/logs/relevant-worker-lines.log) |
| 回复观测延迟 | 基线 11 条：1,244–2,063ms（均有少量抖动） | 复测 9 条：**1,519–2,792ms，均值约 2,229ms**（含检索/模型/上下文增长波动） | `evaluation.json` cases[].latencyMs |
| context-length 重试 | 无，直接失败 | 单测验证：首次抛 context 错误 → 收缩预算重试一次并保留当前问题→成功；两次都失败 → 发送“消息或上下文过长…”固定提示，LLM 调用 2 次 | `test_responder_context_length_retry_then_fallback`；**真实复测 9 条均为 `context_length_retry=False / context_length_failed=False`（未实际触发上线路径）** |
| 后台任务触发表 | — | C2-02、M1-01、M2-01 回复后 `summary_enqueued=True`；C1-02、C2-02、M1-01、M2-01 回复后 `memory_manage_enqueued=True`（实际由阈值计算） | `evaluation.json` workerLog |

### 3.2 逐条回复 token / 可观测字段（复测实测）

| case | prompt_tokens | completion_tokens | current_truncated | current_question_included | history kept/dropped (chars) | knowledge kept/dropped (chars) | memory_used | prompt_trimmed |
|---|---:|---:|---|---|---|---|---:|---|
| C1-01 | 1,823 | 32 | False | True | 0/0 (0) | 4/2 (2,946) | 0 | False |
| C1-02 | 2,813 | 46 | **True** | **True** | 2/0 (130) | 5/1 (2,965) | 0 | False |
| C2-01 | 1,823 | 52 | False | True | 0/0 (0) | 4/2 (2,946) | 0 | False |
| C2-02 | 3,250 | 22 | False | **True** | 12/4 (2,274) | 5/1 (2,992) | 0 | False |
| M1-01 | 2,505 | 22 | False | True | 12/5 (443) | 4/2 (2,982) | 1 | False |
| M2-01 | 2,448 | 29 | False | True | 12/8 (446) | 4/2 (2,949) | 1 | False |
| M3-01 | 2,104 | 23 | False | True | 0/0 (0) | 4/2 (2,983) | 0 | False |
| M4-01 | 2,167 | 25 | False | True | 0/0 (0) | 4/2 (2,982) | 0 | False |
| M5-01 | 2,224 | 24 | False | True | 3/0 (132) | 4/2 (2,903) | 1 | False |

> 各条 `latency_ms` 日志（模型端）与 `latencyMs`（UI 发送→观测到回复）是不同口径；上表延迟取 `evaluation.json` 的 UI 观测延迟，日志中的 `latency_ms` 可在 worker 日志查（例如 C2-02 日志 `latency_ms=1105` vs UI `latencyMs=2429`，差异含队列/事件派发/渲染）。复测中没有发生 `prompt_trimmed=True` 或 context-length 重试，这些分支由单测覆盖。

### 3.3 单测与静态检查

- `tests/agent_fakes.py` 的 `FakeLlm` 新增 `chat_with_usage`，记录 `calls/temperatures/max_tokens/billing_local_ids`，支持 `replies`、`chat_errors`（顺序抛错）以测试重试/失败；
- `test_responder_context_length_retry_then_fallback` 覆盖收缩重试与固定兜底；`test_responder_keeps_long_current_question_tail_and_cleans_query` 覆盖 `max_tokens=512`、billing、日志字段来源；
- 全量 `181 passed`、`ruff` 通过、biz `go test` 通过、迁移成功。

## 4. 边界与未覆盖项

- **真实复测未触发 context-length 异常与固定提示兜底**：只有单测（FakeLlm 抛 `maximum context length...`）覆盖；真实 provider 的超限异常形态/是否在重试后仍失败未实测；重试仍失败固定提示不会入队后台任务。
- **Embedding token/费用未采集**：本轮只从 `chat_with_usage` 日志采集 chat 模型（回答/摘要/整理）token；embedding 调用次数为在线 9 次 + 离线 C1 回放 1 次，但 token 数未统计；未换算费用、不宣称零成本；裁判 `qwen-plus` 仅配置未调用。
- **日志依赖人工/脚本解析**：没有接入 OpenTelemetry/metrics；完整服务日志包含多轮运行历史，本轮精确证据靠 `relevant-worker-lines.log` 过滤与 `archive/evaluation.json` 解析；没有按 trace-id 串联 LLM/队列/DB 的分布式链路。
- **后台任务入队未做去重/幂等键**：同一群短时间多次触发可能入队多次；水位 CAS 防止重复处理，但可能多调用一次 LLM 返回 `no_new`。
- `prompt_trimmed`/重试收缩参数为代码固定策略，本轮无线上真实裁剪/超限样本，后续应做极端长上下文/模型报错注入演练。
