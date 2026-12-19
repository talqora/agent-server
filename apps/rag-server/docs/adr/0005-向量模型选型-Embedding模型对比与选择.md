---
title: "ADR 0005：向量模型选型——Embedding 模型对比与选择"
doc_type: adr
status: accepted
owner: agent-server
created: 2026-12-15
updated: 2026-12-16
tags: [adr, embedding]
---

# ADR 0005：向量模型选型——Embedding 模型对比与选择

> 背景：知识库 / RAG 的文本向量化（embedding）决策。结论先行：**本地开发默认 `nomic-embed-text`（768 维，Ollama），生产默认通义 `text-embedding-v3`（1024 维，DashScope），本地联调实际使用 `text-embedding-v4`（1024 维）；chat 与 embedding 通过 OpenAI 兼容协议分离为两个可独立替换的端点**。维度必须与 Milvus 的 `MILVUS_VECTOR_SIZE` 对齐；更换模型版本即使维度相同也必须重建集合重嵌入。
>
> 向量库（Milvus）见 [03 · 向量库选型：为什么是 Milvus](0003-向量库选型-为什么是Milvus.md)；etcd/对象存储见 [04 · 元数据存储选型：为什么 Milvus 使用 etcd](0004-元数据存储选型-为什么Milvus使用etcd.md)。
>
> 面向零背景读者：先讲清 embedding 在 RAG 里的作用，再看本项目真实配置与理由，最后对比业界前沿主流模型、迁移方法与评测建议。

---

## 1. 术语表

| 名词 | 大白话解释 |
|---|---|
| **Embedding / 向量化** | 把文本交给模型，输出一串固定长度的浮点数（如 1024 个）。语义越接近，向量在空间中越靠近。 |
| **向量维度（dim）** | 这串浮点数的个数。模型输出多少维，Milvus 集合向量字段就必须建多少维；改维度必须重建集合。 |
| **余弦相似度（COSINE）** | 衡量两个向量方向接近程度（看夹角，不看长度）。本项目 Milvus 使用 `COSINE` 检索度量。 |
| **上下文长度 / 最大输入 token** | embedding 模型单次能接收的最大 token 数；超过会被截断或报错。本项目 chunk 默认 800 字符，多数模型都覆盖。 |
| **MRL（Matryoshka Representation Learning）** | 让高维向量可截断成低维使用（如 1024→256），在存储/延迟与精度之间权衡。 |
| **指令前缀 / Instruction Aware** | 部分模型要求查询和文档加不同前缀或指令（如 E5 的 `query:` / `passage:`）才能发挥效果；用错会掉召回。 |
| **MTEB / C-MTEB** | 公开 embedding 评测榜单（多语言 / 中文）。适合初筛，不能替代业务语料上的召回评测。 |
| **RAG** | 检索增强生成：先从知识库召回相关片段，再连同问题交给 LLM 生成回答。embedding 决定“能不能召回对的片段”。 |
| **Rerank（重排）** | 在向量召回候选集上，用交叉编码器对 query+doc 逐个打分重新排序；通常比单纯换 embedding 更能提升最终相关性。 |
| **混合检索** | 同时用 dense 向量召回和 BM25/稀疏关键词召回，再融合排序；对专有名词、编号、英文缩写特别有效。 |
| **Naive RAG** | 只用纯 dense 向量 top_k、无混合、无 rerank、无查询改写的朴素 RAG，本项目目前处于这一阶段。 |

---

## 2. 大白话：embedding 在项目里起什么作用

### 2.1 写入侧

用户给 Agent 录入知识：

> “内部报销流程：单笔超过 5000 元需要部门总监审批，超过 20000 元需要财务总监审批。”

文档/文本被切成 chunk（默认 `chunk_size=800`、`chunk_overlap=100`）；对每个 chunk 调 embedding 模型，得到 1024 个浮点数；数值与 `agent_id`、`chunk_id`、`chunk_index` 一起写入 Milvus。正文权威仍在 PostgreSQL。

### 2.2 查询侧

群里有人 `@Agent` 问：“5000 块以上谁审批？”

1. 用**同一个 embedding 模型**把问题转成 1024 维向量；
2. Milvus 按 `agent_id == N` 过滤，算余弦相似度，返回 top 6 的 `chunk_id`；
3. 回 PostgreSQL 取原文，拼进 prompt 交给 LLM。

