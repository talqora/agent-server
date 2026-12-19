---
title: "05 · 混合检索 BM25 与 RRF 融合优化"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261216/优化方向/05-混合检索BM25与RRF融合优化.md"
---

# 05 · 混合检索 BM25 与 RRF 融合优化

> 所属总览：[00 检索召回能力审查总览](00-检索召回能力审查总览与优化路线图.md) ｜ 数据诊断：[01 Run #14 深度诊断](01-Run14与Run13检索评测深度诊断.md)
> 关联源码：`apps/rag-server/src/rag_server/modules/knowledge/store.py`、`retriever.py`、`ingestion.py`、`modules/evals/sandbox.py`
> 关联既有设计：[存储与检索 08 · 混合检索优化方案（dense + BM25 稀疏）](../08-混合检索优化方案-dense向量与BM25稀疏召回.md)（schema/迁移细节可参考该文；本文补充 261216 数据依据与优先级）

## 0. TL;DR

- **现状**：生产知识检索只有一路 dense——`embed(query)` → Milvus `search_authorized`（`AUTOINDEX + COSINE`，`filter=owner_user_id+kb_id`）→ 按 score 降序 top_k=6（`retriever.py:82-187`、`store.py:172-215`）；集合 schema 没有 `text`/`sparse` 字段（`store.py:79-86`）。评测沙盒更是纯余弦。**没有 BM25/稀疏/混合检索**。
- **本次数据证据（Run #14 复算，简化 BM25）**：
  - dense 命中 251/300；BM25（chunk 级、标题+正文）命中 **239/300**（仅正文 234/300，标题 +5）；
  - 两者交集 224；**BM25 独有命中 15 题**（全是 dense 零命中题，占 49 的 30.6%）；dense 独有 27 题；两者都不中 34 题；
  - 简单并集上限 **266/300（88.7%）**；被救回的 15 题多为实体/缩写/极性密集（`TCR/CD3`、`MDA5`、`APOE4`、`Tirasemtiv`、`Arterioles/Venules`、`CABG` 等）。
  - 注：BM25 为简化离线实现（无 Milvus 中文分析器/无停用词/无词干），并集为乐观上限；正式验收以真实混合检索 run 为准。
- **推荐方案（P1）**：沿用 Milvus v2.5.4 单引擎内置混合检索（`BM25 Function + SPARSE_FLOAT_VECTOR + hybrid_search(RRFRanker)`），新集合 + 同一 `owner_user_id + kb_id` filter 同时约束两路，dense 异常时降级 dense-only 并记录指标；`candidate_k=20`，融合后交后处理（[08](08-召回后处理与上下文预算优化.md)）/rerank（[06](06-Rerank精排与相似度阈值优化.md)）。
- **落地顺序**：P0 PoC 验证 Milvus 2.5.4 API + 前置条件（`search_text` 标题/章节富化，见 [03](03-标题路径与向量化输入增强.md)）→ 新集合/回填/双写窗口 → 沙盒近似对比 + 真实 Agent 路径评测 → 切流 + 观察回滚。

---

## 1. 现状与差距

| 维度 | 现状（源码/配置） | 影响 |
|---|---|---|
| 检索通道 | `KnowledgeRetriever.retrieve`：`list_owned_kb_ids` → `embed([query])` → `store.search_authorized(..., top_k)` → PG 回查 → score 降序（`retriever.py:99-144`） | 纯 dense；对精确词/编号/缩写/否定极性弱 |
| Milvus 集合 schema | `id/vector/owner_user_id/kb_id/chunk_id/chunk_index`（`store.py:79-86`） | 无全文列/稀疏列；无法做 BM25 |
| 索引 | `AUTOINDEX` + `COSINE`（`store.py:88-91`） | 仅 dense ANN |
| 过滤/授权 | `filter = owner_user_id == X and kb_id in [...]`（`store.py:188`）；PG 回查二次校验（`retriever.py:136-144`） | 混合检索两路必须复用同一 filter，安全边界不能放宽 |
| 评测沙盒 | `SandboxRetriever` 纯精确余弦 top_k（`sandbox.py:134-158`） | 无法直接验证 BM25；需要沙盒代理 + 真实路径两条腿 |
| 群记忆 L5 | 有 `pipeline.lexical_score` 词面打分（`pipeline.py:59-79`），但无 BM25/idf，与知识库检索完全两套 | 不能替代知识库混合检索；L5 自身另见 [10](10-群聊记忆L5多路召回优化.md) |
| Milvus 版本 | `milvusdb/milvus:v2.5.4`（dev/prod compose）、`pymilvus 3.0.1` | 具备 BM25 Function/sparse/hybrid_search 基础，但需 PoC 验证小版本 API |

---

## 2. 数据依据：为什么值得做混合检索

### 2.1 交叉表（Run #14 300 题）

| | BM25 命中 | BM25 未命中 | 合计 |
|---|---:|---:|---:|
| dense 命中 | 224 | 27 | 251 |
| dense 未命中 | **15** | 34 | 49 |
| 合计 | 239 | 61 | 300 |

- 互补明显：dense 擅语义改写（27 题 BM25 top10 未命中），BM25 擅实体/缩写/精确短语（15 题 dense 未命中）。
- 被 BM25 救回的 15 题：`1100`、`1132`、`1180`、`128`、`1303`、`1362`、`1363`、`213`、`294`、`303`、`388`、`415`、`551`、`660`、`956`。
- 两者都不中的 34 题是下一步 rerank/查询改写/领域模型要攻克的（见 [06](06-Rerank精排与相似度阈值优化.md)、[07](07-查询理解与多轮改写优化.md)）。

### 2.2 标题对 BM25 的贡献

同一简化 BM25 在 chunk 文本前拼接 title 后 hit@10 从 234 → 239（+5）；与 [03](03-标题路径与向量化输入增强.md) 中“query-gold 标题重叠 0.256 vs 0.122”的观察一致。**建议混合检索新集合的 `text` 字段直接存 `search_text = 标题 + 章节路径 + 正文`**（不返回给调用方；正文仍回 PG）。

### 2.3 为什么不是“再买一个全文引擎”

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| **Milvus 内置 BM25 + sparse + hybrid_search** | 单引擎、一次调用完成过滤+双路+融合；两路共用同一 filter；已有 v2.5.4 | 需 PoC 验证 API/中文分析器；集合 schema 不可原地改（需新集合） | **首选** |
| 双引擎（Milvus + ES/OpenSearch） | ES 全文生态成熟 | 双写/双删/双权限过滤/两套故障面；运维重 | 不选 |
| 应用层稀疏（BGE-M3/SPLADE） | 语义稀疏可跨语言 | 依赖自部署 sparse 模型，当前 DashScope 端点不直接支持 | 未来模型升级时评估 |
| PG `tsvector/pg_trgm` | 零新组件 | 中文分词/BM25 排序弱，与向量融合需应用层做，性能受限 | 仅作轻量兜底/离线代理参考 |

---

## 3. 目标设计与改造点

### 3.1 架构与分支

```mermaid
flowchart TD
    Q["query 文本（规范化后；可带改写，见 07）"] --> AUTH["授权：list_owned_kb_ids(owner, kb_ids) / agent grants"]
    AUTH -->|"无授权"| EMPTY["返回空（不访问 LLM/Milvus）"]
    AUTH --> EMB["LlmClient.embed(query)（带缓存）"]
    AUTH --> TXT["query_text（原/改写，保留实体/数字/否定）"]
    EMB --> D["Milvus AnnSearchRequest: dense COSINE, limit=candidate_k=20"]
    TXT --> S["Milvus AnnSearchRequest: BM25 on sparse, limit=candidate_k=20"]
    D --> F["hybrid_search: 同一 filter owner+kb, RRFRanker(k=60)"]
    S --> F
    F --> FUSED["融合候选（fused score）→ 上限 candidate_k"]
    FUSED --> POST["后处理：去重/文档聚合/合并/rerank（06/08）→ top_k=6"]
    POST --> PGR["PG 回查正文/标题 + owner/kb 二次校验（不变）"]
    PGR --> OUT["RetrievedChunk 列表 → prompt/引用"]
    D -.->|"hybrid 抛异常/字段缺失"| FB["降级 dense search_authorized + 告警/指标"]
    S -.->|"BM25 异常"| FB
    FB --> PGR
```

### 3.2 新集合 schema（新建，不改旧集合）

- 集合名带版本：如 `knowledge_base_chunks_hybrid_v1`（或同时带 embedding 版本，如 `..._v4_1024_hybrid_v1`），通过 `MILVUS_COLLECTION` 切换。
- 字段：`id`(PK, chunk.vector_id)、`vector`(`FLOAT_VECTOR(dim)`，AUTOINDEX/COSINE)、`text`(VARCHAR/TEXT，`enable_analyzer=True`，`analyzer_params={"type":"chinese"}`，存 `search_text`)、`sparse`(`SPARSE_FLOAT_VECTOR`，BM25 Function 自动生成)、`owner_user_id`/`kb_id`/`chunk_id`/`chunk_index`（过滤/定位）。
- 索引：`vector` dense 索引 + `sparse` `SPARSE_INVERTED_INDEX`（metric `BM25`，`bm25_k1=1.2,bm25_b=0.75` 起步默认）；`Consistency: Strong` 与现有一致。
- **PoC 必验项（Milvus 2.5.4）**：`analyzer_params={"type":"chinese"}` 可用性；`Function` 定义与 `hybrid_search` 的 `AnnSearchRequest`/`RRFRanker` 参数；符号型编号（`A-100`、`E1024`）在 `cnalphanumonly` 下是否被拆散；若不可用则升级 Milvus 或应用侧生成稀疏兜底（不阻塞先上 dense）。
- 细节（字段类型长度、Function 语法、回填脚本）见既有 [存储与检索 08 §3](../08-混合检索优化方案-dense向量与BM25稀疏召回.md)。

### 3.3 写入链路

1. `KnowledgePoint` 增加 `search_text`（由 `ingestion._write_source` 构造：标题+章节路径+正文，见 [03](03-标题路径与向量化输入增强.md)）；文本长度保护（≤ chunk_size + 标题上限，超长截断/报错带 `kb_id/chunk_index`）。
2. `upsert_chunks` data 增加 `"text": p.search_text`，`sparse` 由 Milvus Function 自动生成，应用不写。
3. **回填策略（蓝绿）**：
   - 若暂时不改 `search_text`（先只加标题/先不加）：旧集合已有 dense 向量，可按主键读旧集合的 `vector`（`output_fields=["vector"]`）直接写新集合，**零重嵌入成本**；
   - 若同时做标题/章节富化（[03](03-标题路径与向量化输入增强.md)）或换 embedding：需按 PG chunk 文本重新 embed；
   - 回填期间双写新旧集合或冻结写入窗口；回填后校验行数/chunk_id/PG 对账/越权查询；再隔离评测→切流；旧集合保留回滚。流程同 [04 §3.2](04-向量模型与Milvus索引配置优化.md)。

### 3.4 检索链路改动

```text
知识库唯一检索出口（保持安全不变量）
KnowledgeChunkStore:
  ensure_collection()                       # 新集合建 text/sparse/Function/索引
  upsert_chunks(points)                     # 带 search_text
  search_authorized(owner, kb_ids, vector, top_k)               # 保留：dense-only 降级/对照
  hybrid_search_authorized(owner, kb_ids, dense_vector, query_text, top_k, *,
                           candidate_k=20, ranker="rrf", rrf_k=60,
                           dense_weight=0.6, sparse_weight=0.4)    # 新增

KnowledgeRetriever.retrieve:
  ...授权过滤...
  if settings.rag_retrieval_mode == "hybrid":
      try:
          hits = store.hybrid_search_authorized(...)
      except Exception:
          logger.warning(...); 记录 degraded 指标
          hits = store.search_authorized(owner, allowed, vector, top_k)   # fail-open dense
  else:
      hits = store.search_authorized(owner, allowed, vector, top_k)
  → 后处理/rerank（06/08）→ PG 回查（不变，含二次归属校验）
```

- **两路同一 filter**：`hybrid_search_authorized` 内封装两路 `AnnSearchRequest`，强制使用同一 `filter_expr`，调用方无法绕过；单测必须覆盖跨 owner/未授权 kb 两路都不命中。
- **分数语义**：hybrid 的 `score` 是 RRF 融合分（非余弦），不能沿用 cosine 阈值；若需阈值，用融合前原始分或 rerank 分（见 [06](06-Rerank精排与相似度阈值优化.md)）。建议内部保留 `dense_score/sparse_score/fused_score` 诊断字段（不进对外契约或仅日志/评测）。
- **BM25 query**：用规范化后的完整 query 文本（保留实体、编号、否定词；不只取关键词）；若开启改写（[07](07-查询理解与多轮改写优化.md)），可同时用原 query 与改写 query 两路 BM25 或取改写后文本（评测决定，控制调用量）。
- **降级与告警**：hybrid 失败记录结构化指标（`degraded_reason="hybrid_fallback"` 等，见 [11](11-评测口径与检索可观测性优化.md)），避免静默长期只走 dense。

### 3.5 配置（默认不改变现网行为）

| 配置（env） | 默认 | 说明 |
|---|---|---|
| `RAG_RETRIEVAL_MODE` | `dense`（评测通过后切 `hybrid`） | `dense` / `hybrid` |
| `MILVUS_COLLECTION` | `knowledge_base_chunks`（切换时新集合名） | HTTP 与 worker 必须同值 |
| `RAG_HYBRID_CANDIDATE_K` | 20 | 每路候选数（≥ `rag_top_k`） |
| `RAG_HYBRID_RANKER` | `rrf` | `rrf` / `weighted` |
| `RAG_HYBRID_RRF_K` | 60 | RRF 平滑常数 |
| `RAG_HYBRID_DENSE_WEIGHT` / `RAG_HYBRID_SPARSE_WEIGHT` | 0.6 / 0.4 | 仅 weighted 生效 |
| `MILVUS_BM25_ANALYZER` | `chinese` | 建集合时固定；改动需新集合 |

---

## 4. 评测与测试

### 4.1 测试清单

| 层级 | 用例 |
|---|---|
| 存储层 | 新集合字段/Function/索引断言；写入 `search_text` 后 BM25 精确词可命中；删除按 id/kb 同时清 dense+sparse+text；维度校验保留 |
| 授权隔离 | `hybrid_search_authorized` 两路同一 filter：跨 owner、未授权 kb、混合 kb 集合均不命中；PG 回查二次校验不变 |
| 降级 | mock hybrid 抛异常 → 回退 `search_authorized` 并记录告警/指标；`RAG_RETRIEVAL_MODE=dense` 行为与现网一致 |
| 行为 | 编号/型号/缩写查询在 hybrid 下命中（构造 `XYZ-9821`/`E1024` 夹具）；语义改写 query 仍命中；结果按融合分排序、无重复 chunk_id |
| 沙盒 | `SandboxRetriever` 增加离线 BM25 代理（`rank_bm25`/jieba 或轻量实现），支持 `hybrid` 对照；run config 记录模式/参数 |
| 端到端 | 上传含唯一编号文档 → ready → 知识库对话/群 @ 命中并引用正确；跨用户不可见；回滚开关验证 |

### 4.2 实验与验收

1. **沙盒近似对照**：dense-only vs BM25 proxy vs RRF（候选 20、k=60）；按切片（实体/缩写、否定极性、语义改写、多金标）看 Hit@10/Recall@10/nDCG/MRR；记录延迟。
2. **真实 Agent 路径**：按 [11](11-评测口径与检索可观测性优化.md) 打通真实 Milvus 检索评测，验证生产 ANN/中文分析器/过滤下结果；与沙盒分开报告。
3. **验收建议**：总体 Hit/Recall 不下降；实体/缩写切片明显提升（如 +10pp 以上，按基线调整）；降级率 ≈0；P95 检索延迟增量可接受（BM25 同库通常远小于一次 embedding 网络往返，但需实测）；端到端答案正确率/引用正确性不下降。

---

## 5. 风险与边界

| 风险 | 说明 | 应对 |
|---|---|---|
| Milvus 2.5.4 小版本 API/分析器差异 | 未在本项目实测过 BM25 Function/hybrid_search/chinese analyzer | 先最小 PoC（建临时集合→写→混合搜→删）；失败则升级或应用侧 sparse 兜底 |
| 中文分词/符号编号被拆 | `cnalphanumonly` 可能拆 `A-100` | 评测集加型号/错误码/缩写样本；dense 通道兜底；必要时自定义分析器或符号保留规则 |
| RRF 分数量纲变化 | 融合分非余弦，不能套 cosine 阈值 | 文档注明 `score` 语义；阈值改在融合前原始分/rerank 分并重标定 |
| 两路过滤不一致引入越权 | 安全边界靠同一 filter | 封装在唯一方法 `hybrid_search_authorized`；代码审查 + 越权单测强制覆盖 |
| 集合切换/回滚遗漏 | HTTP/worker 配置不同步或回填期间漏写 | 双写或冻结窗口 + 校验脚本 + 同步重启；保留旧集合回滚 |
| 混合不能解决噪声/精度 | top_k=6 仍会混入 9 个噪声 chunk | 配合后处理/rerank/阈值（[06](06-Rerank精排与相似度阈值优化.md)、[08](08-召回后处理与上下文预算优化.md)） |
| 沙盒简化 BM25 偏差 | 与 Milvus 分析器/IDF 不同 | 沙盒只做方向筛选，最终以真实路径验收 |

---

## 6. 源码与关联文档

源码（设计落点）：
- `apps/rag-server/src/rag_server/modules/knowledge/store.py`（schema/Function/索引、`upsert_chunks`、`hybrid_search_authorized`、`search_authorized`）
- `apps/rag-server/src/rag_server/modules/knowledge/retriever.py`（`retrieve` 模式分流、dense 降级、PG 回表）
- `apps/rag-server/src/rag_server/modules/knowledge/ingestion.py`（`_write_source` 组装 `search_text`）
- `apps/rag-server/src/rag_server/settings.py`、`context.py`（配置、装配、启动校验）
- `apps/rag-server/src/rag_server/modules/evals/sandbox.py`、`runner.py`、`retrieval_metrics.py`（离线 BM25 代理、run config、切片）
- 建议新增：`modules/knowledge/reindex_hybrid.py` 或 `tools/` 回填校验脚本

关联文档：
- [01 Run #14 与 Run #13 检索评测深度诊断](01-Run14与Run13检索评测深度诊断.md)
- [03 标题路径与向量化输入增强](03-标题路径与向量化输入增强.md)
- [04 向量模型与 Milvus 索引配置优化](04-向量模型与Milvus索引配置优化.md)
- [06 Rerank 精排与相似度阈值优化](06-Rerank精排与相似度阈值优化.md)
- [08 召回后处理与上下文预算优化](08-召回后处理与上下文预算优化.md)
- [存储与检索 08 · 混合检索优化方案](../08-混合检索优化方案-dense向量与BM25稀疏召回.md)
