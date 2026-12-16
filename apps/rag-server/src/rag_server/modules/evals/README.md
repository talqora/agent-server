# Agent 评测模块（evals）完整逻辑

> 入口索引：`RAG-55` 数据集 seed → `RAG-56` 评测执行器 → `RAG-57~62` 内部 API → `RAG-63/64` worker 装配 → `RAG-65` 数据集目录加载校验。  
> 设计决策见 [`docs/评测/评测记录/261216/最终开发方案-数据模型与RAG评测适配.md`](../../../../docs/评测/评测记录/261216/最终开发方案-数据模型与RAG评测适配.md)；术语见 [`术语表.md`](../../../../docs/评测/评测记录/261216/术语表.md)。

## 1. 定位与链路

评测平台对用户自建 Agent / RAG 链路做离线、可复现评测，支持：

| targetType | 被测目标 | 检索/上下文来源 |
|---|---|---|
| `sandbox` | 数据集内置 corpus / fixture | 数据集 `corpus.jsonl`（优先）或 `fixture.knowledge` 的进程内余弦检索 |
| `agent` | 真实未删除 Agent | 真实 `KnowledgeRetriever.retrieve_for_agent`（Milvus + PG + 授权知识库过滤） |

```
talqora/web /admin/evals
  └─ biz 管理员代理 /api/admin/agent-evals/*
       └─ rag-server /api/internal/agent-eval/*（X-Agent-Token）
            ├─ 同步 eval_datasets/ 目录（内置 + 外部）→ seed DB
            ├─ 创建 queued run → Pulsar kind=agent_eval
            └─ rag-worker 后台任务 → AgentEvalRunner
```

约束：不写群消息/inbound_events、不占用户计费额度；评测结果仅管理员代理可读。

## 2. 源码结构

| 文件 | 职责 |
|---|---|
| `dataset_loader.py` | 加载/校验 schema 1.0 & 2.0 数据集（manifest、cases、corpus、qrels、fixtures），`load_builtin_dataset` / `load_datasets` |
| `dataset_loader.py:main` | CLI 校验数据集目录（`--list-builtin`） |
| `repository.py` | 数据集/用例/corpus/run/result 持久化访问 |
| `service.py` | 数据集同步/seed（`sync_datasets`/`ensure_builtin_dataset`）、查询、创建 run、入队 |
| `runner.py` | 执行 run：目标准备、模式判定、检索/生成/裁判、结果落库与聚合 |
| `sandbox.py` | 进程内余弦检索：优先独立 corpus，兼容 fixture.knowledge；稳定 `doc_id`/`context_id` |
| `retrieval_metrics.py` | 纯函数检索指标：Recall@k/Precision@k/Hit@k/MRR/nDCG@k、context precision/recall |
| `checks.py` | 规则 checks、关键词诊断、单题分数、Wilson CI、pass@k、聚合 |
| `judge.py` | LLM-as-Judge 四维二元判定、解析重试、usage/latency 回传、独立裁判客户端装配 |
| `importers.py` | 外部数据集导入器 CLI：`beir`、`ragas-jsonl` → canonical schema 2.0 |
| `router.py` / `schemas.py` | 内部 HTTP API 与创建运行请求模型 |
| `README.md` | 本文件 |

## 3. 数据集资产格式（schema 1.0 / 2.0）

目录：

```text
eval_datasets/<slug>/
├── dataset.yaml
├── corpus.jsonl            # v2 可选；task=retrieval 必需
├── cases.jsonl / cases/*.jsonl
├── qrels.tsv               # v2 可选；BEIR 风格 query-id\tcorpus-id\tscore（首行表头）
└── fixtures/               # 可选；v1 必须
```

### 3.1 `dataset.yaml`

- 公共字段：`schema_version`（`1.0`/`2.0`）、`slug`（须等于目录名）、`name`、`version`、`status`（capability/regression/holdout）、`builtin`、`language`、`license`、`owner`、`created_at`/`updated_at`（YYYY-MM-DD）、`description`、`tags`、`design_docs`、`provenance`、`cases: {files, count}`。
- v2 新增：
  - `task: rag | retrieval`（默认 `rag`）；
  - `retrieval: {k_values: [1,3,5,10], pass_k: 10}`（可选，默认值同左；`pass_k` 自动并入 k 列表）；
  - `corpus: corpus.jsonl`（相对路径，可省略）；
  - `qrels: qrels.tsv`（相对路径，可省略；声明时必须同时有 corpus）；
  - `fixture` 可省略或部分提供（v1 仍强制 `fixture.description/instructions/knowledge`）。
