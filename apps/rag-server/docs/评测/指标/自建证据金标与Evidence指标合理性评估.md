# 自建证据金标与 Evidence 指标合理性评估

> 评估日期：2026-12-21 ｜ 评估对象：BEIR SciFact 自建 `gold_evidence`（v1/v2）与 `EvidenceRecall@10` / `EvidencePrecision@10`
> 数据与代码依据：`eval_datasets/beir-scifact/{cases.jsonl,corpus.jsonl,qrels.tsv}`；`tools/enrich_beir_v3.py`；[`261220BEIR检索与召回优化本地模型基准`](../评测记录/261220BEIR检索与召回优化本地模型基准/README.md) 的 `00-测试方案与场景确认/derive_gold_evidence_v2.py`、`gold_evidence_v2.json`、`archive/run_127_results.jsonl`、`archive/analysis_summary.json`、`archive/chunk_quality.json`、`archive/comparisons.json`；[`261219BEIR检索与召回优化测试`](../评测记录/261219BEIR检索与召回优化测试/README.md) 的 `archive/` 与 `评测分析/`。
> 适用范围：本文只评估证据级派生口径，不改变 BEIR 官方 doc 级 qrels / nDCG@10 / Hit@10 / Recall@10 的有效性；文中所有统计均为对上述已有数据文件的复算（2026-12-21）。

## 0. 先讲人话：这个指标到底在算什么

**我们原本想回答的问题**：检索返回的 top10 上下文里，有没有“回答该问题真正需要的证据”？

**现在实际算的东西**：
1. BEIR SciFact 官方只给了 **doc 级 qrels**（问题 → 哪些文档相关），没有提供“答案证据句”字段。
2. 数据集里的 `cases.jsonl.ground_truth.gold_evidence` 是项目自建的：`tools/enrich_beir_v3.py` 把每题 qrels 的每个 gold 文档按 `splitter-v1`（800/100 字符）切块，**把 gold 文档的每一个 chunk 都登记为一条“证据”**；`quote` 只是该 chunk 的**前 80 个字符**，并带上 v1 的 `chunk_index/context_id`（300 题共 863 条 = gold 文档的 863 个 v1 块）。
3. 261220 换 `splitter-v2` 后，`derive_gold_evidence_v2.py` 沿用这 863 条 quote，按 v2 切出的块重新做归一化子串匹配（863/863 匹配），生成不带块号的 quote-only 版本 `gold_evidence_v2.json`。
4. 运行时 `EvidenceRecall@10` = top10 返回块正文中命中这些 quote 的条数 / 该题已匹配证据条数；`EvidencePrecision@10` = top10 中命中至少一条 quote 的 context 数 / 10。

**所以一句话**：它度量的不是“有没有找到回答问题的证据句”，而是 **“top10 覆盖了多少个 gold 文档按当前切分派生出来的块/块前 80 字符 quote”**。它是一个**自建的 gold 文档块覆盖代理指标**，不是人工证据金标。

**结论先行（TL;DR）**：

| 问题 | 结论 | 评级/说明 |
|---|---|---|
| 这个 evidence 指标合理吗？ | **只部分合理**：作为同一套切分/同一批 gold 下的“gold 文档块覆盖代理/诊断指标”是可用的；作为“答案证据召回率”不合理 | 构念效度低（把 gold 文档全部块都当证据、quote 是截断前缀、与 doc cap/切分强耦合） |
| 是自建标准吗？ | **是**，且是**启发式自建**：不是 BEIR 官方 qrels，不是人工标注，也不是上游 SciFact evidence 标注 | qrels 官方；`gold_evidence` 由 `tools/enrich_beir_v3.py` / `derive_gold_evidence_v2.py` 生成 |
| 参考价值大吗？ | **中等偏低**：同切分内做 doc cap/packing/小块碎化的**回归诊断/护栏**有中等价值；用于跨切分、跨批次、对外验收、生成引用质量则价值很低或不可用 | 不能替代 nDCG@10/Hit@10/Recall@10/MRR |
| 准确吗？ | **计算上是确定、可复现的；作为“证据正确性”的测量不准确/未被验证** | 数字算得准 ≠ 测到的就是答案证据；没有人工标注校验，且存在结构性上限与机械错配 |
| 建议 | 保留为**二级诊断**并改名/加口径（如“自建派生 gold 块前缀覆盖率”）；主指标坚持 doc 级；下一轮用**原文句/span 级 gold + 人工校验 + 原文 offset 对齐**替换/补充 | 详见 §5 |

## 1. 指标定义与来源复盘（先把事实摆清楚）

### 1.1 官方 qrels vs 自建 gold_evidence

