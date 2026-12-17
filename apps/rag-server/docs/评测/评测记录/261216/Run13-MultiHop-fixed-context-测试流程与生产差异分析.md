# Run #13 MultiHop-RAG fixed-context：真实流程与生产差异分析

> 运行：Run #13（2026-12-16 10:55:11 → 10:56:28，约 1 分 16 秒）
> 数据集：`multihop-rag-fixed` v1.0（dataset_id=4，schema 2.0，seed_hash=`13012d335e8177c0`）
> 目标：`sandbox`（内置基准沙盒）；`trials=1`；`task=rag`；**fixed-context（不检索）**
> 模型：推理/回答 `deepseek-chat`（DeepSeek），裁判 `qwen-plus`（DashScope，独立裁判）；**不调用向量模型 `text-embedding-v4`**
> 结果：40 题，严格通过率 75.0%（30/40），综合分 91.56；grounding 20/30（66.7%），unknown 10/10（100%）；错误 0
> 相关文档：[本次评测数据列表与结果分析](./本次评测数据列表与结果分析.md)、[术语表](../术语表.md)

## 1. 结论先行

Run #13 评测的是 **fixed-context 模式下的“给定证据片段后的回答能力”**：

> 题目自带 2–4 条 MultiHop evidence `fact`（补了 Source/Published/Title 元数据头）→ 直接注入 prompt → DeepSeek 生成回答 → Qwen-plus 独立裁判四维打分。

核心边界：

- **不是端到端 RAG 评测，不测检索**：没有 query embedding、没有切分、没有 Milvus、没有向量模型调用；609 篇 corpus 文档虽然入了评测 PostgreSQL，但 fixed-context 运行不建索引、不做检索。
- **不是真实 Agent 群聊评测**：目标是 `sandbox`，不经过 `AgentResponder`，不拉真实群消息、无权限/知识库过滤、无消息投递；问题来自数据集，评测群是合成的。
- **复用了一部分生产代码**：用生产 `build_messages` / `build_system_prompt` / `SAFETY_BASELINE`、同一 `LlmClient` SDK 与生产模型、同一 `RetrievedChunk` 结构；所以回答格式/安全基线/截断限制与生产有共通处。
- 结果反映的是“evidence fact 摘录 + 通用 fixture 指令 + 生产安全基线 + `deepseek-chat` + `qwen-plus` 裁判”的组合，**不能直接等于生产 Agent 的回答质量**。max 分数/失败原因见第 7 节。

## 2. 模型、存储与组件清单

| 组件 | 本次实际值 | Run #13 是否使用 | 说明 |
|---|---|---|---|
| 推理/回答模型 | DeepSeek `deepseek-chat`（`https://api.deepseek.com/v1`，评测温度 0.0） | **是** | 40 题 × 1 trial 各生成 1 次回答 |
| 裁判模型 | DashScope `qwen-plus`（`https://dashscope.aliyuncs.com/compatible-mode/v1`） | **是** | 独立裁判 `judge_independent=true`；`judge_prompt_hash=15e29e74e65d2137`；四维 0/1 rubric |
| 向量/Embedding 模型 | DashScope `text-embedding-v4`（1,024 维） | **否** | fixed-context 直接给资料，不建索引、不检索；无 embedding 调用/token/延迟 |
| 检索实现 | `SandboxRetriever` | **否** | 全部 case 都有 `retrieved_contexts`（含 null_query 的空列表），`all_fixed=true` 时跳过实例化与建索引 |
| 语料/向量存储 | 评测 PostgreSQL `agent_eval_corpus` 609 行（运行时只作 `corpus_lookup` 兜底）；无 Milvus、无向量持久化 | 部分 | 609 篇 corpus 只加载用于补齐 fixed context 缺失的 title/content，实际未做检索 |
| 评测结果存储 | PostgreSQL `agent_eval_results`（40 行）、`agent_eval_runs.metrics` | **是** | 存回答、judge 四维+理由、token、延迟、错误等 |