### 2.3 关键点：为什么必须“同一个模型”

向量空间由模型训练决定。把不同模型的向量放同一个集合，就像用两套不同语言的坐标去量同一张地图——维度相同也没用，余弦相似度失去意义。因此：

- **写入与查询必须使用同一个模型（含版本）**；
- **换模型 = 全量知识重新 embed 到新集合**，不能只改配置往旧集合混写。

---

## 3. 项目里的真实配置

### 3.1 配置矩阵

| 环境 | Chat 模型 / 端点 | Embedding 模型 / 端点 | 向量维度 | 说明 / 位置 |
|---|---|---|---|---|
| `settings.py` / `.env.example` 默认 | `qwen2.5:7b`，`http://localhost:11434/v1`（Ollama 兼容） | `nomic-embed-text`（复用 chat 端点） | `MILVUS_VECTOR_SIZE=768` | 本地开发兜底，无需 API Key；`settings.py:45-57`；`.env.example:23-47` |
| 本地实际 `.env`（未入库） | `deepseek-chat`，DeepSeek 端点 | `text-embedding-v4`，独立 DashScope 端点 | `1024` | DeepSeek 不提供 embedding API，embed 端点单独配置；`.env:24-37` |
| 生产 compose 默认 | `qwen-plus`，DashScope 兼容端点 | `text-embedding-v3`，DashScope 兼容端点 | `1024` | `docker/docker-compose.prod.yml:32-40`；`docker/.env.example:29-37` |
| 环境变量可覆盖 | `LLM_PROVIDER` / `LLM_BASE_URL` / `LLM_CHAT_MODEL` 等 | `LLM_EMBED_MODEL`、`LLM_EMBED_BASE_URL`、`LLM_EMBED_API_KEY` | `MILVUS_VECTOR_SIZE`、`MILVUS_COLLECTION` | 部署变量由 CI / `.env` 注入；`LLM_EMBED_BASE_URL` 缺省复用 chat 端点 |

### 3.2 客户端实现要点

- **OpenAI 兼容协议**：`LlmClient` 用 `openai.AsyncOpenAI` 分别构造 `_client`（chat）与 `_embed_client`（embedding）。`embed_base_url or base_url`、`embed_api_key or api_key`，缺省时复用 chat 端点，配置了独立值就分离。对应 `packages/agent-core/src/agent_core/llm.py:43-69`。
- **可独立替换**：chat 用 DeepSeek、embedding 用 DashScope 时互不影响；换 chat 厂商不会逼着换 embedding，反之亦然。
- **批量限制**：DashScope 批量 embedding 单次 input ≤ 10 条，超限直接 400。`LlmClient` 的 `embed_batch_limit` 默认 10，`embed()` 内部按该上限子分批顺序调用，并按响应 `index` 保序合并（`llm.py:164-185`）。因此环境变量 `EMBED_BATCH=16` 也不会真的把 16 条发给 DashScope。
- **应用侧批处理**：`settings.embed_batch` 默认 10；知识摄取按批 embed → 先写 PG chunk 拿 `chunk_id` → 批量 upsert Milvus（`modules/agents/ingestion.py:207-240`）。
- **计费**：embedding 只有输入侧 token（`prompt_tokens = total_tokens`，completion 记 0），走项目 `UsageReporter` 上报，计入 Agent 所有者用量。

### 3.3 与 Milvus 的联动约束

| 约束 | 代码行为 | 文件 |
|---|---|---|
| 维度一致 | `ensure_collection` 在集合已存在时读 `vector` 字段 dim，和配置 `milvus_vector_size` 不一致直接 `RuntimeError` 阻止启动 | `modules/agents/knowledge_store.py:102-128` |
| 一次只一个维度 | 一个集合 schema 固定一个 `dim`；不能混存 768 与 1024 | 同上 |
| 不校验模型身份 | schema 只有 `id/vector/agent_id/chunk_id/chunk_index`，没有 `embedding_model/model_version`；同维不同模型不会报错 | `knowledge_store.py:75-82` |
| 启动强依赖 | `build_core` 调 `ensure_collection`，Milvus 不可达或维度不匹配直接启动失败 | `context.py:59-66` |

---

## 4. 为什么当前这么选

### 4.1 本地开发：`nomic-embed-text`（768 维，Ollama）