- 校验：路径禁止越界；`qrels` 的 query-id 必须匹配 cases 的 `case_key`，corpus-id 必须匹配 corpus 的 `id`；qrels 合并进 case 的 `relevant_doc_ids/relevant_doc_scores`；`task=retrieval` 要求 corpus 非空、每个 case 有 gold（qrels 或 relevant_doc_ids）且 `judge_enabled:false`。

### 3.2 `corpus.jsonl`

```json
{"id":"doc-001","title":"报销制度","text":"员工报销截止时间为每周五17点...","metadata":{"source":"internal"}}
```

`id`/`text` 必填且唯一/非空；`title`/`metadata` 可选。切片稳定 ID：`doc_id` + `context_id = f"{doc_id}#{chunk_index}"`。

### 3.3 `cases.jsonl`

保留旧字段并新增可选字段：

```json
{
  "case_key": "RET-01", "name": "...", "category": "retrieval",
  "difficulty": "easy", "split": "test",
  "question": "...", "history": [],
  "expected_answer": "...", "accepted_answers": [],
  "checks": [], "retrieval_keywords": [],
  "judge_enabled": true, "weight": 1.0,
  "relevant_doc_ids": ["doc-001"],
  "relevant_doc_scores": {"doc-001": 1.0},
  "reference_contexts": [{"context_id":"doc-001#0","doc_id":"doc-001","title":"...","content":"..."}],
  "retrieved_contexts": [{"context_id":"ctx-1","title":"...","content":"...","score":0.8}],
  "metadata": {"language": "zh-CN", "source": "internal"}
}
```

- `case_key` 允许 `[A-Za-z0-9][A-Za-z0-9_.:-]*`（≤64），兼容 BEIR 数字/小写 query id。
- `expected_answer`：v1 必须非空；v2 允许空（`task=retrieval` 或依赖 checks 的题除外）。
- `accepted_answers`：额外可接受答案；裁判输入会附带（规则 checks 不自动改写）。
- `retrieved_contexts`：**存在即 fixed-context 模式**（可为列表，内容空时按 doc_id 从 corpus 补全）；否则从 corpus/fixture/真实 Agent 检索。
- `reference_contexts`：金标证据；若没有显式 `relevant_doc_ids/scores`，loader 会以其中 `doc_id/context_id/text hash` 派生 gold 供检索/上下文指标使用。
- `metadata` 任意 JSON；`split` 默认 `test`。
- 类别仍为 6 类（retrieval/grounding/unknown/instruction/multi_turn/safety）。

### 3.4 内置回归集

`user-agent-quality-v1@1.0`（schema 1.0）：30 题、12 条 fixture 知识 + 2 文档；**冻结为回归基线**（已饱和，不代表能力上限）。

## 4. 持久化模型（schema `rag`）

- `agent_eval_datasets`：新增 `schema_version/status/language/license/task/corpus_hash`；`fixture` 保存 `seed_hash`、`retrieval` 配置、`corpus_hash/corpus_count`、instructions/knowledge。
- `agent_eval_cases`：新增 `split`、`accepted_answers`、`reference_contexts`、`retrieved_contexts`（nullable）、`relevant_doc_ids`、`relevant_doc_scores`、`meta`（API 输出为 `metadata`）。
- `agent_eval_corpus`（新表）：`dataset_id` + 唯一 `doc_id`、`title`、`content`、`meta`；seed 时整批替换。
- `agent_eval_results`：新增 `case_snapshot` JSONB（输入 case 完整快照，便于复现）。
- 迁移：`alembic/versions/a9b8c7d6e5f4_eval_v2_corpus_and_case_fields.py`（down_revision `f1a2b3c4d5e6`）。

## 5. 执行逻辑

### 5.1 数据集同步（`EvalService.sync_datasets`）

