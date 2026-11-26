# 02 — RAG 检索增强系统（校招方向调研）

> 本调研为校招选题服务：评估「RAG 检索增强生成」方向能否体现硬核技术能力、对标大厂搜索/知识库/RAG 团队需求、面试可聊性、以及是否契合 agent-server 现有技术栈（Milvus + RagRetriever + LLM）。
> 调研信息截至 2026-11，重点覆盖 2025–2026 最新业界进展。

---

## 0. 一句话结论

**RAG 是校招含金量「极高」的方向**：它同时考验「检索算法 + 系统工程 + 评测方法论」三类能力，是字节/阿里/腾讯/百度/Google 搜索与知识库团队的**刚需技能**；且 agent-server 已有 `RagRetriever`（Milvus 向量检索 + user 过滤）这一可直接深化的起点。它不是"烂大街的通用问答"，而是可以从"向量检索"一路深挖到"混合检索 + 重排 + GraphRAG + RAGAS 评测"的**可验证、可量化、可展示**的硬核方向。

---

## 1. 方向定义与边界

### 1.1 RAG 是什么

RAG（Retrieval-Augmented Generation，检索增强生成）由 Meta AI 于 2020 年在论文《Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks》中正式提出。其本质是**两段式架构**：

1. **检索段（Retriever）**：从外部知识库中，用信息检索（IR）技术召回与用户查询最相关的若干文档片段（chunk）。
2. **生成段（Generator）**：把召回的片段作为「上下文/证据」拼进 Prompt，交给 LLM 生成有依据、可溯源的回答。

```mermaid
flowchart LR
    A["用户查询 Query"] --> B["查询向量化<br/>Embedding"]
    B --> C["向量检索<br/>Milvus / ANN"]
    C --> D["Top-K 候选片段<br/>Chunks"]
    D --> E["重排 Rerank<br/>(可选)"]
    E --> F["拼装 Prompt<br/>(上下文 + 问题)"]
    F --> G["LLM 生成<br/>带引用的回答"]
    G --> H["用户 + 溯源引用"]
```

### 1.2 RAG 解决的问题

LLM 有三大固有缺陷，RAG 是解决它们的**基础设施级方案**：

| 缺陷 | RAG 的解法 |
|---|---|
| **幻觉（Hallucination）**：参数化记忆会自信地编造事实 | 检索真实文档作为证据，生成被「接地（grounding）」到外部数据，2025–2026 研究报告称 grounding 可将幻觉率降低 42–68% |
| **知识时效性**：训练数据有截止时间 | 外部知识库可实时更新，无需重新训练/微调 |
| **私有/领域知识**：企业专有文档不在通用模型参数里 | 用向量库索引企业知识，做权限隔离的私有检索 |

### 1.3 为什么 RAG 是 Agent 的基础能力

这是本方向校招叙事最核心的一句话：**RAG 不是独立产品，而是 Agent 的「记忆」与「上下文引擎」**。

2025 年 RAGFlow 团队的年度回顾《从 RAG 到 Context》给出了清晰论断：Agent 运行所需的上下文由三大数据源构成——① 企业私有文档（即 RAG）、② 对话历史与状态（即 Memory）、③ 工具描述（即工具检索）。三者的底层都是「检索」，所以 RAG 演进为支撑所有上下文组装需求的 **Context Engine（上下文引擎）**。

> 面试可聊点：RAG 是 Agent 的"记忆中枢"，agent 的每次工具调用、每次推理，本质都在消费一个「由检索组装出来的上下文」。谁掌握了检索质量，谁就掌握了 Agent 回答的上限。

### 1.4 方向边界（本调研聚焦什么）

- **聚焦**：检索段的技术深度（混合检索、重排、查询改写、GraphRAG、评测）+ 工程落地（chunking、索引、多租户隔离）。
- **不聚焦**：底层 embedding 模型预训练、LLM 本身训练、纯学术信息检索（IR）理论。
- **边界红线**：RAG 不等于"通用问答"，避开"烂大街的 RAG 知识库 Demo"——校招差异化来自检索算法深度与可量化评测。

