# 01 · 延迟与 SLO 治理（冷查询、Milvus、缓存与 rerank 预算）

> 所属路线：[00 总览](./00-总览与优化路线图.md) ｜ 证据：[../评测分析/08-生产SLO与最终验收分析.md](../评测分析/08-生产SLO与最终验收分析.md)、[../评测分析/04-生产链路v2与延迟成本分析.md](../评测分析/04-生产链路v2与延迟成本分析.md)、[../archive/cold_query_latency.json](../archive/cold_query_latency.json)（历史串行/生产缓存热对照见评测分析 04/08）
> 代码落点：`store.py`（`KnowledgeChunkStore.search_authorized` / `search_authorized_sparse`）、`retriever.py`（`retrieve` / `retrieve_for_agent`）、`rerank.py`、`context.py`（服务启动期构造 store/retriever）、`benchmark_cold_latency.py`

## 0. 先讲人话：为什么现在慢、慢在哪

现在不是“某一个模型慢”，而是**四段叠加**：真实 embedding API 网络往返（P95 264–403ms）+ Milvus dense/sparse 并发检索（P95 330–366ms）+ PG 回查（P95 17–29ms）+ 可选 DashScope rerank（P95 513ms）。即使生产 `#97` 的查询向量命中缓存（跳过 embedding），Milvus + PG + rerank 的 P95 仍有 **700ms**。因此单靠“缓存查询向量”不能解决 SLO，必须分阶段设定预算、逐段压下去，并且让 rerank 在预算内按需启用、超时能降级。

## 1. 本轮实测证据

### 1.1 真实冷查询基准（无缓存，生产 KB38，真实 `text-embedding-v4`）

| 场景 | n/成功 | embed P50/P95 | search（dense+BM25 并发 wall）P50/P95 | PG P50/P95 | rerank P50/P95 | total P50/P95 | 对目标 |
|---|---:|---:|---:|---:|---:|---:|---|
| hybrid+doc1 无 rerank，并发 1 | 30/30 | 149 / 403ms | 229 / 330ms | 16 / 24ms | — | **400 / 792ms** | 超 ≤500ms（含 embed）、纯检索也超 ≤200ms |
| hybrid+doc1 无 rerank，并发 5 | 30/30 | 159 / 328ms | 225 / 366ms | 20 / 23ms | — | **405 / 612ms** | 超 ≤500ms；不能由 c5<c1 宣称并发安全（样本/抖动） |
| hybrid+doc1 + qwen3-rerank，并发 1 | 20/20 | 191 / 264ms | 299 / 364ms | 16 / 29ms | 300 / 513ms | **781 / 1000ms** | 三项全超；rerank 单阶段已超整个 500ms 预算 |

补充：该基准 `search_dense` 与 `search_bm25` 的 wall 几乎等于 `search`（并发两路同时等），说明两条 Milvus 检索串的是底层检索服务/客户端等待，而不是两段相加；冷基准 20 条 rerank 合计 146,899 tokens，无失败/429；探针含唯一后缀，只用于延迟、不用于质量。

### 1.2 官方 run 的“缓存热”口径（不能代表线上冷查询）

| Run | 场景 | P50/P95（ms） | 查询 embedding | 对 ≤500ms |
|---|---|---:|---|---|
| #77 生产 dense | 生产 v1，无 rerank | 374 / 385 | 缓存命中（tokens=0） | 超 |
| #78 生产 v2 hybrid+title+doc1 | 生产 v2，无 rerank | 376 / 389 | 缓存命中（tokens=0） | 超（但已远低于冷查询 792ms，差在 embed 与缓存热） |
| #97 生产 v2 + qwen3-rerank | 生产 v2，top50 | 586 / **700** | 缓存命中（tokens=0） | 超（无 embed 仍 700ms） |
| #89 沙盒 + qwen3-rerank | 沙盒精确检索 | 271 / 422 | 缓存命中 | 超，但沙盒非 Milvus 网络口径 |

