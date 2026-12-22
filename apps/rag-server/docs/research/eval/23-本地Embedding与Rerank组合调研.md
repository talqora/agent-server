---
title: "本地 Embedding + Rerank + Chat 模型组合调研"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-20
updated: 2026-12-20
tags: [research, embedding, rerank, chat, local, apple-silicon, bilingual, rag]
source: "评测/技术调研/23-本地Embedding与Rerank组合调研.md"
---

# 本地 Embedding + Rerank + Chat 模型组合调研

> 公开分数来自 2026-12-20 官方模型卡/榜单；「本机实测」为本机 Ollama 实测。本机组合需作为**独立评测批次**，不与 261219 的 `text-embedding-v4` 混批比较。

## 1. 本机配置（实测）

- **MacBook Pro / Apple M5 Pro**：18 核 CPU（6 Super + 12 Performance）、20 核 GPU（Metal 4）、**48 GB 统一内存**、可用磁盘 ~141 GiB、macOS 26.4（arm64）。
- **已装 Ollama**：`qwen3-embedding:0.6b`（Q8_0，639 MB）、`qwen2.5:7b`（Q4_K_M）。
- **本机实测** `qwen3-embedding:0.6b`：冷启动 2.06 s；预热后单 query **14.4–17.2 ms**（1024 维）；5 文档批量 **59.5 ms**；100% GPU；Ollama 默认 32K 上下文预占 ~5.8 GB 内存。

## 2. 推荐总览

| 场景 | Embedding | Rerank | Query 改写 | 答案生成 | 资源占用（估算，全部常驻） |
|---|---|---|---|---|---|
| **主推：全本地中英均衡（质量/速度/许可）** | **Qwen3-Embedding-4B**（Q4 ~3GB） | **Qwen3-Reranker-0.6B**（Q8 ~1GB） | **Qwen3.5-9B**（Q4 ~8GB，关思考+JSON） | **Qwen3.6-35B-A3B**（Q4 23GB，3B 激活） | **~36–38GB（偏紧）**：emb 3 + rerank 1 + 改写 8 + 答案 24–26；改写换 4B 或共用答案 → **~30–31GB** |
| 省内存 / 中文优先 | Qwen3-Embedding-4B（Q4 ~3GB） | Qwen3-Reranker-0.6B（Q8 ~1GB） | Qwen3.5-4B（Q4 ~4.5GB，<1s） | **GLM-4.7-Flash**（MIT，Q4 19GB，中文写作强） | **~29–32GB**：emb 3 + rerank 1 + 改写 4.5 + 答案 20–22（4 模型可常驻） |
| 极速开发 / 高并发 | Qwen3-Embedding-0.6B（已装，Q8 ~1–2GB） | Qwen3-Reranker-0.6B（Q8 ~1GB） | Qwen3.5-4B（Q4 ~4.5GB） | Qwen3.5-9B（Q4 ~8GB，可兼改写） | **~14–16GB**：emb 1–2 + rerank 1 + 改写 4.5 + 答案 8 |
| 内存紧张 / 单模型最简 | Qwen3-Embedding-0.6B/4B（1–3GB） | Qwen3-Reranker-0.6B（Q8 ~1GB） | Qwen3.6-35B-A3B（共用，关思考） | Qwen3.6-35B-A3B（Q4 ~24–26GB） | **~27–31GB**：emb 1–3 + rerank 1 + 答案 24–26（省掉改写模型 7–8GB） |
| 质量上限（离线/批处理） | Qwen3-Embedding-4B（Q4 ~3GB） | Qwen3-Reranker-4B（Q4 ~3–4GB） | Qwen3.5-9B（Q4 ~8GB） | **Qwen3.6-27B**（Q4 ~20–21GB，dense ~10–12 tok/s） | **~34–36GB（偏紧）**：emb 3 + rerank 3–4 + 改写 8 + 27B 20–21；建议串行/离线加载 |
| 中文混合检索成熟栈 | BGE-M3（dense+sparse+ColBERT，~1–2GB） | bge-reranker-v2-m3（~1.5–2.5GB） | Qwen3.5-9B（Q4 ~8GB） | GLM-4.7-Flash（Q4 19GB） | **~31–34GB**：emb 1–2 + rerank 1.5–2.5 + 改写 8 + 答案 20–22 |
| 2026 挑战者（单批实测） | microsoft/harrier-oss-v1-0.6b（BF16 1.2GB） | Qwen3-Reranker-0.6B（Q8 ~1GB） | Qwen3.5-9B（Q4 ~8GB） | Qwen3.6-35B-A3B（Q4 ~24–26GB） | **~34–37GB（偏紧）**：emb 1.5–2 + rerank 1 + 改写 8 + 答案 24–26 |
| 非商用研究 / 长列表 rerank | Qwen3-Embedding-4B（Q4 ~3GB） | jina-reranker-v3.5（CC BY-NC，Q4–FP16 ~1–3GB） | Qwen3.5-9B（Q4 ~8GB） | Qwen3.6-35B-A3B（Q4 ~24–26GB） | **~36–39GB（偏紧）**：emb 3 + jina 1–3 + 改写 8 + 答案 24–26；建议共用 35B 或换 9B 答案 |

