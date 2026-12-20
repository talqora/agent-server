# 08 · 生产 SLO 与最终验收分析

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与指标口径.md) ｜ 生产：[04](./04-生产链路v2与延迟成本分析.md) ｜ 中文：[06](./06-中文GoldenSet-v0评测分析.md) ｜ 完整性：[07](./07-数据完整性与证据链审计.md)
> 数据：BEIR SciFact 300 题（seed_hash `0af6ee826e00d764`）+ 中文 golden v0 38 题（seed_hash `51988254674b03ca`）+ 真实冷查询延迟基准（生产 KB38，真实 embedding API 不缓存，30+30+20 探针）+ 同配置复跑 #104
> 模型：Embedding=`text-embedding-v4` 1024d；Rerank=`qwen3-rerank`（主）/`gte-rerank-v2`（对照）；推理/裁判/LLM 改写未调用
> 证据：`archive/comparisons.json`、`archive/analysis_summary.json`、`archive/strict_audit.json`、`archive/cold_query_latency.json`、`archive/evidence_chain_audit.json`、`archive/README.md`、`screenshots/11..20`、`videos/02`

## 0. 先讲人话：这套流程到底怎么走

**最终验收看什么**：不是只看“最佳分数”，而是把**质量、生产一致性、中文 v0、延迟 SLO、复现稳定性、数据完整性**放在同一张验收表里：
1. **质量**：BEIR SciFact 300 题单 trial，`SandboxExactTarget` 精确余弦/内存 BM25/融合/rerank/packer → PG `rag.agent_eval_results` → 指标/切片/配对 Bootstrap；最终官方口径 30 个 run（20 BEIR + 10 中文 v0），全部 completed、embedding 统一 `text-embedding-v4`/1024d、rerank fallback=0。最高 nDCG 配置为 `#89`（hybrid+title、k20、qwen3-rerank top40、doc1）：nDCG@10 **78.65%**、Hit@10 **91.00%**、Recall@10 **90.03%**、MRR **75.63%**、零命中 **27/300（9.0%）**。
2. **生产一致性**：`ProductionKnowledgeTarget` 在隔离租户 KB38（v2，12,281 chunks）走真实 Milvus dense+sparse 并发+PG hydrate+授权 filter+可选 rerank；#97 生产 v2 + qwen3-rerank top50 nDCG **78.27%**、Hit **91.33%**、Recall **90.37%**，与沙盒 #89 差 -0.38pp（p=0.363 不显著），Hit 决策 295/300 一致。
3. **中文 v0**：38 题/155 docs（doc 级 gold）10 组 run；#98 dense_v1 96.86%/Hit 100%；#99 dense v2+标题 86.55%（vs #98 -10.31pp p=0.001 显著下降）；#103 hybrid v2+doc1+rerank 95.14%/Hit@3–10 100%/MRR 93.42%；六项检索指标门禁在 v0 口径 PASS，但 v0 无证据金标/越权/注入/多轮/top20 人工评估，不能当生产验收通过。
4. **延迟 SLO**：用 `benchmark_cold_latency.py` 直调真实 `LlmClient`（text-embedding-v4，无缓存）+ 生产 KB38 `KnowledgeRetriever.retrieve`（含/不含 qwen3-rerank），探针=BEIR 问题+唯一后缀（只测延迟、不用于质量）：无 rerank 并发 1 P50/P95 **400/792ms**、并发 5 **405/612ms**；含 qwen3-rerank 并发 1 **781/1000ms**（embed P95 264 + search 364 + PG 29 + rerank 513ms）；#97 即使查询向量缓存热 P95 已 **700ms**。含外部 embedding ≤500ms 与纯检索 ≤200ms（search P95 330–366ms + PG 17–29ms）**均未达标**，生产 rerank 默认保持关闭。
5. **复现稳定性**：通过 monitor 页真实创建并轮询同 #89 配置的独立复跑 #104：nDCG **78.48%** vs 78.65%（-0.17pp，±1pp 内）、300/300、fallback=0；不计入官方 30 组统计。

