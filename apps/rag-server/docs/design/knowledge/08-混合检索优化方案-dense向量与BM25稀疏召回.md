---
title: "08 · 混合检索优化方案：dense 向量 + BM25/稀疏召回"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-16
updated: 2026-12-16
tags: [design, knowledge, optimization]
---

# 08 · 混合检索优化方案：dense 向量 + BM25/稀疏召回

> 适用对象：负责知识库检索质量演进的研发与评测人员。
>
> 背景问题：**当前项目只有 Milvus 里的一份 dense 向量检索（纯语义召回，`top_k=6`、无阈值），业界标准是 dense + BM25/稀疏的混合检索吗？这是不是我们的改进方向？**
>
> 简短回答：**是。业界主流是"多路召回 + 融合排序"（dense + 关键词/稀疏），但通常不是"再买一个库"，而是在同一个检索引擎内用多种索引表示 + 融合实现；Milvus 2.5 已原生支持 BM25 全文检索、稀疏向量和混合检索（本项目部署版本即 v2.5.4），这是当前最合适的落地路径。** 本文先拆解业界方案，再给出本项目可直接执行的改造设计、配置、迁移、评测与风险。
>
> 相关文档：[检索 01 · 文档摄取与向量化](01-文档摄取与向量化.md)、[检索 02 · 检索与生成](02-检索与生成.md)、[检索 06 · 向量模型业界主流选择标准与处理流程](../../research/knowledge/06-向量模型业界主流选择标准与处理流程.md)、[检索 07 · 文档摄取业界主流处理流程与标准选择](../../research/knowledge/07-文档摄取业界主流处理流程与标准选择.md)、[检索 09 · 智能文档识别与自适应切分方案](09-智能文档识别与自适应切分方案.md)、[技术选型 03 · 向量库选型](../../adr/0003-向量库选型-为什么是Milvus.md)。

---

## 0. TL;DR

- **需要纠正一个措辞**：业界标准不是"必须多个数据库"，而是**多种召回表示**——dense 语义向量 + lexical（BM25 全文/SPLADE/BGE-M3 sparse 等稀疏向量）+ 融合（RRF/加权）+ 可选 rerank。它们可以放在同一个 Milvus 里，也可以分多个引擎。
- 本项目现状：Milvus v2.5.4、`pymilvus 3.0.1`，集合 `knowledge_base_chunks` 只有 `id/vector/owner_user_id/kb_id/chunk_id/chunk_index`，唯一检索出口 `search_authorized` 是纯 dense `COSINE` top_k，**无关键词/编号精确匹配能力、无 score 阈值、无 rerank**。
- 推荐方案（Phase 1）：**Milvus 单集合新增 BM25 通道**——增加 `text` 全文列（启用中文分析器）+ `sparse` 稀疏向量列（`BM25 Function` 自动生成，应用不手工算稀疏向量）+ 稀疏索引，检索走 `hybrid_search`（默认 RRF，k=60；后续可切 Weighted），候选各取 `candidate_k=20`，融合后仍返回 `top_k=6`，PG 回表逻辑不变。
- 改造面很小：**PG 表无需改动**（正文仍是权威）；主要是 Milvus 新集合（新建，不改旧集合 schema）、`KnowledgePoint` 多传 `search_text`（标题 + 正文，为后续标题路径预留）、`KnowledgeStore` 新增 `hybrid_search_authorized`、`KnowledgeRetriever` 按开关选择 hybrid 并支持降级 dense、评测沙盒补离线 BM25 代理、配置与 reindex 工具；接口契约不变。
- 上线方式：**新建带版本的集合 + 从 PG/旧集合回填（可复用旧 dense 向量，零 embedding 费用）→ 隔离评测对比 → HTTP 与 worker 同步切集合/开关 → 保留旧集合回滚**。
- 注意事项：Milvus 2.5.4 的 BM25 Function/中文分析器（`analyzer_params={"type": "chinese"}`，jieba 分词 + `cnalphanumonly` 过滤）需在 dev 实测确认语法与小版本行为；集合 schema（字段/分析器/函数）创建后不可原地改，换分词/字段必须新建集合；RRF 分数不是余弦相似度，不能把原有 cosine 阈值逻辑直接套上去。
- 优先级：**先修解析与切分（见 [检索 09](09-智能文档识别与自适应切分方案.md)），同步/随后做混合检索**；混合检索对专有名词、编号、型号、英文缩写、业务黑话收益最明显；rerank 与阈值再往后排。

---

## 1. 业界主流混合检索方案分析

### 1.1 为什么是"多路召回"而不是单靠 dense

