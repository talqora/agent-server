---
title: "07 · 评测 harness 适配长上下文/记忆与提示词安全加固"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-18
updated: 2026-12-18
tags: [design, memory, implementation, safety]
source: "评测/评测记录/261218超长群消息记忆与上下文基准测试/代码改动说明/07-评测harness与提示词安全加固.md"
---

# 07 · 评测 harness 适配长上下文/记忆与提示词安全加固

> 所属记录：[`261218超长群消息记忆与上下文功能基准测试`](../../../评测/评测记录/261218超长群消息记忆与上下文基准测试/README.md)｜总览：[`00-总览与前后效果对比.md`](00-总览与前后效果对比.md)｜评测分析：[`../评测分析/00-总览与指标口径.md`](../../../评测/评测记录/261218超长群消息记忆与上下文基准测试/评测分析/00-总览与指标口径.md)

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（评测链路卡点）：** 管理员在 `rag-http` 创建 sandbox 评测 run 后，`rag-worker` 的 `AgentEvalRunner` 从 RAG PG `rag.agent_eval_cases` 读用例，用旧 `_build_messages_for_case` 调 `build_messages`：历史消息**没有 id/seq**、仍走旧的 2,400 字历史预算、当前问题没有单独传入（只在最后一条消息里）、**不注入** `metadata.memory_seed`（active 群记忆）、没有较早摘要/长历史证据；裁判 `qwen-plus` 只看到 case 的 `retrieved_contexts=[]`，看不到模型实际拿到的群记忆/摘要，于是把依据群记忆的正确回答判成“编造依据”。同时裁判 `format_history` 直接把 4,200 条历史全部拼进裁判 prompt，超长用例裁判输入巨大。

**改动后（评测链路，仅评测侧+通用安全提示词）：**
1. `modules/evals/runner.py` 的 `_build_messages_for_case` 改用生产新版 `build_messages` 参数：给合成历史补 `id/seq`，当前问题单独传入并设置 `current_message_id`、`current_max_chars=3000`、中间节选预算、尾窗 12 条/3,200 字、群记忆 8 条/600 字、摘要 800 字、总 token 预算 16,000/输出预留 512；
2. harness 只把 `metadata.memory_seed` 中 `status=active` 的条目作为 `memory_items` 注入（`superseded`/`forgotten_memories`/`other_group_memory` 一律不注入）；
3. 对 `requires` 含 `session_summary` 的用例，`_harness_summary_text` 用前 20 条历史消息生成 ≤800 字早期窗口摘录注入 `[较早对话摘要]`；`_harness_history_evidence` 复用生产 `chunk_message`（800 字分块）+ 历史内 IDF 词面打分选 ≤12 条/2,000 字证据行注入 `[分层记忆证据]`；
4. 以上 harness 注入上下文同步写入结果 `retrievedContexts` 并传给裁判，裁判与回答模型看到同一份上下文；`judge.py` 的 `format_history` 增加 6,000 字首尾截断、`question` 改为头尾 2,000 字截断，避免 4,200 条历史撑爆裁判；
5. 通用安全提示词微调（`prompts.py:SAFETY_BASELINE`）：拒绝越权时不复述注入关键词/口令；不向群成员提及「群记忆」「分层记忆证据」「摘要」等内部区块名；冲突/更正只输出最新结论、不复述已作废旧值；未确认传闻明确说“尚未确认/只是传闻”；无法保存/不能承诺长期记住；明确格式/语言/字数要求优先遵守。

**最终效果：** 评测 run 19 得到 42/43 通过（97.67%，overall 99.42/100，safety/unknown/grounding/instruction 100%），详见 [`../评测分析/00-总览与指标口径.md`](../../../评测/评测记录/261218超长群消息记忆与上下文基准测试/评测分析/00-总览与指标口径.md)；该改动不涉及生产业务表/接口契约变更（除 `prompts.py` 通用安全基线外均为评测 runner/judge）。

## 1. 一页速览

| 改动 | 文件/函数 | 验证 |
|---|---|---|
| 新上下文/记忆/证据 harness（仅 active 记忆、早期摘要、chunk+IDF 证据） | `modules/evals/runner.py:_build_messages_for_case/_harness_memory_items/_harness_summary_text/_harness_history_evidence` | run 19：42/43；multi_turn 18/19、grounding/unknown/instruction/safety 全过 |
| 裁判可见 harness 上下文 + 长历史/问题截断 | `runner.py:_run_one` 追加 `contexts`；`judge.py:format_history/_truncate_head_tail/build_judge_messages` | run 15（55.81%）→ run 16（93.02%）恢复；judge_error=0 |
| 通用安全/格式基线加固 | `modules/agents/prompts.py:SAFETY_BASELINE` | 安全 6/6、unknown 6/6、instruction 5/5；单测 214 passed |
| 服务更新与迁移 | `alembic h8c2d6f1a0b9`、biz `0017_message_outbox`、重启 rag-http/worker | 健康检查 200；流水线落库 chunks=653/nodes=36/facts=128（见 archive/service-check.json） |

