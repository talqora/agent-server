# 01 · P0 切分参数接线、索引隔离指纹与 gold_evidence v2 重派生

> 所属评测：[../README.md](../README.md) ｜ 代码提交：`1f8b521`（参数接线/指标）｜ 相关文件：`modules/evals/spec.py`、`modules/evals/targets.py`、`modules/evals/runner.py`、`00-测试方案与场景确认/derive_gold_evidence_v2.py`

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：评测平台在 `rag-http` 的 `EvalService.build_eval_spec` 会把一组实验的切分参数（`chunk_target_tokens/chunk_max_tokens/chunk_overlap_tokens`）写进 `eval_spec.index` 并存入 PostgreSQL `rag.agent_eval_runs.eval_spec`。但真正建库的 `ProductionKnowledgeTarget._build_chunk_plan` 在 `rag-eval-worker` 里读的是 worker 进程环境变量 `settings.knowledge_chunk_*`，**不看 eval_spec**；而且索引指纹 `_index_fingerprint` 里也没有切分参数（也不含 `parser_version`）。结果：不管 run 选项写 300/500/30 还是 700/1200/80，实际都按同一个 worker 环境切，且会误复用同一个隔离 KB——S1/S2/S3 这类切分实验根本测不出差异。另外 `spec.py` 用 `options.get("chunk_overlap_tokens") or 50` 解析，`overlap=0` 会被静默改成 50，S3 的零重叠实验同样失效。同时，BEIR 原始 `gold_evidence`（863 条）带的是 splitter-v1 的 `chunk_index/context_id=doc#v1块号`，切到 splitter-v2 后这些块号指向完全不同的块，证据级指标（EvidenceRecall/Precision）会错配。

**改动后**：
- `rag-http` 创建的 `eval_spec.index` 原样冻结切分参数（0 也保留），记录 `parser_version` 与全部查询改写/后处理参数；
- `rag-eval-worker` 的 `ProductionKnowledgeTarget` 初始化时直接读 `eval_spec.index` 的 `chunk_target_tokens/chunk_max_tokens/chunk_overlap_tokens`，构造 `StructuredSplitOptions` 交给 `splitter.py:split_document`；并把这三个参数和 `parser_version` 写入 `_index_fingerprint`，使不同切分参数落在不同隔离 KB（`rag.knowledge_bases`）与 Milvus 数据分区（同集合内按 owner/kb 过滤），并在 `prepare_stats/trace.index_build.chunk_stats` 记录实际块数/均长/小块率/overlap 率/search_text 开销等质量统计。建库时词块正文写 PostgreSQL `rag.knowledge_base_chunks`、向量与 BM25 文本写 Milvus `knowledge_base_chunks_v2`，评测检索时 `KnowledgeRetriever.retrieve_for_agent` 按 Agent 授权 KB 过滤读取。
- 新增独立脚本 `derive_gold_evidence_v2.py`：用冻结的 B0 切分参数重建 5,183 篇文档的 splitter-v2 块（5,746 块），把原 863 条证据 quote 做空白压缩+小写归一后逐条匹配 v2 块，产出 **quote-only** 证据金标 `gold_evidence_v2.json`（`doc_id+quote`，与具体切分块号解耦），记录版本、来源哈希、匹配数/未匹配数/覆盖率；`AgentEvalRunner` 通过 `options.gold_evidence_override_path` 仅在指标计算时用该派生金标覆盖逐题 `gold_evidence`（不修改数据集文件、不改 seed_hash），并在 run metrics 记录 override 文件 SHA256/版本/覆盖数。

**用户可见效果**：S1/S2/S3/S4 的切分参数真的生效，4 个 run 各自产出独立 KB/fingerprint，可从 `archive/strict_audit.json` 与 `archive/chunk_quality.json` 核对（B0 5,746 块 avg 319 tokens；S1 8,589 块 avg 215；S2 5,273 块 avg 346；S3 overlap 相邻对比例从 B0 56.5% 降到 0.2%；S4 section 占比 0%）；证据指标使用 v2 金标，863/863 条 quote 全部匹配，300 题证据指标分母正确，不再被 v1 块号误导。

## 1. 一页速览（先看结论）

| 项 | 结论 |
|---|---|
| 改了什么 | 切分参数从 eval_spec 接线到真实切分器（含 0 保留）；切分参数进索引指纹实现 KB 隔离；新增 chunk 质量统计落 trace；新增 v2 gold_evidence 重派生与 runner override；spec 补齐后处理/改写参数留痕 |
| 改动前痛点 | 参数表写了不生效；不同切分配置误复用同一 KB；overlap=0 被吞；证据金标绑死 v1 块号导致错配 |
| 改后效果 | S1/S2/S3/S4 出现预期块数/统计差异并各自新 KB；gold v2 覆盖 863/863=100%；所有正式 run metrics 记录 `goldEvidenceOverrideOk=true`；26+ 单测通过（新增参数/指纹/gold override 单测） |
| 证据 | `archive/strict_audit.json`（observedDiffsVsB0/kbId/fingerprint/chunkStatsPresent）、`archive/chunk_quality.json`、`archive/run_127_report.json` metrics.index_build.chunk_stats、`00-测试方案与场景确认/gold_evidence_v2.json`（SHA256 `5575dc17...d15380`） |
| 能说明 | 参数接线与隔离生效；v2 金标匹配覆盖完整；切分实验可在同一链路下比较 |
| 不能说明 | 不代表修复版 splitter-v2（H1）效果；BEIR 摘要无章节所以 S4 仅验证无影响，不能验证章节路径对中文结构化文档的价值 |

