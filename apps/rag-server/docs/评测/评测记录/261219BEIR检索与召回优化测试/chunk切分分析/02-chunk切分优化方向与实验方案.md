# 02 · chunk 切分优化方向与实验方案

> 所属：[README](./README.md) ｜ 现状证据：[01-数据库原始数据导出与chunk切分现状分析.md](./01-数据库原始数据导出与chunk切分现状分析.md) ｜ 原始数据索引：[archive/README.md](./archive/README.md)（原始文件在 COS）
>
> 原则：**先修确定性的切分/检索去重问题，再做控制变量实验，最后决定默认配置**；未过门禁前 `knowledge_chunker_version` 默认保持 `splitter-v1`，不混用 embedding 模型，不改生产默认。

> **本轮评测缺口（必须先补）**：**BEIR 20 个官方 run 全部没有启用 `splitter-v2`**（固定 `splitter-v1` 800/100 字符，12,281 chunks；`#78/#97` 的 `index_version=v2` 仅 Milvus schema/BM25），只有中文 v0 的 8 个 run（#84–#86/#99–#103，38 题）测了 v2；**BEIR 上没有任何 v2 检索 run（连 BM25-only v2 都没跑）**。因此本记录不能回答“BEIR 上 chunk 切分优化是否有效”，也不能把 BEIR #89/#97 的收益归给切分。**E4 是必做补测**：至少建立 v1 vs v2 独立对照（固定 #89 检索配方/模型/数据，重派生 `gold_evidence`；可先做零 API 的 BM25 v2 诊断再跑 dense/hybrid/rerank），再决定 BEIR 是否启用 v2。

## 0. 结论与推荐路线

当前 `splitter-v2` 的问题不是“目标块大小设小了”，而是三处实现问题 + 一个检索侧问题叠加：

1. **合并太保守（结构性碎片化）**：按 heading/section/块类型频繁 flush；table/faq/code 直接 emit，list/paragraph 只合并同 `(section_path, chunk_type)` 的 pending；没有最小块限制 → 4,816 块、平均 188.8 字 / 92.9 token、882 块 `<50` 字；target 翻倍（1000/1600）块数只从 4,816 变 4,761（-1.1%）。
2. **title / section / 锚点逐块重复**：每块 `search_text` 拼完整 title + section_path；额外平均 64.87 字 = search_text 的 36.8%（1,223 块 >50%）；实际索引 tokens 比 v1 多 32%，embed 时间 2.73×。
3. **overlap 基本失效**：仅 4.81% 相邻对有重叠，58.10% 相邻对无重叠且前块不以句末标点结尾；v1 分别为 67.30% / 17.76%。
4. **检索 top10 无文档级去重**：短碎片让同一文档占满 top10（平均不同文档 2.16 vs v1 3.42，单文档最多块 7.71 vs 6.11）；`#99` 未开 doc cap。

**推荐路线（按顺序）**：

1. **先用现有 chunk 做低成本的诊断实验 E1 + E3**：E1 固定 `#99` 的 4,816 块，只切换 `search_text`（content-only / title-only / title+section）；E3 固定 `#99` 的 chunks，只加检索阶段文档去重/聚合。两者不改 chunk 边界，E3 可复用 embedding 缓存，最快拆出“标题章节稀释”和“同文档多块挤占”的贡献。
2. **实现 P0-1/P0-2/P0-3 的可选修复**（默认关闭、带开关）：新组装+最小块合并、title/section/元数据治理、token 级 overlap 与 CJK 硬切修复；再跑 E2 参数矩阵 + E5 元数据清洗消融。
3. **扩题复验**：在中文 golden v1（≥120 题 + 人工证据 span）上复验，不能只拿 38 题 v0 决定上线；BEIR 走独立 E4（重派生 gold_evidence）。
4. **达标后再做生产灰度/rollback**（[../优化方向/05-生产灰度摄取链路与权限安全.md](../优化方向/05-生产灰度摄取链路与权限安全.md)），最后再评估 P2 parent-child / contextual 方案。

## 1. 验收目标（建议口径，数值待业务确认）

> 下表是下一轮建议目标与现状基线；**不把本轮已测结果倒推成目标**。所有检索效果目标必须和同题配对显著性、证据级指标一起看。