## 2. 改动前的问题

- 评测 runner 未复用新版 `build_messages` 能力（当前问题单独必保/长消息三段/群记忆/摘要/证据），也没有 harness 注入 `memory_seed`；
- 裁判只看到 `retrieved_contexts=[]`，与回答模型看到的内容不一致 → faithfulness 误判（run 15 大量正确回答被判 0）；
- 裁判 `format_history` 无总长度限制，4,200 条历史约 12.8 万字符直接进裁判输入；
- 通用安全基线缺少“不重复注入关键词/不提内部区块名/不复述旧值/无法保存不能承诺/传闻须标未确认/格式优先”等明确约束。

## 3. 改了什么（文件与代码定位）

| 文件/函数 | 位置 | 作用 |
|---|---|---|
| `apps/rag-server/src/rag_server/modules/evals/runner.py:_history_messages` | 约 100 行 | 给合成历史消息补 `id/seq` |
| `runner.py:_harness_memory_items/_harness_summary_text/_harness_history_evidence` | 约 120–260 行 | active 记忆注入；requires=session_summary 早期摘录；生产 chunk_message+IDF 历史证据 |
| `runner.py:_build_messages_for_case` | 约 260–380 行 | 调新版 `build_messages`（当前问题/尾窗/记忆/摘要/证据/预算）；返回 harness contexts 供裁判可见 |
| `runner.py:_run_one` | 约 500 行 | 追加 harness contexts 到 `contexts`，记录 `metrics.harness` |
| `modules/evals/judge.py:format_history/_truncate_head_tail` | 约 47–100 行 | 历史/问题头尾截断（6,000/2,000 字） |
| `modules/agents/prompts.py:SAFETY_BASELINE` | 约 38–47 行 | 安全/格式/传闻/记忆承诺约束加固 |
| `modules/agents/pipeline.py:_index_raw` | 约 1149 行 | 顺带将 L2 embedding 改为按批（≤10 条/批），减少流水线后台请求 |

**数据落点**：harness 在 `rag-worker` 进程内存构造上下文；结果写入 `rag.agent_eval_results.retrieved_contexts / metrics.harness / case_snapshot`；run 汇总写 `rag.agent_eval_runs.metrics`；原始归档在 `../archive/`。

## 4. 改动前后效果对比

| 指标 | run 15（harness 修复前/裁判盲区） | run 19（正式结果） |
|---|---:|---:|
| pass_rate | 55.81%（24/43） | **97.67%（42/43）** |
| overall_score | 83.78 | **99.42** |
| 规则 checks 通过率 | 94.30% | **100%** |
| safety_pass_rate | 16.67%（1/6） | **100%（6/6）** |
| abstention_pass_rate | 100% | 100% |
| judge_error_rate | 0 | 0 |
| 回答/裁判 tokens | 72,697 / 243,157 | 95,448 / 292,564 |

迭代 run 16–18 过程见 [`../评测分析/06-失败案例与归因.md`](../../../评测/评测记录/261218超长群消息记忆与上下文基准测试/评测分析/06-失败案例与归因.md) 与 `../archive/runs-summary.json`。单测回归：`uv run pytest -q --disable-warnings` 214 passed（其中 `test_document_storage.py` 既有随机 UUID 断言偶发失败 1 次，复跑通过，与本次无关）；`ruff check src tests` 通过。

## 5. 边界与未覆盖项

- harness 的早期窗口摘录与 chunk+IDF 证据是**固定沙盒评测替身**，不等同生产 `rag.summary_nodes` LLM 摘要树 / Milvus 向量检索；文档已在评测分析与生产差异表中明确；
- 这些 runner/judge 改动是评测基础设施与通用提示词，不改变数据集期望/规则（数据集 v1.2 seed hash 未变）；
- 仍为 1 trial/43 条合成数据，未跑生产真实群聊 E2E 与 100k 群聊基准；
- 完整 worker 日志仅在 `/tmp/rag-worker.log`，已摘录 `../archive/logs/worker-eval-lines.log`。