**用户可见结论**：本次优化在**质量上达到优秀线**（BEIR nDCG 78.65%/Hit 91.00%/Recall 90.03%/MRR 75.63%/零命中 9.0%），**生产一致性通过 ≤2pp**（#97 vs #89 -0.38pp），**中文 v0 检索门禁指标 PASS**；但**延迟 SLO 未达标**（冷查询 792/612/1000ms、生产 rerank 700ms、纯检索 >200ms），**中文 v0 生产验收缺证据/越权/注入/多轮/人工项**，且中文 v2 dense 显著低于 v1 的原因未分离。因此最终建议：BEIR 配方 `#89`/`#97` 仅作为灰度候选；生产默认开关不变（dense/v1/top6/无 rerank）；先做延迟优化/分级与中文 v0 扩题补门禁，再谈默认开启。

## 1. 一页速览（结论先行）

| 验收维度 | 门槛 | 实测结果 | 判定 |
|---|---|---|---|
| BEIR 最低/目标/优秀线 | 优秀线 nDCG≥75%、Hit≥88%、Recall≥86%、MRR≥73%、零命中≤10% | #89：78.65%/91.00%/90.03%/75.63%/9.0% | **优秀线通过**；SOTA 线 MRR<76%、零命中>8% 未达 |
| 生产 vs 沙盒一致性 | nDCG 差 ≤2pp | #97 vs #89 -0.38pp（p=0.363 不显著）；#78 vs #75 -0.12pp p=0.892；#77 vs #73 -1.47pp p=0.029 | **通过**（#97/#78 不显著；#77 在门槛内但 ANN 差异显著） |
| 中文 v0 检索六项门禁 | Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、nDCG≥0.80、零命中≤2% | #98/#102/#103 六项全 PASS；#103 95.14%/Hit@3-10 100%/MRR 93.42%/零命中 0 | 六项检索指标 **PASS**；但 v0 证据/越权/注入/多轮/top20 人工评估未验收，**生产验收未通过** |
| 中文 v1/v2 对比 | — | #99 dense v2+标题 86.55% vs #98 dense v1 96.86%（-10.31pp p=0.001 显著）；#103 hybrid+rerank 95.14% 仍低于 #98 | **反例**：不能宣称 v2/标题提升中文检索 |
| 延迟 SLO（含外部 embedding） | P95 ≤500ms | 冷查询无 rerank 792ms（c1）/612ms（c5）；含 rerank 1000ms；#97 缓存热 700ms | **未达标** |
| 纯检索延迟 SLO | P95 ≤200ms | 冷查询 search P95 330–366ms + PG 17–29ms；#78 缓存热总 389ms | **未达标** |
| 运行成本 | 预算可观测 | 30 官方 run token 已归档：BEIR rerank #89 1.97M tokens/#45 2.96M/#97 1.95M；真实新嵌入索引 970,357 + 查询 844 tokens（#98 781 + #101 3 题 63）；#103 rerank 183,888 tokens；冷查询 146,899 rerank tokens | 已计量；生产预算/告警未建 |
| 复现稳定性 | 同 spec ≤1pp | #104 78.48% vs #89 78.65%（-0.17pp） | **通过** |
| 数据完整性 | 全 completed/模型统一/fallback=0/citation=1.0 | strict_audit 30/30 全绿；29 组配对；78 文件 SHA 校验通过；21 截图+2 录屏 | **通过** |

## 2. 检查点与判定口径

- BEIR 质量口径：300 题单 trial，doc 级按 `doc_id` 去重 top10；配对 Bootstrap 1000 次固定 seed；切片 multi_gold n=23 仅趋势；EvidenceRecall 由 v1 切分派生 gold_evidence；优秀线/目标线/最低线按优化方向 08；不得将 #89 vs #46（+0.16pp p=1.0）当提升。
- 生产一致性：生产目标 vs 沙盒同配置 nDCG 差 ≤2pp；同数据/同切分/同模型缓存向量/同 filter；“生产”指隔离评测租户 KB37/38 真实 Milvus+PG+授权 filter，不是真实线上多租户。
- 中文 v0 门禁：六项检索指标门槛（Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、nDCG@10≥0.80、零命中≤2%）；`citation_bounds_ok_rate=1.0`；越权泄露率=0、top20 检索失败率≤3%、EvidenceRecall≥90%、多轮/注入验收需另外数据集——本次无越权/注入/多轮切片与人工证据金标，故不能签收生产验收。
- 延迟 SLO：纯检索 P95≤200ms（不含 embedding/LLM 生成）；含外部 embedding P95≤500ms；官方 run 的 P95 为查询向量缓存热口径，冷查询基准用真实 API 无缓存探针；并发 1/5 各 30 条、含 rerank 20 条；探针只用于延迟，不用于质量指标。
- 复现：同 #89 spec 独立复跑 #104（monitor 页真实调用评测 API 创建并轮询）nDCG 差 ≤1pp；不计入官方 30 组统计。
- 完整性：`strict_audit.json` 全绿 + 归档 SHA + 媒体 SHA + 逐题证据链；任何未满足者不得用于最终结论。

