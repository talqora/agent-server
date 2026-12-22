# 04 · 后处理与预算打包（C1/C2/C3）

> 所属评测：[../README.md](../README.md) ｜ 相关组：B0（#127）vs C1（#133）C2（#134）C3（#135）｜ 原始数据：`archive/run_*_{report.json,results.jsonl}`、`archive/comparisons.json`、`archive/failure_attribution.json`

## 0. 先讲人话：这套流程到底怎么走

这一篇检查 `packer.py` 的两种后处理对最终 top10 的影响。每道题在 `KnowledgeRetriever.retrieve_for_agent` 里完成 hybrid 召回+RER 融合+本地 rerank 后，候选块进入 `packer.py:pack_chunks`：先去重（同 chunk_id / 同文档重复正文），再按 `max_chunks_per_doc` 限制每文档最多块数，可选 MMR 多样性重排（`mmr_lambda=0.7`，按 token Jaccard 去重），最后可选按字符预算 `packing_max_chars` 与单文档预算 `per_doc_max_chars` 逐块装入，超预算丢弃并记录原因；只为保留块生成 citations。**C1** 开启 packing 预算 3000 字符/单文档 1200，**C2** 收紧到 2000 字符/单文档 1200，**C3** 开启 MMR；其他参数与 B0 相同（同一 KB #41、300 题、v2 证据金标）。结果写 PG `rag.agent_eval_results` 的 `retrieved_contexts`（保留块）与 `trace.packing`（kept_count/dropped 原因/citation_bounds_ok 等），`postprocess.py` 用同题配对 Bootstrap 比较并与 B0 对照。
**最终看到什么**：在 splitter-v2 平均块长 ~1,274 字符下，3000 字符预算每个问题平均只能装 2.42 个块、2000 字符只能装 1.68 个块，top10 被砍成 2–3 条，nDCG@10 显著下降 -8.02pp/-12.59pp、证据召回 -16.63pp/-23.33pp（p=0.001）——不是打包算法错，而是预算与块大小不匹配；MMR 在 doc cap=1 下没有收益（nDCG -0.44pp p=0.38 不显著，EvRecall -0.27pp），不采纳。

## 1. 一页速览（结论先行）

| 检查点 | 判定 | 关键数字（vs B0，300 题配对） |
|---|---|---|
| C1 packing 3000/1200 | **放弃（当前预算档位）** | nDCG@10 69.08% vs 77.10%（**-8.02pp，CI [-10.12,-6.08]pp，p=0.001**）；Hit@10 75.00% vs 90.33%（-15.33pp p=0.001）；EvRecall@10 62.97% vs 79.61%（**-16.63pp，p=0.001**）；平均 retained 2.42 块 |
| C2 packing 2000/1200 | **放弃** | nDCG@10 64.51% vs 77.10%（**-12.59pp，CI [-15.36,-10.16]pp，p=0.001**）；Hit@10 67.67%（-22.67pp）；EvRecall@10 56.28%（**-23.33pp，p=0.001**）；平均 retained 1.68 块 |
| C3 MMR=true (λ=0.7) | **放弃（无收益）** | nDCG@10 76.66% vs 77.10%（-0.44pp，CI [-1.30,+0.50]pp，p=0.382）；EvRecall@10 -0.27pp（p=0.766）；Hit@10 0pp；top10 不同文档仍 10.00 |
| 护栏 | 通过 | rerank fallback=0；无报错；citation_bounds_ok=100%（300/300） |

**能说明**：在当前 splitter-v2 块长（avg tokens 319 / avg chars 1274）下，3000/2000 字符预算会把 top10 截到 2–3 条，质量断崖显著下降；若未来要开 packaging，预算必须显著放大（按 top10 × block size 估算 ≥12,000–15,000 字符）或与更小块切分联动，不能直接沿用旧默认 3000；MMR 在 doc cap=1（top10 已是 10 篇不同文档）下无额外多样性可提，且无 nDCG 收益。
**不能说明**：不能断言 packer 代码错误；不能断言其他切分配置/更紧上下文预算下的打包参数最优；不能外推到中文/长文档场景。

## 2. 检查点与判定口径

- 变量：C1/C2 `packing_enabled=true` + `packing_max_chars=3000/2000` + `per_doc_max_chars=1200`；C3 `mmr_enabled=true` + `mmr_lambda=0.7`。其余同 B0。
- 打包指标：`packing_kept_count/input_count/dedup_dropped/duplicate_chunk_id_dropped/duplicate_content_dropped/doc_cap_dropped/budget_max_chars_dropped/per_doc_budget_dropped/truncated_by_top_k/citation_bounds_ok/mmr_reordered`；`budget_utilization = mean(returned_chars)/packing_max_chars`；`returned_count`（实际保留进入 top10 的块数）；`effective_evidence_recall@budget` 用 `EvidenceRecall@10`（基于实际保留块）对照 B0。
- 判据：nDCG@10 配对 Bootstrap + BH-FDR；护栏 EvRecall/Hit/Recall 不显著降；rerank fallback=0。

## 3. 实际执行流程与证据