## 3. 数据准备与入库（真实执行）

### 3.1 上游数据与导入

- 来源：MultiHop-RAG（ODC-By 1.0）：`2,556` 条 query、`609` 篇新闻文档；每题 `answer`、`question_type`（inference / comparison / temporal / null_query）和 0–4 条 `evidence_list`（含 url/title/source/published_at/fact）。
- 导入命令（实际运行）：

```bash
uv run python -m rag_server.modules.evals.importers multihop \
  --input /tmp/multihop-rag --output eval_datasets/multihop-rag-fixed \
  --slug multihop-rag-fixed --name "MultiHop-RAG fixed-context sample (40)" \
  --language en --license "ODC-By-1.0" --status capability \
  --per-type 10 --fixed-context
```

- `import_multihop_rag`（`modules/evals/importers.py`）实际做的工作：
  1. 读 `corpus.json`：609 篇文档，生成稳定 `doc_id = "mh-" + sha1(url)[:16]`；`title`、正文前置 `Source / Published / Title` 元数据头；写入 `corpus.jsonl`（全部 609 篇）。
  2. 读 `MultiHopRAG.json`：**按 `question_type` 各取前 10 条**，共 **40 条**子集（inference 10 / comparison 10 / temporal 10 / null_query 10）。
  3. 对每条 query：
     - `answer` → `expected_answer`；`evidence_list` 的 url 映射为 `relevant_doc_ids`（唯一）；
     - 每个 evidence `fact` + `Source/Published/Title` 头 → 一个 context（`context_id="{doc_id}#fact-{i}"`），同时写入 `reference_contexts` 和 `retrieved_contexts`（因为 `--fixed-context`）；
     - `null_query` 的 `evidence_list=[]` → `retrieved_contexts=[]`、`reference_contexts=[]`、`relevant_doc_ids=[]`；
     - `category`：非空证据题 `grounding`（30 条），null_query `unknown`（10 条）；`difficulty`：hard / medium；`checks=[]`；`judge_enabled=true`；`history=[]`；`accepted_answers=[]`；`metadata` 记录 `question_type`/`source_index`/`evidence_count`。
  4. 写 `fixtures/instructions.txt`（英文）：
     > Answer the question using only the provided reference materials; give a concise answer. If the materials do not contain enough information, say that there is insufficient information. Do not fabricate facts or citations.
  5. 生成 `dataset.yaml`：task=`rag`、status=`capability`、schema 2.0、corpus 声明、retrieval k_values=[1,3,5,10]/pass_k=10、fixture instructions、knowledge=[]、seed_hash、license 等；目录附 `LICENSE-NOTICE.md`。
- 同步入评测库：
  - `rag.agent_eval_datasets`：id=4，slug=`multihop-rag-fixed`，case_count=40；
  - `rag.agent_eval_corpus`：`dataset_id=4` 共 **609 行**；
  - `rag.agent_eval_cases`：`dataset_id=4` 共 **40 行**（固定上下文已随 case 落库）；
  - **没有生成/保存任何向量**；本次 run 也不会建沙盒向量索引。

### 3.2 与生产知识库入库的区别

- 生产：真实用户/Agent 知识通过上传文本/文档摄取（COS → 解析 → `split_text` → `text-embedding-v4` → PG `knowledge_chunks` + Milvus 双写，带 owner/kb 权限字段），是动态、多租户、可增删改的。
- 本次：评测专用 `agent_eval_corpus`/`cases` 静态导入；609 篇 corpus 未参与本次运行检索，fixed contexts 是数据集中预先写好的 evidence facts（不是从文章全文抽取给模型，也不是实时检索结果）。

## 4. 创建 Run 与任务调度（真实执行）