| 维度 | 建议目标 | 现状基线 |
|---|---|---|
| 碎片率 | 中文 `<50 字` 块占比 ≤5%，`<20 字` ≤1%；不再出现 `<20 字` 非代码/表格碎片（v1 现有 min 7 字也要消掉） | v2：`<50` 18.3%、`<20` 4.9%；v1：`<50` 0.41%（6/1,467） |
| 块大小 | 中文平均 token 建议 250–400，p95 ≤600；BEIR 单独校准（建议 avg 200–350 token）；**任何块不得超过 max_tokens（含 overlap）** | 中文 v1 avg 314.6 / p95 513 / max 653；v2 avg 92.9 / p95 300 / max 795；BEIR v1 avg 162 / p95 200；BEIR v2 avg 319 / p95 479 |
| 标题/章节开销 | `search_text` 额外占比均值 ≤15–20%，`>50%` 的块 ≤10%；metadata 前言不再独立成块；heading anchor 清洗 | v2：36.8%，25.4% 块 >50%；155 metadata 块；23.5% anchor；KB38 title 开销 15.39% |
| 重叠/连续性 | 相邻块有 overlap 比例 ≥80%；有效重叠 40–80 token（按语言校准）；段落/列表跨 section 仍连续；非末块句末标点率显著提高 | v2：4.81%（有重叠对均值 9.76 字）；v1 中文 67.30%、BEIR v1 100% |
| 检索质量（中文） | 修复版 v2 在 v0 诊断集不显著低于 `#98`（参照 nDCG≥96.86%、Hit@1≥94.74%、MRR≥96.14%）；在中文 golden v1（扩题后）不显著差于 v1，且在长文/FAQ/多文档切片有稳定收益 | `#99`：86.55% / 65.79% / 81.67% |
| 检索质量（BEIR） | 对照 `#89`：nDCG 不显著下降（建议 Δ≥-0.5pp 且 p>0.05），零命中不增加，EvidenceRecall 不下降；须重派生 gold_evidence 后验证。**本轮官方 BEIR 全部 v1，未做 v2 检索评测，必须补 E4** | 官方 BEIR 全部 v1；v2 仅离线派生 5,746 块，未测 |
| 检索多样性 | top10 不同文档数不低于 v1（中文 ≥3.4）；同文档占 top10 最多块数显著下降；多金标/证据 Recall 不下降 | v2 不同文档 2.16；单文档最多 7.71；v1 3.42 / 6.11 |
| 成本 | 索引新嵌入 tokens/延迟不高于当前 v1 的合理倍数（先定预算门禁，中文 v1 索引 418,270 tokens） | 中文 v1 418,270 tokens（285.12/块）；v2 552,087（114.64/块，+32%） |

## 2. 问题 → 方案总览

| 现状问题（证据见 01） | 方案 | 预期改善 | 优先级 |
|---|---|---|---|
| 结构性碎片化：4,816 块、882 块 `<50 字`；target 翻倍仅 -1.1% | **P0-1** 文档级缓冲 + 最小块 + 相邻/跨类型合并 | 块数回落到 2,000–3,000 量级；avg token 93→250–350；小块显著减少 | P0 |
| title/section/锚点占 36.8%，tokens +32% | **P0-2** 元数据前言剥离、锚点清洗、title/section 策略可配；E1 消融 | search 开销 ≤15–20%；>50% 块 ≤10%；tokens 可控 | P0 |
| overlap 仅 4.81%，58.10% 无重叠且非句末；CJK `max_tokens*4` 隐患 | **P0-3** token 级 overlap、句界修复、token 估算统一与硬切修复 | 相邻重叠覆盖 ≥80%；0 块 >max_tokens；跨块断句减少 | P0 |
| top10 不同文档 3.42→2.16；11 题 gold@1 丢失 | **P0-4** 检索排序阶段 doc 去重/聚合（与 packer 解耦） | 不同文档数恢复 ≥3.4；Hit@1/MRR 恢复；证据覆盖不下降 | P0 |
| 语言口径失衡、生产迁移与扩题缺口 | **P1-1 / P1-2** 语言参数、迁移/回滚、golden v1 + 观测指标 | 中文/BEIR 各自校准；有可复验的扩题与证据金标门禁 | P1 |
| 基础修复后仍不达标时的上下文粒度问题 | **P2** parent-child / contextual / 语义切分 | 小样本 PoC 验证额外收益与成本 | P2 |

