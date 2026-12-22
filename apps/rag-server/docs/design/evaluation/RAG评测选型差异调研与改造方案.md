---
title: "RAG 评测选型差异调研与改造方案"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-16
updated: 2026-12-16
tags: [design, evaluation, decision]
source: "评测/评测记录/261215/RAG评测选型差异调研与改造方案.md"
---

# RAG 评测选型差异调研与改造方案

> 术语看不懂时先查：[`术语表.md`](../../评测/评测记录/术语表.md)（RAG、检索指标、裁判、统计术语的通俗解释）。
>
> 调研日期：2026-12-16  
> 触发问题：我们的评测代码与开源 RAG 评测项目差异较大，是否是选型错误/被业界淘汰？重点核查 JSONL、per-case contexts/gold chunks、只算关键词命中、缺少 Recall@k/MRR/nDCG/context precision 等。
>
> 关联：[`基准饱和与裁判同源.md`](../../评测/评测记录/261215/基准饱和与裁判同源.md)、[`公开RAG评测数据集调研记录.md`](../../评测/评测记录/261215/公开RAG评测数据集调研记录.md)、[`优化方案与逻辑理由.md`](评测体系优化方案与逻辑理由.md)、[`../../19-Agent与RAG评测方法及框架.md`](../../research/eval/19-Agent与RAG评测方法及框架.md)。

## 0. 结论先行

1. **JSONL 不是被业界淘汰的选型**：BEIR、CRAG、RAGTruth、OpenAI Evals 等都用 JSON/JSONL 存样本；CRUD-RAG 用 JSON，MTEB/RAGAS/LangSmith/HuggingFace 生态用 Parquet/JSON/HF datasets。**JSONL 本身可以保留，问题在 schema，不在容器格式。**
2. **真正严重、与主流评测有明显代差的是两点**：
   - **数据模型缺少 per-case 上下文/证据/金标**：没有 `retrieved_contexts`（固定上下文）、`reference_contexts`/gold chunks、`relevant_doc_ids`/qrels、`alt_ans`、`metadata/split`；所有题共享一个全局 fixture；
   - **检索评测只做关键词子串命中**：没有 gold evidence/rank，无法计算 Recall@k / Precision@k / MRR / nDCG@k / Context Precision / Context Recall / Noise Sensitivity。这是当前最严重的评测选型问题。
3. **相关但独立的问题**：sandbox 语料只有 15 个切片、top_k=6 覆盖 40%、chunk ID 每次重建且不稳定、无稳定 doc_id；这会导致即使补上指标也缺少可靠金标；同时单 `builtin` 数据集、无多数据集导入/选择/拆分、run 不记录数据/裁判版本，也偏离主流。
4. **不属于选型错误的部分**：自研 runner/DB/Admin（业界大量团队也自建控制面）、数据与代码分离的 `eval_datasets/` 目录、JSONL + manifest、确定性 checks 优先于 LLM 裁判——这些方向是对的，应保留，只做 schema/指标/接口标准化。

### 严重性排序

| 优先级 | 问题 | 性质 |
|---|---|---|
| **P0** | 缺 per-case `retrieved_contexts` / `reference_contexts` / gold doc/chunk IDs / qrels | 结构性缺失，无法接入主流 RAG 数据集与标准评测模式 |
| **P0** | 检索指标只有关键词命中，缺 IR/context 指标 | 口径明显落后；无法定位检索 vs 生成失败 |
| **P0** | sandbox 语料过小、top_k 覆盖 40%、无稳定 doc/chunk ID、无真实检索基线 | 测出来的不是检索能力，只是小语料匹配 |
| **P1** | 单 builtin 数据集、无导入/多数据集/split/版本快照 | 无法规模化接入公开/私有数据集，历史不可复现 |
| **P1** | 多轮检索只用当前问题、无 history-aware query | 无法测真实多轮 RAG；现有命中靠小语料掩盖 |
| **P1** | checks DSL 过窄、单条 output + 同源 judge、无引用/证据校验 | 与标准 metric/evaluator 体系脱节 |
| **非问题** | JSONL 序列化、manifest 分离、自研评测控制面 | 可保留，不属于被业界抛弃的选择 |

---

## 1. 主流热门项目/数据集/评测方法实际怎么选

### 1.1 数据集与格式实践

