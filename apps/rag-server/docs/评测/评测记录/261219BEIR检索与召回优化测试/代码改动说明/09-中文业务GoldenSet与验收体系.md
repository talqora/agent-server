# 09 · 中文业务 Golden Set v0 与验收体系

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与前后效果对比.md) ｜ 对照优化方向：[08-中文业务Golden Set与生产验收体系](../../261219BEIR检索与召回测试基准/优化方向/08-中文业务Golden Set与生产验收体系.md)
> 数据事实：`apps/rag-server/eval_datasets/zh-business-golden-v0/`（38 题/155 docs，dataset_id=9，seed_hash `51988254674b03ca`）；构建脚本 `apps/rag-server/tools/build_zh_business_golden_v0.py`；结果 `archive/run_83..86_report.json`、`archive/run_98..103_report.json`；`archive/dataset_snapshot.json`

> **实际评测覆盖与更正（必读）**：本数据集是**中文 v0 探索集**（38 题/155 docs，doc 级 gold、无人工 `gold_evidence`、无越权/注入/多轮切片），只在中文 10 组官方 run 使用（全部 `sandbox_baseline`），**BEIR 不适用、不可横比**。充值后已完成 dense/hybrid/rerank 补测 #98–#103（真实新嵌入索引 970,357 + 查询 844 tokens；#98 dense v1 96.86%、#99 dense v2 86.55%（-10.31pp p=0.001）、#100 hybrid v2 90.98%、#102 +doc1 91.92%、#103 +rerank 95.14% 仍低于 #98 96.86%）；本文件旧版“只跑 BM25 4 组 / dense、rerank 未测”的欠费阶段表述已过时。中文 10 组没有 `production_knowledge`、没有中文 analyzer 的生产验证；完整覆盖见 [10-审计](./10-代码改动与实际评测覆盖审计.md)。

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（`[现状已有]`）**：`eval_datasets/` 有 BEIR SciFact（英文科学摘要）、多跳/记忆/后端文档（task=rag）等数据集，但**没有一个中文业务检索 golden set**（task=retrieval 且带切片/金标）；`docs/评测/` 261216/261219 调研均指出中文业务门槛（Recall@10≥92%、MRR≥0.85、零命中≤2%、越权 0、P95≤200/500ms 等）只是纸面目标，无法验收切分 v2、查询规则/改写与中文 BM25/dense 效果。

**改动后（`[新增]`）**：新增 `eval_datasets/zh-business-golden-v0/`（schema 3.0、task=retrieval、status=capability、version 0.1、language zh-CN、license Apache-2.0 AND CC-BY-4.0 AND CC-BY-SA-3.0）：
- **语料**：复制自 `backend-expert-zh-docs-v1/corpus.jsonl` 的 155 篇官方中文文档（Kubernetes/TiDB/APISIX/RocketMQ/Dubbo/DolphinScheduler，约 91 万字符；固定 commit/许可证见 `LICENSE-NOTICE.md` 与源 `provenance/`）。
- **用例 38 条**：22 条源 grounding 原题（`ZH-G01..22`，复用原 `relevant_doc_ids`）；8 条源 `metadata.chat_message` 真实口语化提问（`ZH-T01..08`，切片 `short_query_typo`）；8 条基于官方文档手写的检索题（`ZH-E01..08`，含多文档/否定/长文/FAQ）。
- **切片**：fact_lookup、entity_abbr、negation_polarity、multi_gold、long_doc/table、chunk_boundary/faq、short_query_typo（按规则自动标注；multi_gold 仅 2 题 warning；无人工 gold_evidence，EvidenceRecall 不适用；无多轮/越权/注入切片——v0 明确缺口）。
- **构建与加载**：`tools/build_zh_business_golden_v0.py` 生成 `dataset.yaml/cases.jsonl/corpus.jsonl/PROVENANCE.md/LICENSE-NOTICE.md/CHANGELOG.md`；`rag_server.modules.evals.dataset_loader.load_dataset_dir` 校验通过；`GET /api/internal/agent-eval/datasets` 同步为 dataset_id=9；`quality_report` 给出 slices/gold_coverage=100%/warnings（含重复题检测）。
- **验收体系**：沿用平台的 doc 级/证据级/切片/CI/归因口径与 `prompt.md` 门禁建议；第一阶段跑了 BM25 4 组（#83–#86）；**充值后续跑完成 dense/hybrid/rerank 6 组（#98–#103）**：真实新嵌入索引 970,357 + 查询 844 tokens（#98 781 + #101 3 题 63），dense_v1 96.86%、v2 dense 86.55%、hybrid v2 90.98%、hybrid+doc1 91.92%、hybrid+rerank 95.14%/Hit 100%；检索六项门禁指标在 v0 口径 PASS，但越权/注入/证据金标/多轮/top20 人工评估仍未验收。