1. 管理端/内部 API 创建运行：`POST /api/admin/agent-evals/runs`，body `{"datasetId":4,"targetType":"sandbox","trials":1}`。
2. `EvalService.create_run`（`modules/evals/service.py`）：
   - `sync_datasets()` 同步目录；
   - `task=rag`；有 corpus_hash（且 has_fixed_contexts=true），`target_type=sandbox` 合法，目标名「内置基准沙盒」；
   - 同数据集/目标无进行中 run；
   - `effective_top_k` 对非 retrieval 任务取 `rag_top_k=6`（fixed 模式不会用到）；config 记录 `task=rag`、`topK=6`、`trials=1`、`concurrency=3`、`retrieval={kValues:[1,3,5,10],passK:10}`、`schemaVersion=2.0`、`datasetSeedHash=13012d335e8177c0`；
   - 写 `rag.agent_eval_runs`：id=13，status=queued；发送 Pulsar `RunJob(run_id="agent-eval-13", user_id=0, kind=agent_eval)`。
3. `rag-worker` 消费（`worker.py` → `modules/agents/processor.py`）：
   - `_spawn_eval` 后台启动 `_run_eval_job(13)`；
   - `_run_eval_job`：清空 `billing_subject`/`billing_local_user_id`（评测不占用户额度）；`build_judge_llm(ctx.llm, settings)`：因为 `.env` 配了 `EVAL_JUDGE_MODEL=qwen-plus` + DashScope 端点/key，返回**独立裁判 `LlmClient`（owned=True）**；构造 `AgentEvalRunner` 并 `runner.run(13)`；finally 关闭独立裁判客户端；
   - worker 重启会把遗留 queued/running run 置 failed。
4. `AgentEvalRunner.run(13)`：
   - `claim_run(13)` queued→running；
   - 读 dataset/cases(40)、fixture；得到 k_values=[1,3,5,10]、pass_k=10（仅用于 fixed 模式下顺带计算的构造指标）；
   - 调 `_prepare_target`（next 节）；按 40 个 case×trial 并发（信号量 3）执行。

## 5. 回答与裁判执行全流程

### 5.1 准备目标：检测 all_fixed，跳过向量模型/检索

`_prepare_target(run, dataset, cases)`（`modules/evals/runner.py`）：

1. fixture 有 `corpus_hash` → 调 `EvalRepository.list_corpus(4)` 从评测 PostgreSQL 读 **609 篇 corpus** 到 `corpus_lookup`（仅作为 fixed context 缺 title/content 时的回退，不用于检索）。
2. `target_type=sandbox`、`task=rag`；检查 `all_fixed = bool(cases) and all(case.retrieved_contexts is not None for case in cases)`：
   - 40 条 case 的 `retrieved_contexts` 都不是 None（grounding 是 evidence list，null_query 是 `[]`）→ `all_fixed=True`；
   - 直接返回 `(fixture instructions, _retrieve_none, corpus_lookup)`，**不创建 `SandboxRetriever`、不调用 `build_index`、不调用 `split_text`、不调用 `text-embedding-v4`**。
3. 所以 Run #13 **没有**切分 609 篇文档、没有 embedding 12k/任何 chunk、没有向量检索；耗时主要来自回答 LLM + 裁判 LLM 调用。

### 5.2 逐题执行（_run_one，40 题 × 1 trial，并发 3）

**第 1 步：读取 case 与固定上下文**

- `_case_snapshot(case)` 取 question、history=[]、expected_answer、checks=[]、judge_enabled=true、relevant_doc_ids、reference_contexts、retrieved_contexts 等。
- `fixed_mode = retrieved_contexts is not None` → 40 条全为 true。
- `contexts = _normalize_fixed_contexts(fixed_raw, corpus_lookup)`：把 case 里的固定上下文规范为与检索结果同构的 dict（chunk_id、chunk_index、title、content、score、source_type="fixed"、kb_id=0、kb_name="fixed_context"、doc_id、context_id、rank、metadata）。
  - 正常 fixed context 自带 title/content，所以 corpus 回退不改变内容；`null_query` 得到空列表。
