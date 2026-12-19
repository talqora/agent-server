---
title: "09 · 向量模型与延迟/成本 SLO 治理"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261219BEIR检索与召回测试基准/优化方向/09-向量模型与延迟成本SLO治理.md"
---
# 09 · 向量模型与延迟/成本 SLO 治理

> 所属评测：[README](../../../评测/评测记录/261219BEIR检索与召回测试基准/README.md) ｜ 总览：[00-总体差距诊断与优化路线图](./00-总体差距诊断与优化路线图.md) ｜ 关联：[10-Chunk 切分](./10-chunk切分与文档解析结构改造.md) ｜ [05-语义改写](./05-查询理解与查询改写-否定极性多跳跨语言.md) ｜ [11-端到端流程](./11-检索召回端到端流程与工程落点改造.md) ｜ 对照标准：[业界基准数据与生产级目标要求](../../../评测/评测记录/业界基准数据与生产级目标要求.md)
> 事实基线：`../archive/run_29..33_report.json`、`../archive/sandbox_snapshot/README.md`、`settings.py`、`modules/knowledge/retriever.py`、`store.py`；对照标准公开数字来自文档（未本地复跑，口径不同）。

## 0. 先讲人话

很多人看到差距第一反应是“换更强 embedding 模型”。但本轮数据说明：**`text-embedding-v4` 本身已处在主流档位（Dense nDCG 0.7137、与 OpenAI Vector Stores Search 0.7165（非 file_search 工具）/ OGX 0.7137 同级），更大的问题是上游切分/解析、语义改写、端到端检索流程与排序（无 rerank/融合退化）、标题/上下文未入生产索引、后处理/证据覆盖不足、生产链路仍 dense/top6**。而且对照标准里 BGE-M3 dense 单独只有 0.6413，是**加上 rerank top-50/100 才到 0.7545–0.7852**。此外本轮延迟/成本口径受缓存冷热影响大（Dense 冷 query P50 4555ms vs #32 缓存热 372ms），还不能证明满足生产 P95≤200/500ms。所以本节结论：**模型先不换；先把评测/生产延迟成本分项测准、缓存/并发/超时/fail-open 做好；只有在严格同数据同参数 A/B 证明模型收益且成本可接受时才换模型，并按 `prompt.md §3.1.1` 绝不因 429/欠费中途换模型。**

## 1. 现状数据与口径提醒

### 1.1 本轮延迟/成本（真实记录，但不可直接横比）

| Run | 模式/目标 | 查询延迟 P50/P95 | 索引 build/prepare | 索引 embedding tokens | 查询 embedding tokens | 备注 |
|---|---|---:|---|---:|---:|---|
| #29 BM25 | sandbox/bm25 | 14/25ms | 786ms | 0 | 0 | 不调用 embedding |
| #30 Dense | sandbox/dense | 4555/7810ms | 13.36s | 97,122（miss 691；cache hit 11,590） | 6,251（300 calls，miss 300） | **冷 query API**，含网络等待；纯 Python 余弦 |
| #31 Hybrid | sandbox/hybrid | 1276/1549ms | 2.07s | 0（hit 12,281） | 0（hit 300） | query embedding 缓存命中；含 BM25 |
| #32 Production Dense | production_knowledge/dense | **372/385ms** | 5.38s（pg 1.70s/milvus 1.92s/embed 0.82s） | 0（hit 12,281） | 0（hit 300） | **真正的 Milvus+PG+filter 检索**，但 query 缓存热；生产每 query 实时 embedding 时会更慢 |
| #33 Hybrid+Title | sandbox/hybrid+title | 1467/1716ms | **214.51s** | **2,034,782**（miss 12,281） | 0（hit 300） | 标题入检索文本全量重嵌一次 |

**口径警告**：
- Dense P50 4555ms 是 300 次冷 query embedding API + 单线程纯 Python 余弦，不是生产纯检索耗时；#32 372ms 是 query 缓存命中 + Milvus + PG；不能拿两者直接断言“生产比沙盒快”或“API 很慢”，需要按 `embed_ms / search_ms / pg_ms / rerank_ms / total` 分项测；
- 生产查询通常每次文本不同，embedding API 网络往返是必付成本；对照标准目标：**检索阶段 P95 ≤200ms（纯检索）/≤500ms（含外部 embedding API）**（不含 LLM）；
- 当前未测生产真实并发/冷查询/rerank 延迟，也未把 embedding token 成本计入统一预算；Dense 索引 11,590 缓存来自同模型历史 run（无跨模型复用），Hybrid+Title 全量重嵌 2.03M tokens 是未来每次全量重建的现实成本量级。