| 来源 | 格式/文件组织 | 每条样本/证据如何建模 | 主要指标 |
|---|---|---|---|
| **BEIR**（检索基准，Apache-2.0） | 标准目录：`corpus.jsonl`、`queries.jsonl`、`qrels/{split}.tsv`（`query-id / corpus-id / score`） | 全局 corpus + 每 query 的 qrels 相关性标注；corpus/query 都有稳定 `_id` | nDCG@k、MAP、Recall@k、Precision@k（默认 k=1,3,5,10,100,1000），MRR 通过 custom metric；`split` 有 train/dev/test |
| **MTEB / C-MTEB** | HuggingFace `datasets`（Parquet/Arrow/JSON）；任务带 `.v2` 等 revision 标识 | 检索任务：`corpus`、`queries`、`relevant_docs`（query → 相关 doc 及分值）；任务元数据含语言、release_date、count 等；HF 上如 `C-MTEB/T2Retrieval` 有 `corpus` 118,605 行、`queries` 22,812 行 | Retrieval 主指标通常为 `ndcg_at_10`，并汇报 MAP/MRR/Recall/Precision 等 |
| **RAGAS** | 官方支持 HF datasets / pandas 等；示例数据集 `explodinggradients/amnesty_qa` 用 HF schema | `SingleTurnSample`：`user_input`、**`retrieved_contexts`（每个样本自带 list[str]）**、`response`、`reference`、`rubric`；多轮用 `MultiTurnSample(user_input=消息列表, reference, rubric)` | Context Precision / Context Recall / Context Entities Recall / Noise Sensitivity / Faithfulness / Response Relevancy 等；LLM-based 指标为默认实现 |
| **DeepEval** | pytest 风格 Python 测试用例；支持 datasets/synthesizer | `LLMTestCase`：`input`、`actual_output`、`expected_output`、**`retrieval_context`（每用例一个上下文列表）**；多轮 `ConversationalTestCase` | Retriever：Contextual Relevancy / Contextual Precision / Contextual Recall；Generator：Answer Relevancy / Faithfulness；输出 0–1 + threshold |
| **LlamaIndex** | 评测数据集 `EmbeddingQAFinetuneDataset` 含 `queries`、`relevant_docs`、`corpus` | `RetrieverEvaluator.evaluate(query, expected_ids=[node_id...])`；每 query 对应 gold node IDs | 官方用法页明确 `hit_rate`、`mrr`（其他指标需查 API，但核心仍是基于 expected_ids 的排序/命中评估） |
| **LangSmith / Langfuse** | 平台数据集 Examples（inputs + optional reference_outputs + metadata），支持 splits/versions；Langfuse datasets | 参考输出不传给应用，只供 evaluator；离线 Experiment 可并排比较；在线 Run/Thread 可挂 feedback | 自定义 evaluator（code / human / LLM as judge / pairwise / decision model）、annotation queue |
| **Inspect AI** | `Task = Dataset + Solver + Scorer`；数据集支持 HF / JSON / CSV / 内存 | Dataset 有 `input` 与 `target`（ideal answer/评分依据），Scorer 评输出，Log/Viewer 看完整 transcript | 自定义 scorer + 统计；支持沙箱与 Agent 工具 |
| **OpenAI Evals** | 样本 JSON/JSONL（注册表 `samples.jsonl`），YAML 定义 eval 参数 | 每样本 `input`、`ideal`、`metadata`；`samples_jsonl` 指向数据文件 | Match / Includes / model-graded 等 |
| **CRAG** | **JSONL**（`crag_task_*_dev_v4.jsonl.bz2`）+ mock API | 每条 QA：`interaction_id`、`query_time`、`domain`（5 领域）、`question_type`（8 类）、`static_or_dynamic`、`query`、`answer`、**`alt_ans`**、`split`（0=val,1=public test）、`popularity`、**`search_results`（最多 50 个页面，含 page_name/url/snippet/HTML/last_modified）** | perfect / acceptable / missing / incorrect；自动打分 +1/0/-1 |
| **CRUD-RAG** | JSON（`data/crud/merged.json`、`split_merged.json`）+ 80,000+ 条新闻文本语料 | 独立检索库 `80000_docs`；任务含续写/问答/摘要/幻觉修改；RAGQuestEval 依赖 QA/生成 | BLEU/ROUGE/BERTScore + RAGQuestEval（依赖 LLM） |
| **RGB** | JSON（`en*.json` / `zh*.json`，含 `refine`/`int`/`fact` 版本） | 按题组织正/负文档与答案；分 noise robustness、negative rejection、information integration、counterfactual robustness 四个 testbed | `all_rate`、`reject_rate`、`fact_check_rate`、`correct_rate` |
| **RAGTruth** | **JSONL**（`response.jsonl` 约 17,790 条、`source_info.jsonl` 约 2,965 条，通过 `source_id` 关联） | QA `source_info` 内含 `{question, passages}`；response 含 `model/temperature/labels[{start,end,text,label_type,meta,...}]/quality/response`；SOURCE 与 RESPONSE 分离 | 词级幻觉检测/忠实性评估（人工标注） |
| **MultiHop-RAG** | HuggingFace `yixuantt/MultiHopRAG` / GitHub | 2556 条查询；每条 evidence 分布在 2–4 篇文档；corpus 带 title/body/url/author/published_at 等 metadata | 检索证据评测 + QA 评测 |

**主流共性**：