---

## 2. 业界最新研发进展（2025–2026）

### 2.1 混合检索成为标配

**2023 年 RAG = Vector Search；2025 年 RAG = Hybrid Search（BM25 + Dense + Sparse）+ Rerank。**

纯向量检索有两个致命盲区：① 专有名词/精确编号（如"错误码 0x80040111"、"iPhone 16 Pro Max 1TB"）容易被强语义淹没；② 向量是对句子的有损压缩，精确关键词匹配能力弱。业界结论：

- **BM25（稀疏/关键词）+ 向量（稠密/语义）双路召回**已是企业默认基准配置，用加权融合公式 `H = (1−α)·K + α·V` 或 **RRF（Reciprocal Rank Fusion）** 融合。
- 数据支撑：某金融知识库项目联合召回使 **Top100 召回率提升 23%**，99 分位延迟控制在 120ms；Zylos 报告称 Dense+Sparse 混合检索 top-1 recall 达 53.4%（纯 dense 仅 48.7%）。

### 2.2 GraphRAG：从"语义相似"到"关系推理"

微软 GraphRAG（2024 开源，2025-02 发布 1.0）是 2025 年最重要的进展之一。核心思路：不止存 chunk，还把文档里的**实体 + 关系抽取成知识图谱**，用 **Leiden 算法做社区发现**，为每个社区生成结构化摘要。检索时提供两种模式：

- **Local Search**：实体聚焦的精确问答。
- **Global Search**：基于 MapReduce 的跨文档全局综述（如"整本书的核心主题"），这是对 Naive RAG 最大的能力增量。

索引管线五步：文档分块 → 实体抽取 → 关系抽取 → Leiden 社区检测 → 社区摘要生成。

**代价要讲清楚（面试深度点）**：GraphRAG 索引阶段 LLM 调用量显著高于标准 RAG，每份社区报告约消耗 5000 tokens，复杂关系查询推理时间 4–8 秒，成本约为标准 RAG 的 **3 倍**。所以 GraphRAG 不是替代、而是"关系型领域 + 有评估"时才引入。

### 2.3 Rerank（重排）不可省略

用 Cross-Encoder 对 Top-K 候选做二次精排，把最相关的 5–10 条送到 LLM。业界共识：**Reranking 是 non-negotiable 的，可降低 35% 幻觉率**。主流做法：

- **Cross-Encoder reranker**（如 BAAI/bge-reranker-base、bge-reranker-v2-m3）：query-doc 对联合打分，精度高、单对约 0.9ms（fp16）。
- **迟交互（Late Interaction）模型 ColBERT 系**：召回与精排的中间态，把"一句话一个向量"升级为"每个 token 一个向量"，用 MaxSim 打分。BGE-M3 原生支持稠密+稀疏+ColBERT 三种检索方式。

### 2.4 长上下文对 RAG 的冲击（重要争论）

2025 年初"RAG 已死"论调甚嚣尘上（Claude 200K、GPT 128K 上下文）。但一年后结论清晰：**长上下文与 RAG 不是替代，而是互补**。

- 长上下文的问题：处理 100K 上下文的成本是 RAG 的 **20–100 倍**；存在 **Lost in the Middle（中间信息丢失）** 现象；企业知识库 TB 级、文档数以万计、需实时更新与权限管控时，"全塞进上下文"既不经济也不现实。
- 数据：某云厂商 GPU 集群处理 64K tokens 推理成本是 32K 场景的 **3.2 倍**，效果提升不足 15%。
- 结论：**长上下文解决"能不能放进去"，RAG 解决"该放什么进去"**。RAG 反而从"知识库问答工具"演进为 AI Agent 的数据基座，2025 年企业采用 RAG 比例已达 75%。

### 2.5 Agentic RAG 与 RAR（检索增强推理）

RAG 从"被动查询"向"主动推理"演进：