结论：**缓存热与冷查询必须分表报告**；线上用户输入多为新文本，规划容量与 SLO 应以冷查询口径为主，再叠加多租户/HTTP 入口开销。

### 1.3 分阶段归因（冷查询 c1）

- 无 rerank：embed avg 173.6ms、search avg 241.6ms、PG avg 17.1ms；P95 拖尾来自 embed 403ms + search 330ms 的叠加/对齐；总 avg 439.4ms，已经接近 500ms，P95 792ms。
- 含 rerank：rerank avg 312.9ms（P50 300/P95 513），使总 avg 802.5ms、P95 999.6ms；仅 rerank P95 就超过整个预算。
- 纯检索（无外部 embedding）：Milvus dense+sparse 并发 wall P95 330–366ms + PG 17–29ms = 347–395ms，也超过 **≤200ms** 纯检索目标约 1.7–2.0 倍。

## 2. SLO 目标与建议阶段预算

沿用既有目标：**检索阶段 P95 ≤500ms（含外部 embedding API）/ ≤200ms（纯检索，无外部 embed）**；端到端交互 P95 <2s（不含长生成）。rerank 若导致超 500ms 默认关闭或仅对复杂/低置信 query 开启。

下一轮必须在压测后校准以下预算（下表是**建议初值**，不是已有测量）：

| 阶段 | 冷查询含 embed 目标 P95 | 纯检索目标 P95 | 当前 P95 参照 | 主要手段 |
|---|---:|---:|---|---|
| 入口/鉴权/query 处理（rule） | ≤10ms | ≤10ms | 未单独记录（rule 成本≈0） | 复用 HTTP 连接、rule 无网络、避免每请求构造客户端 |
| Query embedding（外部） | ≤150ms | 0（缓存热/不调用） | 264–403ms | 持久连接/异步客户端/区域/协议优化；查询缓存；必要时独立批次评估本地模型 |
| Hybrid 检索（dense+sparse 并发 wall） | ≤150ms | ≤150ms | 330–366ms | 索引参数/一致性/过滤/分区/客户端并发；必要时 dense-only 或降 candidate_k 快路径 |
| PG 回查 hydrate | ≤20ms | ≤20ms | 17–29ms | 连接池、覆盖索引、只取必要列、批量查询 |
| 打包/融合/后处理 | ≤10ms | ≤10ms | <1–5ms | 保持现有；预算内 |
| 网络/调度余量 | ≤60ms | ≤20ms | — | 超时、重试与降级预算 |
| 合计 | **≈400ms（目标余量 100ms）** | **≈200ms** | 792ms / 347–395ms | 需逐段压测验证 |

**Rerank 的预算规则（建议）**：在当前外部 DashScope 单次 P95≈513ms 下，rerank **不能**与冷查询/hybrid 叠加进入 500ms；若必须启用，采用“总 deadline 预算 + 选择性/缩短输入/超时 fail-open”，且仅在压缩到预算内（例如总 P95≤500ms）后按租户灰度开启。硬性约束：不能把当前 rerank 全量默认开启。

## 3. 具体优化方法

### 3.1 先建可复现的 SLO 基准与分阶段观测（P0）

1. **扩展 `benchmark_cold_latency.py`**：
   - 增加真实 HTTP 入口链路（JWT/网关/鉴权/biz 或知识库 API，非只直调 Python 类）；至少保留直调检索器作内部对照。
   - 并发矩阵：c1/c5/c20/c50（以及混合读写/多租户），长时 10–30min；记录吞吐 QPS、P50/P95/P99、错误率、429/超时、rerank fallback、缓存命中率、每查询 tokens。
   - 分阶段计时透传 `request_id`：auth、query_processor、embed、milvus_dense、milvus_sparse、fusion、pg_hydrate、rerank、pack；输出 JSON + 自动判定是否达标。
   - 冷/热分开：用唯一 query 测冷查询；用固定 query 测缓存热查询；不能混在一个平均值里。