## 2. 改动前的问题（代码事实）

1. `ProductionKnowledgeTarget._build_chunk_plan`（`modules/evals/targets.py`）使用 `int(getattr(self._settings, "knowledge_chunk_target_tokens", 500))`，完全忽略 `spec["index"]`。
2. `ProductionKnowledgeTarget._index_fingerprint` 只包含 `dataset_seed_hash/chunk_size/chunk_overlap/embedding_model/embedding_dim/retrieval_mode` 以及 splitter-v2 时的 `chunker_version/include_title/include_section_path/index_version/collection/bm25_analyzer`，**不含 chunk target/max/overlap 与 parser_version**；不同切分参数会落到同一 `kb_name=__eval__:<slug>:<version>:<fp>`，导致 `reuse=True` 复用错误索引。
3. `spec.py` 用 `int(options.get("chunk_target_tokens") or 500)` 等写法，`chunk_overlap_tokens=0` 被 falsy 回退为 50。
4. BEIR 数据集 `cases.jsonl` 的 `ground_truth.gold_evidence` 为 v1 派生（带 `chunk_index/context_id=doc#v1块号`）；`retrieval_metrics._match_evidence` 对 `context_id/chunk_index/quote` 采用 OR 匹配，v1 块号在 v2 切分上会错误命中别的块或漏判。

## 3. 改了什么

```mermaid
flowchart TD
  S1["rag-http EvalService.build_eval_spec<br/>写入 evalSpec.index（含 0 值/parser_version/query/postprocess）"] --> S2["PostgreSQL rag.agent_eval_runs.eval_spec"]
  S2 --> W1["rag-eval-worker ProductionKnowledgeTarget.__init__<br/>读取 spec.index 切分参数"]
  W1 --> W2["_index_fingerprint<br/>dataset+embedding+chunker+chunk_target/max/overlap+parser"]
  W1 --> W3["_build_chunk_plan → StructuredSplitOptions → split_document<br/>输出 content/search_text/section_path/chunk_type/token_count"]
  W3 --> W4["_chunk_quality_stats<br/>块数/均长/p95/小块率/overlap率/search开销/重复率"]
  W3 --> W5["Ollama qwen3-embedding:0.6b<br/>search_text → 1024d 向量"]
  W5 --> W6["PG rag.knowledge_base_chunks<br/>+ Milvus knowledge_base_chunks_v2"]
  W4 --> W7["run metrics.index_build.chunk_stats<br/>trace.retrieval.chunk_*"]
  G1["derive_gold_evidence_v2.py<br/>BEIR quote ↔ B0 v2 chunks"] --> G2["gold_evidence_v2.json<br/>quote-only/version/coverage/hash"]
  G2 --> R1["AgentEvalRunner._apply_gold_evidence_override<br/>覆盖 case.gold_evidence（不改数据集）"]
  R1 --> R2["compute_retrieval_metrics<br/>EvidenceRecall/Precision(v2)"]
```

| 步骤 | 在哪处理 | 谁处理 | 输入 | 输出/产物 | 存到哪里 | 异常/降级 | 状态 |
|---:|---|---|---|---|---|---|---|
| 1 | `rag-http` | `spec.build_eval_spec` | options + settings | `evalSpec.index/query/postprocess` | PG `rag.agent_eval_runs.eval_spec` | 0 值保留、非法转 int 抛错 | 改造 |
| 2 | `rag-eval-worker` | `ProductionKnowledgeTarget.__init__/_index_fingerprint` | eval_spec.index | 切分参数 + 隔离 KB 指纹 | 内存 → KB 名/`index_build` | 指纹变化自动新建 KB | 改造 |
| 3 | `rag-eval-worker` | `_build_chunk_plan` / `split_document` | corpus 文档 + 参数 | chunks | PG/Milvus | 空文档跳过；解析异常记录 | 改造 |
| 4 | `rag-eval-worker` | `_chunk_quality_stats` | chunk plan | chunk 质量统计 | `metrics.index_build.chunk_stats` | 空 plan 返回 chunk_count=0 | 新增 |
| 5 | 本机脚本 | `derive_gold_evidence_v2.py` | cases quote + corpus + B0 切分 | `gold_evidence_v2.json` | `00-测试方案与场景确认/`；hash 入 `archive/dataset_snapshot.json` | 未匹配条目显式记录、排除出指标分母 | 新增 |
| 6 | `rag-eval-worker` | `runner._apply_gold_evidence_override` | options 路径 | 覆盖逐题 gold_evidence | 仅内存 + `metrics.gold_evidence_override` | 文件缺失直接 run failed | 新增 |

