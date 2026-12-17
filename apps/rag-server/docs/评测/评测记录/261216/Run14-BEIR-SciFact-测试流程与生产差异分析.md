# Run #14 BEIR SciFact 检索评测：真实流程与生产差异分析

> 运行：Run #14（2026-12-16 10:56:38 → 11:02:17，约 5 分 39 秒）
> 数据集：`beir-scifact` v1.0（dataset_id=3，schema 2.0，seed_hash=`b0c84dc33f04c699`）
> 目标：`sandbox`（内置基准沙盒）；`trials=1`；`task=retrieval`
> 结果：300 题，Hit@10 / pass_rate=83.67%，nDCG@10=71.37%，Recall@10=82.16%，MRR=68.72%，错误 0
> 相关文档：[本次评测数据列表与结果分析](./本次评测数据列表与结果分析.md)、[术语表](../术语表.md)

## 1. 结论先行

Run #14 评测的是**评测沙盒里的一套纯向量检索基线**：

> `生产同款 split_text 切分(800/100) + DashScope text-embedding-v4(1024维) + 内存余弦相似度 + top10`

不是生产完整 Agent 检索链路：

- **实际调用的模型只有向量模型** `text-embedding-v4`；不调用回答模型 `deepseek-chat`，也不调用裁判模型 `qwen-plus`（run 里的 `answer_model` / `judge_model` 只是配置留痕，chat token=0）。
- **语料和题目入了评测 PostgreSQL**（`rag.agent_eval_corpus` 5,183 行、`rag.agent_eval_cases` 300 行），但**向量没有入 Milvus、也没有持久化**；12,281 个 chunk 向量只存在该次 run 的 worker 进程内存里，run 结束即释放，重跑会重新 embedding。
- 复用了生产代码的 `split_text`、`LlmClient.embed` 和 `RetrievedChunk` 数据结构，但**没有走** `KnowledgeRetriever` / `Milvus` / `owner_user_id`+`kb_id` 权限过滤 / Postgres 正文回查 / 文档摄取流程。
- 因此它回答的是“当前 embedding + 切片 + 余弦 top10 沙盒方案在 SciFact 上的基线”，不能等同于“真实生产 Agent 检索系统验收”。

## 2. 模型、存储与组件清单

| 组件 | 本次实际值 | Run #14 是否使用 | 说明 |
|---|---|---|---|
| 向量/Embedding 模型 | DashScope `text-embedding-v4`（`https://dashscope.aliyuncs.com/compatible-mode/v1`，1,024 维） | **是** | 语料 12,281 chunks 建索引 + 300 条 query 逐条向量化 |
| 推理/回答模型 | DeepSeek `deepseek-chat`（`https://api.deepseek.com/v1`） | **否** | `task=retrieval` 不调用 chat；仅 run 配置记录 |
| 裁判模型 | DashScope `qwen-plus`（独立裁判配置） | **否** | `judge_enabled=false`、`judge_tokens=0`；仅配置记录 |
| 检索实现 | `rag_server.modules.evals.sandbox.SandboxRetriever` | **是** | 进程内 `_chunks` 列表 + 逐个 `_cosine` + 排序 |
| 向量存储 | worker 进程内存（Python list） | **是** | 不写 Milvus、不写 PG 向量表，run 结束释放 |
| 评测数据存储 | PostgreSQL 评测表 `agent_eval_datasets/corpus/cases/results` | **是** | 语料/题目/逐题结果/聚合指标落库；向量不入库 |
| 生产检索链路 | `KnowledgeRetriever` + `KnowledgeChunkStore(Milvus)` + PG 回查 | **否** | 仅复用 `split_text`/`LlmClient.embed`/`RetrievedChunk` |

## 3. 数据准备与入库（真实执行）

### 3.1 上游数据与导入

- 来源：BEIR SciFact（5,183 篇论文摘要、300 条 test query、`qrels/test.tsv` 339 行正相关标注）。
- 导入命令（实际运行）：

```bash
uv run python -m rag_server.modules.evals.importers beir \
  --input /tmp/scifact/scifact --output eval_datasets/beir-scifact \
  --slug beir-scifact --name "BEIR SciFact" --language en \
  --license "CC-BY-4.0 AND ODC-By-1.0" --status capability
```

