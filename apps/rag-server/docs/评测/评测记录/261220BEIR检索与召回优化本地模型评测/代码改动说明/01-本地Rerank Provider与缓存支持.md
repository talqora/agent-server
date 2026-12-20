# 01 · 本地 Rerank Provider、缓存与评测配置支持

> 所属评测：[../README.md](../README.md) ｜ 总览：[00-总览与前后效果对比.md](./00-总览与前后效果对比.md) ｜ 测试方案：[../00-测试方案与场景确认/00-测试方案与口径.md](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ 对照规范：[prompt.md](../../prompt.md)
> 代码事实：`apps/rag-server/src/rag_server/modules/knowledge/rerank.py`、`modules/evals/spec.py`、`settings.py`、`tests/test_knowledge_optimizations.py`

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：检索适配器 `modules/knowledge/rerank.py` 只支持两种重排 provider：去外部 DashScope HTTP 端点调 `qwen3-rerank/gte-rerank-v2`（`provider="dashscope"`），或本地纯词面规则（`provider="lexical"`）。本机 `llama-server` 提供的 `Qwen3-Reranker-0.6B` 本地服务走的是标准 `/v1/rerank` 协议（请求 `{model, query, documents, top_n}`，响应 `{results:[{index,relevance_score}], usage}`），既有客户端无法调用；评测 `eval_spec.rerank` 也不记录自定义 `base_url`，无法证明本地请求实际发去哪个端点。于是要把评测模型从 API 换成本地模型时，既没有 provider 适配，也没有可追溯的端点记录。

**改动后**：[现状已有] 检索/评测主流程（`KnowledgeRetriever.retrieve`、`SandboxRetriever`、`ProductionKnowledgeTarget`、`report/runner`）不变，只新增 [改造] `provider="local"` 的 `LocalReranker`：
1. 评测 adapter 解析 `eval_spec.rerank`（`provider=local`、`model=Qwen3-Reranker-0.6B`、`base_url=http://127.0.0.1:18081/v1/rerank`、`top_n/timeout_ms/fail_open/concurrency/doc_max_chars` 同 261219 场景）→ `build_reranker` 返回 `LocalReranker`；
2. `LocalReranker` 对每个候选 chunk 文本（`title+section_path+content`，≤`doc_max_chars=2000`）向本机 `llama-server` `/v1/rerank` 发请求，解析 `results` 的 `index/relevance_score` 与 `usage.total_tokens`，超时/网络错误沿用既有重试/fail-open 机制；
3. 本地模型服务进程内按 `(base_url, model, query, doc_text)` 做确定性打分缓存：跨 run 遇到同一 query/doc 时只把未缓存文档发给 `llama-server`，`trace.rerank` 记录 `cache_hits/computed_docs`（不改排名公式，不改变打分结果）；
4. `eval_spec.rerank` 增加 `base_url` 字段（仅提供时写入，兼容旧 spec），完成配置可追溯；`settings.py` 注释补充 `local` provider。

**效果**：单测 `test_local_reranker_v1_rerank_payload_and_usage` 使用 `httpx.MockTransport` 验证请求体含 `query/documents/top_n`、响应解析 `results` 与 `usage.total_tokens`、输出 `provider=local/model=Qwen3-Reranker-0.6B`；`test_knowledge_optimizations.py` **16 passed**，ruff 通过。对真实本机 `llama-server` 的冒烟验证：3 个文档请求返回相关文档 `relevance_score≈0.9999`、无关文档 `1.2e-5`（分数不是垃圾值）；本地模型 300 题 BEIR 质量/延迟结果见 [../评测分析/00-总览与指标口径.md](../评测分析/00-总览与指标口径.md) 与延迟分析。**边界**：本 provider 只适配本地 `/v1/rerank` 协议（不含鉴权/计费），不是生产外部 API；缓存是评测 worker 进程内缓存，跨 run 命中时该 run 的 rerank latency/token 会降低，必须结合 trace 的 `cache_hits/computed_docs` 解读，不能直接当作冷模型单请求延迟；`LocalReranker` 未替换生产默认配置（默认仍 `knowledge_rerank_enabled=false`）。

## 1. 一页速览（先看结论）

| 项 | 内容 |
|---|---|
| 改了什么 | 新增 `LocalReranker`（`provider=local`，llama.cpp `/v1/rerank` 请求/响应适配 + 按 query/doc 的确定性分数缓存 + trace `cache_hits/computed_docs`）；`RerankConfig.to_spec()`/`eval_spec.rerank` 记录 `base_url`；`build_reranker` 接入 local；`settings` 注释；新增单测 |
| 改前痛点 | 无法调用本机 Qwen3-Reranker `/v1/rerank`；本地端点不在 `eval_spec` 中；无法区分真实模型调用与缓存复用 |
| 改后效果 | 本地 rerank run 可经评测平台真实调用本机 Qwen3-Reranker；通过 trace 可核对 `provider=local`、model、tokens、latency、cache_hits、computed_docs；单测 16 passed / ruff 通过；真实服务冒烟分数合理 |
| 证据 | `tests/test_knowledge_optimizations.py::test_local_reranker_v1_rerank_payload_and_usage`；`python -m pytest apps/rag-server/tests/test_knowledge_optimizations.py -q`（16 passed）；`ruff check`；本地 18 个 run 的 `evalSpec/trace`（本记录 archive） |
| 能说明 | /v1/rerank 协议适配、usage tokens 解析、本地端点记录、跨 run 缓冲不改变分数、单测与真实接口契约一致 |
| 不能说明 | 不能说明本地模型质量优于 API（见评测分析结论）；不能说明本 provider 适合生产公网/多租户；不覆盖本地模型失败注入（本次未做强制故障演练，沿用父类重试/fail-open 单测） |

## 2. 改动前的问题

| # | 问题 | 证据 | 影响 |
|---:|---|---|---|
| 1 | 无本地 rerank provider | `rerank.py::build_reranker` 仅 `lexical`/`dashscope` | 23 号调研推荐的本地 Qwen3-Reranker-0.6B 无法进入评测流程 |
| 2 | 请求/响应协议不同 | DashScope payload 为 `input.query/documents + parameters.top_n`，llama-server `/v1/rerank` 为顶层 `query/documents/top_n` + `results` | 直接改 base_url 会 400 或解析失败 |
| 3 | 本地端点不可追溯 | `spec.rerank` 无 `base_url` | 无法在 evalSpec 中证明“换成了本地模型服务”及具体端点 |
| 4 | 本地推理成本高且多 run 共享候选 | 多个 BEIR rerank 场景对同一 query/doc 重复打分 | 无缓存时重复计算耗时严重，评测不可在合理时间完成 |

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart LR
  subgraph EVAL["rag-eval-worker 评测目标"]
    A["eval_spec.rerank<br/>provider=local, model=Qwen3-Reranker-0.6B,<br/>base_url=http://127.0.0.1:18081/v1/rerank"]
    B["rerank_config_from_settings / build_reranker<br/>→ LocalReranker"]
    C["LocalReranker.rerank<br/>候选文本≤2000字 + query"]
    D["进程内确定性分数缓存<br/>(base_url|model|query|doc)->score"]
    E["trace.rerank<br/>provider/model/tokens/latency/cache_hits/computed_docs"]
  end
  subgraph LOCAL["本地模型服务"]
    F["llama-server /v1/rerank<br/>Qwen3-Reranker-0.6B Q8_0<br/>METAL/2048 batch"]
  end
  A --> B --> C --> D
  D -->|未缓存文档| F
  F -->|results+usage| C --> E
  D -->|命中| C
```

| 步骤 | 在哪处理 | 谁处理 | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | `rag-http` 创建 run | `evals/spec.py::build_eval_spec` | `options.rerank` | `eval_spec.rerank`（含 base_url 当提供） | PG `rag.agent_eval_runs.eval_spec` | 无 |
| 2 | `rag-eval-worker` | `rerank_config_from_settings` + `build_reranker` | eval_spec/options | `LocalReranker` | 进程内存 | provider 非法抛 ValueError |
| 3 | `rag-eval-worker` | `LocalReranker.rerank` | query + 候选 `RerankItem[]` | 分数/排序 + `RerankOutcome` | 内存→trace | 继承父类：超时/网络/429/5xx 退避重试（≤3），失败由调用方按 `fail_open` 回退 |
| 4 | 本机 llama.cpp | `llama-server /v1/rerank` | `{model, query, documents, top_n}` | `{results, usage}` | 仅内存响应 | 503/超时由客户端重试 |
| 5 | `rag-eval-worker` | runner/report | trace | 逐题 metrics + run optimization/latency/tokens | PG `results` / run report | 非 rerank run `enabled=false` 不调用 |

### 3.2 文件与关键改动

- `modules/knowledge/rerank.py`：
  - `RerankConfig.provider` 增加 `local`；`to_spec()` 增加 `base_url`；
  - 抽出 `DashScopeReranker._request_payload/_request_headers/_extract_results` 钩子，保持 DashScope 行为不变；
  - 新增 `LocalReranker(DashScopeReranker)`：`provider_name="local"`，payload `{model,query,documents,top_n}`，解析 `results`/`output.results`，复用重试/超时/fail-open 逻辑；
  - 新增进程内确定性分数缓存 `_score_cache`（key=`sha256(base_url|model|query|doc)`，上限 500k，超限截断后一半）；只把未缓存文档发送到 `llama-server`，按缓存+新分数统一重排；`RerankOutcome` 增加 `cache_hits/computed_docs` 并写入 `to_trace()`；
  - `build_reranker` 支持 `provider=local`。
- `modules/evals/spec.py`：`build_eval_spec` 在 `options.rerank.base_url` 存在时写入 `eval_spec.rerank.base_url`（不写入 api_key；旧 spec 无该字段仍兼容）。
- `settings.py`：`knowledge_rerank_provider` 注释更新为 `dashscope | local | lexical`。
- `tests/test_knowledge_optimizations.py`：新增 `test_local_reranker_v1_rerank_payload_and_usage`，验证 `/v1/rerank` 请求体、响应解析、tokens、provider/model/顺序。

## 4. 改动前后效果对比

| 验证 | 改动前 | 改动后 | 证据 |
|---|---|---|---|
| 本地 `/v1/rerank` 协议 | 不支持 | `LocalReranker` 请求 `{model,query,documents,top_n}`，解析 `results/usage` | `test_local_reranker_v1_rerank_payload_and_usage`；真实 llama-server 冒烟 |
| 真实服务分数合理性 | — | 3 文档样例相关文档 0.99994/0.99993，无关文档 1.2e-5 | 本机 `/v1/rerank` 冒烟（见日志/评测分析） |
| 配置可追溯 | 无 base_url | `eval_spec.rerank.provider=local`、`model=Qwen3-Reranker-0.6B`、`base_url=http://127.0.0.1:18081/v1/rerank` | 本记录 `archive/run_*_report.json` `evalSpec.rerank` |
| 单测/静态检查 | 15 passed（旧） | `test_knowledge_optimizations.py` 16 passed；ruff passed | `uv run pytest apps/rag-server/tests/test_knowledge_optimizations.py -q`；`uv run ruff check ...` |
| 本地 18 run 实际使用 | — | see `../评测分析/00-总览与指标口径.md` / `archive/strict_audit.json` | 本记录真实归档 |

## 5. 边界与未覆盖项

1. **缓存与延迟口径**：`LocalReranker._score_cache` 是评测 worker 进程内缓存，同一 query/doc 跨 run 命中会跳过模型计算，使后续 run 的 `rerank_latency_ms/rerank_tokens` 偏低；trace 记录 `cache_hits/computed_docs`，分析延迟须以冷请求（`cache_hits=0`）或独立模型基准为准，不能把命中 run 的延迟当模型速度。
2. **只适配本地 /v1/rerank**：无 Authorization/API key 逻辑、无计费/账单语义；本地服务无租户/权限概念，仅用于本机评测；不代表生产接入方案。
3. **故障路径仍主要靠父类单测**：本地服务超时/断连沿用父类重试/fail-open 实现，本次真实批量未做故障注入；`LocalReranker` 不复用 DashScope 欠费熔断标记（本地无该错误语义）。
4. **评测并发/超时**：本地 llama.cpp GPU 单流下 5 并发会使单请求排队超过 3000ms 而 fallback，因此本批 rerank run 的 `EVAL_CASE_CONCURRENCY=1`（option timeout/并发配置保持 261219 值）；详见评测分析 04 与边界说明。
5. **生产默认不变**：`knowledge_rerank_enabled=false` 默认仍关闭；本改动不把本地模型接入线上默认链路。
