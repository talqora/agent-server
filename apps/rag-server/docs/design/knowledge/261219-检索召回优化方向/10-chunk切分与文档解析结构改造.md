---
title: "10 · Chunk 切分与文档解析结构改造"
doc_type: design
status: proposed
owner: agent-server
created: 2026-12-19
updated: 2026-12-19
tags: [design, knowledge, optimization, chunking]
source: "评测/评测记录/261219BEIR检索与召回测试基准/优化方向/10-chunk切分与文档解析结构改造.md"
---
# 10 · Chunk 切分与文档解析结构改造

> 所属评测：[README](../../../评测/评测记录/261219BEIR检索与召回测试基准/README.md) ｜ 总览：[00-总体差距诊断与优化路线图](./00-总体差距诊断与优化路线图.md) ｜ 关联：[11-检索召回端到端流程](./11-检索召回端到端流程与工程落点改造.md) ｜ [04-标题路径与上下文富化](./04-标题路径与上下文富化.md) ｜ [06-召回后处理与证据覆盖](./06-召回后处理与证据覆盖-多金标文档聚合相邻扩展.md)
> 对照：[业界基准数据与生产级目标要求](../../../评测/评测记录/业界基准数据与生产级目标要求.md) ｜ [业界主流前沿方案调研](./业界主流前沿方案/00-业界前沿生产级检索召回方案与指标全景.md)
> 代码事实：`src/rag_server/modules/knowledge/{parser,splitter,ingestion,store}.py`、`settings.py`、`db/models.py`；本文件所有“当前实现”均按代码事实与本地小样例验证，未改代码/未跑评测。

## 0. 先讲人话：现在的 chunk 到底怎么切、卡在哪

现在知识库上传后的链路是：原文件先进入 `parser.py`（PDF 用 PyMuPDF 逐页 `get_text()` 拼文本；DOCX 用 XML 递归取 `w:p` 段落；md/txt 直接 UTF-8 读）→ 得到**一整段纯文本**（没有标题层级、页码、表格结构、列表/代码块等 DocumentIR）→ `ingestion.py` 用 `splitter.py` 的递归字符切分（默认 800 字符/100 字符重叠）切成 chunk → 只把 **chunk 正文**送去 `text-embedding-v4`，写 PG `knowledge_base_chunks` 和 Milvus。文档标题/文件名存在文档表，但没有写进 chunk 检索文本；区块也没保存 `section_path`、`chunk_type`、父块 ID 等结构元数据。

这条链路的毛病不是“参数再调大一点”能解决的：