- `import_beir`（`modules/evals/importers.py`）做的工作：
  1. 读 `corpus.jsonl`：`_id`→`id`、`title`、`text`，得到 5,183 篇文档；校验 id 唯一、text 非空。
  2. 读 `queries.jsonl`：保留在 qrels 中有正相关标注的 query，最终 **300 条**。
  3. 读 `qrels/test.tsv`：`query-id / corpus-id / score`，只保留 `score > 0` 的行，共 **339 行**，校验引用 doc 都存在于 corpus。
  4. 生成 canonical 文件：`dataset.yaml`（task=retrieval、retrieval.k_values=[1,3,5,10]、pass_k=10、corpus 声明、seed_hash）、`corpus.jsonl`（5,183 行）、`cases.jsonl`（300 行，`category=retrieval`、`judge_enabled=false`、`checks=[]`、`relevant_doc_ids`/`relevant_doc_scores` 来自 qrels、`expected_answer=""`）、`qrels.tsv`、`LICENSE-NOTICE.md`。
- 数据集同步：`EvalService.sync_datasets()` 扫描 `eval_datasets/` 写入评测库：
  - `rag.agent_eval_datasets`：id=3，slug=`beir-scifact`，schema_version=2.0，task=`retrieval`，status=capability；
  - `rag.agent_eval_corpus`：`dataset_id=3` 共 **5,183 行**（`doc_id`/`title`/`content`/`meta`）；
  - `rag.agent_eval_cases`：`dataset_id=3` 共 **300 行**（含 `relevant_doc_ids` 等）；
  - 注意：这一步**只把文本语料和题目写入评测 PostgreSQL**，没有写 Milvus，也没有生成/保存任何向量。

### 3.2 与生产知识库入库的区别

生产知识库由 `modules/knowledge/ingestion.py` 处理：

- 文本条目 `ingest_item` 或文档 `ingest_document`：文档从对象存储读取 → `parse_to_text` 解析 → `split_text` 切片 → `_write_source` 分批调用 `LlmClient.embed` → **逐片写 PG `knowledge_chunks`（生成 chunk 行和 UUID vector_id） + 批量 upsert Milvus `knowledge_base_chunks`（带 `owner_user_id`、`kb_id`、`chunk_id`、`chunk_index` 字段）** → 状态置 ready。
- 评测导入不经过 COS 上传/解析/权限/知识库生命周期，不做 Milvus 双写；`agent_eval_corpus` 只是评测专用语料表。

## 4. 创建 Run 与任务调度（真实执行）

1. 管理端/内部 API 创建运行：`POST /api/admin/agent-evals/runs`（biz 代理到 agent-server 内部端点），请求体为 `{"datasetId":3,"targetType":"sandbox","trials":1}`。
2. `EvalService.create_run()`（`modules/evals/service.py`）：
   - 先 `sync_datasets()` 同步目录；
   - 校验 `task=retrieval` 必须有 `corpus_hash`；`target_type=sandbox` 时不接受 targetAgentId，目标名固定为「内置基准沙盒」；
   - 同一数据集/目标存在 queued/running 任务时报冲突；
   - 计算 `effective_top_k = max(rag_top_k=6, k_values 最大值=10) = 10`；
   - 写 `rag.agent_eval_runs`：id=14，status=`queued`，config 记录 `task=retrieval`、`topK=10`、`trials=1`、`concurrency=3`、`retrieval.kValues=[1,3,5,10]`、`passK=10`、`datasetSeedHash`；
   - 发送 Pulsar 任务 `RunJob(run_id="agent-eval-14", user_id=0, kind=agent_eval)`。
3. `rag-worker` 消费任务（`worker.py` → `modules/agents/processor.py`）：
   - `_spawn_eval` 把 `agent_eval` 作为后台 task 执行，不阻塞群消息消费；
   - `_run_eval_job` 先清空 `billing_subject` / `billing_local_user_id`（评测调用不占用户额度），调用 `build_judge_llm` 构造裁判客户端（Run #14 配置了 qwen-plus 但 retrieval 过程不调用它），构造 `AgentEvalRunner` 并 `runner.run(14)`；
   - worker 重启会把遗留 queued/running 评测标记 failed。
4. `AgentEvalRunner.run()`（`modules/evals/runner.py`）：
   - `claim_run(14)` 将 queued 原子改为 running（幂等闸）；
   - 读取 dataset、cases（300 条）、fixture；得到 `k_values=[1,3,5,10]`、`pass_k=10`；
   - 调 `_prepare_target` 准备检索目标（见下）；
   - 按 `case × trial` 生成 300 个任务，用 `eval_case_concurrency=3` 信号量限并发。