- **RAR（Retrieval-Augmented Reasoning）**：闭环的「检索 → 推理 → 再检索 → 再推理」，模型主动判断信息是否缺失、发起新查询、修正查询方向。代表工作：Self-RAG（学习何时检索/何时批判）、CRAG（检索评估器，质量不足时触发纠错与补充搜索）、ReSearch（把搜索变成可学习的推理循环）。
- **Agentic RAG**：Agent 自主决定何时检索、选择查向量库还是关键词/外部搜索、评估检索结果质量并调整策略重试。
- 代价要讲清楚：Agentic 思路每次决策都调 LLM，成本是传统 RAG 的 **3–5 倍**，且 LLM 决策稳定性不足。务实建议：预定义几种检索策略 + 轻量级分类器选择，而非每次深度思考。

### 2.6 Memory 层超越 RAG 的趋势

2025 年 Memory 成为独立热门话题，但技术本质与 RAG 无异——**存储、索引、检索历史交互信息，是针对"对话日志"这一特定数据源的专门检索系统**。三种记忆协同：

- 短期记忆：当前 Working Context；
- 情节式记忆（Episodic）：用户历史交互记录，向量召回；
- 语义记忆（Semantic）：提炼出的长期知识总结。

> 校招叙事点：RAG 正被"Memory"和"上下文工程"这些更大的词收编，但底层检索能力不变——**能讲清楚"记忆系统本质上是 RAG 的特化"这一点，说明你理解了技术本质而非追逐名词。**

### 2.7 多模态 RAG

文档解析从"纯文本提取"走向"图文混排理解"：

- 第二代生成式 OCR（Nougat、OCR 2.0）显著提升泛化；MinerU、Docling、Marker 开源文档解析器成熟。
- 多模态嵌入（voyage-multimodal、Cohere Embed 4、jina-clip-v2）与视觉迟交互模型（**ColPali、ColQwen2.5、ColNomic**）兴起——把 PDF 页渲染成图、patch 级匹配，图表密集语料优势明显（代价：索引体积约 1.3GB/万页）。

---

## 3. 核心技术模块与核心功能

RAG 全链路可拆为八大模块，每一层都是一个可深挖的面试点：

```mermaid
flowchart TD
    subgraph 离线索引链路
        A1["文档解析<br/>PDF/Word/表格/扫描件"] --> A2["清洗与结构化<br/>保留标题/表格/阅读顺序"]
        A2 --> A3["切分 Chunking<br/>固定/递归/语义/父子块"]
        A3 --> A4["向量化 Embedding<br/>稠密 + 稀疏(BM25)"]
        A4 --> A5["建索引入库<br/>Milvus + 标量过滤"]
    end

    subgraph 在线检索链路
        B1["用户 Query"] --> B2["查询改写<br/>Query Rewrite / HyDE / 子问题拆解"]
        B2 --> B3["多路召回<br/>向量 + BM25 + 图"]
        B3 --> B4["融合<br/>RRF / 加权"]
        B4 --> B5["重排 Rerank<br/>Cross-Encoder / ColBERT"]
        B5 --> B6["上下文组装<br/>去重 + 截断 + 引用标注"]
        B6 --> B7["LLM 生成"]
    end

    subgraph 评测闭环
        C1["评测集构建"] --> C2["RAGAS / 离线指标"]
        C2 --> C3["回归与 A/B"]
        C3 -->|"反馈"| B2
    end

    A5 --> B3
    B7 --> C2
```

### 3.1 文档解析（Parser）

处理 PDF/Word/PPT/Excel/扫描件，保留结构信息（表格行列、标题层级、阅读顺序）。开源主力：**Docling**（IBM，2025 捐给 LF AI & Data 基金会，MIT 许可，4.1 万 Star）、**MinerU**（公式/中文优化好）、**Marker**（学术论文快而准）、**RAGFlow DeepDoc**（中文场景深度优化）。

### 3.2 切分 Chunking

**业界数据：Chunking 比检索方法选择更重要（正确切分可将准确率从 65% 提到 92%）。** 主流策略：