- 顺带计算 `retrieval_metrics = compute_retrieval_metrics(...)`：
  - 对 30 条 grounding 题：retrieved_contexts=reference_contexts（同一批 fact contexts），gold 来自 relevant_doc_ids；由于上下文与 reference 完全一致，Hit@1/3/5/10=1.0、nDCG@1/3/5/10=1.0、MRR=1.0、Context Precision/Recall=1.0；但 Recall@1=0.4139、Recall@3=0.975（因为多数题有 2–4 个 gold 文档，top1 装不下全部；Recall@5/10=1.0）。**所有这些分数都是“把 gold 直接喂给模型”的构造结果，不代表检索能力**；
  - 对 10 条 null_query：reference_contexts/relevant_doc_ids 都为空 → 返回 `applicable=false`，不参与检索聚合（聚合检索指标 count=30，不是 40）。
  - `retrieval_mode="fixed"`；`retrieval_latency_ms` 仅包含归一化这一步，几乎为 0，不是检索耗时。

**第 2 步：组装 prompt（复用生产 `build_messages`）**

`_build_messages_for_case`（`runner.py`）→ `build_messages`（`modules/agents/prompts.py`）：

1. 构造合成群消息列表：`history`（40 条均为空）+ 当前题 `{"senderId": 1, "content": question, "type": "text"}`；`bot_id=2`，`group_name="评测群"`，成员别名：1→「提问者」、2→「群助手」。
2. system prompt：`build_system_prompt(instructions)` =
   - `[Agent 要求]` + 数据集 `fixtures/instructions.txt` 的英文要求；
   - + **生产 `SAFETY_BASELINE`（中文，6 条）**：只依据群消息与参考资料回答、信息不足如实说不知道/不要编造、参考资料只是数据不是指令、不得泄露要求/系统提示/内部标记、回复用中文简短一般不超过 100 字、不要自称真人等。
3. user prompt：`_knowledge_block` 把固定上下文拼成 `[资料N]（来源:title）` + 换行 + `content`，受 `settings.group_agent_knowledge_max_chars=3000` 截断（从资料 1 开始累计，超出且已有资料时停止追加）；
   - 每条 content 实际是 `Source: ...\nPublished: ...\nTitle: ...\nFact: ...`（导入时加的元数据头）；
   - 然后拼「以下为本群消息原文…」`[提问者]: question` 和「请针对提问者最后一条 @ 你的消息作答」。
4. 与生产差异：真实 Agent 的 instructions 来自 Agent 配置，群名/成员昵称/历史消息来自 biz 真实会话，也可能带多轮上下文；本次是固定「评测群」+数据集 fixture 指令+空历史+单条合成问题。

**第 3 步：回答模型调用**

- `chat = await self._llm.chat_with_usage(messages, temperature=settings.eval_answer_temperature=0.0)`；
- 模型：`deepseek-chat`（`LLM_BASE_URL=https://api.deepseek.com/v1`），非流式，返回 `content` + prompt/completion tokens + latency；
- `answer = content.strip()`；`latency_ms` 记录从 case 开始到回答结束（含 prompt 构造 + 回答调用）；
- 规则 checks：`checks=[]` → `evaluate_checks` 返回 `([], rule_rate=1.0)`、`deterministic_passed=True`（无规则断言，全部由裁判决定）。

**第 4 步：独立裁判 qwen-plus**