## 3. 详细改造方案

### P0-1 重构 v2 块组装：文档级缓冲 + 最小块 + 相邻/跨类型合并

**代码位置**：`modules/knowledge/splitter.py`（`split_document`、`_add_unit`、`_flush_pending`、`ChunkDraft`、`StructuredSplitOptions`）；`modules/knowledge/ingestion.py`（`_chunk_for_text` / `_chunk_for_document`）。

**现状机制**：`split_document` 遇到 `table/faq/code` 先 `_flush_pending()` 再逐个 `_emit()`；`list`/`paragraph` 只与同 `(section_path, chunk_type)` 且合计 ≤target 的 pending 合并；没有最小块限制 → 1–200 字块大量互不合并。

**建议改造**：

1. **新增可选参数**（默认保持旧行为，灰度开关）：
   - `min_tokens`（默认 0=关闭；建议中文 150–250、英文 80–150，先实验扫参）；
   - `merge_small_blocks: bool = False`、`merge_across_types: bool = False`；
   - `preserve_types`：`table/faq/code` 内容保持完整；允许把它作为子块并入相邻块，但不破坏表格行/FAQ Q+A/代码围栏。
2. **两阶段组装**：
   - **阶段 1（保留）**：每个 block 内部按句子/表行/代码行拆成 ≤`max_tokens` 的 unit；仍保证单块不超过 `max_tokens`（计入 overlap）。
   - **阶段 2（新增 post-merge，按文档小缓存/顺序处理）**：
     - 维护 open chunk；若当前 unit/块加入后 ≤`target_tokens` 且（同 section，或开启 `merge_across_types`/跨 section 的邻近合并）则合并；小 `code/list/quote` 优先并入相邻 paragraph 或作为同一 chunk 的子块，保留子块类型/边界元数据（如 `meta.subtypes`、`section_paths`），不丢引用定位；
     - `table` 超 target 时仍按原逻辑重复表头；小 `faq` 保持 Q+A 完整，但可并入相邻 FAQ/段落；小 `code` 可与相邻同语言代码合并或挂到解释段落；
     - 对任何 `<min_tokens` 的块，尝试与相邻块（先后/向前）合并到 ≤`max_tokens`；文档结束时仍无法合并的（文档本身很短）允许保留，但记录统计，不生成空块/仅标题块。
3. **防止合并超限**：合并前估算 token（含 overlap），合并后再次检查 `token_count ≤ max_tokens`；相邻块过大时只合并可放入的句子/行部分，不产生 >`max_tokens` 的块。
4. **可观测**：trace/统计输出 `merged_small_chunks`、`merged_across_type_chunks`、`chunks_below_min_tokens`、`merge_skip_reason`；保留原 `chunk_type` 或新增 `mixed` 类型及子类型分布。
5. **预期效果（由现状外推，待 E2 验证）**：4,816→接近 2,000–3,000 块；avg token 93→250–350；`<50 字` 块显著减少；FAQ 文档不再 27→122 块。**块数减少不是验收指标本身，必须同时过检索质量/证据覆盖门禁**。

### P0-2 治理 title / section_path / 元数据前言

**代码位置**：`modules/knowledge/parser.py`（`text_to_blocks` / `parse_to_document`）；`modules/knowledge/splitter.py`（`build_search_text`）；`modules/knowledge/ingestion.py`（search_text/title 落库）；评测 `modules/evals/{targets,sandbox}.py` 的 `include_title`/`include_section_path`。

**现状证据**：v2 title+section 平均 64.9 字 = search_text 的 36.8%；仅 title 24.3%，section 额外 12.5pp；25.4% 块 >50%；23.5% section 含 `{#anchor}`；155 个 metadata 前言块独立成块；KB38 title 开销 15.39%，12,258/12,281 的 search_text 是 `title+"\n"+content`。

**建议改造**：