- **固定/递归切分**：按分隔符优先级（段落→句子）切，稳妥起点；
- **语义切分**：算相邻句子 embedding 相似度，在语义突变处下刀；
- **父子块（Parent-Child / Small-to-Big）**：检索用小块（匹配精度高）、生成用大块（上下文完整）——这是生产最推荐方案；
- **层级结构切分**：按标题层级切，把章节路径写进元数据。

### 3.3 向量化 Embedding

稠密向量（语义）+ 稀疏向量（关键词，如 BM25 权重）。多任务模型如 **BGE-M3**（稠密+稀疏+ColBERT 三合一）、jina-embeddings-v3（100+ 语言、8192 token、Matryoshka 套娃嵌入可截断维度）。

### 3.4 索引

向量库用 ANN 索引（HNSW/IVF/DiskANN/PQ 量化），标量字段（user_id、document_id、权限、密级）做 metadata 过滤。

### 3.5 混合检索（BM25 + 向量）

双路召回 + RRF 融合。关键：BM25 专有名词/缩写最强，向量语义理解强，两者互补是"企业默认基准配置"。

### 3.6 重排 Rerank

Cross-Encoder 或 ColBERT 对 Top-K 精排，把最相关 5–10 条送 LLM，降低噪声。

### 3.7 多路召回与查询改写

- **查询改写（Query Rewrite）**：把模糊/指代/口语化问题改写成可检索版本（低，早做）；
- **HyDE**：让模型先生成"假想答案"，用其 embedding 去检索（短查询/术语差异场景）；
- **多查询 / 子问题拆解**：复杂问题拆成多个子查询并行召回再融合；
- **RAG-Fusion**：多查询 + 倒排融合缓解单一查询表达不足。

### 3.8 评估

见第 7 节 RAGAS 详述。核心指标：Context Precision/Recall（检索质量）、Faithfulness/Groundedness（答案是否忠于证据、无幻觉）、Answer Relevance（是否切题）。

---

## 4. 技术难点

| 难点 | 具体问题 | 主流解法 |
|---|---|---|
| **切分策略** | 切太大匹配不准、切太小上下文不完整；语义边界断裂导致断章取义 | 父子块、语义切分、按结构切分 + 元数据 |
| **召回与精度平衡** | 召回不足漏答案 vs 召回过多塞噪声；"Lost in the Middle" | 混合检索 + Rerank + 上下文压缩 |
| **幻觉** | 即便有检索，LLM 仍可能无视证据自由发挥 | RAGAS Faithfulness 评测、强制引用、grounding |
| **长文档** | 表格/图表/跨页元素丢失；全局性问题（"整本书主题"）单次 Top-K 难覆盖 | 布局模型解析、RAPTOR 分层摘要、GraphRAG 全局搜索 |
| **多模态** | 图文混排、扫描件、公式、密集表格 | MinerU/Docling + VLM、ColPali 视觉迟交互 |
| **成本** | GraphRAG 3 倍成本、Agentic RAG 3–5 倍成本、长上下文 20–100 倍成本 | 分级路由、轻量分类器、缓存（KV-Cache 命中率成为工程指标） |
| **评测** | 检索质量/生成质量两套指标；人工评分贵且慢 | RAGAS 无参考自动评估、TREC RAG 赛道基准 |
| **权限与多租户** | 向量库过滤 ≠ 输出安全 | RBAC + metadata 过滤 + Prompt 防御 + 输出过滤 |

> 校招亮点：**多租户隔离**是 agent-server 已实现、且大厂企业知识库团队极其看重的一个点——"向量库权限 ≠ 输出安全"这句话能直接体现系统思维。

---

## 5. 关键框架 / 论文 / 开源项目

### 5.1 编排框架

| 框架 | 要点 |
|---|---|
| **LangChain** | RAG 编排事实标准，文档加载器/切分器/检索器抽象齐全，生态最大 |
| **LlamaIndex** | 数据框架，主打"数据 + 索引"，对 RAPTOR/知识图谱/父子块等高级索引支持好 |
| **Haystack** | 老牌检索问答框架，模块化 pipeline，生产倾向 |

### 5.2 高级检索方法

