---
title: "RAG 评测主数据集最终选型"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-21
updated: 2026-12-21
tags: [research, evaluation, dataset, rag, selection]
---

# RAG 评测主数据集最终选型

> 决策日期：2026-12-21 ｜ 范围：为 agent-server / rag-server 当前阶段（企业知识库 + 群聊助手，正在从固定检索管线向 Agentic RAG 演进）选择一个**质量最高、最合适的主公开评测集**。
> 前置调研：[RAG 检索与证据级评测集选型调研](./RAG检索与证据级评测集选型调研.md)、[Agent 形态评估与 Agentic RAG 演进路线](../../design/agent/Agent形态评估与Agentic-RAG演进路线.md)、[自建证据金标与 Evidence 指标合理性评估](../../评测/指标/自建证据金标与Evidence指标合理性评估.md)。
> 说明：本文的选择基于 2026-12-21 对论文/数据集卡/仓库的联网核查；候选集字段/规模/许可证以官方最新页面为准，接入前需再做一次法务与版本核对。

## 0. 先讲人话：结论是什么

**只选一个公开主评测集：`GaRAGe`（ACL 2025 Findings，arXiv:2506.07671，AmazonScience）。**

- 为什么：它是目前唯一同时具备**大规模人工标注证据段落（35,351 条 grounding passages）+ 人工长答案含行内引用 + 证据不足拒答场景（2,366 题）**的公开 RAG grounding 评测集；直接衡量“检索证据是否相关/足够、答案是否被证据支撑、引用是否对、证据不足是否拒答”，正好替代我们之前自建的“gold 文档全部块 + 80 字符 quote”证据指标。
- 它的代价/边界：英文；网页为主（86.6% Web + 13.4% 私域 KB）；**CC-BY-NC-4.0 非商用**；仅一个 train split，需固定切分/版本；不是中文企业内部 Slack/Jira 场景，也不直接测工具调用/多步轨迹。
- **如果“非商用许可”成为硬阻断**（法务不允许任何 NC 数据用于公司评测），则自动切换唯一主集为 **EnterpriseRAG-Bench（MIT，2026，500 题/约 51.2 万企业文档）**；这是本决策的条件分支，不是随意改口。
- **无论选哪个公开集，最终生产验收必须另有内部中文业务证据金标（私有 holdout）**：公开英文集只能做能力基准，不能代表中文企业真实文档、权限、多轮群聊和业务正确性。
- 现有 BEIR SciFact 保留为**文档级检索回归集**（官方 qrels 的 nDCG@10/Hit/Recall/MRR 有效），不再作为证据/答案/引用验收依据；SciFact 原始 rationale 证据句可作为当前 300 题的低成本过渡对照，但不替代上述主集。

**最终得分（加权）**：GaRAGe **4.20/5** > CRAG 3.98 > MultiHop-RAG 3.90 > EnterpriseRAG-Bench 3.85 > CFEVER 3.80 > RAGBench 3.75 > SciFact rationale 3.35（评分见 §3；评分为工程判断，非统计量）。

## 1. 选型标准：什么才叫“质量最高、最合适”

我们刚从 BEIR SciFact 的教训里出来：**有官方 qrels 的 doc 级检索任务**是有效的，但**不能把 doc 级标签/自建派生块当证据金标**，也不能用 300 条英文科学摘要代表中文企业 Agent。因此本次选型先定硬标准，再打分：

| 维度 | 权重 | 必须回答的问题 |
|---|---:|---|
| **金标质量** | 25% | 证据/答案/引用是**人工标注**还是 LLM 自动生成/自建派生？有没有可核实的标注流程、一致性或专家审核？ |
| **证据/引用/拒答能力覆盖** | 25% | 是否有**段落/句子级证据相关性与充分性**、答案是否被证据支持、引用正确性、证据不足拒答？是否只测 doc 命中？ |
| **场景匹配** | 20% | 是否接近企业知识库/群聊/多源文档/多跳/冲突/时间变化/中文？ |
| **规模与统计功效** | 10% | 样本量能否做配对比较/切片？是否只有几十/300 题？ |
| **许可与可复用** | 10% | 许可是否允许内部研发/商业使用/再分发？是否会限制对外宣称？ |
| **成本与可复现** | 10% | 建索引/推理/裁判成本能否用当前本地模型（Ollama + llama.cpp）完成？数据是否易下载、版本是否稳定？ |

