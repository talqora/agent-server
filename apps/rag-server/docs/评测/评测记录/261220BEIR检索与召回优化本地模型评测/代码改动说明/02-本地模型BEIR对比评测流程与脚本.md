# 02 · 本地模型 BEIR 对比评测流程与脚本

> 所属评测：[../README.md](../README.md) ｜ 总览：[00-总览与前后效果对比.md](./00-总览与前后效果对比.md) ｜ 测试方案：[../00-测试方案与场景确认/00-测试方案与口径.md](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ 规范：[prompt.md](../../prompt.md)
> 代码事实：`00-测试方案与场景确认/` 下 `selected_runs.json`、`run_local_beir.py`、`postprocess.py`、`generate_pages.py`、`serve_pages.py`、`benchmark_local_models.py`、`finalize_archive.py`、`capture_media.js`

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：261219 的 BEIR 对比评测脚本是绑定 `text-embedding-v4`/DashScope 写的，不能直接复用来跑本地模型；也没有本地模型 vs API 的专门对照/证据链/本地延迟基准流程。

**改动后**：[新增] 一套仅用于本记录的评测驱动与后处理脚本（不放生产运行路径）：
1. `selected_runs.json` 从 261219 的 20 个 BEIR 官方 run 精确派生 18 个本地唯一配置（只替换 rerank/embedding 模型服务，含 gte 对照槽位映射），并列出 20 组 local↔API 对比关系；
2. `run_local_beir.py` 调真实评测平台 API 创建/轮询 18 个本地 BEIR run，创建时校验 `evalSpec` 的 `embedding_model=qwen3-embedding:0.6b`、`chunker=splitter-v1`、`parser=builtin-v1`、`rerank=local/Qwen3-Reranker-0.6B`，把 attempts/runId/specHash/耗时写 `archive/run_manifest.json`；
3. 运行后由 `tools/export_eval_runs.py` 导出 `archive/run_<id>_{report.json,results.jsonl}`；`postprocess.py` 读取本地归档与 261219 API 归档，生成 `strict_audit.json`、`comparisons.json`、`analysis_summary.json`、`gap_overview.json`、`dataset_snapshot.json`、`evidence_chain_audit.json`；
4. `benchmark_local_models.py` 直接测本地 Ollama embedding 冷查询与 llama-server rerank 单组件延迟，并引用 261219 `cold_query_latency.json` 做 API 对照；`generate_pages.py`/`serve_pages.py`/`capture_media.js` 从真实归档生成报告页、监控页并完成真实截图+连续录屏；`finalize_archive.py` 生成 `archive/README.md`/`reference_sources.json`/`SHA256SUMS`。

**效果**：本批 18 个本地 run 全部真实执行并归档，20 组配对对比与本地延迟基准产出；BM25 对照与 API #72 结果一致验证了评测流程/平台未漂移。边界：这些是评测脚本而非产品代码；不改变生产默认行为；本地 rerank 使用进程内确定性缓存，延迟解读须区分冷/缓存命中。

## 1. 一页速览（先看结论）

| 项 | 内容 |
|---|---|
| 改了什么 | 新增 261220 本地模型 BEIR 对照评测脚本链：场景映射、真实 run 驱动、后处理配对/证据链、本地延迟基准、报告/监控页、媒体采集、归档 |
| 改前痛点 | 261219 脚本绑定 API 模型；缺乏本机本地模型服务下的可复现场景映射、同题对比与证据归档 |
| 改后效果 | 18 个本地 run + 20 组 local/API 配对；`strict_audit` 全绿（模型统一、无 fallback）；BM25 对照零差异；产出完整 archive/screenshots/videos |
| 证据 | 本记录 `archive/`、`screenshots/`、`videos/`、`00-测试方案与场景确认/run_manifest.json`、`archive/logs/` |
| 能说明 | 评测流程与 261219 BEIR 场景一致（代码/配置可核对），只更换模型服务；归档可复现 |
| 不能说明 | 不代表生产部署/中文集/生成评测；本地 rerank 缓存命中 run 的延迟不能与 API 冷调用直接横比 |

## 2. 改动前的问题

| # | 问题 | 证据 | 影响 |
|---:|---|---|---|
| 1 | 261219 驱动只接受 `text-embedding-v4` 与 DashScope rerank | `261219/00-测试方案与场景确认/run_benchmark.py` `MODEL_EXPECTED=text-embedding-v4` | 直接复用无法跑本地模型，或模型配置校验失败 |
| 2 | 无本地 vs API 同题配对脚本 | 261219 postprocess 只读本记录官方 30 组 | 需要跨记录把本地 run 与 261219 同配置 run 逐题配对 Bootstrap |
| 3 | 本地模型耗时/缓存与并发特性未被记录 | 本地 llama-server 3000ms 超时下并发 5 会产生 fallback（本轮 abort 的 run #112/#113） | 不处理会污染质量结论，必须记录并发/缓存口径 |
| 4 | 交付要求截图+录屏+归档 | prompt.md §6.1/§6.2/§7 | 需要可复现的监控页、报告页、真实浏览器采集与 SHA256 归档 |

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart TD
  A["261219 BEIR 官方 20 run evalSpec.options"] --> B["selected_runs.json<br/>18 local configs + 20 comparisons"]
  B --> C["run_local_beir.py<br/>POST /api/internal/agent-eval/runs"]
  C --> D["rag-http / Pulsar / rag-eval-worker<br/>本地 Ollama embedding + 本地 llama-server rerank"]
  D --> E["PG agent_eval_runs/results + SQLite 向量缓存"]
  E --> F["tools/export_eval_runs.py -> 本记录 archive/run_*"]
  F --> G["postprocess.py<br/>strict_audit/comparisons/analysis_summary/gap_overview/evidence_chain_audit"]
  F --> H["benchmark_local_models.py<br/>本地组件延迟基准"]
  G --> I["generate_pages.py + serve_pages.py + capture_media.js<br/>报告页/监控页/截图/录屏"]
  G --> J["finalize_archive.py<br/>README/reference_sources/SHA256SUMS"]
```

| 步骤 | 在哪处理 | 谁处理 | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | 本记录本机 | `selected_runs.json`（生成时读取 261219 archive） | 261219 BEIR reports | 18 local_runs + 20 comparisons | `00-测试方案与场景确认/selected_runs.json` | 缺 archive 报错 |
| 2 | 本机脚本 | `run_local_beir.py` | selected_runs + API token | 创建/轮询 run、校验 evalSpec、manifest | `archive/run_manifest.json`、`archive/logs/` | 配置不符立即退出；run failed 记录错误并停止 |
| 3 | 评测平台 | `rag-eval-worker`（本地模型环境） | eval_spec | 逐题结果 + run metrics | PG `rag.agent_eval_runs/results`、`storage/eval_cache/embeddings.sqlite3`、本地 Milvus/PG（生产目标） | 超时/fail-open 记录 trace；本地并发 1 避免超时 |
| 4 | 本机脚本 | `tools/export_eval_runs.py` | API run IDs | report.json + results.jsonl + runs_index.json | `archive/` | HTTP 错误退出 |
| 5 | 本机脚本 | `postprocess.py` | 本记录+261219 API archive | 审计/配对/汇总/差距/证据链 | `archive/*.json` | 缺 run 报错 |
| 6 | 本机脚本 | `benchmark_local_models.py` | BEIR 查询、语料、本地 Ollama/llama-server、261219 cold latency | 本地组件延迟 JSON | `archive/local_model_latency_benchmark.json` | 服务不可达报错 |
| 7 | 本机浏览器 | `generate_pages.py` + `serve_pages.py` + `capture_media.js` | 真实 archive 数据 | HTML 报告页/监控页/截图/WebM | `/tmp/rag261220opt/pages`、`screenshots/`、`videos/` | pageerror 记录 |
| 8 | 本机脚本 | `finalize_archive.py` | archive 全部文件 | README/reference_sources/SHA256SUMS | `archive/` | 缺文件记录 |

### 3.2 文件与关键实现

- `selected_runs.json`：从 261219 BEIR 官方 20 run 复制 `options`，仅将 rerank 替换为 `provider=local/model=Qwen3-Reranker-0.6B/base_url=http://127.0.0.1:18081/v1/rerank`，保留 `top_n/timeout_ms/fail_open/concurrency`；gte 专用槽位 #49/#96 映射到同配置本地 run；记录 20 组 comparisons。
- `run_local_beir.py`：创建前检查 Ollama/llama-server 健康与模型存在；创建后校验 `embedding_model= qwen3-embedding:0.6b`、`chunker=splitter-v1`、`parser=builtin-v1`、`rerank.provider=local`；支持 resume/force/仅 label；不换模型、不静默重试换模型。
- `postprocess.py`：严格审计、20 组配对 Bootstrap（13 项指标）、配置一致性/模型差异、latency/token 对照、分组差距、数据集快照、逐题证据链（本地+API）。
- `benchmark_local_models.py`：Ollama embedding 冷查询（唯一后缀，无缓存）与 llama-server rerank 直接 HTTP 基准（并发1/5），引用 261219 API 冷查询基准。
- `generate_pages.py`：从真实 archive 生成总览/配对明细/差距/模型配置/逐 run/代表逐题证据/归档页与监控页 `monitor.html`；`serve_pages.py` 提供静态服务与评测 API 代理（token 不进入页面）；`capture_media.js` 用 Playwright 真实创建/轮询本地验证 run 并连续录像+截图。
- `finalize_archive.py`：写 `archive/README.md`、`reference_sources.json`（含本地权重与 261219 API 对照文件 SHA256）、`SHA256SUMS`。

## 4. 改动前后效果对比

| 验证 | 改动前 | 改动后 | 证据 |
|---|---|---|---|
| 本地 BEIR 场景执行 | 无 | 18 个本地 run 全部 completed（详见 `archive/run_manifest.json` / `analysis_summary.json`） | `archive/strict_audit.json` |
| 与 261219 场景一致性 | — | options 除模型服务外与对应 API run 一致；BM25 对照 nDCG 与 API #72 一致 | `archive/gap_overview.json` |
| 同题配对对比 | 无 | 20 组 comparisons（含 qwen3/gte/非 rerank/production） | `archive/comparisons.json` |
| 本地延迟基准 | 无 | 直接测本地 embedding/rerank 组件延迟并与 261219 API cold latency 对照 | `archive/local_model_latency_benchmark.json` |
| 归档/媒体 | 无 | archive 文件 + SHA256 + 真实截图/录屏/元数据 | `archive/SHA256SUMS`、`screenshots/`、`videos/` |

## 5. 边界与未覆盖项

1. **不是生产工具**：脚本仅服务本记录，模型端点/路径硬编码本机地址（127.0.0.1）；不提交生产部署。
2. **并发与缓存口径**：本地 rerank 组 `EVAL_CASE_CONCURRENCY=1`，避免 3000ms 超时 fallback（API 原批次为 5）；本地 rerank provider 进程内分数缓存使后续共享 query/doc 的 run 延迟/token 偏低，trace 有 `cache_hits/computed_docs`；质量不受影响，延迟以冷 run 与直接基准为准。
3. **API 对照不重跑**：直接读取 261219 归档，记录其文件 SHA256（`reference_sources.json`）；跨批硬件/服务端时间不同，API 延迟只作参考对照。
4. **未覆盖**：本地 Q4/更大模型、多并发压测、生产灰度、中文集、回答/裁判/LLM 改写。