1. JSONL/JSON/HF/Parquet 都是常见容器；**JSONL 没有过时**，CRAG 与 RAGTruth 本身就是 JSONL，BEIR 也是 `corpus.jsonl`/`queries.jsonl`；
2. **语料（corpus）与样本（queries/cases）分离**，核心字段是稳定 ID（doc_id/query_id/node_id）；
3. **每条样本自带上下文或 gold evidence/qrels**，或至少能通过 ID 关联到语料；评测既有「给定上下文，只评生成」，也有「从 corpus 检索再生成」；
4. **检索使用排序指标 + gold relevance**，不是关键词是否出现；
5. 数据集/任务/评测器有版本/配置抽象（HF revision、MTEB `.v2`、LangSmith split/version、Inspect Task/Scorer）。

---

## 2. 逐项决策/选型对比表（我们 vs 主流）

| # | 决策/选型点 | 我们当前实现（代码/数据） | 主流做法与证据 | 判定 | 影响 | 建议动作 |
|---|---|---|---|---|---|---|
| 1 | 文件容器格式 | cases/knowledge 用 JSONL；documents 用 txt；manifest 用 YAML | CRAG/RAGTruth 用 JSONL；BEIR 用 `corpus.jsonl`/`queries.jsonl` + qrels TSV；CRUD-RAG/RGB 用 JSON；RAGAS/HF 生态 Parquet/HF datasets | **保留，不是问题** | 无；JSONL 可读、可流式、生态通用 | 不改容器；升级字段 schema 与导入器 |
| 2 | 数据/代码分离 | `eval_datasets/<slug>/dataset.yaml + cases/*.jsonl + fixtures/`；seed_hash 快照入 DB | BEIR/Inspect/RAGAS/LangSmith 都强调数据资产独立管理与版本；Inspect Task 把 Dataset/Solver/Scorer 分离 | **方向正确** | 便于评审与版本管理 | 保留；把 corpus/qrels 也独立成文件，不要把全部知识塞进 fixture JSON |
| 3 | 全局 fixture vs 独立 corpus | fixture.knowledge 内嵌在 dataset.yaml/DB 中，所有题共享 14 条知识；无独立 `corpus.jsonl`、无 doc_id 元数据 | BEIR 全局 corpus + qrels；MTEB `corpus/queries/relevant_docs`；LlamaIndex `corpus/queries/relevant_docs`；CRUD-RAG 独立 80k 文档库 | **结构性缺失（P0）** | 无法稳定映射 gold 文档；无法模拟多知识库/权限/大语料；chunk ID 每次重建 | 增加独立 corpus 文件与稳定 `doc_id`/`chunk_id`；fixture 只作兼容/固定上下文 |
| 4 | 每条题自带 contexts（固定上下文） | `EvalCase` 没有 contexts 字段（`extra="forbid"`），runner 永远调用 `retrieve_fn(question)` | RAGAS `SingleTurnSample.retrieved_contexts`（每样本 list）；DeepEval `retrieval_context`；CRAG 每条 QA 带 `search_results`；RGB 每题带正/负文档；RAGTruth `source_info.passages` | **严重缺失（P0）** | 无法接入 RGB/CRAG/RAGAS/DeepEval 风格数据集；无法做「给定上下文只评生成」/噪声上下文/反事实上下文实验；无法分离检索与生成错误 | 给 case 增加可选 `retrieved_contexts`/`contexts`；存在时跳过检索或作为固定输入，另存来源/ID |
| 5 | 每条题自带参考上下文 / gold chunks / qrels | 没有 `reference_contexts`、`relevant_doc_ids`、`gold_chunk_ids`；只有 `retrieval_keywords` | BEIR qrels `query-id corpus-id score`；MTEB `relevant_docs`；LlamaIndex `expected_ids`/`relevant_docs`；CRAG `search_results` 可作为上下文/证据；RAGAS `reference` + contexts；RAGTruth 词级标注 | **严重缺失（P0）** | 无法算 Recall@k/MRR/nDCG/context precision；无法判断「答对但检索错」还是「检索对但生成错」；关键词≠证据 | case 增加 `reference_contexts`（含 context_id/doc_id）或 `relevant_doc_ids`；数据集级支持 `qrels.tsv`（BEIR 兼容） |
| 6 | 检索评测指标 | 仅 `match_retrieval`：关键词组 AND/组内 OR，在整个 top_k 拼接文本做 casefold 子串；无 rank/gold id | BEIR：nDCG@k/MAP/Recall@k/Precision@k/MRR；MTEB：ndcg@10 等；RAGAS：Context Precision/Recall/Entities Recall/Noise Sensitivity；DeepEval：Contextual Relevancy/Precision/Recall；LlamaIndex：hit_rate/mrr（expected_ids） | **明显落后（P0）** | 关键词命中和 top_k 大小高度相关（当前 15 chunk 取 6 = 40% 语料，20/30 题有分母），无法衡量排序；易假阳/假阴；无法指导 rerank/embedding/chunk 优化 | 以 gold ID/qrels 实现 Recall@k、Precision@k、MRR、nDCG@k；LLM judge 实现 context precision/recall/noise sensitivity（需独立校准）；关键词命中降级为辅助诊断 |
| 7 | 检索语料规模与 top_k | sandbox 15 chunk，top_k=6（40%），余弦排序无阈值；chunk_id 顺序生成 | BEIR 语料数千到数百万 docs；C-MTEB T2Retrieval 118k corpus/22.8k queries；CRUD-RAG 80k docs、top_k=8；MTEB/BEIR 用稳定 doc id 与 qrels | **实现过于 MVP（P0）** | 检索几乎必中，指标虚高；与生产 Milvus/授权过滤差异大 | 拼装中大型测试 corpus（可抽样 1k–10k chunks）+ 干扰项；top_k 扫描（3/5/10）；真实 Agent 模式跑 Milvus/PG 权限链路 |
| 8 | 多轮检索 query | runner 只用 `case.question` 检索（如「那满五年呢?」） | RAGAS `MultiTurnSample` 用消息序列；主流 Agent/RAG 评测区分带历史检索或 query rewrite；LLM 评测强调多轮 consistency | **设计缺口（P1）** | 多轮指代/省略在真实 KB 下检索失败，被当前小语料掩盖 | 支持 history-aware query rewrite/拼接；评测分别记录原始问题与改写后 query 的检索指标 |
| 9 | 固定上下文 / oracle 对照 | 无（没有 oracle contexts vs retrieved contexts 对比） | RAGAS/DeepEval 直接评估给定 contexts；CRAG 给每 query search_results；业界常做 oracle-context vs retrieved-context ablation 以分离检索/生成问题 | **缺失（P1）** | 无法定位错误归因；调 embedding 还是调 prompt 无证据 | 同题支持 `retrieved_contexts`（检索产出）与 `reference_contexts`（oracle）两种模式，分别算检索/生成指标 |
| 10 | case schema 元数据/参考答案 | `EvalCase` 固定字段：case_key/name/category/difficulty/question/history/expected_answer(单串)/checks/retrieval_keywords/judge_enabled/weight；`extra=forbid` | CRAG 有 `alt_ans`/domain/question_type/static_or_dynamic/split/popularity；RAGAS 有 rubric/reference；LangSmith examples 有 inputs/reference_outputs/metadata；MTEB TaskMetadata 有语言/版本/样本数；RAGTruth 有 task_type/model/labels | **需升级（P1）** | 不能表达多可接受答案、证据、任务/语言/来源元数据；公开集转换会丢信息；难以分层统计 | 扩展可选字段：`reference_contexts`、`retrieved_contexts`、`relevance`/`relevant_doc_ids`、`accepted_answers`、`metadata`（language/source/task_type）、`split`；保留 v1 兼容 |
| 11 | 数据运行/管理 | `EvalService.ensure_builtin_dataset` 只自动 seed 唯一 `builtin:true`；无通用创建/导入 API；`validate_all_datasets` 仅 CLI；DB 虽有 dataset 表但无法从 API 创建 | Inspect AI 支持 HF/JSON/CSV 等任意 Dataset；RAGAS 支持 HF/pandas；LangSmith/Langfuse 支持数据集 UI/SDK/导入、splits/versions；DeepEval 支持数据集/synthesizer | **限制明显（P1）** | 不能直接加载公开数据集；只能替换内置数据；无法并存多个 benchmark | 支持多数据集注册/导入（JSONL/HF/Parquet/CSV 适配器）、`split` 字段、`/datasets` 创建 API；不再强制唯一 builtin |
| 12 | 版本/快照/可复现 | 只有 fixture.seed_hash；run 不存 seed_hash、case 定义快照、judge prompt hash、模型参数 | MTEB task revision/`.v2`；HF datasets revision；LangSmith dataset versions/splits；BEIR 固定数据地址+MD5 | **需补齐（P1）** | 历史 run 不可严格复现；同版本改规则（本次全满分报告已确认） | run 记录 dataset/hash/split/case snapshot、evaluator/judge prompt hash、模型参数、代码版本 |
| 13 | 规则/裁判/评分 | checks DSL 8 种（子串/正则/长度/等）+ 四维二元同源 judge；无 IR/context 指标；overall 部分分 | RAGAS 指标套件（部分需 reference/context）；DeepEval metric+threshold；BEIR IR 指标；Inspect Scorer；LangSmith evaluator registry | **需重构（P0/P1）** | 不能直接表达标准 RAG 指标；裁判同源/特化导致分数不可信 | 独立 `retrieval_metrics` + RAGAS/DeepEval 风格生成指标；checks 只做确定性断言；独立裁判+校准；分开报告 |
| 14 | Runner/架构抽象 | 单体 `_run_one`：检索→组 prompt→生成→checks→judge→聚合；`_chunk_to_dict` 甚至未输出 kb_id/kb_name/rank | Inspect `Task=Dataset+Solver+Scorer` + transcript；LangSmith Experiment/Trace/Evaluator；RAGAS context/generation 分指标；LlamaIndex retriever evaluator | **需重构（P1）** | 难以按阶段替换/复用；无法做检索-only、fixed-context-only、oracle对照；错误归因差 | 拆为 retrieve / build / generate / score_retrieval / score_generation 阶段；结果保存 rank/kb/chunk/doc id；支持模式下运行 |
| 15 | 自研 vs 现成框架 | 自研 Python runner + Postgres + Admin UI | 开源框架众多（Inspect/RAGAS/DeepEval/LangSmith/Langfuse），但「框架只是加速，价值在任务与 scorer」也是 Anthropic 观点；很多团队自建控制面 | **不是错，但不能闭门造 schema** | 自研可控，但需对齐主流数据/指标契约 | 保留自研控制面；借鉴 Inspect 抽象 + BEIR/RAGAS/DeepEval 数据与指标语义；需要时接入外部基准 |