## 3. 实际执行流程与证据

### 3.1 冷查询延迟基准流程与落点

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数/脚本） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | 本机 | `benchmark_cold_latency.py::main` | `.env`（同生产模型端点）；BEIR 问题前 30/40 条 + 唯一后缀 | 探针文本（强制不进缓存） | 内存 | 无 API 失败；本批 0 错误 |
| 2 | 本机→DashScope | `LlmClient.embed`（不包 `CachedEmbeddingClient`） | 探针文本 | 1024d 查询向量 + 实际网络延迟 | 仅内存（不写 SQLite 缓存） | 429/超时未出现 |
| 3 | 本机→Milvus/PG | `KnowledgeChunkStore(schema_version=2, collection=knowledge_base_chunks_v2)` + `KnowledgeBaseRepository` + `KnowledgeRetriever.retrieve`（owner=119, kb_ids=[38], top_k=10） | 查询向量 + options（hybrid、candidate_k=20、doc1、query off） | 分阶段 `trace_out.timings_ms`（embed/search_dense/search_bm25/pg/rerank/pack/total） | 内存 | BM25 失败回退 dense；本批无 |
| 4 | 本机→DashScope（含 rerank 场景） | `rerank_config_from_settings` + `build_reranker`（qwen3-rerank top50 timeout 3000ms concurrency 4） | 候选并集文本 | 排序 + rerank tokens（20 条共 146,899） | 内存 | 0 fallback/429 |
| 5 | 本机 | 汇总脚本 | 每调用行记录 | `cold_query_latency.json`（scenarios + rows） | `archive/cold_query_latency.json` | 失败中止 |

### 3.2 冷查询基准结果（`archive/cold_query_latency.json`）

| 场景（生产 KB38，真实 `text-embedding-v4` 无缓存） | n | embed P50/P95 | search(并发 dense/sparse) P50/P95 | PG P50/P95 | rerank P50/P95 | total P50/P95 | 对 ≤500ms |
|---|---:|---:|---:|---:|---:|---:|---|
| hybrid+title+doc1 无 rerank，并发1 | 30/30 | 149 / 403ms | 229 / 330ms | 16 / 24ms | 0 / 0 | **400 / 792ms** | 超 500ms |
| hybrid+title+doc1 无 rerank，并发5 | 30/30 | 159 / 328ms | 224 / 366ms | 20 / 23ms | 0 / 0 | **405 / 612ms** | 超 500ms |
| hybrid+title+doc1 + qwen3-rerank，并发1 | 20/20 | 191 / 264ms | 299 / 364ms | 16 / 29ms | 300 / 513ms | **781 / 1000ms** | 超 500ms |

- 场景均值/最大值：c1 无 rerank avg 439.4ms/max 804.5ms；c5 avg 481.4ms/max 614.0ms；含 rerank avg 802.5ms/max 1139.6ms。
- 并发 5 的 P95（612ms）低于并发 1（792ms）主要来自外部 embedding 网络抖动与样本量有限（每场景 30 条，单次样本最大值 804.5ms vs 614.0ms），不能外推为并发越高越快；需更长时间/更高并发压测。
- 全量逐调用行（探针 tag、query_chars、embed/search/pg/rerank/total、route_counts、rerank_tokens）见 JSON rows。

### 3.3 官方 run 与缓存热对照

