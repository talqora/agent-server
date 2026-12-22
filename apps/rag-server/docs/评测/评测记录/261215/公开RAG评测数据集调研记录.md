# 公开 RAG 评测数据集调研记录

> 术语看不懂时先查：[`术语表.md`](../术语表.md)。
>
> 调研日期：2026-12-16  
> 目的：补齐本项目 capability/RAG 评测时可用的公开数据源；作为 `../../../research/eval/19-Agent与RAG评测方法及框架.md` 与 [`优化方案与逻辑理由.md`](./优化方案与逻辑理由.md) 的配套调研记录，不替代私有评测集。

## 1. 先按评测层分类

| 类型 | 典型数据集 | 适合回答的问题 |
|---|---|---|
| 端到端 RAG QA | CRAG、CRUD-RAG、RGB、RAGBench | 检索+生成整体效果、拒答、噪声/反事实、信息整合 |
| 幻觉/忠实性 | RAGTruth、RAGBench（TRACe） | 回答是否有依据、是否编造/矛盾、细粒度引用 |
| 多跳推理 | MultiHop-RAG、CRAG | 跨文档/多跳问题、支撑证据检索、缺失答案 |
| 纯检索排序 | BEIR、MIRACL、C-MTEB/Retrieval、T2Ranking、DuRetrieval | embedding/召回/排序：Recall@k、MRR、nDCG |
| 领域专项 | FinanceBench、MIRAGE、LegalBench-RAG | 长文档/专业文档检索与问答设计参考 |
| 小型示例 | rag-mini-wikipedia、RAGAS amnesty_qa | 快速跑通评测链路/演示，不适合做严肃基准 |

## 2. 端到端 RAG 与生成评测集