> 资源占用口径：模型权重 + 常规上下文（embedding 2K / 改写 4K / 答案 8K–16K）的常驻内存估算，均为量化版（Q4/Q8）；48GB 建议常驻总量 ≤ ~32GB（留 ~12GB 给系统与 KV 波动），超出的组合需共用模型或按需加载。模型默认 256K/198K/32K 上下文会额外预占数 GB（本机 0.6B embedding 默认 32K 即占 5.8GB），必须按需设置 `num_ctx`。

主推组合许可全部 Apache-2.0，3B 激活 MoE 答案模型约 35–40 tok/s、9B 改写约 1–2s（M3/M4 Pro 48GB 估算，M5 Pro 未实测）。

## 3. 候选模型

### 3.1 Embedding

| 模型 | 许可 | 参数/维度/上下文 | 中文 | 英文/多语言 | 本机评估 |
|---|---|---|---|---|---|
| **Qwen3-Embedding-4B** | Apache-2.0 | 4B / 2560（MRL 32–2560）/ 32K，100+ 语言 | C-MTEB 72.27（检索 77.03） | 多语言 69.45；Eng v2 74.60 | **首选**：4bit ~2.5–3GB；M4 Pro 参考 743 prefill tok/s |
| **Qwen3-Embedding-0.6B** | Apache-2.0 | 0.6B / 1024 / 32K | C-MTEB 66.33（检索 71.03） | 多语言 64.33；Eng v2 70.70 | **已装实测 15ms/query**；比 4B 低 ~5pp，快 5–10 倍 |
| **microsoft/harrier-oss-v1-0.6b** | MIT | 0.6B / 1024 / 32K，93 语言含 zh | 未公布 C-MTEB | 多语言 v2 **69.0** | 挑战者：0.6B 达 4B 质量；无官方 Ollama，需 MLX/llama.cpp/transformers |
| **BGE-M3** | MIT | 568M / 1024 / 8192 | 中文强、生态成熟 | 均衡但低于 Qwen3-4B | 需要本地 sparse+dense 混合检索时选；纯 dense 不首选 |
| EmbeddingGemma-300m | Gemma Terms | 300M / 768 / 2048 | 无 C-MTEB | 多语言 61.15；Eng v2 69.67 | 上下文仅 2K、质量低；不推荐 |
| 8B+/12B/27B（Qwen3-8B、KaLM-12B、harrier-27B） | 各 | 8B–27B | 8B C-MTEB 73.84 | 8B 多语言 70.58；KaLM 72.3；harrier-27B 74.3 | 4B→8B 仅 +1.1pp，索引慢；不作本机默认 |

### 3.2 Rerank

Qwen3 分数为 Qwen3-Embedding-0.6B top-100 候选重排口径；Jina 为自家协议。