| 场景 | P95 总检索 (ms) | 查询向量缓存 | 判定 |
|---|---:|---|---|
| #78 生产 v2 hybrid+doc1（无 rerank） | 389 | 是（300/300 缓存命中，embed token=0） | ≤500ms 通过（仅缓存热口径） |
| #97 生产 v2 hybrid+doc1+qwen3-rerank | 700 | 是（300/300 缓存命中，rerank P95 353ms） | 超 ≤500ms |
| 冷查询探针 c1（无 rerank） | 792 | 否（真实 API 逐条冷嵌入） | 超 ≤500ms |
| 冷查询探针 c5（无 rerank） | 612 | 否（真实 API 逐条冷嵌入） | 超 ≤500ms |
| 冷查询探针 c1（含 qwen3-rerank） | 1000 | 否（真实 API 逐条冷嵌入） | 超 ≤500ms |
| 纯检索目标（search+PG，无 embedding） | search P95 330–366 + PG 23–29 | — | 超 ≤200ms |

### 3.4 复现验证 #104（monitor 页真实创建/轮询）

- 配置：与官方 #89 相同（BEIR sandbox_baseline、hybrid+title、candidate_k=20、max_chunks_per_doc=1、query_rewrite_mode=rule、qwen3-rerank top_n=40 timeout 3000ms fail_open=true concurrency 4）。
- 过程：Playwright 无头 Chromium 打开本地 monitor 页 → 点击创建 → 评测 API 真实 POST `/runs` → 轮询进度至 300/300 completed（约 24s 内完成，视频连续记录）→ 报告页浏览；结果 #104 nDCG **78.48%**、300/300、fallback=0，与 #89 78.65% 差 **-0.17pp**（±1pp 内）。
- 证据：`screenshots/16`、`screenshots/17`、`videos/02`、`archive/exploration_runs_index.json`（#104 摘要，不计入官方 30 组）。

### 3.5 最终质量结果速查

- BEIR（300 题）：#89 78.65%/Hit 91.00%/Recall 90.03%/MRR 75.63%/零命中 27；#89 vs #75 Δ+5.07pp p=0.001；#89 vs #45 +0.85pp p=0.013；#89 vs #46 +0.16pp p=1.0 不显著；#97 78.27%/Hit 91.33%，#97 vs #89 -0.38pp p=0.363。
- 中文 v0（38 题）：#98 dense_v1 96.86%/Hit 100%/MRR 96.14%；#99 dense v2 86.55%（vs #98 -10.31pp p=0.001 显著）；#103 hybrid v2+doc1+rerank 95.14%/Hit@3–10 100%/MRR 93.42%。
- 成本：BEIR rerank #89 1,973,960 tokens/#97 1,948,362 tokens；中文真实新嵌入索引 970,357 + 查询 844 tokens；#103 rerank 183,888 tokens；冷查询基准 146,899 rerank tokens。

## 4. 失败案例与归因

1. **延迟 SLO 全线未达**：冷查询无 rerank P95 792ms（c1）/612ms（c5）、含 rerank 1000ms；#97 缓存热 700ms。分阶段归因：Milvus dense+sparse 并发 wall P95 330–366ms（并发两路，单路 wall 即 241–284ms）+ PG 17–29ms + 外部 embedding API P95 264–403ms + rerank P95 513ms；不是单一模型慢，而是“冷 embedding 网络 + 检索基线 + rerank”叠加。纯检索目标 ≤200ms 也因 Milvus 检索基线 330–366ms 未达。
2. **生产 rerank 默认不可开启（当前）**：即使查询向量缓存命中，Milvus+PG+rerank P95 700ms 已超 500ms；需按难度/置信度分级、缩候选/top_n、链路优化后再灰度。
3. **中文 v2 dense 显著下降**：#99 86.55% vs #98 96.86%（-10.31pp p=0.001）；chunks 1,467→4,816，标题/章节前缀重复、文本变长、38 题小样本；hybrid+doc1+rerank 回升到 95.14% 仍低于 dense v1；原因未分离，不能写入“v2 提升中文检索”。
4. **中文 v0 验收缺口**：无人工证据金标/越权攻击集/注入/多轮切片；六项检索门禁 PASS 仅代表 doc 级检索指标，无法证明证据忠实性、权限安全与生产 top20 失败率达标。
5. **最佳配置差异不显著与候选过深收益递减**：#89 vs #46 +0.16pp p=1.0（同候选输入）；k50/k100 rerank token 2.96M/5.92M 无额外 nDCG 收益；不能把微小波动当结论。
6. **并发样本有限**：冷查询每场景 30/20 条，c5 P95 低于 c1 为网络抖动/样本有限，未覆盖 >5 并发、多租户/HTTP 网关并发与长时压测。