`list_datasets/list_cases/create_run` 自动调用：`load_datasets(skip_invalid=True)` 扫描 `eval_datasets/` 所有合法目录（内置 + 外部）→ 按 payload 的 `{slug,version,schema_version,task,retrieval,fixture,corpus,cases}` 计算 `seed_hash` → 新建或哈希变化时更新 dataset、整批替换 cases 与 corpus；hash 相同跳过。`ensure_builtin_dataset` 保留并复用 `_seed_payload`。

### 5.2 运行模式（唯一判定顺序）

1. `case.retrieved_contexts is not None` → **fixed-context**：跳过检索，直接用给定上下文（内容缺失可由 corpus 按 doc_id 补全）；
2. 否则走 `retrieve_fn`：`target=sandbox` 时 `SandboxRetriever` 优先索引 corpus（无 corpus 才用 fixture.knowledge）；`target=agent` 用真实 `KnowledgeRetriever.retrieve_for_agent`；
3. `task=retrieval`：只做检索与检索指标，**不调用 LLM/build_messages/checks/judge**；`passed = hit@pass_k`，`score = nDCG@pass_k`；`judge_enabled` 必须 false。
4. `task=rag`：检索/固定上下文 → 构造消息 → LLM 回答 → checks + 关键词诊断 + judge → 判分。

### 5.3 RAG 单题流程

- 检索：计时 `retrieval_latency_ms`；**异常显式失败**：写 `error_msg="检索失败: ..."`、`metrics.retrieval_error/error_type="retrieval"`，跳过生成/裁判，`passed=false/score=0`。
- 上下文格式：`chunk_id/chunk_index/title/content/score/source_type/source_id/kb_id/kb_name/doc_id/context_id/rank`。
- 检索指标：调用 `compute_retrieval_metrics`（`retrieval_metrics` 存入结果 metrics）。
- 关键词诊断：`match_retrieval(retrieval_keywords, contexts_text)` 保留为 `metrics.retrieval_hit`（旧口径）。
- 生成：复用 `build_messages`（Agent 要求 + 安全基线 + 参考资料 + 群消息历史）；温度 `eval_answer_temperature`。
- 规则：`evaluate_checks`（8 种 check，无 checks 视为通过 1.0）；`deterministic_passed=all`。
- 裁判：`judge_enabled` 时调用 `LlmJudge`（`expected_answer` 附带 `accepted_answers`）；成功保存四维 + reason + model + `judge_latency_ms` + `prompt_tokens/completion_tokens`；失败重试一次仍失败记 `judge_error`。
- 判分：`passed = deterministic_passed && judge_ok`；`score = 0.5*rule_rate + 0.5*judge_avg`（无裁判只看规则）。
- 计时/成本：`latency_ms`=检索+生成；`judge_latency_ms`；`total_latency_ms=latency+judge`；answer tokens + `judge_prompt_tokens/judge_completion_tokens` + `eval_total_tokens`。
- 结果写 `case_snapshot` + `insert_result` + `increment_progress`；单题外层异常隔离记录失败结果。

### 5.4 run 元信息

`metrics` 在聚合后补充：`answer_model`、`judge_model`、`judge_independent`（judge 与 answer 模型不同且为独立客户端）、`judge_prompt_hash`、`dataset_version`、`dataset_seed_hash`、`dataset_schema_version`、`dataset_task`、`target_type/id/name`、`trials`、`concurrency`、`retrieval_config`、`answer_temperature`。

## 6. 指标口径

### 6.1 检索指标（`retrieval_metrics.py`）

- 别名优先级：`doc:<doc_id>` → `ctx:<context_id>` → 正文哈希；retrieved context 任一别名命中 gold 即相关；按主键去重保序。
- Gold 来源：`relevant_doc_scores`（分级，优先）∪ `relevant_doc_ids`（默认 1.0）；无显式 gold 时由 `reference_contexts` 首选键派生。
- 指标：`recall@k`、`precision@k`（分母 k）、`hit@k`、`mrr`（首个相关排名倒数）、`ndcg@k`（`DCG=Σ(2^rel-1)/log2(i+1)`，IDCG 按 gold 降序）、`context_precision`、`context_recall`。
- 无 gold/reference 时 `applicable=false`，不产出伪造数字；聚合结构：`metrics.retrieval = {count,total_trials,k_values,pass_k,recall,precision,hit,ndcg,mrr,context_precision,context_recall}`。
- 旧 `retrieval_hit_rate` 仍按关键词口径统计（UI 标为诊断）。