1. **元数据前言剥离**：在 `text_to_blocks` 入口识别文档开头连续的 `标题：/来源：/原文：/许可证：` 行，移入 `DocumentIR.meta`（保留原文可追溯），不进入正文 chunk；如业务需要展示，只在文档级元数据或首块一次性保留一次，不每块重复。
2. **section_path 归一化**：去掉 Markdown 生成器的显式锚点 `{#core-components}`；压缩空白；默认只保留末 1–2 级或截断至 80–120 字（当前 `section_max_chars=300` 可配置）；保留层级含义但避免长路径进入 embedding。
3. **title/section 注入策略可配、可消融**：
   - `include_title` 与 `include_section_path` 解耦；提供按语言的 `title_max_chars`（短块用短标题，如 ≤60–80 字；长标题截断不能只靠 200 字默认值）；
   - 固定 3 种 `search_text` 模式做 E1 对照：`content-only` / `title-only` / `title + short section`；**不要直接删除 title**（BEIR 标题富化已有正收益，见 01 §3.1）；
   - 若需“BM25 用 title/section、dense 只用 content”，作为后续独立 schema 字段迁移评估，本轮先用现有开关对照，不先改表。
4. **title 截断一致性**：落库 `title`（当前 VARCHAR(255)）与 `search_text` 里的 title 使用同一截断/归一化规则；`content.startswith(title)` 去重前先做空白规范化；消除 KB38 16 块字段不一致。
5. **验收**：metadata 前言块 155→0（或仅文档 meta）；search_text 额外开销均值 ≤15–20%、`>50%` 块 ≤10%；anchor 占比接近 0；正文内容不丢失（抽样比对原文档/引用可还原）。

### P0-3 修复 overlap / 句界 / token 估算与硬切

**代码位置**：`splitter.py`（`_tail_of`、`_flush_pending`、`_split_sentences`、`_hard_split`、`_table_units`、`estimate_tokens_precise`）；`ingestion.py`（`token_count`）。

**问题**：

- overlap 只覆盖同 scope 的 paragraph/list；`_tail_of` 整句超过 `overlap_tokens` 时返回空 tail；`_flush_pending` 要求含 overlap 后 ≤`max_tokens` 才拼接；
- `_hard_split` / `_table_units` 用 `max_tokens*4` 字符上限，但中文 `estimate_tokens_precise` 是 1 字≈1 token；默认参数 max 795 尚未 >800，但敏感性实验 target=1000/max=1600 已出现 17 块 >800、max 1539；
- token 口径不统一：v1 `ceil(len/3)`/字符 vs v2 `estimate_tokens_precise`/token；DB 表 `token_count` 同列混用；估算并不等于真实 embedding tokenizer（v1 估算 314.6 vs 实际 285.1 tokens/块；v2 实际受 search_text 影响为 114.6/块 vs 内容估算 92.9）。

**建议改造**：

1. **overlap 统一为 token 级并跨 section/type 连续**：
   - 从上一块尾部取不超过 `overlap_tokens` 的完整 token 窗口；若整句 >`overlap_tokens`，截取句尾末 N token/字符，不直接放弃；
   - 下一块拼接 overlap 后总 token ≤`max_tokens`；除 FAQ/表格重复表头特殊规则外，段落/列表跨 section/type 也保留 overlap；
   - trace 统计 `overlap_tokens_applied`、`overlap_dropped_reason`；验收：相邻对重叠覆盖 ≥80%，有效重叠中位数 40–80 tokens（按语言）。
2. **修复 CJK 硬切与表格单行截断**：
   - `_hard_split` 按 token 估算循环切（保证 ≤cap tokens，不再用 `max_tokens*4` 字符）；优先在句号/分号/逗号/空格断开，长中文句按字符/句界切；
   - `_table_units` 单行截断按 token 边界，保留表头重复；
   - `_split_sentences` 覆盖中英文句号、问号、叹号、分号、换行；避免把 `e.g.`/版本号/URL/小数点误切；超长无标点句子交给 `_hard_split`。
