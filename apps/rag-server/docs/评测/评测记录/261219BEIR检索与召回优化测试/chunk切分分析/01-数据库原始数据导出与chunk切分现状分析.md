# 01 · 数据库原始数据导出与 chunk 切分现状分析

> 所属：[README](./README.md) ｜ 优化方案：[02](./02-chunk切分优化方向与实验方案.md) ｜ 原始数据索引：[archive/README.md](./archive/README.md)（原始文件在 COS） ｜ 机器可读统计：[chunk_analysis_summary.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunk_analysis_summary.json)
>
> 数据来源：本地 PostgreSQL `agent_server`（schema=`rag`）导出到 COS `chunk切分分析/archive/db_raw/`（仓库仅留 [archive/README.md](./archive/README.md) 索引）；当前代码 `modules/knowledge/{parser,splitter,ingestion}.py`、`modules/evals/{sandbox,targets}.py`；评测归档 `../archive/run_98_report.json`、`../archive/run_99_report.json`、`../archive/run_103_report.json` 等。

> **评测业务逻辑与生效边界（必读 / 更正）**：评测是 retrieval-only（无生成/裁判/LLM 改写）；`sandbox_baseline` 为进程内精确余弦/内存 BM25，`production_knowledge`（BEIR #77/#78/#97）走隔离评测租户 PG+Milvus 的真实 `KnowledgeRetriever.retrieve_for_agent`（索引由 eval target 写，非生产上传摄取）。**BEIR 20 个官方 run 全部固定 `splitter-v1`/`builtin-v1`（800/100 字符，12,281 chunks）**，#78/#97 的 `index_version=v2` 只是 Milvus schema/BM25，不是 `splitter-v2`；**本轮没有任何 BEIR run 验证 `DocumentIR`/`splitter-v2`，下面 §3.2 的 BEIR v2 只是离线派生统计**。BEIR 指标只能归因于旧切分上的 hybrid/title/rerank/doc-cap/生产链路优化。真正启用 v2 的只有中文 v0 #84–#86/#99–#103（38 题）。原方案为与基线 #29–#33 同切分/同 `gold_evidence`/复用缓存而固定 BEIR v1，但缺少 BEIR v2 实验臂是本轮设计缺口，补测见 [02 E4](./02-chunk切分优化方向与实验方案.md)。

## 0. 结论摘要

这轮把本次评测涉及的**数据库原始数据导出存档**，并用当前代码重建/拆解了“文档实际被切成什么样”。结论分三层：

1. **BEIR 官方仍全部使用 `splitter-v1`（800 字符 / 100 字符重叠）**。5,183 篇 SciFact 摘要切成 12,281 块，平均 646.9 字（~162 token）；KB37/KB38 的 12,281 个 `content` 完全相同，KB38 只是 Milvus `index_version=v2` + `search_text` 加上 title，**不是 `splitter-v2`**。
2. **中文 `#99` 才是真正的 `splitter-v2`**：155 篇文档切成 4,816 块（v1 为 1,467，3.28×），平均仅 188.8 字 / 92.9 估算 token，每篇平均 31.1 块（最多 122 块）；语法上 `target_tokens=500` 几乎不起作用——把 `target/max` 翻倍到 1000/1600，块数只从 4,816 变 4,761（-1.1%）。
3. **这一切分直接伴随检索排序退化**：`#99` dense v2 vs `#98` dense v1，nDCG@10 **96.86%→86.55%（-10.31pp，p=0.001）**、Hit@1 **94.74%→65.79%**、MRR **96.14%→81.67%**；但 **Hit@10/Recall@10 仍为 100%、零命中 0→0**。v2 的 top10 平均只有 **2.16 个不同文档**（v1 3.42），单文档最多占 **7.71 槽**（个别 9/10 槽），top10 平均块长从 679 字降到 224 字；搜索结果里 gold 文档还在，但被同文档/相似文档碎片挤到后面。

> 说明：上述回归是“强相关 + 代码机制 + 同批对照”证据，**不能把 -10.31pp 归因给某一个单因素**；`#99` 相对 `#98` 同时改变了切分粒度、overlap、title/section 注入和 top10 多块占比，需按 [02](./02-chunk切分优化方向与实验方案.md) 的 E1/E2/E3 拆分。

## 1. 数据导出与校验

### 1.1 导出范围