| 层级 | 来源/生成方式 | 性质 | 本批数据事实 |
|---|---|---|---|
| **doc 级 gold / qrels** | BEIR SciFact 官方 test qrels（`qrels.tsv`，grade=1） | **官方 benchmark 口径** | 300 题 / 339 行 / 283 个唯一 gold 文档；277 题单 gold、14 题 2 gold、4 题 3 gold、3 题 4 gold、2 题 5 gold；23 题 multi_gold |
| **v1 gold_evidence**（`cases.jsonl`，261219 使用） | `tools/enrich_beir_v3.py`：每题取 qrels gold 文档 → `split_text(text, SplitOptions(800,100))`（splitter-v1）→ **该文档每一个 v1 chunk 都登记一条**；`quote=chunk[:80]`，带 `chunk_index/context_id` | **自建派生、非官方/非人工标注**；绑定 v1 块号 | 863 条 = gold 文档按 v1 切出的全部 863 块；每条 quote 定长 80 字符；其中 339/863 条（39.3%）来自 `chunk_index=0`，318 条来自 chunk 1，126 条来自 chunk 2… |
| **v2 gold_evidence**（`gold_evidence_v2.json`，261220 使用） | `derive_gold_evidence_v2.py`：用 B0 `splitter-v2` 500/800/50 重建 5,746 块 → 把 v1 的 863 条 quote 归一化（空白压缩 + casefold）→ 在各块 `content` 做子串匹配；863/863 匹配；输出 `doc_id+quote`（不带块号），另存 `b0_matched_contexts` | **自建派生、非官方/非人工标注**；沿用 v1 的 quote 前缀 | 863 条 quote 命中 B0 的 **398 个唯一 v2 块**（平均每块含 2.17 条 quote：1 条 63 块、2 条 203 块、3 条 132 块）；平均 1.33 个 quote-bearing 块/题（max 9）；S1 因切分覆盖 857/863，S3 862/863 |

**关键事实**：上游 SciFact 本身有 claims/evidence 标注（见 `eval_datasets/beir-scifact/LICENSE-NOTICE.md`），但本项目导入 BEIR SciFact 时只用了 queries/qrels/corpus；`cases.jsonl` 的 `gold_evidence` 是后续用 `tools/enrich_beir_v3.py` 从 **doc 级 qrels + gold 文档正文切块** 启发式派生的，没有使用上游 evidence 标注，也没有人工挑句/审核。

### 1.2 运行时匹配与指标公式

- v1：`_match_evidence` 按 `doc_id` 必须相等，再按 `context_id` / `chunk_index` / `chunk_id` / `normalize(quote) ⊆ normalize(content)` 做 **OR 匹配**；因此 v1 的金标直接绑定 v1 块号。
- v2：金标只保留 `doc_id + quote`，没有块号，匹配靠 `normalize(quote) ⊆ normalize(returned context.content)`（仍要求同一 `doc_id`）；**分母固定为该题 863 条中的对应证据条数**（本批所有正式 run 的逐题 `evidence_gold_count` 合计均为 863）。
- `EvidenceRecall@10`（逐题）= 命中的 gold_evidence 条数 / 该题 gold_evidence 总条数；run 级 = 300 题宏平均。
- `EvidencePrecision@10`（逐题）= 前 10 个返回 context 中“至少命中一条 quote”的数量 / 10；run 级 = 300 题宏平均。

### 1.3 实测数据揭示的“它实际上是什么”

| 事实/统计 | 数值 | 含义 |
|---|---:|---|
| B0 的 `EvidenceRecall@10` | 79.61% | 看起来像“证据召回率” |
| B0 的 `Hit@10`（doc 级命中） | 90.33% | 文档级命中率 |
| B0 命中题（`Hit@10=true`，271 题）的条件平均 EvRecall | **88.13%** | 只要 top10 命中 gold doc，证据命中平均 88.13% |
| B0 未命中题（29 题）的 EvRecall | **0.00%** | 未命中 gold doc 时 quote 不可能匹配（匹配要求同一 doc_id） |
| 恒等式（B0） | 79.61% ≈ 90.33% × 88.13% | **EvRecall = doc Hit@10 × 命中题内的块/quote 覆盖率**；它不是独立的“答案证据”指标，而是“doc 命中 × 候选块覆盖”的乘积 |
| B0 命中题中 EvRecall<1 的题数 | **57/271（21.0%）** | 即使 gold doc 已在 top10，仍有 21% 的题没有覆盖全部派生证据块（主要是 doc cap1 丢弃同文档其他块/引用块） |
| B0 的 `EvidencePrecision@10` | **9.87%** | 几乎等于“top10 中命中 gold quote 的 context 数/10”；只有 gold doc 上下文才能匹配，非 gold 文档永远不算命中；14 组范围 6.53%–11.53%，不是常规意义上的“证据精确率” |
| 14 组中 EvRecall 最高的组 | R4 88.39% / R5 88.12% | 但它们 nDCG@10 仅 77.30%（vs B0 77.10%，+0.20pp p=.678 不显著） |
| 14 组中 nDCG@10 最高的组 | Q2 78.04%（+0.94pp p=.118 不显著） | Q2 的 EvRecall 仅 79.77% vs B0 79.61%（+0.16pp p=.916） |
| 14 组中 EvRecall 与 nDCG@10 的总体 Pearson / Spearman | 0.808 / 0.688 | 看似正相关，但主要由 C1/C2/S1 三个大幅退化组拉动 |
| 去掉 C1/C2/S1 后 EvRecall vs nDCG@10 | Pearson **-0.132** / Spearman 0.436 | 在接近正常水平的配置间，EvRecall 几乎不追踪 nDCG 排序质量；只追踪“同文档块保留量/证据覆盖” |
| 去掉 C1/C2 后 EvRecall vs nDCG@10 | Pearson 0.187 / Spearman 0.503 | 同上（n=12 探索性，不能当正式统计） |
| B0 的宏平均 vs 微平均（按 863 条加权） | 宏 79.61% / 微 **74.51%** | 长文档/多证据题（如 20 条证据的 case 971）召回更低，被宏平均“拉平”；指标定义方式会显著改变读数（R4 88.39/87.37、S1 64.21/56.43、C1 62.97/53.65） |

