---
title: "02 · Rerank 精排与候选池优化"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261219BEIR检索与召回测试基准/优化方向/02-Rerank精排与候选池优化.md"
---
# 02 · Rerank 精排与候选池优化

> 所属评测：[README](../../../评测/评测记录/261219BEIR检索与召回测试基准/README.md) ｜ 总览：[00-总体差距诊断与优化路线图](./00-总体差距诊断与优化路线图.md) ｜ 差距：[01](./01-与业界生产级目标差距诊断.md) ｜ 关联：[11-端到端流程](./11-检索召回端到端流程与工程落点改造.md) ｜ [10-Chunk 切分](./10-chunk切分与文档解析结构改造.md) ｜ [05-语义改写](./05-查询理解与查询改写-否定极性多跳跨语言.md) ｜ 对照标准：[业界基准数据与生产级目标要求](../../../评测/评测记录/业界基准数据与生产级目标要求.md)
> 证据来源：`../archive/run_29..33_report.json`、`../archive/analysis_summary.json`、`../archive/evidence_chain_audit.json`、`../archive/comparisons.json`。

## 0. 先讲人话

现在不是“找不到正确答案”，而是“找到了但没排到前面/被融合打散”；但注意本项是**下游排序增益**，依赖上游 [10](./10-chunk切分与文档解析结构改造.md) 的 chunk 质量、[05](./05-查询理解与查询改写-否定极性多跳跨语言.md) 的 query 保真和 [11](./11-检索召回端到端流程与工程落点改造.md) 的授权/候选/预算流程先打通，否则 rerank 可能重排到错误/残缺的 chunk。证据：Dense 有 **14 题**（`F-RERANK`）gold 已在候选前 20 里，只是没进 top10；Hybrid 有 **19 题**、Hybrid+Title 有 **13 题**（`F-FUSION`）gold 在候选并集里，但 RRF 融合后掉出 top10。把 Hybrid+Title 的 top10 命中（261）加上这 13 题，候选池理论覆盖 **274/300=91.3%**。目前 Hit@1 只有 62%、MRR 68.98%（目标线 MRR≥0.70、优秀线≥0.73），多金标 nDCG 只有 57.52%。因此**接一个精排（rerank）并扩大候选池（candidate_k 20→50/100）是提升 nDCG/MRR、冲击优秀线 0.75+ 最直接、ROI 最高的一步**。

## 1. 现状与数据依据

### 1.1 候选池已经比 top10 大，但排序没利用好

| Run | Hit@10（PASS） | F-RERANK（candidate20 有 gold 未进 top10） | F-FUSION（hybrid 候选并集有 gold 未进 top10） | F-RECALL（候选也没有） | 候选阶段命中上界（PASS+排序失败） |
|---|---:|---:|---:|---:|---:|
| #29 BM25 | 229 | 13 | 0 | 58 | 242/300 = 80.67% |
| #30 Dense | 251 | 14 | 0 | 35 | 265/300 = 88.33% |
| #31 Hybrid | 256 | 0 | 19 | 25 | 275/300 = 91.67% |
| #33 Hybrid+Title | 261 | 0 | 13 | 26 | **274/300 = 91.33%** |
| #32 Production Dense | 248 | 0* | 0* | 52 | 248/300 = 82.67%（trace 仅 top10 无更宽候选） |

> 上表由 `attribution.counts` 推导：候选阶段上界=PASS+排序/融合失败；是**理论上界**（假设完美 rerank 能从候选中找回全部 gold），不是保证值。排序失败题数约 4–6%，如果能修正其中一半，Hit@10 就能进入优秀线附近；MRR/nDCG 提升更依赖 top1/top3 精排。

### 1.2 业界参照（口径不同，仅方向参考）

- 对照标准 §3：BGE-M3 全库 dense nDCG@10 **0.6413** → 同一候选池 top-50/100 重排后 **0.7545–0.7852**，Recall@5 71.99%→80.28–82.61%；
- Accelate SciFact 复现：Hybrid 0.684 → Hybrid+Rerank 0.691；
- Anthropic Contextual Retrieval：top-20 失败率 Contextual+BM25 2.9% → 加 Rerank **1.9%**（-67% vs baseline）。
- 对照标准 §5.1：rerank 目标 **nDCG +1–3pp、MRR +0.02 以上**；检索 P95 >500ms（不含 LLM）不默认开启；且 rerank 失败/超时必须 fail-open 且可观测。

### 1.3 当前代码没有 rerank，且生产 candidate 只有 top_k

- 生产 `KnowledgeRetriever.retrieve`（`src/rag_server/modules/knowledge/retriever.py`）只做 `embed → store.search_authorized(top_k) → PG 回查 → score 降序`，没有 candidate_k/rerank；`RAG_TOP_K=6`；
- 沙盒 `SandboxRetriever` 有 `candidate_k=20` + dense/BM25/RRF trace，但无 reranker；`ProductionKnowledgeTarget.trace.candidate_doc_ids` 仅有最终 top_k；端到端流程与候选/后处理落点见 [11](./11-检索召回端到端流程与工程落点改造.md)；
- 所以 **F-RERANK / F-FUSION 是平台已经能量化的、尚未利用的排序空间**。

