---
title: "RAG 检索与证据级评测集选型调研"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-21
updated: 2026-12-21
tags: [research, evaluation, retrieval, rag, benchmark]
---

# RAG 检索与证据级评测集选型调研

> 调研日期：2026-12-21 ｜ 问题来源：现有 BEIR SciFact 评测只有 doc 级官方 qrels，自建 `gold_evidence` 不是官方证据金标；想确认“是不是现在指标/评测基本都不准”，以及找更好的公开评测集。
> 现状证据：[261220 BEIR 评测记录](../../评测/评测记录/261220BEIR检索与召回优化本地模型基准/README.md)、[自建证据金标与 Evidence 指标合理性评估](../../评测/指标/自建证据金标与Evidence指标合理性评估.md)、[00-总览 §2.1 指标依据分级](../../评测/评测记录/261220BEIR检索与召回优化本地模型基准/评测分析/00-总览与指标口径.md)。
> 相关方法调研：[基准建设与防饱和防污染](./17-基准建设与防饱和防污染.md)、[Agent 与 RAG 评测方法及框架](./19-Agent与RAG评测方法及框架.md)。

## 0. 先讲人话：先回答“是不是全错了”

**不是“全错”，而是“尺子用错了层级、评测集覆盖不够”**：

- **BEIR SciFact 的官方标准答案确实只有 doc 级 qrels**：300 题、339 条 qrels 行（grade=1，283 个 gold 文档），只判断“哪些文档相关”，没有官方答案文本/证据句/引用标注。
- **基于官方 qrels 的 doc 级指标没有造假、也没有自创公式**：`nDCG@10` 是 BEIR 官方主指标；`Hit@k/Recall@k/MRR/MAP/Precision/full_recall/零命中` 是标准 IR 公式在官方 qrels 上的派生。它们对“**文档检索排序**”这个任务有效；我们另用独立脚本从 qrels + 归档 top10 重算过 14 run×300 题，0 不符（尚缺第三方 IR 库外部交叉）。
- **真正不合理/不可信的是把 BEIR SciFact 拿来当“RAG 证据/回答/引用/中文业务”的综合评测**：
  1. 自建 `gold_evidence` 是把 gold 文档按 v1 切出的全部 863 个块（quote=块前 80 字符），不是官方/人工证据句；`EvidenceRecall/Precision` 只是自建块覆盖代理，且与 doc cap/切分强耦合。
  2. 切片 `entity_abbr/negation_polarity/multi_gold`、Q3 60 题合成扰动、chunk_quality、F-* 归因、packing/citation_bounds、延迟/tokens 等都是自建工程指标，非官方标准答案。
  3. BEIR SciFact 只有 300 个英文科学摘要 claim、单域、单 trial；不能外推到中文、真实业务文档、多轮、权限/注入、答案正确性、引用忠实性或生产 SLO。
- **所以正确结论是**：
  - 作为**文档级检索排序能力** benchmark：保留 BEIR SciFact，指标有效但覆盖有限；
  - 作为**证据/答案/引用/中文业务 RAG 验收**：现有评测集不合理，应换/补更好的数据集，并把“检索命中 / 证据覆盖 / 答案正确性 / 引用忠实性 / 拒答”分层测。

## 1. 公开评测集对比：谁有真正的“非 doc 级”金标

> 说明：以下来自公开论文/数据集卡/仓库页面调研（2026-12-21 检索）；许可证与字段以官方页面为准，接入前必须再做一次许可证与数据可用性核对。**“证据级/引用级金标”不等于“整库开放检索 qrels”**：有的数据集是固定上下文/小语料，有的是句子级证据+答案，有的只是答案级。