**数据落点**：切分参数与 eval_spec 在 PG `rag.agent_eval_runs.eval_spec`（JSONB）；chunk 正文/检索文本在 PG `rag.knowledge_base_chunks`（`content/search_text/section_path/chunk_type/token_count/parser_version/chunker_version`）；向量与 BM25 文本在 Milvus `knowledge_base_chunks_v2`；派生证据金标文件在仓库记录目录（不入库）；每 run 的 chunk 质量在 `rag.agent_eval_runs.metrics.index_build.chunk_stats` 并导出 `archive/run_*_report.json`。

**代码改动位置**：
- `apps/rag-server/src/rag_server/modules/evals/spec.py`：`_opt_int`（显式 0 保留，line 56）、`chunk_target_tokens/chunk_max_tokens/chunk_overlap_tokens` 写入 `index`、`query.rewrite_*` 与 `postprocess.mmr_lambda/per_doc_max_chars` 留痕。
- `apps/rag-server/src/rag_server/modules/evals/targets.py`：`ProductionKnowledgeTarget.__init__` 读取 chunk 参数与 `parser_version`；`_index_fingerprint` 加入 v2 chunk 参数；`_build_chunk_plan` 使用 spec 参数；新增 `_chunk_quality_stats`（line 569）；`prepare_stats`/trace 记录 chunk 参数与统计。
- `apps/rag-server/src/rag_server/modules/evals/runner.py`：`_apply_gold_evidence_override`（line 130）加载派生金标并写 `metrics.gold_evidence_override`。
- 新脚本：`00-测试方案与场景确认/derive_gold_evidence_v2.py`、`derive_gold_evidence_v2_meta.json`、`gold_evidence_v2.json`。
- 单测：`apps/rag-server/tests/test_knowledge_optimizations.py` 新增 `test_eval_spec_preserves_zero_overlap_and_records_postprocess_rewrite_fields`、`test_production_target_chunk_plan_uses_spec_chunk_params`、`test_gold_evidence_override_applies_derived_quotes`。

## 4. 改动前后效果对比

- **单测**：`test_knowledge_optimizations.py` 20 passed + `test_eval_platform_v3.py` 10 passed（合计 30 passed，含本轮新增 3 项：0 值保留/切分参数指纹/gold override）。
- **实测切分参数生效**（来自 `archive/strict_audit.json`/`chunk_quality.json`）：
  - B0（500/800/50）：5,746 chunks、avg 319.0 tokens、p95 479、max 546、<50token 0.31%、overlap 对比例 56.48%、search_text 额外占比 8.17%、section 0%、KB #41、fingerprint `4e9e40db335f5e78`；
  - S1（300/500/30）：8,589 chunks、avg 214.7、p95 291、max 546、overlap 29.68%、build 188.5s、KB #42；
  - S2（700/1200/80）：5,273 chunks、avg 345.6、p95 584、max 749、overlap 38.89%、KB #43；
  - S3（500/800/0）：5,746 chunks、avg 316.3、overlap 0.18%（overlap 生效为 0）、KB #44；
  - S4（section off）：5,746 chunks、section 0%、KB #45、build 2.3s（search_text 与 B0 相同命中 embedding 缓存）。
- **gold v2**：source 863 / matched 863 / unmatched 0 / coverage 1.0；文件 SHA256 `5575dc17eb95bc864b6b438d5ade0d1c3d3b59d449b4b43a2a78351ff4d15380`；所有正式 run `metrics.gold_evidence_override.applied=true`、`sha256` 与 selected 一致、`cases_covered=300`、`matched_evidence_entries=863`（`strict_audit.allGoldEvidenceOverrideApplied=true`）。
- **证据链可核对**：归档 `evidence_chain_audit.json` 每题含 `goldEvidence`（v2 quote）、候选/前 rerank/最终 top10 与 `preRerankMetrics`；实算证据指标分母来自已匹配 863 条（`verify_data.py` 核对每 run 逐题 `evidence_gold_count` 合计 = 863）。

## 5. 边界与未覆盖项

- 未实现 H1 修复版 splitter-v2（跨类型小块合并、token 级 overlap、metadata 清洗）；本轮 S 网格只回答当前 v2 实现下的相对最优。
- BEIR 摘要无 Markdown 标题，所有配置 `section_path_present_ratio=0`，S4 只能证明在无章节语料上 section 开关无影响，不能推出章节路径对中文/技术文档无用。
- `gold_evidence_v2` 基于 B0 切分派生覆盖 100%；其他切分配置的块级覆盖在 `chunk_quality.json.goldEvidenceCoverage` 中按配置重算报告（证据指标匹配用 quote-only，与 chunk 块号解耦）。
- `EvalService --force` 重跑 Q2 时曾清空 `run_manifest.json` 其它条目（驱动脚本缺陷），已用 `repair_manifest.py` 按各 run report + selected_groups 校验重建全部正式条目，并在 manifest 记录修复原因；正式指标不受影响（数据在 DB/归档）。