1. **按字符切、不是按 token 切，也几乎不懂中文句子/结构**：`DEFAULT_SEPARATORS` 只有 `["\n\n", "\n", " ", ""]`（`splitter.py:13`），中文句号/问号/分号、Markdown 标题、列表、表格分隔符都不在边界策略里；`settings.py:51-52` 的 `chunk_size=800`、`chunk_overlap=100` 是**字符数**，`estimate_tokens` 只按 `len/3` 估算后写 `token_count` 展示（`splitter.py:28-30`）。中文长段常见结果是刚好在第 800 个字符处被硬切，哪怕正在句中；英文虽然按空格切，也没有句子/段落语义完整性保证。
2. **标题和正文被切开，甚至出现“只有标题的 chunk”**：本地用默认 800/100 跑了一个 Markdown 样例（`# 标题一` + 导语 + `## 2.3 指标口径` + 很长中文段 + 表格），输出 4 块，长度分别 **28 / 800 / 141 / 299 字符**：第 0 块只有标题+导语（与后面的 2.3 正文分离），第 1–2 块在中文句中硬切，第 3 块才是表格（长表格/大表格后续还会被继续拆，且不会重复表头）。这意味着检索到“2.3 指标口径”标题块时没有正文，检索到正文时又没有标题上下文。
3. **parser 不产出结构，表格/列表/FAQ/代码块无保护**：`parser.py:35-57` 对 PDF 只按页拼纯文本，不保留页码/标题/栏位；DOCX 只收集段落文本（`parser.py:60-78`），表格内容被扁平化；Markdown 的标题层级、列表、代码块、表格、FAQ 问答对没有解析成结构化 block。切分器只按空白/换行/单字符递归，无法识别“表格”“Q&A 对”“列表”“代码块”，会按字符或空格拆散。
4. **切分结果没有结构元数据，下游无法做标题/章节/父块/引用治理**：`ingestion.py:177-223` 的 `_write_source` 仅写 `chunk_index/content/token_count/vector_id`，没有 `title/section_path/search_text/chunk_type/parent_chunk_id/page_start/page_end/chunker_version`；PG `KnowledgeBaseChunk`（`db/models.py:192-215`）和 Milvus schema（`store.py:80-90`，仅 dense vector + owner/kb/chunk 定位）也没有这些字段。所以 [04](./04-标题路径与上下文富化.md) 的“标题/章节路径入检索文本”不是改一列就能做，而是依赖本文件的解析+切分改造。
5. **切分粒度与检索/上下文预算错位**：当前 800 字符/块、生产 `RAG_TOP_K=6`、`group_agent_knowledge_max_chars=3000`（`settings.py:112,160-161`），6×800 字符=4800 已超 3000 预算；而本轮 SciFact 5,183 篇摘要切出 12,281 chunks（平均 2.37 块/篇），top10 命中却只覆盖 6.97–8.25 篇不同文档、`EvidenceRecall@10` 比 `Hit@10` 低 6–8pp（如 Hybrid+Title 87.00% vs 79.31%）、`multi_gold` nDCG 57.52%。**部分原因是 chunk 本身不自洽 + 重复块占槽，部分原因是切分/证据口径问题**；另外本轮 gold evidence 是由 gold doc 按 800/100 切分派生，等于评测也在“迎合旧切分”，不能代表生产中文长文档/表格/制度文档的真实切分质量。
6. **没有 chunk 质量门禁与版本治理**：没有切分边界单测/fixture，没有 chunk 长度分布/标题孤块/表格拆分统计，没有 `parser_version/chunker_version`；重建靠清空旧数据重写（`_clear_source`），没有版本化/回滚和 chunk 级评测对照。文档审查也发现：[04](./04-标题路径与上下文富化.md) 只写“800/100”未说明是字符，[07](./07-生产检索与摄取链路改造及灰度迁移.md) 把 `parser.py/splitter.py` 放在 P2 且只有一行，均不足以指导改造。

## 1. 缺陷清单（文档审查 + 代码核对）