## 5. 检索评测执行全流程

### 5.1 准备检索目标与构建索引

`_prepare_target(run, dataset, cases)`：

1. `fixture.corpus_hash` 为真 → 调 `EvalRepository.list_corpus(3)` 从评测 PostgreSQL 读取 **5,183 篇** corpus 文档，构造 `corpus_lookup`。
2. `target_type=sandbox`，`task=retrieval` → `ks=[1,3,5,10]`，`retrieve_k = max(settings.rag_top_k=6, *ks) = 10`。
3. 创建 `SandboxRetriever(llm, settings, fixture, corpus)`；`llm` 是共享核心上下文里的 `LlmClient`（embed 端点指向 DashScope，模型 `text-embedding-v4`）。
4. `await sandbox.build_index()`（`modules/evals/sandbox.py`）：
   - 构造 `SplitOptions(chunk_size=800, chunk_overlap=100)`（与生产默认一致）；
   - 遍历 5,183 篇文档：跳过空 id/content；对每篇 `content` 调生产 `split_text`，生成 `(doc_id, context_id="{doc_id}#{piece_idx}", title, piece)`；
   - 实际切出 **12,281 chunks**；
   - 注意：**embedding 输入只有 `piece` 正文，`title` 不入向量**（`title` 只是随 chunk 保存并在返回 `RetrievedChunk` 时带出）；
   - 按 **10 条/请求** 分批（共 `ceil(12281/10)=1,229` 个批次请求），用 `asyncio.Semaphore(eval_embed_concurrency=8)` 并发调用 `self._llm.embed(batch)`；
   - `LlmClient.embed` 内部同样按厂商单请求 10 条上限处理；返回 1,024 维向量；
   - 把 `(chunk_id=idx+1, chunk_index=idx, doc_id, context_id, title, content, vector)` 存入 `self._chunks` **进程内存列表**；
   - 返回 chunk 总数；若为 0 且 task=retrieval 则抛错。
5. 返回 `(fixture instructions, _retrieve_sandbox, corpus_lookup)`；`_retrieve_sandbox(question)` 只是 `sandbox.retrieve(question, retrieve_k=10)`。

> 这一步是 Run #14 的主要耗时来源：12,281 chunks 全量 embedding + 300 条 query embedding，总耗时 5 分 39 秒。评测库不保存向量，run 结束内存释放；没有 Milvus 写入，也没有索引文件。

### 5.2 逐题检索与打分（300 题 × 1 trial）

对每个 case 调 `_run_one`（并发 3）：

1. 从 `case_snapshot` 读 `question`、`relevant_doc_ids`（来自 qrels）、`relevant_doc_scores`、`checks=[]`、`judge_enabled=false`、`task=retrieval`；`retrieved_contexts` 为 `None`，所以 `fixed_mode=false`，走真实 `retrieve_fn`。
2. `await retrieve_fn(question)` → `SandboxRetriever.retrieve(question, top_k=10)`：
   - `query.strip()`；空 query / top_k≤0 / 无 chunks 返回空；
   - 调 `await self._llm.embed([question])` 获取 query 的 1,024 维向量（每条 query 实时调用 DashScope，单条请求，不缓存）；
   - 对内存里全部 12,281 个 chunk 逐条计算 `_cosine(query_vec, chunk.vector)`（纯 Python 点积/模长，余弦相似度）；
   - 按分数降序排序；取前 10 条构造 `RetrievedChunk`（`chunk_id`、`chunk_index`、`content`、`score`(保留 4 位)、`source_type="corpus"`、`source_id=0`、`title`、`kb_id=0`、`kb_name="沙盒语料"`、`doc_id`、`context_id`）；
   - **无相似度阈值、无 rerank、无 BM25/混合检索、无 metadata/权限过滤**。