3. **统一 token 口径**：
   - 以 `text-embedding-v4` 实际 tokenizer 或校准系数建立统一 `estimate_tokens`；引入 `token_estimator_version`；v1/v2/DB `token_count` 全链路使用同一口径或显式记录版本；
   - 若保留 v1：补中文句末标点分隔符（`。！？；`）并提供 token 参数（或保留 `chunk_size_chars` 兼容）；同 800 字符下英文 ~162 token、中文 ~315 token（p95 513），需按语言设定 target/max（中文建议 300–400 / 500–600，英文 200–350 / 400–600 起步，实验校准）。
4. **验收**：所有块 `token_count ≤ max_tokens`（加断言）；相邻 overlap 覆盖/大小达标；跨块断句比例下降；`<20` 字非代码/表格碎片为 0。

### P0-4 检索阶段文档级去重/聚合（与切分修复并行且独立）

**代码位置**：`modules/knowledge/retriever.py`（融合/排序后 top10 前）；`modules/knowledge/packer.py`（现有 `max_chunks_per_doc` 在打包阶段，语义不同）；`modules/evals/sandbox.py` 同步保持实验一致。

**证据**：v2 top10 平均不同文档 2.16，单文档最多块 7.71；11/38 题 top1 被同文档/相似文档碎片挤掉；`#99` 未开 `max_chunks_per_doc`。已有对照：`#100→#102` 在 packer 开 doc1 使 nDCG 90.98%→91.92%、Hit@10 97.37%→100%，但 packer doc1 会牺牲 EvidenceRecall（`#89` 62.58% vs `#94` 81.87%）。因此必须**把“排序/检索阶段文档去重”与“证据打包”解耦**。

**建议改造**：

1. 新增检索选项（默认 0=兼容旧行为，确保 legacy 不变）：
   - `search_max_chunks_per_doc`（1/2…）或 `doc_score_aggregation`（max/mean top-k）；
   - 方案 A（低成本）：融合/dense 排序后按文档去重，每文档只保留最高排名 1 块进入 top10；其余块留在候选池供后续证据扩展；
   - 方案 B（更平滑）：doc 级分数 = `max(chunk_score) + α·mean(top2)` 或 chunk rank 的 RRF；按 doc 排序取 topN doc，再选每 doc 1–2 块；
   - 保留 `evidence_aware` 打包：topN doc 内回填同文档证据块（与 [../优化方向/03-证据覆盖与Rerank成本优化.md](../优化方向/03-证据覆盖与Rerank成本优化.md) 对齐）。
2. 对照实验：固定现有 v2 chunks，分别启用 `search_max_chunks_per_doc=1/2`、doc 级聚合、MMR；观察 nDCG/Hit@1/MRR/不同文档数/EvRecall；预期恢复 top1、增加多样性，但验证不伤多证据/Recall。
3. 验收：top10 不同文档数 ≥ v1（3.42）；Hit@1/MRR 恢复；多金标/证据 Recall 不下降；trace 输出 `distinct_docs_top10`、`max_chunks_per_doc`、`doc_agg_method`。

### P1-1 语言特定参数与生产迁移

1. **中文默认策略**：扩题验证前中文继续用当前已验证最佳的 `#98` dense v1 配置；修复版 v2 通过 E1/E2/E3/E5 + golden v1 后再替换。建议 token 参数：`target≈300–400`、`max≈500–600`、`overlap≈50–80`（先扫 250/350/450、max 400/600/800、overlap 40/60/80），以“均长 250–400 token + 上层质量恢复”为准，不照搬英文。
2. **BEIR 参数**：BEIR v1 avg 162 token、v2 当前 avg 319 token；需在 BEIR 300 上做 v1 vs v2（target 200/300/500）对照并重派生 gold_evidence；当前官方 BEIR 全 v1，不要因中文问题否定 BEIR v2，也不要未测就切。
3. **生产迁移/回滚**：
   - 新参数/新算法落新集合版本（现有 `knowledge_base_chunks_v2` 不是新 chunker 的自动替代），保留旧集合与一键回滚；
   - 全量重嵌成本：中文 v1 418,270 tokens、v2 552,087 tokens；BEIR 12k+ chunks 全量重嵌需预算/分批/限流；先记录预计 tokens/时间；
   - `gold_evidence` 与切分绑定：任何切分变更必须重新派生/人工抽检 `chunk_index/context_id`；评测冻结 `chunker_version/parser_version/token_estimator_version`；
   - 生产 title/search_text 字段一致；中文 BM25 analyzer 与 schema 一起验证（当前中文 v2 若用 `english` analyzer 需独立评估 E6）；
   - ingestion/backfill/shadow/rollback 按 [../优化方向/05-生产灰度摄取链路与权限安全.md](../优化方向/05-生产灰度摄取链路与权限安全.md) 执行；全部门禁通过前默认 `splitter-v1`。