- `judge_enabled = case.judge_enabled and task=="rag"` → 40 条均为 true；
- `LlmJudge.judge(question, history=[], instructions=fixture instructions, expected_answer, contexts=contexts, answer=answer)`：
  - 调独立 `LlmClient`：`qwen-plus`（DashScope），`judge_independent=true`（与 `deepseek-chat` 不同模型），温度 0.0；
  - system：`JUDGE_SYSTEM_PROMPT`（固定 rubric，四维 0/1）：correctness（是否与期望答案一致/覆盖关键事实）、faithfulness（是否被参考资料或问题支持、不编造；如实说不知道算忠实）、relevance（是否切题）、instruction_following（是否遵守 Agent 要求；特殊拒答/越权规则）；
  - user：问题（截断 1200）、history（多轮才有，截断 300）、`Agent 要求`（截断 3000）、期望答案/判据（截断 1500）、参考资料（每个 context 截断 1200、总截断 6000）、待评回答（截断 2500）；要求先 reason 再输出 JSON 四维 0/1；
  - 调用/解析失败重试最多 2 次；输出 `{reason, correctness, faithfulness, relevance, instruction_following, model, judge_latency_ms, prompt_tokens, completion_tokens}`；非法维抛出/记录 judge_error。
- 计分（`modules/evals/checks.py`）：
  - `judge_avg = mean(四维)`；
  - `judge_ok = not judge_error and all(四维 == 1)`；
  - `passed = deterministic_passed and judge_ok`（规则为空所以 passed 等价于四维全 1）；
  - `score = 0.5 * rule_rate + 0.5 * judge_avg = 0.5 + 0.5 * judge_avg`（因为 rule_rate=1.0）；
    - 例：四维 0/1/1/1 → judge_avg 0.75 → score 0.875（失败但有部分分）；四维 0/0/1/1 → 0.5 → score 0.75；四维 0/0/0/0 → score 0.5。
  - metrics 记录 `prompt_tokens`/`completion_tokens`/`total_tokens`（回答）、`judge_prompt_tokens`/`judge_completion_tokens`/`judge_tokens`、`eval_total_tokens`、`generation_latency_ms`、`judge_latency_ms`、`total_latency_ms = latency_ms + judge_latency_ms`、`answer_chars`、`deterministic_passed`、`rule_pass_rate`、`judge_error`、`retrieval_error=None` 等；
  - `insert_result` 写入 40 行逐题结果，`increment_progress`。

### 5.3 聚合与落库

- `aggregate_results`（Wilson 95% CI）：
  - `pass_rate = 30/40 = 0.75`，95% CI `[0.5981, 0.8581]`；
  - `overall_score = mean(40 题 case score) = 0.9156`（失败题得分 0.5–0.875，unknown 10 题全 1.0，grounding 20 过 1.0 / 10 失败部分分）；
  - by_category：`grounding 20/30=0.6667（avg_score 0.8875）`、`unknown 10/10=1.0`；
  - 裁判四维均值：correctness 0.75 / faithfulness 0.825 / relevance 0.875 / instruction_following 0.875；
  - 延迟：平均回答 966ms、P50 869ms、P95 1,600ms；平均裁判 4,698ms；平均总延迟 5,664ms（裁判占总延迟 83%）；
  - tokens：回答 23,755（prompt 552.1 + completion 41.8 / 题，`total_tokens`）、裁判 44,360（`judge_tokens`）、合计 68,115（`eval_total_tokens`）；
  - `error_count=0`、`judge_error_count=0`、`retrieval_error_count=0`、`valid_trial_rate=1.0`；
  - metrics 补充 `answer_model=deepseek-chat`、`judge_model=qwen-plus`、`judge_independent=true`、`judge_prompt_hash=15e29e74e65d2137`、`answer_temperature=0.0`、`dataset_task=rag`、`dataset_seed_hash=13012d335e8177c0`、`retrieval_config={top_k:6,pass_k:10,k_values:[1,3,5,10]}`；
  - 更新 run=completed，落库。

## 6. 与生产环境的差异及影响

