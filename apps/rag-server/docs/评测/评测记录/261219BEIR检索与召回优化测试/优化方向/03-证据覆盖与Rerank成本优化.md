# 03 · 证据覆盖与 Rerank 成本/延迟优化

> 所属路线：[00 总览](./00-总览与优化路线图.md) ｜ 证据：[../评测分析/03-文档聚合与证据覆盖权衡分析.md](../评测分析/03-文档聚合与证据覆盖权衡分析.md)、[../评测分析/02-Rerank精排与候选池分析.md](../评测分析/02-Rerank精排与候选池分析.md)、[../评测分析/04-生产链路v2与延迟成本分析.md](../评测分析/04-生产链路v2与延迟成本分析.md)、[../archive/comparisons.json](../archive/comparisons.json)、[../archive/run_89_report.json](../archive/run_89_report.json)、[../archive/run_97_report.json](../archive/run_97_report.json)
> 代码落点：`packer.py`（去重/`max_chunks_per_doc`/相邻扩展/MMR/字符预算/citations）、`rerank.py`、`retriever.py`、`ingestion.py`/`repository.py`（父块/邻块/证据定位）

## 0. 先讲人话：为什么 doc1 分高但证据变少，rerank 为什么既贵又慢

当前最佳 `#89` 用 **`max_chunks_per_doc=1`（doc1）**：同一文档只保留排名最高的 1 个 chunk，结果是“文档覆盖好、标题排序好”，所以文档级 nDCG/Hit 高；但一个文档里其他相关证据块被 packer 丢弃，导致 **EvidenceRecall@10 从 doc0 的 81.87% 掉到 62.58%**。另一方面，rerank 是本轮最大质量收益（#89 vs #75 +5.07pp p=0.001），但它发出 `top_n=40` 个文档/查询，BEIR `#89` 平均 **6,580 rerank tokens/query**，冷查询 P95 513ms、生产 `#97` 缓存热 P95 700ms；继续堆 top_n 已经没有质量收益。下一轮要在**文档级指标、证据完整性、rerank 成本/延迟**三者间找可控的 Pareto，而不是二选一。

## 1. 本轮实测证据

### 1.1 文档聚合 vs 证据覆盖（BEIR，均 qwen3-rerank，k20/tn40 除标注外）

| 配置 | Run | nDCG@10 | Hit@10 | Recall@10 | MRR | EvRecall@10 | 零命中 | top10 不同文档数 | P95 | rerank tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| doc1（默认最优） | #89 | **78.65%** | **91.00%** | **90.03%** | **75.63%** | 62.58% | 27 | 9.99 | 422ms | 1,973,960 |
| doc2 | #95 | 78.09% | 89.33% | 88.20% | 75.45% | 77.41% | 32 | 7.44 | 397ms | 1,973,844 |
| doc0 | #94 | 77.39% | 88.33% | 86.87% | 75.04% | **81.87%** | 35 | 6.82 | 374ms | 1,974,076 |
| doc0（k20/tn20 对照） | #56 | 77.47% | 88.00% | 86.57% | 75.33% | 81.84% | 36 | 6.66 | 356ms | 1,209,341 |

- 文档聚合本身提升文档覆盖/排序：#74 hybrid_title 72.86% → #75 doc1 73.58%（+0.71pp，p=0.003；无 doc cap→doc1）；但 EvRecall 79.31%→60.85%（-18.47pp p=0.001）；#89 vs #94（doc0）nDCG 高 1.26pp、EvRecall 低 19.29pp；#89 vs #95（doc2）nDCG 高 0.56pp、EvRecall 低 14.83pp。
- 多金标：multi_gold n=23，#46 EvRecall 53.47% vs #56 68.37%；#89 仍低于 doc0/doc2，说明多证据题只留 1 块不够。
- `packing_enabled=false` 在 BEIR 官方 run 未开 budget（3000/4000 字符预算未测），因此 BEIR 的 doc cap 结论不含字符预算丢弃；真实 chat 入口会按预算打包，必须另做 budget 验证，不能让 citations 引用被丢弃块（当前单测+`citation_bounds_ok=1.0` 已覆盖基本约束）。
- 中文 v0 无证据金标，不能测 EvidenceRecall；当前中文 `#103` doc1+rerank nDCG 95.14%/Hit 100%，证据覆盖需扩题人工 span 才能评（见 04）。