| 项目/论文 | 要点 |
|---|---|
| **GraphRAG（微软）** | 知识图谱 + 社区摘要，Local/Global 双模式，2025-02 发布 1.0 |
| **RAPTOR** | 文档树形摘要结构，多粒度检索，应对全局总结类问题 |
| **LightRAG** | 轻量 GraphRAG，图结构 + 双层检索，成本低于 GraphRAG |
| **HippoRAG** | 神经科学启发的"海马体索引"，多跳问答 |
| **ColBERT / ColBERTv2** | 迟交互范式，token 级 MaxSim 匹配，残差压缩 |
| **Self-RAG / CRAG** | 学习何时检索、批判检索质量、纠错回退 |

### 5.3 向量数据库

| 数据库 | 要点（2025 横向对比） |
|---|---|
| **Milvus** | 企业级分布式，索引最丰富（HNSW/IVF/DiskANN/GPU），百亿级集群，社区 26.2k Star；agent-server 已在用 |
| **Qdrant** | 高性能开源，Rust 实现，P99 延迟 45ms，原生稀疏向量 + 量化 |
| **Weaviate** | 混合检索（稠密+稀疏）原生支持最佳，知识图谱融合 |
| **Pinecone** | 云原生 SaaS，托管省运维 |
| **FAISS（Meta）** | 非 DB，纯库，索引算法最多 + GPU 加速，需自行封装 |

> 关键对比点（面试）：Milvus 在稀疏向量原生支持上曾晚于 Qdrant/Weaviate（截至 2025 部分资料仍标注"计划支持"），这是"为什么要在 Milvus 上补 BM25 混合检索"的一个现实动因——可用外部 BM25 索引（如 ES/自研）与 Milvus 向量结果做 RRF 融合。

### 5.4 Rerank / Embedding 模型

| 模型 | 要点 |
|---|---|
| **BGE-M3（BAAI）** | 稠密+稀疏+ColBERT 三合一，多语言，中文强 |
| **bge-reranker-base / v2-m3** | 中文场景性价比拐点，Cross-Encoder 重排 |
| **jina-embeddings-v3** | 100+ 语言、8192 token、Matryoshka 套娃嵌入 |
| **Cohere Embed / Rerank** | 商业 API，多语言质量高 |
| **ColQwen2.5 / ColPali / ColNomic** | 视觉迟交互，图文文档检索 |

### 5.5 评估框架与基准

| 框架/基准 | 要点 |
|---|---|
| **RAGAS** | Exploding Gradients 团队，无参考（reference-free）自动评估，RAG 事实标准 |
| **DeepEval** | 评测平台，指标丰富，CI 集成 |
| **TruLens** | 可观测 + 评估，trace 级 |
| **BEIR** | 零样本检索基准，覆盖生物医学/金融等 31 任务 |
| **TREC RAG 赛道（2024 起）** | 基于 MS MARCO，检索/生成/来源支持统一评估，学术权威 |
| **MTEB** | 嵌入模型通用评测基准 |

---

## 6. 大厂布局

| 大厂 | 团队/产品 | RAG 相关布局 |
|---|---|---|
| **字节跳动** | Coze 扣子（Agent 开发平台）、豆包 | 知识库作为 Agent 内置模块，文档向量存储 + 检索编排一体化 |
| **阿里巴巴** | 阿里云百炼平台、通义千问 | 百炼将知识库作为检索增强模块，补充大模型对企业专有知识的理解 |
| **腾讯** | 腾讯云智能体开发平台（TCADP，原大模型知识引擎）、元宝 AI 搜索团队 | 整合行业领先 RAG 技术；元宝搜索做 RL-Based Planner/Retriever（用检索排序反馈学习 query 拆解与 embedding/ranking） |
| **百度** | 千帆平台、文心一言 | 千帆知识库 + 检索增强，服务企业客户 |
| **Google** | Vertex AI Search / RAG Engine、Gemini | Vertex AI RAG Engine 全托管（Gemini Embedding + 向量存储 + grounding）；Gemini API File Search（2025-11）；Vertex AI Search 客户 CTR 提升 12% |
| **Meta** | FAISS、RAG 论文开源 | RAG 提出者；FAISS 是向量检索基础设施 |