> 结论：**它和 doc 级命中、doc cap、切分粒度高度耦合**；单独看 EvRecall 数值容易误读成“证据准确率”。比如 B0 `Hit@10=90.33%` 但 EvRecall 79.61%，差的 10.72pp 不是“找不到证据”，主要是“doc 命中后，同文档其他块/派生 quote 没进 top10”。

## 2. 合理性分析（按评估维度逐项判定）

### 2.1 构念效度（它测的是不是“答案证据”）——低

1. **把 gold 文档的全部块都当证据，而不是“回答该问题所需的最小证据句”**：
   - 863 条 gold_evidence 是 300 题 gold 文档按 v1 切出的**全部 863 个块**；其中 39.3% 来自 chunk_index=0（通常是摘要开头/背景），不是人工判断的答案证据。
   - 例如 case 1 问题为 `0-dimensional biomaterials show inductive properties.`，其唯一 gold_evidence quote 为 `Nanotechnologies are emerging platforms that could be useful in measuring, under`——这是 80 字符处被截断的摘要开头片段，文本上更像背景/泛述，是否直接支持该 claim 需要人工判断；它说明“gold_evidence”不等于“答案证据句”。
   - 即使某个块只含背景/方法而非答案，只要它是 gold 文档的块且 quote 命中，也算 EvidenceRecall 命中；反过来，答案证据如果跨块/在另一个块或被 doc cap 丢弃，就不算命中。
2. **quote 是机械截断的前缀，不是证据 span**：
   - 863 条 quote 长度全部恰好 80 字符；**仅 14/863（1.6%）以句末标点 `.?!` 结尾**；723 条（83.8%）以字母/数字结尾（大量截断在单词/句子中间，如 `under`、`self-rene`、`olde`）；116 条以空格结尾。
   - 常见开头词：`The`(36)、`BACKGROUND`(34)、`of`(34)、`CONTEXT`(26)、`OBJECTIVE`(22)、`in`(20)… 大量是结构化摘要小标题或句中片段；没有人工语义校验。
   - 因此 quote 的语义完整性/答案性低；它本质是“块身份指纹”，不是“证据单元”。
3. **结构性天花板：doc cap 与切分让 100% 在数学上不可达**：
   - 按 B0 v2 块 + B0 `max_chunks_per_doc=1`，即使排序完美、每题都选最优的 top10 块，300 题的理论 EvRecall 上限均值也只有 **95.27%**（不是 100%）：**49/300 题上限 <100%**（33 题上限 75%、7 题 60%、3 题 92%、2 题 43%、2 题 30%…），最低仅 30%。
   - 原因：B0 doc cap1 每文档只留 1 块；若一道题只有 1 个 gold 文档、该文档在 v2 中有多个 quote-bearing 块（例如 4 个块），最多只能返回 1 块，EvRecall 结构性封顶 25%。无 doc cap 理论 oracle 为 100%（每题 quote-bearing 块最多 9 个，≤top10）。
   - 典型例子：case 129/130 有 10 条 evidence、1 个 gold 文档、4 个 v2 块 → doc1 理论天花板 30%（实际 B0 也是 30%，Hit@10=true）；case 971 有 20 条 evidence、4 个文档、9 个块 → 天花板 60%、实际 55%、Hit@10=true；case 384 有 7 条 evidence、1 个文档、3 个块 → 天花板 42.9%、实际 14.3%、Hit@10=true。
   - 这证明 EvRecall 同时被 **切分粒度、块合并关系、doc cap** 机械决定，不能单独归因于“证据检索能力”。
4. **与 nDCG 的方向错位**：
   - R4/R5 放开 doc cap：EvRecall +8.78/+8.51pp（p=.001），但 nDCG 仅 +0.20pp（p=.678 不显著）、distinct_docs 10→9.42/9.44；它奖励“同文档多回块”，并不代表答案证据更准。
   - S2 大块：EvRecall +6.24pp（p=.001），但 Recall@10 -2.11pp（p=.030）、nDCG -0.97pp（p=.093）；因为 v2 把更多旧 quote 合并进更大的块，EvRecall 变高，但文档级召回变差。
   - Q2 LLM 改写：nDCG +0.94pp（不显著），EvRecall 仅 +0.16pp；说明“排序/语义匹配变好”与“派生的块覆盖”没有稳定同步关系。

### 2.2 内容效度与匹配准确性——部分准确、整体偏低