3. contexts 转成 dict（加 `rank`），计算：
   - `retrieval_hit = match_retrieval([], contexts_text)`：SciFact 用例没有 `retrieval_keywords`，返回 `None`（界面关键词命中显示 `—`）；
   - `compute_retrieval_metrics(...)`（`modules/evals/retrieval_metrics.py`）：
     - gold map 由 `relevant_doc_ids` / `relevant_doc_scores` 构造（SciFact qrels score 1.0）；
     - 对返回的 10 个 chunk **按主键（doc_id 优先）去重**，同一文档多个 chunk 只保留首次出现；
     - 别名集合 `doc_id`/`context_id`/`text_hash` 任一命中 gold 即相关；MRR 取第一个相关文档排名倒数；
     - 对 k∈{1,3,5,10}：取去重后前 k 个，`recall=min(1, hits/len(gold))`、`precision=hits/k`（分母固定 k）、`hit=hits>0`、`ndcg=DCG@k/IDCG@k`；
     - 无 `reference_contexts` 时，context_precision/context_recall 用 gold doc 覆盖近似（context_precision=去重相关文档数 / len(contexts=10)；context_recall=去重相关文档数 / len(gold)）。
4. `task == "retrieval"` 分支（`runner.py`）：
   - `passed = bool(retrieval_metrics["hit"]["10"])`（Hit@10）；
   - `score = float(retrieval_metrics["ndcg"]["10"])`（nDCG@10）；
   - 不执行规则 checks（视为通过）、不调用回答模型、不调用裁判；`judge_scores={"enabled": false}`；`answer=""`；`total_tokens=0` / `judge_tokens=0` / `eval_total_tokens=0`；
   - 记录 `retrieval_latency_ms`、`retrieval_metrics`、`retrieval_mode="sandbox"`。
5. `EvalRepository.insert_result` 写逐题结果（含问题、上下文、检索指标等），`increment_progress`。

### 5.3 聚合与落库

- 300 题全部结束后 `aggregate_results`（`modules/evals/checks.py`）：
  - `pass_rate = 251/300 = 0.8367`，`overall_score = mean(nDCG@10) = 0.7137`；
  - `pass_rate_ci95` 用 Wilson 区间，记录 `[0.7906, 0.8742]`；
  - 检索聚合 `retrieval`：`recall {1:0.5883,3:0.7097,5:0.7741,10:0.8216}`、`hit {1:0.62,3:0.73,5:0.79,10:0.8367}`、`precision {1:0.62,3:0.2589,5:0.1733,10:0.0927}`、`ndcg {1:0.62,3:0.6712,5:0.697,10:0.7137}`、`mrr=0.6872`、`count=300`；
  - 延迟：平均 1,591ms / P50 1,573ms / P95 2,383ms；`error_count=0`、`retrieval_error_count=0`、`judge_error_count=0`；
  - metrics 写入 `answer_model=deepseek-chat`、`judge_model=qwen-plus`、`judge_independent=true`、`judge_prompt_hash=15e29e74e65d2137`、`dataset_task=retrieval`、`dataset_seed_hash=b0c84dc33f04c699`、`retrieval_config={top_k:10,pass_k:10,k_values:[1,3,5,10]}`；
  - 更新 run 状态 completed，落库。
- 口径备注：本次 run 存储的 `metrics.retrieval.pass_k` 为 `null`（聚合读取 pass_k 的修复在 Run #14 结束后合入）；但 `config.retrieval.passK=10`、`pass_rate` 明确按 `hit@10` 计算为 83.67%，不影响已算出的 Recall/Hit/nDCG/MRR 数值；新 run 会写入 `retrieval.pass_k=10`。

## 6. 与生产环境的差异及影响