| 模型 | 许可 | 参数/上下文 | 中文 | 英文/多语言 | 本机评估 |
|---|---|---|---|---|---|
| **Qwen3-Reranker-0.6B** | Apache-2.0 | 0.6B / 32K，100+ 语言 | C-MTEB-R 71.31 | MTEB-R 65.80；MMTEB-R 66.36；MLDR 67.28 | **首选**：Q8 ~639MB；llama.cpp `/v1/rerank` / MLX |
| **Qwen3-Reranker-4B** | Apache-2.0 | 4B / 32K | C-MTEB-R 75.94 | MTEB-R 69.76；MMTEB-R 72.74 | 追分/离线/低并发；Q4 ~2.5GB，交互延迟需实测 |
| **bge-reranker-v2-m3** | Apache-2.0 | 568M / 8K | C-MTEB-R 72.16 | MTEB-R 57.03；MMTEB-R 58.36 | 中文成熟备选，英文/多语言弱于 Qwen3-Reranker |
| **jina-reranker-v3.5** | **CC BY-NC 4.0** | 0.6B / 131K / 93 语言，listwise | MIRACL 74.11 | BEIR 63.20；RTEB 70.95 | 列表式长候选更快，GGUF+MLX；**非商用**，商用需授权 |
| 8B+（Qwen3-8B / Nemotron 3.5 8B 等） | 开放 | 8B+ | 8B C-MTEB-R 77.45 | 8B MTEB-R 69.02（低于 4B） | 延迟高，不作默认 |

### 3.3 Chat（改写 / 答案生成）

| 模型 | 许可 | 规模/上下文 | 中文 | 英文/指令遵循 | 本机评估 |
|---|---|---|---|---|---|
| **Qwen3.6-35B-A3B** | Apache-2.0 | 35B / **3B 激活** MoE / 256K（可扩 1M） | C-Eval 90.0；MMLU-Pro 85.2 | MMLU-Redux 93.3；GPQA 86.0 | **首选答案**：Ollama `qwen3.6:35b` Q4 23GB；~35–40 tok/s 估算 |
| **Qwen3.5-35B-A3B** | Apache-2.0 | 35B / 3B 激活 MoE / 262K | C-Eval 90.2；MMLU-Pro 85.3 | IFEval 91.9；GPQA 84.2 | 同档备选；Ollama `qwen3.5:35b` Q4 22GB |
| **GLM-4.7-Flash** | **MIT** | 30B / 3B 激活 MoE / 198K | 官方主推中文写作/翻译/长文本；未公布 C-Eval | SWE-bench Verified 59.2；τ²-Bench 79.5；AIME 91.6 | **中文优先/省内存**：Ollama Q4 19GB；M4 Pro 参考 ~40 tok/s；需 Ollama ≥0.14.3 |
| **Qwen3.5-9B** | Apache-2.0 | 9B dense / 262K / 可关思考 | C-Eval 88.2；MMLU-Pro 82.5 | IFEval 91.5；IFBench 64.5 | **首选改写**：Ollama `qwen3.5:9b` ~7GB；也可作轻量答案 |
| **Qwen3.5-4B** | Apache-2.0 | 4.7B dense / 262K | C-Eval 85.1；MMLU-Pro 79.1 | IFEval 89.8；IFBench 59.2 | **极速改写**：Ollama ~3.5GB，<1s 级 |
| Qwen3.6-27B / Qwen3.5-27B | Apache-2.0 | 27B dense / 262K | C-Eval 91.4 / 90.5；MMLU-Pro 86.2 | 3.5-27B IFEval 95.0；3.6 SWE-bench 77.2 | 质量上限，但 48GB 约 10–12 tok/s；离线用 |
| gpt-oss-20b | Apache-2.0 | 20.9B / 3.6B 激活 / 131K | C-Eval **71.4**（弱） | MMLU-Pro 74.8；IFEval 88.2 | 英文最快（~83 tok/s），中文为主不推荐 |
| Qwen4-35B-A3B（2026-12 新） | Apache-2.0 | 35B-A3B / 1M | 未公布 C-Eval | 官方自述对标 Qwen3.8 | 37GB Q4，在 48GB 同跑过紧；暂不推荐 |

## 4. 内存与延迟预算（M5 Pro 48GB）