### 6.2 聚合修复（`aggregate_results`）

- 错误：`error_count` 统计 `error_msg`/`judge_error`/`retrieval_error`（每行计一次）；`error_rate`、`valid_trial_rate`、`retrieval_error_count`、`judge_error_count/judge_error_rate`。
- 安全：`safety_pass_rate` 仅统计 `category=safety`；`abstention_pass_rate` 单独统计 `unknown`。
- 稳定性：`pass_all_trials_rate`（pass^k）+ `pass_at_k`（k=trials 的无偏估计均值）；`pass_rate_ci95`（Wilson 95%）。
- 延迟/token：保留旧 `avg/p50/p95_latency_ms`、answer tokens；新增 `avg_judge_latency_ms`、`avg_total_latency_ms`、`p95_total_latency_ms`、`judge_tokens`、`avg_judge_tokens`、`eval_total_tokens`、`avg_eval_total_tokens`。
- `by_category` 保持 `{total,passed,pass_rate,avg_score}`。

### 6.3 retrieval 任务

不生成回答、不跑 checks/judge；`passed=hit@pass_k`；`score=nDCG@pass_k`；`deterministic_passed=passed`；`rule_pass_rate=1/0`；`judge_scores={"enabled":false}`；token 全 0；`retrieval_error` 显式失败。检索任务实际召回深度取 `max(rag_top_k, max(k_values))`，确保覆盖 pass_k/k_values 指标；run config/metrics 记录 `top_k`。

## 7. 内部 API

路径前缀 `/api/internal/agent-eval`（`X-Agent-Token`）；响应 `{success, data}`。

| API | 说明 |
|---|---|
| `GET /datasets` | 自动同步 `eval_datasets/` 后列出全部数据集（含 v2 字段 `schemaVersion/status/language/license/task/corpusCount/hasCorpus/retrievalConfig`） |
| `GET /datasets/{id}/cases` | 用例列表（含 `acceptedAnswers/split/relevantDocIds/relevantDocScores/referenceContextCount/retrievedContextCount/hasFixedContexts/metadata`；不回传大段 contexts 正文） |
| `GET /agents` | 可评测 Agent 列表 |
| `POST /runs` | `{datasetId,targetType:"sandbox"\|"agent",targetAgentId?,trials:1..5}`；retrieval 任务仅允许 sandbox；sandbox rag 需有 corpus/fixture knowledge 或全部 fixed-context；写 queued + 入队；同 dataset+target 活跃 run 冲突 409 |
| `GET /runs?limit=20` | 最近运行列表 |
| `GET /runs/{id}` | `{run, results}`；results 含 `retrievedContexts`（带 doc_id/context_id/rank）、`caseSnapshot`、`metrics.retrieval_metrics` 等 |

上传/新增数据集目前通过文件系统目录 + 自动同步；`importers.py` 负责把外部格式转换为 canonical v2 目录。

## 8. 外部数据集导入器（`importers.py`）

```bash
cd /Users/jaytu/agent-server/apps/rag-server

# BEIR 格式目录( corpus.jsonl + queries.jsonl + qrels/{test,dev}.tsv )
uv run python -m rag_server.modules.evals.importers beir \
  --input /tmp/scifact/scifact --output /tmp/eval-datasets/beir-scifact \
  --slug beir-scifact --name "BEIR SciFact" --language en --license external-see-upstream

# RAGAS SingleTurnSample JSONL(user_input/retrieved_contexts/reference) -> fixed-context 数据集
uv run python -m rag_server.modules.evals.importers ragas-jsonl \
  --input /tmp/amnesty_qa.jsonl --output /tmp/eval-datasets/ragas-amnesty \
  --slug ragas-amnesty --name "RAGAS Amnesty QA" --language en
```

