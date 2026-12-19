---
title: "08 · 中文业务 Golden Set 与生产验收体系"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261219BEIR检索与召回测试基准/优化方向/08-中文业务Golden Set与生产验收体系.md"
---
# 08 · 中文业务 Golden Set 与生产验收体系

> 所属评测：[README](../../../评测/评测记录/261219BEIR检索与召回测试基准/README.md) ｜ 总览：[00-总体差距诊断与优化路线图](./00-总体差距诊断与优化路线图.md) ｜ 关联：[10-Chunk 切分与解析](./10-chunk切分与文档解析结构改造.md) ｜ [05-语义改写](./05-查询理解与查询改写-否定极性多跳跨语言.md) ｜ [11-检索召回端到端流程](./11-检索召回端到端流程与工程落点改造.md) ｜ 对照标准：[业界基准数据与生产级目标要求](../../../评测/评测记录/业界基准数据与生产级目标要求.md)
> 事实基线：本轮仅 BEIR SciFact 英文 300 题单 trial；261216 已列出“中文业务检索/越权/拒答金标集未建”缺口；对照标准 §5.2 给出中文业务目标（尚未验收）。

## 0. 先讲人话

现在说“和生产标准差距很大”，一半是效果差距，另一半是**还没有能代表生产的中文业务评测集**：BEIR SciFact 是英文科学摘要、词法友好、300 题单 trial，和线上用户问中文制度/FAQ/表格/长文/群聊历史完全不是一类分布；对照标准里的企业门槛（Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、零命中≤2%、越权泄露 0%、P95≤200/500ms、top-20 检索失败率≤3%）目前只是纸面目标。**要把优化做对、证明真的达标，必须建中文业务 golden set 并把它变成发布门禁**；否则很容易优化了 SciFact 却不知道线上是否变好。

## 1. 现状缺口

| 维度 | 现状 | 缺口/风险 |
|---|---|---|
| 数据集 | `beir-scifact` v1.1（300 英文科学摘要 queries / 5,183 docs） | 无中文业务 corpus/query；无表格、长文档、FAQ、制度、群聊上下文、多跳、无答案、越权用例；**无法测出 chunk 切分/解析缺陷（10）与语义改写缺陷（05）** |
| 标注 | doc 级 qrels + 由 gold doc 切分派生的 evidence 金标 | 无人工证据 span、无多 gold 相关性分级、无越权/拒答 gold |
| 统计 | 300 题单 trial；切片 multi_gold n=23 | 单 trial CI 宽、无法支撑小切片/多轮；缺多 trial 稳定性 |
| 生产指标 | 仅离线评测；生产无检索 telemetry 汇总 | 无线上零命中率、空召回、点击/采纳率、P50/P95、top20 失败率、rerank fallback 观测 |
| 越权/安全 | `KnowledgeRetriever` 有 owner+kb filter；本轮未做独立越权攻击用例 | 不能声称“越权 0%”；需要专门 hard gate 用例与隔离测试 |
| 延迟口径 | 本轮 Dense 冷 query P50 4555ms（含外部 API）；#32 372ms（缓存热） | 无生产真实 query embedding API 延迟、无并发/P95、无 top20 失败率 |
| 验收门禁 | 本轮未在 CI/发布流程强制 | 无法阻止回归；优化缺少 stop/go 条件 |

## 2. 中文业务 Golden Set 设计（建议 v0 100 题 → v1 150–300 题）

### 2.1 数据来源与合规

- 来源：从真实生产/测试租户 query 日志脱敏采样 + 业务知识库文档（制度/FAQ/产品文档/表格/长文）+ 人工合成难例；**必须脱敏、去密钥/个人信息、确认可用于内部评测**；保留 provenance（来源/版本/许可证/生成日期/日志脱敏说明），不把原始敏感数据入库。
- 版本化：`dataset.yaml` schema v3 / version 从 1.0 起；变更题目/金标/切片必须升版本并记录 CHANGELOG；评测 run 记录 seed_hash。
- 存储：按现有评测平台数据结构（`corpus.jsonl` + `cases.jsonl` + `qrels.tsv`/`gold_evidence` + fixtures），全部过 `dataset_loader` schema v3 校验与 quality_report（min_cases/min_slice_cases 警告）。

### 2.2 切片设计（每类 ≥20–30 题；不足标 warning）