- **理由**：Ollama 一条命令即可提供 OpenAI 兼容端点；零 API Key、零费用、可离线；适合协议联调、单测/E2E 的稳定环境；768 维比 1024 更省本地内存；支持 8192 上下文与 MRL 降维（模型卡：Apache 2.0）。
- **局限**：英文语料为主，**中文语义检索明显弱于中文专用/多语言模型**；它只适合本地开发/测试兜底，不代表生产效果。项目 `settings.py` 与 `.env.example` 保留它作为默认开发值，生产 compose 已默认切到通义 `text-embedding-v3`。

### 4.2 生产：通义 `text-embedding-v3`（默认）、本地联调 `text-embedding-v4`（1024 维，DashScope）

- **中文业务匹配**：知识库主要服务中文用户与中文群聊；通义 embedding 中文语义、多语言、国内合规与访问延迟都合适。
- **无需自建 GPU 推理**：通过 DashScope OpenAI 兼容端点调用，省去模型部署/扩缩容/推理运维；与项目生产 chat 默认 `qwen-plus` 同属阿里模型体系。
- **与项目架构契合**：OpenAI 兼容接口让本地 Ollama 与云端 DashScope 只差环境变量；1024 维与 `MILVUS_VECTOR_SIZE=1024` 对齐。
- **Embedding 独立端点**：本地 chat 用 DeepSeek（无 embedding API），embed 单独走 DashScope；这正是 `_embed_client` 存在的意义，也是未来换 embedding 厂商不必动 chat 的基础。
- **为什么不是别的商业/开源模型**：见 §5 对比。当前阶段“中文 + 无 GPU 运维 + 国内合规 + 快速接入”四个约束下，通义是综合成本最低的默认选择；若将来数据必须私有化或评测显示开源模型明显更优，可切 Qwen3-Embedding/BGE-M3（自部署）。

### 4.3 当前必须先知道的 4 个坑

1. **v3 与 v4 都是 1024 维，但向量空间不兼容**：生产默认 v3、本地实际 v4；如果只改模型名或 HTTP/worker 配置不一致，启动维度校验会通过，但查询和写入向量不在同一个空间，召回随机变差且没有报错。**换版本必须新集合 + 全量重嵌入 + 双端同步切换**。
2. **本地 nomic（768）→ 云端（1024）**：必须同步改 `MILVUS_VECTOR_SIZE=1024`；已有 768 维集合时启动会报维度不一致，需要新建/重建集合，当前没有自动迁移。
3. **集合名固定 `knowledge_base_chunks`**：没有模型/维度版本信息；建议迁移时用带版本的新集合（如 `knowledge_base_chunks_v4_1024`）做蓝绿切换与回滚。
4. **HTTP 与 worker 必须同配置**：`rag-http` 与 `rag-worker` 都执行 `ensure_collection` 和 embedding；只重启/只改一个进程的环境变量会导致读写向量空间错位。切换时两个角色一起更新、一起重启。

---

## 5. 业界前沿 Embedding 模型对比

> 下表为代表性模型/系列，参数为公开资料整理的代表值（**来源：各模型官方文档、模型卡、官方博客，截至 2026-12 待逐项复核**）；维度档位、上下文上限、价格与许可证以调用时官方页面为准。MTEB 榜单版本与子集差异很大，**只用于初筛，不能作为选型结论**。