2. **线上基线数据**：先从本地 dev/测试租户采集 7 天真实 query 分布（长度、重复率、并发峰值、KB 数/租户数），确定缓存命中率假设与容量；把 SLO 目标拆成每租户/每集合预算，设置 P95/P99、空结果率、rerank fallback、超时率、429 率告警。
3. **关键校验**：当前 `CoreContext` 在启动期构造 `KnowledgeChunkStore`/`KnowledgeRetriever`，这是正确方向；回归检查请求路径中**不要**每次 `ensure_collection`/`load_collection`/新建 Milvus 客户端；把该不变量写成单测/mock 断言。

### 3.2 降 embedding 延迟（P0，针对 P95 264–403ms）

- **客户端连接与协议**：确认 `LlmClient` 复用 `httpx.AsyncClient`/连接池（keep-alive、连接复用、超时设置合理）；测 TLS/DNS/代理/区域/HTTP2 对 P95 的影响；避免每次请求新建 client 或重复读取环境变量。
- **查询 embedding 缓存（只在命中时有效）**：
  - key：`embedding_model + dim + normalized_query/retrieval_query`（规则规范化后文本；含 `query_rewrite_mode` 语义版本）；分布式缓存（Redis）或带容量上限 LRU + 本地进程缓存；TTL 可设 1h–7d，按模型版本失效；
  - 隐私/租户：缓存值仅为向量，不存 query 原文；若业务要求租户隔离，key 加 tenant/owner 盐或独立 namespace；不得把检索权限结果缓存混入 embedding 缓存；
  - 度量：命中率、节省的 tokens/延迟；冷查询探针带唯一后缀，天然 0 命中，需同时报告冷/热两个口径；
  - 并发同 query 合并（singleflight）避免缓存穿透；注意不能把 500ms 目标寄托在高命中率上。
- **非缓存手段**：
  - 若外部 API P95 仍 >150ms，评估**同地域/就近 endpoint**、稳定网络/长连接策略；与供应商确认限流与重试退避，避免 429 重试放大延迟；
  - 预留独立批次离线评估**本地/自托管 embedding**（如部署在服务同机的模型）对比质量/延迟/合规；不得在本批混换模型，必须全量重嵌+同数据对照；
  - 不在在线路径做无意义的重复 embed（query 只 embed 1 次；rule 改写后文本直接复用，不重复清洗；空 query 短路）。
- **不要做的**：不要为了降延迟把 `text-embedding-v4` 换成轻量但未经同数据评测的模型；不要跳过 query embedding 改用纯 BM25 充数。

### 3.3 降 Milvus 检索延迟（P0，针对 P95 330–366ms）

当前实现事实：`KnowledgeChunkStore` 用 Milvus `AUTOINDEX`（dense，metric 由配置决定，本批评测 cosine）、v2 稀疏 `SPARSE_INVERTED_INDEX`/BM25；集合 `consistency_level="Strong"`；`search_authorized` / `search_authorized_sparse` 使用 `filter = owner_user_id == X and kb_id in [...]`；两路通过 `asyncio.gather` 并发到线程池（同步 `MilvusClient`）。

1. **先做纯 Milvus 基准拆因**：在 12,281 chunk 的 KB38 集合上分别测 dense、sparse、并发、带/不带 filter、1 个 KB vs 多 KB、冷/热查询、collection loaded/unloaded；用 `pymilvus` 原始调用定位是服务端搜索、filter、线程/客户端争用还是网络。确认是否 `load_collection`/`ensure` 在每次请求路径中调用（必须不在）。
2. **索引与搜索参数 A/B（建独立集合，不影响默认）**：
   - 对比 `AUTOINDEX` vs `HNSW`（M=16/32、efConstruction=128/200/400；搜索 ef=64/128/256）vs `IVF_FLAT`（nlist/nprobe）；记录 recall@k 相对精确 numpy/生产 #77 指标差异、P50/P95、内存/磁盘；
   - 测试 `consistency_level`：`Strong` vs `Session`/`Bounded`（需结合写入后读需求与 ingestion 完成标记；若切换必须有写后读一致性方案，不能静默牺牲正确性）；验证降低一致性是否显著改善 P95；
   - 若测试 `search_params`/`ef`/`nprobe`，必须同时复核质量（同题配对，nDCG/Hit 变化 ≤2pp 且不显著退化，优先不降 recall）。