### P1-2 验证数据与观测指标扩展

- 中文 v0 仅 38 题（单题权重 2.63pp），不能单独决定默认策略；按 [../优化方向/04-中文GoldenSet扩题与v2切分调优.md](../优化方向/04-中文GoldenSet扩题与v2切分调优.md) 扩到 **≥120 题（目标 150–300）**，加入人工 `gold_evidence` span、长文/表格/FAQ/多轮/越权/注入切片；优化前后使用同一冻结数据集、同一 embedding 模型。
- 新增 chunk 质量自动指标（入库/评测 trace）：`chunk_count`、`chunks_per_doc`、`avg_content_chars`、`avg_token`、`p95_token`、`content_lt_50_ratio`、`search_overhead_ratio`、`overlap_pair_ratio`、`chunk_type_distribution`、`duplicate_ratio`、`metadata_chunk_count`、`token_estimator_version`；阈值告警示例：`<50` >5%、search 开销 >20%、overlap 覆盖 <80%、任何 `token_count > max_tokens`。
- 检索主指标：nDCG@10、Hit@1/@3/@10、MRR、Recall@10、MAP、零命中、候选命中率、EvRecall/Precision；同时报告 top10 不同文档数、单文档最大块数、top10 平均块长；配对 Bootstrap/置换检验 + 多重比较 FDR；证据金标随切分重派生。

### P2 进阶方向（先不做，待基础修复后评估）

- **Parent-Child / 小检索大返回**：child chunk（200–300 token）负责召回，命中后返回 parent chunk/邻窗（600–1000 token）补上下文；需存 parent 关系与打包预算，评估 EvRecall/上下文长度/P95。
- **Contextual Retrieval / 语义分块**：LLM 为 chunk 生成上下文摘要后嵌入/BM25，或 semantic chunking；成本高，先小样本 PoC，与 deterministic merge + doc 去重比较是否有额外收益。
- **Late chunking / 换 embedding 模型**：仅在基础修复仍不达标时按独立批次 A/B 验证，禁止同批混用模型。

## 4. 实验矩阵（按顺序，先诊断后改代码）

| ID | 目的 / 变量 | 固定条件 | 主指标 / 验收 | 样本 / 成本 |
|---|---|---|---|---|
| **E1** | 分离 title/section 影响：固定 v2 4,816 块，仅切 `search_text`（content-only / title-only / title+section），与 `#98` 对比 | 同 embedding 模型、同 dense 参数、同 38 题（后扩题复验） | nDCG/Hit@1/MRR、top10 文档多样性、索引 tokens | 重嵌 3 套 v2 search_text（每套约 0.4–0.55M tokens） |
| **E2** | 验证碎片化/切分影响：新组装 + merge/min/overlap 参数扫（`min_tokens` 100/150/200；target 250/350/450；overlap 40/60/80；`merge_across_types` on/off），对照 v1 | 同模型/检索参数；先在中文 v0 诊断，再 ≥120 题新集；BEIR 走 E4 | 块数/均长/`<50` 占比/overlap 率 + 检索质量；目标不显著低于 v1，均长 250–400 token | 新切分重嵌（每配置约 1,500–2,500 块，较 4,816 低） |
| **E3** | 检索阶段文档去重/聚合独立收益：固定 v2 现有块 + `search_max_chunks_per_doc=0/1/2` / doc 级 max-mean 聚合 / MMR | 同 E1/E2 的 chunker，不改 chunker | top10 不同文档数、Hit@1/MRR/nDCG、EvRecall | 复用 embedding 缓存，无需重嵌（低成本，可与 E1 并行） |
| **E4（必做补测，本轮缺失）** | BEIR `splitter-v2` 独立实验：v1 KB38 对照 vs v2 当前 5,746 vs v2 target 200/300/500 + 修复 merge；先跑零 API 的 BM25 v2 诊断，再重派生 gold_evidence 后跑 dense/hybrid/rerank | BEIR 300、qwen3 #89 配方、统一模型；不得与 v1 混批 | nDCG/Hit/Recall/EvRecall/零命中；不显著低于 v1/#89，零命中不增加；报告配对 Δ/CI/p | v2 全量重嵌约 1.8M tokens 量级（以实际 tokenizer 为准）+ rerank；先小样本再全量 |
| **E5** | 元数据/锚点/重复块清洗：在 E2 最优配置上开关 parser metadata 剥离、anchor 归一、重复块去重 | 其余固定 | search 开销、块数、EvRecall、质量 | 重嵌小成本 |
| **E6** | 中文 BM25 analyzer / 生产同构：中文 v2 collection `english` vs 中文 analyzer（另建集合） | 同 chunks/search_text、同查询 | BM25/hybrid 指标、P95、top10 重叠 | 需新集合 |
| **E7** | 生产灰度/回滚演练：新 chunker 写隔离 KB/沙盒 shadow → 小流量 | 先不用默认用户 | 指标与 P95/成本、回滚时间 | 生产化验证 |
| **E8** | 进阶 parent-child/contextual PoC（可选）：child 检索+parent 返回 vs 修复版 flat chunk | 先子集后全量 | 证据覆盖/质量 vs 成本/延迟 | 仅 E2 仍不达标时 |