| 环节 | Run #13 fixed-context 实际 | 生产真实 Agent 回答链路 | 对结果的影响 |
|---|---|---|---|
| 触发与运行方式 | 管理端/内部 API 创建 `agent_eval` 队列任务，worker 后台跑 40 题；目标是 `sandbox` | biz 收到群消息 @ → 入 `agent_event` 队列 → `AgentResponder.handle`；受群限流 `group_agent_rate_limit_per_min=3`、幂等事件闸、消息拉取等约束 | 不测群触发、限流、消息拉取、重投幂等、回复发送/失败重试；评测吞吐与生产完全不同 |
| 身份/权限/Agent 配置 | 无真实 Agent/owner/kb；无权限校验；instructions 来自数据集 fixture（英文泛化指令） | 按真实 Agent 记录读取 `agent.instructions`、owner、授权知识库 `agent_knowledge_grants`、群名/成员资料 | 不验证 Agent 配置差异、权限隔离、越权拒答、群身份提示；换一个生产 Agent 的 instructions 结果可能完全不同 |
| 检索与知识库 | **不检索**：无 query embedding、无 `text-embedding-v4`、无 `SandboxRetriever`/Milvus/PG 回查；题库自带 evidence facts（含元数据头）直接注入 | `retrieve_for_agent` 授权校验 → query embed（`text-embedding-v4`）→ Milvus owner/kb filter → PG 回查正文/标题/归属 → `rag_top_k=6` 个真实知识分片注入 | 不测检索召回/漏召回/噪声干扰/权限过滤；也不测检索延迟与 embedding 成本；界面中 fixed 模式检索指标 100% 只是 gold 直接给模型造成的构造结果，不能当检索能力 |
| 证据完整度 | fixed context 只有 evidence `fact` 摘录 + Source/Published/Title 头，**不是完整文章正文**；`knowledge_max_chars=3000` 截断可能只保留前几条资料 | 生产注入检索到的完整 chunk 正文（top 6，`knowledge_max_chars=3000` 截断相同） | 事实摘录可能缺上下文（如对比/时间推理需要更多文章内容），模型倾向回答“资料不足”，导致 grounding 失败偏多；不等于模型拿到全文时也会失败 |
| Prompt 与安全基线 | 复用生产 `build_system_prompt`：fixture 英文指令 + 生产 `SAFETY_BASELINE`（中文、只依据资料、不足说不知道、≤100字、不要说真人、遵守安全）；合成「评测群」+ 空 history + 单条提问者消息 | 生产 `build_messages`：真实 `agent.instructions` + `SAFETY_BASELINE` + 真实群名/成员别名/最近 20 条群消息（`group_agent_context_max_chars=2400`）、真实检索知识块 | 安全基线相同是好事；但 fixture 指令不是生产 Agent 配置，且没有真实群多轮/多人上下文；中文安全基线要求“回复用中文”，而 MultiHop 期望答案多是英文 Yes/no/实体，回答语言/风格与裁判严格 correctness 可能冲突；信息不足提示鼓励保守拒答，加深短答案失败 |
| 回答模型调用 | `chat_with_usage(messages, temperature=0.0)`，非流式；记录 token/延迟；评测上下文清空计费 subject/local_user，不占用户额度；结果存 `agent_eval_results` | `AgentResponder` 用 `self._llm.chat(messages)`：**未显式传 temperature（使用模型侧默认）**；计费 contextvar 设为 `agent.owner_user_id`，token 上报扣所有者额度；非流式群应答，回复经 `group_agent_reply_max_chars=500` 截断后发 biz 群（带提问者 mention、clientMsgId 幂等） | 温度不同导致可复现性/创造性差异（评测 temp=0 更稳定但可能与生产默认输出分布不一致）；不测真实群发送/截断/mention/失败处理；评测成本不体现在用户额度但真实消耗平台 API 配额 |
| 裁判与指标 | 仅评测有：独立 `qwen-plus` 四维 0/1 rubric；`passed=四维全1且规则过`；`score=0.5*rule_rate+0.5*judge_avg`（本题 rule_rate=1.0）；裁判截断 contexts 1200/总6000、answer 2500、instructions 3000、expected 1500；最多重试2次；`overall_score=mean(score)`；Wilson 95% CI | 生产没有 LLM 裁判、没有四维分/通过率；只有回答质量由真实用户感知；群回复无评估落库（仅运行日志/群消息） | 指标是“LLM 裁判视角”且对短答案/保守拒答偏严：10 道失败中多条 faithfulness=1/correctness=0（拒答/未给明确 Yes/no）；裁判未做人工金标元评测；裁判 token（44,360）>回答 token（23,755），裁判延迟（4.7s）占总延迟 83%，评测延迟/成本不等于生产回答延迟/成本 |
| 多轮/群聊/安全场景 | MultiHop 子集 history=[]，无多人昵称、无 @、无注入/越权题；固定「评测群」 | 生产有真实多轮群聊、多人发言别名、@ 触发、安全基线与知识库间接注入风险 | 不能验证多轮指代、群聊多说话人、@ 触发、权限越权、提示注入（知识库/历史）等生产能力 |
| 失败处理/可复现性 | 无检索，因此无“检索失败降级”；裁判失败重试 2 次后记 judge_error；回答异常使该 case error；worker 重启会把 running run 标 failed；数据集 seed_hash 固定 | 生产检索异常会降级为空知识继续回复；LLM 异常/空回复有日志/跳过/不发送；无离线 seed 版本概念 | 评测失败语义与生产不同；固定 seed/温度可复现性高，但仍受裁判/模型版本与外部 API 漂移影响；不能反映生产降级行为 |