### 1.2 模型选择现状

- 配置 `.env`：`LLM_EMBED_MODEL=text-embedding-v4`，1024 维，cosine；Milvus 集合维度 1024；生产与沙盒一致。
- 对照标准/调研：`text-embedding-v4` MTEB 68.36 / MTEB Retrieval 59.30 / CMTEB 检索 73.98（厂商自评）；Cohere v3 SciFact 0.7181；BGE-M3 dense SciFact 0.6413、+rerank 0.7545–0.7852；OpenAI Vector Stores Search 0.7165（非 file_search 工具，见 [业界主流前沿方案调研](./业界主流前沿方案/00-业界前沿生产级检索召回方案与指标全景.md)）。**单换模型未必超过 v4；公开口径差异大，需本地实测**。
- 约束（`prompt.md §3.1.1`）：同批次评测/对照必须严格统一向量模型；因 429 等限流只能等待/退避/降并发，欠费停止等用户；不得中途换模型凑结果。**模型切换必须作为独立实验批次**（明确不可直接横比绝对值），重新标定基线/阈值。

## 2. 目标设计

### 2.1 延迟/成本分项与 SLO

1. **分阶段计时（生产+评测统一 trace）**：
   - `t_rewrite`（查询规范化/语义改写/路由；含缓存/超时/回退标记）
   - `t_embed`（query embedding API；区分 cache hit/miss）
   - `t_milvus`（dense/sparse 搜索；含 filter 耗时）
   - `t_pg`（hydrate 回查）
   - `t_rerank`（含排队/超时）
   - `t_pack`（聚合/父块/相邻/预算/引用映射）
   - `t_total`（检索阶段总耗时）
2. **SLO 目标**：
   - 生产检索阶段 P95：**≤200ms 纯检索（缓存热/Milvus）/≤500ms 含外部 embedding API**（对照标准 §4.2/§5.2）；端到端交互 P95 <2s（不含长生成）。
   - rerank 若使 P95>500ms：默认关闭，或只对复杂/低置信 query 开启；rerank 失败/超时 fail-open 且可观测。
   - 可用性：任何检索子阶段超时/失败有 fallback（向量/dense 原序）并记录 metric；不允许因 rerank/BM25 故障导致整链路 500。
3. **成本核算**：
   - 每次评测/生产调用记录 parser/chunker 重建耗时与 embedding tokens（索引构建与查询分开）、rerank 调用次数/候选数/费用、LLM 改写 tokens/超时/回退率；不要用 `total_tokens=0` 掩盖 embedding 成本；
   - 预算/配额保护：按租户/日预算告警，评测/回填批量任务要限并发（如 `EVAL_EMBED_CONCURRENCY=2` 防止 TPM 429；生产按配额限速）；
   - 缓存：评测 SQLite 缓存已验证；生产可做热点 query/文档版本级缓存（需从缓存 key 含模型/维度/切分/索引版本、失效策略），但不能依赖 query 缓存掩盖真实延迟。

### 2.2 缓存与并发策略

| 层级 | 建议 | 失效/一致性 |
|---|---|---|
| 向量缓存（评测） | 保持 SQLite `key=sha256(model / dim / text)`；批量/并发按配额限制；429 等待重试、欠费停止 | 模型/维度/文本变 key 变；版本化 |
| 生产 embedding 调用 | 复用 HTTP 连接池/批量（多 query 可合并场景）、超时重试（限流等待、不换模型）、并发上限；设置总预算 | 不缓存跨用户敏感 query 原文（合规） |
| 检索结果缓存（可选） | 只缓存高频稳定 query 的授权内结果，key 含 owner/kb/权限版本/索引版本/检索参数 | 授权变更/知识更新/索引切换立即失效；越权风险硬测试 |
| rerank 结果 | 按（query hash+chunk 版本+rerank 模型）短期缓存可选 | 模型/文档变更失效 |
| 索引版本 | 新版本集合/alias + 双读 shadow；旧版本保留回滚 | 重建期间不影响线上 |

### 2.3 向量模型/索引演进策略（P2，明确纪律）