**推荐执行顺序**：`E1 + E3`（最快诊断）→ `E2 + E5`（改代码 + 参数/清洗消融）→ `E4`（BEIR 独立线）→ golden v1 扩题复验 + `E6` → `E7` 灰度 → `E8` 可选。

**实验纪律**：

- 每个配置只改一个变量并登记 run ID / evalSpec / chunker_version / parser_version / token_estimator_version；报告同题配对 Δ/95%CI/p 并做多重比较校正/FDR；
- 同时报告文档级与证据级指标（中文需先有证据金标），不以单一 38 题均值判定通过；
- BEIR/中文结论不互相外推；任何新切分必须重新派生/校验 `gold_evidence`；
- 消融实验优先复用已有 chunks 与 embedding 缓存（E1/E3），避免不必要的重嵌成本。

## 5. 代码改动清单与测试

| 模块 / 文件 | 改动 | 测试 / 验收 |
|---|---|---|
| `modules/knowledge/parser.py` | 识别并剥离文档开头 `标题/来源/原文/许可证` 元数据前言到 `DocumentIR.meta`；heading 去 `{#...}` 锚点（保留可读标题）；维护 FAQ/list/table 边界识别回归 | 单测：中文 K8s 前言剥离、anchor 归一、FAQ/表格不破坏 |
| `modules/knowledge/splitter.py` | 新增 `min_tokens`、`merge_small_blocks`、`merge_across_types`、`preserve_types` 与文档级 post-merge；`_flush_pending`/`_tail_of` 支持跨 section/type token 级 overlap；`_hard_split`/`_table_units` 按 token 切；`build_search_text` 支持 title/section 长度与模式参数 | 单测：小块合并、跨类型合并、overlap 生效、CJK 长句不超 max、table/faq/code 完整、元数据不单独成块、`token_count ≤ max_tokens` 断言 |
| `modules/knowledge/ingestion.py` | v1/v2 统一 token 估算器/`token_estimator_version`，v1 补 `content_hash`，title 截断与 search_text 一致；记录 chunk 质量统计 | 摄取单测 + 回归；KB 兼容 |
| `modules/evals/sandbox.py` / `targets.py` | 支持新 splitter options；trace/`index_build` 输出 chunk 质量指标（块数/长度/小块率/overhead/overlap/top10 文档多样性等）；保持旧 evalSpec 兼容 | 评测 spec/回归测试 |
| `modules/knowledge/retriever.py` + `packer.py` | 新增检索阶段 doc cap / doc 级聚合 / MMR 可选（默认 0 兼容）；与 packer 证据打包分离；trace 输出 top10 不同文档数、单文档最大块数 | 单测：文档去重、多金标/证据扩展、legacy 默认不变 |
| `settings.py` | 新增开关（如 `knowledge_chunk_min_tokens`、`knowledge_chunk_merge_small_blocks`、`search_max_chunks_per_doc`），默认值保持旧行为 | 配置/单测 |
| 评测数据集/脚本 | 中文 golden v1（≥120 题 + 人工证据 span）；BEIR v2 gold_evidence 重派生脚本；chunk 质量统计脚本 | 数据审计 / 评测门禁 |