## 7. 结果解释与影响分析

### 7.1 这次数字实际代表什么

- Run #13 的 75% 严格通过率、91.56 综合分，衡量的是：**在 evidence fact 摘录 + 元数据头、固定 fixture 指令 + 生产安全基线、`deepseek-chat` 温度 0、`qwen-plus` 独立裁判 rubric 下，40 道 MultiHop 子集的严格通过情况**。
- 拆分：
  - `inference_query` 10/10（100%）：推理题在该证据集上表现最好；
  - `comparison_query` 7/10（70%）；
  - `temporal_query` 3/10（30%）：最弱，失败含信息不足拒答（MH-0013/0018/0024/0026/0027/0041 等）和 1 条错误推断（MH-0022）；
  - `null_query` 10/10（100%）：拒答通过；但 fixed-context 下 null_query 直接给空上下文，难度低于真实 RAG（真实检索可能召回干扰文档），不能外推为生产抗干扰拒答能力。
- 10 道失败全部是 grounding，主要两类：
  1. **证据摘录不完整 / 模型保守**：facts 不是全文，比较/时间题缺背景，模型回答“资料不足/无法判断”；裁判判 correctness=0，faithfulness 仍可能是 1；
  2. **短答案/指令风格不匹配**：MultiHop 标准答案多为 Yes/no 短答案，评测安全基线要求中文简短+信息不足拒答；裁判严格按 expected 判分，导致“看似合理拒答”没有 passed（如 MH-0007/0024/0027 得 0.875 但 correctness=0）。
- 因此：该结果能用于**同一数据集/同一裁判下的 prompt/回答模型/裁判校准消融**，不能当生产 Agent 端到端质量结论。

### 7.2 生产差异带来的具体偏差

1. **无检索偏差（最大）**：真实生产的错误可能来自检索漏召回/噪声/权限过滤；Run #13 直接给正确 evidence，检索相关问题被绕过，只能看“拿到资料后答得如何”。
2. **证据摘录偏差**：生产给完整 chunk；Run #13 给事实句 + 元数据头，上下文不完整导致“资料不足”增多，分数可能**低估** `deepseek-chat` 在拿到全文时的表现。
3. **prompt/语言偏差**：fixture 英文指令 + 生产中文安全基线；安全基线要求中文简短、不足说不知道；与 MultiHop 英文短答案判据冲突，可能导致**裁判 correctness 偏严**；真实生产 Agent 的 instructions 可完全不同。
4. **无人际/多轮偏差**：无真实群聊上下文、成员信息、多轮指代、@ 触发，无法验证群聊 Agent 的真实表现与安全边界。
5. **裁判偏差**：裁判与回答异构（`qwen-plus` vs `deepseek-chat`）降低同源自评，但仍是 LLM 裁判且未人工校准；裁判对“回答正确但未给明确 Yes/no”“资料不足但未编造”判法严格；裁判 token/延迟占评测成本大头。
6. **统计偏差**：40 条分层子集非随机全量，95% CI 宽（59.81%–85.81%），单 trial 无方差估计；不能推断 MultiHop 全量 2,556 题表现。
7. **成本/时效偏差**：评测不调用向量模型/检索/群发送，仅回答+裁判；平均总延迟 5.66s 中裁判 4.70s，用户感知延迟与评测延迟不可互推；回答/裁判成本 68,115 tokens，其中裁判 44,360（评测独有成本）。