1. **先不换模型**：v4 已在主流档；当前最大收益来自 rerank/标题/融合/后处理/生产落地（见 [02](./02-Rerank精排与候选池优化.md)–[07](./07-生产检索与摄取链路改造及灰度迁移.md)）。换模型无法解决 top_k=6/无 rerank/无标题/无中文集问题。
2. **候选模型评估（仅独立批次）**：
   - 候选：BGE-M3（多语言/中文）、Qwen3-Embedding（0.6B/4B/8B，视部署）、Cohere embed v3/v4（如可用）、其他供应商 rerank/embedding；
   - 要求：同语料/同切分/同检索参数/同评测集、同批次不混模型；同时跑 SciFact + 中文业务 golden set；比较 nDCG/MRR/Recall/零命中、维度/存储成本、延迟、中文/跨语言、配额/数据外域合规；
   - 决策标准：中文业务核心指标显著提升（配对 p<0.05）且成本/延迟可接受；否则不换；换后集合/索引/评测基线全部升版本，旧结果不直接横比。
3. **索引/配置**：Milvus 集合版本化；记录 embedding_model/dim/chunk_version/include_title/index_type/metric；当前 AUTOINDEX/COSINE/Strong 的 ANN 参数若调整需单独 A/B（[02](./02-Rerank精排与候选池优化.md)/[07](./07-生产检索与摄取链路改造及灰度迁移.md)）；512/1024/2048 维度变化需重新建集合/迁移（成本/召回/存储权衡），不能只改 `.env`。
4. **不因 429/欠费换模型**：按 `prompt.md §3.1.1`，限流等待/退避/降并发；欠费停止等用户；否则数据失真（上一轮 qwen3 事故即为反例，已删除重做）。

## 3. 实验与验收

| 实验 | 内容 | 指标/门禁 |
|---|---|---|
| L1 延迟分项基准 | 生产真实冷 query（300 条不同文本）+ 并发 1/5/10；分别记录 embed/search/pg/rerank/total P50/P95 | 是否满足 ≤200/500ms；找出瓶颈；输出容量基线 |
| L2 rerank 预算 | [02](./02-Rerank精排与候选池优化.md) rerank 方案下 P95/失败率/fail-open 率/成本 | P95≤500ms 才默认开启；超时 fail-open 计数可见 |
| L3 缓存/限流 | 429/TPM 压测 + 等待重试；欠费错误停止；批量重建并发 2 | 0 换模型；失败可恢复；不丢进度；成本可计 |
| L4 成本核算 | 索引重建（chunk 改造+标题 2.03M tokens 量级）+ 查询 + rerank + 改写全量记账；切分/改写/流程各开关分账 | 单租户/月成本预算与告警；评测/生产成本分账；改写/rerank 超时回退有意义 |
| L5 模型独立 A/B（P2） | v4 vs 候选模型，SciFact+中文 golden 同 spec | 中文核心指标显著提升且成本可接受才考虑；不混比 |

## 4. 风险与边界

1. **公开模型分数不可直接采用**：对照标准明确标注未本地复跑、MTEB/CMTEB/BEIR 口径不同；厂商自评可能偏差；必须以本地数据集配对实验为准。
2. **延迟口径混用风险**：不能拿 #32 缓存热 372ms 或 Dense 冷 4555ms 单独代表生产；必须上线前做生产真实冷 query 压测与分项指标；rerank/混合会放大延迟/成本。
3. **缓存越权/数据泄露**：生产缓存 key 必须包含授权范围/版本，不缓存跨租户共享结果；外部 embedding/rerank/改写 API 数据出域需合规评估；日志脱敏（不含 query 原文/密钥）；改写缓存与检索结果缓存同样要租户/权限隔离。
4. **成本失控**：全量标题/contextual 重建（12k chunks 2.03M tokens 仅 BEIR，业务库可能百万级）需分批/限流/预算审批；rerank 候选 50–100 会倍增成本，需按场景分级。
5. **当前结论边界**：本轮未测生产真实异步并发、未接语义改写/新 chunker/rerank/BM25、未建中文 golden set；SLO 目标来自对照标准经验阈值，需在自建集/生产压测中验证，不能提前宣称达标；[10](./10-chunk切分与文档解析结构改造.md)/[05](./05-查询理解与查询改写-否定极性多跳跨语言.md)/[11](./11-检索召回端到端流程与工程落点改造.md) 的新增成本/延迟项必须纳入 L1–L4 压测后再评估默认开启。