| 模型 / 系列 | 获取方式 / 许可 | 代表维度 / 上下文 | 优势 | 代价 / 适用边界 |
|---|---|---|---|---|
| **通义 `text-embedding-v3` / `v4`**（阿里云百炼 DashScope） | 商业 API | 本项目配置 1024 维；8K 级输入（以百炼文档为准） | 中文语境强、多语言、国内延迟低与合规友好、OpenAI 兼容接入简单 | 按量计费、依赖阿里云；版本升级需重建向量；v3/v4 不可混用 |
| **Qwen3-Embedding 0.6B / 4B / 8B**（通义开源） | 开源权重 Apache 2.0，也可经 API | 1024 / 2560 / 4096 维；32K 上下文；支持 MRL 与指令模板（来源：Qwen 官方博客） | 100+ 语言、中文强、0.6B 轻量可自部署；8B 曾登顶 MTEB 多语言榜（官方数据，待复核） | 自部署需 GPU/推理服务与运维；8B 成本高；需在自有语料验证召回与延迟 |
| **BGE-M3**（智源 BAAI） | 开源权重 MIT | 1024 维；8192 上下文；568M 参数 | 一个模型同时输出 dense + sparse + 多向量（ColBERT），100+ 语言，中文检索经典强基线，社区下载量大 | 自部署需推理服务；多向量存储成本高；需配套接入稀疏/混合检索 |
| **BGE-large-zh-v1.5 / multilingual-e5-large** | 开源权重 | 1024 维；512 上下文 | 轻量成熟、部署门槛低，中文/多语言常见基础选择 | 上下文短、能力较新一代模型弱；适合预算极紧的旧方案，不建议新项目优先 |
| **OpenAI `text-embedding-3-small` / `large`** | 商业 API | 1536 / 3072 维（支持 MRL 降维）；8191 上下文 | 英文与多语言通用性强、生态最成熟、接入简单 | 数据出境/合规与成本；中文业务术语未必优于国产模型；闭源 |
| **Cohere Embed v4** | 商业 API | 256 / 512 / 1024 / 1536 维；128K 上下文（来源：Cohere 官方 changelog） | 企业多语言、超长上下文、图文多模态统一向量 | 国内访问/合规/成本；做图文知识库时是强候选 |
| **Voyage 3 系列** | 商业 API | 1024 维；32K 上下文（以官方文档为准） | 英文检索与代码检索突出 | 中文与国内场景需验证；闭源 API |
| **Gemini Embedding（Google）** | 商业 API | 3072 维、支持 MRL（以 Google 官方文档为准） | 多语言与 Google 生态集成 | 国内访问/数据合规；本项目无使用需求 |
| **Nomic Embed Text v1.5** | 开源权重 Apache 2.0 | 768 维；8192 上下文；支持 MRL | 本地 Ollama 一条命令即可、零成本离线、适合开发联调 | 英文为主、中文能力弱；仅开发兜底，不建议直接承载生产中文知识库 |

### 5.1 选型口诀（按场景）

- **中文 SaaS、无 GPU 运维、要合规省心** → 通义 `text-embedding-v3` / `v4`（本项目当前路线），固定版本、监控升级；
- **数据不出内网 / 有 GPU** → 先测 **Qwen3-Embedding-0.6B**（体积小、1024 维，与当前结构最易对接）或 **BGE-M3**（做混合检索时一箭双雕）；8B 只在评测证明必要且 GPU 充足时考虑；
- **英文 / 多语言 / 全球 SaaS** → OpenAI `text-embedding-3-small`（性价比）或 `large`（精度）、Voyage 3（检索/代码）、Cohere Embed v4（企业多语言/长文/多模态）；
- **本地开发联调** → `nomic-embed-text`（现状），或本地跑小尺寸 Qwen3-Embedding/BGE-M3 验证中文效果。

### 5.2 比换模型更值得先做的

项目当前检索是纯 dense top_k=6，无混合检索、无 rerank、无阈值。如果线上回答效果不好，按常见收益排序：

1. **修数据/切分**：解析质量、去噪、标题感知切分、chunk 大小/overlap 调优；
2. **混合检索**：dense 向量 + BM25/稀疏关键词召回（专有名词、编号、英文缩写场景收益大）；Milvus 2.5 已提供 BM25/稀疏能力可评估（见文档 03）；
3. **Rerank**：对 top 20~50 候选用交叉编码器重排（如 BGE-Reranker-v2-m3、Qwen3-Reranker、Cohere Rerank，按部署/成本选），通常比换 embedding 提升更直接；
4. **查询变换/多路召回**：改写问题、拆子问题、HyDE 等；
5. **最后才是换 embedding 模型**：前提是评测集证明净收益（召回↑ 或同效果成本↓）。

### 5.3 选型评测怎么做（避免被榜单带偏）

使用现有评测平台（[评测/13](../design/evaluation/Agent效果评测平台与验证规范.md)、[评测/14](../design/evaluation/评测数据集目录架构与业界参考.md)）与项目知识/问题造一批回归集：

- **检索指标**：Recall@k、MRR、nDCG@k（重点看目标 chunk 是否进 top_k）；对比同一份切分/问题集，只换 embedding；
- **端到端指标**：答案正确率/忠实度（评测平台的规则+LLM 裁判）、拒答是否正确；
- **工程指标**：embedding 延迟、批处理耗时、token/费用、维度带来的 Milvus 内存占用、自部署 GPU 成本；
- **边界样本**：中文业务术语、英文缩写、数字编号、多轮追问、易混淆条目；这些最能暴露模型差异；
- **注意**：MTEB 榜单更新频繁且子集权重不同，同一模型的公开分数不能直接跨版本比较；以自己数据结果为准。