## 5. 限制、反例与下一步

- 限制：单 trial（BEIR 300 题）/小样本（中文 38 题）；中文 v0 doc 级 gold、无证据金标/越权/注入/多轮；隔离评测租户（KB37/38、12,281 chunks）非真实多租户/大库；冷查询探针含唯一后缀，仅延迟口径；官方 run 延迟为查询向量缓存热；生产默认开关未变，v2 灰度 backfill/alias/shadow/线上遥测未实现。
- 反例/注意：不能以 BEIR #89 78.65% 或生产 #97 78.27% 宣称生产已上线/在线达标；不能以缓存热 P95 389ms/#97 700ms 代替含冷 embedding 的在线 P95；不能以中文 v0 六项 PASS 宣称生产验收通过或 v2 提升；不能以 c5< c1 宣称并发安全。
- 下一步优先级：① **SLO**：按难度/置信度分级 rerank（简单题跳过/低候选）、降低 Milvus 检索延迟（索引参数/AUTOINDEX 消融/集合规划/预过滤）、query embedding 缓存/批处理/并发限流、超时与降级开关；② **中文**：分离 v2 dense 下降原因并扩题到 100–300，补人工证据金标/越权/注入/多轮切片，重新签收门禁；③ **生产灰度**：v2 backfill/双读/shadow/alias 回滚/按租户开关与线上遥测；④ **压测**：真实 HTTP 入口、多租户、长时间多并发与预算/告警；⑤ **合规与方案**：外部 rerank API 数据出域评估、本地 cross-encoder/Contextual Retrieval PoC；⑥ 多 trial 稳定性与 `git_sha`。
- **后续优化路线与实验设计**：见 [优化方向/00-总览与优化路线图](../优化方向/00-总览与优化路线图.md) 及 01–06 分篇。

## 6. 与生产环境差异及影响

| 维度 | 本次验收实际 | 生产真实环境 | 影响 |
|---|---|---|---|
| 质量评测 | 离线 30 官方 run（BEIR 300 + 中文 v0 38）；隔离评测租户 | 真实业务 query 分布、多租户知识库、生成/安全策略 | 质量结论不外推；中文 v0 仅为探索集 |
| 延迟基准 | 本机直调真实 `LlmClient`+生产 `KnowledgeRetriever`（KB38）+可选 rerank；BEIR 问题+唯一后缀探针；并发 1/5 各 30 条 | 真实 HTTP 入口（JWT/网关/鉴权）、多租户并发、长时运行、网络波动 | 已暴露 SLO 不达标（P95 792/612/1000ms），真实环境未测但风险不低 |
| 缓存 | 官方 run 查询向量缓存命中；冷查询基准真实 API 无缓存；文档向量缓存/SQLite/ Milvus 已入库 | 在线查询多为新文本，缓存命中率有限；文档向量已存 Milvus | 在线延迟接近冷查询口径，不能只看官方缓存热 P95 |
| 权限/安全 | 生产目标授权 filter 前置；沙盒/中文无权限过滤；无越权攻击集/注入测试 | 多租户真实权限边界、prompt 注入/数据合规 | 越权 0/注入安全未验收，生产上线前必须补 |
| 配置与灰度 | eval_spec 显式开启 hybrid/title/v2/doc1/rerank；默认 dense/v1/无 rerank | 需 v2 backfill/alias/shadow/按租户开关/回滚 | 新能力未灰度、线上未生效 |
| 观测与运维 | 离线归档 SHA/证据链/报告页/录屏 | 线上 telemetry/告警/预算/回滚/值班 | 需补线上指标（request_id/分阶段耗时/fallback/空召回/引用一致性/成本） |