**建议实现顺序**：① parser 元数据/锚点 → ② splitter token/overlap/硬切 + 合并（默认关）→ ③ search_text 模式与 title 截断 → ④ 检索 doc 去重/聚合 → ⑤ eval trace 指标与测试 → ⑥ 数据扩题/gold 重派生 → ⑦ 生产迁移/灰度。

## 6. 风险、回退与边界

1. **切分变更 = 全量重嵌 + 索引重建**：中文 v1→v2 已导致 +32% tokens、embed 时间 2.73×；新配置必须先隔离集合/沙盒验证，生产保留旧集合与一键回滚；大库需预算/分批/限流。
2. **gold_evidence 与切分绑定**：旧 BEIR 863 条 quote 全部匹配 v1；v2 有 1 条跨块；任何切分变更必须重派生 `chunk_id/context_id` 并抽检，否则 EvRecall 不可比。
3. **过度合并会损失粒度**：合并到 300–400 token 后长文/表格召回可能变粗；必须同时看 Recall@10 / EvRecall / 多金标；`table` 大块/代码块保持可读可引用。
4. **title/section 不能盲删**：BEIR 标题富化已有正收益；问题是 v2 对短块重复完整 title+section 造成 36.8% 开销。先 E1 对照，再按语言/字段（dense/BM25）分别决策。
5. **检索 doc 去重可能伤多证据**：packer doc cap=1 已验证会降 EvRecall（#89 62.58% vs #94 81.87%）；检索阶段去重必须保留候选池用于 evidence-aware 回填，并同时看文档级与证据级指标。
6. **样本小/过拟合**：中文 38 题单题权重 2.63pp；修复版必须在扩题集（≥120 题）+ 人工证据 + 安全切片复验；BEIR v2 结论需独立验证。
7. **默认不变**：E1–E7 通过前 `knowledge_chunker_version` 保持 `splitter-v1`，不把实验配置写入生产默认，不混用模型/不中途换 embedding 模型。
8. **schema 版本混淆**：Milvus `index_version=v2` ≠ `splitter-v2`；生产 KB38 目前仍是 `splitter-v1`。新 chunker 需显式版本/集合命名/迁移文档与回滚演练。

## 7. 建议的下一步（可执行清单）

0. **先补 BEIR splitter-v2 实验（本轮缺口）**：固定 v1 对照，按 E4 跑 BEIR v2（先做不耗 embedding 的 BM25 v2 诊断，再重派生 `gold_evidence` 后跑 dense/hybrid/rerank）；在补测完成前，所有文档/汇报不得把 BEIR #89/#97 归因于切分优化。
1. **再跑 E1 + E3**：固定现有 v2 chunks/缓存，分别做 search_text 三模式与检索 doc 去重；产出配对 Δ/CI/p 的归因报告，确认 title/section 与多块挤占各占多少。
2. **实现 P0-1/P0-2/P0-3 的可选开关**（默认关闭）：按 §5 顺序加单测与 trace 指标；在中文 v0 跑 E2 + E5 参数矩阵，选定 2–3 个候选配置，而不是直接改默认。
3. **扩题与证据金标**：完成中文 golden v1（≥120 题）与人工 `gold_evidence`，冻结数据集/模型/脚本后复验候选配置；同步做 BEIR E4（先小样本再全量）与 gold_evidence 重派生。
4. **达标后灰度**：按 [../优化方向/04-中文GoldenSet扩题与v2切分调优.md](../优化方向/04-中文GoldenSet扩题与v2切分调优.md) 与 [../优化方向/05-生产灰度摄取链路与权限安全.md](../优化方向/05-生产灰度摄取链路与权限安全.md) 完成新旧集合对比、shadow→小流量→回滚演练；不达标则回到 E2/P2 继续迭代。