全部原始文件位于 COS `chunk切分分析/archive/db_raw/`（文件链接与 SHA 见 [archive/README.md](./archive/README.md)）；导出清单见 [`db_raw/export_manifest.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/export_manifest.json)。

| 表 | 过滤条件 | 行数 | 文件（COS `archive/db_raw/`） | 压缩大小 |
|---|---|---:|---|---:|
| `rag.agent_eval_datasets` | `id in (3,9)` | 2 | `agent_eval_datasets.jsonl` | 3.4 KB |
| `rag.agent_eval_cases` | `dataset_id in (3,9)` | 300 + 38 | `agent_eval_cases.dataset_3.jsonl.gz`、`dataset_9...` | 60 KB + 3.9 KB |
| `rag.agent_eval_corpus` | `dataset_id in (3,9)` | 5,183 + 155 | `agent_eval_corpus.dataset_3.jsonl.gz`、`dataset_9...` | 2.7 MB + 499 KB |
| `rag.agent_eval_runs` | `dataset_id in (3,9)` 全部 77 个历史/探索/官方/复跑 run | 77 | `agent_eval_runs.dataset_3_9.jsonl.gz` | 56 KB |
| `rag.agent_eval_results` | 上述 77 个 run 的全部逐题结果 | 18,900（ds3）+ 532（ds9）= 19,432 | `agent_eval_results.dataset_3.jsonl.gz`、`dataset_9...` | 90 MB + 1.9 MB |
| `rag.knowledge_bases` | `id in (37,38)`（评测租户 owner=119） | 2 | `knowledge_bases.kb_37_38.jsonl` | 482 B |
| `rag.knowledge_base_documents` | `kb_id in (37,38)` | 5,183 + 5,183 | `knowledge_base_documents.kb_37.jsonl.gz`、`kb_38...` | 318 KB × 2 |
| `rag.knowledge_base_chunks` | `kb_id in (37,38)` | 12,281 + 12,281 | `knowledge_base_chunks.kb_37.jsonl.gz`、`kb_38...` | 3.2 MB + 3.7 MB |
| `rag.alembic_version` + 表列定义 | — | 1 / schema | `rag.alembic_version.json`、`table_columns.json` | 46 B / 12 KB |
| 导出清单元数据 | — | — | `export_manifest.json`、`SHA256SUMS` | 6 KB / 1.6 KB |

- **导出方式**：`row_to_json(t)::text`，每行一条 PostgreSQL 原始 JSON（未二次改写）；大表 `.jsonl.gz` 为 Python gzip 多 member 拼接，可直接 `gzip -dc` / `gzip.open` 顺序读。
- **数据规模**：原始总数据约 594 MB（结果 JSONB/trace 较大），压缩后 102.8 MB。
- **官方 run 过滤**：`export_manifest.json.official_run_ids` 记录官方 30 个 run：`45/46/49/56/72–78/83–86/89–103`。`dataset_3` 结果 90 MB gz 包含 dataset 3 历史上全部 63 个 run（#14、#29–#71、#104 等），用于复查历史基线与探索网格，不是只含官方 20 组。
- **敏感信息检查**：导出前扫描了 runs 的 config/eval_spec 键名，无 `api_key/token/password/secret` 字段；仅导出评测数据集与隔离评测租户 KB37/38，未导出其他用户知识库。

### 1.2 校验与“中文 chunk 为什么是派生数据”

- **文件校验**：[`db_raw/SHA256SUMS`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/SHA256SUMS) 与 [`archive/SHA256SUMS`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/SHA256SUMS) 均通过 `shasum -a 256 -c`；24 个归档文件上传 COS 后已逐一公网 GET + SHA256 与本地比对（24/24 一致）。
- **为什么中文 chunk 要重建**：本次 `production_knowledge` 官方 run 只有 BEIR `#77/#78/#97`，对应 KB37/KB38 original chunks 已从 DB 导出；中文 v0 全部在 `sandbox_baseline` 进程内建块（`SandboxRetriever.build_index`），**不写 PG `knowledge_base_chunks`**。因此中文 v1/v2 chunk 由 `analyze_chunks.py` 从 DB 导出的 `agent_eval_corpus.dataset_9`（155 篇原文）按当前代码 + 对应 run `evalSpec` 精确重建。
- **两层重建校验**：
  - 计数：v1 重建 1,467 == `#98.metrics.index_build.chunks`；v2 重建 4,816 == `#99.metrics.index_build.chunks`；
  - 内容：`#98` 与 `#99` 全部 `38×10=380` 条 `retrievedContexts` 的 `(doc_id, chunk_index, content)` 与重建 chunk **380/380 精确匹配（100%）**；BEIR v1 重建与 DB KB37 content 12,281/12,281 一致。

### 1.3 指标口径（读表前先看）

| 指标 | 定义 / 公式 | 说明 |
|---|---|---|
| `content_chars` | `len(content)` | 展示/引用正文；包含 Markdown 符号与空白，不等同于语义字数 |
| `token_est_precise` | `ceil(CJK字符数 + 非CJK字符数 / 4)` | 当前代码的快速估算器（`\u4e00-\u9fff` 算 CJK，1 字≈1 token；其余 4 字符≈1 token）；**不是真实 embedding tokenizer** |
| `token_count`（DB v1） | `ceil(len(content) / 3)` | 旧 v1 落库口径，KB37/KB38 均为此值；与 v2 `estimate_tokens_precise` 不同口径，不能直接横比 |
| 实际索引 tokens | run report `tokens.embedding_tokens` | 真实 embedding 消耗；除以 chunks 得平均实际 tokens/块（#98 285.12；#99 114.64） |
| `search_text` 额外开销 | `overhead_chars = len(search_text) - len(content)`；`overhead_ratio = overhead_chars / len(search_text)` | `search_text = title + "\n" + section_path + "\n" + content`（空项不拼；content 已以 title 开头则跳过 title）；比例分母是 `search_text`，如 36.8% 表示索引输入中 36.8% 是额外元数据 |
| 小块 | `content < 20 / < 50 / < 100 字` | 按字符数统计；包含代码/列表/元数据等短块 |
| 相邻 overlap | `overlap_len(a,b)` = `a` 的最长后缀与 `b` 的最长前缀相同的字符数（上限 1200） | 有重叠对比例 = `overlap>0` 的相邻对 / 全部相邻对；有重叠对均值仅统计 `overlap>0` 的对；全部对均值分母为全部相邻对 |
| 非句末 / 跨块断句风险 | `a.rstrip()` 不以 `。！？!?.;；:` 结尾 | “无 overlap 且前块非句末”= `overlap==0` 且前块不以该集合结尾；集合由 `analyze_chunks.py` 定义 |
| 重复块 | 对 `content.strip()` 做 SHA256 | 统计重复组数（出现 >1 次的 hash 数）与重复块数（这些组内块总数） |
| 元数据前言块 | `content` 以 `标题：/来源：/原文：/许可证：` 开头，或前 40 字含 `标题：` | 中文语料 155 篇每篇出现 1 块 |
| anchor 占比 | `"{#" in section_path` 的块 / 全部块 | Markdown heading 生成器的显式锚点泄漏 |

> 统计脚本：`analyze_chunks.py`（`token_count` 取 chunk 字段，缺省时用 `estimate_tokens_precise`）；分位数、均值、p50/p95 由脚本统一计算，机器可读明细在 COS `derived/chunk_analysis_summary.json`。

## 2. 当前切分链路与版本

### 2.1 切分链路与参数

| 组件 | 位置 | 实际行为 |
|---|---|---|
| 块/结构解析 | `modules/knowledge/parser.py` `parse_to_document` / `text_to_blocks` | 识别 Markdown 标题 `#`（heading）、列表、引用、表格、FAQ、代码围栏；其余连续非空行合并为 paragraph block；标题组成层级 `section_path`（`" > "` 连接） |
| `splitter-v1` | `splitter.py` `split_text` / `_split_recursive` / `_merge_splits` | 按字符递归切分，分隔符 `["\n\n","\n"," ",""]`；`chunk_size=800` 字符、`chunk_overlap=100` 字符；不识别中文句号/问号，不按 token 计长 |
| `splitter-v2` | `splitter.py` `split_document` / `ChunkDraft` / `StructuredSplitOptions` | 默认 `target_tokens=500`、`max_tokens=800`、`overlap_tokens=50`、`include_title=True`、`include_section_path=True`、`title_max_chars=200`、`section_max_chars=300`；headings 不入正文，只进 section_path；table 每块重复表头、faq 保持 Q+A、code 保留围栏；paragraph/quote/list 按句子打包后 `_add_unit` 尝试合并同 `(section_path, chunk_type)` 的 pending；超长用 `_hard_split`（字符上限 `max_tokens*4`） |
| 检索文本 | `splitter.py` `build_search_text` | `search_text = title + "\n" + section_path + "\n" + content`；`content` 用于展示/引用，`search_text` 用于 embedding 与 BM25 |
| 摄取落库 | `ingestion.py` `_chunk_for_text` / `_chunk_for_document` | v1：`token_count=ceil(len/3)`、`chunk_type="legacy"`、`content_hash=None`、`section_path=None`；v2：`parser_version="document-ir-v2"`、`chunker_version="splitter-v2"`、`token_count=estimate_tokens_precise(content)`、`content_hash` 16 位 |
| 默认设置 | `settings.py` | `knowledge_chunker_version="splitter-v1"`（默认仍是 v1）；`knowledge_chunk_target_tokens=500`、`max_tokens=800`、`overlap_tokens=50`、`include_title=False`、`include_section_path=False`（默认不注入；评测 run 显式覆盖） |

**概念区分**：`index_version=v2` 指 Milvus 集合 schema v2（增加 `text` + `sparse` 的 BM25 Function），**不等于** `chunker_version=splitter-v2`。官方 BEIR 的 `#78/#97` 是 `index_version=v2` + `chunker_version=splitter-v1`（KB38）；真正用 `splitter-v2` 切分的是中文 `#84/#85/#86/#99/#100/#101/#102/#103`。

### 2.2 官方关键 run 的 chunker / 参数映射

> 仅列关键代表 run；完整清单见 `../00-测试方案与场景确认/selected_runs.json` 与归档。

| 数据 | Run | 配置 / 目标 | chunker_version | index_version | title / section | chunks | nDCG@10 / Hit@1 / MRR |
|---|---|---|---|---|---:|---:|---|
| BEIR | #45 | sandbox 基线 | splitter-v1 | v1 | true / false | 12,281 | 77.80% / 67.67% / 74.85% |
| BEIR | #74 | sandbox 基线（对照） | splitter-v1 | v1 | true / false | 12,281 | 72.86% / 62.00% / 69.88% |
| BEIR | #78 | production KB38 | splitter-v1 | v2 | true / false | 12,281 | 73.46% / 60.67% / 70.07% |
| BEIR | #89 | sandbox rerank | splitter-v1 | v1 | true / false | 12,281 | 78.65% / 68.67% / 75.63% |
| BEIR | #97 | production KB38 rerank | splitter-v1 | v2 | true / false | 12,281 | 78.27% / 67.33% / 75.02% |
| 中文 v0 | #83 | sandbox BM25 v1 | splitter-v1 | v1 | false / false | 1,467 | 91.88% / 86.84% / 90.79% |
| 中文 v0 | #84/#85/#86 | sandbox BM25 v2 | splitter-v2 | v1 | true / true | 4,816 | 89.11% / 78.95% / 86.40% |
| 中文 v0 | #98 | sandbox dense v1 | splitter-v1 | v1 | false / false | 1,467 | **96.86% / 94.74% / 96.14%** |
| 中文 v0 | #99 | sandbox dense v2 | splitter-v2 | v1 | true / true | 4,816 | **86.55% / 65.79% / 81.67%** |
| 中文 v0 | #100/#101 | sandbox hybrid v2 | splitter-v2 | v1 | true / true | 4,816 | 90.98% / 81.58% / 89.04% |
| 中文 v0 | #102 | sandbox hybrid v2 + doc1 | splitter-v2 | v1 | true / true | 4,816 | 91.92% / 81.58% / 89.47% |
| 中文 v0 | #103 | sandbox hybrid v2 + doc1 + rerank | splitter-v2 | v1 | true / true | 4,816 | 95.14% / 86.84% / 93.42% |

## 3. BEIR 现状：KB37 / KB38 与 v2 派生结果

### 3.1 DB 实测：KB37 vs KB38

| 指标 | KB37（v1 旧生产） | KB38（`index_version=v2`，chunker 仍 `splitter-v1`） |
|---|---:|---:|
| 文档数 / chunk 数 | 5,183 / 12,281 | 5,183 / 12,281 |
| chunks/doc 均值 / p50 / p95 / max | 2.37 / 2 / 4 / 15 | 同左 |
| content 字符均值 / p50 / p95 / max（min） | 646.9 / 792 / 800 / 800（94） | 同左（**content 12,281/12,281 完全相同**） |
| 精确 token 估计均值 / p50 / p95 / max | 162.1 / 198 / 200 / 200 | 同左 |
| DB `token_count` | 全部 `ceil(len/3)`：均值 216 / p50 264 / max 267 | 同左（仍是 v1 粗略口径） |
| `search_text` 字符均值 | `NULL`（不存） | **748.5**（比 content 多 101.6 字） |
| title 注入开销 | 无 | 均值 **101.6 字 / 15.39%**；p50 12.94%、p95 34.51%，88 块 >50% |
| `search_text` 构造 | — | 12,258/12,281（99.81%）= `title+"\n"+content`；7 块 content 已以 title 开头而被去重；**16 块 search_text 用完整 title，但 DB `title` 截断到 255 字**，字段不一致 |
| chunk_type / parser / chunker | `NULL` | `legacy` / `builtin-v1` / `splitter-v1` |
| 相邻重叠 | 7,098/7,098 对（100%）有重叠，平均 96.17 字（约 24.4 token） | 同左（content 相同）；重叠使 content 总量比 corpus 多 **682,585 字（+9.4%）** |
| 边界质量 | 非末块仅 **4.59%** 以句末标点结尾；整体 44.17%（末块多数句末） | 同左 |
| gold_evidence（863 条 quote） | 863/863（100%）完整落在单个 v1 chunk | — |

> **结论**：KB38 与 KB37 的**切分边界完全相同**，差别只是 KB38 把 `title + "\n" + content` 写入 `search_text` 并参与 embedding/BM25。因此 BEIR 上 `index_version=v2` 带来的收益不能归功于“切分优化”，只能归功于标题富化 + BM25 sparse schema。16 块 title 截断差异还说明落库 title 与 search_text 中的 title 必须统一长度规则。

### 3.2 当前代码 `splitter-v2` 在 BEIR 上的派生结果（尚未用于官方质量评测）

**注意：没有任何 BEIR 官方 run 用 `splitter-v2` 跑过检索（连 BM25-only v2 都没有）；下表只是离线派生统计，不含任何检索指标，不能得出“BEIR v2 更好/更差”的结论。** 用同一批 DB corpus（5,183 篇）按当前默认 v2 参数（500/800/50 + title+section）重建，仅作后续 E4 补测基线：

| 指标 | v1 KB38（官方现用） | v2 当前代码（派生） | v2 敏感性：target=300/max=500/overlap=40 |
|---|---:|---:|---:|
| chunks | 12,281 | **5,746（-53.2%）** | 8,589 |
| chunks/doc 均值 / p50 / p95 / max | 2.37 / 2 / 4 / 15 | 1.11 / 1 / 2 / 6 | 1.66 / 2 / 3 / 10 |
| content 字符均值 / p50 / p95 / max | 646.9 / 792 / 800 / 800 | 1,274.5 / 1,275 / 1,915 / 2,181 | 872.3 / 996 / 1,169 / 2,181 |
| token 估计均值 / p50 / p95 / max | 162.1 / 198 / 200 / 200 | 319.0 / 319 / 479 / 546 | 218.5 / 249 / 293 / 546 |
| content <50 字 / >500 token | 0 / 0 | 2 / 14 | 1 / 1 |
| title 开销 | 15.39% | 8.17%（均值 99.3 字；section_path=0，摘要无 Markdown 标题） | 11.92% |
| 非末块句末标点率 | 4.59% | **100%** | 100% |
| 相邻重叠比例 / 平均重叠 | 100% / 96.2 字（24.4 token） | 56.84% / 75.4 字（19.1 token） | 50.56% / 57.5 字 |
| 总 content 字符 | 7,944,403 | 7,323,164 | 7,492,063 |
| 863 条 gold_evidence 完整落在单个 chunk | 100% | 862/863（99.88%；case 971 / doc 9764256 的 quote 跨块） | — |

> v2 在 BEIR 上会变成“**更大、句界更整齐、约 1 篇 1 块**”的切分，但是否提高检索质量（尤其 Recall/多证据）**未验证**；切分一变，863 条 gold_evidence 必须重新派生 `chunk_index/context_id`（不能沿用 v1 映射）。因此只作为独立实验对照（E4），不因统计好看就切换。

## 4. 中文 v1 / v2 切分现状（重建结果，已校验）

### 4.1 总体对比

| 指标 | v1（#98 配置：800/100 字符，无 title） | v2（#99–#103 配置：500/800/50 + title+section） | 变化 |
|---|---:|---:|---:|
| chunks / 文档 | 1,467 / 155 | **4,816 / 155** | **3.28×** |
| chunks/doc 均值 / p50 / p95 / max | 9.46 / 8 / 27 / 36 | **31.07 / 27 / 75 / 122** | 3.28× |
| 文档 ≥10 块 / ≥30 块 | 55 / 4 | **135 / 68** | 碎片化扩散到全库 |
| content 字符均值 / p50 / p95 / min–max | 653.3 / 721 / 795 / 7–800 | **188.8 / 119 / 586 / 1–3,180** | 均值 -71% |
| token 估算均值 / p50 / p95 / max | 314.6 / 321 / 513 / 653 | **92.9 / 61 / 300 / 795** | 均值 -70% |
| content <20 / <50 / <100 字 | 2 / 6 / 14 | **235 / 882 / 2,070** | 18.3% 块 <50 字 |
| token >500 / >800 | 91 / 0 | 21 / 0 | 极值由 long code/table 主导 |
| search_text 总字符 / content 总字符 | 958,349 / 958,349 | **1,221,816 / 909,424** | search **+27.5%** / content -5.1% |
| title/section 额外开销均值 | 0（不注入） | **64.87 字 = 36.8%**（p50 34.0%、p95 76.2%） | 1,223 块（25.4%）>50% |
| 仅 title / title+section 开销 | — | title 30.48 字（24.3%）；section 再 +34.39 字（+12.5pp） | 章节约占 1/3 额外开销 |
| 实际索引 embedding tokens / 每块 | 418,270 / **285.12** | 552,087 / **114.64** | tokens **+32.0%**；索引嵌入 58.3s→158.9s（2.73×） |
| 句末标点：非末块 / 全部块 | 32.70% / 35.17% | 37.52% / 38.19% | 都不高（中英标点/代码列表影响） |
| 相邻有重叠对比例 / 全部对均值 | **67.30%** / 36.51 字（19.89 token） | **4.81%** / 0.47 字（0.25 token） | v2 overlap 基本失效 |
| 无重叠且前块非句末的相邻对 | 233/1,312 = 17.76% | **2,708/4,661 = 58.10%** | v2 跨块断句风险大增 |
| 重复 content_hash 组 / 重复块 | 2 / 5 | **78 / 262** | v2 重复小块明显增多 |
| 含元数据前言（标题/来源/原文/许可证）块 | 155 | 155 | 每篇文档 1 块；v2 成为独立小 chunk |

### 4.2 `search_text` 注入拆解（为什么标题/章节稀释内容）

| `search_text` 模式 | 额外字符均值 | 额外占比均值（占 search_text） | search_text 总字符 | >50% 块数 |
|---|---:|---:|---:|---:|
| content-only | 0 | 0% | 909,424 | 0 |
| title-only | 30.48 | 24.32% | 1,056,220 | 427（8.9%） |
| title + section | **64.87** | **36.80%** | **1,221,816** | **1,223（25.4%）** |

- 同一批 4,816 块仅替换 `search_text` 构造模式时，title-only 已带来 24.3% 的额外占比；加上 section_path 后再到 36.8%。即：**对短块而言，embedding 输入里相当大比例是重复的固定元数据，而不是正文语义**。
- section_path 中 **23.46%** 含 `{#...}` 显式锚点（如 `{#core-components}`），且部分长路径直接进入检索文本；这些锚点是给文档站跳转用的，对语义匹配只有噪声。

### 4.3 v2 按 `chunk_type` 拆分（4,816 块的结构真相）

| chunk_type | 数量 | 占比 | content 均值 / p50（字） | token 估算均值 | content <50 字块 |
|---|---:|---:|---:|---:|---:|
| paragraph | 2,698 | 56.0% | 160.4 / 113 | 97.5 | 526 |
| code | 1,040 | 21.6% | 219.3 / 119 | 56.9 | 172 |
| list | 869 | 18.0% | 191.4 / 127 | 107.6 | 159 |
| table | 97 | 2.0% | 629.3 / 374 | 229.1 | 0 |
| quote | 112 | 2.3% | 190.8 / 86 | 82.2 | 25 |

- **代码块 + 列表块合计 1,909 块（39.6%）**；code 块 token 均值仅 56.9（大量短 YAML/kubectl 片段），是“块多、块小”的主要来源之一。
- **极小碎片**：v2 最小 content 只有 **1 字**（如 `dubbo-registry-nacos` / `dubbo-registry-zookeeper` 中独立成块的 `"或"`）；共 235 块 `<20` 字。这类块无法承载语义，却占索引/候选/embedding 预算。

### 4.4 典型文档与调参敏感性

- **碎片化代表文档**：`apisix-faq` v1 27 块 → v2 **122 块**（avg 144 字 / 61 token；paragraph 66 / code 38 / list 17 / table 1）；`ds-faq` 29→**115 块**（avg 151 字 / 68 token；paragraph 87 / code 23 / list 4 / table 1）；`k8s-secret` 100 块、`apisix-proxy-cache` 98 块。155 篇中 68 篇 ≥30 块、135 篇 ≥10 块（v1 仅 4 / 55 篇）。
- **调大 target 无效**：把 v2 从 `500/800/50` 改为 `1000/1600/100`，chunks 4,816→4,761（-1.1%），平均 content 188.8→199.2 字，估算 token 92.9→99.0，`<50` 字块 882→839，overlap 对比例 4.81%→3.97%，无重叠且非句末对 58.10%→58.79%；同时最大 token 从 795 增到 **1,539（17 块 >800）**。
  - 说明两点：① 瓶颈在结构边界/不合并，**不是 target 设小了**；② 调大 max 会暴露 CJK 硬切 `max_tokens*4` 字符上限的违约风险（见 §5 根因 4）。

## 5. 代码级根因

| # | 根因（实现机制） | 代码位置 | 量化证据 | 直接影响 |
|---:|---|---|---|---|
| 1 | **合并边界过严，结构块不参与合并**：`split_document` 遇到 table/faq/code 先 `_flush_pending()` 再逐个 `_emit`；list/paragraph 只与同 `(section_path, chunk_type)` 且合计 ≤target 的 pending 合并；换标题 `same_scope=False` 立即 flush | `splitter.py` `split_document` / `_add_unit` / `_flush_pending` | 4,816 块、均值 188.8 字；target 翻倍仍 4,761 块（-1.1%）；code+list=1,909 块（39.6%）；`<50` 字 882 块 | 块数 3.28×、单块内容信号弱、索引/检索成本升高 |
| 2 | **title / section_path / 锚点逐块重复**：每块 `search_text` 拼完整 title + 完整 section_path；`build_search_text` 只做简单 startswith 去重，title 截断 200/section 300 | `splitter.py` `build_search_text`；`parser.py` heading 解析 | 额外均值 64.87 字=36.8%；25.4% 块 >50%；title 占 24.3%、section 再 +12.5pp；23.5% section 带 `{#anchor}`；索引 tokens +32% | 短块 embedding 被固定元数据稀释；索引成本上升 |
| 3 | **overlap 覆盖面窄且长句保不住**：只对同 scope 的 paragraph/list 生效；`_tail_of` 按整句累加，下一句 >`overlap_tokens` 时得到空 tail；`_flush_pending` 还要求含 overlap 后 ≤max_tokens | `splitter.py` `_tail_of` / `_flush_pending` | 相邻重叠对仅 4.81%（v1 67.3%、BEIR v1 100%）；平均重叠 9.76 字/5.15 token；58.10% 相邻对无重叠且前块非句末（v1 17.76%） | 跨块语义/句子断裂，检索命中片段上下文不完整 |
| 4 | **CJK token 口径与 `max_tokens*4` 硬切隐患**：`_hard_split` / `_table_units` 以 `max_tokens*4` 字符作为上限（按英文估计），但 `estimate_tokens_precise` 对 CJK 是 1 字≈1 token；v1 字符口径与 v2 token 口径并存；ingestion/DB `token_count` 两套 | `splitter.py` `_hard_split` / `_table_units` / `estimate_tokens_precise`；`ingestion.py` `_chunk_for_*` | v2 默认已出现 content max 3,180 字；敏感性 target1000/max1600 出现 17 块 >800、max 1,539 token；中文 v1 91 块 >500 token（BEIR v1 avg 162 vs 中文 avg 315）；KB37/38 token_count 全为 `ceil(len/3)` | 可能突破 max_tokens；跨版本 token/统计不可比 |
| 5 | **检索 top10 没有文档级去重/聚合**：融合排序后直接截 top10；仅有 packer 阶段 `max_chunks_per_doc`（且会牺牲证据覆盖），`#99` 未开 doc cap | `modules/knowledge/retriever.py`；`packer.py`；`modules/evals/sandbox.py` | top10 平均不同文档 3.42→2.16；单文档最多块数均值 6.11→7.71（个别 9/10 槽）；11/38 题 gold 从 top1 掉到 rank2/5；对照 `#89` EvRecall 62.58 vs `#94` 81.87 说明 packer doc1 会伤证据覆盖 | 同文档碎片挤占 top10，文档级 gold 排名被压低；需与证据打包解耦 |
| 6 | **v1 字符配置跨语言失衡**：`split_text` 按 800 字符/100 重叠切，不识别中文句号/问号，也不按 token 计长 | `splitter.py` `split_text` / `_split_recursive` | 同为 800/100：BEIR avg 162 token（p95 200），中文 avg 315（p95 513 / max 653，91 块 >500）；BEIR 非末块仅 4.59% 以句末标点结尾（靠 100% 相邻重叠补偿；重叠使 content 比 corpus 多 682,585 字/+9.4%）；中文 v1 仍有 min 7 字 / 6 块 <50 字 | 中文 v1 块过长、BEIR 边界差；保留 v1 默认时也需语言感知参数 |
| 7 | **元数据前言/锚点/重复块与字段不一致**：中文语料每篇开头含“标题/来源/原文/许可证”前言；parser 未剥离；标题锚点进入 `section_path`；重复 content 未去重；KB38 title 截断 255 vs search_text title 完整 | `parser.py` `text_to_blocks`；`splitter.py` `build_search_text`；`ingestion.py` | 155 个 metadata 前言块；v2 78 组/262 个重复块；23.5% anchor；KB38 16 块 title 255 截断差异；v1 `chunk_type=legacy`/`content_hash=None`/`section_path=None` 与 v2 字段不一致 | 产生无意义小块与噪声字段，版本间统计不可比 |

## 6. 对检索质量的影响：`#98`(v1) vs `#99`(v2)

### 6.1 指标对照（同一 38 题、同一 embedding 模型、同一 dense 参数）

| 指标 | #98 dense v1（1,467 块） | #99 dense v2（4,816 块） | 变化 |
|---|---:|---:|---:|
| nDCG@10 | **96.86%** | 86.55% | **-10.31pp（p=0.001，显著）** |
| Hit@1 / Hit@3 / Hit@10 | 94.74% / 97.37% / 100% | 65.79% / 97.37% / 100% | Hit@1 -28.95pp；Hit@3/10 不变 |
| Recall@1 / Recall@10 | 92.11% / 100% | 64.47% / 100% | Recall@1 -27.64pp；Recall@10 不变 |
| MAP / MRR | 95.70% / 96.14% | 81.89% / 81.67% | MRR -14.47pp |
| 零命中 | 0 | 0 | 不变 |
| 查询 / 索引 embedding | 查询 781 tokens；索引 418,270（285.12/块；embed 58.3s） | 查询 0（缓存）；索引 552,087（114.64/块；embed 158.9s） | 索引 tokens +32%，embed 时间 2.73× |
| top10 平均不同文档数 | 3.42 | **2.16** | -1.26（-37%） |
| top10 单文档最多块数均值 | 6.11 | **7.71** | +1.60；个别 9 块/10 槽 |
| top10 平均 chunk 字符 | 679.1 | **224.2** | -67% |
| top10 中 `<50 字` chunk 占比 | 0% | **14.7%** | 碎片进入 top10 |

### 6.2 逐题排名变化

- 38 题中 **12 题 gold 文档名次变化**：**11 题从 rank1 掉到 rank2/rank5**（`ZH-G07, ZH-G08, ZH-G09, ZH-G10, ZH-G12, ZH-G14, ZH-G15, ZH-T07, ZH-T08, ZH-E05, ZH-E08`）；**0 题升到 rank1**；另 `ZH-E07` 由 rank5→rank2（非 top1 改善）。排名分布：v1 `rank1×36 / rank3×1 / rank5×1` → v2 `rank1×25 / rank2×11 / rank3×1 / rank5×1`。
- 代表案例（逐题数据：[`zh_retrieval_rank_changes_98_vs_99.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/zh_retrieval_rank_changes_98_vs_99.json)）：
  - **ZH-G10**（gold=`apisix-router`）：v1 rank1 → v2 rank2；v2 top10 中 `apisix-radixtree` 占 **9 槽**，gold 仅在第 9 位出现；
  - **ZH-G07**（gold=`tidb-isolation-levels`）：v1 rank1 → v2 rank2；top10 前 2 槽为 `tidb-pessimistic-transaction`，gold 自身占 8 槽——**同一文档 8 个块挤占 top10**，文档级指标只看得到“排第 2”；
  - **ZH-G15**（gold=`rocketmq-controller-design`）：v1 rank1 → v2 rank5；top10 前 9 槽来自 `rocketmq-controller-quickstart`（6 块）、`deploy`、`deployment`、`operation` 各 1 块，gold 只在第 10 槽出现；
  - **ZH-G08**（gold=`tidb-pessimistic-transaction`）：v1 rank1 → v2 rank2；`tidb-optimistic-transaction` 占 3 块排第 1/3/4 位，gold 的块排第 2/7/8/10 位——相似文档的碎片抢占 top1。

### 6.3 机制判断与归因边界

**机制链**：

```text
v2 结构性碎片化（4,816 块 / 平均 189 字）
  + overlap 失效（仅 4.81% 相邻对重叠）
  + 每块重复 title/section（占 search_text 36.8%）
  + 检索 top10 无文档去重
        ↓
单块内容信号弱 + 同文档多个短碎片同时进入 top10
        ↓
top10 平均不同文档 3.42→2.16，单文档最多 7.71 块
        ↓
gold 文档仍被召回（Hit@10/Recall@10 = 100%），但 top1 从 94.74% 降到 65.79%，
nDCG@10 -10.31pp、MRR -14.47pp
```

- **可确认的对照证据**：`#100→#102` 启用 packer `doc1` 后，nDCG 90.98%→91.92%、Hit@10 97.37%→100%；`#103` 再加 rerank 后 nDCG 95.14%、Hit@3–10 100%、MRR 93.42%，**仍低于 dense v1 的 96.86%/96.14%**。说明文档去重/rerank 只能部分缓解，不能替代对碎片化和 search_text/overlap 的修正。
- **归因边界（必须保留）**：`#99` 相对 `#98` 同时改变了 4 个变量：① 切分粒度/块数/长度；② overlap（67.3%→4.81%）；③ title+section 注入（0→36.8%）；④ top10 多块占比（由①②③共同导致）。所以目前只能确认“这条链强相关且有代码机制支撑”，**各项贡献的 pp 占比需 E1/E2/E3 控制变量实验拆分**；不得把 -10.31pp 全部写成某单一原因。
- **另一个边界**：中文 v1/v2 的 embedding 输入维度相同、模型相同，但 v2 查询 embedding 命中缓存（0 tokens），v1 有 781 query tokens；这是缓存/查询成本差异，不是质量差异（query 文本相同、缓存命中导致 0 tokens）。索引 tokens 差异（+32%）才是切分/title-section 带来的实际成本。

## 7. 问题优先级清单

| 优先级 | 问题 | 主要代码位置 | 关键证据 | 对应方案（02） |
|---|---|---|---|---|
| P0 | 结构化块/跨 section 不合并导致碎片化 | `splitter.py` `split_document` | 4,816 块 avg 188.8 字；code+list 1,909；target 翻倍仍 4,761 | P0-1 |
| P0 | title/section/anchor 重复注入稀释内容 | `splitter.py` `build_search_text`；`parser.py` | 额外 36.8%；25.4% 块 >50%；tokens +32%；anchor 23.5% | P0-2 |
| P0 | overlap 失效、长句/跨块断裂 | `splitter.py` `_tail_of` / `_flush_pending` | 4.81% 相邻对重叠；58.10% 无重叠且非句末 | P0-3 |
| P0 | 检索 top10 无文档去重/聚合 | `retriever.py`；`packer.py` | 不同文档 3.42→2.16；11 题 gold@1 丢失；单文档 9/10 槽 | P0-4 |
| P0 | CJK 硬切 `max_tokens*4` 与 token 口径不统一 | `splitter.py` `_hard_split`/`_table_units`；`ingestion.py` | 敏感性 17 块 >800/max 1539；中文 v1 avg 315 vs BEIR 162；DB /3 口径 | P0-3 |
| P1 | 元数据前言/重复块/元数据字段不一致 | `parser.py`；`ingestion.py`；`splitter.py` | 155 个 metadata 块；78 组/262 重复块；KB38 16 块 title 截断差异 | P0-2 / P1-1 |
| P1 | 验证集与指标缺口（38 题、无证据金标） | 评测数据/指标 | 单题权重 2.63pp；中文无 EvRecall；BEIR v2 未测 | P1-2 / E1–E5 |
| P2 | BEIR v2 未验证、切分变更使 gold_evidence 失效 | 评测数据/切分 | BEIR v1 12,281 vs v2 5,746；v2 gold 862/863 | P1-1 / E4 |

## 8. 证据与复现索引

- 归档索引（本地）：[archive/README.md](./archive/README.md)（COS 路径、24 个文件链接/大小/行数、SHA 校验）
- 原始 DB 导出清单（COS）：[`db_raw/export_manifest.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/export_manifest.json) ｜ 校验：[`db_raw/SHA256SUMS`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/SHA256SUMS) ｜ [`archive/SHA256SUMS`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/SHA256SUMS)
- 机器可读统计（COS）：[`derived/chunk_analysis_summary.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunk_analysis_summary.json)（含所有配置统计、KB 对照、gold_evidence、检索回归、逐题 rank 变化）
- 逐题回归（COS）：[`derived/zh_retrieval_rank_changes_98_vs_99.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/zh_retrieval_rank_changes_98_vs_99.json)
- 派生 chunk 原文（COS）：[`chunks.zh_v1.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v1.jsonl.gz)、[`chunks.zh_v2.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v2.jsonl.gz)、[`chunks.beir_v2.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.beir_v2.jsonl.gz)
- 复现脚本（仓库）：[`export_db_raw.py`](./export_db_raw.py)、[`analyze_chunks.py`](./analyze_chunks.py)（输出到本地 `archive/`，不提交原始输出）
- 关联评测分析：[06-中文GoldenSet-v0评测分析](../评测分析/06-中文GoldenSet-v0评测分析.md)、[05-查询理解与结构切分单测验证](../评测分析/05-查询理解与结构切分单测验证.md)、[03-文档聚合与证据覆盖权衡分析](../评测分析/03-文档聚合与证据覆盖权衡分析.md)、[08-生产SLO与最终验收分析](../评测分析/08-生产SLO与最终验收分析.md)