| 环节 | Run #14 沙盒评测实际 | 生产真实 Agent 检索 | 对结果的影响 |
|---|---|---|---|
| 触发与目标 | 管理端/内部 API 创建 `agent_eval` 任务；目标固定 `sandbox`，无 Agent、无真实群聊 | biz 群消息 @ 事件 → `agent_event` → `AgentResponder.handle`；面向真实 Agent/会话 | 只测离线检索指标，不测群聊触发、消息投递、失败降级等生产行为 |
| 身份与权限 | 无 owner/kb 概念；`kb_id=0`，无权限过滤 | `retrieve_for_agent(agent_id, owner_id, query, top_k=6)`：校验 Agent 授权知识库 `agent_knowledge_grants`（同 owner + permission=query），`KnowledgeRetriever.retrieve` 先 `list_owned_kb_ids`，Milvus filter 写死 `owner_user_id == X and kb_id in [...]`，PG 回查再次校验归属 | 测不出跨用户/跨知识库越权、未授权返回空、授权过滤导致的召回下降；不能作为权限安全验收 |
| 知识来源与摄取 | 评测集 canonical `corpus.jsonl` 直接进 `agent_eval_corpus`，无文档上传/解析/状态机/重建索引 | 用户上传文本/文档 → COS 存储 → `parse_to_text` → `split_text` → `LlmClient.embed` → 写 PG `knowledge_chunks` + Milvus upsert（带 owner/kb/chunk 字段）→ 状态 ready | 未覆盖解析质量、文档格式、摄取失败重试、知识库更新/删除后一致性；生产检索能力≠评测检索能力 |
| 向量存储与索引 | 12,281 个向量存于 worker 进程内存 list，每次 run 重新切分/重新 embedding；run 结束释放 | 向量持久化在 Milvus 集合 `knowledge_base_chunks`；查询走 Milvus ANN 搜索 + `metric_type`/索引参数 | 沙盒是精确暴力余弦，和生产 ANN 索引的召回/延迟可能不同；不验证 Milvus 连接/集合/索引/维数配置；重复评测有额外 embedding 成本与漂移风险 |
| 切分与 embedding 输入 | 用生产 `split_text`（800/100），但**只对正文 `piece` 做 embedding，不含 title**；批次 10、并发 8 | 摄取同样用 `split_text` 按文件/条目 content 切分并 embed；批次由 `settings.embed_batch` 控制（LlmClient 内部再按单请求 10 条限制），顺序写入 PG/Milvus | 切片算法一致，但标题信息在沙盒不参与向量匹配；若生产检索依赖标题语义，沙盒分数会低估；并发/批次差异影响耗时而非召回 |
| 检索算法 | `_cosine` 全量暴力排序取 top10；无阈值、无 rerank、无 BM25、无混合 | Milvus 向量检索 + filter；`rag_top_k=6`；可扩展 rerank/阈值；无关键词混合但带 owner/kb filter | 沙盒 top10 是理想精确检索上界参考；生产 top_k=6 + 过滤 + ANN 近似，指标不能直接映射为生产 Recall@6；不代表生产混合/重排未实现时的行为 |
| 检索结果结构 | 返回 `RetrievedChunk`（复用生产数据结构），doc_id=corpus 稳定 ID，context_id=`doc_id#chunk_idx` | 同样返回 `RetrievedChunk`，但 `doc_id`/`context_id` 在真实知识库中为空（仅评测沙盒填充） | 复用结构降低开发差异，但真实知识分片目前没有金标 doc_id，所以 `task=retrieval` 强制只支持 sandbox；真实 Agent 不能直接算 SciFact 指标 |
| 指标口径 | doc-level qrels 对 chunk 级 top10；先按 doc_id 主键去重再算 k 指标；Precision@k 分母 k；Hit@10=pass、nDCG@10=score | 生产无此离线指标；线上看命中/反馈/业务指标，检索过程返回 top_k=6 片段给模型 | 指标是标准检索诊断口径，不是产品成功率；多 chunk 同文档去重会让 top10 实际最多 10 篇文档；与 BEIR 论文 doc-level 检索榜单不可直接横比 |
| 回答/裁判模型 | 不调用 `deepseek-chat` / `qwen-plus`；chat token=0 | 生产把检索分片注入 `build_messages` → `LlmClient.chat` 生成群聊回复 | 只测检索，不测生成、引用、答错拒答；embedding 消耗未计入 token 字段，不等于零成本 |
| 计费/配额 | processor 清空 `billing_subject` / `billing_local_user_id`，不扣用户额度；但实际消耗平台 DashScope embedding 配额/费用 | 生产以 `billing_local_user_id=agent.owner_user_id` 上报 token 用量，受配额约束 | 评测成本无法从 `total_tokens` 看到；大规模重跑 embedding 会消耗平台额度，需要单独成本监控 |
| 安全/注入/多轮 | 无提示注入、无群聊历史、无成员权限；只有检索指标 | `build_messages` 注入生产 `SAFETY_BASELINE`，合并真实群聊消息/成员别名/多轮上下文，限制长度 | 无法验证间接提示注入、群聊多轮、权限隔离等生产风险 |
| 可重复性与观测 | 固定 seed_hash、指标/延迟落库、管理端可看逐题证据；但：数据与向量模型版本、DashScope 网络、重跑重新 embedding；每 run 单独重算 | 生产持续运行，索引常驻；向量模型/切分变更由摄取版本管理 | 沙盒适合做同配置 A/B（embedding/切分/rerank/topK 消融）；跨时间比较需固定 embedding 模型和 seed，注意模型 API 行为漂移 |

## 7. 能说明什么、不能说明什么

**能说明：**

