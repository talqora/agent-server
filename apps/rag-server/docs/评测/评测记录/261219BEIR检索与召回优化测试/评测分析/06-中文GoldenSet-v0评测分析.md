# 06 · 中文 Golden Set v0 评测分析

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与指标口径.md) ｜ 代码改动：[09-中文业务GoldenSet](../代码改动说明/09-中文业务GoldenSet与验收体系.md) ｜ 生产 SLO：[08](./08-生产SLO与最终验收分析.md)
> 证据：`archive/run_83/84/85/86/98/99/100/101/102/103_report.json`、`archive/run_*_results.jsonl`、`archive/dataset_snapshot.json`、`archive/comparisons.json`、`archive/analysis_summary.json`、`archive/evidence_chain_audit.json`（zh_golden_v0）、`archive/cold_query_latency.json`、`screenshots/06-zh-golden-v0.png`/`13-zh-dense-hybrid-rerank.png`

## 0. 先讲人话：这套流程到底怎么走

**数据准备与同步**：本机执行 `tools/build_zh_business_golden_v0.py`（不调用模型 API）从 `eval_datasets/backend-expert-zh-docs-v1` 的 155 篇官方中文文档语料与 22 条 grounding 题组装出 `eval_datasets/zh-business-golden-v0/`（38 题，schema 3.0：22 原题 + 8 条真实口语化 `chat_message` 提问 + 8 条手写补充题，doc 级 gold、无人工证据 span）→ `load_dataset_dir` 校验通过 → `rag-http GET /api/internal/agent-eval/datasets` 同步为 dataset_id=9（seed_hash `51988254674b03ca`）→ 在 `rag-eval-worker` 沙盒 `SandboxExactTarget` 执行 10 组官方 run：
- BM25 4 组：#83 `splitter-v1` 800/100 字符基线（1,467 chunks）、#84 `splitter-v2` 结构切分+标题/章节（4,816 chunks）、#85 +rule 查询、#86 +每文档最多 1 chunk；
- dense/hybrid/rerank 6 组（同一 `text-embedding-v4`/1024d，真实调用 embedding API 建索引）：#98 `zh_dense_v1`（v1 切分 1,467 chunks，索引 418,270 tokens，38 题查询 781 tokens）、#99 `zh_dense_v2_title`（splitter-v2+标题/章节 4,816 chunks，索引 552,087 tokens）、#100 `zh_hybrid_v2_title`（dense+BM25）、#101 `zh_hybrid_v2_rule`（+rule 规范化）、#102 `zh_hybrid_v2_doc1`（+每文档最多 1 chunk）、#103 `zh_hybrid_v2_rerank`（+qwen3-rerank top50，38/38 实际调用，fallback=0，tokens=183,888）。

**用户可见结果**：#98 dense_v1 nDCG **96.86%**、Hit@10/Recall@10 **100%**、MRR 96.14%；#99 dense v2+标题 86.55%（相对 #98 **显著下降 -10.31pp，p=0.001**）；#100 hybrid 90.98%；#102 hybrid+doc1 91.92%/Hit 100%；#103 hybrid+rerank **95.14%**、Hit@3/Hit@5/Hit@10/Recall@10 100%、MRR 93.42%、零命中 0、P95 487ms（查询向量缓存热；#101 有 3 题 rule 去 @ 规范化触发冷嵌入，P95 374ms），仍低于 dense v1。六项检索指标门禁在 v0 口径下对 #98/#102/#103 均 PASS，但 v0 仍为 38 题探索集（doc 级 gold、无人工证据 span、无多轮/越权/注入切片、multi_gold 仅 2 题），越权攻击集/top20 人工失败率/EvidenceRecall 未验收，**不能宣称生产验收全部通过**；且不能宣称 v2 结构切分/标题提升中文检索。

## 1. 一页速览（结论先行）

