# 沙盒代码逻辑快照（archive/sandbox_snapshot）

> 归档目的：评测沙盒（`SandboxRetriever`）内部包含 dense / BM25 / hybrid-RRF / include_title / 向量缓存等**评测专用召回逻辑**；项目仓库代码会持续迭代，如果不单独保存该逻辑快照，未来沙盒代码修改后将无法确认“当时这个结果到底怎么算出来的”。因此本目录只归档**沙盒评测逻辑本身及其直接依赖**；**项目仓库的业务/生产代码不整仓归档**（只记录 SHA256 指纹用于识别后续变更）。
>
> 快照时间：2026-12-19 ｜ 对应本批次 Run #29–#33（其中 #29/#30/#31/#33 为沙盒目标；#32 为真实生产检索器目标，不属于本沙盒快照范围）。

## 1. 本快照包含什么

| 文件 | 来源/说明 | 是否完整源码副本 |
|---|---|---|
| `sandbox.py` | `apps/rag-server/src/rag_server/modules/evals/sandbox.py` 完整字节副本（432 行）：沙盒切分、BM25、dense 余弦、hybrid RRF、include_title、trace | ✅ 完整 |
| `cache.py` | `apps/rag-server/src/rag_server/modules/evals/cache.py` 完整字节副本：沙盒使用的 SQLite 向量缓存 `EmbeddingCache` / `CachedEmbeddingClient` | ✅ 完整 |
| `adapter_and_spec_excerpts.py` | 从 `targets.py`（`chunk_to_context/context_to_chunk/RetrievalOutcome`、`SandboxExactTarget`）与 `spec.py`（`build_eval_spec` 参数冻结）摘录的评测胶水代码片段，带源文件行号 | 片段（不改动原仓库代码） |
| `run_configs.json` | 本批次 5 组 run 的 payload 与 `eval_spec` 关键字段（target/retrieval/index、specHash） | 配置快照 |
| `source_manifest.json` | 快照生成时间、git HEAD、相关文件 SHA256（含生产依赖 `splitter.py`/`llm.py`/`retriever.py` 指纹）、快照文件哈希、runId/specHash | 指纹清单 |
| `SHA256SUMS` | 本目录文件校验清单（由 `archive/SHA256SUMS` 一并覆盖 `sandbox_snapshot/...`） | — |

> 说明：`sandbox.py` 依赖项目中的生产函数 `rag_server.modules.knowledge.splitter.split_text` 与 `RetrievedChunk` 数据类，以及 `LlmClient` 的 Embedding 调用；按用户要求这些项目仓库代码**不复制进快照**，其路径与 SHA256 记录在 `source_manifest.json`。若以后这些文件改了，可用指纹对照判断是否影响历史沙盒复现，并在下轮评测升 `eval_spec` 的切分/解析版本或另做严格 A/B。

## 2. 沙盒具体执行逻辑（按 `sandbox.py` 当前快照）

### 2.1 入口与配置

`SandboxExactTarget`（`adapter_and_spec_excerpts.py`）从 `eval_spec` 读取并传给 `SandboxRetriever`：

- `mode`：`dense` / `bm25` / `hybrid`（默认 `dense`；非法 mode 直接抛 ValueError）；
- `include_title`：默认 `false`；来自 `spec.index.include_title`（`build_eval_spec` 由 `options.include_title` 冻结）；
- `chunk_size` / `chunk_overlap`：`spec.index` 或 settings 默认（本批 800/100）；
- `rrf_k`：默认 60（来自 `spec.retrieval.rrf_k`）；
- `candidate_k`：来自 `spec.retrieval.candidate_k`（默认 20；`retrieve_with_trace` 取 `max(top_k, candidate_k or 20)`）；
- `top_k`：来自 `spec.retrieval.top_k`（本批 10；retrieval 任务 `build_eval_spec` 取 `max(top_k, cutoff, max(k_values))`）；
- `embed_concurrency`：settings `eval_embed_concurrency`（本批 2）；
- `cache_path`：`storage/eval_cache/embeddings.sqlite3`；`embedding_model/embedding_dim` 来自 `LlmClient`/settings（本批 `text-embedding-v4` / 1024）。

### 2.2 切分与 chunk 字段（`_build_chunks`）