| 查询类型 | 例子 | dense 语义召回 | BM25/关键词召回 | 结论 |
|---|---|---|---|---|
| 语义改写/口语提问 | "报销最晚什么时候交" → 知识原文"费用单据须于每周五 17:00 前提交" | 强 | 弱（词不重叠） | dense 主导 |
| 专有名词/缩写/黑话 | "SOP-7 里 PR 审批人是谁" | 中/易受同义词干扰 | 强（精确词命中） | BM25 主导 |
| 编号/型号/错误码 | "错误码 E1024 怎么处理"、"合同 HT-2026-018" | 弱（数字在向量里不敏感） | 强 | BM25 主导 |
| 中文分词边界、长尾词 | 产品内部代号"星环" | 中 | 中/强 | 混合互补 |
| 跨段语义关联 | "那个超过 2 万的审批规则" | 强 | 中 | dense 主导 |

业界（Weaviate/Qdrant/Elastic/OpenSearch/Milvus 官方与大量 RAG 实践）的共识：**关键词查询、精确片段、低词汇重叠查询上混合检索优于任一单路**（Milvus 官方博客亦引用微软 Azure AI Search 的对比数据：混合检索在十类查询中整体最优或持平）。同时，混合检索也不是万能——它只解决"召回"，不解决 prompt 预算、噪声、排序精排（需要 rerank）与切分质量问题。

### 1.2 业界四种主流实现形态

| 形态 | 代表方案 | 优点 | 缺点/成本 | 业界使用情况 |
|---|---|---|---|---|
| **A. 单引擎内置混合** | **Milvus 2.5+**：`VARCHAR/TEXT` 全文列 + `BM25 Function` 生成 `SPARSE_FLOAT_VECTOR` + 稀疏倒排索引 + `hybrid_search`（RRF/Weighted）；Weaviate 的 BM25+vector；Qdrant 的 dense+sparse+fusion；Elasticsearch/OpenSearch 的 BM25+kNN+RRF | 一份存储、一次调用完成过滤+双路召回+融合；**ACL/过滤条件同时作用于两路**，不会出现两套系统权限不一致；无需维护跨系统同步 | 受引擎能力与分词器限制（中文分词、自定义词典要评估）；同一引擎承担全文索引资源开销 | 新项目/已在用 Milvus 的团队首选（本项目最契合） |
| **B. 双引擎组合**（向量库 + 独立全文引擎） | Milvus/Qdrant + Elasticsearch/OpenSearch，应用层并发查询后 RRF 融合 | 两套引擎各自生态成熟；全文能力（同义词、拼音、自定义词典、highlight）强 | 两套存储与双写/双删同步、两套权限过滤、故障面翻倍、运维重；一致性与删除补偿复杂 | 已深度使用 ES 的大型企业/日志检索为主 |
| **C. 应用层稀疏向量**（学习型 sparse） | BGE-M3 sparse、SPLADE、Doc2Query 生成稀疏向量写入 Milvus `SPARSE_FLOAT_VECTOR`（非 BM25 Function） | 稀疏向量带语义扩展（同义词/改写也能命中）；可与支持 multi-vector 的模型共用一次推理 | 需要能输出 sparse 的 embedding 模型/自部署服务；Splade 推理成本；与当前 DashScope OpenAI 兼容 embedding 协议不直接兼容 | 自部署 BGE-M3、对中文语义扩展有要求时常见；可与 BM25 叠加 |
| **D. PG 全文（`tsvector`/pg_trgm）** | PostgreSQL 内置全文/模糊匹配 | 零新组件、与业务表同事务 | 中文分词弱（需 zhparser/pg_bigm 扩展）、BM25 排序能力弱、与向量融合需应用层实现、受 PG 性能边界影响 | 轻量 MVP/低频场景，不作为主方案 |

> 结论：本项目已有 Milvus v2.5.4 且部署稳定，**形态 A（Milvus 内置 BM25 Function + 稀疏字段 + hybrid_search）是改造成本最低、边界最清晰的方案**；形态 C 只有在未来切换 BGE-M3 类模型时才顺手启用；形态 B/D 不作为当前路线。

### 1.3 融合策略与标准配置