**“官方标准答案”不是唯一指标**：公开数据里只有 BEIR 等少数是“官方 benchmark 字段”；其余有很多高质量人工标注集（如 GaRAGe、CFEVER、BioASQ），也有合成+LLM 验证的（EnterpriseRAG-Bench、RAGBench）。关键不是“官方与否”两个字，而是**标签是否人工/可验证、粒度是否覆盖证据与引用、许可是否允许我们使用**。

## 2. 候选集核查（2026-12-21）

| 候选集 | 年份/来源 | 规模/字段/标注质量 | 与我们的匹配点 | 主要风险/许可 |
|---|---|---|---|---|
| **GaRAGe**（主选） | ACL 2025 Findings，arXiv:2506.07671，AmazonScience | **2,366 题；35,351 条人工标注 grounding passages**；段落级标注相关、可回答/仅相关信息/未知等、是否被人工答案引用；**人工长答案带行内引用**；含证据不足/拒答场景（论文及公开解读称 427 题证据缺失场景）；25 领域、Web 86.6% + 私域 KB 13.4% | **证据/引用/拒答/grounding 人工金标最完整**；题量 2,366 足够配对/切片；35K 段落规模对本地模型可行；直接修我们“自建 evidence 不准”的痛点 | 英文；Web 为主，非纯企业内网；`CC-BY-NC-4.0`（**非商用**，公司内部评测需法务确认）；仅单一 train split，必须自行固定 dev/test 版本；答案开放、需要校准的裁判（官方有一致性/评估协议，需核对其判分口径） |
| **EnterpriseRAG-Bench** | arXiv:2605.05253（2026-05，v2 05-19），Onyx；GitHub `onyx-dot-app/EnterpriseRAG-Bench` + HF | **约 511,962 篇合成企业文档**（Slack/Gmail/Linear/Google Drive/HubSpot/Fireflies/GitHub/Jira/Confluence 9 类）+ **500 核心题 + 100 元数据题**；10 类题（Basic/Semantic/文档内推理/项目关联/受限/冲突/完整性/杂项/高层/信息不存在）；字段含 `question_id/question_type/source_types/question/expected_doc_ids/gold_answer/answer_facts`；指标 Correctness（LLM judge）、Completeness（answer_facts 覆盖率）、Document Recall、Invalid Extra Documents；**人工在环搭脚手架 + LLM 验证/三裁判纠错**，非逐题人工标注 | **企业场景最贴合**（群聊/邮件/工单/Confluence 等多源；冲突/完整/信息不存在）；MIT（代码/数据卡，需核对）；对 Agentic 多源检索/回答/拒答有直接价值 | 合成语料、非真实企业分布；英文；**非人工逐题证据 span 金标**（doc+answer facts+LLM judge）；README 与 quickstart 的题型数量有版本差异（Basic 175/200、Semantic 125/100 等），以发布文件为准；50 万文档建库/评测成本高（当前 5,183 篇约 233s，50 万篇需 6h+ 量级，存储/API 成本高）；2026 新基准，社区复现少 |
| **CRAG** | NeurIPS 2024 D&B，Meta/HKUST，arXiv:2406.04744 | 4,409 英文 QA；5 领域；8 题型（简单/条件/集合/比较/聚合/多跳/后处理/错误前提）；标准答案 + 模拟 Web/KG API；评答案正确性、幻觉/拒答、动态/长尾 | RAG 端到端真实性/拒答/错误前提；题量 4.4k；无需建 50 万文档索引（按官方模拟 API 协议） | 英文；`CC-BY-NC-4.0`（非商用）；无句子级证据/引用金标；模拟 API 非真实线上搜索；不是企业内网 |
| **MultiHop-RAG** | COLM 2024，arXiv:2401.15391；HF `yixuantt/MultiHopRAG` | 2,556 题 / 609 篇新闻；4 类型（推理/比较/时间/**null**）；`evidence_list` 0–4 条（文档元数据+**句子级 fact**）；短答案（108 个答案空间）+ `Insufficient information.`；单 train split | 多跳证据检索 + null 拒答；609 篇索引成本低；句子级 fact 支撑 | 英文新闻、规模小、答案空间小不适合长答案；HF 卡显示 ODC-BY（需复核）；非企业场景 |
| **CFEVER** | AAAI 2024，IKMLab，arXiv:2402.13025；GitHub `IKMLab/CFEVER-data` + HF | 约 30,000 条中文 claim（24k train/3k dev/3k test）；三类 supports/refutes/NEI；**句子级证据 `(page_title, sentence_id)`**；Wikipedia 语料约 119 万页面 | **中文句子级证据金标最佳公开候选**；dev 3k 可离线评测中文证据句召回/NEI 拒答/检索排序；适合做中文补充集 | 任务偏事实核查而非企业问答/长答案/引用生成；**test 无标签/evidence**；Wikipedia 版权/署名与 Apache-2.0 仓库需区分；全量 119 万页面索引成本高 |
| **RAGBench** | 2024，Galileo，arXiv:2407.11005 | 100,000 示例、12 个来源、5 行业域；TRACe：context relevance/utilization、answer adherence/completeness；`CC-BY-4.0`（数据集卡） | 评“上下文利用/答案 adherence/完整性”和检索–生成落差；不需要建大库（带上下文）；适合生成侧诊断 | 标注含 GPT-4 自动标注（非全人工）；非检索 qrels/证据句金标；需人工抽检；许可以官方发布页为准 |
| **SciFact 原始 rationale**（过渡/回归） | Wadden et al., EMNLP 2020；BEIR SciFact 上游 | 1.4K 英文 claims/5,183 abstracts；**人工证据句 rationale**；BEIR SciFact test 300 claims 来自其 test | 当前 300 题最低成本替换自建 quote；保留官方 doc qrels，同时有证据句金标 | 非企业/中文/Agentic；300 题单一科学摘要域，统计功效有限；许可存在 HF `cc-by-nc-2.0` 与 `LICENSE-NOTICE` 记 claims/evidence CC BY 4.0 的版本差异，需核对；公开 test 有污染风险 |

> 参考 2026 新形态补充（不作为本次唯一主集，但应进后续评测矩阵）：**EnterpriseRAG（arXiv:2608.11584，指令遵循+非理想企业检索）**、**RAGRouter-Bench（2602.00296）**、**StratRAG（2604.22757）**、**RAGStress（2610.04691）**、**RAGRouter/RedQA（ACL 2026）/BrowseComp-Plus/DeepResearch Bench II**、**ViDoRe V3** 等；它们目前多为预印本/新发布，需先复现再进能力集。

## 3. 加权评分与最终决策

加权分（1–5 分，权重见 §1；评分为工程判断）：

| 候选 | 金标质量 25% | 证据/引用/拒答 25% | 场景匹配 20% | 规模功效 10% | 许可 10% | 成本可行 10% | **加权分** | 排名 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **GaRAGe** | 5.0 | 5.0 | 3.0 | 5.0 | 2.0 | 4.0 | **4.20** | **1** |
| CRAG | 4.2 | 4.5 | 3.5 | 5.0 | 2.0 | 4.0 | 3.98 | 2 |
| MultiHop-RAG | 4.0 | 4.0 | 3.0 | 4.0 | 4.0 | 5.0 | 3.90 | 3 |
| EnterpriseRAG-Bench | 3.0 | 4.0 | 5.0 | 4.0 | 5.0 | 2.0 | 3.85 | 4 |
| CFEVER | 4.5 | 3.5 | 3.0 | 5.0 | 4.0 | 3.0 | 3.80 | 5 |
| RAGBench | 3.0 | 4.0 | 3.0 | 5.0 | 5.0 | 4.0 | 3.75 | 6 |
| SciFact rationale | 5.0 | 3.0 | 2.0 | 2.0 | 2.5 | 5.0 | 3.35 | 7 |

**敏感性/条件说明**：
- 若把“许可可商用”设为硬门槛（不许 NC）：GaRAGe/CRAG 出局，主集切换为 **EnterpriseRAG-Bench（MIT）**；此时必须接受其合成/LLM 验证、非逐题人工证据 span 的局限，并把 `CFEVER dev`/`MultiHop-RAG` 作为证据级补充。
- 若把“企业内网/群聊多源”权重从 20% 提到 ≥35%：EnterpriseRAG-Bench 会超过 GaRAGe；这说明两者其实是**“人工证据金标质量”与“企业场景贴合度”两个不同目标**，不存在同时满分的公开集；本决策在“质量最高+最合适当前证据/引用短板”的加权下选 GaRAGe。
- 若只做中文/中文业务：**CFEVER dev 是中文句子级证据的最佳公开参考，但不是企业问答案例**；生产验收仍必须自建中文业务证据金标。

## 4. 为什么最终确认 GaRAGe（而不是继续 BEIR/EnterpriseRAG-Bench）

1. **修复根本问题：它给的是人工标注的 evidence/grounding passages，不是自建派生块**。我们之前的 EvidenceRecall 是把 gold 文档切块后取前 80 字符，构造效度低；GaRAGe 的段落级三标注 + 人工长答案引用 + 证据不足拒答，直接对应“证据是否相关、能否回答问题、引用是否被答案采用、无证据时是否诚实”。
2. **统计功效与成本平衡**：2,366 题 / 35,351 段落，比 300 题更适合做切片和配对比较；35K 段落用本地 `qwen3-embedding:0.6b` + Milvus/混合检索可落地（约 6–7 倍当前 5,183 篇规模），不需要先扛 51 万文档。
3. **能力评估维度完整**：检索器、证据选择/重排、引用、答案 grounding、拒答/证据不足都能在同一 datasets/run 体系里测，不需要“先建 50 万库再回答”。
4. **企业场景可由组合补足**：GaRAGe 覆盖 Web + 私域 KB，但不是 Slack/Jira/Gmail 企业多源；因此 **EnterpriseRAG-Bench 作为下一阶段企业压力测试集**（MIT、企业语料/冲突/完整性），**CFEVER dev** 作为中文证据补充，**MultiHop-RAG** 作为多跳/null 补充，**内部中文业务金标**作为最终验收。这样主集解决“证据质量”，补充集解决“企业/中文/多跳”。

### 4.1 GaRAGe 接入方案（最小可行）
- **数据与切分**：下载官方 HF 数据集（`AmazonScience/GaRAGe`），固定版本/哈希；自建固定 `dev/test` 或按官方评测协议分组（避免用同一批题反复调参）；记录许可 `CC-BY-NC-4.0` 与使用范围。
- **语料/索引**：将 35,351 个 grounding passage 去重建本地语料库（保存 doc/page/passage id、时间、领域、是否私域），使用统一 `search_text`/splitter 版本/embedding 版本/索引指纹；确保检索批次与现有评测一样带完整 trace。
- **评测目标**：
  - 段落/证据级：对每个问题，在 top-k（建议 5/10/20）上计算**人工证据段落召回/精确率**；区分 relevant、answerable（可直接回答）、related information、unknown/insufficient；
  - 引用/答案：对人工长答案的行内引用映射到检索到的证据，评 citation recall/precision/grounding（用官方 evaluator 或独立校准裁判，避免同源裁判）；
  - 拒答：对证据不足/unknown 题测拒答率、过度拒答率；对可回答题测误拒答率；
  - 端到端：答案由同模型/同 prompt 生成，规则+独立裁判+人工抽检；报告证据覆盖率、答案正确性、引用支持度、延迟/tokens 分层。
- **对照基线**：同一份 GaRAGe 段落库上跑 B0（现有 hybrid+rerank+packer）vs dense/不同切分/rerank 开关，先建立可复现基线；不要直接与旧 BEIR/自建 EvidenceRecall 比数值。
- **禁止事项**：不把 GaRAGe 的段落级标注改写成“gold 文档全部块”；不跨版本比绝对分；不把非商用许可数据写进对外商业宣传/数据集再分发。

### 4.2 验收与后续组合
- **主集**：GaRAGe（英文证据/grounding/引用/拒答）。
- **中文证据补充**：CFEVER dev（3k，句子级证据/NEI）+ **内部中文业务证据金标**（真实脱敏查询+文档，人工 span/答案/引用，私有 holdout；必须自建，公开集无法替代）。
- **企业多源压力**：EnterpriseRAG-Bench（MIT，可先跑子集/固定版本；500 题/50 万文档，未来可作为企业 Agent 能力集）。
- **多跳/null/成本**：MultiHop-RAG（2.5k/609 文档，句子级 fact、null）+ r 的 2026 新集（按需 RAGRouter/StratRAG/RedQA/BrowseComp-Plus，先核实再纳入）。
- **文档检索回归**：BEIR SciFact 官方 qrels 的 doc 级 nDCG@10/Hit/Recall/MRR + SciFact rationale 证据句过渡；仅作为回归与历史对照。

## 5. 风险与待确认清单

| 风险/问题 | 影响 | 处理 |
|---|---|---|
| GaRAGe `CC-BY-NC-4.0` 与公司商用边界 | 可能不能用于商业公司内部正式评测/对外数据 | **接入前法务确认**；若不允许 → 条件分支切 EnterpriseRAG-Bench（MIT） |
| GaRAGe 仅一个 train split、英文、Web 为主 | 不能直接代表中文企业内网/多源/多轮 | 固定自切分 + 内部中文业务金标；不要把 GaRAGe 分数当生产验收 |
| GaRAGe 官方判分与人工答案引用映射 | 引用/grounding 分数依赖 evaluator/NLI/裁判 | 用官方 evaluator 或独立裁判 + 人工抽检校准；记录裁判模型/prompt hash；报告 CI |
| 许可/版本漂移（SciFact license 有版本差异、EnterpriseRAG 题型数 README/quickstart 不一致） | 可复现性与法务风险 | 锁定官方 commit/release/文件哈希；保存 LICENSE 与 metadata；接入前核对 |
| 35K passage 建库 vs 本地模型 | 延迟/成本可能增加 | 先只跑 dev 子集（如 300–500 题）确认成本；按需扩到全量；embedding/rerank 缓存 |
| 公开数据污染 | 分数高估 | 只用公开集做能力参考；最终验收用私有内部 holdout，定期换题/换文档快照 |
| 继续使用旧 BEIR/自建指标 | 结论误导 | 明确标注旧 EvRecall/EvPrecision 仅为自建派生诊断；主结论改用 GaRAGe 证据/引用/拒答 + 官方 doc 级指标 |

## 6. 参考链接

- GaRAGe：[HF `AmazonScience/GaRAGe`](https://huggingface.co/datasets/AmazonScience/GaRAGe)、[arXiv:2506.07671](https://arxiv.org/abs/2506.07671)（ACL 2025 Findings；具体页码/版本以 ACL Anthology 为准）
- EnterpriseRAG-Bench：[GitHub](https://github.com/onyx-dot-app/EnterpriseRAG-Bench)、[arXiv:2605.05253](https://arxiv.org/abs/2605.05253)、[HF](https://huggingface.co/datasets/onyx-dot-app/EnterpriseRAG-Bench)
- CFEVER：[GitHub](https://github.com/IKMLab/CFEVER-data)、[HF](https://huggingface.co/datasets/IKMLab-team/cfever)、[arXiv:2402.13025](https://arxiv.org/abs/2402.13025)
- MultiHop-RAG：[HF](https://huggingface.co/datasets/yixuantt/MultiHopRAG)、[arXiv:2401.15391](https://arxiv.org/abs/2401.15391)
- CRAG：[arXiv:2406.04744](https://arxiv.org/abs/2406.04744)、[GitHub](https://github.com/facebookresearch/CRAG)
- RAGBench：[arXiv:2407.11005](https://arxiv.org/abs/2407.11005)
- SciFact：[AllenAI](https://allenai.org/data/scifact)、[HF](https://huggingface.co/datasets/allenai/scifact)
- 本地证据金标评估：[自建证据金标与 Evidence 指标合理性评估](../../评测/指标/自建证据金标与Evidence指标合理性评估.md)