- 路径与落点同 [`03-候选与Rerank.md`](./03-候选与Rerank.md) §3；packing 发生位置：`KnowledgeRetriever.retrieve` 步骤 7 `pack_chunks(results, PackerOptions(...))` → `results = packed.chunks[:top_k]`；`trace.packing` 记录 kept/dropped 与 citation 校验，`metrics.packing_*` 由 `runner._stage_metrics_from_trace` 写入 PG `rag.agent_eval_results.metrics`；归档在 `archive/run_133/134/135_*.json`。
- 关键 trace/metrics 证据（每 run 300 题聚合，来自 `archive/analysis_summary.json.runs.{C1,C2,C3}.packing`）：
  - C1：`kept_count_avg=2.42`、`returned_chars_mean=2528.03`、`budget_utilization_mean=0.8427`（按 3000 字符预算）、`budget_max_chars_dropped_total=8,899`、`per_doc_budget_dropped_total=0`（doc cap1 下首块保留）、`doc_cap_dropped_total=434`、`truncated_by_top_k_total=0`、`citation_bounds_ok_rate=1.0`、`mmr_reordered_cases=0`；`returned_count_avg=2.42`。
  - C2：`kept_count_avg=1.68`、`returned_chars_mean=1642.67`、`budget_utilization_mean=0.8213`（2000 预算）、`budget_max_chars_dropped_total=9,121`，其余同上。
  - C3：`kept_count_avg=32.08`（top_k 截断前；`returned_count_avg=10`）、`returned_chars_mean=11794.69`、`mmr_reordered_cases=300`、`doc_cap_dropped_total=434`、`citation_bounds_ok_rate=1.0`、`distinct_docs@10=10.0`。
- 逐题证据链：`archive/evidence_chain_audit.json.groups.{C1,C2,C3}.cases[*]` 中 `retrieval.packing` 记录每题输入/保留/丢弃计数、`top10` 为真实保留块；`archive/failure_attribution.json` 统计中被截断题的阶段归因以 `F-PACK`/`F-CHUNK` 为主（预算超限导致证据块/文档块未进入 top10）。
- 配对对比（`archive/comparisons.json`）：C1/C2 的 nDCG@10/Hit@10/Recall@10/EvRecall@10 全部显著下降（p=0.001）；C3 全部不显著（p=0.38/0.77/1.0），`hit10Transitions` gains/losses 见 comparisons。逐题最差退化/提升见 `archive/representative_cases_full.json` 的 `C1_vs_B0` 条目（含全字段 `retrievedContextsFull` 正文，证明不是指标计算错误，而是真只返回 2 块）。

## 4. 失败案例与归因（后处理维度）

- **C1/C2 断崖下降根因分解（可核对）**：
  1. B0 块平均 content chars ≈1,274，`packer` 的 `piece_len = len(content)+len(title[:60])+40` ≈1,370；budget=3000 时第一块总能保留，第二块接近上限，第三块大多 `used+piece_len > 3000` 被 `budget_max_chars` 丢弃 → `kept_count_avg=2.42`；budget=2000 时 `kept_count_avg=1.68`。
  2. 因 `max_chunks_per_doc=1`，`per_doc_budget` 基本不触发（单文档最多一块），主要丢弃原因是 `budget_max_chars`；`trace.packing.budget_max_chars_dropped` 与 `metrics.packing_budget_max_chars_dropped` 可核对。
  3. top10 只有 2–3 条 → doc 级 Hit@10/nDCG 与证据召回同步下降；`citation_bounds_ok_rate=1.0` 说明 citation 边界仍正确，不是引用 bug。
- **C3 MMR 失败归因**：在 B0 配置下 top10 已是 10 篇不同文档（doc cap=1，`distinct_docs@10=10`），MMR 的相似度惩罚只会改变不同文档间顺序，无法再增加多样性；且 `packer` 的 MMR 用的是归一化 rerank 分数与 token Jaccard，可能把相关文档顺序打乱，导致 nDCG -0.44pp（不显著）与 EvRecall -0.27pp（不显著）；因此判定“无收益 + 可能微扰”，不采纳。
- **反例检查**：C1 中仍有个别题因文档较短 `kept_count=3~4`，但 `hit10Transitions` 显示 losses 远多于 gains，非个别题异常；没有任何单题在 C1 显著优于 B0 的机制证据支持保留。

## 5. 限制、反例与下一步

- packing 预算档位只测了 3000/2000（方案指定），没有测 ≥12,000 的大预算档位；因此“packing 本身无用”是错误结论——正确结论是“3000/2000 与 v2 块长不匹配，直接启用会断崖掉质量；需要重新按块长校准预算后再验证”。
- `per_doc_max_chars=1200` 在 doc cap=1 下基本不生效（单块常超 1200？packer 只在 `kept and doc_chars>=per_doc_max` 时拒绝后续同文档块，首块总会保留，不受 1200 截断），本批未能拆解 per_doc 预算的真实影响；C1/C2 的差异主要来自 total budget。
- MMR 只在 `mmr_lambda=0.7` 默认值测试（packer 无选项暴露 lambda；spec 记录 `mmr_lambda=0.7`），未做 λ 扫描；不排除其他 λ 下略有不同，但结合 doc cap1 下多样性已满，收益空间有限。
- 下一步（未执行）：若生产需要预算控制，应先按实际 top_k × block 长度校准预算或与小块切分（需先完成 H1 修复）联动，并单独做有效证据召回/上下文 token 成本权衡实验。