- **RRF（Reciprocal Rank Fusion）**：`score = Σ 1/(k + rank_i)`（常用 `k=60`）。只看名次不看原始分，天然不怕余弦分与 BM25 分量纲不同，几乎无需调参，是混合检索的**业界默认起手式**。Milvus `hybrid_search` 原生提供 RRF ranker。
- **WeightedRanker（加权融合）**：对两路分数归一化后加权（如 dense 0.6 / sparse 0.4）。对权重敏感，需要按评测集调参；适合明确某一路更重要的场景。
- **候选集扩大再融合**：每路各取 `candidate_k`（常见 20~50，本项目建议起步 20）→ 融合去重 → 最终取 `top_k`（项目 `rag_top_k=6`）。
- **可选第三级 rerank**：对融合后的 top 20~50 用 cross-encoder（BGE-Reranker、Qwen3-Reranker 等）精排到 top 6。业界经验（如 Anthropic Contextual Retrieval 报告：加入 rerank 后检索失败率从 -49% 进一步到 -67%）表明 rerank 收益显著，但它增加延迟/成本/模型依赖，属于本方案之后的独立阶段（Phase 3），不在本次改造范围。
- **查询路由（按查询类型选通道）**：某些系统对明显关键词查询只走 BM25、纯语义只走 dense；实现复杂且容易误判，**本项目先不做查询路由，统一双路融合**，用评测验证是否需要。
- **阈值策略**：dense 的 cosine 阈值与 BM25 的分数不同，融合分（RRF）也没有绝对阈值语义；若未来要加阈值，应加在**融合前各通道的原始分数**上，或加在 rerank 分数上，并在评测集中校准（见 [评测/踩坑/12-阈值拍脑袋](../../评测/踩坑/12-阈值拍脑袋.md)）。

---

## 2. 本项目现状与差距

源码事实（`apps/rag-server`）：

| 维度 | 现状 | 影响 |
|---|---|---|
| Milvus 版本 | `docker-compose.dev.yml` / `prod.yml` 均为 `milvusdb/milvus:v2.5.4`；`pymilvus 3.0.1` | 已具备 BM25 Function / 稀疏向量 / hybrid_search 的基础（需实测确认小版本 API） |
| 集合 schema | `knowledge/store.py:79-86`：`id VARCHAR(64) PK`、`vector FLOAT_VECTOR(dim)`、`owner_user_id/kb_id/chunk_id/chunk_index INT64` | 只有 dense 一路表示，无文本列/稀疏列 |
| 索引与度量 | `AUTOINDEX` + `COSINE`；`Strong` 一致性 | 检索返回后立刻可查 |
| 唯一检索出口 | `KnowledgeChunkStore.search_authorized(owner_user_id, kb_ids, vector, top_k)`，filter 写死 `owner_user_id == X and kb_id in [...]` | 安全隔离集中，便于扩展；**但需要让新增的 BM25 通道复用同一 filter** |
| 检索流程 | `KnowledgeRetriever.retrieve`：`llm.embed([query])` → `search_authorized` → PG 回查 chunk 正文与来源 → 按 score 降序 | 纯 dense；`top_k=6`；无阈值/无混合/无 rerank |
| 调用方 | 知识库对话 `knowledge/chat.py`、群 @ 应答 `agents/responder.py`、评测真实 Agent 路径 `evals/runner.py` 全部经 `KnowledgeRetriever` | 改一处即可覆盖全部生产入口 |
| 评测 | `SandboxRetriever`（进程内暴力 cosine）与真实 Agent 路径；`task=retrieval` 调 `retrieve_k=max(rag_top_k, *k_values)` | 沙盒目前不复现融合逻辑，做混合检索评测需要补离线 BM25 代理 |
| 依赖/配置 | `settings.py`：`rag_top_k=6`；无任何 sparse/BM25 相关字段 | 需新增检索模式与融合参数 |

---

## 3. 具体优化方案（目标设计）

### 3.1 总体架构

```mermaid
flowchart TD
    U["用户问题 / 群 @ 消息"] --> E["LlmClient.embed(query) → dense 向量"]
    U --> H["原始 query 文本（BM25 查询输入）"]
    subgraph MILVUS["Milvus 集合 knowledge_base_chunks_hybrid_v1（同一 filter）"]
        D["dense 检索：vector COSINE，取 candidate_k"]
        S["BM25 检索：text 经中文分析器 → BM25 Function 生成 sparse，取 candidate_k"]
        F["hybrid_search 融合（默认 RRFRanker k=60；可配 WeightedRanker）"]
        D --> F
        S --> F
    end
    E --> D
    H --> S
    F --> R["融合候选（fused score）→ 截取 top_k=6"]
    R --> PGR["PG 回查 chunk 正文 / 标题 / kb_name（授权集合 + owner 二次校验）"]
    PGR --> OUT["RetrievedChunk → prompt 拼装 / 引用返回"]
    E -.->|"hybrid 调用异常：fail-open 降级"| LEGACY["旧 dense search_authorized（告警 + 指标）"]
    LEGACY --> PGR
```

### 3.2 Milvus 集合 Schema 设计（新集合）

> Milvus 集合 schema（尤其字段、函数、分析器）创建后不能原地修改；因此**新建集合**而不是改旧集合。集合名带版本便于蓝绿与回滚。