3. **过滤与集合规划**：
   - `owner_user_id + kb_id in [...]` 组合过滤对大量 KB 或大租户的性能：测单 KB/多 KB；评估按 `owner_user_id` 分区/partition key、标量索引、集合分片或按租户分 collection 的成本/运维复杂度；短期保持单集合但测标量索引效果；
   - 避免一次请求拼过长 `in [...]`；对大量 KB 场景评估先取授权集合再检索的替代策略；
   - 生产大库（百万级 chunk）另做集合规划，本轮 KB38 12k chunk 的结论只作基线。
4. **并发与客户端**：
   - 同步 `MilvusClient` 经 `asyncio.to_thread` 并发，受默认线程池/连接复用限制；对比独立 `MilvusClient` 实例/pool/异步客户端、调整 max_workers，测 c1/c5/c20 的 P95 与吞吐；
   - c5 的 search P95 没有显著好于 c1，且在 `#78` 生产并发下 P95 389ms（比冷基准 330ms 只多 PG/HTTP 开销），说明吞吐弹性有限；需要用真实多租户并发压测确认瓶颈（服务端 vs 客户端 vs 网络）。
5. **减少在线搜索工作量（保质量前提）**：
   - 评估 `candidate_k=20` 以下（15/10）或自适应 `candidate_k`；注意 #90 k15/tn30 探索 nDCG 77.98%（-0.67pp vs #89）但 token/延迟更低；把“快路径”做成可配置（仅在 SLO 压力或简单 query 使用），并验证质量损失；
   - 无 rerank 的纯检索路径可只保留 hybrid（已有），不要在无 rerank 路径多查一遍；
   - 缓存检索结果（见 3.4）。
6. **PG hydrate**：目前 17–29ms，保持批量查询和选列最小化；检查 `get_chunks_by_ids` 有无多余 JOIN/大字段；确保连接池配置与并发匹配；如果使用 v2 `search_text` 大列，检索回查时避免 SELECT 它（除非需要）。

### 3.4 缓存、快路径与结果复用（P0/P1，注意一致性与权限）

| 缓存对象 | 建议 key | 失效/隔离 | 预期作用 | 风险与约束 |
|---|---|---|---|---|
| Query embedding | model+dim+normalized query（必要时 tenant namespace） | 模型/维度升级失效；TTL 1h–7d；不做跨权限结果缓存 | 重复问题/热点 query 降 embed 延迟与 tokens | 不能存原文；租户合规；不能依赖命中率掩盖冷查询 SLO |
| 检索结果（可选） | tenant/owner+kb_ids+权限范围+query+options+index_version+embedding_model | 文档上传/删除/更新即时失效或短 TTL（如 30–300s）；权限变更失效；按租户隔离 | 热点知识问答减少 Milvus/PG/rerank | 文档变更后必须失效；越权/缓存键泄露风险；先做单测/灰度 |
| Rerank 结果（可选） | query_hash+rerank_model+candidate chunk 版本/内容哈希+top_n | chunk/模型/候选变化失效；短 TTL | 重复 query 省 rerank 延迟/tokens | 缓存体积与权限；失败/降级不得缓存错误结果 |
| 规则规范化结果 | normalized_query/hash | 纯函数，无需缓存 | 极小 | 规则版本变更需体现在 key/log |

**快路径**：当 deadline 剩余不足或嵌入/搜索超时时，按优先级降级：`hybrid → dense-only`（若质量可接受且延迟更低）→ 返回低延迟结果并标记 `degraded=true`；rerank 超时 fail-open 回退融合序并记录 fallback。降级不能静默：必须写入 metrics/trace，告警可见，质量评测需单独复测降级路径。