---

## 3. 重点问题详细分析

### 3.1 缺少 per-case contexts / gold chunks 为什么最严重

当前 runner 的数据流是：

```text
dataset.fixture.knowledge ──切分/embed──> 内存检索器 ─┐
case.question ───────────────────────────────────────┴─> top_k contexts -> build_messages -> LLM -> checks/judge
```

它只支持一种模式：**全局固定语料 + 每题现检索 + 单串 expected_answer + 关键词命中**。而主流 RAG 评测同时需要：

1. **Corpus retrieval 模式**（BEIR/MTEB/RAGAS 检索侧）：从 `corpus` 检索，用 qrels/relevant_doc_ids 算 Recall@k/MRR/nDCG；
2. **Fixed-context 模式**（RAGAS SingleTurnSample / DeepEval `retrieval_context` / CRAG `search_results` / RGB positive+negative docs）：每条题给定 contexts（可能是模型检索结果、噪声上下文、反事实上下文），只评生成/忠实性或上下文敏感性；
3. **Oracle vs retrieved 对照**：同一题分别用 `reference_contexts`（金标证据）和系统实际 `retrieved_contexts` 生成，对比差异，从而区分是检索没找到还是生成没用对。

缺少 per-case contexts/gold chunks 导致：

- 无法直接接入 RGB/CRAG/RAGAS/DeepEval/CRAG 风格数据（只能强行改写成全局 fixture，丢失每题证据/噪声/反事实结构）；
- 无法计算 context precision/recall、noise sensitivity、answer groundedness（因为没有「正确/噪声上下文」的标注）；
- 无法把检索错误和生成错误分开；一个「资料中没有相关信息」的回答无法判断是检索没召回，还是模型没答好；
- 评测只能测「当前全局语料下 top_k 恰好包含答案」的复合结果，「检索质量」被生成质量掩盖。

