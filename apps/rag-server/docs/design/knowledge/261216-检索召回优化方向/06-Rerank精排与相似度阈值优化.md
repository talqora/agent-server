---
title: "06 · Rerank 精排与相似度阈值优化"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization]
source: "评测/评测记录/261216/优化方向/06-Rerank精排与相似度阈值优化.md"
---

# 06 · Rerank 精排与相似度阈值优化

> 所属总览：[00 检索召回能力审查总览](00-检索召回能力审查总览与优化路线图.md) ｜ 数据诊断：[01 Run #14 深度诊断](01-Run14与Run13检索评测深度诊断.md)
> 关联源码：`apps/rag-server/src/rag_server/modules/knowledge/retriever.py`、`agents/responder.py`、`settings.py`、`modules/evals/runner.py`
> 关联既有设计：[存储与检索 10 · 检索后处理与查询理解优化方案](../10-检索后处理与查询理解优化方案.md)

## 0. TL;DR

- **现状**：没有 cross-encoder/rerank 模型。`KnowledgeRetriever.retrieve` 直接把 Milvus 返回按向量分排序后取 `top_k=6`（`retriever.py:103,136-144`）；唯一的“重排”在 `expand_context=True` 分支：对命中的前 4 个来源做 ±3 相邻分片扩展，再按**词面重叠优先**排序（`retriever.py:146-187`），且只有群应答传入 `expand_context=True`（`responder.py:844-850`），知识库对话/评测真实 Agent 路径都没有；**没有相似度阈值**。
- **数据说明排序提升空间很大**：Run #14 去重后 gold 首次排名：rank1 186 题（Hit@1 62.0%）、rank2–10 65 题；Hit@10 83.67%、nDCG@10 71.37%、MRR 68.72% → **约 21.7% 的命中题可以通过精排从 2–10 名提到前面**；同时 9 个噪声 chunk 会挤占 3000 字预算。
- **阈值不能当命中判据**：top1 余弦对命中的 AUC 只有 **0.766**；8/49 零命中题 top1 ≥ 命中中位数（0.681）；阈值 0.65 虽把保留集命中率提到 93.4%，但丢掉 11 道命中题。**阈值应作为低置信路由信号**（触发改写/扩检索/rerank/深搜/回答侧“资料不足”），正式阈值必须在标定集上确定且配合 rerank 分。
- **建议**：`candidate_k=20–30` 召回（混合/dense）→ 后处理去重 → PG 回查候选正文 → cross-encoder/托管 rerank → top_k=6 → rerank 分阈值/低置信路由；rerank 超时/异常 fail-open 保留原序，打告警与指标；修复 `expand_context` 的词面排序不覆盖向量主序。

---

## 1. 现状代码审计

| 环节 | 现状 | 问题 |
|---|---|---|
| 排序 | `retriever.py:103,136-144`：Milvus hits → PG 回查 → `results.sort(key=score, reverse=True)` | 仅按第一阶段相似度排序，无 query-chunk 交互建模 |
| 相邻扩展+词面重排 | `retriever.py:146-187` | 仅 `expand_context=True` 生效（只有群应答 `responder.py:849`）；扩展候选按 `_lexical_overlap`（标题命中权 4/代码注释写 2，正文 1）优先、score 次之排序（`retriever.py:178-185`）→ 语义相关但词面不重叠的高分块可能被低分但标题词面命中的块压后；且只取前 4 来源、±3 片 |
| 阈值 | `retriever.py` 无任何 score 过滤；`KnowledgeChatService` 直接把全部 top_k 给 prompt（`chat.py:145-151`）；无“低置信/资料不足”分支 | 低分噪声进入 prompt；`unknown`/无答案场景可能硬答 |
| L5 阈值 | `group_retriever.py:220-224`：`best_score < l5_deep_search_score_threshold=0.05` 作为深搜触发；各通道过滤 `s>0` | 这是深搜路由阈值，不是相关性判决；且基于未归一化混合分 |
| Rerank 配置 | `settings.py` 无任何 rerank/阈值字段 | 无开关、无模型、无超时降级 |
| 评测 | `retrieval_metrics.py` 支持 nDCG/MRR/Hit/Recall；`runner.py` 沙盒无 rerank/阈值 | 无法做 rerank/阈值消融；无 rerank 分字段 |

---

## 2. 数据依据

### 2.1 排序空间（Run #14 复算，doc_id 去重后首次命中排名）

| 首次命中 rank | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 题数 | 186 | 18 | 15 | 11 | 7 | 5 | 5 | 3 | 0 | 1 |

- Hit@1 = 62.0%、Hit@3 = 73.0%、Hit@5 = 79.0%、Hit@10 = 83.67%；**65 道命中题的首个 gold 在 rank2–10**，如果 rerank 能把它们稳定提前，Hit@1/nDCG/MRR 都有明显空间。
- nDCG@10 71.37 vs Hit@10 83.67：不仅命中，位置偏后；context_precision（无 reference_contexts 时用 gold 覆盖近似）9.27% 反映噪声比例高。
- 同时，top10 仅覆盖 6.89 篇不同文档（见 [01 §3.1](01-Run14与Run13检索评测深度诊断.md)），rerank 之前先做去重/文档聚合可避免同一文档多块互相挤压（[08](08-召回后处理与上下文预算优化.md)）。

### 2.2 相似度阈值扫描与判别力

| 统计 | 命中（251） | 零命中（49） |
|---|---:|---:|
| top1 mean / median | 0.678 / 0.681 | 0.589 / 0.595 |
| top1 range | 0.446–0.900 | 0.426–0.765 |
| AUC（top1 判命中） | **0.766** | — |
| top1 ≥ 0.681 的零命中题 | — | **8/49** |
| margin(top1-top2) mean / median | 0.042 / 0.030 | 0.025 / 0.020 |

| 阈值 t | 保留题数 | 保留集 Hit@10 | 误杀命中题 |
|---:|---:|---:|---:|
| 0.55 | 271 | 87.1% | 35 |
| 0.60 | 224 | 89.7% | 23 |
| 0.65 | 166 | 93.4% | 11 |
| 0.70 | 109 | 95.4% | 5 |

结论：
- **任何单一 dense 阈值都不能同时保召回与去噪**（AUC 0.766）；零命中题中 8/49 分数比一半命中题还高（“自信错”），阈值挡不住。
- 阈值适合做 **低置信信号/软路由**：top1 低或 top1-top2 margin 小 → 改走“扩召回/rerank/多查询/深搜”，或在确实无答案（unknown）时走明确“资料不足”分支；不应在候选阶段直接丢弃低分文档（除非经标定且配合 rerank）。
- 打分器换成 rerank 分后判别力通常会高于 embedding 分，再标定阈值更可靠；换 embedding/切分/检索模式（hybrid/rerank）后必须**重新标定**，禁止拍脑袋固定阈值（参见 [评测/踩坑/12-阈值拍脑袋](../../../评测/踩坑/12-阈值拍脑袋.md)）。

---

## 3. 目标设计

### 3.1 链路位置

```mermaid
flowchart TD
    Q["query"] --> REC["召回 candidate_k=20-30：hybrid(dense+BM25) 或 dense（05）"]
    REC --> POST1["候选后处理：chunk_id 去重 / 高重叠去重 / 文档级聚合（08）"]
    POST1 --> PGR["PG 批量回查候选正文/标题（授权集合 + owner 二次校验）"]
    PGR --> RR{"RERANK_ENABLED 且候选>1?"}
    RR -->|"是"| CALL["Reranker：API / 自部署 cross-encoder（带超时/熔断）"]
    CALL -->|"成功"| RS["按 rerank 分排序，取 top_k"]
    CALL -.->|"超时/异常/空结果"| FB["降级：保留原融合顺序 + 告警/指标"]
    RR -->|"否"| SEL["按召回顺序取 top_k"]
    FB --> SEL
    RS --> CONF{"置信度/证据充分性判断（阈值标定后）"}
    SEL --> CONF
    CONF -->|"低置信/无命中"| ROUTE["路由：改写/扩检索/深搜；或走资料不足分支"]
    CONF -->|"正常"| PACK["预算感知打包 → prompt（08）"]
    ROUTE --> PACK
```

### 3.2 Reranker 抽象与实现

```text
class Reranker(Protocol):
    async def rerank(query: str, candidates: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]: ...

Providers:
  none      # 默认关闭，保持现网
  api       # 厂商 rerank API（HTTP/OpenAI 风格；base_url/api_key/model 可配）
  local     # 自部署 cross-encoder（独立推理服务，避免阻塞 rag-worker/pymilvus 线程池）
```

实现要点：
- **候选来源**：召回 `candidate_k`（建议 20 起步，评测 20/30）→ 后处理 → PG 回查候选正文（20 条批量查库成本低，需保持 `kb_id in allowed` + owner 校验）；再用 `query + title + content`（可带章节路径）送 rerank。**未授权候选绝不进入 rerank**（过滤在召回层已做，PG 回查再次校验）。
- **超时/降级**：配置 `RERANK_TIMEOUT_SECONDS`（3–5s）与熔断（连续失败计数）；超时/异常/返回不足 → fail-open 按原融合顺序取 top_k，记录 `rag_rerank_fallback_total` 告警；不得阻断群 @ 应答或知识库对话。
- **失败可见**：指标记录 rerank 调用次数、P95、失败率、输入候选数、top_k 截断；日志不带正文（只带 ids/分数/耗时）。
- **分数字段**：建议在内部/评测结果保留 `dense_score`/`sparse_score`/`fused_score`/`rerank_score` 诊断字段（`RetrievedChunk.score` 对外契约保持“最终排序分”并文档注明语义；如前端/评测需要展示相似度，需区分字段，不能混用余弦/融合/rerank 分）。
- **成本**：rerank 是 query-candidate 逐对/批量打分；按 20 候选 × 查询估算 token/费用与延迟；在评测中同时看 nDCG 提升与 P95 延迟、成本；若成本高，考虑仅对“检索结果不确定”（低 margin/多候选接近）的请求启用。

### 3.3 阈值与置信度策略（不是硬过滤）

1. **分口径阈值**：dense cosine、hybrid RRF、rerank 分三者量纲不同，阈值分别配置且默认关闭（`0.0`/`-inf`）；**禁止用 RRF 融合分设绝对阈值**。
2. **标定方法**：
   - 收集评测/回放数据上的正负样本分布：正例=命中 gold/含答案 chunk，负例=未命中/unknown 题/人工抽检无关块；
   - 二分类阈值可用 Youden 指数或固定召回损失原则（如“正例召回损失 ≤2%”）选择；rerank 分与 dense 分分开标定；
   - 标定结果写入配置与文档（版本、数据集、标定时点），换模型/切分/检索模式必须重标。
3. **路由而非丢弃**：
   - `top1 低 / margin 小 / 候选数不足` → 触发 query 改写（[07](07-查询理解与多轮改写优化.md)）、扩候选、多查询/子问题（[09](09-多跳问题检索与证据覆盖优化.md)）或 rerank（若未开）；
   - 全部极低或业务判断无答案 → prompt 明确“无可用参考资料，直接说明不知道”，`citations=[]`；对应评测 `unknown` 类用例回归；
   - 群聊场景保持不向群输出系统错误；知识库对话区分“生成失败”与“资料不足”。
4. **修复 expand_context 重排**（P0 小改）：
   - 相邻扩展块应作为**补充候选**加入，而不是让词面分覆盖原向量主序；建议合并后排序键使用 `(原向量分或融合分, 词面分)` 或只对扩展块按向量分衰减排序；
   - 将“扩展”与“重排”拆成两个独立开关；为知识库对话/真实 Agent 路径提供一致行为前，先单测覆盖“高向量分但标题词面不重叠”不被压后；
   - 若保留词面重排，需与 rerank 顺序明确（rerank 应作用于最终候选集并重新打分，不混用）。

---

## 4. 配置（草案）

| 配置（env） | 默认 | 说明 |
|---|---|---|
| `RAG_RETRIEVAL_CANDIDATE_K` | 20 | 进入后处理/rerank 的候选数（≥`rag_top_k`） |
| `RERANK_ENABLED` | false | rerank 总开关（评测通过后开启） |
| `RERANK_PROVIDER` | none | `none`/`api`/`local` |
| `RERANK_BASE_URL` / `RERANK_API_KEY` / `RERANK_MODEL` | 空 | 提供方配置（不落日志/不提交密钥） |
| `RERANK_CANDIDATE_K` | 20 | 送 rerank 候选数（≤召回候选） |
| `RERANK_TIMEOUT_SECONDS` | 5（可调 3–5） | 超时降级保留原序 |
| `RERANK_FAIL_OPEN` | true | 失败降级策略（默认保留原序） |
| `RAG_MIN_DENSE_SCORE` | 0.0（关闭） | dense 阈值（仅标定后启用；默认不硬删） |
| `RAG_MIN_RERANK_SCORE` | 0.0（关闭） | rerank 分阈值（标定后启用） |
| `RAG_LOW_CONFIDENCE_MARGIN` | 0.0（关闭） | top1-top2 margin 低于此值触发低置信路由 |
| `RAG_ABSTAIN_ENABLED` | false | 无/低置信时走明确资料不足分支 |
| `RAG_EXPAND_CONTEXT_ORDER` | `score_first`（拟） | 修复词面覆盖向量序的问题 |

> 所有默认保持现网行为（无 rerank、无阈值、无候选扩召回）；逐项灰度。

---

## 5. 测试与评测

### 5.1 单测/集成

- `retriever`：候选扩召回参数校验（`candidate_k < top_k` 钳制/报错）；PG 回表授权二次校验保留；未授权候选不进入 rerank；
- `reranker`：provider 解析、超时/异常/空结果 fail-open 保留原序并记指标；top_k 截断；输入文本组装（title+content）与长度截断；
- `postprocess/reorder`：`expand_context` 不覆盖高向量分；相邻扩展只作用于已授权来源且数量受控；
- 阈值：默认全关行为不变；标定配置生效时边界值（等于阈值保留/丢弃语义需一致性）；RRF 分不被误用 cosine 阈值；
- 评测 `run config` 记录 candidate_k/rerank/threshold 参数与模型（见 [11](11-评测口径与检索可观测性优化.md)）。

### 5.2 实验与验收

| 实验 | 变量 | 指标 | 判据 |
|---|---|---|---|
| E-R1 | rerank on/off（候选 20/30） | Hit@1/@3/@5/@10、nDCG@10、MRR、P95、成本 | 排序指标提升（尤其 Hit@1/nDCG），P95 在预算内 |
| E-R2 | `expand_context` 修复前后 | 群应答/知识对话检索相关切片 | 无召回退化；审计分数说明一致 |
| E-R3 | 阈值标定（dense / rerank 分） | 正例召回损失、负例过滤率、unknown 误答率 | 不因阈值丢命中（或损失在预设范围）；unknown 误答下降 |
| E-R4 | 低置信路由开关 | 需要扩检索/拒答的题比例、最终正确率、延迟 | 低置信样本最终正确率提升，延迟受控 |

- 必须用**固定候选集**做 rerank on/off 对照（同一批召回候选），避免与混合检索/改写混淆；再在完整链路上复测。
- 阈值实验须按数据分布/问题切片报告，不能只报一个均值；参见 [评测/踩坑/10](../../../评测/踩坑/10-不跑基线的优化是假优化.md)、[11](../../../评测/踩坑/11-样本量不足-方差吃掉结论.md)、[12](../../../评测/踩坑/12-阈值拍脑袋.md)。

---

## 6. 风险与边界

| 风险 | 应对 |
|---|---|
| rerank 模型部署/调用依赖与延迟 | 独立服务/异步超时/熔断；fail-open 保留原序；先离线评测再灰度 |
| rerank 成本随候选数线性上升 | 候选 20 起步；只在低置信/高价值场景启用可配置；评测成本对比 |
| 阈值误杀或量纲误用 | 默认关闭；分通道标定与版本记录；禁止 cosine 阈值套 RRF/rerank |
| `expand_context` 改动影响群应答行为 | 先补测试；开关控制；与 rerank 分工清晰（扩展≠重排） |
| 分数语义破坏前端/评测 | `RetrievedChunk.score` 文档明确；新增诊断字段而非混用；评测按通道记录 |
| 沙盒结果与生产不一致 | 沙盒先验证方向，生产路径用真实 Milvus/PG 复测（[11](11-评测口径与检索可观测性优化.md)） |

---

## 7. 源码与关联文档

源码：
- `apps/rag-server/src/rag_server/modules/knowledge/retriever.py:82-187`（排序、`expand_context`）
- `apps/rag-server/src/rag_server/modules/knowledge/chat.py:145-162`（检索结果直入 prompt/citations）
- `apps/rag-server/src/rag_server/modules/agents/responder.py:842-884`（群应答检索与 `expand_context=True`）
- `apps/rag-server/src/rag_server/settings.py:110-111,159-160`（`rag_top_k`、知识预算）
- `apps/rag-server/src/rag_server/modules/evals/retrieval_metrics.py:123-227`（nDCG/MRR/Hit/Recall 口径）

关联文档：
- [01 Run #14 与 Run #13 检索评测深度诊断](01-Run14与Run13检索评测深度诊断.md)
- [05 混合检索 BM25 与 RRF 融合优化](05-混合检索BM25与RRF融合优化.md)
- [07 查询理解与多轮改写优化](07-查询理解与多轮改写优化.md)
- [08 召回后处理与上下文预算优化](08-召回后处理与上下文预算优化.md)
- [存储与检索 10 · 检索后处理与查询理解优化方案](../10-检索后处理与查询理解优化方案.md)
- [评测/踩坑/12 · 阈值拍脑袋](../../../评测/踩坑/12-阈值拍脑袋.md)