### 1.2 Rerank 质量平台与成本

| 配置 | Run | nDCG@10 | rerank tokens/总 | tokens/query（估算） | 备注 |
|---|---:|---:|---:|---:|---|
| k20/tn40/doc1 qwen3 | #89 | 78.65% | 1,973,960 | 6,580 | 当前默认最优 |
| k20/tn50/doc1 qwen3 | #46 | 78.49% | 1,973,964 | 6,580 | 与 #89 同输入（并集≤40），p=1.0 |
| k20/tn20/doc0 qwen3 | #56 | 77.47% | 1,209,341 | 4,031 | token 约 -39%，nDCG -1.18pp；同时 doc0 改变 doc cap |
| k15/tn30/doc1 qwen3 | #90 | 77.98% | 1,485,442 | 4,951 | token -25%，nDCG -0.67pp |
| k50/tn50/doc1 qwen3 | #45 | 77.80% | 2,959,124 | 9,864 | token +50% vs #89，质量更低 |
| k20/tn50/doc1 gte | #96 | 76.06% | 2,167,659 | 7,226 | 比 qwen3 差 2.44pp（p=0.005） |
| k50/tn50/doc1 gte | #49 | 75.73% | 3,256,466 | 10,855 | 质量更低、token 更高 |
| 中文 hybrid+doc1+qwen3 tn50 | #103 | 95.14% | 183,888 | 4,839 | 38 题；Hit@3-10 100% |

> 说明：#56 与 #89 同时改了 doc0 与 tn20，不能把 1.18pp 全归因于 top_n；需要固定 doc cap 的 top_n 单因素实验（见 3.2）。#89 与 #46 的 tn40/tn50 在 k20 下输入相同，说明“再加大 top_n”无意义。

### 1.3 延迟关联（详见 [01](./01-延迟与SLO治理.md)）

- 冷查询含 rerank c1：rerank P50/P95 300/513ms，总 P95 1000ms；rerank 单阶段已经超过整个 ≤500ms 预算。
- 生产 #97 缓存热 P95 700ms（无 embedding 网络，Milvus+PG+rerank 仍超）；#78 无 rerank 缓存热 P95 389ms；质量收益（+4.82pp p=0.001）与延迟超 SLA 必须用选择性/压缩/本地模型/预算解决，不能直接默认开。

## 2. 优化方向总览

| 方向 | 目标 | 优先级 | 关键手段 |
|---|---|---|---|
| 证据感知打包 | 保持 doc1 文档级收益的同时提升 EvRecall（目标 ≥70%，不显著牺牲 nDCG） | **P1** | 文档内按需保留第 2/3 块、父块/相邻扩展、按问题类型/预算切换 doc cap、证据覆盖指标进入门禁 |
| Budget packing 验证 | 真实 chat 3000/4000 字符预算下 citations/覆盖率可控 | **P1** | 开启 packing 的独立消融；预算策略与 citations 对齐 |
| Rerank 成本-质量 Pareto | 在 nDCG 损失 ≤0.5pp 内降 ≥30% tokens/延迟，找到可用 top_n/输入裁剪 | **P1** | 固定 k/doc cap 扫 top_n、snippet 长短、候选截断、缓存/去重 |
| 选择性 rerank | 只对高收益/高不确定 query 调用 rerank | **P1** | 离线用现有无 rerank vs 有 rerank 逐题差模拟特征/阈值；灰度 A/B |
| 本地/轻量 rerank PoC | 解决跨网 P95 513ms/数据出域/成本 | **P2**（若 SLO/质量需要） | 本地 cross-encoder/轻量 model 同数据对照；保留 qwen3 作质量基线 |
| 成本/延迟治理 | 每次请求记录 rerank 调用、候选数、tokens、超时/fallback | **P1** | timeout deadline、配额/预算告警、缓存 key、审计日志脱敏 |