| 检查项 | 实测结果 | 对准确性的影响 |
|---|---|---|
| 跨文档误匹配风险 | 863 条 quote 在 corpus 全文中出现于 **0 个以上文档**（每条只出现在 1 个文档）；匹配还强制同 `doc_id` | **匹配精确性/特异性高**：基本不会把别的文档误判成 gold 证据 |
| v2 多块重复匹配 | 归一化 quote 中仅 **2 条**在 B0 命中多个 v2 块；同题内重复归一化 quote **0 条** | 匹配歧义小；不是主要误差来源 |
| 跨题重复 quote | 863 条中归一化后仅 **717 个唯一 quote**；**120 个 quote 在多个不同 case 重复出现**（多出 146 条） | 不同 case 共享同一文档/quote（45 个 gold 文档被复用于 >1 题，最多 4 题）；题目间不独立，宏平均会重复计权，有效证据独立性弱 |
| 切分导致的不可匹配 quote | S1 覆盖 857/863（6 条 quote 在任何 S1 块中都不存在）、S3 862/863（1 条）；B0/S2/S4 863/863 | 这些 quote 在对应配置下**必然 miss**（分母仍 863），构成机械性假阴性；跨切分配置比较会被污染 |
| 截断/跨块导致匹配脆弱 | quote 都是 80 字符前缀；如果证据句跨越块边界、或返回块包含同一事实但不同措辞/不包含这 80 字符前缀，就不算命中；quote 需要精确子串（仅空白/大小写归一） | 对“真实证据”存在假阴性；对“同文档所有块”又过于宽松（假阳性/构念漂移） |
| 匹配语义正确性 | 没有任何人工/LLM 校验 quote 是否真的支持问题；`EvidencePrecision@10` 只有 6.53–11.53%，因为只有 gold 文档才可能命中 | 指标数值不能解释为“证据正确率/精确率”；它没有 precision 的判别力 |
| 算术可复现性 | `verify_data.py` 校验 14 run 各 300 行并重算 run 级均值与 report/summary 0 处超容差差异；本次另用独立脚本从官方 `qrels.tsv` + 归档 `retrievedContexts` 重算 doc 级 8 项指标，14 run×300 题逐题 0 不符（未用第三方 IR 库交叉）；确定性字符串匹配、脚本/哈希齐全 | **算术上准确、可复现**；但“算得准”不等于“构念测对了” |

### 2.3 区分度与敏感性——对“文档块被保留/丢弃”很敏感，对“排序/答案质量”不敏感

| 组 | 配置变更 | nDCG@10（vs B0） | EvRecall@10（vs B0） | 命中题内 EvRecall | 说明了什么 |
|---|---|---:|---:|---:|---|
| B0 | 基线 doc1 | 77.10% | 79.61% | 88.13% | 基线 |
| R4 | doc cap=0 | 77.30%（+0.20pp p=.678） | 88.39%（**+8.78pp p=.001**） | 97.48% | EvRecall 大涨，主要因为同文档多块不再丢；nDCG 无显著变化 |
| R5 | doc cap=2 | 77.30%（+0.20pp p=.678） | 88.12%（**+8.51pp p=.001**） | 97.19% | 同上，doc2 近似 |
| S1 | 小块 300/500/30 | 76.59%（-0.51pp p=.391） | 64.21%（**-15.40pp p=.001**） | 71.60% | 小块让证据 quote 分散+doc cap1 排挤；EvRecall 敏感，但主要是切分/打包效应 |
| S2 | 大块 700/1200/80 | 76.13%（-0.97pp p=.093） | 85.85%（**+6.24pp p=.001**） | 96.82% | 大块合并更多旧 quote，EvRecall 上升，但 Recall@10 显著下降（-2.11pp p=.030） |
| C1/C2 | packing 3000/2000 | 69.08%/64.51%（**-8.02/-12.59pp p=.001**） | 62.97%/56.28%（**-16.63/-23.33pp p=.001**） | 83.96%/83.17% | 预算截断丢块，EvRecall 也跟着掉；说明它能发现 F-PACK，但也放大了 doc cap/打包对块数的影响 |
| Q2 | LLM 改写 | 78.04%（+0.94pp p=.118） | 79.77%（+0.16pp p=.916） | 87.34% | 排序略好但 EvRecall 几乎不动；不适合评估改写/排序质量 |
| R1 | k50/tn50 | 77.49%（+0.39pp p=.418） | 80.27%（+0.67pp p=.69） | 88.21% | 候选扩大但排序未显著变好，EvRecall 也基本不动 |

**小结**：它像一把“块保留量/同文档覆盖”的探针：能清楚反映 doc cap、budget packing、小块切散造成的**证据块丢失**；但它不区分“保留了正确块的答案证据”与“保留了 gold 文档的普通块”，因此不能拿它的高低论证检索排序更好或答案更准确。

### 2.4 可靠性、样本独立性与可比性

- **可复现性高**：固定数据/固定代码/固定切分下，quote 匹配是确定性的；14 个正式 run 的 `verify_data.py` run 级均值重算 0 处不一致，`gold_evidence_v2.json` SHA256 固定；doc 级 8 项指标本次亦用独立脚本从官方 qrels + 归档 top10 重算 0 不符。
- **样本独立性问题（影响统计解释）**：
  - 300 题中 277 题只有 1 个 gold 文档；23 题 multi_gold；
  - 339 条 qrels 行只涉及 283 个唯一 gold 文档，45 个文档被多个问题复用（最多 4 题）；863 条 quote 归一化后只有 717 个唯一 quote，120 个 quote 跨 case 重复；p 值/Bootstrap 把 300 题当独立样本，证据级重复会高估有效样本量；
  - 单 trial，300 题；EvRecall 的切片/长文档加权不稳（宏 79.61% vs 微 74.51%），没有报告人工标注一致性。