| # | 缺陷 | 代码/证据 | 业务影响 | 对应修正 |
|---:|---|---|---|---|
| 1 | 切分按字符非 token；`chunk_size=800` 是字符数 | `settings.py:51-52`、`splitter.py:16-25,28-30` | 中英文实际 token 数差异大；800 字符在中文约数百 token、英文约 200–300 token；与模型上下文/预算不匹配 | 本文件 §2.2：token-aware 初始配置 + 网格验证 |
| 2 | 缺中文句界/段落语义边界 | `splitter.py:13` 分隔符只有 `\n\n/\n/空格/单字符`；本地样例中文长段在 800 字符处硬切 | 答案句/条件被切断，向量和 BM25 都丢语义；跨块证据要相邻扩展才看得到 | 句/段/句号/问号/分号边界 + 最小块合并 |
| 3 | 标题/章节与正文分离，出现标题孤块 | 本地样例 `# 标题一... ## 2.3 指标口径` 形成 28 字符独立 chunk；parser 无标题层级 | 搜“指标口径”命中无正文的标题块；正文块无主题上下文 | DocumentIR 保留 heading 层级 + section_path 前缀；标题不单独成块（或与首个正文块绑定） |
| 4 | 表格/列表/代码块/FAQ 对无保护 | parser 扁平化；splitter 无 block 类型识别；长表格拆开无表头 | 参数/默认值/表格行错位、问答对分开，证据不完整 | block-aware splitter：表格按行组保留表头、FAQ 保持 Q+A、代码块原子化/按行 |
| 5 | parser 无结构、版面/页码/表格能力有限 | `parser.py:35-57,60-78`；仅 PDF 文本拼接/DOCX 段落/文本读取；无 OCR/版面分析 | 扫描 PDF、双栏、表格、页眉页脚会噪声/错序；无法产出 section_path/page | 定义 DocumentIR；版面/OCR 作为可插拔 parser 能力（见 §2.1、§5） |
| 6 | chunk 无结构元数据，search_text 不存在 | `ingestion.py:177-223`、`db/models.py:192-215`、`store.py:80-90` | 标题/章节不能入检索；无法按 section/父块扩展；无法按 chunk 版本回滚 | PG/Milvus 新增字段（§2.4）；`content` 与 `search_text` 分离 |
| 7 | 切分/证据口径与评测耦合 | 本轮 evidence gold 由 800/100 切分派生；SciFact 摘要短、切分影响小 | 旧评测看不到中文长文/表格/FAQ 的真实 chunk 缺陷；贸然改切分还会改变 evidence 映射 | 新切分同时重建 gold evidence 映射；中文 golden set 单列长文/表格/FAQ/多轮切片 |
| 8 | 无重建版本/质量门禁/回滚 | `_clear_source` 清旧数据重写；无 chunker_version/parser_version | 无法安全灰度/回滚；改切分需全量重嵌，成本与 429 风险 | 版本化 collection + backfill + 双读/回滚（与 [07](./07-生产检索与摄取链路改造及灰度迁移.md) 对齐） |

## 2. 目标设计：DocumentIR → 结构感知切分 → 父子块与检索文本

### 2.1 Parser 输出统一成 DocumentIR（不要直接输出“一坨纯文本”）

| 字段/对象 | 说明 | 来源（按格式） |
|---|---|---|
| `doc_meta` | `title`、文件名、mime、页数、语言、`parser_version` | 上传元数据 + parser |
| `blocks[]` | 有序 block 列表，每个 block 有 `block_id/type/level/text/section_path/page_start/page_end/parent_block_id` | 各格式 parser 适配器 |
| block 类型 | `heading`(level 1–6)、`paragraph`、`list`、`table`（表头/行/单元格）、`code`、`quote`、`caption`、`faq_qa`（Q/A 成对）、`unknown` | Markdown/HTML 按语法；DOCX 按 heading 样式/表格 XML；PDF 按字号/加粗/版式或回退 paragraph；扫描件/复杂版式可选 OCR/版面 parser（P2，不阻塞文本路径） |
| `section_path` | 例如 `第2章 > 2.3 指标口径`，由 heading 层级栈生成 | heading 序列 |
| table 表达 | 保留 `header`、`rows`、`caption`、`page`；可选 Markdown 序列化 | DOCX `w:tbl`；Markdown pipe table；HTML table；PDF 表格识别（P2） |
| FAQ 表达 | 识别 `Q:/问：/问题：` 与 `A:/答：/回答：` 成对；或标题级 FAQ 下的小节 | Markdown/纯文本规则 + DOM/block 类型 |

> 实施顺序：先在不换模型前提下做**文本可解析格式**（md/docx/pdf 文本）的 heading/段落/table/FAQ 结构还原；OCR/版面恢复是独立 P2 能力，不在首批强绑定。PDF 至少保留 `page_start/page_end`，避免拼接后丢失页码。

### 2.2 结构感知切分策略（Block-aware + Token-aware）

**基础规则（建议作为 v2 chunker 默认行为）**：

