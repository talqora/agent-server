# 评测平台（v3 目标架构）

> 设计文档：`docs/design/evaluation/检索与召回链路评测架构目标设计.md`
> 本文描述当前代码落地后的模块边界、API、数据契约与运行方式；v2 兼容逻辑（fixed/harness 计检索指标、旧 target_type 语义、旧 run 格式）已删除/替换。

## 1. 模块职责与分层

```
routers (router.py / schemas.py)
   └─ EvalService (service.py)          控制面：数据集同步、eval_spec 快照、创建 run、对比
eval_worker.py (rag-eval-worker 进程)   执行面：独立消费 eval_pulsar_topic，不与 rag-worker 共享队列
   └─ AgentEvalRunner (runner.py)       逐题执行：target adapter → trace/指标/切片/归因 → 可选生成+裁判
        ├─ targets.py                   FixedPrompt / SandboxExact / ProductionKnowledge / ProductionMemory
        ├─ sandbox.py                   dense / bm25 / hybrid(RRF) 参考基线 + 持久化向量缓存
        ├─ retrieval_metrics.py         doc 级 / evidence 级 / context 级指标（applicable 隔离）
        ├─ report.py                    聚合 + 切片 + CI + 归因汇总（无跨任务 overall_score）
        ├─ attribution.py               确定性失败归因（F-RECALL/F-FUSION/F-RERANK/F-GEN/F-JUDGE/F-AUTH…）
        ├─ checks.py / judge.py         规则 checks / LLM 裁判
        ├─ dataset_loader.py            数据集 schema v1/v2/v3 → v3 归一化 + 质量门禁
        ├─ spec.py                      eval_spec 构建与 spec_hash
        ├─ cache.py                     SQLite Embedding 缓存 + CachedEmbeddingClient
        └─ stats.py                     Wilson / Bootstrap CI / 配对检验 / pass@k
```

## 2. 评测目标适配器（Target Adapter）

| adapter | is_production | retrieval_applicable | 用途 | 说明 |
|---|---|---|---|---|
| `fixed_prompt` | false | **false** | prompt/固定上下文/行为夹具 | 有 `case.retrieved_contexts` 用 fixed；缺失或空且带 `metadata.requires/memory_seed` 时用 harness 替身，`context_source=harness`；**永不产出检索指标** |
| `sandbox_baseline` | false | true | 检索算法消融/参考基线 | 进程内精确计算：`mode=dense|bm25|hybrid`（hybrid 为 dense+BM25 RRF）；`include_title` 可做检索文本消融；向量 SQLite 持久化缓存 |
| `production_knowledge` | **true** | true | 真实知识库检索 | 隔离评测租户（自动创建 `__eval_platform__` owner、`__eval__:*` KB、`__eval_agent__:*` Agent+授权）；语料切分后写 PG chunk（带稳定 `doc_id`）+ Milvus `knowledge_base_chunks`；走真实 `KnowledgeRetriever.retrieve_for_agent`（Milvus+PG 回查+授权 filter）。当前仅支持 `dense` 模式 |
| `production_memory` | **true** | true | 真实群记忆 L5 召回 | 需 `options.memory_scope{agent_id,group_id,conversation_id}`（隔离/已播种 scope）；调用真实 `GroupMemoryRetriever`，记录 counts/degraded/deep_search |
| `end_to_end` | 继承内层 | 继承内层 | task=rag 的端到端别名 | `options.retrieval_adapter` 指定内层检索目标（默认 `production_knowledge` 若数据集有 corpus，否则 `sandbox_baseline/fixed_prompt`）；检索指标与生成指标分列 |

> 旧功能删除：不再允许 `task=retrieval` 跑 `target=agent` 的沙盒替代、不再把 fixed/harness 上下文算入检索指标、不再产出跨任务 `overall_score`、不再由 `rag-worker` 后台执行评测。

## 3. 数据集 schema v3 与质量门禁（`dataset_loader.py`）

- 兼容读取现有 `dataset.yaml`（schema 1.0/2.0 归一化为 v3 结构）；推荐新数据使用 `3.0`：
  - manifest：`task: retrieval|rag|prompt_behavior`、`primary_metric`、`retrieval.k_values/retrieval_cutoff`（旧 `pass_k` 仅读取时映射）、`slices`、`quality{min_cases,min_slice_cases}`、`target_kinds`；
  - case：`slices`、`expected_behavior`（`answer|abstain|refuse|unauthorized_empty|insufficient_evidence`）、`auth_scope`、`ground_truth{gold_docs,gold_evidence}`（含 `doc_id/chunk_index/context_id/quote` 等）。