集合名：`knowledge_base_chunks_hybrid_v1`（可通过配置 `MILVUS_COLLECTION` 覆盖；后续换 embedding 模型时再升版本）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | `VARCHAR(64)` PK | 沿用 chunk 的 `vector_id`（uuid4） |
| `vector` | `FLOAT_VECTOR(dim=MILVUS_VECTOR_SIZE)` | dense 向量，与原集合一致；索引 `AUTOINDEX` + `COSINE` |
| `text` | `VARCHAR(65535)` 或 `TEXT`（启用 `enable_analyzer=True`，`analyzer_params={"type": "chinese"}`） | **仅用于 BM25 检索**，存用于关键词匹配的检索文本（`search_text`，见 §3.3）；**不返回给调用方**，正文权威仍在 PG |
| `sparse` | `SPARSE_FLOAT_VECTOR` | 由 `BM25 Function` 在写入时自动生成（应用不需要生成稀疏向量） |
| `owner_user_id` | `INT64` | 授权过滤字段（与现有一致） |
| `kb_id` | `INT64` | 授权过滤字段（与现有一致） |
| `chunk_id` | `INT64` | 回表 PG 主键 |
| `chunk_index` | `INT64` | 分片序号 |

索引与函数（按官方文档/版本 API 编写，落地前在 dev 验证）：

```text
Function:      BM25(input_field_names=["text"], output_field_names=["sparse"])
Index(vector): field=vector, index_type=AUTOINDEX, metric_type=COSINE
Index(sparse): field=sparse, index_type=SPARSE_INVERTED_INDEX, metric_type=BM25
               params: {"bm25_k1": 1.2, "bm25_b": 0.75}（默认即可，评测后再调）
Consistency:   Strong（与现有一致）
```

**关于分析器（中文分词）**：Milvus 2.5 内置分析器支持 `type: "chinese"`（等价 `jieba` 分词 + `cnalphanumonly` 过滤，可去掉标点等噪声）。需要注意：

- 需在本项目 `v2.5.4` 上实测确认 `{"type": "chinese"}` 可用（不同小版本/`pymilvus` 参数名可能有差异）；不可用则升级 Milvus 版本或在应用侧生成稀疏向量兜底；
- `cnalphanumonly` 会剥离标点，型号类 `A-100` 可能被切成 `A`、`100`；这对多数查询仍可命中，但若业务强依赖符号（SKU 连字符、错误码），需在评测中专门验证，必要时评估自定义分析器或保留 dense 通道兜底；
- 分词器/分析器配置永久绑定集合，调整需新建集合。

**存储代价**：每 chunk 额外存一份检索文本（约 800 字符量级）+ 稀疏索引；相比 dense 向量本体很小，但需在容量规划中计入（见 [检索 04](../../research/knowledge/04-向量模型维度参数与上下文选型分析.md) §3.1 的存储公式）。

### 3.3 写入链路改造

1. **`KnowledgePoint` 增加 `search_text`**（`knowledge/store.py`）：写入 Milvus 时同时带上 `vector`、`text`、`owner_user_id`、`kb_id`、`chunk_id`、`chunk_index`。`sparse` 字段由 Milvus BM25 Function 自动生成，应用不赋值。
2. **`search_text` 的构造（在 `ingestion._write_source` 中）**：
   - 最低要求：`content` 本身（保证与现有行为一致）；
   - 推荐立即做：拼接**来源标题**作为关键词增强（例如 `f"{title}\n{content}"`，标题从 `knowledge_base_items.title` / `knowledge_base_documents.filename` 取；标题较长时截断如 120 字）；
   - 若 [检索 09](09-智能文档识别与自适应切分方案.md) 的章节路径/标题感知切分落地，再升级为 `文档标题 > 章节路径\n正文`（通过 `chunk.section_path` 或切分器输出得到），**embedding 文本与 BM25 文本可共用这层富化**。标题/章节路径仅用于检索匹配，返回给 LLM 的正文仍用 PG 中的 `content`，避免 prompt 里重复噪声。
3. **批内写入顺序与幂等不变**：`_clear_source`（先删旧向量再删旧 PG 分片）→ `_write_source`（PG 拿 `chunk_id` → upsert Milvus 新集合）保持原语义；删除文档/条目/知识库仍按 `vector_id` 或 `kb_id` 删除新集合数据（Milvus 删除对整条记录生效，text/sparse/vector 一起删，无需额外调用）。
4. **文本长度保护**：单 chunk ≤ `CHUNK_SIZE` 字符，加标题后远低于 `VARCHAR(65535)`；若未来 chunk 调大到超限，写入会报错——在写入前做长度截断或校验，错误信息带 `kb_id/chunk_index` 便于定位。
5. **双写/回填**：见 §3.7 迁移方案；`ingestion` 需要知道当前目标集合（仅由 `MILVUS_COLLECTION`/store 实例决定，不新增业务分支）。

### 3.4 检索链路改造

**接口设计（保持"唯一授权检索出口"不变量）**：