| 项 | 结论 |
|---|---|
| 数据集 | `zh-business-golden-v0` v0.1/schema3.0，38 题/155 docs，doc 级 gold，许可证沿用源集（Apache-2.0/CC-BY-4.0/CC-BY-SA-3.0），无 gold_evidence |
| 切片 | fact_lookup=38、entity_abbr=38（宽正则）、negation_polarity=28、long_doc/table=21、chunk_boundary/faq=30、short_query_typo=8、multi_gold=2（warning）；无 multi_turn/cross_language/unauthorized/injection |
| BM25 4 组 | #83 v1 91.88%/Hit 97.37%；#84–#86 v2 89.11%/Hit 97.37%（v2 vs v1 Δ-2.77pp p=0.227 不显著） |
| dense/hybrid/rerank 6 组 | **#98 dense_v1 96.86%/Hit 100%/MRR 96.14%**；#99 dense_v2+标题 86.55%（vs #98 -10.31pp **p=0.001 显著下降**）；#100 hybrid_v2 90.98%；#102 hybrid+doc1 91.92%/Hit 100%；**#103 hybrid+doc1+rerank 95.14%/Hit@3–10 100%/MRR 93.42%/P95 487ms**（rerank tokens 183,888） |
| 真实嵌入/成本 | #98+#99 索引 418,270+552,087 tokens；查询 #98 781 + #101 63 tokens（共 971,201 新嵌入 tokens；#101 3 题去 @ 规范化）；#99/#100/#102/#103 查询 0 新 tokens（同模型缓存命中）；#103 rerank 183,888 tokens |
| 门禁对照（v0 口径） | #98/#102/#103 在 Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、nDCG≥0.80、零命中≤2% 六项 PASS；citation_bounds_ok 100%；越权/注入/人工 top20 失败率/EvidenceRecall/延迟 SLO 未验收或未达标 |
| 关键反例 | v2 结构切分+标题在 dense 上显著伤排序（-10.31pp）；沿 v2 链路 hybrid→doc1→rerank 逐步回升（86.55→90.98→91.92→95.14）但仍未超 dense v1 96.86%；仅 BM25 v2 也 -2.77pp（不显著）；原因未分离（chunks 1,467→4,816、标题/章节前缀重复、检索文本变长、小样本） |
| 未完成 | 扩题至 100–300、人工证据金标、越权/注入/多轮/跨语言/多跳/无答案切片、3 trials、生产 shadow replay |

## 2. 检查点与判定口径

- 数据来源合规：源数据集 `backend-expert-zh-docs-v1` 的 6 个官方 repo 固定 commit 与许可证在源 `provenance/` 与 `LICENSE-NOTICE.md`；新集 `PROVENANCE.md` 记录 22+8+8 来源，数据集独立 slug/version，未改源文件。
- 质量报告（dataset_loader）：cases=38、corpus_docs=155、gold_coverage=1.0、evidence_coverage=0、slices 分布、duplicate_questions=[]、warning（multi_gold=2<5、无 gold_evidence）。
- 指标口径：doc 级按 `doc_id` 去重 top10；无 `gold_evidence` 故 EvidenceRecall/Precision 不适用（`evidence_metrics_applicable=false`）；单 trial；配对 Bootstrap 1000 次（固定 seed）。
- 判定：检索指标门禁按优化方向 08 逐项列出，但**不把 v0 六项 PASS 等同于生产验收通过**（证据/越权/注入/多轮/人工评估/top20 失败率/延迟等另列边界）；v1/v2 比较只作事实记录与待分离原因的线索。

## 3. 实际执行流程与证据

### 3.1 流程与落点

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | 本机 | `build_zh_business_golden_v0.py::main` | 源 corpus/cases + 8 条手写题 | 38 cases/155 corpus/dataset.yaml/PROVENANCE/LICENSE | `apps/rag-server/eval_datasets/zh-business-golden-v0/` | JSON/文件缺失报错 |
| 2 | 本机 | `dataset_loader.load_dataset_dir` | 数据集目录 | 规范化 payload + quality_report | 内存 | schema 非法抛错；本次通过 |
| 3 | `rag-http` | `EvalService.sync_datasets` | 目录 payload | dataset_id=9、cases/corpus 入库 | PG `rag.agent_eval_datasets/cases/corpus` | seed_hash 相同复用 |
| 4 | `rag-eval-worker` | `SandboxExactTarget`（BM25 #83–#86；dense/hybrid/rerank #98–#103） | dataset 9、38 题 | 10 组 run 指标/trace；#98/#99 真实 embedding API 建索引；#103 rerank 38 次 | PG `rag.agent_eval_runs/results`；SQLite `storage/eval_cache/embeddings.sqlite3`；归档 `archive/run_*` | 429 退避；配额/权限类错误熔断；本批 fallback=0 |
| 5 | 本机 | export/postprocess/generate_evidence/generate_pages | 10 组 run | report/JSONL/summary/evidence/snapshot/页面/截图/录屏 | `archive/`、`screenshots/`、`videos/` | 失败中止不伪造 |

### 3.2 结果表（`archive/run_83..103_report.json`）