| 数据集 | 来源/年份 | 语言/领域 | 金标层级与规模 | 适合评什么 | 局限/许可证（需复核） |
|---|---|---|---|---|---|
| **SciFact 原始 rationale 标注** | Wadden et al., EMNLP 2020；AllenAI；BEIR SciFact 的上游 | 英文科学摘要（5,183 abstracts / 1.4K claims，BEIR SciFact test 300 claims 来自其 test） | **文档 + 人工证据句（rationale / evidence sentence）**；每条 claim 有 support/refute 与 evidence 句子索引 | **现有 300 题最低成本升级**：保留 official doc qrels，同时用人工 rationale 句替代自建 80 字符前缀；评证据句召回、引用覆盖、doc+sentence 排序 | 许可证有版本差异：HF 卡 `cc-by-nc-2.0`，本地 `LICENSE-NOTICE` 记上游 claims/evidence annotations CC BY 4.0；商用/再分发需核对原始许可；需验证 BEIR case_key 与 SciFact claim id/evidence 文件映射；公开 test 可能有污染风险 |
| **GaRAGe** | ACL 2025 Findings（arXiv:2506.07671），AmazonScience | 英文；Web（86.6%）+ 企业私域（13.4%）；25 个领域/多时间动态 | **2,366 题、35,351 个人工标注 grounding passages**；段落级三标注：是否相关（YES/NO）、能否直接回答（ANSWER-THE-QUESTION / RELATED-INFORMATION / UNKNOWN，页面亦有不相关/过时等论文描述）、是否被人工答案引用（YES/NO）；人工长答案+行内引用；427 题证据不足拒答（论文） | **目前最贴近 RAG grounding 的公开集**：评段落级证据识别、相关/不足区分、引用选择、证据不足拒答、长答案 grounding；也能做检索器 top-k 证据覆盖 | 英文；仅一个 train split（需自切 dev/test）；CC-BY-NC-4.0（**非商用**）；页面字段有少量不一致（如 category 取值数/列名），接入需清洗核对；Web/企业文档再分发需查原始条款 |
| **MultiHop-RAG** | COLM 2024（arXiv:2401.15391），`yixuantt/MultiHopRAG` | 英文新闻；609 篇文档 | **2,556 queries**；4 类（inference/comparison/temporal/**null**）；`evidence_list` 每条 query 0–4 条（多跳 2–4 篇文档），含文档元数据+**句子级 `fact` 支撑片段**；`answer` 为短实体/判定/`Insufficient information.` | **多跳证据检索 + 拒答**：评 EvidenceRecall@k、全部证据命中、null 拒答、元数据过滤（时间/来源） | 英文；只有 train split；答案空间小（108 个不同答案），不适合长答案生成；HF 检索卡显示 ODC-BY，但页面正文未列 license（使用前核实）；新闻原文版权需注意 |
| **CFEVER** | AAAI 2024（arXiv:2402.13025），IKMLab；HF `IKMLab-team/cfever` | **中文**；Wikipedia；12 领域 | **约 30,000 条中文 claim（train 24k/dev 3k/test 3k）**；三分类（supports/refutes/NOT ENOUGH INFO）；**句子级证据**（`page_title + sentence_id`，多证据）；Wikipedia 语料 ~119 万页面（1.02GB） | **中文句子级证据金标的最佳公开候选之一**：用 dev（3k，有标签/证据）评中文证据句召回、证据覆盖、拒答（NEI）、中文检索排序；可做事实核查/RAG grounding | 任务偏 fact verification（不是开放 RAG 长答案）；`test` 无标签/evidence（提交排行榜），离线评测用 dev 或自留划分；仓库标注 Apache-2.0，但内容来自 Wikipedia 需遵守其版权/署名；中文 domain 偏百科 |
| **CRAG** | NeurIPS 2024 D&B（arXiv:2406.04744），Meta/HKUST；GitHub `facebookresearch/CRAG` | 英文；金融/体育/音乐/电影/开放域 | **4,409 QA**；5 领域、8 问题类型（简单/条件/集合/比较/聚合/多跳/后处理/错误前提）；含标准答案与模拟 Web/KG API 检索内容；评答案正确性、幻觉/拒答、动态/长尾 | **RAG 端到端真实性/拒答/动态知识**：评检索+生成联合表现、多源检索（Web/KG/API）、错误前提与不可回答；可作为生产 RAG 压力集 | 英文；CC-BY-NC-4.0（**非商用**）；模拟 API 非真实线上搜索；不是句子级证据金标；规模 4.4k 单 trial 需注意 |
| **RAGBench** | 2024（arXiv:2407.11005），Galileo；HF `ragbench` 系 | 英文；5 行业域（生物医学/通用/法律/客服/金融），12 个子集 | **100k RAG 示例**；TRACe 指标：context Relevance/Utilization、answer Adherence/Completeness；附带上下文/回答的标注解释；许可 CC-BY-4.0（数据集卡） | **RAG 上下文利用/答案 adherence/完整性诊断**：适合做组件级消融和可解释失败分析 | 标注含 GPT-4 自动标注（非全人工）；不是检索 qrels/证据句金标；需抽样人工复核；使用前核对官方发布页与各子集原始许可 |
| **ALCE** | EMNLP 2023（arXiv:2305.14627），Princeton NLP；GitHub `princeton-nlp/ALCE` | 英文；ASQA / QAMPARI / ELI5 | 三个数据集各选 **1,000 dev**；固定 Wikipedia/Sphere 检索语料与 gold passages；**citation recall/precision**（NLI 判断引用段落是否蕴含答案陈述）+ 答案正确性 | **带引用长答案评测**：评 citation recall/precision、检索支撑句/段落选择、NLI-based grounding | 英文；关注引用而非检索器全库召回；生成+引用联合，需要 LLM/NLI；NLI 裁判也有误差；需查许可 |
| **RGB** | AAAI 2024（arXiv:2309.01431），中科院软件所；GitHub `chen700564/RGB` | **中英双语**；新闻/固定上下文 | **600 个基础问题**；4 能力：噪声鲁棒性、否定拒答、信息整合、反事实鲁棒性；有参考答案与固定正负段落/场景标签 | **RAG 鲁棒性/拒答/信息整合/反事实压力测试**：测上下文噪声、拒答、冲突证据 | **固定上下文、不是开放检索语料**（无大规模库/唯一最优 chunks）；证据标注为 mixed，非人工核定最优证据；CC-BY-NC-SA 4.0（**非商用/相同方式共享**） |
| **CRUD-RAG** | 2024 TOIS（arXiv:2401.17043），IAAR-Shanghai；GitHub `IAAR-Shanghai/CRUD_RAG` | **中文**；80,000+ 新闻文档 | 四类任务：续写/问答/摘要/纠错；有参考答案文本（answer-level）；证据标注 mixed/不明确；README 徽章 Apache-2.0（数据卡另有 license unknown 记录，需复核） | **中文 RAG 端到端任务型评测**：QA、摘要、纠错、续写；不适合单独评证据句召回 | 无明确句子级 gold evidence；测试规模/划分需以仓库数据为准；指标含 BLEU/ROUGE/BERTScore/RAGQuestEval（受 prompt 敏感）；检索库需建索引 |
| **C-MTEB / T2Retrieval（T2Ranking）/ DuRetrieval / MMarcoRetrieval** | MTEB/C-MTEB；T2Ranking（THUIR） | **中文**；段落检索（部分通用/电商/医疗/网页） | 人工 qrels 的**段落/文档级检索标注**（如 T2Retrieval 24,832 test、DuRetrieval 4,000 等，按 C-MTEB 版本核对）；没有答案/证据句 | **中文检索排序能力**：替换/补充现有英文 doc-level 检索评测；评 nDCG@10/Recall@10/MRR 等 | 只有段落/文档级相关性，不是证据句/答案/引用金标；无官方 RAG 回答；需确认各子集许可证及是否可离线获取 |
| **BioASQ** | BioASQ Challenge（2015–） | 英文生物医学 | 5,729+ 题（汇总公开说明）；每题含 **gold snippets 句子级证据** + documents + exact_answer / ideal_answer；专家标注 | **生物医学证据级 QA/检索**：句子级 snippets 召回、精确/理想答案、证据覆盖 | 生物医学单域；license 非商业研究/教育免费（商用需授权）；年份/批次多，需固定版本 |
| **CiteCheck** | 2025（arXiv:2502.10881），PKU/华为 | **中文**；RAG citation 场景 | 二元分类：给定 query / answer / statement / 引用文档 quote，判断引用是否忠实（label 1/0）；含自然负例 + 信息修改/删除增强负例；有 train/dev/test（论文解读称原始 11,307、dev/test 各 1,000，以论文/数据为准）；MIT 代码仓库 | **中文引用忠实性检测**：评 RAG 输出中“引用文档是否真的支持该陈述”，可与生成/引用评测结合 | 不是检索器证据召回金标；负例含合成/增强样本（人工验证+LLM 构造），需看原论文；不提供大库检索语料 |
| **Loong** | EMNLP 2024（arXiv:2406.17419） | **中英双语**；金融/法律/学术长文档 | 约 2k 长上下文多文档 QA；平均 ~11 篇文档/题、30k–270k tokens；有参考答案/证据召回相关字段（GPT-4o 辅助+人工审核）；许可证需查原仓库 | **长上下文多文档 RAG/多文档推理**：适合评长上下文召回与信息整合 | 面向 long-context LLM，不是标准小片段检索 benchmark；成本高；许可/字段需核对 |

补充：**KILT**（NAACL 2021）提供 Wikipedia provenance 的多任务知识密集评测（KILT-AC/R-precision 等），但 provenance 主要是页面/任务级而非统一切分无关的句子 offset，需适配；**RAGTruth** 面向 hallucination 词级标注，可作为幻觉检测补充，不是检索证据金标。

## 2. 针对当前项目的推荐：不要找“唯一更好的集”，要建分层评测组合

### 2.1 立刻可做（成本最低，先修当前 300 题）
1. **把 BEIR SciFact 的 300 题升级为 SciFact 原始 rationale 证据句**：
   - 验证 BEIR `case_key/source_query_id` 与 AllenAI SciFact test claims 的 ID 映射，以及 evidence sentence 文件可用性；
   - 保留官方 doc 级 qrels 不变，证据金标改为**人工标注的 rationale 句子**（不再用 80 字符块前缀/全部 v1 块）；
   - 评估：doc 级 nDCG@10/Hit/Recall 仍用官方 qrels；新增句子级 Evidence Sentence Recall@k / Citation coverage；把现有自建覆盖指标降级为切分诊断辅助值。
   - 注意：SciFact 公开 test 可能被训练数据污染，且 license 需复核；建议同时留一份**内部私有 holdout**（从真实业务/脱敏查询 + 真实文档人工标注证据句）作最终验收。
2. **不要把 261220 的 EvRecall/EvPrecision 当“证据准确率”写入对外或验收结论**；只保留为“自建派生块覆盖”二级诊断（见 [指标评估](../../评测/指标/自建证据金标与Evidence指标合理性评估.md)）。

### 2.2 建议的公开评测矩阵（按能力，不混用）

| 评测目标 | 首选/补充公开集 | 关键指标 | 注意 |
|---|---|---|---|
| 英文文档检索排序 | **BEIR SciFact（现有）**；扩展 BEIR 其他域/MIRACL（多语言） | nDCG@10、Hit@10、Recall@10、MRR（官方 doc qrels） | 只能证“文档级检索”；不是证据/答案/引用 |
| 英文证据句/grounding/引用/拒答 | **GaRAGe** + **SciFact rationale** + **ALCE**（引用） | 段落/句子证据 recall、ANSWER/RELATED/UNKNOWN 区分、citation precision/recall、拒答率、grounding faithfulness | GaRAGe CC-BY-NC-4.0；ALCE 需 NLI/人工核验；SciFact license 需确认 |
| 多跳证据检索/拒答 | **MultiHop-RAG** | EvidenceRecall@k、All-evidence Hit@k、null 拒答、答案 EM/F1 | 英文新闻、单 train split、答案空间小 |
| RAG 端到端真实性/动态知识/拒答 | **CRAG**（+ **RAGBench** 做上下文利用诊断） | 答案正确性、hallucination、拒答、上下文 relevance/utilization/adherence/completeness | CRAG 非商用；RAGBench 标注为 GPT-4 生成，需人工抽检 |
| 中文句子级证据/事实核查 | **CFEVER dev**（dev 3k 有标签；test 无标签）+ **内部中文业务证据金标** | 句子级 EvidenceRecall/Precision、NEI 拒答、中文检索排序 | CFEVER 偏 Wikipedia 事实核查；需核对 Wikipedia/Apache 条款与 test 无标签限制 |
| 中文引用忠实性 | **CiteCheck** | 引用支持二分类准确率/F1、citation faithfulness | 不是检索器召回金标；负例含 LLM 增强，需人工抽检 |
| 中文检索排序规模 | **C-MTEB/T2Retrieval（T2Ranking）、DuRetrieval、MMarcoRetrieval** | nDCG@10、Recall@10、MRR（段落/文档 qrels） | 无证据/答案/引用；确认子集许可与数据可得性 |
| 中文 RAG 端到端任务 | **CRUD-RAG** + **RGB**（鲁棒性）+ 内部业务集 | QA 正确性、摘要/纠错、噪声/拒答/反事实鲁棒性 | CRUD 证据金标不明确；RGB 固定上下文、非商用；不宜单独做检索证据验收 |
| 中英长上下文多文档 RAG | **Loong**（按需） | 多文档证据召回、答案正确性 | 长上下文成本高；许可/字段需核对；非标准片段检索 |
| 生物医学证据 QA（垂直需要时） | **BioASQ** | snippet/evidence recall、exact/ideal answer | 单域、非商用授权 |

### 2.3 评测平台/数据模型需要同步升级
- **数据 schema 增加 `gold_level`**：`doc` / `sentence_span` / `answer` / `citation`；每个数据集记录 `source/license/provenance/split/annotation_method`；
- **证据金标带原文 offset**（`doc_id, char_start, char_end, span_text`）而不是从某个切分器派生；检索 chunk 增加原文 offset，匹配时按 span 覆盖计算，做到**切分无关**；
- **指标分层、禁止跨层冒充**：
  - 文档检索：官方 qrels 的 nDCG/Hit/Recall/MRR；
  - 证据检索：句子/span 级 EvidenceRecall/Precision、All-evidence Hit、上下文噪声率；
  - 答案生成：事实正确性/拒答/诚实性（人工/校准裁判）；
  - 引用：citation precision/recall/faithfulness；
  - 业务验收：内部中文真实场景金标（脱敏真实查询+真实文档+人工证据 span/答案/引用），公开集只做能力参考；
- **拆分 dev/测试 holdout**：公开集只用于能力对比，发布验收用内部私有 holdout；防止刷公开测试集和训练污染；
- **许可证合规**：GaRAGe/CRAG 非商用（CC-BY-NC-4.0）、RGB 非商用且相同方式共享（CC-BY-NC-SA 4.0）、SciFact 许可存在版本差异、BioASQ 非商用——**商用产品/对外发布前逐项法务确认**；优先 Apache-2.0/CC-BY/MIT 的数据集（如 CFEVER 仓库、RAGBench、CiteCheck、CRUD-RAG 代码）并保留署名/许可文本。

### 2.4 2026 年补充：RAG 没有“没人研究”，而是从经典管线转向了 Agentic/多模态/动态/证据级

> 上一节列举的 SciFact/ALCE/RGB/CRUD/GaRAGe/MultiHop-RAG 多在 2020–2025 年，是因为它们**成熟、引用多、字段/许可相对清楚、适合作为稳定基线**。2026 年 RAG 仍是高活跃方向，只是问题定义从“retrieve-then-read”转向了以下方向（截至 2026-12 检索；不少是预印本/新基准，接入前需核对版本、数据质量与许可）：

| 2026 前沿方向 | 2026 代表工作/评测集 | 在解决什么问题 | 对当前项目的启示 |
|---|---|---|---|
| **Agentic RAG / 搜索代理 / Deep Research** | **RAGRouter-Bench**（arXiv:2602.00296，2026-01，自适应 RAG 路由）；**BrowseComp-Plus**（ACL 2026，830 查询/100,195 固定文档，证据 docs vs gold docs）；**DeepResearch Bench / II**（ICLR 2026 / 2026-01，报告质量+引用支持 rubric）；**RAGCap-Bench**（IJCNLP-AACL 2026，搜索调用预算）；**RAGPerf**（PVLDB 2026，系统级评测套件） | 评多步规划、何时检索/是否该检索、迭代检索、搜索预算/成本、报告级 rubric、可复现代理搜索；不再只看单轮 top-k | 我们的评测未来要能记录 **检索决策/调用轨迹/成本**，而不只是最终 top10；短期先补“是否该检索/拒答/查询改写”决策指标 |
| **知识/证据的时间演化与版本** | **evolveQA**（EMNLP 2026）、**TEMPO**（2026-01）、**TimelyQABench**（2026-09）、**OAKS**（ACL 2026）、**WikiRecentChanges**（ACL 2026 Findings）、**MTRAG-UN**（ACL 2026 Findings） | 知识更新后答案时效性、版本冲突、知识获取迟滞、不可回答/信息不足区分 | 真实业务知识库不是静态 BEIR；后续内部评测需含**文档更新/冲突/过期**与时间敏感题 |
| **证据覆盖/等价与全集召回** | **RedQA / PerfRecall**（ACL 2026 Long，区分部分命中与全部必需事实）；**One Fact, Many Places**（arXiv 2026-10，重复证据/集合遮挡）；**MKG-RAG-Bench**（KDD 2026，图/三元组检索排序） | 多片段、多位置、多跳必需证据、图结构证据；从“命中 1 条”转向“必需证据集合是否齐全” | 这正对应我们之前 `EvidenceRecall` 的缺陷：需要**必需证据全集/最小证据集**，而不是“gold 文档全部块都算证据” |
| **多模态/文档/视频/音频 RAG** | **ViDoRe V3**（arXiv:2601.08620，2026-01，复杂真实文档检索+定位+生成）；**CRAG-MM**（2025-10/KDD Cup 2025，可穿戴图像多轮 RAG，13 领域、6,200 图像）；**M4-RAG**（CVPR 2026）；**Visual-RAG**（SIGIR 2026 Resource）；**UniDoc-Bench**（EMNLP 2026 Findings）；**CFVBench**（WWW 2026，视频）；**HARP Audio QA**（2026-09，音频） | 文档页面/图表/布局/图像/视频/音频检索与生成；多模态证据链 | 如果产品要做 PDF/图表/截图知识库，纯文本 BEIR 完全不够；需页面级/视觉检索 + 证据定位评测 |
| **企业级规模与知识退化/冲突** | **EnterpriseRAG-Bench**（arXiv:2605.05253，2026-05；约 51.2 万文档、500 个专家验证问题，MIT，合成企业内部文档，含冲突/归档错误/行话）；**RAGStress**（arXiv:2610.04691，2026，知识库退化受控基准）；**Legal RAG Bench**（arXiv:2603.01710，2026-03，4,876 法条段落+100 复杂法律题） | 企业规模文档/噪音/冲突/过期、知识库退化、垂直领域端到端 | **EnterpriseRAG-Bench 很贴近我们“企业内部知识库”场景**（合成可公开获取，字段/许可 MIT）；后续可作为内部业务集的公开对照；但合成数据不等于真实业务分布 |
| **自适应路由与查询鲁棒性** | **RAGRouter-Bench**（2026-01）；**Query Robustness / How You Ask Matters**（EMNLP 2026，22,183 种问法，测检索决策翻转与调用量）；**Ragability**（LREC 2026） | 选哪种 RAG 范式/模型、是否检索；同义问法/措辞变化下的稳定性与成本 | 我们现有 rule/llm 改写只看 300 条 clean BEIR 不够；需要**查询扰动下稳定性 + 检索决策翻转 + 成本**评测 |
| **RAG 评判器/奖励与可信安全** | **RAG-RewardBench**（ACL 2025 Findings，评 RAG 评判器偏好）；**Towards Trustworthy RAG: A Survey**（ACM 2026）；2026 年多篇综述（Knowledge-Oriented RAG，ACM TOIS 2026；RAG in the Agentic Era，arXiv:2611.30181） | 评裁判/奖励模型本身（引用、拒答、冲突条件下的偏好）、幻觉传播、记忆投毒、检索错位、工具链安全 | 我们已发现“自建 evidence/裁判可能自证”；2026 趋势正是**评测器本身要被评测 + 引用/拒答/安全独立校验**；LLM judge 必须人工校准 |
| **RAG 与其他范式实证审计** | **Is GraphRAG Needed?**（arXiv:2606.25656，2026-06，9 种 RAG/Graph/Agentic 方案对比 + 上下文优化）；各类 chunking/embedding 复现审计（如语义分块未必更好） | 在统一基线与成本下重新验证 GraphRAG/语义分块/长上下文等流行技巧；关注检索–生成 gap | 不要盲信新名词；我们的 A/B 消融（固定 doc/样本/成本）思路是对的，但需要更可信金标、更多独立题与外部集 |

**结论**：
- **“前沿不在 RAG”是误读**：经典“vector top-k + prompt”确实不再新鲜，但 RAG 演化为 **Agentic RAG / 深度研究 / 多模态文档 RAG / 图检索 / 动态知识 / 证据覆盖与引用 / 评测器评测**；2026 年新论文和新 benchmark 很多（多为预印本/新发布，需筛选质量、许可和复现性）。
- **为什么上一轮仍列 24/25 年数据集**：那些是成熟稳定、可复现、许可较清楚的基线（比如 GaRAGe、CFEVER、MultiHop-RAG、CRAG），适合我们先补“证据/答案/引用/中文”；2026 的新集（EnterpriseRAG-Bench、RedQA、ViDoRe V3、RAGStress 等）更适合作为下一阶段前沿补充，不要直接把未复现的预印本当门禁。

## 3. 结论

1. **“原始数据标准答案只有 doc 级”是对的**（BEIR SciFact 官方 test qrels 只给 doc 相关性）；但**不是所有指标都错**：官方 qrels 上的 doc 级 nDCG@10/Hit/Recall/MRR 对“文档检索”有效，标准公式也不是自创。
2. **“这么多评测基本全是错的、全不准”表述过重**：准确表述是——**把自建 evidence/切片/Q3/工程指标当官方准确性，或用 BEIR SciFact 的 300 条英文科学摘要来证明中文业务/答案证据/引用/生产质量，是不合理且不可信的**；这些指标只能作工程诊断。
3. **更好的评测集确实有**，但没有单一“万能更好集”：
   - 最快且最贴合当前 300 题：**SciFact 原始 rationale 证据句**（人工证据句，same corpus/claims）；
   - 英文证据/grounding/引用/拒答：**GaRAGe**（首选）+ **ALCE** + **MultiHop-RAG**；
   - 中文句子级证据：**CFEVER dev** + 内部中文业务人工证据金标；中文引用：**CiteCheck**；中文检索：**C-MTEB/T2Retrieval/DuRetrieval**；中文 RAG 端到端：**CRUD-RAG/RGB/Loong**；
   - RAG 端到端真实性/鲁棒性：**CRAG** + **RAGBench**。
4. **建议路线**：保留 BEIR SciFact 作 doc 级检索能力基准（明确定位）→ 立刻用 SciFact rationale 替换自建证据金标做对照 → 增设 GaRAGe/CFEVER dev 等证据级与 CRAG/RAGBench 端到端评测 → 建立内部中文业务证据金标与 holdout 作为最终验收依据；许可证和污染风险先核对再接入。

## 4. 参考链接（调研来源）

- SciFact 原始数据/论文：<https://allenai.org/data/scifact>、<https://huggingface.co/datasets/allenai/scifact>、<https://aclanthology.org/2020.emnlp-main.609/>；本地许可证说明：`eval_datasets/beir-scifact/LICENSE-NOTICE.md`
- GaRAGe（ACL 2025 Findings）：<https://huggingface.co/datasets/AmazonScience/GaRAGe>、<https://arxiv.org/abs/2506.07671>、<https://github.com/amazon-science/GaRAGe>
- MultiHop-RAG（COLM 2024）：<https://huggingface.co/datasets/yixuantt/MultiHopRAG>、<https://arxiv.org/abs/2401.15391>、<https://github.com/yixuantt/MultiHop-RAG>
- CFEVER（AAAI 2024）：<https://huggingface.co/datasets/IKMLab-team/cfever>、<https://github.com/IKMLab/CFEVER-data>、<https://arxiv.org/abs/2402.13025>
- CRAG（NeurIPS 2024 D&B）：<https://arxiv.org/abs/2406.04744>、<https://github.com/facebookresearch/CRAG>
- RAGBench（2024）：<https://arxiv.org/abs/2407.11005>
- ALCE（EMNLP 2023）：<https://arxiv.org/abs/2305.14627>、<https://github.com/princeton-nlp/ALCE>
- RGB（AAAI 2024）：<https://arxiv.org/abs/2309.01431>、<https://github.com/chen700564/RGB>
- CRUD-RAG（TOIS 2024）：<https://github.com/IAAR-Shanghai/CRUD_RAG>、<https://arxiv.org/abs/2401.17043>
- CiteCheck（2025）：<https://arxiv.org/abs/2502.10881>、<https://github.com/xzy-xzy/CiteCheck>
- C-MTEB / T2Ranking：<https://github.com/THUIR/T2Ranking>；MTEB 评测集列表见 EvalScope/MTEB 文档
- Loong（EMNLP 2024）：<https://arxiv.org/abs/2406.17419>
- BioASQ：<https://www.bioasq.org/>
- 2026 新增参考：EnterpriseRAG-Bench（arXiv:2605.05253 / `onyx-dot-app/EnterpriseRAG-Bench`）、RAGRouter-Bench（arXiv:2602.00296）、StratRAG（arXiv:2604.22757）、RAGStress（arXiv:2610.04691）、Legal RAG Bench（arXiv:2603.01710）、MKG-RAG-Bench（arXiv:2606.26458）、ViDoRe V3（arXiv:2601.08620）、LiveRAG（SIGIR 2026）、Is GraphRAG Needed?（arXiv:2606.25656）、Awesome-RAG-Datasets 2025–2026 索引（2026-11-18 更新）