1. **先按结构分节，再按长度切**：heading 不入内容块时，把 `section_path`/heading 文本作为后续块的 `section_path` 元数据与 `search_text` 前缀（见 [04](./04-标题路径与上下文富化.md)），不单独产出“只有标题”的 chunk；若文档只有标题无正文，保留一个极小块并在质量指标中计入异常。
2. **优先语义边界**：中文/英文句末标点（。！？；.!?;）与段落边界优先；其次逗号/分号/空格；最后才字符兜底。同层级小段合并到目标 token 数（避免 30 字碎片），跨块保留 **sentence/paragraph 重叠**（约 10%–15% token，或 last-sentence overlap），不再固定 100 字符。
3. **按 token 计长**：用与 embedding/上下文一致的 tokenizer（或保守估算，中英文分别校准）计算，不再以字符数作为主配置。**初始建议**：`target_tokens=500`、`max_tokens=800`、`overlap_tokens=50`（或 10%），按中文 golden set/长文档/表格切片网格验证后定稿；不要直接沿用 800 字符。
4. **结构类型特化**：
   - `table`：小表（≤ max_tokens）整表保留并重复 caption/表头；大表按行组切，**每块重复表头 + 表格标题 + section_path**，行不截断；超宽单元格单独截断策略需可配置。
   - `faq_qa`：一个 Q+A 尽量同块；若 QA 对很长，按答案语义切并把 Q 前缀带入每个子块；禁止把 Q 与 A 拆到两个无关联块。
   - `list`：短列表整组；长列表按项组切，保留列表上下文；`code`：整块优先（≤ max_tokens），超长按行/函数边界切并保留语言/标题。
   - `heading+首个 paragraph`：如果首个段落很短，合并进同一 chunk（或至少不产生只有标题的块）。
5. **父子块 / small-to-big**：建议检索用 **child chunk**（约 300–500 token，聚焦），上下文用 **parent block/section**（标题+前后子块，见 [06](./06-召回后处理与证据覆盖-多金标文档聚合相邻扩展.md)）；pg 记录 `parent_chunk_id`/`section_id`；若首批不做父子，至少保证 `chunk_index`、`prev/next`、`section_id` 可做相邻扩展。不要把父子块做成两套独立 full-text 索引，检索仍只对 child 做。
6. **内容与检索文本分离**：`content` 存原始/清洗后的展示文本（用于引用）；`search_text = title + "\n" + section_path + "\n" + content`（或 contextual summary + content）只用于 embedding/BM25，见 [04](./04-标题路径与上下文富化.md)，避免把标题重复塞进最终展示/引用。
7. **版本与幂等**：写入 `parser_version`、`chunker_version`、`content_hash`、`embed_model/dim`；同一文档重跑生成确定 `chunk_index`/hash；新版本 collection/alias 双写或离线 backfill，旧版本只读回滚；失败清场沿用现有 `_clear_source` 补偿逻辑但不要跨版本误删。

**切分算法（示意，非本次改代码）**：

```text
parse(bytes, filename) -> DocumentIR(blocks, meta)
for each section in DocumentIR by heading hierarchy:
    section_path = heading stack
    units = split_blocks_to_units(section.blocks)  # table/faq/code/list/paragraph/sentence
    chunks = merge_units(units, target_tokens=500, max_tokens=800,
                         overlap=last_sentence_or_10pct, policy=by_block_type)
    drop/merge heading-only units; tag chunk_type, parent_chunk_id, page_start/end
    search_text = title + "\n" + section_path + "\n" + content
```

### 2.3 处理链路（带服务/存储边界）