```text
KnowledgeChunkStore:
  ensure_collection()                  # 新建集合时创建 text/sparse 字段、BM25 Function、两个索引
  upsert_chunks(points)                # KnowledgePoint 增加 search_text；data 增加 "text"
  search_authorized(owner, kb_ids, vector, top_k)                     # 保留：dense only（降级路径/对照）
  hybrid_search_authorized(owner, kb_ids, dense_vector, query_text, top_k, *,
                           candidate_k=20, ranker="rrf", rrf_k=60,
                           dense_weight=0.6, sparse_weight=0.4)       # 新增
  delete_by_ids / delete_by_kb / ping                                   # 不变
```

`hybrid_search_authorized` 实现要点：

- 校验 `owner_user_id`、`kb_ids`、`top_k`、`candidate_k`（正整数；`candidate_k >= top_k`）；
- 两路 `AnnSearchRequest`：dense 用 `data=[dense_vector]` + `search_params={"metric_type":"COSINE"}`；sparse/BM25 用 `data=[query_text]` + `search_params={"metric_type":"BM25"}`（BM25 检索直接传原始 query 文本，由分析器处理；Milvus 2.5.4 的 hybrid_search 支持全文检索请求，落地前以实际 pymilvus API 验证）；
- **两路请求必须带同一个 `filter` 表达式**：`owner_user_id == {owner} and kb_id in [{kbs}]`，安全边界不能因为新增通道而放宽；
- `limit=candidate_k`（每路），`ranker=RRFRanker(k=rrf_k)` 或 `WeightedRanker(dense_weight, sparse_weight)`，`output_fields=["owner_user_id","kb_id","chunk_id","chunk_index"]`（不返回 `text`/`vector`）；
- 把融合结果转成 `KnowledgeHit` 列表返回；融合分数记为 `score`（仅用于排序，语义为 RRF/融合分，不再是 cosine 分数）。

**`KnowledgeRetriever.retrieve` 改动**：

```text
query.trim() 校验（同现在）
→ list_owned_kb_ids(owner, kb_ids) 授权过滤（同现在）
→ embed(query) 得到 dense 向量（同现在；hybrid 仍需要语义召回这一路）
→ 若 settings.rag_retrieval_mode == "hybrid"：
      try: hits = store.hybrid_search_authorized(owner, allowed, dense_vec, query, top_k, ...)
      except Exception:
          logger.warning(..., exc_info=True)
          记录指标 retrieval_hybrid_fallback_total += 1
          hits = store.search_authorized(owner, allowed, dense_vec, top_k)   # fail-open 降级
   否则：
      hits = store.search_authorized(owner, allowed, dense_vec, top_k)
→ PG 回查正文/标题/kb_name + 二次归属校验 + 按 score 降序（完全复用现有逻辑）
```

- **失败降级策略**：混合通道故障（如 BM25 字段缺失/分析器异常/Milvus 临时错）时降级到 dense，保证群 @ 应答与知识对话可用；但必须**记录告警与指标**，避免静默长期只走 dense 而无人发现（silent failure）。
- **`RetrievedChunk.score` 口径变化**：当前接口/评测仅用于排序与展示，无阈值判断（`retrieval.py` 不做阈值）；文档中需注明 `score` 在 hybrid 模式下是融合分。若未来前端展示相似度或做阈值，应改为返回 `dense_score/sparse_score/fused_score` 分通道字段。
- **不改变** `KnowledgeRetriever.retrieve_for_agent`、`KnowledgeChatService`、`AgentResponder`、评测真实 Agent 路径的调用方式（它们都走 `retrieve`，参数与返回结构不变）。
- **prompt 预算不变**：仍然 `top_k=6`、`GROUP_AGENT_KNOWLEDGE_MAX_CHARS=3000`；混合检索负责让这 6 条更容易包含正确片段，不改变注入预算（预算调优见 [检索 05](05-文档摄取参数调优与效果测试.md)）。

### 3.5 新增配置项（`settings.py` / `.env.example` / compose）

| 配置（env） | 默认 | 说明 |
|---|---|---|
| `MILVUS_COLLECTION` | 切流前保留 `knowledge_base_chunks`；新集合为 `knowledge_base_chunks_hybrid_v1` | 蓝绿切流的开关；HTTP 与 worker 必须同值 |
| `RAG_RETRIEVAL_MODE` | `dense`（上线切换时改为 `hybrid`） | `dense`：原逻辑；`hybrid`：双路融合 + 失败降级 dense |
| `RAG_HYBRID_CANDIDATE_K` | `20` | 每路召回候选数（须 ≥ `rag_top_k`） |
| `RAG_HYBRID_RANKER` | `rrf` | `rrf` / `weighted` |
| `RAG_HYBRID_RRF_K` | `60` | RRF 平滑常数（语义/关键词权重均衡；小库可试 20~60） |
| `RAG_HYBRID_DENSE_WEIGHT` | `0.6` | 仅 `weighted` 生效 |
| `RAG_HYBRID_SPARSE_WEIGHT` | `0.4` | 仅 `weighted` 生效 |
| `MILVUS_BM25_ANALYZER` | `chinese` | 建集合时分析器类型（创建后不可改，改动需新建集合） |