## 2. 目标设计

### 2.1 检索链路（两阶段：召回 candidate_k → 精排 top_n → 输出 top_k）

```mermaid
flowchart LR
    Q["用户问题 query"] --> AUTH["解析授权 owner + kb_ids（必须最先做）"]
    AUTH --> EMB["query embedding（text-embedding-v4，1024d）"]
    EMB --> REC["混合召回候选 candidate_k=50~100<br/>dense + BM25/sparse（同 owner/kb filter）"]
    REC --> DEDUP["去重 / 回查 PG 正文 / 过滤"]
    DEDUP --> RR["Reranker（cross-encoder / rerank API）<br/>对 top N 候选打分，top_n=20~50"]
    RR -->|"正常"| OUT["按 rerank_score 取 final top_k（10 或生产 6）"]
    RR -->|"超时/错误"| FO["fail-open：回退 RRF/向量顺序"]
    OUT --> PACK["上下文预算/引用打包（下游）"]
    FO --> PACK
```

**关键约束**：
1. **权限必须前置**：rerank 只处理通过 `owner_user_id + kb_id in allowed` 过滤并回查校验后的 chunks，不能先跨租户召回再在内存过滤/rerank（防越权、降延迟）。
2. **候选池与精排解耦**：`candidate_k`（召回阶段，50–100）与 `rerank_top_n`（进入精排的截断，20–50）与 `final_top_k`（进入上下文，生产 top_k 6–10）分开配置；沙盒现有 `candidate_k=20` 需可调大。
3. **可复现**：rerank 模型名/版本、端点、`rerank_top_n`、`candidate_k`、prompt/超时、失败回退策略全部写入 `eval_spec.rerank`；rerank 模型与 embedding 模型分列，且**不得改变本批次 embedding 模型**。
4. **rerank 输入用纯正文+标题/章节元信息，不把评测题面/答案泄漏进 prompt**。

### 2.2 Reranker 选型（按优先级/可插拔）

| 方案 | 说明 | 优点 | 风险/成本 | 建议 |
|---|---|---|---|---|
| A. 外部 Rerank API（DashScope `qwen3-rerank`/BGE rerank/Jina/Cohere 等） | 直接 HTTP 传 query+documents，返回 relevance/score | 接入快、质量强、免运维 | 额外网络延迟/费用/限流；数据外发需评估（内部/隔离评测网络） | **PoC 首选**：先在 BEIR 沙盒/离线批测验证收益 |
| B. 本地 cross-encoder（如 bge-reranker-v2-m3、Qwen3-Reranker-0.6B/4B 等） | 本地推理服务，批量打分 | 无外部数据出域、延迟可控（有 GPU/CPU 规格前提） | 需要算力/部署/模型管理；CPU 延迟可达秒级 | 通过 PoC 后作为生产候选 |
| C. LLM listwise rerank（将候选整批给 LLM 输出排序） | 用生成模型对 20–50 条打分/排序 | 可加入复杂指令（否定、时间、多跳） | 成本最高、延迟大、稳定性/可复现差 | 只做难例二次精排（可选 P2） |

建议先在 **BEIR SciFact + 中文 golden set v0** 上比较至少 2 个 rerank 方案，按“质量增益/每百毫秒延迟/成本”决策；生产默认关闭直到通过门禁。

### 2.3 与融合/后处理的顺序

推荐顺序：**混合召回（dense+BM25，候选 50–100，同 filter）→ 去重/PG 回查 → rerank（top_n 20–50）→ 文档聚合/相邻扩展/预算打包 → final top_k**。如果 rerank 直接用于 Hybrid+Title（标题已入检索文本），可以同时修正目前 13 个 F-FUSION 和部分负极性多金标排序；`rerank_score` 与 `rrf_score` 都入库 trace，便于归因和重放。

### 2.4 接口/数据结构草案

- 新增模块 `modules/knowledge/rerank.py`（或非生产评测适配 `modules/evals/rerank.py` 先验证）：
  ```python
  class RerankItem: chunk_id: int; doc_id: str; title: str; content: str; text_for_rerank: str
  class Reranker(Protocol):
      async def rerank(query: str, items: list[RerankItem], top_n: int) -> list[tuple[int, float]]
  ```