| 数据集 | 语言/规模 | 主要测什么 | 获取地址 | 备注 |
|---|---|---|---|---|
| **CRAG** | 英文；4,409 QA，5 领域、8 类问题；Web/KG mock API | 事实问答、实体冷热度、时效性、缺失信息/拒答 | [GitHub](https://github.com/facebookresearch/CRAG/) / [arXiv:2406.04744](https://arxiv.org/abs/2406.04744) | 形态接近真实 RAG；CC BY-NC 4.0（非商用） |
| **CRUD-RAG** | 中文；80,000+ 新闻文档；Create/Read/Update/Delete 四类任务 | 续写、问答、摘要、幻觉修正；检索器/切分/上下文长度/LLM 全链路 | [GitHub](https://github.com/IAAR-Shanghai/CRUD_RAG) / [arXiv:2401.17043](https://arxiv.org/abs/2401.17043) | Apache 2.0；官方评估指标含 BLEU/ROUGE/BERTScore 与 RAGQuestEval |
| **RGB** | 中英双语；四个 testbed | 噪声鲁棒性、负样本拒答、信息整合、反事实鲁棒性 | [GitHub](https://github.com/chen700564/RGB) / [arXiv:2309.01431](https://arxiv.org/abs/2309.01431) | CC BY-NC-SA 4.0（非商用）；正好补我们 RAG 短板 |
| **RAGBench** | 约 10 万条样例，5 个行业领域 | TRACe：上下文利用率、相关性、忠实性、完整性等可解释指标 | [HuggingFace](https://huggingface.co/datasets/rungalileo/ragbench) / [arXiv:2407.11005](https://arxiv.org/abs/2407.11005) | 以 HF 数据卡许可为准；适合参考指标口径/英文评测 |
| **RAGTruth** | 英文；近 1.8 万条模型回复，人工词级标注 | RAG 幻觉检测（无依据/与上下文矛盾）、faithfulness 评估 | [GitHub](https://github.com/ParticleMedia/RAGTruth) / [arXiv:2401.00396](https://arxiv.org/abs/2401.00396) | 可用于设计中文幻觉/引用校验的标注口径 |
| **MultiHop-RAG** | 英文新闻语料；多跳查询+答案+支撑证据 | 多跳检索、证据检索、跨文档推理 | [GitHub](https://github.com/yixuantt/MultiHop-RAG) / [arXiv:2401.15391](https://arxiv.org/abs/2401.15391) | 适合参考多跳/证据类用例设计 |

## 3. 纯检索评测集（测 embedding / Recall / 排序）

- **BEIR**：18 个跨领域零样本检索数据集，英文为主，检索基线常用：[arXiv:2104.08663](https://arxiv.org/abs/2104.08663)
- **MIRACL**：18 种语言（含中文）Wikipedia 检索，人工 query 与相关性标注，Apache 2.0：[HuggingFace](https://huggingface.co/datasets/miracl/miracl) / [arXiv:2210.09984](https://arxiv.org/abs/2210.09984)
- **C-MTEB / Retrieval（中文）**：常用子集
  - `C-MTEB/T2Retrieval`：T2Ranking 中文段落排序（[T2Ranking 论文](https://arxiv.org/abs/2304.03679)）
  - `C-MTEB/DuRetrieval`：DuReader_retrieval 中文检索
  - `C-MTEB/MMarcoRetrieval`：mMARCO 中文检索
  - `C-MTEB/MedicalRetrieval`、`EcomRetrieval`、`CmedqaRetrieval`、`CovidRetrieval` 等领域子集
  - HuggingFace 组织：<https://huggingface.co/C-MTEB>
- **T2Ranking**：30 万+真实中文查询、200 万+互联网段落、4 级相关性标注：[arXiv:2304.03679](https://arxiv.org/abs/2304.03679)
- 经典开放域 QA/检索：MS MARCO、Natural Questions、HotpotQA、2WikiMultiHopQA、MuSiQue

> 检索集通常给 `corpus + queries + qrels`，只能直接算 Recall@k / MRR / nDCG；要测回答质量需另配 QA/生成评测。

## 4. 领域专项与小型示例

| 数据集 | 内容 | 链接 |
|---|---|---|
| **FinanceBench** | 10,231 道美国上市公司公开财报问答，含答案与证据 | [HuggingFace](https://huggingface.co/datasets/PatronusAI/financebench) / [arXiv:2311.11944](https://arxiv.org/abs/2311.11944) |
| **MIRAGE** | 医学 RAG 基准：5 个医学 QA 数据集、7,663 题 | [arXiv:2402.13178](https://arxiv.org/abs/2402.13178) |
| **LegalBench-RAG** | 法律检索基准：6,858 组 QA、约 7,900 万字符语料，强调精确片段检索 | [arXiv:2408.10343](https://arxiv.org/abs/2408.10343) |
| **rag-mini-wikipedia** | 918 个 QA + 约 3,200 段 Wikipedia 文本；小型冒烟集 | [HuggingFace](https://huggingface.co/datasets/rag-datasets/rag-mini-wikipedia)（许可需看数据卡） |
| **RAGAS amnesty_qa** | English/Hindi/Malayalam，各版本 20 条；RAGAS 官方演示数据 | [HuggingFace](https://huggingface.co/datasets/explodinggradients/amnesty_qa)（Apache 2.0） |

另外 **RAGAS TestsetGenerator、DeepEval Synthesizer、LlamaIndex 合成数据**可从自有文档生成候选 QA，但属于**合成数据**，只能用于 dev 起步，必须人工审核，不能直接充当可信 holdout/金标准。

## 5. 对本项目的选型建议

优先级从高到低：

1. **中文检索层**：`C-MTEB/T2Retrieval` 或 `C-MTEB/DuRetrieval`（必要时加 MIRACL 中文子集）；评估 embedding + Milvus 召回与排序，指标用 Recall@k / MRR / nDCG，不再用单一关键词命中去重。
2. **中文端到端**：**CRUD-RAG**（8 万+新闻文档，覆盖切分/检索/问答/改写/摘要）+ **RGB 中文子集**（噪声鲁棒、负样本拒答、信息整合、反事实鲁棒）；这两者最贴近我们当前能力缺口。
3. **忠实性/幻觉**：参考 **RAGTruth / RAGBench** 的标注与指标设计，建设中文引用校验/faithfulness 评测（公开英文集可做对照，不要直接替代）。
4. **多跳/复杂 RAG**：参考 **CRAG / MultiHop-RAG** 的缺失信息、时效性、多跳证据设计，补充我们的 capability 集。
5. **领域设计参考**：FinanceBench / MIRAGE / LegalBench-RAG 用于参考长文档、专业文档的切分与证据定位，不直接迁移到制度问答。
6. **快速冒烟**：rag-mini-wikipedia、RAGAS amnesty_qa 只用于验证评测链路，不作为能力结论。

## 6. 落地方式与注意事项

**接入方式**

- 写转换器把公开集转成我们评测格式：`corpus -> 测试知识库/摄取`，`queries+qrels -> 检索指标`，`QA+gold answer -> 规则断言 + 独立裁判`；
- 检索指标与生成指标**分开报告**；公开集结果放在独立面板/标签，不与自有 `user-agent-quality-v1` 的回归分混成一个总分；
- 公开集只作为外部对照/dev，不进入我们的私有 capability holdout；按 `trials>=3`、带 CI/pass^k 的方式跑。

**注意事项**

- **许可**：CRAG 为 CC BY-NC 4.0、RGB 为 CC BY-NC-SA 4.0，商用需特别确认；CRUD-RAG 为 Apache 2.0、MIRACL 为 Apache 2.0、RAGAS amnesty_qa 为 Apache 2.0；其余以各自仓库/数据卡为准，使用前逐个核对；
- **数据污染**：公开集发布已久，可能已进入模型训练数据，只适合组件诊断/外部参照，不适合证明「能力 100%」；
- **分布不匹配**：多数是英文/通用新闻/百科/网页，缺少中文企业制度、知识库权限隔离、跨租户、群聊 @ 多发言人与业务口令等场景；核心私有能力与权限评测仍需自建；
- **格式差异**：有的是 QA+答案，有的是 corpus+qrels，有的是词级幻觉标注；接入前必须统一字段与判定口径，否则分数不可比。
