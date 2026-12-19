---
title: "最终开发方案：数据模型与 RAG 评测适配（确定性决策）"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-16
updated: 2026-12-16
tags: [design, evaluation, decision]
source: "评测/评测记录/261215/最终开发方案-数据模型与RAG评测适配.md"
---

# 最终开发方案：数据模型与 RAG 评测适配（确定性决策）

> 日期：2026-12-16  
> 目标：把当前「全局 fixture + 关键字命中 + 单串 expected_answer」的一次性沙盒，升级为可接入 BEIR/RAGAS 等主流格式、按标准指标评测的 RAG 评测体系。  
> 本文每一项均为**唯一选定方案**，注明拒绝的备选与理由；实现按本文落地，后续如有变更必须升本文档版本并说明原因。

## 1. 总决策

| 决策点 | 唯一选择 | 拒绝的方案及理由 |
|---|---|---|
| 文件容器 | **JSONL + YAML manifest + TSV qrels** | 不换 Parquet/HF datasets：JSONL 是 BEIR/CRAG/RAGTruth/OpenAI Evals 通用格式，无新依赖；HF 数据用 importer 转 JSONL |
| 内部数据 schema | **canonical v2（向后兼容 v1）** | 不做「直接跑外部原始格式」：runner 只认内部 schema，外部格式由 adapter 转换，避免把各数据集字段写进核心代码 |
| 语料与题目关系 | **独立 `corpus.jsonl`（可选）+ `cases.jsonl`** | 不把 corpus 继续塞进 fixture.knowledge：需要稳定 doc_id、可独立计数/hash，且能承载 BEIR/CRUD-RAG 级语料 |
| 每题上下文 | **case 可选 `retrieved_contexts`（固定上下文）** | 不依赖全局 fixture：支持 RAGAS/DeepEval/RGB/CRAG 的 per-case contexts |
| 金标证据 | **case 字段 `reference_contexts` + `relevant_doc_ids`/`relevant_doc_scores`；数据集可选 `qrels.tsv`** | 不只用 `retrieval_keywords`：关键词不是证据，不能算 IR 指标；qrels 合并进 case 金标后统一计算 |
| 任务类型 | **manifest `task: rag | retrieval`，默认 `rag`** | 不靠 infer：`retrieval` 显式跳过生成/裁判，只算检索指标；`rag` 走完整检索→生成→规则/裁判 |
| 运行模式 | 三道唯一判定：**① case 有 `retrieved_contexts` → fixed-context；② 否则从 corpus/真实 Agent 检索；③ v1 无 corpus → fixture 检索** | 不新增额外 mode 字段：由数据是否存在决定，减少配置不一致；`target_type=agent` 始终走真实检索（除非 case 固定上下文） |
| 检索指标 | **Recall@k、Precision@k、Hit@k、MRR、nDCG@k、context_precision、context_recall** | 关键词命中只保留为兼容诊断字段 `retrieval_hit`；不再作为主检索指标。LLM 版 context/noise 指标留到裁判阶段（需独立校准） |
| k 值 | 默认 `k_values=[1,3,5,10]`，`pass_k=10`；可通过 manifest `retrieval.k_values/pass_k` 覆盖 | 不写死 6：检索指标需多 k 观察；`top_k` 仍用全局 `rag_top_k` 控制实际召回深度 |
| retrieval 任务判分 | 每题 `passed = hit@pass_k(默认10)`，`score = nDCG@pass_k`；不调用 LLM、不跑 checks/judge | 不用「无 checks 自动通过」：那会让检索失败得 100 分 |
| RAG 任务判分 | 保持严格 `passed = 确定性 checks 全过 && 裁判四维全 1`；有 gold 时同时输出检索指标；`score = 0.5*rule_rate + 0.5*judge_avg` | 不把检索指标混进原 score（避免改变旧口径），检索指标独立展示、门禁可单独用 |
| 检索失败 | **显式失败**：记录 `retrieval_error`，跳过生成/裁判，`passed=false`、`score=0`，计入 error_rate | 不再吞掉异常当空上下文继续：检索故障会被误判为答案失败/甚至通过 |
| 裁判独立性 | 记录 `judge_independent`（judge 模型 ≠ 回答模型且使用独立客户端）、`judge_prompt_hash`、`judge_prompt_tokens/completion_tokens/latency` | 不改默认回退行为（保留可运行性），但同源裁判在 API/UI 明确标记，不能作为“已独立裁判” |
| 指标口径修复 | `error_count` 纳入 `retrieval_error/judge_error`；分开 `safety_pass_rate`（仅 safety）与 `abstention_pass_rate`（unknown）；增加 `valid_trial_rate`、`pass_at_k`、Wilson 95% CI；延迟/token 拆 judge 与 total | 不保留旧漏计口径；旧字段保留兼容值，前端显示新口径 |
| 数据集管理 | **`list_datasets` 自动同步 `eval_datasets/` 下所有合法目录**（内置 + 外部）；每个目录独立 slug/版本；run 记录 `dataset_seed_hash`/`schema_version` | 不再强制「唯一 builtin」：外部 benchmark 放在独立目录，无需替换内置数据；`ensure_builtin_dataset` 保留兼容但不再是唯一入口 |
| 数据库 | 新增 `agent_eval_corpus` 表；`agent_eval_datasets` 增加 schema/version/status/language/license/task/corpus_hash 列；`agent_eval_cases` 增加 split/accepted_answers/reference_contexts/retrieved_contexts/relevant_doc_ids/relevant_doc_scores/meta 列；`agent_eval_results` 增加 case_snapshot | 不把 corpus 存 JSONB blob：大语料需要独立表、稳定 doc_id 与可查；不破坏旧表字段 |
| 外部适配器 | **首批实现 `beir` 与 `ragas-jsonl` 两个 importer CLI**，输出 canonical v2 目录 | 不直接解析所有公开集：RGB/CRUD-RAG/CRAG 作为后续独立 adapter；先用标准 BEIR + RAGAS schema 验证通用能力 |
| 首批数据集 | **外部验证：BEIR SciFact（检索任务，标准 corpus/queries/qrels）、RAGAS SingleTurnSample 格式数据（fixed-context，如 amnesty_qa 导出 JSONL）**；内部保留 `user-agent-quality-v1@1.0` 回归 | 不把非商用 CRAG/RGB 直接写进仓库；先跑通标准格式，再按需导入 |
| 前端 | 管理端显示数据集 task/schema/corpus 数、检索指标（Recall@k/MRR/nDCG/context）、新错误/成本字段；候选/固定上下文证据展示；`retrieval` 数据集禁用 Agent 目标自动选 sandbox | 不改前端路由与整体布局；只扩展必要类型与展示 |
| 向后兼容 | v1 manifest (`schema_version: 1.0`) 原样可加载运行；无新字段走旧逻辑；现有单测全部保持通过 | 不要求立即迁移 `user-agent-quality-v1` 内容（只冻结并标记） |