- **可比性差**：
  - **v1 vs v2 不可比**：v1 是“每个 v1 块一条证据”（1 quote/块，doc1 每文档最多 1 块 → 机械上限极低）；v2 把多条 v1 quote 合并进同一 v2 块（2.17 quotes/块），doc cap 影响变小；261219 的 #89 doc1 EvRecall 62.58%（v1）与本轮 B0 doc1 79.61%（v2）不能解释为“切分/模型让证据召回 +17pp”。
  - **跨切分不可直接比**：S1/S2/S3 改变了 quote 合并关系与覆盖（S1 857/863、S3 862/863），且每块的 quote 数不同；B0 的 doc1 oracle 天花板 95.27%，不同切分的天花板不同（S1 小块更碎/更少 quote 合并），EvRecall 差异混杂了“天花板变化”。
  - **跨批次不可比**：261219/261220 同时换 embedding、rerank、切分、document cap/query 模式（即使都是 v2 gold，也不是同一候选生成过程）；不能把 EvRecall 差值做单因归因。
  - **仅同切分、同 gold、同 doc cap、同数据/同任务下的配对比较有意义**；且要披露 quote 覆盖/上限。

### 2.5 维度评分汇总（工程判断，非统计量）

| 维度 | 评分（1–5） | 判断 |
|---|---:|---|
| 构念效度（是否测“答案证据”） | **1.5** | 低：全部 gold 块都算证据，quote 只是 80 字符截断前缀，不等于答案证据 |
| 内容效度/匹配准确性 | **2.5** | 低到中：精确匹配特异性高（0 跨文档误匹配、歧义极少），但语义覆盖/截断/切分边界和“全块即证据”导致构念偏差；precision 定义无判别力 |
| 区分度/敏感性（工程消融） | **3.5** | 对 doc cap/packing/小块丢块敏感，可用于发现 F-PACK；对排序/改写/nDCG 改善不敏感 |
| 算术可复现性 | **5.0** | 确定公式、固定数据/哈希、重算 0 不符 |
| 跨切分/跨批/对外可比性 | **1.0** | 低：v1/v2 不可比；切分改变 quote 合并与覆盖；非官方/非人工标准 |
| 作为验收/对外宣称指标 | **1.0** | 不可作为官方证据金标、生产验收、答案质量或 citation 正确率依据 |
| **综合：作为证据指标** | **2.0** | **部分合理但不合格**：更像派生块覆盖率 proxy |
| **综合：作为内部块覆盖诊断** | **3.5** | **有条件的参考价值**：同配置消融/回归护栏可用，需配 doc 级指标和上限说明 |

## 3. 准确吗？关键量化证据与反例

### 3.1 金标本身的结构性事实（均可复核）

| 指标 | 数值 | 解释 |
|---|---:|---|
| 证据条目总数/题均/中位数/最大 | 863 / 2.88 / 2 / 20 | 5 题 >10 条（20×1、12×3、11×1）；题内分母差异大 |
| gold 文档分布 | 277 题 1 文档；23 题 multi-gold（2:14、3:4、4:3、5:2） | 以单 gold 文档为主；evidence 本质是单文档块覆盖 |
| 唯一 gold 文档 / 复用文档 | 283 / 45（最多 4 题） | 跨题共享文档/quote，存在相关性 |
| quote 长度/完整句比例 | 全部 80 字符；仅 **14/863（1.6%）** 以句末标点结尾；723（83.8%）以字母数字结尾（多为截断） | 不是完整证据句，是块前缀指纹 |
| 归一化唯一 quote | 717 / 863（146 条重复，120 个 quote 跨题重复；同题内 0 重复） | 跨题重复会降低统计独立性 |
| v1 全部 gold 块 = 863 | 核对 863/863 条 v1 quote 均等于对应 v1 块前 80 字符；v1 证据=gold 文档全部 863 块 | 这是“全部块即证据”的直接证据 |
| 跨文档 quote 出现数 | **0** 条 quote 出现在 >1 个 corpus 文档 | 匹配特异性高，不会跨文档误报（仍强制 doc_id 相等） |
| v2 B0 匹配块/每块 quote 数 | 398 个唯一块；1 quote 63 块、2 quotes 203 块、3 quotes 132 块（均值 2.17）；仅 2 条 quote 匹配 >1 块 | v2 把多个旧块合并；v1/v2 不可横比 |
| B0 doc1 理论天花板 | 平均 **95.27%**；49/300 题 <100%（最低 30%） | 即使完美排序也无法 100%；doc cap1 结构性封顶；oracle 无 cap=100% |
| B0 实际 vs 天花板 | B0 79.61%；233/300 题实际=doc1 天花板；57/271 命中题 <1 | 实际 EvRecall 受“doc 命中 + 块覆盖 + 天花板”共同决定 |
| macro vs micro（B0） | 79.61% vs **74.51%** | 多证据长题被宏平均弱化；两种定义结论不同 |
| S1/S3 quote 覆盖 | S1 857/863（99.30%）；S3 862/863（99.88%） | 切分改变 quote 是否存在；跨配置比较会引入机械 miss |

### 3.2 代表性反例（逐题证据链，来自已有归档）