```mermaid
flowchart TD
    U["用户上传 / 文本条目<br/>（HTTP 或 worker 摄取）"] --> COS[("对象存储 COS/S3<br/>原件 bytes")]
    U --> T["文本条目内容"]
    COS --> P["parser 适配器<br/>PDF/DOCX/MD/TXT → DocumentIR"]
    P --> DIR["DocumentIR<br/>blocks + heading 层级 + table/FAQ"]
    T --> DIR
    DIR --> CH["Chunker<br/>结构边界 + token 预算 + block 特化<br/>child/parent + metadata"]
    CH --> ST["search_text 构造<br/>title + section_path + content"]
    ST --> EMB["Embedding 批次（text-embedding-v4，同模型）<br/>+ 可选 BM25 Function/稀疏文本"]
    EMB --> DB[("PG knowledge_base_chunks<br/>content/metadata/version")]
    EMB --> MV[("Milvus 新版本 collection<br/>dense + BM25/sparse 字段<br/>owner/kb/doc/chunk 元数据")]
    CH --> Q["Chunk 质量检查/单测<br/>长度分布/孤块/表格/FAQ"]
    Q --> EVAL["离线评测（同模型同 spec）<br/>中文长文/表格/FAQ + SciFact 回归"]
    EVAL --> SW["验证通过 → alias 切换/灰度<br/>失败 → 回滚旧 collection"]
```

| 步骤 | 在哪处理 | 谁处理 | 输入 | 输出/产物 | 存/读哪里 | 异常/降级 |
|---|---|---|---|---|---|---|
| 1. 上传/读取 | HTTP API 或 worker | `ingestion.py` / 文档存储 | 文件/文本条目 | 原文件 bytes / 文本 | COS/S3；PG 文档表/条目表 | 读取失败重试；空文件/不支持格式明确报错 |
| 2. 解析 | worker 线程池 | `parser.py`（新增 DocumentIR 适配器） | bytes + filename | DocumentIR(blocks/meta) | 内存（可缓存解析产物供审计） | 解析失败置 failed；无 OCR 能力的扫描件明确失败，不静默 0 分片 |
| 3. 结构切分 | worker | `splitter.py` 新 chunker（按 block/type/token） | DocumentIR | chunks(content + metadata + parent/child) | 内存 → 下一步写 PG/Milvus | 空文本/空块失败；超长单 block 按句/字符兜底并记告警 |
| 4. search_text/富化 | worker | `ingestion.py` + 富化模块（见 04） | chunk + title/section_path | `search_text`（与 content 分离） | PG chunk 行/Milvus 文本字段 | 空标题/空章节不拼；富化失败回退标题+正文 |
| 5. 向量/稀疏化 | 模型服务/worker | `LlmClient.embed` / Milvus BM25 Function | search_text | dense vector / sparse/BM25 | Milvus 新 collection | 429 等待退避/欠费停止（`prompt.md §3.1.1`）；缓存复用；不换模型 |
| 6. 双写与版本 | worker | `ingestion.py` + repository/store | chunks + vectors | PG chunk 行、Milvus points、版本 | PG `knowledge_base_chunks`；Milvus `knowledge_base_chunks_vX` | 失败清场保留旧版本；重试幂等；PG/Milvus 对账 |
| 7. 质量门禁 | 离线 CI/评测 | 切分单测 + 评测 runner | fixtures/chunks | 质量报告、检索指标 | CI/评测归档 | 孤块/超长/表格拆分超标阻断合并；不达标不上线 |
| 8. 切换/回滚 | 发布/运维 | alias/feature flag | 新旧索引版本 | 灰度/切换 | Milvus alias、配置 | 失败切回旧 collection；保留旧版本 |

### 2.4 数据落点与字段（与现有 schema 的差异）