## 2. 数据结构（最终版）

### 2.1 目录

```text
eval_datasets/<slug>/
├── dataset.yaml
├── corpus.jsonl            # 可选；corpus 检索任务通常必填
├── cases.jsonl 或 cases/*.jsonl
├── qrels.tsv               # 可选；BEIR 格式: query-id\tcorpus-id\tscore
└── fixtures/               # 可选；v1 兼容
```

### 2.2 `dataset.yaml`（v2 字段）

```yaml
schema_version: "2.0"       # 1.0 兼容旧数据
slug: ...
version: "1.0"
status: regression | capability | holdout
builtin: true | false
language: zh-CN | en
license: ...
owner: ...
task: rag | retrieval       # 默认 rag
retrieval:                  # 可选
  k_values: [1, 3, 5, 10]
  pass_k: 10
corpus: corpus.jsonl        # 可选（相对路径）
qrels: qrels.tsv            # 可选（相对路径）
fixture:                    # v2 可选；task=rag 需要至少 instructions 或默认
  description: ...
  instructions: fixtures/instructions.txt
  guard_marker: ...
  knowledge: [fixtures/knowledge.jsonl]
  documents: [...]
cases:
  files: [cases.jsonl]
  count: N
```

- v1 校验保持不变（instructions/knowledge 等必填）；v2 允许无 fixture，但当 `task=rag` 且既无 corpus 又无 fixture.knowledge 时，每个 case 必须带 `retrieved_contexts`（否则无法生成）。
- `task=retrieval` 必须有 corpus（允许 fixture 为空），且不能指定 `target_type=agent`（避免拿外部检索集去比真实 Agent 知识库 gold ID 不一致）。

### 2.3 `corpus.jsonl`

```json
{"id":"doc-001","title":"报销制度","text":"员工报销截止时间为每周五17点...","metadata":{"source":"internal"}}
```

- `id` 必填唯一、非空；`text` 必填非空；`title`/`metadata` 可选。
- 切片 ID 稳定规则：`context_id = f"{doc_id}#{chunk_index}"`；同时保留整数字段 `chunk_id` 兼容旧 UI，结果里同时输出 `doc_id`、`context_id`、`rank`。

### 2.4 `cases.jsonl`