**效果**：从“无中文检索金标”变为有可版本化、可复现、带许可证与切片的 v0 探索集，并完成 BM25（v1 91.88%/97.37%、v2+title 89.11%/97.37%）与充值后 dense/hybrid/rerank（#98–#103）验证；但 38 题规模、doc 级 gold、无证据金标/越权/注入/多轮切片决定了它**不能作为生产验收门禁**；已补完 dense/hybrid/rerank，后续仍需扩题到 100–300 题并补越权/注入/多轮/人工证据金标；且 v2 dense 显著低于 v1（-10.31pp p=0.001），原因待分离。

## 1. 一页速览（先看结论）

| 项 | 内容 |
|---|---|
| 改了什么 | 新增中文 golden v0 数据集（38 题/155 docs，schema 3.0，切片+许可证+provenance）与确定性构建脚本；评测平台同步为 dataset_id=9；官方共 10 组（BM25 #83–#86 + dense/hybrid/rerank #98–#103） |
| 改前痛点 | 无中文检索金标/切片/门禁；无法用中文验证结构切分/查询规则；中文业务达标无口径 |
| 改后效果 | v0 校验通过（gold_coverage 100%）；BM25 v1 91.88%/97.37%、v2 89.11%/97.37%（与 v1 Hit 相同、nDCG -2.77pp 不显著）；rule 模式指标不变；建立后续补测清单 |
| 证据 | `archive/run_83..86_report.json`、`archive/dataset_snapshot.json`（file hashes）、`screenshots/06-zh-golden-v0.png`、`eval_datasets/zh-business-golden-v0/PROVENANCE.md` |
| 能说明 | 中文集结构/许可证/切片/加载/评测通路可用；不耗 API 的 BM25 冒烟闭环建立 |
| 不能说明 | 不能说明中文业务已达 Recall@10≥92%/MRR≥0.85/零命中≤2%/越权 0/P95 等门禁；v0 非 holdout、无人工证据 span、无多轮/越权/注入题 |

## 2. 改动前的问题

| # | 问题 | 证据 | 影响 |
|---:|---|---|---|
| 1 | 无中文检索 golden | 现有 retrieval 任务只有 `beir-scifact`（英文） | 切分/中文句界/口语/表格/FAQ/否定等优化无法在中文验收 |
| 2 | 无切片/证据/门禁 | 无 task=retrieval 的中文集 | 无法计算 Recall@10/MRR/零命中/越权等中文门槛 |
| 3 | 中文语料无检索题映射 | `backend-expert-zh-docs-v1` 是 task=rag 30 例，只有 22 条 grounding 有 `relevant_doc_ids` | 无法直接做中文检索评测 |
| 4 | 尚缺中文 dense/hybrid/rerank 与门禁基线 | 新增 embedding/rerank 会依赖付费 API | 第一阶段仅 BM25；充值后已补 #98–#103（dense/hybrid/rerank）并做门禁对照 |

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart TD
  subgraph BUILD["本机构建（不调用模型 API）"]
    B1["tools/build_zh_business_golden_v0.py<br/>读 backend-expert-zh-docs-v1<br/>corpus.jsonl + cases.jsonl"]
    B2["组装 38 cases + 切片规则<br/>+ provenance/许可证/dataset.yaml"]
    B3["load_dataset_dir 校验<br/>(schema v3/quality_report)"]
    B4["rag-http GET /datasets 同步<br/>EvalService.sync_datasets"]
  end
  subgraph RUN["评测执行 rag-eval-worker"]
    R1["SandboxExactTarget<br/>chunker=v1/v2 + include_title/section<br/>+ query rule/off + doc cap"]
    R2["BM25-only（不调用 embedding/rerank）"]
    R3["逐题 metrics/trace 写 PG<br/>→ archive/run_83..86_*"]
  end
  subgraph STORE["落点"]
    PG[("PG rag.agent_eval_datasets(id=9)/cases/corpus<br/>agent_eval_runs/results")]
    FS[("eval_datasets/zh-business-golden-v0/*<br/>archive/dataset_snapshot.json")]
  end
  B1 --> B2 --> B3 --> B4 --> PG
  B2 --> FS
  B4 --> R1 --> R2 --> R3 --> PG
  R3 --> FS