## 3. 具体方法

### 3.1 证据感知打包（P1，推荐先做）

**问题本质**：当前 `doc1` 是“每个文档至多 1 块”，在 rerank 后直接丢弃同文档其他块；但 BEIR 的 gold_evidence 是同一文档里的多个 chunk（v1 派生），且多证据/长答案任务需要跨块证据。简单 `doc0/1/2` 只能三选一（doc0 Ev 81.87%/nDCG 77.39，doc2 Ev 77.41%/78.09，doc1 Ev 62.58%/78.65），需要更细粒度策略。

**建议实现（保持兼容开关）**：

1. 在 `packer.py` 新增模式（例如 `packing_mode="evidence_aware"`，默认仍 `doc_cap` 以不改变现有行为）：
   - 第一轮按现有 top 排序取文档级主块（默认 doc1，保证多样性）；
   - 第二轮从同一文档/相邻 chunk 中按 rerank/fusion 分数补充 `extra_chunks_per_doc`（如最多 1–2 块），仅当：文档 rank 在前 N（如 top5）、chunk 分数高于阈值/与原块相关、字符/ token 预算足够；
   - 支持 parent-chunk/邻块窗口时，优先保留原块+相邻上下文（避免答案跨块）；但要记录 `parent_window`、`supporting_added` 与来源。
   - 输出 trace：`doc_cap_dropped`、`supporting_added`、`budget_dropped`、`kept_chunk_ids`、`citation_bounds_ok`；citations 仅可由 kept 生成（已有约束）。
2. **按问题类型/意图策略**（避免全场景单一 cap）：`multi_gold`/比较类/长答案/定义解释类可用 doc0 或 evidence-aware；简短事实查找/doc 覆盖优先用 doc1；目前 `multi_gold` BEIR n=23 太小，必须先扩题/人工标注再设默认；中文 v0 也需先扩题。
3. **评估口径**：主指标同时报告文档级（nDCG@10/Hit@10/Recall@10/MRR）+ 证据级（EvRecall@10/EvPrecision@10/full_recall@10）+ 平均不同文档数 + top10 去重后证据数 + tokens/延迟；必须使用**同一切分版本**的 gold_evidence（改切分需重派生，见 02/04）。
4. **目标建议**（下一轮退出标准，非本轮结果）：
   - 相对 #89 不显著降低文档级指标（例如 ΔnDCG ≥ -0.2pp 且 p>0.05 或显著不低于基线不可接受），EvRecall@10 由 62.58% 提升到 ≥70%（接近 doc2 的 77.41% 与 doc0 的 81.87%）；
   - `#89` 的 multi_gold 切片不明显变差（n=23 仅趋势，扩题后重验）；
   - P95 增量 ≤10–20ms、token 预算受控（见 3.2/3.3）。
5. **Budget packing 验证**：当前 BEIR `packing_enabled=false`；需新增独立 run：固定检索/rerank，开启 `packing_enabled=true`、3000/4000 字符预算，对比无预算；报告 `budget_dropped`、kept 数、doc/证据覆盖、citations 一致性与生成可用 token；确保丢弃发生在 citations 生成之前/之后符合设计（citations⊆kept）。
6. **相邻/父块扩展**：如果 ingestion 支持且存储允许，保存 chunk 的 `parent_chunk_id`/`doc_id+chunk_index` 邻接关系；检索命中 chunk 后可向上展开父块/相邻窗口，或作为额外 context 返回，而不是重新做一次检索；需注意长文档 token 预算和去重（与已有 `adjacent_expand` 参数区分命名与测试）。