| case | 问题/配置 | 事实 | 说明 |
|---|---|---|---|
| 1 | 单 gold 文档 31715818，1 条证据 | quote=`Nanotechnologies are emerging platforms that could be useful in measuring, under`（80 字符处截断，V1/v2 均匹配到块 0） | 这更像摘要开头/背景，不一定是回答该 claim 的证据句；“gold 文档块前缀”≠“答案证据” |
| 100 | 单 gold 文档 4381486，3 条 v1 证据 | v1 是 3 个块（quote 分别为 `Stem cells are proposed...`、`which can be highly purified...`、`cannot be identified...`）；v2 B0 三条 quote **都合并命中同一个块 `4381486#0`** | v2 的块合并让 doc1 也能同时命中 3 条；v1 doc1 不可能做到；证明 v1/v2 EvRecall 不可横比 |
| 129 / 130 | 1 gold 文档，10 条 evidence，4 个 v2 quote-bearing 块 | doc1 理论上限仅 **30%**；B0 实际 30%、Hit@10=true | 文档已命中 top10 却只有 30% EvRecall，因为 doc cap1 只能返回 1 个块；指标在惩罚 doc cap，不是惩罚“没找到证据” |
| 971 | 4 个 gold 文档，20 条 evidence，9 个 v2 块 | doc1 理论上限 **60%**；B0 实际 55%、Hit@10=true | 最长证据题被结构性稀释；宏平均/微平均都会受影响 |
| 384 | 1 gold 文档，7 条 evidence，3 个 v2 块 | 理论上限 42.9%；B0 实际 **14.3%**、Hit@10=true | 即使 gold doc 已命中，块内排序/只取 1 块导致 EvRecall 极低；回答可能是对的但指标差 |
| 502 | 1 gold 文档，5 条 evidence，2 个 v2 块 | 理论上限 60%；B0 实际 0、Hit@10=false | 未命中 gold doc 时 EvRecall 必为 0（条件于 doc 命中）；EvRecall 混合了 doc 级召回与块覆盖两层 |

> 归档依据：`gold_evidence_v2.json` 的 `cases`/`b0_matched_contexts`、`archive/run_127_results.jsonl` 逐题 `retrieval_metrics.evidence_recall`、`eval_datasets/beir-scifact/cases.jsonl`。

### 3.3 “准确”的两层含义，必须分开说

1. **算术准确**：在给定自建 gold 与匹配规则下，数值计算是确定的、可复算的（`verify_data.py` 对 14 run 的 run 级均值重算 0 不符；本次另用独立脚本从官方 qrels + 归档 top10 重算 doc 级 8 项指标 14×300 题逐题 0 不符；匹配规则/哈希/脚本都在仓库），没有发现计算口径错。**注意**：官方 BEIR SciFact 只提供 doc 级 qrels（不是答案文本/证据句）；`nDCG@10` 是官方主指标，其余 A 级指标是标准 IR 公式在官方 qrels 上的派生；B/C 级指标没有官方标准答案，见 §2/§4。
2. **测量准确（构念/标准准确）**：没有达到“证据正确性/答案证据召回”的标准——没有人工证据 span 金标、没有人工复核 quote 是否支持问题、没有回答/引用验证；把全部 gold 文档块当证据会系统性高估/错估“证据覆盖”，quote 前缀截断和切分边界会造成漏判，doc cap/切分/块合并会结构性改变上限。因此**不能比较不同配置的“证据准确性”，只能在同一配置内做“派生块覆盖是否下降”的工程诊断**。

## 4. 参考价值：在哪些场景能用、哪些不能用

| 使用场景 | 参考价值 | 建议/理由 |
|---|---|---|
| 同一套切分、同一批 gold 下，观察 doc cap（R4/R5）、budget packing（C1/C2）、小块切散（S1）是否把 gold 文档的证据块/quote 丢掉 | **中等偏高（诊断）** | 可作为二级护栏/回归监控：它确实能发现“块被 doc cap/预算/切分边界丢掉”；需同时看 doc 级 nDCG/Hit/Recall、F-PACK 归因和 quote 覆盖率；不能单独宣布“证据召回提升/下降” |
| 评估 rerank/检索排序/query 改写是否让 top10 更准（Q1/Q2/R1/R3） | **低（辅助）** | Q2 nDCG +0.94pp 但 Ev +0.16pp；它不测排序质量；应以 nDCG/Hit/Recall/MRR 为主 |
| 比较不同切分配置（S1 vs S2 vs B0…） | **低/需严格控制** | 不同切分改变 quote 合并、quote 覆盖与 doc1 天花板（S1 857/863、S3 862/863；B0 天花板 95.27%）；只能同 gold 同一 quote 口径下看方向，严禁拿绝对 EvRecall 排名；本批 S1/S2 的主要差异应结合 Recall@10、F-PACK、quote 覆盖解释 |
| 跨批次/换模型对比（261219 vs 261220） | **不可用** | v1/v2 证据金标不同（块号 vs quote-only；1 quote/v1 块 vs 2.17 quotes/v2 块；v1 doc1 #89 62.58% vs v2 B0 79.61% 不可直接比），且同时换 embedding/rerank/切分；跨批只比较 doc 级配对 |
| 对外汇报、官方 benchmark、生产验收、模型选型主指标 | **不可用/低** | 不是 BEIR 官方指标、不是人工证据、不是答案准确性；`EvidencePrecision@10` 只有 ~10%，无判别力；生产验收应使用人工证据金标/人工审阅/答案与引用评测 |
| 生成阶段的 citation/忠实性质量 | **不可用** | 本批 retrieval-only 无生成/裁判；即使有，quote 仅说明块含前缀，不证明答案被正确引用/支持 |
| 作为下一轮“真正证据指标”的临时替代 | **低到中（仅回归参考）** | 可保留为 `derived_gold_chunk_prefix_coverage` 二级诊断，明确标注自建派生，不参与主结论/验收签收 |