- 有 corpus（BEIR 300 题场景）时遍历 `corpus` 每篇 `{id,title,text}`：跳过 `id` 或 `text` 为空；用**生产 `split_text(content, SplitOptions(chunk_size=800, chunk_overlap=100))`** 切分；没有别的切分算法。
- fixture 场景（无 corpus）遍历 `fixture["knowledge"]` 的 `{title,content}`，`doc_id=""`。
- 每个 chunk（`_SandboxChunk`）字段：
  - `chunk_id`：自增整数（从 1 开始）
  - `chunk_index`：文档内片段序号（从 0 开始）
  - `doc_id`：corpus 原始 id（fixture 模式为空）
  - `context_id`：`{doc_id}#{piece_idx}`（fixture 为 `fixture-{doc_idx}#{piece_idx}`）
  - `title`：原始标题
  - `content`：切片正文
  - `retrieval_text`：`include_title && title` 时为 `f"{title}\n{piece}"`，否则为 `piece`（仅 `retrieval_text` 用于 embedding 和 BM25；`content` 仍为纯正文）
  - `vector`：dense/hybrid 模式下的 1024 维向量（内存）

### 2.3 建索引（`build_index`）

1. `self._chunks = self._build_chunks()`；若 0 chunk 返回构建统计 `index_built=false`。
2. `mode in ("dense","hybrid")`：把全部 `chunk.retrieval_text` 按 **batch=10** 切批，使用 `CachedEmbeddingClient(self._llm, cache=EmbeddingCache(...), stats=...)`，在 `asyncio.Semaphore(eval_embed_concurrency)` 下 `asyncio.gather` 并发调用 `embed(batch)`；若返回向量数与 chunk 数不一致抛 `RuntimeError`；逐 chunk 挂 `vector`。
3. `mode in ("bm25","hybrid")`：在内存构建 `_BM25Index([chunk.retrieval_text ...])`。
4. 构建统计 `_build_stats`：`index_built/chunks/mode/include_title/chunk_size/chunk_overlap/embedding_model/embedding_dim/cache{hits,misses,tokens,embed_ms,calls}/build_ms`。

### 2.4 BM25 打分（`_BM25Index`）

- 分词 `_bm25_tokens`：转小写，`[a-z0-9]+` 且长度 ≥2 的 ASCII token；CJK 连续串长度 ≥2 时切成**2-gram**（长度 1 保留单字）；不做 stemming/停用词/同义词。
- 索引：每 chunk 词频 tf、文档长度 `doc_len`（token 数）、平均长度 `avgdl`、`df[term]` 与 postings `(doc_idx, tf)`。
- 参数固定 `k1=1.5`、`b=0.75`；`idf = ln((N - df + 0.5)/(df + 0.5) + 1.0)`。
- `scores(query)`：query 分词后按**去重后的 term** 累加；每个命中文档得分：
  `Σ idf * (tf*(k1+1)) / (tf + k1*(1 - b + b*dl/avgdl))`；无 token 返回全 0。
- 召回时按 `(-score, idx)` 排序，**只保留 score > 0** 的前 `candidate_k` 个 chunk。

### 2.5 Dense 打分

- `_cosine(a,b)`：点积 /（L2 范数乘积）；空向量、长度不一致或某范数为 0 返回 0.0。
- 查询文本 `query` 经 `CachedEmbeddingClient` 单条缓存/调用得到 qvec；对所有 chunk 的 `vector` 逐一算 `_cosine`，按 `(-score, idx)` 稳定排序，取前 `candidate_k`。
- 无 ANN/阈值/Milvus/权限过滤/PG 回查；全部 12,281 chunks 精确遍历（纯 Python，CPU 单线程）。

### 2.6 召回与融合（`retrieve_with_trace`）

- 入参 query、top_k；空 query / top_k<=0 / 无 chunks → 返回空列表并记录 `retrieval_total` trace。
- `safe_top_k=max(1, top_k)`；`candidate_k=max(safe_top_k, spec.candidate_k or 20)`；`route_top_n=min(candidate_k,20)`。
- dense 路由（dense/hybrid）：query embed → `query_embed` 统计 → 余弦排序取 `candidate_k` 命中；`route_top["dense"]` 记录前 `route_top_n` 的 `doc_id/context_id/chunk_id/score/rank`。
- BM25 路由（bm25/hybrid）：BM25 打分排序（score>0）取前 `candidate_k`；`route_top["bm25"]` 同上。
- 最终结果：
  - `dense`：`dense_hits[:safe_top_k]`；`candidate_doc_ids` 为 dense 前 candidate_k 命中 chunk 的去重 doc_id（按 idx 保序）。
  - `bm25`：`bm25_hits[:safe_top_k]`；`candidate_doc_ids` 同理。
  - `hybrid`：**chunk 级 RRF**，对 dense_hits 和 bm25_hits 每个命中按名次 rank（从 1 开始）累加 `1/(rrf_k + rank)`；按 `(-rrf_score, idx)` 排序取前 `safe_top_k`；`candidate_doc_ids` 为两路 candidate_k 命中并集（按 idx 去重 doc_id 保序）；`fused_top` 记录融合后前 `min(route_top_n,10)`。