### 3.2 Rerank 成本-质量 Pareto 实验（P1）

**步骤**：

1. **固定 doc cap（先 doc1 与 doc0 两会话）**，只扫 `top_n ∈ {10, 15, 20, 25, 30, 40}`，`candidate_k` 固定 20（并集≤40）；记录 nDCG@10/Hit/Recall/MRR/EvRecall/零命中、rerank tokens、P50/P95（沙盒延迟只能作参考，必须用生产同构或阶段基准补延迟）。
   - 目的：画清 `top_n` 的真实曲线；避免 #56 那种 doc cap 混杂；确定能否在 tn20–30 保留 ≥99% 质量同时降 25–50% token（待实测，不能预写承诺）。
2. **输入文本裁剪**：当前 `rerank.py` 对每个候选文档构造 `title+section+content` 最多 2000 字符；测试 snippet 上限 500/800/1200/2000 字符、是否只送最相关段/句子（例如 BM25/dense 命中句附近窗口）对质量/token/P95 的影响；缩短输入可同时降服务端 token 与网络耗时（需实测，且避免截掉答案句）。
3. **候选去重/聚合**：
   - rerank 前按 doc 聚合候选（当前是 chunk 候选并集），比较“chunk 级 rerank vs 文档级代表块 rerank + 文档内再排序”，看能否减少重复文档的 rerank token；注意 doc0/多证据场景可能受损，需单独评估。
   - 检查同一文档多 chunk 是否重复送入 rerank；如重复，先合并/截断，再 rerank。
4. **成本护栏**：设置 `max_rerank_tokens_per_query`/预估 token 上限（按候选数×长度估算），超限截断候选；在指标中记录 `rerank_candidates`、`rerank_input_chars`、`rerank_tokens`、`rerank_timeout/fallback`。

### 3.3 选择性 rerank 与超时/降级（P1）

- **离线模拟（先不新增真实调用成本）**：用已有 run 逐题结果（#74/#75 无 rerank vs #46/#89/#97 有 rerank；同题配对）提取可在线获得的特征：
  - 候选分数分布/置信度（top1-score、top1-top10 margin、entropy、dense 与 BM25 分歧、候选文档数）；
  - 查询类型/长度/是否有否定/多金标等；
  - 初步规则：对“候选排名很确定/单文档简单 fact”跳过 rerank；对“候选分歧/多证据/复杂 query”保留 rerank。
  - 用这些特征做规则或轻量分类器（需可解释、可回滚），在离线逐题数据上模拟：目标保留 ≥90–95% rerank 质量增益（或 nDCG 损失 ≤0.2pp 显著不差），同时减少 30–50% rerank 调用/tokens/P95；**先离线、再 shadow/灰度验证**，不直接上线。
- **Deadline 与超时**：
  - 当前 rerank `timeout_ms=3000` 远大于在线 500ms 总预算；在线按 `deadline_ms - elapsed_ms - reserve_ms` 动态计算 timeout（例如剩余预算 ≤300ms 时取消/降级），fail-open 回退融合序并记录 `degraded`/`fallback`；
  - 配额/权限类错误维持 fail-closed（不 fail-open），与现有熔断策略一致；429 重试需受 deadline 约束，不能重试放大延迟。
- **Rerank 缓存**：key = `query_hash + rerank_model + candidate_chunk_versions/content_hash + top_n + input_truncation_version`；TTL 短；chunk 版本/权限变化失效；缓存失败/降级不得缓存错误结果；仅缓存结果不存原文（或按合规要求脱敏）。

### 3.4 本地/轻量 rerank / 替代方案（P2，Go/No-Go）