### 3.5 Rerank 超时/选择/预算（详见 03 文档）

- 当前 `rerank.py` 超时 3000ms、单请求全量 top_n；在线必须改为**剩余预算 deadline**：`t_rerank = min(configured_timeout, deadline - elapsed - reserve)`；超过预算/429/配额错误按既有策略 fail-open 或熔断（配额/权限类不 fail-open）；
- 选择性启用：用查询类型/候选分数差/query 长度/是否多文档比较等特征决定是否 rerank；先离线模拟（#74/#78 无 rerank vs #89/#97 有 rerank 的逐题差），再灰度。目标是只对“rerank 有高收益/高不确定”的 query 调用，详见 [03](./03-证据覆盖与Rerank成本优化.md)。
- 若要全量开启 rerank，必须通过：缩短 rerank 输入（见 03 的 snippet/truncation）、降低 top_n、缩短模型超时/本地低延迟模型，并把 P95 压到 ≤500ms 且不影响质量门禁；否则默认关闭。

## 4. 实验与压测计划（建议按顺序）

| ID | 实验 | 变量/对照 | 主要指标 | 通过标准 | 备注 |
|---|---|---|---|---|---|
| S1 | 分阶段 profiling（纯 Milvus+PG+embed） | dense/sparse/filter/loaded/客户端复用；c1/c5/c20 | P50/P95/P99、QPS、错误率 | 找到 P95 >200ms 的首要可控项 | 不改默认；输出分阶段火焰/计时报告 |
| S2 | 索引/一致性 A/B（独立集合） | AUTOINDEX vs HNSW/IVF；ef；Strong vs Session/Bounded | P95、recall vs exact、BEIR nDCG/Hit | P95 明显下降且 nDCG/Hit 无显著退化；写后读一致 | 逐项单变量，记录集合/参数版本 |
| S3 | 客户端并发/pool 实验 | 当前 sync to_thread vs 独立 client/pool/async | c1/c5/c20 P95、错误/429 | 并发 P95 达标或定位瓶颈 | 不能只凭 c5<c1 单样本 |
| S4 | embedding 连接/缓存实验 | 持久连接/区域/超时；Redis/LRU 命中 vs 冷 | embed P95、cache hit、tokens | 冷查询 P95 目标达成（若外部 API 不可控则记录上限） | 缓存不能替代冷 SLO |
| S5 | Deadline + 降级/选择性 rerank | 全量 rerank vs gated vs 关闭；超时 200–500ms | P95/P99、fallback 率、nDCG/Hit、tokens | SLO 达标且质量损失在门禁内；否则不开启 | 与 03 的 Pareto 联合验证 |
| S6 | 真实 HTTP 长时压测 | 多租户、混合 KB 数、c1/5/20/50、10–30min | P95/P99、QPS、错误率、缓存、成本 | 连续无泄漏/退化；告警与回滚演练通过 | 上线前必做 |

## 5. 风险与回退

1. **调索引/一致性导致召回下降或读旧数据**：必须保留精确/旧集合对照、按单变量 A/B、写后读测试；如果 nDCG 退化或读到旧文档，立即回退旧集合/Strong。
2. **缓存越权与陈旧**：缓存 key 必须包含权限范围/集合版本/模型版本；删除/更新/权限撤销时失效；单测覆盖；外部 embedding/rerank 缓存满足数据合规与脱敏要求。
3. **降级掩盖问题**：降级必须有 trace/指标/告警，单独出降级质量报告；禁止静默跳过 rerank 或用空结果冒充低延迟。
4. **冷/热口径混用**：所有报告必须列出缓存命中率、冷/热场景和分阶段耗时；SLO 验收以生产同构冷查询与长时压测为准。
5. **外部 API 合规与限流**：embedding/rerank 数据出域需评估；429/配额按现有重试/熔断规则处理，不可中途换模型。