- 返回 `RetrievedChunk`：`chunk_id/chunk_index/content/score(四舍五入4位)/source_type="corpus"或"text"/source_id=0/title/kb_id=0/kb_name="沙盒语料"或"沙盒基准"/doc_id/context_id`；trace 顶层固定 `eval_target="sandbox_baseline"`、`is_production=false`、`retrieval_applicable=true`、`context_source="retrieved"`，另含 `retrieval.candidate_k/route_top/fused_top/timings_ms/candidate_doc_ids`。

### 2.7 向量缓存（`cache.py`）

- `EmbeddingCache`：SQLite（WAL）表 `embeddings(key TEXT PK, model TEXT, dim INT, vector BLOB, tokens INT, created_at REAL)`；`key = sha256(f"{embed_model}|{dim}|{text}")`；向量以 `array('f')` 二进制存；线程锁 + 进程内 `_mem` 缓存。
- `CachedEmbeddingClient.embed(input)`：把输入统一为列表；逐条查 `EmbeddingCache.get`；命中直接返回；未命中项通过 `LlmClient.embed_with_usage(missing_texts)` 调真实 API 并写回 `put_many`；累计 `calls/hits/misses/tokens/embed_ms`。
- 注意：缓存 key 含 model+dim+完整文本；`include_title=true` 的标题文本是不同 key，会重新嵌入；同模型/同文本才命中。

### 2.8 边界与明确不包含

- **不包含**：Milvus/ANN、owner/kb 权限过滤、PG 正文回查、`KnowledgeRetriever` 的阈值/expand_context/词面重排、生产 `top_k=6`、生产 `ingestion.py` 的解析/对象存储/文档状态机。
- 本批次中这些只用于 `#32 production_dense`：它走 `ProductionKnowledgeTarget`（用隔离评测租户写 PG chunks/docs + Milvus，再调用真实 `KnowledgeRetriever.retrieve_for_agent`），**不是本沙盒**，其代码逻辑属于评测目标适配+项目生产代码，不在本沙盒快照范围（见 [../README.md](../README.md) 与 [评测分析 04](../../评测分析/04-评测逻辑与代码边界说明.md)）。
- 因此沙盒结果只代表“同语料+同切分+同 embedding 客户端下的评测参考基线/算法消融”，不能直接当成生产检索链路效果。

## 3. 后续沙盒代码变了怎么复现/对比

1. **先 diff**：把当前仓库 `src/rag_server/modules/evals/sandbox.py`、`cache.py` 与本目录快照对比：
   ```bash
   diff -u docs/评测/评测记录/261219BEIR检索与召回测试基准/archive/sandbox_snapshot/sandbox.py \
           apps/rag-server/src/rag_server/modules/evals/sandbox.py
   ```
   有差异就说明“旧结果由旧沙盒逻辑产生、新结果由新逻辑产生”，不得直接混比；需要在新沙盒上重跑旧 payload 或在报告中标注版本/哈希。
2. **检查生产依赖是否漂移**：对照 `source_manifest.json` 中 `splitter.py`、`llm.py`、`retriever.py` 的 SHA256；若变化，可能影响切分/embedding 客户端/`RetrievedChunk` 语义。
3. **冻结配置**：本批 payload 在 `run_configs.json`，`eval_spec` 在 `archive/run_<id>_report.json`，逐题结果与证据链在 `archive/`；要复现旧结果可在临时副本中用本快照 `sandbox.py`/`cache.py` 替换当前 evals 模块后按相同 payload 运行（仅用于复现，不建议直接覆盖工作区版本）。
4. **当前快照校验**：`source_manifest.json` 记录了生成时的 git HEAD（`64baf1a`）与上述文件的 sha256；`archive/SHA256SUMS` 覆盖本目录所有文件。