- 若外部 DashScope 延迟/数据出域/成本无法满足 SLO，可在隔离环境做本地 cross-encoder/轻量 reranker 对照：
  - 固定同候选集（#89 候选），比较 `qwen3-rerank` vs 本地模型：nDCG/Hit/MRR/EvRecall、P50/P95、CPU/GPU 成本、部署复杂度、模型许可证/数据合规；
  - 只在质量不显著下降（建议 ΔnDCG ≥ -0.5pp 以内且不牺牲安全）且延迟/成本有明确优势时切换；保留远程 qwen3 作为回退/质量对照。
- 不建议用 LLM listwise 重排在线全量（成本/延迟更高），除非只对 top 小集合做离线研究。

### 3.5 用量与预算治理

- 每次请求/评测记录：rerank 模型、候选数、输入字符/tokens、输出排序、超时/fallback、成本估算；按租户/环境出日报与预算告警；对 expensive 配置（k50/tn50）禁止作为默认。
- 评测归档继续保留 token 分项与逐题 trace（当前 `run_*_report.json`/`results.jsonl` 已有）；新增成本-质量 Pareto 报告，给出推荐默认配置与回退配置。

## 4. 下一轮实验清单与验收

| ID | 实验 | 变量 | 主要指标 | 成功标准（建议） | 产出 |
|---|---|---|---|---|---|
| E1 | 证据感知打包 vs doc0/1/2 | evidence-aware 参数、父块/邻块、budget | nDCG/Hit/Recall/MRR、EvRecall/Precision/full_recall、不同文档数、tokens | 文档级不显著退化，EvRecall ≥70%（或明确 Pareto 改进）；citations 100% 一致 | 新 run + 对比 + 打包策略表 |
| E2 | Budget packing（3000/4000 字符） | packing on/off、budget | 同上 + budget_dropped、生成 token | citations⊆kept；预算下覆盖率与质量有明确边界 | 独立消融 |
| E3 | top_n × 输入裁剪 Pareto（固定 doc cap） | tn 10/15/20/25/30/40；snippet 500/800/1200/2000 | nDCG/Hit/EvRecall、rerank_tokens、P95 | 找到质量损失 ≤0.5pp 且 token/P95 显著下降的可选配置 | Pareto 报告 |
| E4 | 选择性 rerank 离线模拟 → 灰度 | 规则/特征阈值 | 保留质量增益比例、调用率、P95、fallback | 质量损失不显著且 P95 满足 SLO；否则不开启 | 模拟表 + 灰度方案 |
| E5 | 本地 rerank/cross-encoder PoC（可选） | qwen3 vs 本地模型 | 质量/延迟/成本/合规 | 显著优势且无安全/质量回退，Go/No-Go | PoC 报告 |
| E6 | 预算/deadline/缓存/降级 | timeout、缓存 TTL、fail-open | P95/P99、fallback、成本 | SLO 预算内且降级可观测 | 与 01 联合验收 |

## 5. 风险与边界

1. **doc0/1/2 单独指标不全面**：doc1 的文档级高不代表答案证据完整；不能以 nDCG 唯一指标决定打包；评估必须同时报告文档级与证据级，中文 v0 无证据金标前不能宣称中文证据覆盖已验收。
2. **证据金标与切分绑定**：gold_evidence 来自 v1 切分；改切分/v2 需重派生并做人工抽检（quote 定位、page/offset），否则 EvRecall 失真。
3. **selector 过拟合/误杀**：基于小样本/公开 BEIR 训练的特征选择器可能在其他数据失效或对难 query 误跳过 rerank；需保留安全兜底（低置信必 rerank），holdout 验证、灰度观察。
4. **成本优化不得损害证据覆盖**：降低 top_n 或截断输入可能丢掉答案句/证据块；必须同时看 EvRecall、零命中、多证据切片，发现退化即回退。
5. **数据出域/许可**：DashScope rerank 与本地模型切换需评估数据合规、模型许可、缓存不落敏感原文；生产默认保持可关闭。
6. **不改变默认直到门槛**：在 E1–E4 达标与 SLO 门禁前，生产默认保持无 rerank、doc cap 可按现有配置保守；不得把实验最佳值直接设默认。