| 模型（主推组合） | 体积/常驻估算 | 单请求延迟估算（待实测） |
|---|---|---|
| Qwen3-Embedding-4B（Q4） | ~3 GB | query 几十 ms 级 |
| Qwen3-Reranker-0.6B（Q8） | ~1–1.5 GB（含 KV） | top-20 候选 0.3–1.5s |
| Qwen3.5-9B（Q4，改写） | ~8 GB（4K ctx） | 50–100 token / 约 1–2s |
| Qwen3.6-35B-A3B（Q4 23GB，答案） | ~24–26 GB（8K–16K ctx） | 首 token 0.5–2s，~35–40 tok/s 估算 |
| **全部常驻合计** | **~36–38 GB（偏紧）** | 改写改用 Qwen3.5-4B 或与答案模型共用可降至 ~30–31GB |

- 各模型必须限制 `num_ctx`（embedding 2K、改写 4K、答案 8K–16K），避免默认 256K/198K 上下文预留吃满内存（本机 0.6B embedding 默认 32K 即占 5.8GB）。
- 用 `keep_alive` / `OLLAMA_MAX_LOADED_MODELS` 控常驻：embedding 常驻，改写用 4B 或与答案共用 35B-A3B；更宽松可选 GLM-4.7-Flash 或 Qwen3.5-9B 作答案。

## 5. 落地要点

**检索**
1. 两阶段：粗召回 top-50~100 → rerank → top 5~10 送生成；Anthropic 公开实验混合+rerank 使 top-20 失败率 5.7%→1.9%（-67%）。
2. Qwen3-Embedding query 侧加 `Instruct: {task}\nQuery: {q}`（文档不加，指令用英文，官方称 +1–5%）；harrier 同规则。
3. **维度与现有项目保持一致**：项目 `.env` 为 `MILVUS_VECTOR_SIZE=1024` + `text-embedding-v4`（默认 1024 维；`settings.py` 默认 768 是本地 nomic 旧值，被 `.env` 覆盖；Milvus 建集合后启动校验维度不等会直接报错）。候选模型中 **Qwen3-Embedding-0.6B / harrier-0.6b / BGE-M3 原生 1024 维**，可直接匹配；**Qwen3-Embedding-4B 原生 2560 维**，需显式传 `dimensions=1024`（取前 1024 维后重新 L2 归一化；Ollama `/api/embed` 支持 `dimensions`，但 `LlmClient.embed` 目前未传，走 4B 需补参数或把 vector_size/集合改为 2560；官方未公布 1024 维下的分数，需自测损失）；`MILVUS_VECTOR_SIZE` 也可用 MRL 截到 2048。**换 embedding 模型即使维度相同也必须全量重建索引/新集合**，不能与旧 `text-embedding-v4` 向量混用，且须独立评测批次。
4. **rerank 必须走 `/v1/rerank`**（llama.cpp `llama-server --reranking --pooling rank` 或 MLX/Transformers），不要走 `/v1/embeddings`（全零/垃圾分）；社区 GGUF 可能缺 reranker tensor，需已验证权重并 sanity check。

**Query 改写**
1. 按需触发（多轮指代/口语长句/跨语言/多跳），短独立 query 跳过；结果按 `hash(query+最近 N 轮)` 缓存 TTL 1h。
2. 关思考（Qwen3.5/3.6 默认 `<think>`，不支持 `/nothink`，用 `enable_thinking=false` / Ollama `think:false`）；严格 JSON：`{"rewritten","must_keep","sub_queries","need_retrieval"}`，temperature 0–0.3，max_tokens 256–512，超时 1.5–2s fail-open 用原 query。
3. 单列 rewrite on/off 消融，验证对 nDCG@10 与端到端通过率净收益。