1. 在 SciFact 300 题、5,183 篇文档、800/100 切片、`text-embedding-v4` 1024 维、余弦 top10 下，当前沙盒召回基线：Recall@10 82.16%、Hit@10 83.67%、nDCG@10 71.37%、MRR 68.72%；49/300 题 top10 零命中。
2. 适合做**同口径消融**：换 embedding 模型/维度、改 `chunk_size`/`overlap`、加 rerank、调 topK（需同步改 pass_k/k_values），用同一 300 题和 seed_hash 对比。
3. 可发现当前基线在科学摘要短文本上的召回短板，为“要不要 rerank / 改切片 / 换 embedding”提供依据。

**不能说明：**

1. 不能说明生产 Agent 的 **Milvus 检索准确率、延迟、权限隔离正确性**，因为没走 `KnowledgeRetriever`/Milvus/权限过滤/知识摄取。
2. 不能说明生产 RAG 的**端到端回答质量/引用正确性/拒答能力**，因为没调用回答模型和裁判，也没有回答生成。
3. 不能直接与 BEIR 论文榜单对比：标注是 doc-level、检索在 chunk 级、top10 chunks 按 doc_id 去重、title 不参与向量化、`rag_top_k` 与评测 k 不同。
4. 不能说明中文业务知识库效果：数据是英文科学摘要，不含企业制度、权限、群聊、多轮。
5. `total_tokens=0` 不等于零成本：12,281 chunks + 300 queries 的 embedding 调用真实消耗 DashScope 配额/费用，只是未计入平台 token 统计。

## 8. 如果要做“真实生产链路”的 SciFact 检索评测

要让评测走完整真实代码检索流程，需要补四步：

1. **走生产摄取**：把 SciFact corpus 导入真实知识库（文本条目或文档上传 → `ingestion.py` 切分 → `text-embedding-v4` → PG `knowledge_chunks` + Milvus `knowledge_base_chunks`，带 `owner_user_id`/`kb_id`）。
2. **建立金标映射**：在真实知识分片/文档上保留或映射 SciFact 的 gold doc_id（当前 `RetrievedChunk.doc_id/context_id` 在真实知识库路径为空；没有稳定映射就无法对照 qrels）。
3. **让 evaluator 支持 `target=agent` 的 retrieval 评测**：调用 `KnowledgeRetriever.retrieve` / `retrieve_for_agent`（带 owner/kb 权限），用真实 `rag_top_k`（当前生产 6，与评测 pass_k=10 不一致，需要明确 pass_k 或调 topK）跑 300 题，再复用 `compute_retrieval_metrics` 对照 qrels。
4. **对照报告**：沙盒基线（精确余弦、top10、无过滤）与生产链路（Milvus ANN、top6、权限过滤）分开报告，不要混成一个“系统检索分数”；生产结果应额外检查权限/未授权空结果/摄取失败降级等行为。

## 9. 关键代码与数据位置

| 环节 | 位置 |
|---|---|
| 数据导入 | `src/rag_server/modules/evals/importers.py`（`import_beir`） |
| 评测集文件 | `eval_datasets/beir-scifact/{dataset.yaml,corpus.jsonl,cases.jsonl,qrels.tsv,LICENSE-NOTICE.md}` |
| 评测数据表 | `rag.agent_eval_datasets(id=3)` / `agent_eval_corpus(5183)` / `agent_eval_cases(300)` |
| Run 创建 | `src/rag_server/modules/evals/service.py`（`EvalService.create_run`） |
| 队列/worker | `src/rag_server/worker.py`、`src/rag_server/modules/agents/processor.py`（`_run_eval_job`） |
| Runner | `src/rag_server/modules/evals/runner.py`（`_prepare_target`/`_run_one`/`run`） |
| 沙盒检索 | `src/rag_server/modules/evals/sandbox.py`（`build_index`/`retrieve`） |
| 指标计算 | `src/rag_server/modules/evals/retrieval_metrics.py`（`compute_retrieval_metrics`/`aggregate_retrieval_metrics`） |
| 生产检索对照 | `src/rag_server/modules/knowledge/retriever.py`（`KnowledgeRetriever.retrieve`）、`store.py`（`search_authorized`）、`ingestion.py`（`ingest_item`/`ingest_document`/`_write_source`） |
| 结果证据 | `docs/评测/评测记录/261216/run14-scifact-overview.png`、`run14-scifact-detail.png`、`eval-runs-history.png` |