> 校招叙事点：RAG/知识库是**每家大厂云 + 大模型团队都在做的基础设施级能力**，岗位从"搜索算法"到"知识库后端"到"Agent 平台"都有对口，需求面极广。

---

## 7. 校招能力体现与面试可聊点

这个方向能让候选人证明三类能力：

1. **检索算法能力**：理解 BM25/向量/ColBERT 的本质差异，会做混合检索 + RRF 融合 + Rerank，能用 Recall@K / nDCG / MRR 量化检索质量。
2. **系统工程能力**：异步摄取 pipeline（解析→切分→embedding→双写）、多租户隔离、Pulsar 任务队列、Redis 进度流、一致性保证（Milvus Strong + PG 双写）。
3. **评测方法论能力**：构建评测集、RAGAS 指标、A/B 对比、回归闭环——这是大厂评测组/知识库团队最看重的"工程科学化"素养。

**可深入聊的面试点**（每个都能讲出层次）：

- "为什么纯向量检索不够？" → BM25 精确匹配 + 语义向量的互补 → 混合检索。
- "混合检索怎么融合？" → 加权 vs RRF，各自的数学含义与适用场景。
- "chunk 怎么切？" → 父子块、语义切分、重叠，为什么切分比检索方法更影响效果。
- "Rerank 为什么必要？" → Cross-Encoder vs Bi-Encoder 的精度/成本权衡，ColBERT 迟交互。
- "GraphRAG 什么时候用？" → 关系型领域 + 有评估才引入，成本 3 倍，Local/Global 两种查询。
- "长上下文会取代 RAG 吗？" → 不替代，成本 20–100 倍 + Lost in the Middle，"放什么"vs"放不放得下"。
- "多租户怎么做？" → 向量库 metadata 过滤 + 输出层防御，权限 ≠ 安全。
- "怎么证明你的系统好？" → RAGAS 指标 + 评测集 + 回归闭环。

---

## 8. 与现有技术栈的契合度

agent-server 已有 RAG 全链路骨架，契合度**极高**：

| 现有能力 | 位置 | 可深化方向 |
|---|---|---|
| **RagRetriever**（向量检索 + user 过滤） | `apps/rag-server/src/rag_server/shared/retrieval.py` | 加混合检索、Rerank、查询改写、多路召回 |
| **MilvusVectorStore**（封装 search/upsert/delete） | `packages/agent-core/src/agent_core/vector.py` | 加稀疏向量、RRF 融合、更细粒度过滤 |
| **文档摄取 pipeline**（解析→切分→embedding→双写） | `modules/documents/ingestion.py` | 升级 chunking（父子块/语义切分）、多格式解析 |
| **LlmClient**（embed + chat） | `agent_core/llm.py` | 换更强 embedding（BGE-M3）/ reranker |
| **Pulsar 异步队列 + RunEngine 事件溯源** | `agent_core/queue.py`、`run_engine.py` | 摄取/评测任务编排、进度可观测 |
| **Redis pub/sub + SSE** | 事件流 | 评测进度实时可见 |
| **多租户 + JWKS** | `agent_core/auth.py` | 企业级隔离，直接是面试加分项 |

**现状定位**：当前实现是"Naive RAG"——单一向量检索（COSINE，nomic-embed-text，chunk_size=800/overlap=100，top_k=6），**没有混合检索、没有 Rerank、没有查询改写、没有评测**。这正是本方向最有利的地方：**骨架已经搭好，从"Naive RAG"到"生产级 RAG"的每一层优化，都是一个可独立演示、可量化收益的亮点**。

---

## 9. 可落地的 Demo 设想

按"投入产出比"从低到高排序，每个都能做成**可演示 + 可量化**的成品：

### Demo 1：混合检索对比看板（低投入，最高性价比）

在现有 RagRetriever 上并行加一路 BM25（可用 ES 或自研倒排），做 RRF 融合，然后做一个对比页：