---

## 6. 切换 Embedding 模型的标准流程

> 核心原则：**旧集合不动，新集合重建，双集合对比，蓝绿切换，可回滚。**

1. **基线**：用当前模型跑完整评测（检索指标 + 端到端答案 + 延迟/成本），保存结果。
2. **选型 POC**：新模型（如 Qwen3-Embedding-0.6B 或 text-embedding-v4）用同一批知识离线重嵌入到新集合，例如 `knowledge_base_chunks_v4_1024`，保持 `agent_id/chunk_id/chunk_index` 映射；用同一批问题对比。
3. **配置准备**：更新 `.env` / compose：
   - `LLM_EMBED_MODEL=<新模型>`
   - `LLM_EMBED_BASE_URL` / `LLM_EMBED_API_KEY`（如与 chat 不同源）
   - `MILVUS_VECTOR_SIZE=<新维度>`
   - `MILVUS_COLLECTION=knowledge_base_chunks_<模型/维度>`（建议带版本；避免覆盖旧集合）
4. **数据迁移**：后台批量重嵌入所有未删除 Agent 的文本条目与文档 chunk，写入新集合；校验 chunk 数量、抽样命中与维度一致。
5. **蓝绿切换**：`rag-http` 与 `rag-worker` **同时**更新配置并重启；观察 `/health`（Milvus 可达、维度校验通过）、接口延迟、评测回归与业务反馈。
6. **回滚**：观察期内保留旧集合与旧配置，切回即可（集合名与维度显式区分，无需重新嵌入）。
7. **清理**：确认稳定后再删除旧集合与临时数据；更新文档与配置示例。

禁止的操作：直接改 `MILVUS_VECTOR_SIZE` 让旧集合「硬过」校验（实际启动会报错）；改模型名但继续写旧集合；只切一个进程；用相同维度的不同模型混写旧集合。

---

## 7. 常见踩坑

| 踩坑 | 触发条件 | 后果 | 修复 / 预防 |
|---|---|---|---|
| 同维换模型致检索失准 | 生产 v3 → v4 只改模型名，或 HTTP/worker 只重启一个 | 启动校验通过；新旧向量空间混杂，召回随机变差，无报错 | 新集合名带模型/维度版本，全量重嵌入，双端同步切换；保留旧集合回滚 |
| 维度不一致启动失败 | 本地 768（nomic）切云端 1024 未改 `MILVUS_VECTOR_SIZE`；或旧集合维度与配置不符 | `ensure_collection` 抛 `RuntimeError`，`rag-http` / `rag-worker` 启动失败 | 同步改 `MILVUS_VECTOR_SIZE` 与 `MILVUS_COLLECTION`；已有旧集合则新建/重建 |
| `EMBED_BATCH` 调大报 400 | 环境变量改成 16/32 试图一次发更多 | DashScope 单次 input >10 返回 400（`LlmClient` 虽有子分批兜底，理解实际请求仍按 10 条拆） | 保持 `embed_batch` 默认 10；如需更大批量在上游异步并发，不要绕过厂商上限 |
| 查不到刚保存的知识 | 检索用了不同模型/端点，或 worker 写、HTTP 读配置不一致（如只改一个进程） | 向量空间不同或集合不同，语义检索失效/空结果 | 统一 `.env`/`rag-app-env`，HTTP 与 worker 一起重启；用 `/health` 与抽样查询验证 |
| 把 `nomic-embed-text` 效果当生产基线 | 本地开发一切正常，生产中文知识回答差 | 误以为是 Milvus/LLM 问题；实际是本地英文 embedding 中文能力弱且从未在生产用 | 生产固定使用中文强模型（如通义）；本地联调也尽量用与生产同模型/同维度验证 |

---

## 8. 结论与演进触发条件

### 8.1 结论

