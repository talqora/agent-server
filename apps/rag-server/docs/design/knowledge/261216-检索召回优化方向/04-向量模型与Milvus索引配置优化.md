---
title: "04 · 向量模型与 Milvus 索引配置优化"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261216/优化方向/04-向量模型与Milvus索引配置优化.md"
---

# 04 · 向量模型与 Milvus 索引配置优化

> 所属总览：[00 检索召回能力审查总览](00-检索召回能力审查总览与优化路线图.md) ｜ 数据诊断：[01 Run #14 深度诊断](01-Run14与Run13检索评测深度诊断.md)
> 关联源码：`apps/rag-server/src/rag_server/modules/knowledge/store.py`、`group_message_store.py`、`context.py`、`settings.py`
> 关联既有文档：[存储与检索 04 · 向量模型维度参数与上下文选型分析](../../../research/knowledge/04-向量模型维度参数与上下文选型分析.md)、[技术选型 05 · 向量模型选型](../../../adr/0005-向量模型选型-Embedding模型对比与选择.md)、[技术选型 03 · 向量库选型](../../../adr/0003-向量库选型-为什么是Milvus.md)

## 0. TL;DR

- **现状实测配置**（本地 `.env`，非敏感项）：`LLM_EMBED_MODEL=text-embedding-v4`、`MILVUS_VECTOR_SIZE=1024`、`LLM_EMBED_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`、`MILVUS_COLLECTION=knowledge_base_chunks`、`CHUNK_SIZE=800`、`CHUNK_OVERLAP=100`、`RAG_TOP_K=6`；Milvus `v2.5.4`（`docker-compose.dev.yml:100`/`prod.yml:179`）、`pymilvus 3.0.1`。
- **配置漂移风险**：`.env.example` 与 `settings.py` 默认是 `nomic-embed-text` + `768` 维（本地 Ollama 场景）；如果只按默认值部署/启动新环境会出现维度不匹配。知识库集合有启动维度校验（`store.py:109-135`），但 **群消息向量集合 `group_message_store.py:58-88` 没有维度校验**（代码注释 RAG-183 已指出），维度不一致只会在写入/检索时报错。
- **索引**：`knowledge_base_chunks` 字段仅 `id/vector/owner_user_id/kb_id/chunk_id/chunk_index`（`store.py:79-86`），索引 `AUTOINDEX + COSINE`，一致性 `Strong`（`store.py:88-99`）。没有 `text/sparse` 列（混合检索需新集合，见 [05](05-混合检索BM25与RRF融合优化.md)），也没有 embedding 模型/版本/切分版本字段。
- **方向**：P0 治理配置与版本可观测（群集合维度校验、启动日志/health 暴露模型+维度、集合名带模型/维度版本、模型切换 runbook）；P1 做 embedding 模型/维度与索引参数的离线消融（同一评测集，Recall/nDCG/MRR + 延迟/成本），再决定是否更换；P2 为混合检索/多模态/多语言升级集合 schema。

---

## 1. 现状配置与代码事实

### 1.1 模型与端点

| 项 | 实测/默认 | 位置 |
|---|---|---|
| Embedding 模型（本地实测配置） | `text-embedding-v4` | `.env`（非敏感项）；Run #14 实际调用同款 1024 维 |
| Embedding 端点 | DashScope OpenAI 兼容端点 | `.env` `LLM_EMBED_BASE_URL`；`settings.py:71-74` 支持独立 embed 端点/密钥 |
| Chat 模型（对照） | `deepseek-chat` | `.env` |
| 默认/示例配置 | `nomic-embed-text`、768 维 | `.env.example:27,45`；`settings.py:60,69` |
| 批量限制 | DashScope 单请求 input ≤10 条；`embed_batch=10` | `settings.py:52-54`；`LlmClient.embed` 内部再按 `embed_batch_limit` 子分批 |
| 维度校验 | 启动时 `describe_collection` 比对 `vector.dim` 与 `MILVUS_VECTOR_SIZE`，不一致 `RuntimeError` | `store.py:109-135`；`context.py:66-73` |
| 群消息向量集合 | `group_message_chunks`，`AUTOINDEX + COSINE + Strong`；**无维度校验** | `group_message_store.py:51-88`；`context.py:75-83` |

### 1.2 集合 schema 与索引

```text
knowledge_base_chunks（生产唯一知识向量集合）
  id VARCHAR(64) PK        # UUID = chunk.vector_id
  vector FLOAT_VECTOR(dim=MILVUS_VECTOR_SIZE=1024)
  owner_user_id INT64      # 权限 filter
  kb_id INT64              # 权限 filter
  chunk_id INT64           # 回 PG knowledge_base_chunks.id
  chunk_index INT64        # 分片序号（相邻扩展依赖）
索引：AUTOINDEX / COSINE；consistency_level=Strong；每次启动 ensure load
```

- 检索唯一出口：`store.py:172-215` `search_authorized(owner_user_id, kb_ids, vector, top_k)`，`filter_expr = "owner_user_id == X and kb_id in [...]"`（`store.py:188`），`output_fields` 返回定位字段，正文回 PG（`retriever.py:107-144`）。
- 删除：`delete_by_ids` / `delete_by_kb`（`store.py:220-237`），`ingestion._clear_source` 先删向量再删 PG 分片（`ingestion.py:223-235`），保证重摄清场一致。
- 相似度度量：`COSINE`；Run #14 沙盒用精确余弦（`sandbox.py:36-44,139`），生产是 ANN 近似（AUTOINDEX），**两者分数分布/召回可能有差异**，当前未做生产 vs 沙盒对照（见 [11](11-评测口径与检索可观测性优化.md)）。

### 1.3 已知问题清单

| 问题 | 证据 | 影响 | 严重度 |
|---|---|---|---|
| `.env.example`/settings 默认 768、实测 1024 且集合无版本名 | `.env` vs `.env.example:27` | 新环境按示例启动会维度不匹配直接失败，或误以为集合是 768 | 中（启动即失败，可定位） |
| `group_message_chunks` 无维度校验 | `group_message_store.py:58-88` 注释 RAG-183 | 写入/检索时运行时错误；诊断困难 | 中 |
| 同维不同模型可混写（v3/v4 都 1024） | 集合无模型/版本字段 | 向量空间不兼容 → 召回静默劣化 | **高** |
| 无 embedding token 统计/计费口径 | Run #14 `total_tokens=0`；`LlmClient` 调用 embed 但平台 token 未记录 | 成本不可见，评测/批量重嵌入费用失控风险 | 中 |
| 向量/索引参数未按实际数据调优 | `AUTOINDEX` 默认；无 recall/延迟对比记录 | 可能 P95 偏高或过滤后召回下降（未知） | 低-中 |
| 过滤字段选择性 | `owner_user_id + kb_id in [...]` 过滤表达式；多租户共享集合 | 大量小 kb 时过滤后候选不足/ANN 退化，需压测 | 低-中 |
| Strong 一致性成本 | `store.py:98` / `group_message_store.py:83` | 写入延迟更高、资源占用；读己之所写保障好 | 低（先观测） |
| 标题/切分不进集合 schema | 见 [03](03-标题路径与向量化输入增强.md) | 召回信号缺失（不是 schema 本身问题，但升级时应一起处理 text/sparse） | 中 |

---

## 2. 向量模型选型与维度分析（方向）

### 2.1 评估维度（不要只看榜单）

1. **业务语料表现**：固定切分/检索/评测集，对比 Recall@k / nDCG@k / MRR；分别看中文制度、FAQ、表格、英文 SciFact；关注实体/缩写/否定极性切片。
2. **语言与领域**：生产以中文为主、评测集英文科学；是否需要跨语言检索（英文 query 查中文库，见 261218 CTX-IN-05）；DashScope v4 多语言能力需实测中文业务集，不要用 MTEB 总榜代替。
3. **维度与成本**：1024 维 float32 = 4KB/chunk 向量本体；100k chunks 约 391MiB（含索引/标量 1.2–2× 约 0.5–0.8GiB），百万级约 3.8GiB+（见 [存储与检索 04 §3.1](../../../research/knowledge/04-向量模型维度参数与上下文选型分析.md)）。MRL 降维（如 512/256）只在评测确认召回损失可接受时采用。
4. **上下文窗口 vs 切分**：800 字 chunk + 标题（~100 字）远小于 text-embedding-v4 输入窗口，窗口不是当前瓶颈；换小窗口模型时才需核算。
5. **指令/任务前缀**：若候选模型支持 query/doc instruction 或不同任务前缀，需纳入 A/B（同模型带/不带前缀对照），不要直接照搬文档示例。
6. **延迟/限流/价格**：查询每次实时 embedding；批量入库每请求 10 条。记录 P50/P95 与单价，按 [12](12-检索延迟成本与缓存优化.md) 做缓存与并发。
7. **版本与兼容**：同维不同模型（v3/v4、不同供应商）不可混写；升级必须新集合 + 全量重嵌入 + 蓝绿切换（见 §3.2）。

### 2.2 候选实验（仅给方法，不预设结论）

| 实验 | 变量 | 对照 | 指标 |
|---|---|---|---|
| M1 模型替换 | text-embedding-v4 vs 其他中文强模型/自部署 BGE-M3 等（需实际可用端点） | 同切分、同 top10、同题库 | Recall@10/nDCG@10/MRR、P95、每千次查询成本 |
| M2 维度 | 1024 vs 512/256（若支持 MRL） | 同模型 | 召回损失 vs 存储/延迟收益 |
| M3 查询/文档前缀/指令 | 默认 vs 任务指令/前缀（若模型支持） | 同模型 | 分切片召回（尤其短 query/断言） |
| M4 混合检索协同 | 纯 dense vs dense+BM25(RRF) | 同模型 | 并集收益是否覆盖模型更换收益（先做 05） |
| M5 索引参数 | AUTOINDEX vs HNSW/IVF 参数、consistency Strong vs 其他 | 同数据 | 过滤后 recall、P95、写入延迟 |

> 纪律：先把切分/标题/混合检索/rerank 的基线跑清，再换 embedding，否则“换模型”与“换链路”混淆归因；固定数据集 seed/模型版本；样本量与置信区间按评测规范。

---

## 3. 索引与集合治理方案

### 3.1 P0：配置与运行时可观测加固

1. **启动日志/健康检查暴露**：`embed_model`、`embed_dim`、知识库集合名、群消息集合名、Milvus 版本/地址（脱敏）；`/health` 或启动日志可查，避免环境漂移。
2. **群消息集合维度校验**：`GroupMessageVectorStore.ensure_collection` 复用 `KnowledgeChunkStore._verify_dimension` 思路（`group_message_store.py:56-57` 已记录 TODO）；不一致直接启动失败。
3. **集合命名带模型/维度/版本**（切换时）：如 `knowledge_base_chunks_v4_1024`、`group_message_chunks_v4_1024`；新旧双写/回填期通过 `MILVUS_COLLECTION` 配置蓝绿切流（见 [05](05-混合检索BM25与RRF融合优化.md) §迁移）。
4. **模型切换 runbook**：禁止向旧集合写新模型向量；步骤：新集合 → 从 PG/旧集合回填（保留文本/元数据；dense 需按新模型重算）→ 校验条数/抽样检索/越权测试 → 隔离评测 → HTTP+worker 同步切 collection/size → 观察 → 旧集合保留回滚。
5. **配置示例对齐**：`.env.example` 标注本地 Ollama 默认与生产 DashScope 配置的差异；避免 768/1024 误用。

### 3.2 蓝色/绿色切换与回滚流程

```mermaid
flowchart TD
    A["当前旧集合 v4_1024"] --> B{"需要换模型/维度/检索文本?"}
    B -->|"否"| KEEP["保持现状，只做配置校验"]
    B -->|"是"| C["创建新集合（schema/索引/维度按目标模型）"]
    C --> D["回填/重嵌入：PG 分片文本 → 新向量（可批量并发+缓存）"]
    D --> E{"一致性校验：行数/维度/chunk_id/PG 对账"}
    E -->|"失败"| F["保留旧集合，排查重跑"]
    E -->|"通过"| G["隔离评测：同题库对比新旧 Recall/nDCG/延迟"]
    G -->|"未达标"| F
    G -->|"达标"| H["切流：HTTP+worker 同步改 MILVUS_COLLECTION/SIZE + 灰度开关"]
    H --> I["观察：降级/零命中/P95/越权回归"]
    I -->|"异常"| J["回滚：切回旧集合+旧配置，保留新集合排查"]
    I -->|"稳定"| K["观察期结束清理旧集合/归档"]
```

### 3.3 索引与过滤调优（P1，需压测）

- **过滤后召回**：`owner_user_id + kb_id in [...]` 在 Milvus 中先过滤后搜索（取决于索引/版本行为），当 `kb_id` 数量很多或单 kb 很小，候选集可能不足 `top_k`；压测方法：多租户模拟（多用户、多 kb、每 kb 少量 chunks），对比精确暴力余弦 vs Milvus ANN 的 top10 召回一致率（recall@k vs exact）。
- **索引类型**：AUTOINDEX 适合快速起步；确认 Milvus 2.5.4 下 `HNSW`/`IVF_FLAT` 参数（`M`/`efConstruction`/`nlist`/`nprobe`）对 P95 与召回的影响，再决定是否调参；不要盲目调大。
- **一致性**：`Strong` 保证写入后立即可查，语义好；若写入吞吐成为瓶颈，可评估读写路径是否允许 `Bounded` + 读主集合；变更前先量化写入/查询延迟。
- **字段扩展**：混合检索需 `text` + `sparse` 字段 → 必须新集合（schema 不可原地改）；切分元数据（`section_path` 等）在 PG 侧扩展更灵活，Milvus 仅保留必要过滤字段（见 [05](05-混合检索BM25与RRF融合优化.md)）。

---

## 4. 测试与验收

1. 启动测试：维度不一致（知识库集合/群消息集合）均启动失败并清晰报错；配置从 `.env` 注入正确。
2. 切换演练：新集合回填计数=0缺失、抽样检索命中正常、跨 owner/未授权 kb 过滤不命中（沿用越权单测）。
3. 评测：新旧模型/维度在固定集（SciFact + 中文夹具）上的 Recall@10/nDCG@10/MRR/P95/成本对照；验收门槛建议“总体 Recall 不降、目标切片提升、P95 与成本在预算内”。
4. 观测：启动日志/健康检查能读到 embedding model/dim/collection；评测 run config 记录 model/dim（与 [11](11-评测口径与检索可观测性优化.md) 对齐）。

---

## 5. 风险与边界

| 风险 | 应对 |
|---|---|
| 换模型导致召回静默退化 | 新集合隔离评测 + 固定题库；不直接原地覆盖旧向量 |
| 同维混写（v3/v4 都 1024） | 集合名带模型版本 + 写入校验模型元数据（PG/配置）+ runbook |
| 重嵌入成本/时间 | 批量并发、缓存、先小样本；结合 [12](12-检索延迟成本与缓存优化.md) |
| 索引/过滤压测不足 | 上线前做多租户 + 过滤 recall vs exact 对比；保留 dense 降级路径 |
| 默认值漂移 | `.env.example` 注释 + 启动日志 + 启动断言 |

---

## 6. 源码与关联文档

源码：
- `apps/rag-server/src/rag_server/modules/knowledge/store.py:71-135,151-237`
- `apps/rag-server/src/rag_server/modules/knowledge/group_message_store.py:51-160`
- `apps/rag-server/src/rag_server/context.py:61-155`
- `apps/rag-server/src/rag_server/settings.py:50-74`
- `apps/rag-server/.env.example:27,45,73-78`（默认值示例；不要提交真实凭证）

关联文档：
- [01 Run #14 与 Run #13 检索评测深度诊断](01-Run14与Run13检索评测深度诊断.md)
- [03 标题路径与向量化输入增强](03-标题路径与向量化输入增强.md)
- [05 混合检索 BM25 与 RRF 融合优化](05-混合检索BM25与RRF融合优化.md)
- [12 检索延迟成本与缓存优化](12-检索延迟成本与缓存优化.md)
- [存储与检索 04 · 向量模型维度参数与上下文选型分析](../../../research/knowledge/04-向量模型维度参数与上下文选型分析.md)
- [技术选型 03 · 向量库选型：为什么是 Milvus](../../../adr/0003-向量库选型-为什么是Milvus.md)