| 标签 | Run | 配置 | chunks | nDCG@10 | Hit@3 | Hit@10 | Recall@10 | MRR | 零命中 | P95 | 新嵌入/rerank tokens |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| zh_bm25_v1 | #83 | bm25 + splitter-v1 800/100 + off | 1,467 | 91.88% | 94.74% | 97.37% | 97.37% | 90.79% | 1 | 1ms | 0/0 |
| zh_bm25_v2_title | #84 | bm25 + splitter-v2 + 标题/章节 | 4,816 | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 3ms | 0/0 |
| zh_bm25_v2_rule | #85 | 同上 + rule | 4,816 | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 2ms | 0/0 |
| zh_bm25_v2_docagg | #86 | 同上 + doc1 | 4,816 | 89.11% | 94.74% | 97.37% | 97.37% | 86.40% | 1 | 3ms | 0/0 |
| **zh_dense_v1** | **#98** | dense v1 + 真实 API 新嵌入 | 1,467 | **96.86%** | 97.37% | **100%** | **100%** | **96.14%** | 0 | 277ms | 索引 418,270 / 查询 781 / rerank 0 |
| zh_dense_v2_title | #99 | dense v2 + 标题/章节 + 真实 API 新嵌入 | 4,816 | 86.55% | 97.37% | 100% | 100% | 81.67% | 0 | 3ms | 索引 552,087 / 查询 0 / rerank 0 |
| zh_hybrid_v2_title | #100 | hybrid(dense+BM25) v2 + 标题/章节 | 4,816 | 90.98% | 97.37% | 97.37% | 97.37% | 89.04% | 1 | 3ms | 0/0 |
| zh_hybrid_v2_rule | #101 | 同上 + rule | 4,816 | 90.98% | 97.37% | 97.37% | 97.37% | 89.04% | 1 | 374ms（3题冷查询） | 查询 63 / 0 |
| zh_hybrid_v2_doc1 | #102 | 同上 + doc1 | 4,816 | 91.92% | 97.37% | 100% | 100% | 89.47% | 0 | 3ms | 0/0 |
| **zh_hybrid_v2_rerank** | **#103** | hybrid v2 + doc1 + qwen3-rerank top50 | 4,816 | **95.14%** | **100%** | **100%** | **100%** | **93.42%** | 0 | 487ms | 0 / 183,888 |

配对（`archive/comparisons.json`）：`#98 vs #83` Δ+4.98pp p=0.191 不显著；`#99 vs #98` Δ-10.31pp（CI[-15.85,-4.81]pp，p=0.001 显著）；`#100 vs #99` Δ+4.43pp p=0.086；`#100 vs #84` Δ+1.87pp p=0.450；`#102 vs #101` Δ+0.94pp p=1.0；`#103 vs #102` Δ+3.22pp p=0.165；`#103 vs #100` Δ+4.16pp p=0.135；`#103 vs #83` Δ+3.26pp p=0.165。38 题样本小，除 #99/#98 外差异均不显著。

切片（nDCG@10，#102→#103）：fact_lookup(n=38) 91.92→95.14、entity_abbr(n=38) 91.92→95.14、negation_polarity(n=28) 93.12→96.05、long_doc/table(n=21) 94.34→96.48、chunk_boundary/faq(n=30) 92.23→95.08、short_query_typo(n=8) 90.77→95.39、multi_gold(n=2，仅趋势) 95.98→100。对照 #98 dense_v1：fact_lookup 96.86、negation_polarity 97.93、long_doc/table 97.24、short_query_typo 100、chunk_boundary/faq 96.02、multi_gold 95.98；#99 dense_v2：fact_lookup 86.55、negation_polarity 86.57、long_doc/table 90.89、short_query_typo 90.77、chunk_boundary/faq 85.43、multi_gold 84.67。

### 3.3 逐题证据链

`archive/evidence_chain_audit.json` 的 `zh_golden_v0` 保留 10 组 run×38 题：原始问题/切片/gold docs → 候选 trace（dense/BM25 route/fused_top/candidate_doc_ids→rerank used/fallback=0）→ top10 contexts → doc 级指标 → 归因。`screenshots/13-zh-dense-hybrid-rerank.png` 展示门禁表与 10 组 run；`case_zh_hybrid_v2_rerank_ZH-E02.html`/`ZH-G01.html` 展示 #103 代表题证据链。因无人工证据金标，本集证据链只覆盖 doc 级，不支持证据级归因。冷查询延迟（生产 KB38 真实 API 探针）与 #101 三题冷查询（合计 63 tokens / P95 374ms）见 08。

## 4. 失败案例与归因