**对 261220 结论的具体影响**：
- R4/R5 的“EvRecall +8.78/+8.51pp”应改写为“**自建派生 gold 块/quote 覆盖率提升**”，不能写成“答案证据准确率提升 +8.8pp”；其真实机制是 doc cap=0/2 保留同文档更多块（命中题内 Ev 从 88.13%→97.48%/97.19%），nDCG 无显著变化。
- S1 的 EvRecall -15.40pp 是“小块切碎 + doc cap1 排挤 + 6 条 quote 不可匹配”的共同结果，不能简单说“证据能力下降 15.4pp”；S2 的 EvRecall +6.24pp 也不是“证据更准”，它同时伴随 Recall@10 -2.11pp。
- 261219 与 261220 的绝对 EvRecall 不应出现在“v2 提升证据召回”的结论里。

## 5. 改进建议（从“可立即做”到“需要投入”）

### P0（当前报告立即执行：不改数据，先改口径与呈现）

1. **改名/加限定词**：所有报告/图表把 `EvidenceRecall@10` 标注为“**自建派生 gold 块前缀覆盖率@10**（`derived_gold_chunk_prefix_coverage@10`）”，`EvidencePrecision@10` 标注为“**命中 gold quote 的 context 比例@10**”，避免被读成人工证据准确率/精确率。
2. **报告必带约束指标**：
   - gold 来源/版本/覆盖率（如 `gold_evidence_v2.json`、863/863、S1 857/863、S3 862/863）；
   - 当前配置的**理论上限**（如 B0 doc1 oracle 95.27%）与条件 `EvRecall | Hit@10=true`（B0 88.13%）；
   - 宏平均与按证据条数加权微平均（B0 79.61% vs 74.51%）；
   - 每组 `evidence_gold_count` 分布/长尾题（如 case 129/130/971）。
3. **降级为二级诊断**：主结论/验收只用 doc 级 nDCG@10（主）+ Hit@10/Recall@10/MRR + 延迟/成本；evidence 只做 F-PACK/切分/打包机制诊断；不跨切分/跨批做 EvRecall 绝对比较。
4. **不要把 quote 当答案证据**：引用示例时说明 quote=块前 80 字符，引用前需人工核对正文；不要用 `EvPrecision@10` 作为“证据精确率”指标。

### P1（下一轮：建立可称为“证据金标”的数据）

1. **使用完整句/证据 span，而非 80 字符块前缀**：
   - 如果可取得上游 SciFact 的 evidence/rationale 标注（`claims_*.jsonl` 的 evidence doc/sentences；许可证见 LICENSE-NOTICE，CC-BY-4.0），先验证其 claim id 与 BEIR 300 题 `source_query_id` 的映射，再直接用**原始证据句/span**做金标；这是最省力的外部权威方案（待验证/需单独版本）。
   - 否则人工构建 evidence 金标：对 BEIR 300 题逐题标注“回答该 claim 的最小证据句/span + 是否充分 + doc_id + 原文起止 offset”；至少先做 50–100 题双人标注+仲裁，报告一致性（Cohen's κ）。
2. **用原文 character offset 锚定证据，实现切分无关**：
   - 金标记录 `doc_id + char_start + char_end + span_text`，不依赖 v1/v2 块号；切分/检索返回 chunk 时同时记录它在原文中的 `source_start/source_end`（需在 splitter/chunk 元数据里增加）；匹配时按区间覆盖/包含判定。这样切分改变 chunk 边界不会让 quote 丢失，也能用于跨切分对比。
3. **拆分两个不同指标**：
   - `gold_chunk_coverage@k`（保留现有派生指标，仅作块保留诊断，明确带“derived”）；
   - `gold_evidence_span_recall@k`（真正证据句/span 召回，需人工/权威标注）；
   - 用 `gold_context_ratio@k` 替代 `EvidencePrecision@k`（或定义标准 precision 并明确非 gold context 的惩罚）；另加 `answer_citation_precision`（有生成时按引用核对）。
4. **改进统计口径**：每题证据条目去重/按 span 粒度；支持多 gold 多 span；报告 macro/micro、按证据数分层、按 case 100 个无答案/负例题；对 45 个复用文档/重复 quote 做按文档聚类或题级加权，避免把 300 题当完全独立。

### P2（验证与治理）

1. **人工审计当前派生指标**：抽 100 题检查“quote 是否含答案、gold 块是否必要、top10 命中是否真支持回答”；算人工准确率/漏判率；把当前派生指标与人工证据 recall 做相关/一致性校验（如果相关性低，进一步证明它只能作块覆盖 proxy）。
2. **版本化**：若升级 evidence 金标，必须新版本号+新 SHA256+新数据集/派生文件说明，不覆盖旧 `gold_evidence_v2.json`，旧结论标注口径版本，必要时重跑 261219/261220 的核心 run 对照。
3. **验收不混用**：BEIR 对外只报官方 doc 级指标；证据/引用/生成质量另设人工评测或专门协议，不把派生 quote 覆盖率写进官方模型/生产验收结论。