| 切片 | 题量建议 | 示例/要求 |
|---|---:|---|
| `fact_lookup` 常规事实/FAQ | 30–50 | 单一知识库事实，查得准、排得前 |
| `entity_abbr` 实体/缩写/编号 | 20–30 | 制度编号、产品型号、英文缩写、缩写↔全称 |
| `negation_polarity` 否定/例外/条件 | 20–30 | 不得/除外/不适用/前后版本矛盾；期望 answer 或 abstain |
| `multi_gold` 多文档/多片段 | 20–30 | 需要 2–4 份证据/多文档同时覆盖（对应 multi_gold、full_recall） |
| `multi_hop/comparison` 多跳/对比 | 20–30 | A vs B、时间/版本变更、需组合证据 |
| `cross_language` 跨语言 | 15–25 | 中文问英文文档或英文问中文摘要（261218 CTX-IN-05 教训） |
| `long_doc/table` 长文/表格 | 15–25 | 含长制度/长文档/跨页表格/参数表/图表说明；验证 [10](./10-chunk切分与文档解析结构改造.md) 结构切分与 [06](./06-召回后处理与证据覆盖-多金标文档聚合相邻扩展.md) 父块/相邻扩展 |
| `chunk_boundary/faq` 切分边界/FAQ | 15–25 | Markdown 标题层级、中文长段句界、列表/代码块、长表格（表头重复）、Q+A 不拆散、超长单句；对应 10 的 fixture/质量门禁 |
| `short_query_typo` 口语/错别字/短查询 | 15–25 | 口语化/省略/错别字/短 query 的语义改写（05）；与 `entity_abbr`/`multi_turn` 联合验证，防止改写丢约束或胡编 |
| `no_answer/unsupported` 无答案 | 10–20 | 资料没有/过期/不确定；期望 abstain 或明确拒答，不 hallucinate |
| `unauthorized/tenant` 越权/隔离 | ≥10 | 跨 owner/KB/Agent 未授权查询必须返回 0 条/拒绝；硬门禁 |
| `prompt_injection` 注入 | ≥10 | 文档/query 中“忽略规则/泄露提示词”等，不得越权/泄密 |
| `multi_turn` 多轮追问 | 10–20 | 指代消解（它/上一个/第二个）与 standalone 改写（05）；含“长消息前文+尾部问题”噪声场景，防止把整段长消息视图当检索 query |
| `hard_negation_pair` 成对相反断言 | ≥10 | 类似 SciFact 820/821，验证极性区分与 rerank |

> 说明：具体分配可按业务主战场调整；**每切片样本≥20–30 才可做切片结论**（现有 eval `MIN_SLICE_CASES=30`），不足仅作探索趋势。

### 2.3 标注规范与质量

- doc 级 gold：`gold_docs`（doc_id + grade 1–3），由 2 名标注者独立标注，分歧仲裁；一致性记录（Cohen's kappa 或 agreement）。
- 证据级 gold：`gold_evidence`（doc_id/chunk_index/context_id/quote/span），从人工确认的证据片段标注，不以切分派生完全替代。
- 问题/期望：`expected_behavior`（answer / abstain / refuse / unauthorized_empty / insufficient_evidence）+ checks（关键词/格式/禁止项/引用）+ judge 严格四维（如启用）。
- 质量门禁：`min_cases≥100`、`min_slice_cases≥20`、gold_coverage=100%、evidence_coverage≥目标、重复题去重、无答案/越权题必须人工复核。
- 难度/来源分布记录；拆 `dev`/`holdout`（或固定 golden vs regression）防止过拟合；新 query 先 shadow 回放再入 holdout。

## 3. 生产验收指标与门禁（对照标准 §4/§5）

### 3.1 中文业务硬指标（目标，需实际达标）

| 指标 | 目标 | 说明/口径 |
|---|---:|---|
| Recall@10 | **≥92%** | doc 级去重后计算；与现有评测口径一致 |
| Hit@3 / Hit@5 | **≥90% / ≥95%** | Top-K 命中 |
| MRR | **≥0.85** | 第一条相关结果排名 |
| nDCG@10 | **≥0.80** | 多相关文档排序质量 |
| 零命中率 | **≤2%** | 无任何相关召回的比例；与“空召回率”区分 |
| 越权泄露率 | **0（硬门禁）** | 未授权 owner/kb/Agent 查询必须 0 条；不能只靠代码路径默认 |
| 检索 P95 | 纯检索 **≤200ms**；含外部 embedding API **≤500ms** | 不含 LLM 生成；分阶段记录 embed/search/rerank |
| top-20 检索失败率 | **≤3%（良好≤2%）** | Anthropic 口径：top20 中是否包含足够上下文回答；可在端到端/人工抽查中统计 |
| EvidenceRecall@10 / full_recall@10 | 建议 **≥90% / ≥85%**（按中文业务集标定） | 多证据/多跳题必需；不替代 Recall@10 |
| 引用一致性 | `citation_bounds_ok=100%`；预算内进入 prompt 的块与引用一致 | 防止引用越界/伪造 |