### 3.2 关键词命中 ≠ 检索指标

当前 `match_retrieval` 语义：

- 关键词组间 AND、组内 OR；
- 将 top_k 所有 chunk 的 title+content 拼接后做 casefold 子串匹配；
- 输出只是 bool（或 None），没有 rank、gold ID、recall/precision。

它的问题：

1. **没有 gold 证据 ID/排序标注**，无法算 Recall@k（top-k 是否包含相关文档）、MRR（第一个相关文档排第几）、nDCG（分级相关性排序质量）；
2. **依赖 top_k 与拼接**：当前 15 chunk 取 6，40% 语料一次进上下文，只要相关 chunk 混进 top6，关键词即命中；即使相关文档排名第 6（MRR=1/6）也显示 100%；
3. **关键词可来自噪声 chunk**：知识库里其他无关文档也提到「周五/17」「内部」等词时也会命中，产生假阳；
4. **无法区分「检索到正确证据」与「答案恰好提到词」**：后者是在生成侧判定，不应混入检索命中；
5. **LLM/context 质量指标缺失**：RAGAS/DeepEval 的 context precision/recall/relevancy/noise sensitivity 需要 reference answer/contexts 或独立 judge，当前全部为空。

### 3.3 JSONL 不是问题，问题是我们把“轻量本地格式”当成了完整 schema

- 主流数据容器是多种并存：BEIR 的 `corpus.jsonl`/`queries.jsonl` + qrels TSV、CRAG 的 `.jsonl`、RAGTruth 的 `.jsonl`、CRUD-RAG/RGB 的 `.json`、HuggingFace `datasets` 的 Parquet/Arrow。
- JSONL 的优点（逐行 JSON、可流式、Git diff 可读、易转换）完全适合评测集；**建议保留 JSONL**。
- 真正需要改的是把当前「manifest + 全局 fixture + case 全在一张 JSONL」升级为「corpus/evidence/queries/qrels 分离 + 兼容 BEIR/RAGAS 字段的标准 schema」，而不是换成 Parquet/某个框架专有格式。

### 3.4 自研平台是否要换成 Inspect/RAGAS/LangSmith？