## 6. 最终回答：合理吗、参考价值大吗、准确吗

1. **这个 evidence 指标是否合理？**
   **部分合理，但不是合格的“证据金标指标”。** 作为“同一套切分下，top10 是否保留了 gold 文档的块/quote”的**工程诊断代理**是合理的、可用的；作为“检索是否命中回答所需证据”的度量不合理——它把 gold 文档所有块都当证据、quote 是 80 字符截断前缀、`EvidencePrecision@10` 只有约 10% 且几乎只反映 gold doc 上下文比例，且被 doc cap/切分/块合并压出 95.27% 的平均理论上限（49/300 题不到 100%）。
2. **自建标准，参考价值大吗？**
   **中等偏低。** 在**固定切分、固定 gold、固定 doc cap 的同批实验内**，它能有效发现“doc cap/packing/小块切散导致证据块被丢掉”（R4/R5、C1/C2、S1 的方向与机制一致），可作**二级回归护栏/F-PACK 诊断**；但用于比较排序/改写/候选池、跨切分配置、跨批次/换模型、对外 benchmark、生产验收与生成引用质量时，参考价值很低或不可用。对 261220 报告，应把“EvRecall 提升”表述为“自建派生块/quote 覆盖率提升”，不能当“证据准确率”结论。
3. **准确吗？**
   **数值计算准确且可复现**（确定性匹配、重算 0 不符、脚本/哈希齐全），**但作为“证据正确性”的测量不准确/未验证**：没有人工证据 span 金标，没有 quote 语义校验；它是“gold 文档块前缀覆盖率”的代理，不是证据召回率/准确率。要得到准确、有权威性的证据指标，应优先使用上游 SciFact 的 rationale/evidence 标注（验证映射后）或人工标注答案证据句/span，并用原文 offset 对齐、双人校验与版本化管理。

## 7. 证据清单与复现位置

- 自建 v1 金标生成：[`tools/enrich_beir_v3.py`](../../../tools/enrich_beir_v3.py)（docstring 明确“按生产同款 split_text(800,100) 切分每个 gold 文档，登记其全部 chunk 作为证据级金标”）；数据：`eval_datasets/beir-scifact/cases.jsonl`（300 题 / 863 条）、`qrels.tsv`（300 题 / 339 行）、`corpus.jsonl`。
- v2 金标重派生：[`derive_gold_evidence_v2.py`](../评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/derive_gold_evidence_v2.py)、[`gold_evidence_v2.json`](../评测记录/261220BEIR检索与召回优化本地模型基准/00-测试方案与场景确认/gold_evidence_v2.json)、[`chunk_quality.json`](../评测记录/261220BEIR检索与召回优化本地模型基准/archive/chunk_quality.json)。
- 逐题与聚合数据：[`run_127_results.jsonl`](../评测记录/261220BEIR检索与召回优化本地模型基准/archive/run_127_results.jsonl)、[`analysis_summary.json`](../评测记录/261220BEIR检索与召回优化本地模型基准/archive/analysis_summary.json)、[`comparisons.json`](../评测记录/261220BEIR检索与召回优化本地模型基准/archive/comparisons.json)、[`00-配置参数与名词口径.md`](../评测记录/261220BEIR检索与召回优化本地模型基准/评测分析/00-配置参数与名词口径.md) §1.4。
- 261219 历史对照（v1 金标/生产 vs 沙盒）：[`261219 评测分析/00-总览与指标口径.md`](../评测记录/261219BEIR检索与召回优化测试/评测分析/00-总览与指标口径.md)、[`261219 README.md`](../评测记录/261219BEIR检索与召回优化测试/README.md)。
- 复算方式（不依赖新文件，均可从上述数据重算）：
  - v1 金标核对：遍历 `cases.jsonl` 的 `ground_truth.gold_evidence`，对每篇 `corpus.jsonl` 文本文档用 `split_text(SplitOptions(800,100))` 切分，核对 863 条条目 `quote == 对应 chunk[:80]`，并统计 `qrels` gold 文档的全部 v1 块数 = 863。
  - v2 匹配/覆盖：`gold_evidence_v2.json` 的 `cases` + `b0_matched_contexts`；`chunk_quality.json.configs[*].goldEvidenceCoverage`；逐题 `evidence_recall["10"]` / `evidence_precision["10"]` / `evidence_gold_count`。
  - 理论上限 oracle：按题聚合 `b0_matched_contexts` 的 `context_id → quote` 覆盖关系，在 `max_chunks_per_doc=1`（每 doc 取覆盖最多 quote 的 1 块，最多 10 个 doc）下计算最大可覆盖 quote 数 / 该题证据条数；无 doc cap 版本按最多 10 个块贪心/组合覆盖计算。
  - 跨组相关/条件统计：14 个正式 run 的 `analysis_summary.json` 与逐题 `run_*_results.jsonl`；本文所有数值均可由仓库现有归档复算。