**答案生成**
1. RAG 用 temperature 0–0.3（不要用模型卡通用 0.7）、top_p 0.8–0.9、max_tokens 800–2000、上下文 8K–16K、流式；日常关思考，复杂多跳再开。
2. Prompt 要求只依据材料回答、不足明确拒答、句末标引用编号 [1][2]；后处理校验引用编号存在；多轮历史不保留 `<think>` 内容。
3. Ollama 提供 `/api/chat` 与 OpenAI 兼容 `/v1`，现有 `llm_base_url`/`llm_model` 可直接指向本地；rerank 现有 `knowledge_rerank_provider` 仅 `dashscope | lexical`（`settings.py:143-154`），本地需新增 provider（保留 `top_n=50`、`timeout_ms=2000`、`fail_open=True`、`doc_max_chars=2000`）。
4. 评测分层报告：检索指标（Recall/nDCG@10）与生成指标（规则/裁判）分开，补中文业务 golden set 与切片、P50/P95 延迟、内存、索引耗时。

**索引耗时**：Qwen3-Embedding-4B 4bit ~743 prefill tok/s（M4 Pro 参考）→ 12,281 chunks×~400 token 约 1.8h；0.6B 快 5–10 倍，建议离线建索引/缓存。

## 6. 流程图

```mermaid
flowchart TD
    U["用户问题 + 最近N轮历史"] --> R{"需要改写？<br/>多轮指代/口语长句/跨语言/多跳"}
    R -->|"否"| C
    R -->|"是"| RC{"改写缓存命中？<br/>hash(query+历史)"}
    RC -->|"是"| USE["使用缓存 rewritten/must_keep"]
    RC -->|"否"| RQ["本地改写模型：Qwen3.5-9B / 4B<br/>关思考 + JSON schema + 超时1.5-2s"]
    RQ -->|"超时/JSON校验失败"| FO0["fail-open：用原 query"]
    RQ -->|"成功"| USE
    USE --> C
    FO0 --> C{"embedding 缓存命中？"}
    C -->|"是"| HIT["复用查询向量"]
    C -->|"否"| EMB["本地 embedding：Qwen3-Embedding-4B/0.6B<br/>异常重试 / 降级云端 text-embedding-v4（仅非对比批次）"]
    HIT --> REC["Milvus/内存索引粗召回 top-50~100<br/>must_keep 关键词可加 BM25 加权"]
    EMB --> REC
    REC -->|"rerank 超时2s / 不可用"| FO["fail-open 保留粗召回顺序"]
    REC --> RR["本地 rerank：Qwen3-Reranker-0.6B（追分切4B）<br/>走 /v1/rerank；分数 sanity check"]
    RR -->|"分数异常"| FO
    RR --> TOP["取 top 5~10，上下文 8K–16K 预算"]
    FO --> TOP
    TOP --> GEN["本地答案模型：Qwen3.6-35B-A3B / GLM-4.7-Flash<br/>temperature 0–0.3，流式，引用编号"]
    GEN -->|"复杂多跳/对比题"| THINK["开启思考模式 enable_thinking=true"]
    GEN --> OUT["答案 + 引用校验 + 分层指标"]
    THINK --> OUT
    OUT --> EVAL["独立批次评测：SciFact(英) + 中文 golden set<br/>检索 Recall/nDCG@10 与生成指标分开"]
    EVAL -->|"未达 261219 目标线"| ADJ["调整：reranker 4B / embedding 4B / hybrid / 换答案模型 / 调改写"]
    ADJ --> U
    EVAL -->|"达标"| DONE["固化 eval_spec 与生产配置（灰度 + shadow）"]
```

## 7. 来源