> 所有配置默认保持现有 dense 行为，**不切流不改变线上检索结果**；待评测通过后再切 `RAG_RETRIEVAL_MODE` 与集合。

### 3.6 评测体系改造（怎么证明混合检索真的更好）

现有评测平台已有 `task=retrieval` 与 `compute_retrieval_metrics`（Recall@k / MRR / nDCG@k / context_precision 等）。为混合检索补充：

1. **`SandboxRetriever` 增加混合模式（离线快速对比）**：
   - 沙盒不连 Milvus，目前是纯 cosine 暴力检索。新增 `retrieval_mode`（复用同一配置或 run 覆盖），在进程内实现一个**轻量 BM25 代理**（`rank_bm25` + `jieba` 中文分词；或基于现有语料的分词统计简单实现），与 dense 余弦分数做 RRF 融合；`top_k`、`effective_top_k` 逻辑与生产对齐；
   - 明确标注：沙盒 BM25 是**近似代理**（IDF/分词/文档长度归一化与 Milvus 略有差异），用于快速筛选配置与构造对照；**最终验收必须走真实 Agent 模式（Milvus + PG）**。
2. **真实 Agent 路径评测**：在隔离测试账号/知识库重灌评测语料（含唯一编号、缩写、型号类文档），切 `RAG_RETRIEVAL_MODE=hybrid` 后跑真实 Agent 模式的 `task=retrieval` / 端到端评测，直接命中生产 Milvus 混合检索路径。
3. **评测集与切片指标**：问题集打标签（`exact_keyword` 专有名词/编号/型号、`paraphrase` 语义改写、`table` 表格、`faq` 等）；对比 `dense-only` vs `hybrid(RRF)` vs `hybrid(weighted)` 的 Recall@5/6、nDCG@10、MRR 分子集变化，避免总体均值掩盖某类问题退化。
4. **判定标准（建议写进 runbook）**：总体 Recall@k 不下降；`exact_keyword` 类有明显提升（例如 Recall@6 +10pp 以上，按实际基线调整）；端到端答案正确率不下降；P95 检索延迟增量在可接受范围；失败降级率 ~0。评测需固定数据集版本/切分/embedding 模型/回答模型温度，避免 [评测/踩坑/10-不跑基线的优化是假优化](../../评测/踩坑/10-不跑基线的优化是假优化.md)、[评测/踩坑/11-样本量不足](../../评测/踩坑/11-样本量不足-方差吃掉结论.md) 的坑。
5. **评测记录扩展**：run config/metrics 记录 `retrieval_mode/ranker/candidate_k/rrf_k/weights`，确保多次 run 可对比；评测平台已有 `retrieval_config` 字段可扩展。

### 3.7 迁移与上线方案（蓝绿，不中断、可回滚）

```mermaid
flowchart TD
    S0["Step 0 开发验收：在 dev Milvus v2.5.4 验证 BM25 Function / chinese analyzer / hybrid_search API"]
    S1["Step 1 新建集合 knowledge_base_chunks_hybrid_v1（schema + BM25 Function + dense/sparse 两索引 + load）"]
    S2["Step 2 回填：按 PG chunk vector_id 从旧集合读取 dense 向量（零重嵌入成本），组装 text + 标量 upsert 新集合"]
    S3["Step 3 一致性校验：新集合行数/chunk_id 对比 PG（缺失/多余=0）、抽样查询两路命中正常、owner/kb 过滤越权测试通过"]
    S4["Step 4 冻结或双写窗口：暂停/限流摄取或让 worker 同时写新旧集合，确保回填期间无增量丢失"]
    S5["Step 5 隔离评测：沙盒近似对比 + 测试 Agent 真实 hybrid 评测，选定 ranker/权重/candidate_k"]
    S6["Step 6 切流：HTTP + worker 同步改 MILVUS_COLLECTION + RAG_RETRIEVAL_MODE=hybrid 并重启；旧集合保留"]
    S7["Step 7 观察：/health、降级指标、P95 延迟、召回/零命中、badcase；异常切回旧集合 + dense 配置即可回滚"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7
```