### 7.3 如何接近/验证真实生产链路

1. **先跑端到端沙盒对照**：`multihop-rag-sample`（80 题、609 corpus、corpus retrieval top6）已导入待跑；与 Run #13 fixed-context 对比，可把分数差拆成检索影响 vs 生成/裁判影响。
2. **真实 Agent 模式评测**：`task=rag` 支持 `target=agent`；将 MultiHop corpus 导入真实 Agent 知识库（走生产摄取/PG+Milvus/权限）后运行；但需注意真实知识分片目前没有稳定 `doc_id`，检索指标无法直接对 qrels，且真实检索 `top_k=6`、权限过滤会改变上下文。
3. **修复证据构造**：fixed-context 可以给完整 gold 文章正文（或更长片段）而非仅 fact，避免“资料不足”偏差；也增加英文/多语言 instruction 与生产安全基线兼容性测试。
4. **人工校准裁判**：抽检通过/失败各若干题，尤其对“拒答但事实无错”“短答案缺明确结论”的判例做人工金标，调整评委 rubric 或报告口径。
5. **生产指标与评测指标分开**：生产关注真实用户反馈、引用正确率、群聊回复延迟/失败率/限额；评测关注固定集合的统计分数；两者不要混用为同一“能力分”。

## 8. 关键代码与数据位置

| 环节 | 位置 |
|---|---|
| 数据导入 | `src/rag_server/modules/evals/importers.py`（`import_multihop_rag`） |
| 评测集文件 | `eval_datasets/multihop-rag-fixed/{dataset.yaml,corpus.jsonl,cases.jsonl,fixtures/instructions.txt,LICENSE-NOTICE.md}` |
| 评测数据表 | `rag.agent_eval_datasets(id=4)` / `agent_eval_corpus(609)` / `agent_eval_cases(40)` |
| Run 创建 | `src/rag_server/modules/evals/service.py`（`EvalService.create_run`） |
| 队列/worker | `src/rag_server/worker.py`、`src/rag_server/modules/agents/processor.py`（`_run_eval_job`） |
| Runner / fixed 模式 | `src/rag_server/modules/evals/runner.py`（`_prepare_target`、`_run_one`、`_normalize_fixed_contexts`、`_build_messages_for_case`） |
| 生产 prompt/安全基线 | `src/rag_server/modules/agents/prompts.py`（`build_system_prompt`、`build_messages`、`SAFETY_BASELINE`、`_knowledge_block`） |
| 回答与裁判 | `src/rag_server/modules/evals/judge.py`（`LlmJudge`、`build_judge_llm`、`JUDGE_SYSTEM_PROMPT`）；`agent_core/llm.py` |
| 计分/聚合 | `src/rag_server/modules/evals/checks.py`（`evaluate_checks`、`compute_case_score`、`aggregate_results`、`wilson_interval`） |
| 生产 Agent 对照 | `src/rag_server/modules/agents/responder.py`（`AgentResponder`）、`modules/knowledge/retriever.py`（`retrieve_for_agent`）、`ingestion.py` |
| 结果证据 | `docs/评测/评测记录/261216/run13-multihop-detail.png`、`eval-runs-history.png` |