**不需要因为“开源项目都用框架”就推翻自研**。理由：

- 我们已有 Admin/权限/DB/worker/业务集成；完全迁移成本高，且业务评测（群聊 @、知识库授权、多租户）不是现成框架开箱覆盖的；
- 业界也有大量团队用自研 runner 对接标准数据集；Anthropic 明确说框架只是加速，价值在任务与评分器；
- 正确做法是**保留自研控制面，但对齐标准契约**：
  - 数据格式对齐 BEIR/MTEB/RAGAS/DeepEval 的字段语义（corpus/queries/contexts/qrels/reference/metadata/split）；
  - 指标实现对齐 BEIR IR 指标 + RAGAS/DeepEval 生成指标；
  - runner 借鉴 Inspect Task/Dataset/Solver/Scorer 阶段拆分与 transcript；
  - 需要外部基准/安全/Agent 沙箱时，可单独接 Inspect AI 或导入其数据格式，不必重写平台。

---

## 4. 目标选型与改造方案

### 4.1 目标数据目录与 schema（兼容主流，保留 JSONL）

建议目录：

```text
eval_datasets/<slug>/
├── dataset.yaml          # version/status/split/language/source/license/metrics配置/evaluator配置
├── corpus.jsonl          # 全局语料（可选：fixed-context 数据集可没有）
├── cases.jsonl           # query/case 与参考信息（保持 JSONL）
├── qrels.tsv             # BEIR 兼容：query-id \t corpus-id \t score（可选；也可放 case 内）
└── fixtures/             # 兼容现有 instructions/documents（可选）
```

**`corpus.jsonl`（BEIR 风格，稳定 ID）**

```json
{"id": "doc-001", "title": "报销制度", "text": "员工报销截止时间为每周五17点...", "metadata": {"kb_id": 1, "source": "internal"}}
```

**`cases.jsonl`（兼容现有字段 + 标准 RAG 字段）**

```json
{
  "case_key": "RET-01",
  "name": "报销截止时间",
  "category": "retrieval",
  "difficulty": "easy",
  "split": "test",
  "question": "员工报销的截止时间是每周几几点?",
  "history": [],
  "reference_answer": "每周五17点",
  "accepted_answers": ["周五17点", "星期五17点"],
  "reference_contexts": [
    {"context_id": "doc-001#0", "doc_id": "doc-001", "text": "员工报销截止时间为每周五17点..."}
  ],
  "relevant_doc_ids": ["doc-001"],
  "retrieved_contexts": null,
  "metadata": {"language": "zh-CN", "source": "internal", "task_type": "single_hop"},
  "checks": [{"type": "contains_any", "values": ["周五", "星期五"]}],
  "retrieval_keywords": [["周五", "星期五"], ["17"]],
  "judge_enabled": true,
  "weight": 1.0
}
```

- `retrieved_contexts`（可选，fixed-context 模式）：`[{"context_id":"...", "doc_id":"...", "text":"...", "score":0.8}]`；有值时 runner 不再从 corpus 检索（或作为「给定上下文」输入）。
- `reference_contexts`：金标/参考证据（用于 context recall/precision 或 oracle 对照），可来自人工标注或公开数据集证据；
- `relevant_doc_ids` 或 `qrels.tsv`：检索相关性金标（支持二值/分级）；
- `accepted_answers`：兼容 CRAG `alt_ans` 等可接受答案；
- `metadata`/`split`：语言、来源、任务类型、train/dev/test/holdout，便于分层与版本管理。

**`dataset.yaml` 补充**

```yaml
schema_version: "2.0"
version: "2.0"
split_level: test
license: internal-use
language: zh-CN
source: internal
provenance: {...}
corpus: corpus.jsonl
cases: cases.jsonl
qrels: qrels.tsv            # 可选
metrics:
  retrieval: [recall_at_1, recall_at_5, precision_at_5, mrr, ndcg_at_10, context_precision, context_recall, noise_sensitivity]
  generation: [faithfulness, answer_relevancy, strict_pass_rate]
```

### 4.2 需要支持的三种运行模式

| 模式 | 输入 | 做什么 | 输出指标 |
|---|---|---|---|
| **A. Corpus/Agent 检索模式** | 全局 corpus（或真实 Agent KB） | 检索 top_k → 计算检索指标 → 用 retrieved_contexts 生成 → 生成评测 | Recall@k、Precision@k、MRR、nDCG@k、context 相关指标 + 生成指标 |
| **B. Fixed-context 模式** | 每条 case 自带 `retrieved_contexts` | 跳过检索或只验证上下文 → 组 prompt → 生成 → 生成/忠实性评测 | 生成/faithfulness/instruction/safety（可标 retrieval=N/A）；用于 RGB/CRAG/RAGAS/DeepEval 风格 |
| **C. Oracle 对照模式** | 同一题的 `reference_contexts` vs 实际 retrieved | 两路生成/评分并对比 | 诊断是检索错还是生成错；用于调 embedding/rerank/prompt |