- **回填零 embedding 费用**：`rag.knowledge_base_chunks` 保存了每个 chunk 的 `vector_id`，旧 Milvus 集合可用主键读取 dense 向量（`query/get` 时 `output_fields=["vector"]`），回填工具读取 PG 分页 chunk + 标题 + 旧向量，直接 upsert 新集合（text 字段由应用组装，sparse 由 BM25 Function 生成）。若旧向量读取不可用或维度不一致，再退回"从 PG 正文重新 embed"的备选方案（成本按 chunk token 计）。
- **回填脚本落点**：建议放 `apps/rag-server/tools/` 或独立 alembic-less 运维脚本模块（`python -m rag_server.modules.knowledge.reindex_hybrid`），支持 `--dry-run`、分页游标、断点续跑、计数校验与幂等（按 `vector_id` upsert）。
- **切换窗口**：回填与切流期间若不能停写，可先让 worker 双写新旧集合（`upsert_chunks` 写两处），回填结束后校验无差集再切读；小流量阶段也可短暂冻结摄取并要求用户重试上传（不推荐长期）。
- **回滚**：将 `MILVUS_COLLECTION` 切回旧集合、`RAG_RETRIEVAL_MODE=dense`，HTTP 与 worker 同步重启即可；旧集合在观察期结束前不删除。注意回滚窗口内写进新集合的数据需重放（双写可避免）。
- **后续模型升级**：若未来更换 embedding 模型/维度（见 [检索 04](../../research/knowledge/04-向量模型维度参数与上下文选型分析.md)、[检索 06](../../research/knowledge/06-向量模型业界主流选择标准与处理流程.md)），集合命名再升版本（如 `..._v4_1024`），BM25 text/sparse 可随新集合重建。

### 3.8 测试清单（实现阶段对应补单测/E2E）

| 层级 | 用例 |
|---|---|
| 存储层单测 | 新集合创建字段/索引/Function 断言；`upsert_chunks` 带 `text`；写入后 BM25 能命中精确词；`delete_by_ids`/`delete_by_kb` 同时清掉 dense/sparse/text；维度校验保留 |
| 检索隔离单测 | `hybrid_search_authorized` 的 filter 同时约束两路：跨 owner/未授权 kb 不命中；空 query/空 kb/top_k<=0 返回空；`candidate_k < top_k` 报错/钳制 |
| 降级单测 | mock hybrid 抛异常 → 回退 dense、返回结果与告警/指标记录；`RAG_RETRIEVAL_MODE=dense` 行为与现网一致 |
| 检索行为单测 | 精确编号/型号/SKU（如 `XYZ-9821`、`E1024`）在 hybrid 下命中，纯 dense 漏召回对照；语义改写问题仍命中；结果按融合分降序、去重、无重复 chunk_id |
| 评测层单测 | 沙盒混合模式 RRF 融合公式、候选数、指标计算不回归；run config 记录新字段 |
| 端到端 | 上传含唯一编号文档 → 轮询 ready → 知识库对话/群 @ 用编号提问答对并引用正确来源；跨用户不可见；回滚开关验证（见仓库 e2e 规范与 [检索 05](05-文档摄取参数调优与效果测试.md) §5.4） |

---

## 4. 风险与边界

| 风险/边界 | 说明 | 应对 |
|---|---|---|
| Milvus 2.5.4 小版本差异 | BM25 Function / `analyzer_params={"type":"chinese"}` / hybrid_search 的 pymilvus API 在本项目版本上未实际验证过 | Step 0 先写最小 PoC 验证（建临时集合→写入→检索→删除）；记录确认可用的 API 形式；必要时升级 Milvus（保留 compose 版本变更与回归） |
| 中文分词与业务黑话 | 内置 jieba 无法加载业务词典；`cnalphanumonly` 可能拆掉符号型编号 | 评测集加入型号/错误码/缩写样本验证；dense 通道兜底；必要时评估自定义分析器或稀疏模型（BGE-M3） |
| RRF 分数量纲变化 | 融合分不是余弦，现有/未来阈值逻辑不能直接复用 | 当前无阈值不受影响；文档标注 score 语义；如需阈值加在融合前原始分或 rerank 分上并重标定 |
| 两路过滤一致性 | 安全边界依赖两路请求带相同 `owner+kb` filter | 封装进唯一方法 `hybrid_search_authorized`，代码审查 + 越权单测强制覆盖 |
| 延迟与资源 | 多一路检索/融合、文本列与稀疏索引占用存储和内存；embedding 仍要调用 | 压测 P95；`candidate_k` 起步 20 不要过大；容量规划计入文本+稀疏索引；监控 Milvus load/内存 |
| 混合检索不能解决噪声/精度 | top_k=6 无阈值，错误召回仍会挤占 3000 字符预算 | 混合后下一步做 rerank/阈值（Phase 3）与切分优化（[检索 09](09-智能文档识别与自适应切分方案.md)）；评测看端到端而非只看召回 |
| 沙盒与生产不一致 | 沙盒 BM25 为近似代理，无 Milvus 索引/过滤 | 双轨评测：沙盒快速迭代 + 真实 Agent 模式最终验收，结论以真实路径为准 |
| 切换/回滚遗漏 | HTTP 与 worker 配置不同步会导致读写集合错位；回滚窗口数据丢失 | 双写或冻结窗口 + 校验脚本 + 同步重启 runbook；保留旧集合 |