- 配置（建议默认不变行为）：
  - `RERANK_ENABLED=false`、`RERANK_PROVIDER=dashscope|local|none`、`RERANK_MODEL=`、`RERANK_BASE_URL=`、`RERANK_TOP_N=50`、`RERANK_TIMEOUT_MS=400`、`RERANK_FAIL_OPEN=true`；
  - 召回：`KNOWLEDGE_CANDIDATE_K=50`（生产目前 top_k=6）；`KNOWLEDGE_FINAL_TOP_K`（可沿用 `RAG_TOP_K=6` 或评估提到 8–10，需预算/延迟验证）；
  - `eval_spec.rerank = {enabled, provider, model, candidate_k, top_n, timeout_ms, fail_open}`。
- trace/manifest：每步记录 `candidate_count/after_filter/rerank_input/rerank_latency_ms/rerank_error/fallback_used/rerank_scores`；评测指标增加 `rerank_used_cases/fallback_cases`、延迟拆分。
- 失败策略：超时/限流/返回格式错误 **fail-open** 回退融合/向量序；鉴权/租户错误直接报错不降级；不得因 rerank 改变 embedding 模型或把未授权内容送进外部 reranker（数据合规评估）。

## 3. 实验与验收

### 3.1 实验矩阵（严格同模型/同 spec，单变量）

| 实验 | baseline | candidate | 指标 | 通过标准 |
|---|---|---|---|---|
| R0 离线 rerank 上界 | #33 Hybrid+Title top10（candidate 20） | 同候选池 top20/50/100 直接 rerank 输出 top10 | nDCG@10、MRR、Hit@10、零命中、切片 | 高于基线；确认候选上界/收益空间 |
| R1 候选池扩展 | candidate_k=20 | candidate_k=50 / 100（无 rerank） | 候选覆盖、Hit@10、延迟 | 候选覆盖提升且召回/检索延迟可控 |
| R2 生产候选+rerank | 生产 dense top10（或 top6） | hybrid_title candidate 50 + rerank top20 → top10 | 生产目标 vs 沙盒差 ≤2pp；nDCG/MRR | nDCG +1–3pp、MRR +0.02；P95≤500ms（不含 LLM） |
| R3 难例二次精排（可选） | R2 | 对多跳/否定/多金标 subset 用 LLM listwise | 切片 nDCG、zero-hit、成本 | 仅当 R2 后仍有明显难例且预算允许 |

### 3.2 目标值

- **SciFact 目标**：nDCG@10 **0.75+（优秀线）**、MRR **≥0.73**、Hit@10 **≥0.88**、零命中 **≤10%**；至少先把 MRR 从 0.6988 提到 ≥0.70（目标线）与零命中 39→≤36（12%）。
- **延迟/成本**：检索阶段 P95（含 embedding + 召回 + rerank，不含 LLM）目标 **≤500ms**（对照标准 §5.1/§5.2）；纯检索/缓存热场景 P95 ≤200ms；若 rerank 使 P95 超 500ms 则默认不开启或只对复杂 query/低置信路由开启。
- **稳定性**：任何 rerank 改动不能造成 Recall@10 下降超过 0.5pp（或统计不显著）；必须记录 rerank 失败率/fail-open 次数；配对 p<0.05 才宣称提升。

### 3.3 必测边界/单测

- rerank 返回数量少于/多于请求、重复 chunk_id、非法分数、超时、HTTP 5xx/429（限流等待重试、欠费停止等按 `prompt.md §3.1.1`）；
- 过滤器顺序：未授权 KB/owner 的 chunk 绝不进入 rerank 请求（外部 API 尤其重要）；
- fail-open 后顺序与无 rerank 基线一致；trace 标记 `fallback_used=true`；
- 空 query/空候选/单候选/超长 chunk 截断上限（如单条 rerank 文本上限 2000 chars）；
- 并发/延迟：并发 5–10 请求时 P95 不超过预算；cherry-pick 候选截断不能吞掉高相关尾部。

## 4. 风险与边界

1. **Rerank 不是万能**：33 道全 run 未命中题中 26 题在 Hybrid+Title 候选 20 外（F-RECALL）；rerank 只能修复候选内的排序，需配合 candidate_k 扩到 50–100、标题/上下文富化、查询改写。
2. **延迟/成本风险**：cross-encoder CPU 可达秒级；外部 API 有网络延迟/限流。必须做延迟预算、超时、fail-open、并发与成本计量；不能默认在所有 query 上开启。
3. **数据外发/合规**：外部 rerank API 会把用户 query+文档 chunk 发到第三方；需按租户/数据分级决定是否允许，或采用本地部署 rerank；评测沙盒与生产隔离。
4. **口径**：候选池上界 91.3% 是基于 chunk 级候选并集的理论值，不等于 doc-level 完美排序后 Hit@10；多金标需要多文档覆盖，单 query 单 answer 的 rerank 模型可能仍偏向重复 chunk，需与文档聚合/MMR 配合。
5. **统计**：300 题单 trial 的 +1pp 在 CI 内；rerank 收益必须同题配对 p<0.05 且重复多 trial/中文业务集确认，不能只报一次结果。