### 4.3 指标契约（对齐主流定义）

**检索排序指标（需要 gold doc/chunk IDs 或 qrels）**

| 指标 | 定义（简要） | 参考来源 |
|---|---|---|
| `Recall@k` | top-k 中命中相关文档数 / 全部相关文档数 | BEIR |
| `Precision@k` | top-k 中相关文档数 / k | BEIR |
| `MRR@k` | 第一个相关文档排名倒数的均值（top-k 无相关则 0） | BEIR/LlamaIndex |
| `nDCG@k` | DCG@k / IDCG@k（`DCG = Σ (2^{rel_i}-1)/log2(i+1)` 或线性 gain；支持分级 qrels） | BEIR/MTEB |
| `Hit@k` | top-k 是否至少命中一个相关 | 可作辅助 |
| 关键词命中（现有） | 保留为诊断，不再作为主检索指标 | 仅辅助 |

**上下文/生成指标（参考 RAGAS/DeepEval，LLM 部分需独立校准）**

- Context Precision / Context Recall / Context Entities Recall / Noise Sensitivity（RAGAS）；
- Contextual Relevancy / Contextual Precision / Contextual Recall（DeepEval）；
- Faithfulness / Answer Relevancy / Factual Correctness / Semantic Similarity；
- 引用准确性（回答引用编号是否对应 retrieved_contexts 中的真实 chunk），由确定性断言 + judge 校验。

要求：

- 指标必须输出 **n / 分母 / 参与题数**；`retrieval_hit_rate` 注明只覆盖有 gold 的题；
- 同题查询支持 top_k 扫描并保存每 k 的指标；稳定保存 `retrieved_contexts` 的 `doc_id/chunk_id/rank/score/kb_id`；
- LLM-based context/faithfulness 指标使用独立裁判并经 meta-eval 校准（见 [`../../18-LLM裁判与可靠评分体系.md`](../../research/eval/18-LLM裁判与可靠评分体系.md)）。

### 4.4 代码改造清单（按优先级）

| 优先级 | 文件/模块 | 具体改动 |
|---|---|---|
| **P0** | `evals/dataset_loader.py` | 扩展 schema（可选 `reference_contexts`/`retrieved_contexts`/`relevant_doc_ids`/`accepted_answers`/`metadata`/`split`），`extra="forbid"` 保留但补字段；支持独立 `corpus.jsonl`、`qrels.tsv`、多数据集/split；向后兼容 v1.0 |
| **P0** | `evals/sandbox.py` 或新 `corpus.py` | 从 `corpus.jsonl` 构建索引，保留稳定 `doc_id` 与 `chunk_id`（如 `doc_id#chunk_idx`）；不再每次生成顺序 ID；支持 top_k 参数、阈值；记录 rank/score |
| **P0** | 新 `evals/retrieval_metrics.py` | 实现 Recall@k、Precision@k、MRR、nDCG@k（支持 qrels 分级）；为已知 qrels 写单测（可与 BEIR 计算结果对照） |
| **P0** | `evals/runner.py` | 支持模式 A/B/C：case 有固定 contexts 时跳过检索；有 gold 时计算检索指标；不再吞检索错误；`_chunk_to_dict` 保留 `kb_id/kb_name/doc_id/chunk_id/rank`；记录分阶段 token/latency |
| **P1** | `evals/service.py` / `router.py` / `schemas.py` | 去掉「唯一 builtin 自动 seed」限制或增加 `external` 数据集注册；提供导入/转换 API（JSON/JSONL/Parquet/HF/CSV）；`create_run` 支持 dataset/split/版本校验 |
| **P1** | `evals/checks.py` + `judge.py` | 保留确定性断言但补 gold/citation 校验；上下文/生成指标作为独立 evaluator；独立裁判与 meta-eval（见 18 篇） |
| **P1** | `db/models.py` + migration | run 增加 dataset hash/split/case snapshot/evaluator version/args；result 增加 retrieved/gold context ids、retrieval metrics、stage metrics；标注/反馈表按需 |
| **P1** | `talqora/web/.../evals.tsx` | 数据集/模式选择；检索指标（Recall@k/MRR/nDCG/context precision/recall）与分母展示；逐题显示检索排序/命中证据/固定上下文；旧字段兼容 |
| **P2** | 外部适配器 | BEIR 原生导入（corpus/queries/qrels）；RAGAS/DeepEval/RGB/CRAG/RAGTruth 转换器；可选接 HuggingFace `datasets` |

### 4.5 最小验证路径（先证明确实能对）