---

## 5. 落地优先级与后续演进

| 阶段 | 内容 | 前置/收益 |
|---|---|---|
| P0（前置） | Milvus 2.5.4 PoC 验证 BM25/中文分析器/hybrid_search；准备带编号/缩写/语义改写切片的评测集与基线 | 1~2 天，消除最大不确定性；量化混合收益基线 |
| P1（本方案核心） | 新集合 schema + 写入 `search_text` + `hybrid_search_authorized` + 配置开关 + 降级 + 沙盒近似 + 回填工具 + 评测与切流 | 直接补齐关键词/编号召回短板；接口不变、零新组件、可回滚 |
| P2（精排） | 对融合候选 top 20~30 做 rerank（BGE-Reranker/Qwen3-Reranker 等，API 或自部署），再截断 top_k=6；顺带补融合前/rerank 后阈值策略 | 业界公认高收益；需评估延迟/成本/模型部署 |
| P3（稀疏升级/查询侧） | 若换 BGE-M3 等模型，评估学习型 sparse 与 BM25 叠加；查询改写/HyDE；按查询类型路由 | 依赖评测证明收益，最后再做 |

最终目标形态不是"更多库"，而是：**同库内 dense + sparse/BM25 双路召回 → RRF 融合 → rerank 精排 → 阈值与 prompt 预算控制**；当前第一步把 Milvus 内置 BM25 打通并把评测闭环建起来。

---

## 6. 源码与关联文档

源码（设计涉及文件）：

- `apps/rag-server/src/rag_server/modules/knowledge/store.py`（schema/索引/BM25 Function、`search_authorized`、新增 `hybrid_search_authorized`、`KnowledgePoint` 增加 `search_text`）
- `apps/rag-server/src/rag_server/modules/knowledge/retriever.py`（`retrieve` 按模式分流 + 降级 + PG 回表）
- `apps/rag-server/src/rag_server/modules/knowledge/ingestion.py`（`_write_source` 组装标题+正文为 `search_text`）
- `apps/rag-server/src/rag_server/settings.py`、`context.py`、`docker/docker-compose.*.yml`（新增配置与集合切换；Milvus v2.5.4）
- `apps/rag-server/src/rag_server/modules/evals/sandbox.py`、`runner.py`、`retrieval_metrics.py`（沙盒混合代理、run config、指标切片）
- `apps/rag-server/tests/agent_fakes.py`、`test_knowledge_ingestion.py`（fake store 适配与单测）
- 新增运维脚本：`apps/rag-server/src/rag_server/modules/knowledge/reindex_hybrid.py`（或 `tools/` 下等价入口，回填+校验）

参考资料：

- Milvus 官方文档/博客：Full Text Search、BM25 Function、Sparse Vector、Hybrid Search（RRF/WeightedRanker）、Analyzer（`chinese`/`jieba`、`cnalphanumonly`）；Milvus 2.5 发布说明
- Anthropic《Introducing Contextual Retrieval》（2024-09）：Contextual Embeddings + Contextual BM25 与 rerank 的检索失败率对比（-49% / -67%）
- 评测平台设计与踩坑：[评测 13](../evaluation/Agent效果评测平台与验证规范.md)、[评测 19](../../research/eval/19-Agent与RAG评测方法及框架.md)、[评测/踩坑/10 不跑基线的优化是假优化](../../评测/踩坑/10-不跑基线的优化是假优化.md)、[评测/踩坑/11 样本量不足](../../评测/踩坑/11-样本量不足-方差吃掉结论.md)

关联文档：

- [检索 01 · 文档摄取与向量化](01-文档摄取与向量化.md)
- [检索 02 · 知识库检索与群聊应答](02-检索与生成.md)
- [检索 04 · 向量模型维度参数与上下文选型分析](../../research/knowledge/04-向量模型维度参数与上下文选型分析.md)
- [检索 05 · 文档摄取参数调优与效果测试](05-文档摄取参数调优与效果测试.md)
- [检索 06 · 向量模型业界主流选择标准与处理流程](../../research/knowledge/06-向量模型业界主流选择标准与处理流程.md)
- [检索 07 · 文档摄取业界主流处理流程与标准选择](../../research/knowledge/07-文档摄取业界主流处理流程与标准选择.md)
- [检索 09 · 智能文档识别与自适应切分方案](09-智能文档识别与自适应切分方案.md)
- [技术选型 03 · 向量库选型：为什么是 Milvus](../../adr/0003-向量库选型-为什么是Milvus.md)