1. **v2 dense 显著下降（#99 vs #98 -10.31pp p=0.001）**：仅把切分从 v1 800/100 字符换成 splitter-v2+标题/章节字段，chunk 数 1,467→4,816（平均约 189 字/块）；可观察差异是块更碎、每块重复标题/章节前缀、检索文本变长；无法分离“chunk 粒度/标题重复/文本长度/38 题小样本”各自贡献，归因标注为“切分与检索文本方案在当前小样本 dense 下不匹配，原因待分离”，不写成“v2 普遍无效”。
2. **BM25 v2 指标低于 v1（#84 vs #83 -2.77pp p=0.227 不显著）**：与 dense v2 下降方向一致；小样本不显著。
3. **rule 查询无收益**：#101 与 #100 指标完全一致（仅 3 题去 @ 规范化；这些查询未命中缓存、合计新嵌入 63 tokens，导致 run P95 374ms），说明 38 题中缺少多轮/口语改写触发场景，且少量冷嵌入即可显著抬高 P95。
4. **doc1 在 BM25 下无变化（#86）但 hybrid 下 +0.94pp（#102 vs #101）**；rerank 把 #102 提到 95.14%，但未弥补 dense v1 与 v2 的差距；排序/融合/精排能部分补偿切分退化，不能替代切分适配性验证。
5. **越权/注入/多轮/证据未覆盖**：v0 无 unauthorized/injection/multi_turn 切片与人工证据 span，检索六项门禁 PASS 不代表生产验收通过；真实冷查询 P95 也超 ≤500ms（见 08）。

## 5. 限制、反例与下一步

- 限制：38 题探索 v0、单 trial、doc 级 gold、无人工证据 span、无多轮/越权/注入/跨语言/多跳/无答案切片、含 2 条合成补充题；不能用作唯一生产门禁或对外宣称“中文业务达标”；v2 dense 下降原因未分离。
- 反例/注意：不能写“v2 结构切分/标题提升中文检索”（dense v2 显著更差且 hybrid/rerank 未超 dense v1）；不能写“中文门禁全部通过”（仅六项检索指标 PASS，越权/注入/证据/人工/top20/P95 未验收）；不能以缓存热 P95 487ms 判断在线达标（冷查询 P95 见 08）。
- 下一步（仍未完成）：① 分离 v2 dense 下降原因（chunk 粒度/标题重复/文本长度/样本量消融 + 人工抽查）；② 扩展题集到 100–300 题并补表格/长文/FAQ/多轮/口语/错别字/跨语言/多跳/无答案/越权/注入/相反断言切片与人工证据金标；③ 3 trials 稳定性 + 越权/注入硬门禁 + 真实冷查询 P95≤500ms/纯检索≤200ms；④ 调 splitter-v2 target/max token 与标题规则后复测；⑤ 生产 shadow replay 新 hard case 回流。

## 6. 与生产环境差异及影响

| 维度 | 本次中文 v0 | 生产 | 影响 |
|---|---|---|---|
| 语料 | 155 篇官方技术中文文档（91 万字符），复制自源数据集 | 企业制度/FAQ/产品文档/表格/群聊摘录 | 领域/结构/长度分布不同，结果不可外推 |
| 检索算法 | 沙盒精确余弦/内存 BM25；真实新嵌入索引 970,357（#98+#99）+ 查询 844 tokens（#98 781 + #101 3 题 63）；rerank #103 真实调用 38/38 | 生产默认 dense/v1/无 rerank；v2 Milvus BM25（english analyzer 待配 chinese）+可选 rerank | 默认未生效；中文 BM25 分词口径与沙盒不同；v2 dense 下降提醒不可盲目上生产 |
| gold/证据 | doc 级 gold，无人工证据 span；2 条合成题 | 业务需人工标注/反馈 | 无法评估 EvidenceRecall/忠实性；需人工金标 |
| 门禁 | 六项检索指标 PASS；证据/越权/注入/多轮/top20/P95 未验收或未达标 | Recall@10≥92%、Hit@3≥90%、Hit@5≥95%、MRR≥0.85、零命中≤2%、越权0、P95≤200/500ms、top20 失败≤3% | 中文业务达标状态仍为 **未验收通过** |
| 延迟/成本 | #98 P95 277ms（38 题冷查询）；#103 P95 487ms（查询缓存热）；真实新嵌入 97 万 tokens；rerank 18.4 万 tokens | 真实 embedding/rerank 网络与并发、多租户 | 冷查询/生产 rerank 超 500ms（见 08）；成本需预算/告警 |