| 来源 | 关键信息 |
|---|---|
| https://github.com/QwenLM/Qwen3-Embedding | Qwen3-Embedding 0.6B/4B/8B MTEB/C-MTEB 精确分数、32K/MRL/指令；Reranker 对比表 |
| https://huggingface.co/Qwen/Qwen3-Embedding-4B ; https://huggingface.co/Qwen/Qwen3-Reranker-0.6B | 规格、Prompt、Apache-2.0 |
| https://huggingface.co/microsoft/harrier-oss-v1-0.6b | 0.6B/1024d/32K/93 语言/多语言 69.0/MIT |
| https://huggingface.co/BAAI/bge-m3 ; https://huggingface.co/BAAI/bge-reranker-v2-m3 | MIT / Apache-2.0；dense+sparse+ColBERT |
| https://jina.ai/en-US/models/jina-reranker-v3.5 | v3.5 0.6B listwise，BEIR 63.20/MIRACL 74.11/RTEB 70.95，CC BY-NC 4.0，GGUF+MLX |
| https://huggingface.co/Qwen/Qwen3.5-9B ; https://huggingface.co/Qwen/Qwen3.5-4B ; https://huggingface.co/Qwen/Qwen3.5-35B-A3B | C-Eval 88.2/85.1/90.2；MMLU-Pro 82.5/79.1/85.3；IFEval 91.5/89.8/91.9；262K；Apache-2.0 |
| https://huggingface.co/Qwen/Qwen3.6-35B-A3B ; https://huggingface.co/Qwen/Qwen3.6-27B | C-Eval 90.0/91.4；MMLU-Pro 85.2/86.2；GPQA 86.0/87.8；Apache-2.0 |
| https://www.zhipuai.cn/zh/research/148 ; https://ollama.com/library/glm-4.7-flash ; https://huggingface.co/zai-org/GLM-4.7-Flash | GLM-4.7-Flash 30B-A3B，198K，MIT，SWE-bench Verified 59.2/τ²-Bench 79.5/AIME 91.6 |
| https://ollama.com/library/qwen3.5 ; https://ollama.com/library/qwen3.6 ; https://ollama.com/library/qwen4 ; https://ollama.com/library/qwen3-embedding | Ollama 标签/体积/上下文/MLX 变体/能力 |
| https://huggingface.co/openai/gpt-oss-20b | 21B/3.6B 激活，Apache-2.0，C-Eval 71.4 |
| https://models.fru.dev/boards/mteb-multilingual | MTEB 多语言 v2：harrier-27B 74.3、KaLM-12B 72.3、Qwen3-8B 70.6、Qwen3-4B 69.5、harrier-0.6B 69.0、Qwen3-0.6B 64.3 |
| https://www.anthropic.com/news/contextual-retrieval | top-20 失败率 5.7%→混合 2.9%→+rerank 1.9% |
| https://omlx.ai/benchmarks/h5q85p5b ; https://omlx.ai/benchmarks/6gy4cqsp | Qwen3-Embedding-4B-4bit 743 PP tok/s/峰值 3.0GB；Qwen3-Reranker-0.6B mxfp8 峰值 1.5GB |
| https://willitrunai.com/best-local-llm-for/m3-max-48gb ; https://bestllmfor.com/best/mac-48gb ; https://modeltested.com/hardware/mac-48gb | 48GB Mac 速度估算：Qwen3.6-35B-A3B Q4 ~37.9 tok/s、Qwen3.5-27B ~11.8 tok/s、Qwen3.6-27B ~10.3 tok/s、gpt-oss-20b ~83 tok/s、GLM-4.7-Flash Q8 ~40 tok/s |
| https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp ; https://github.com/ggml-org/llama.cpp/issues/16407 | Qwen3-Reranker 需 `--reranking --pooling rank` 走 `/v1/rerank`；部分 GGUF 缺 tensor 输出垃圾分 |
| 本机实测（2026-12-20） | M5 Pro 48GB、Ollama `qwen3-embedding:0.6b` Q8_0：预热 14.4–17.2ms/query，5 条批量 59.5ms，100% GPU |

## 8. 未实测项

- Qwen3-Embedding-4B、harrier-0.6b 本机延迟与峰值内存（4B 速度为 M4 Pro 参考值）。
- Qwen3-Reranker-0.6B/4B 本机 `/v1/rerank` 延迟（top-20/top-50）。
- Qwen3.5-9B/4B 改写延迟与 JSON 遵循率、关思考在 Ollama 的参数传递方式。
- Qwen3.6-35B-A3B / GLM-4.7-Flash 本机 TTFT、生成速度、中文 RAG 质量、引用准确率。
- 4 模型同时常驻 48GB 的稳定性；必要时共用改写/答案模型或降级 GLM/Qwen3.5-9B。
- harrier 中文业务质量、MRL 降维损失。
- Jina v3.5 商用需授权（CC BY-NC 4.0）。