- 输入一批构造好的查询（专有名词、精确编号、语义模糊三类），分别展示「纯向量」「纯 BM25」「混合」三路召回结果。
- 用 **Recall@K / nDCG / MRR** 量化，输出对比表格/雷达图。
- **亮点**：用真实数字证明"混合检索 > 纯向量"，这是面试现场最有说服力的一页。

### Demo 2：Rerank 效果演示

在召回后加 bge-reranker 精排，展示"重排前后 Top-5 顺序变化 + 答案质量提升"，并量化幻觉率下降。

### Demo 3：RAGAS 评测看板（中投入，体现评测方法论）

用 RAGAS 对系统做四维评估（Context Precision/Recall、Faithfulness、Answer Relevance），做成一个可跑回归的评测看板：

- 自建一个小评测集（含长尾查询、模糊查询、边界情况）。
- 每次改动（换 chunk 策略、加 rerank）跑一遍评测，输出分数变化。
- **亮点**：直接证明"工程科学化"素养，对标大厂评测组。

### Demo 4：GraphRAG 对比（中高投入，体现前沿理解）

在现有向量检索之外，用轻量方案（如 LightRAG 或自实现实体抽取）做一个图增强检索，对比"向量 RAG vs GraphRAG"在**全局性问题**（如"这批文档的整体主题是什么"）上的差异。

### Demo 5：Agentic RAG（高投入，体现 Agent 理解）

让 agent 自主决策何时检索、选择检索策略、评估检索质量并重试，结合已有的 RunEngine 事件溯源展示"检索-推理-再检索"的闭环过程可视化。

> 推荐组合：**Demo 1 + Demo 3 是校招性价比最高的组合**——混合检索对比证明"检索算法能力"，RAGAS 看板证明"评测方法论"，且都复用现有 Milvus/RagRetriever，投入可控、成果可量化。

---

## 10. 结论：校招含金量评估

| 维度 | 评估 |
|---|---|
| **大厂需求** | 🟢 极高——搜索/知识库/RAG 团队刚需，每家云厂商都在做，岗位面广 |
| **能力体现** | 🟢 极高——同时覆盖检索算法 + 系统工程 + 评测方法论三类硬能力 |
| **技术深度** | 🟢 极高——从 Naive RAG 到混合检索/Rerank/GraphRAG/Agentic RAG 层层可深挖 |
| **面试可聊性** | 🟢 极高——"为什么向量不够""RRF 原理""父子块""长上下文不取代 RAG"都是高频题 |
| **Demo 可行性** | 🟢 极高——骨架已搭好（Milvus + RagRetriever），优化成果可量化、可演示 |
| **契合现有代码** | 🟢 极高——直接在现有 RagRetriever 上深化 |

**综合结论**：RAG 检索增强是 agent-server 技术栈上**复用度最高、含金量最高、可验证性最强**的校招方向之一。唯一要警惕的是"做成烂大街的通用知识库问答"——差异化来自三点：① 检索算法深度（混合检索 + Rerank + 可量化对比）、② 评测闭环（RAGAS + 回归看板）、③ 多租户系统设计（权限隔离）。把这三件事做实，就是一个能让面试官眼前一亮、且能聊出深度的硬核项目。

---

## 附：调研信息来源（2025–2026）

- RAGFlow《从 RAG 到 Context：2025 年度回顾》
- 微软 GraphRAG 实践应用白皮书（2025-01，52 页）
- 百度智能云 2025 RAG 技术演进系列
- Google Cloud：RAG → GraphRAG → Agentic RAG 演进、Vertex AI RAG Engine
- 腾讯云元宝 AI 搜索团队实践（RL-Based Planner/Retriever）
- Zylos《RAG Architectures 2025》
- UTokyo TREC 2025 RAG Track（HyDE + Sparse-Dense + LLM Reranking）
- RAGAS / DeepEval / TruLens 官方文档
- 向量数据库横向评测（Milvus/Qdrant/Weaviate/Pinecone，2025）