1. **BEIR 兼容导入**：取一个小型 BEIR 数据集（如 `scifact` 或自己构造 100 文档/20 query + qrels），转成 `corpus.jsonl/queries.jsonl/qrels.tsv`；跑 sandbox 检索，验证 Recall@k/MRR/nDCG 与手算/参考实现一致；
2. **Fixed-context 模式**：把 RGB zh 子集（4 个 testbed）转成 case 自带 `retrieved_contexts` 的格式，验证噪声/负样本/信息整合/反事实四类可在不依赖全局 fixture 下运行；
3. **证据/答案映射**：CRAG 子集转成 `reference_answer/alt_ans/reference_contexts/search_results`；验证 missing/acceptable 判分与 per-case contexts 正确保存；
4. **回归兼容**：原 `user-agent-quality-v1@1.0` 仍能加载运行（可没有新字段时走兼容逻辑），且页面可显示「无 gold 证据/仅粗检索」提示；
5. **多数据集**：管理端/API 可同时列出 v1.0 与新 capability/external 数据集，并按 split/版本选择运行。

---

## 5. 最终判断

- 你的判断**大部分是对的，但需要纠正一点**：**不是 JSONL 被业界丢弃，也不是自研框架本身错了**；真正的选型问题是**数据模型缺少 per-case 上下文/金标证据、检索指标只有关键词命中、sandbox 语料/ID 设计过于临时、运行时只支持单 builtin 数据集**。
- 其中「缺 per-case contexts/gold chunks」与「缺 IR/context 指标」是最严重且必须优先改造的两项；它们让当前评测无法接入主流公开 RAG 数据集，也无法区分检索错误与生成错误。
- 改造原则：**保留 JSONL 和自有控制面，采用主流标准字段/指标契约（BEIR+MTEB+RAGAS/DeepEval 的并集），把 corpus/queries/qrels/contexts/evidence 分离，补 stable IDs、检索指标与多数据集/版本快照**。这样既能直接用公开数据集做外部验证，也不丢掉现有群聊/知识库/权限评测能力。

---

## 6. 参考来源

- BEIR GitHub（数据加载 `corpus/queries/qrels` 与 nDCG/MAP/Recall/Precision/MRR）: <https://github.com/beir-cellar/beir>；自定义数据格式 wiki: <https://github.com/beir-cellar/beir/wiki/Load-your-custom-dataset>
- MTEB GitHub / 文档: <https://github.com/embeddings-benchmark/mteb>；添加数据集规范: <https://embeddings-benchmark.github.io/mteb/contributing/adding_a_dataset/>
- C-MTEB/T2Retrieval 数据卡: <https://huggingface.co/datasets/C-MTEB/T2Retrieval>
- RAGAS evaluation sample schema（`user_input`/`retrieved_contexts`/`response`/`reference`/`rubric`）: <https://docs.ragas.io/en/stable/concepts/components/eval_sample/>
- RAGAS metrics 列表（Context Precision/Recall、Noise Sensitivity、Faithfulness 等）: <https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/>
- DeepEval 指标介绍（LLMTestCase/retrieval_context/Contextual Precision/Recall/Relevancy 等）: <https://docs.confident-ai.com/docs/metrics-introduction>
- LlamaIndex retrieval evaluation（queries/relevant_docs/corpus、expected_ids、hit_rate/MRR）: <https://docs.llamaindex.ai/en/stable/module_guides/evaluating/usage_pattern_retrieval/>
- LangSmith evaluation concepts（inputs/reference_outputs/metadata、splits/versions、evaluators）: <https://docs.langchain.com/langsmith/evaluation-concepts>
- Inspect AI（Task=Dataset+Solver+Scorer，HF/JSON/CSV 数据集，Viewer）: <https://inspect.aisi.org.uk/>
- OpenAI Evals（JSON 样本 + YAML 配置，samples_jsonl）: <https://github.com/openai/evals>
- CRAG 数据集文档（QA 字段/`alt_ans`/`search_results`/split）: <https://github.com/facebookresearch/CRAG/blob/main/docs/dataset.md>；仓库: <https://github.com/facebookresearch/CRAG/>
- CRUD-RAG（JSON + 80,000+ 新闻文档，Apache 2.0）: <https://github.com/IAAR-Shanghai/CRUD_RAG>；论文: <https://arxiv.org/abs/2401.17043>
- RGB（JSON 中英四类 testbed，CC BY-NC-SA 4.0）: <https://github.com/chen700564/RGB>；论文: <https://arxiv.org/abs/2309.01431>
- RAGTruth（JSONL，response/source_info 分离，词级幻觉标注，MIT）: <https://github.com/ParticleMedia/RAGTruth>；论文: <https://arxiv.org/abs/2401.00396>
- MultiHop-RAG（HF 数据、queries/evidence/corpus metadata）: <https://github.com/yixuantt/MultiHop-RAG>；论文: <https://arxiv.org/abs/2401.15391>
- Anthropic, *Demystifying evals for AI agents*（Task/Trial/Grader/Transcript、框架只是加速）: <https://www.anthropic.com/research/demystifying-evals-for-ai-agents>
- 内部调研：[`../../19-Agent与RAG评测方法及框架.md`](../../research/eval/19-Agent与RAG评测方法及框架.md)