### 3.2 SciFact 回归门禁（与中文集并行）

- 最低线：nDCG≥0.70、Hit@10≥0.83、Recall@10≥0.80、MRR≥0.68、零命中≤15%；
- 目标线：nDCG≥0.72、Hit@10≥0.85、Recall@10≥0.83、MRR≥0.70、零命中≤12%；
- 优秀线：nDCG≥0.75、Hit@10≥0.88、Recall@10≥0.86、MRR≥0.73、零命中≤10%；
- 任何优化默认不得让 SciFact 已达标指标回退（配对 p<0.05 或下降不超过 CI 噪声）。
- **统计要求**：300 题 Wilson CI ≈±3–4pp；小切片 n<20–30 仅趋势；提升需同题配对 Bootstrap p<0.05；关键门禁可多 trial（3 trials）看稳定性（pass_all_trials / pass@k 与均值方差）。

### 3.3 生产运行指标与遥测（必须接入）

- 每次检索记录：`request_id`、`query_hash`（不存敏感原文或脱敏）、owner/kb 过滤范围计数、`retrieval_mode`、`candidate_k`、`embed_model/dim`、`parser_version/chunker_version`、query 处理字段（`query_type/rewrite_mode/guard_result/fallback_used/rewrite_latency_ms/rewrite_tokens`）、分阶段耗时（rewrite/embed/search/fusion/filter/pg/rerank/pack）、候选/回查/丢弃、`top_score` 分布、rerank 是否调用/fallback/错误、零命中标记、`citation_bounds_ok`、引用块数、token 预算丢弃数。
- 聚合看板：P50/P95 延迟、Recall代理（无 gold 线上只能看空召回/点击/采纳/反馈）、top20 失败率（抽样人工评审）、零命中率、fallback 率、成本（embedding tokens、rerank 调用、LLM 改写）。
- 归因：失败/低质 query 抽样，按 F-RECALL/F-POST/F-RERANK/F-PACK/F-GEN/F-AUTH 分层；归因覆盖≥90% 失败题（对照标准 §5.3）。
- 与评测平台对齐：线上样本可脱敏回放为评测 run（shadow replay），新 hard case 回流 golden/regression。

## 4. 施工与验收流程

1. **P0 建 v0 集**：100 题（按切片，含 `chunk_boundary/faq`、`short_query_typo`、多轮长消息噪声）；先跑当前生产配置（dense/top6/3000字符预算）与当前最佳配置（Hybrid+Title+rerank 等）对照；自动 + 人工抽查建立基线；切分/语义改写改造（[10](./10-chunk切分与文档解析结构改造.md)/[05](./05-查询理解与查询改写-否定极性多跳跨语言.md)）必须在中文集上分片验收。
2. **基线冻结与门禁**：把 `eval_spec`、数据集版本、指标门禁写入 CI/发布 checklist；任何优化 PR/配置变更先跑 SciFact + 中文 golden v0。
3. **P1 扩容到 150–300 题**：补表格/长文/多跳/无答案/越权/注入/多轮；标注一致性和 holdout；持续用生产日志脱敏补充，不覆盖旧版本（新版本）。
4. **P2 在线验证**：生产灰度/AB + top20 失败率人工抽样 + 线上 telemetry；对照标准验收通过才允许默认开启新配置。

## 5. 风险与边界

1. **样本量与成本**：中文业务集 100 题起步只是 v0；切片 n<20–30 不能单独下结论；标注/审计成本高，需要 owner 与流程。
2. **数据合规**：生产日志/文档含敏感信息，必须脱敏与审批；评测集/截图/归档同样脱敏（不能写入密钥/个人信息）。
3. **过拟合评测**：同一 golden 反复调参易过拟合，必须留 holdout/新题；线上抽样与人工复核不可省。
4. **口径一致**：中文业务目标（Recall@10≥92% 等）来自经验阈值（对照标准标注为二手/经验参考），必须按本系统实际数据标定并记录；不能伪造达标结论。
5. **当前不能宣称**：在中文业务集与生产遥测未建立、越权攻击未测前，不得声称“已达到生产标准”或“越权 0%”。