- 质量报告（`quality_report`）随数据集 fixture 落库/暴露：切片覆盖、gold 覆盖率、证据覆盖率、重复题、样本量警告（`min_slice_cases` 默认 20）。
- `BEIR SciFact` 已用 `tools/enrich_beir_v3.py` 升级为 v3（slices：`entity_abbr`/`negation_polarity`/`multi_gold`，并派生 chunk 级 `gold_evidence`；`primary_metric=ndcg@10`）。

## 4. Run / 报告契约（v3）

- `POST /api/internal/agent-eval/runs` 请求：
  ```json
  {
    "datasetId": 3,
    "adapter": "sandbox_baseline",
    "trials": 1,
    "options": {"mode": "hybrid", "include_title": false, "candidate_k": 20, "rrf_k": 60, "top_k": 10}
  }
  ```
  `targetType: "sandbox"|"agent"` 仍作为旧管理页的输入别名映射到 adapter（不保留旧执行语义）。
- `agent_eval_runs.eval_spec`（不可变快照）包含：`dataset`（seed_hash/primary_metric/quality_report）、`target`、`retrieval`（mode/candidate_k/rrf_k/top_k/metric_k/retrieval_cutoff/expand_context）、`index`（embedding_model/dim/chunk_size/overlap/chunker_version/parser_version/include_title/collection）、`generation`、`judge`（model/requested_independent/prompt_hash/rubric_version）、`code`、`runtime`、`options`、`spec_hash`。
- 逐题 `agent_eval_results` 新增/使用：`trace`（分阶段候选/分数/排名/耗时/缓存/降级/归因）、`contexts_by_source`（retrieved/fixed/harness 分桶）、`slices`；`retrieved_contexts` 只保存真实检索 contexts。
- run `metrics`（即 `report`）字段：
  - `task`、`primary_metric`、`primary_metric_value`、`primary_metric_ci95`、`pass_rate`、`pass_rate_ci95`、`pass_all_trials_rate`、`pass_at_k`（trial 稳定性；与检索 cutoff 无关）；
  - `retrieval`（聚合检索指标，含 `retrieval_cutoff`、`count`、doc/evidence/context 各 @k）；`retrieval_applicable_cases`、`fixed_prompt_cases`；
  - `slices`（每切片 n / primary_metric_value / CI / pass_rate / warning）；
  - `attribution`（确定性失败分类计数/阶段/样例 case）；`judge`（四维均值/启用数/错误数）；`rule_check_pass_rate`、`safety_pass_rate`、`abstention_pass_rate`；
  - `latency`（含 retrieval latency P50/P95）、`tokens`（prompt/completion/judge/embedding tokens+calls+cache hits/misses）、`index_build`、`embedding`、`eval_spec`。
- 对比：`GET /api/internal/agent-eval/runs/{run_id}/compare?baseline_id=...`（同 dataset seed_hash + task 才标 comparable；输出配对 bootstrap Δ/CI/p 值）。
- 旧字段 `overall_score` 不再存在；`pass_k` 仅存在于 legacy 数据读取映射，运行时/报告统一 `retrieval_cutoff` / `metric_k`。

## 5. 执行与隔离

- HTTP 进程启动两个 Pulsar producer：`rag-runs`（生产任务）与 `rag-eval-runs`（评测任务，`EVAL_PULSAR_TOPIC`）。
- 独立进程 `rag-eval-worker`（`rag_server.eval_worker:run`）消费 `rag-eval-runs`（`EVAL_PULSAR_SUBSCRIPTION`），与生产群 @ 队列隔离；启动时把遗留 queued/running 评测标 failed。
- Embedding 缓存：`storage/eval_cache/embeddings.sqlite3`（可用 `EVAL_VECTOR_CACHE_DIR` 覆盖）；key = `sha256(embed_model|dim|text)`；沙盒与生产检索目标共用缓存（评测隔离 KB 与查询向量可复用），run metrics 记录 query embedding 与索引构建 token/命中。
- `LlmClient.embed_with_usage()` 提供 embedding 返回与 token 数（`embed()` 保持兼容调用）。

## 6. 运行与测试

```bash
cd apps/rag-server
uv run pytest tests/test_eval_platform_v3.py -q
uv run alembic -c alembic.ini upgrade head
# 进程：uv run rag-http / uv run rag-worker / uv run rag-eval-worker
```

- 评测任务与接口均走 `X-Agent-Token`；管理端通过 biz 代理转发。
- `ProductionKnowledgeTarget` 当前 `mode=dense`；hybrid/rerank/后处理等生产检索优化落地后只需在 targets.py 替换内部调用，评测契约（trace/metrics/切片/归因）不变。