- **现状**：本地开发 `nomic-embed-text`（768）负责离线联调；生产 `text-embedding-v3`（1024）与本地联调 `text-embedding-v4`（1024）通过 DashScope OpenAI 兼容端点接入，embedding 与 chat 端点分离。在“中文为主 + 无 GPU 运维 + 合规 + 快速接入”约束下，通义是当前合理默认值。
- **风险**：当前集合无模型版本信息、集合名固定、v3/v4 同维不兼容，是下一步优先补齐的工程治理项；迁移必须走“新集合 + 全量重嵌入 + 双端同步切换 + 可回滚”。
- **质量提升顺序**：先数据/切分 → 混合检索 → rerank → 查询改写 → 最后按评测结果换 embedding；不要凭 MTEB 排名或直觉直接换模型。

### 8.2 何时重评

| 触发条件 | 建议动作 |
|---|---|
| 数据合规要求知识不出内网 / 想省 API 费用 | 用评测集对比自部署 Qwen3-Embedding-0.6B（或 BGE-M3），配套 GPU 推理服务与监控 |
| 现有模型在业务评测集上召回不足 | 按 §5.2 先做混合检索/rerank；仍不足再对比新 embedding（含 MRL 降维成本） |
| 迁移到多模态/图文知识库 | 评估 Cohere Embed v4、Jina 多模态等（按合规与成本） |
| 通义发布新 embedding 版本 | 视为新模型：同维也要用新集合全量重嵌入，旧集合保留回滚；先跑评测再切 |
| 想统一降低向量存储/内存 | 评估 MRL 降维（如 1024→512/256）对召回的影响，配套新集合与 `MILVUS_VECTOR_SIZE` 更新 |

### 8.3 关联文档

- [03 · 向量库选型：为什么是 Milvus](0003-向量库选型-为什么是Milvus.md)
- [04 · 元数据存储选型：为什么 Milvus 使用 etcd](0004-元数据存储选型-为什么Milvus使用etcd.md)
- [文档摄取与向量化](../design/knowledge/01-文档摄取与向量化.md)
- [用户自建 Agent 与群聊交互架构设计](../architecture/05-用户自建Agent与群聊交互架构设计.md)
- [Agent 效果评测平台与验证规范](../design/evaluation/Agent效果评测平台与验证规范.md)
- [评测数据集目录架构与业界参考](../design/evaluation/评测数据集目录架构与业界参考.md)

---

## 附：源码索引与外部参考

源码：

- `apps/rag-server/src/rag_server/settings.py:38-61`（`embed_batch`、`llm_chat_model`、`llm_embed_model`、独立端点配置、`milvus_vector_size`）
- `apps/rag-server/src/rag_server/context.py:59-66,95-100`（`ensure_collection` 启动、`LlmClient` 注入 embed 模型/端点）
- `packages/agent-core/src/agent_core/llm.py:43-69,164-185`（双 `AsyncOpenAI` 客户端、`embed_batch_limit=10` 子分批、token 计量）
- `apps/rag-server/src/rag_server/modules/agents/knowledge_store.py:75-128`（维度校验与集合加载）
- `apps/rag-server/src/rag_server/modules/agents/ingestion.py:207-255`（批处理 embedding、PG 先写再 upsert Milvus、清场幂等）
- `docker/docker-compose.prod.yml:32-40`、`docker/.env.example:20-40`（生产默认 embedding 与维度）
- `apps/rag-server/.env.example:23-47`（本地默认 Ollama / nomic / 768）

外部参考（参数、价格、许可证以官方页面为准，发布前复核）：

| 主题 | 来源 |
|---|---|
| 通义 embedding 维度、上下文、批量限制与定价 | 阿里云百炼官方文档（DashScope / Model Studio） |
| Qwen3-Embedding 参数、32K 上下文、MRL、Apache 2.0 | Qwen 官方博客 `qwenlm.github.io/blog/qwen3-embedding/` |
| BGE-M3 上下文、多语言、dense+sparse+ColBERT、MIT | BAAI BGE-M3 模型卡与论文（Hugging Face / arXiv） |
| OpenAI text-embedding-3 维度、上下文与定价 | OpenAI 官方文档（Embeddings guide / models） |
| Cohere Embed v4 维度档位、128K 上下文、多模态 | Cohere 官方文档 `docs.cohere.com/changelog/embed-multimodal-v4` |
| Nomic Embed Text v1.5 维度、上下文、MRL | Nomic 官方模型卡 / Ollama 模型页 |
| MTEB / C-MTEB 榜单与子集 | MTEB 官方 leaderboard（注意版本与子集差异，仅作初筛） |