| 对象 | 现状 | 提案新增/调整 | 说明 |
|---|---|---|---|
| PG `knowledge_base_chunks` | `chunk_index/content/token_count/vector_id/doc_id`（`db/models.py:192-215`） | `title`（冗余文档标题可选）、`section_path`、`chunk_type`、`search_text`、`parent_chunk_id`（或 `section_id`）、`page_start/page_end`、`content_hash`、`parser_version`、`chunker_version` | `content` 仍为展示/引用正文；`search_text` 仅供检索；迁移可加 nullable 列 + 回填 |
| Milvus collection | `id/vector/owner_user_id/kb_id/chunk_id/chunk_index`（`store.py:80-90`） | 新版本 collection：新增 `search_text` text 字段（供 Milvus BM25 Function）、`section_path/chunk_type/parent_chunk_id` 可选字段；保留 owner/kb/chunk 过滤字段 | 需 `ensure_collection` 版本化；与 [03](./03-混合检索融合调权与生产BM25接入.md)/[07](./07-生产检索与摄取链路改造及灰度迁移.md) 对齐；旧 collection 保留回滚 |
| DocumentIR/解析中间产物 | 不落库 | 可选落对象存储/旁路表供审计与重建；至少保留 `parser_version` | 便于改 chunker 后离线重切不重解析 |
| 评测 dataset/evidence | gold evidence 由旧 800/100 切分派生 | 新切分上线时重新映射 gold evidence（doc/chunk/quote），保留旧 run 不覆盖 | 不能拿旧 evidence 映射直接评判新 chunker；见 §4 |

## 3. 与现有文档的关系及本次审查修正

| 文档 | 原先问题 | 本版修正/依赖 |
|---|---|---|
| [04-标题路径与上下文富化](./04-标题路径与上下文富化.md) | 只写“800/100”未说明字符；把标题/章节当作可单独加字段，未说明依赖 parser/DocumentIR；Anthropic 指标阶梯简化 | 04 已标注“800/100 字符”；`section_path` 依赖本文件 §2.1/2.2；Anthropic 5.7→4.7/3.7→2.9→1.9 分组合并修正；先做 10 再做 04 的 S1/S2 更稳 |
| [07-生产检索与摄取链路改造](./07-生产检索与摄取链路改造及灰度迁移.md) | `parser.py/splitter.py` 被放在 P2 一行，低估 chunk 切分缺陷；未写字符/token 与标题孤块/表格问题 | 07 已把解析/切分提到 P0/P1 并链接本文件；07 聚焦迁移/灰度，端到端流程见 [11](./11-检索召回端到端流程与工程落点改造.md) |
| [06-召回后处理与证据覆盖](./06-召回后处理与证据覆盖-多金标文档聚合相邻扩展.md) | 预算按 6×800=4800 字估算但未标 chunk 单位；相邻扩展依赖 chunk 顺序/编号 | 06 已注明 800 字符并链接本文件；父块/相邻扩展需本文件保证 chunk 顺序与 section 元数据 |
| [05-查询理解与语义改写](./05-查询理解与查询改写-否定极性多跳跨语言.md) | 查询改写与切分互不关联；长消息视图被当作检索 query | 05 已把语义改写升为 P0 主缺陷并拆分检索 query 与长消息视图；与 [11](./11-检索召回端到端流程与工程落点改造.md) 对齐 |
| [11-检索召回端到端流程](./11-检索召回端到端流程与工程落点改造.md) | 之前没有统一端到端流程，各优化点散落 | 11 定义统一流程/落点/灰度；本文件提供上游 chunk 质量与元数据契约 |

## 4. 实验与验收