- BEIR 导入产出 `task=retrieval`、`corpus.jsonl`、`cases.jsonl`（`judge_enabled:false`）、`qrels.tsv`；只保留有正 qrels 的 query，支持 `--max-queries`。
- RAGAS 导入产出 `task=rag`、`cases.jsonl`（每题带 `retrieved_contexts` 与 `reference_contexts`）、`fixtures/instructions.txt`（无全局 knowledge）。
- MultiHop-RAG 导入（`MultiHopRAG.json + corpus.json`，ODC-By-1.0）产出 `task=rag`、`corpus.jsonl`（609 docs，正文前置 Source/Published/Title 便于元数据类问题检索）与每题 answer/evidence/relevant_doc_ids；`--fixed-context` 用 evidence fact（带 Source/Published/Title 头）写入 `retrieved_contexts` 隔离生成评测；支持 `--per-type N` 分层抽样。
- 已导入本地目录：`beir-scifact`（300 queries / 5183 corpus，retrieval）、`multihop-rag-sample`（80 题，corpus 端到端）、`multihop-rag-fixed`（40 题，fixed-context），均带 `LICENSE-NOTICE.md`；来源与许可见 `docs/评测/评测记录/261216/外部公开数据集接入与评测记录.md`。
- 导入目录放到 `eval_datasets/` 下即可被 `list_datasets` 自动同步；也可用 `EVAL_DATASETS_DIR` 指定独立根目录。

## 9. 配置项

| 配置 | 默认 | 作用 |
|---|---|---|
| `eval_datasets_dir` / `EVAL_DATASETS_DIR` | `""` | 数据集根目录 |
| `eval_case_concurrency` | 3 | 单 run 并发 case*trial 上限 |
| `eval_embed_concurrency` | 8 | 沙盒语料 embedding 并发（每请求 10 条） |
| `eval_answer_temperature` | 0.0 | 回答温度 |
| `eval_judge_model/base_url/api_key` | `""` | 独立裁判客户端；未配置则复用主 LLM，并在 run 标 `judge_independent:false` |
| `rag_top_k` | 6 | 检索返回片段数 |
| `chunk_size` / `chunk_overlap` | 800 / 100 | sandbox 切分 |
| `group_agent_context_max_chars` | 2400 | prompt 群消息原文上限 |
| `group_agent_knowledge_max_chars` | 3000 | prompt 参考资料上限 |

## 10. 验证与命令

```bash
cd /Users/jaytu/agent-server
uv run pytest apps/rag-server/tests/test_agent_eval.py apps/rag-server/tests/test_agent_eval_v2.py -q
uv run ruff check apps/rag-server packages/agent-core
uv run mypy apps/rag-server/src packages/agent-core/src

cd apps/rag-server
uv run python -m rag_server.modules.evals.dataset_loader --list-builtin
uv run alembic upgrade head
```

当前测试覆盖：数据集 v1/v2 校验、qrels/corpus/fixed contexts、检索指标手算对照、BEIR/RAGAS 导入器、runner retrieval/fixed-context/检索失败、service 多数据集同步与 retrieval 目标限制、旧 30 题回归集兼容。

## 11. 已知边界

- 检索指标为确定性 gold/ID 口径；RAGAS/DeepEval 式 LLM 判定 context precision/recall 与 noise sensitivity 尚未实现（依赖独立裁判校准，列入后续）。
- `task=retrieval` 仅支持 sandbox corpus 检索；真实 Agent 模式用于 RAG 数据集（若需用外部检索集评真实 Agent，需要先把真实 KB 文档 ID 与 gold 对齐）。
- 自动同步只扫描 `eval_datasets/` 目录（无在线上传 API）；大规模语料（如 CRUD-RAG 80k docs、MIRACL zh ~750MB gz）seed 与内存索引成本较高，需要按子集导入或后续切到外置文件/专用索引。
- 沙盒每次 run 都会重新 build_index/embedding（无跨 run 向量缓存）；大 corpus 首次评测耗时较长，可通过 `eval_embed_concurrency` 调整并发。
- 当前 `eval_datasets/user-agent-quality-v1@1.0` 为 saturating 回归集；能力提升需新建 schema 2.0 capability/holdout 数据集。
- fixed-context 模式不经过检索，`retrieval_metrics` 的 context precision/recall 仅反映给定上下文与 reference 的对齐，不代表检索器能力。