```

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | 本机（uv python） | `build_zh_business_golden_v0.py::main` | 源数据集 corpus/cases、人工 8 条补充题 | `dataset.yaml/cases.jsonl/corpus.jsonl/PROVENANCE.md` 等 | `apps/rag-server/eval_datasets/zh-business-golden-v0/` | 文件不存在/JSON 解析失败报错退出 |
| 2 | 本机/评测模块 | `dataset_loader.load_dataset_dir` | 数据集目录 | 规范化 payload + quality_report（gold_coverage/slices/duplicate/warnings） | 内存；返回校验结果 | schema 非法抛 `DatasetValidationError` |
| 3 | `rag-http` | `EvalService.sync_datasets/_seed_payload` | payload | `agent_eval_datasets` 行（id=9）+cases/corpus 入库 | PG `rag.agent_eval_datasets/cases/corpus` | seed_hash 变更会重写用例；本次无重复题 |
| 4 | `rag-eval-worker` | `AgentEvalRunner.run` → `SandboxExactTarget` | dataset 9 + BM25 options | 4 组 run #83–#86 指标/trace | PG `agent_eval_runs/results`；归档 `archive/run_83..86_*` | 不调用外部模型（BM25-only），无欠费风险 |
| 5 | 本机 | `export_eval_runs.py`/`postprocess.py`/`generate_evidence.py` | 4 组 run | report/JSONL/summary/evidence/snapshot | `archive/` | 导出失败中止 |

### 3.2 数据落点表

| 产物 | 落点 | 说明 |
|---|---|---|
| 中文语料 | `eval_datasets/zh-business-golden-v0/corpus.jsonl`（155 行）；PG `rag.agent_eval_corpus`（dataset_id=9） | 复制自 backend-expert-zh-docs-v1；许可证与来源见 `LICENSE-NOTICE.md`/`PROVENANCE.md` |
| 用例/切片/gold | `cases.jsonl`（38 行，`slices` + `relevant_doc_ids` + `ground_truth.gold_docs`）；PG `rag.agent_eval_cases` | doc 级 gold；无人工 `gold_evidence`（EvidenceRecall 不适用） |
| 数据集清单/哈希 | `dataset.yaml`；`archive/dataset_snapshot.json`（zh_* 文件 sha256） | seed_hash `51988254674b03ca`；version 0.1；schema 3.0 |
| 评测结果 | PG `rag.agent_eval_runs/results`（run #83–#86、#98–#103）；`archive/run_83..86_report.json/results.jsonl`、`archive/run_98..103_report.json/results.jsonl` | 独立批次，不与 BEIR 横比；`exploration_runs_index.json` 亦登记 |
| 质量告警 | `quality_report`（在 dataset fixture / `GET /datasets` 的 qualityReport） | multi_gold=2<5 warning、无 gold_evidence warning、重复题已修正（ZH-G10/ZH-E06 原重复，已改 E06） |

### 3.3 文件/函数与关键实现

- `tools/build_zh_business_golden_v0.py`：读取源数据集；22 条 grounding 原题重标切片并转 retrieval（`judge_enabled=false`）；8 条 `metadata.chat_message` 口语版；8 条人工补题（Secret 类型/ConfigMap vs Secret/NetworkPolicy 默认隔离/探针区别/TiDB 隔离级别/污点与容忍度/RocketMQ 寻址/Dubbo 序列化）；`_slices_for` 规则标注 fact_lookup/entity_abbr/negation_polarity/multi_gold/long_doc/table/chunk_boundary/faq；写 `PROVENANCE.md` 与 `dataset.yaml`（min_cases=20、min_slice_cases=5，quality_report 显示 gold_coverage=1.0、slices、warnings）。
- 源数据集未改；新数据集为独立 slug/版本；构建脚本不调用任何模型 API（可离线重放）。
- 验收指标口径与 `docs/评测/评测记录/prompt.md`/优化方向 08 对齐：doc 级 Recall@10/Hit@3/Hit@5/MRR/nDCG@10/零命中；证据级（本集不适用）；延迟分项；越权/注入（本集未含，需后续版本）。

## 4. 改动前后效果对比

| 验证 | 改动前 | 改动后 | 证据 |
|---|---|---|---|
| 数据集可用性 | 无中文 retrieval 集 | 38 题/155 docs，schema v3 加载通过，dataset_id=9，seed_hash `51988254674b03ca` | `archive/dataset_snapshot.json`、`run_83_report.json` |
| BM25 v1 基线（800/100 字符） | — | nDCG@10 91.88%、Hit@10 97.37%、Recall@10 97.37%、MRR 90.79%、零命中 1/38（1,467 chunks） | `archive/run_83_report.json` |
| BM25 v2 结构切分+标题/章节 | — | nDCG@10 89.11%、Hit@10 97.37%、Recall@10 97.37%、MRR 86.40%（4,816 chunks）；vs v1 Δ-2.77pp p=0.227 不显著 | `archive/run_84_report.json`、`comparisons.json` |
| query rule 模式 | — | #85 与 #84 指标完全一致（该集规则未触发有效改写） | `archive/run_85_report.json` |
| docagg=1 | — | #86 与 #84 指标完全一致（BM25 下 top10 已每文档 1 条） | `archive/run_86_report.json` |
| dense/hybrid/rerank 补测 | — | #98 dense_v1 96.86%；#99 dense v2 86.55%（vs #98 -10.31pp p=0.001）；#100 hybrid v2 90.98%；#102 +doc1 91.92%；#103 +rerank 95.14%/Hit 100%（仍低于 #98 96.86%） | `archive/run_98..103_report.json`、[../评测分析/06-中文GoldenSet-v0评测分析.md](../评测分析/06-中文GoldenSet-v0评测分析.md) |
| 单测/回归 | 旧 230 | 245 passed；中文数据构建脚本 ruff 通过 | `pytest` |

## 5. 边界与未覆盖项

1. **不是生产验收门禁**：38 题、单 trial、无人工证据 span、multi_gold 仅 2 题、无 multi_turn/cross_language/unauthorized/injection 切片；`entity_abbr` 用宽正则（38/38）口径偏宽；不能据此宣称中文业务 Recall@10≥92%/MRR≥0.85/零命中≤2%/越权 0 等达标。
2. **已补测但仍未覆盖**：充值后已完成 dense/hybrid/rerank #98–#103（真实新嵌入索引 970,357 tokens），但中文仍只有 38 题、doc 级 gold、无人工证据 span/越权/注入/多轮切片、无 `production_knowledge` 与中文 Milvus analyzer 验证；v2 dense 显著下降的原因未分离；六项检索门禁 PASS 不能代替生产验收。
3. **v2 BM25 暂降**：v2 结构切分在 BM25-only 下 nDCG 低于 v1（-2.77pp，p=0.227 不显著）；chunk 数 4,816 偏多（平均约 189 字），需调 target/max token 并复测，不可据此判定 v2 无效。
4. **数据合规**：语料为官方开源中文文档（固定 commit/许可证保留在源数据集 provenance）；新集 PROVENANCE 已注明来源；内部评测可用，如对外分发需携带原许可证声明。
5. **后续扩容计划（仍未执行）**：扩至 100–300 题；补表格/长文/FAQ/多轮/口语/错别字/跨语言/多跳/无答案/越权/注入/相反断言切片与人工证据金标；拆 dev/holdout；3 trials 稳定性；生产 shadow replay 回流。充值后已完成 dense/hybrid/rerank #98–#103、真实冷查询基准与复跑验证 #104（见分析 08）。