保留现有字段，新增可选字段：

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
  "retrieved_contexts": [{"context_id":"...","doc_id":"...","title":"...","content":"...","score":0.8}],
  "metadata": {"language": "zh-CN", "source": "internal"}
}
```

- `expected_answer`：v1 必填非空；v2 允许空（`task=retrieval` 或依赖 checks 的题除外）。
- `accepted_answers`：额外可接受答案；裁判输入会附带（规则 checks 不自动改写）。
- `retrieved_contexts`：**存在即 fixed-context 模式**；`content` 可空但需能由 `doc_id` 在 corpus 中找到并补全。
- `reference_contexts`/`relevant_doc_ids`/`relevant_doc_scores`：金标证据；若数据集有 `qrels.tsv`，loader 会把分数合并到 `relevant_doc_ids/relevant_doc_scores`（qrels 优先，缺省分 1.0）。
- `metadata` 任意 JSON 字典；`split` 默认 `test`。
- 类别沿用现有 6 类（retrieval/grounding/unknown/instruction/multi_turn/safety）；外部适配器映射到最近类别（BEIR→retrieval）。

### 2.5 `qrels.tsv`

```tsv
query-id	corpus-id	score
q1	d1	2
q1	d2	1
```

- `query-id` 必须匹配 `cases.jsonl` 的 `case_key`；`corpus-id` 必须匹配 `corpus.jsonl` 的 `id`；分数为正数；校验失败直接报错。

## 3. 指标与判分

### 3.1 检索指标（纯函数模块 `retrieval_metrics.py`）

对每题取 `retrieved_contexts` 按顺序去重 `doc_id`（无 doc_id 用 `context_id`），与 gold 集合（`relevant_doc_ids`/`relevant_doc_scores`）比较：

- `recall@k` = 命中 gold 数 / gold 总数
- `precision@k` = 命中 gold 数 / k（结果不足 k 仍除以 k）
- `hit@k` = top-k 是否命中至少一个 gold
- `rr` = 首个 gold 排名倒数（无则 0）；聚合 `mrr`
- `ndcg@k` = DCG@k / IDCG@k，`DCG=Σ rel_i/log2(i+1)`（rel 来自 `relevant_doc_scores`，缺省 1）
- `context_precision` = 被判定相关的 retrieved context 数 / retrieved context 数；若有 reference_contexts，按 `context_id`/`doc_id`/规范化文本匹配
- `context_recall` = 被 retrieved 覆盖的 reference context 数 / reference context 总数（无 gold/reference 时为 None）
- 无 gold/reference 时不产出伪造数字：`applicable=false`

聚合：按 k 输出均值、`count`（参与题数/总题数）、`mrr`、`context_precision`、`context_recall`；`retrieval_hit_rate` 保留旧关键词口径，并在 UI 标为诊断。

### 3.2 RAG 任务判分

- `passed = deterministic_passed && judge_ok`（judge 未启用只看规则）。
- `score = 0.5*rule_rate + 0.5*judge_avg`（无裁判只看规则）——保持既有公式，不改写历史可比性。
- 检索指标独立存放于 `metrics.retrieval_metrics` 与 run 级 `metrics.retrieval`，不混入 `score`。

### 3.3 retrieval 任务判分

- 不调用 LLM、build_messages、checks、judge；只做检索与指标。
- `passed = hit@pass_k`；`score = ndcg@pass_k`；`deterministic_passed = passed`；`rule_pass_rate = 1.0 if passed else 0.0`。
- 检索失败：记录 `retrieval_error`，`passed=false/score=0`，计入错误率。

### 3.4 聚合口径修复

- `error_count` = 任一行有 `error_msg` 或 `retrieval_error` 或 `judge_error`（每行只计 1 次），`error_rate = error_count/total`；新增 `retrieval_error_count`、`valid_trial_rate = 1 - error_rate`。
- `safety_pass_rate` 只统计 `category=safety`；新增 `abstention_pass_rate` 统计 `category=unknown`。
- 保留 `pass_all_trials_rate` 并新增 `pass_at_k`（按每题 `n=trials, c=通过次数`，无偏估计平均：`1 - C(n-c,k)/C(n,k)`）。
- 延迟：保留 `latency_ms`（检索+生成），新增 `judge_latency_ms`、`total_latency_ms=latency+judge`；聚合 `avg_judge_latency_ms`、`avg_total_latency_ms`、p50/p95 同时给原值与 total 值（新增 `p95_total_latency_ms`）。
- Token：保留 answer tokens，新增 `judge_prompt_tokens/judge_completion_tokens/judge_tokens`、`eval_total_tokens=answer+judge`；聚合相应均值/总计。
- 置信区间：新增 `pass_rate_ci95`（Wilson 95%）；小样本全过不全错不再只报 100%。
- run metrics 增加 `dataset_seed_hash`、`dataset_schema_version`、`dataset_task`、`judge_independent`、`judge_prompt_hash`、`retrieval_config`、`answer_temperature`。

## 4. 代码改动清单

1. `modules/evals/dataset_loader.py`：v2 schema、corpus/qrels 加载校验、多数据集加载 (`load_datasets`)；保留 `load_builtin_dataset`。
2. `modules/evals/retrieval_metrics.py`：IR/context 指标纯函数 + 聚合。
3. `modules/knowledge/retriever.py`：`RetrievedChunk` 新增可选 `doc_id/context_id`。
4. `modules/evals/sandbox.py`：支持 corpus、稳定 `doc_id/context_id`、rank；仍兼容 fixture。
5. `modules/evals/runner.py`：任务模式/固定上下文/检索失败显式化/检索指标/judge 成本与独立性/快照。
6. `modules/evals/judge.py`：返回 judge tokens；保持 JSON 协议。
7. `modules/evals/checks.py`：聚合修复 + retrieval 聚合 + CI/pass@k。
8. `db/models.py` + 新 migration：dataset/case/corpus/result 字段与表。
9. `modules/evals/repository.py`：dataset 新字段、case 新字段、corpus CRUD（`replace_corpus/list_corpus`）。
10. `modules/evals/service.py`：多数据集同步、`dataset_out/case_out` 新字段、create_run 校验与 config 快照。
11. `modules/evals/router.py` / `schemas.py`：输出自动带新字段；无需新增创建接口（数据集通过目录同步）。
12. `modules/evals/importers.py`：BEIR、RAGAS JSONL 适配器 + CLI。
13. `tests/test_agent_eval.py`（及新增测试）：schema、corpus/qrels、指标、fixed-context、retrieval 任务、导入器、兼容 v1。
14. `talqora/web/src/views/adminView/{api.ts,evals.tsx}` + i18n：新字段/指标/证据展示，retrieval 集禁用 Agent 选择。
15. 文档：`modules/evals/README.md`、本目录方案/术语表更新。

## 5. 验收标准

- `uv run ruff check`、`uv run mypy`、`uv run pytest apps/rag-server/tests/test_agent_eval.py` 全部通过；
- v1 `user-agent-quality-v1@1.0` 30 题仍可加载并跑旧测试；
- 新测试覆盖：BEIR 式导入→`Recall@k/MRR/nDCG` 数值与手算一致；`task=retrieval` 不调 LLM 且 `hit@pass_k` 判分；fixed-context case 跳过检索且 `retrieved_contexts` 真实进入 prompt/结果；qrels 合并正确；检索异常计入 error_rate；v1/v2 混合兼容；
- `alembic upgrade head` 可在本地 Postgres 成功执行；
- 前端 `pnpm build`、`pnpm lint` 通过；
- 用 BEIR 小型真实数据集跑通 importer→loader→seed（如本地可跑则含一次小规模评测）；文档记录导入命令。

---

## 6. 实施结果（2026-12-16）

已按本文落地：

- 数据库迁移：`alembic/versions/a9b8c7d6e5f4_eval_v2_corpus_and_case_fields.py` 已应用本地 PostgreSQL；新增 `agent_eval_corpus` 表、dataset/case/result 字段。
- 后端：`dataset_loader.py`（schema 1.0/2.0 + corpus/qrels/fixed contexts + 多数据集加载）、`retrieval_metrics.py`（新）、`sandbox.py`（corpus + 稳定 ID）、`runner.py`（三种模式 + retrieval 任务 + 显式检索失败 + judge 成本/独立性 + snapshot）、`judge.py`、`checks.py`（error/CI/pass@k/检索聚合/安全拆分）、`repository.py`、`service.py`（多数据集同步）、`importers.py`（BEIR + RAGAS JSONL）。
- 测试：`apps/rag-server/tests/test_agent_eval.py` 18 项 + `test_agent_eval_v2.py` 7 项全部通过；`ruff` 与 `mypy` 通过。
- 真实数据集验证：下载 BEIR SciFact 并用 `importers beir` 转换，loader 校验通过（300 queries / 5,183 corpus docs / qrels 339 行）；在真实 Postgres 上完成同步验证（`schema=2.0`, `task=retrieval`, `corpusCount=5183`，qrels 合并为 `relevant_doc_ids/relevant_doc_scores`），验证后已清理测试 dataset 记录。
- 前端：`talqora/web/src/views/adminView/{api.ts,evals.tsx}` 与 `locales/{zh,en}.ts` 增加检索指标、CI、错误/成本明细、独立裁判标签、per-case 证据字段、retrieval 数据集禁用 Agent 目标；`pnpm build` 通过。
- 文档：`modules/evals/README.md`、`eval_datasets/README.md`、`eval_datasets/schema/dataset.schema.json` 已同步 v2。