| 实验 | 对照（baseline） | 改动（candidate） | 主指标/门禁 | 停止/回退条件 |
|---|---|---|---|---|
| C0 切分单测/fixture | 当前 `splitter.py` + 现有 800/100 字符 | 新 DocumentIR/chunker | fixture 覆盖 Markdown 标题/中文长段/英文段落/表格（小/大）/FAQ（短/长）/列表/代码/PDF 页眉脚/超长单句/空文档；硬断言：**无标题孤块**（或显式白名单）、句界不被硬切、表格块含表头、FAQ Q/A 不分离、单块 ≤ max_tokens | 任一硬断言失败不合并 |
| C1 切分统计 | 当前 chunks | 新 chunker | 训练/生产样本上统计：chunk 长度 P50/P95/max（token）、<100 token 碎片占比、标题孤块数、表格拆分带表头率、FAQ 完整率、chunk 数/存储成本 | 碎片率/超长/表格破坏明显下降；chunk 数增幅与成本可接受 |
| C2 切分粒度网格 | 当前 800 字符/100 重叠 | `target_tokens` × overlap 网格（如 300/500/800 × 0/10%/15%） | 中文业务 golden v0/v1（长文/表格/FAQ/multi_gold/negation）Recall@10、nDCG@10、EvidenceRecall@10、full_recall@10；SciFact 回归门禁；成本 | 中文业务指标不升或 SciFact 回退超 CI 噪声则回退 |
| C3 父子块/相邻扩展 | 平铺 chunks + 当前 postprocess | child retrieval + parent/section 扩展 | EvidenceRecall@10/full_recall@10、多金标 nDCG、上下文 token 利用率、引用一致性 | 若仅增 token 不提证据覆盖则停用 |
| C4 标题/章节/Contextual 富化 | 仅正文 | 本文件 + 04 的 `search_text` | 标题/章节/Contextual 各自增益（与 04 T1–T4 对齐；同模型 v4，不换 embedding） | 单独消融，不能把 chunk 改动与 rerank/模型混为一项 |
| C5 生产重建/回滚 | 旧 collection | 新版本 collection + backfill + alias | PG/Milvus 数量/维度/抽样对账；重建耗时与限流重试；回滚后结果一致；生产目标 tgt 与评测一致 | 对账不通过/失败不可回滚则不上线 |
| C6 端到端接入 | 旧生产链路（dense top6） | 10 + 11 + 02/03/04/06 组合 | 生产 target 与沙盒差≤2pp；P95 达标；越权 0%；中文 golden 门禁；引用一致 | 允许按阶段开关，不要求一次性全开 |

**验收原则**：① 切分改造是上游基础，优先做单元/fixture + 中文长文/表格/FAQ 集验证，SciFact 只作回归门禁；② 任何重嵌必须用当前统一 `text-embedding-v4`（`prompt.md §3.1.1` 同模型；429 等待/退避、欠费停止，不换模型）；③ evidence gold 与 doc-level qrels 分开报告，不能拿旧切分派生的 evidence 直接下结论；④ 所有改动带版本/回滚开关。

## 5. 风险与边界

1. **SciFact 不代表生产切分**：SciFact 是短摘要（每篇 2–3 块），本文件指出的标题孤块/表格/FAQ/中文句界问题在 SciFact 上几乎测不出；必须在中文业务 golden set（长文/表格/FAQ/制度文档）验收，不能因为 SciFact 没退化就认为切分没风险。
2. **重解析/重嵌入成本与限流**：改 parser/chunker 会影响全部 chunk 与向量，需要 backfill 与双版本；按 `prompt.md §3.1.1` 禁止因 429/欠费换模型/静默覆盖；成本估算与分阶段开关见 [07](./07-生产检索与摄取链路改造及灰度迁移.md)/[09](./09-向量模型与延迟成本SLO治理.md)。
3. **表格/PDF 解析难度**：复杂跨页表、合并单元格、双栏扫描 PDF 需要版面/OCR/模型解析；首批先做可解释的文本/DOCX/Markdown 结构恢复，复杂版式放 P2，不要因此阻塞标题/表格基础修复。
4. **过度切分与上下文碎片化**：chunk 太大降低召回精度、太小丢上下文；建议按 token 网格 + parent/相邻扩展联合评估，不以单一 chunk_size 拍脑袋。
5. **引用/权限一致性**：chunk 重新编号会导致旧引用/旧评测不能直接复用；引用应基于 `(source_id, doc_id, chunk_hash/section)` 等稳定定位或版本化；owner/kb 过滤字段继续随每个 chunk 写入 Milvus/PG，不因切分改造放松权限。
6. **与查询改写/rerank 的耦合**：FAQ/表格 chunk 改造后，语义改写/路由与候选池收益可能变化；需按 [11](./11-检索召回端到端流程与工程落点改造.md) 的分阶段 A/B（单变量优先）确认，不把多项改动一次混跑归因。
