# 01 · 结构解析与 Chunk 切分改造（DocumentIR + splitter-v2）

> 所属评测：[261219BEIR检索与召回优化测试](../README.md) ｜ 总览：[00](./00-总览与前后效果对比.md) ｜ 对照优化方向：[10-chunk切分与文档解析结构改造](../../261219BEIR检索与召回测试基准/优化方向/10-chunk切分与文档解析结构改造.md) ｜ [04-标题富化](./04-标题路径与检索文本富化.md)
> 代码事实：`apps/rag-server/src/rag_server/modules/knowledge/parser.py`、`splitter.py`、`ingestion.py`、`db/models.py`、`alembic/versions/j1e4f8a2b3c5_knowledge_chunk_structure_fields.py`；单测 `tests/test_knowledge_optimizations.py`、`tests/test_splitter.py`、`tests/test_parser.py`

> **评测生效范围（必读，避免误读）**：本改动实现了 `DocumentIR` + `splitter-v2`，但 **BEIR 20 个官方 run 全部固定 `splitter-v1`（与旧基线 #29–#33 逐题可比、复用 v1 缓存/证据金标），没有任何 BEIR run 实际启用 splitter-v2**；BEIR #89/#97 等结果不能算作本改动收益。真正启用 v2 的只有中文 v0 #84–#86/#99–#103（38 题）；BEIR v2 目前只有离线派生统计（5,746 chunks，gold_evidence 862/863），尚未跑检索评测，需补做 E4。本改动目前在生产也默认关闭（`knowledge_chunker_version="splitter-v1"`）。另：`ingestion.py`/生产上传/COS/解析/状态机/backfill 未在官方 run 端到端执行；评测生产目标虽支持 v2 切分参数，但本轮 3 个生产 run 仍全部是 v1。完整覆盖矩阵见 [10-审计](./10-代码改动与实际评测覆盖审计.md)。

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（`[现状已有]`）**：用户上传文档到 `rag-http` → 对象存储 COS → `rag-worker` 的 `KnowledgeIngestion.ingest_document` 调 `parser.parse_to_text`（PDF 逐页拼文本/DOCX 提取段落/md 原文）→ 得到**一整段纯文本**（没有标题层级/表格/FAQ/代码块结构）→ `splitter.split_text` 按 800 字符/100 字符重叠递归切分（分隔符只有段落、换行、空格、单字符）→ 只把 chunk 正文送 embedding，写 PG `rag.knowledge_base_chunks`（`content/token_count/vector_id/doc_id`）与 Milvus。结果是标题会独立成 28 字符孤块、中文长段在 800 字符处硬切、表格跨块无表头、FAQ 拆散，且没有任何 `section_path/chunk_type/search_text` 元数据。

**改动后（`[改造]`/`[新增]`）**：摄取进程（`rag-http` 文本条目同步路径/`rag-worker` 文档异步路径）读取配置 `knowledge_chunker_version`：为 `splitter-v2` 时，`parser.parse_to_document` 先把文档解析为 `DocumentIR`（有序 `DocumentBlock`：heading/paragraph/list/table/code/quote/faq + 页码），`splitter.split_document` 按 heading 栈生成 `section_path`，按块类型特化（表格分组重复表头、FAQ 保 Q+A、代码原子化并重复围栏、段落按中英文句界合并并保留句级 overlap），**不产出只有标题的孤块**，并生成 `ChunkDraft`（`content` 展示正文、`search_text=标题+章节路径+正文`、`chunk_type/section_path/page_start/page_end/content_hash/chunker_version`）；`ingestion._write_source` 把这些元数据写 PG 新增列（迁移 `j1e4f8a2b3c5`，可空兼容旧数据），embedding 用 `search_text`，v2 集合同时写 Milvus `text` 字段供 BM25。默认 `knowledge_chunker_version="splitter-v1"` 保持旧 800/100 行为不变（本次 BEIR 官方 run 全部用 v1 保持可比；中文 v0 做了 v1/v2 BM25 对照）；`parse_to_text`/`split_text` 旧 API 与单测完全保留。

**效果**：单测 fixture 验证无标题孤块、中英文句界不被硬切、表格分块带表头、FAQ 成对、代码块完整；中文 v0 38 题的 BM25 实验里 v2 产出 4,816 chunks（v1 1,467），Hit@10 相同（97.37%）、nDCG 89.11% vs 91.88%（-2.77pp，p=0.227 不显著，需 dense/rerank 复测，不能定论）；BEIR 官方 run 用 v1 同切分，确保与基线 #29–#33 逐题可比。局限：扫描 PDF/复杂版面 OCR 与跨页表识别未做（P2）；v2 合并以 section 为边界，中文官方文档小节多导致 chunk 仍偏细（4,816 个，平均约 189 字符），需后续在 token 网格实验中调参。

## 1. 一页速览（先看结论）

| 项 | 内容 |
|---|---|
| 改了什么 | 新增 `DocumentIR/DocumentBlock/parse_to_document/text_to_blocks`；新增 `StructuredSplitOptions/ChunkDraft/estimate_tokens_precise/build_search_text/split_document/split_text_v2`；`ingestion.py` 接 v2 切分与元数据写入；PG 迁移加 10 列 |
| 改前痛点 | 纯文本解析、字符硬切、标题孤块、表格/FAQ 拆散、无结构元数据与版本、标题/章节无法进检索文本 |
| 改后效果 | fixture 硬断言全部满足；旧 `split_text` 行为与现有单测不变；BEIR v1 复现指标无变化；中文 v0 BM25 Hit@10 不变，nDCG 暂降（见边界） |
| 证据 | 单测 `test_document_ir_blocks_and_structural_chunks`、`test_chinese_sentence_boundary_and_search_text_dedupe`；`archive/run_83..86_report.json`；`245 passed` |
| 能说明 | 结构解析/切分逻辑正确、无标题孤块/表格表头/FAQ 保护可复现；v2 开关可灰度且旧路径兼容 |
| 不能说明 | 不代表中文业务检索已提升：充值后中文 v0 dense v2+标题 #99 显著低于 dense v1 #98（-10.31pp p=0.001），hybrid+doc1+rerank #103 回升到 95.14% 仍未超 dense v1 96.86%；OCR/复杂 PDF 版面未覆盖 |

## 2. 改动前的问题

| # | 问题 | 证据/代码事实 | 影响 |
|---:|---|---|---|
| 1 | 解析无结构 | `parser.py:35-57` 旧 `parse_to_text` 仅返回纯文本；PDF 逐页拼接、DOCX 仅段落、无 block 类型/页码/表格 | 下游无法按标题/章节/表格/FAQ 切分或富化 |
| 2 | 字符硬切/中文句界缺失 | 旧 `splitter.py` `DEFAULT_SEPARATORS=["\n\n","\n"," ",""]`、800/100 为字符 | 中文句中硬切、句义丢失 |
| 3 | 标题孤块/表格/FAQ 拆散 | 旧本地样例 28 字符标题块；无 block 类型识别 | 检索命中标题无正文、表格无表头、问答分离 |
| 4 | chunk 无结构元数据/版本 | 旧 `ingestion._write_source` 只写 `content/token_count/vector_id`；`db/models.py` 无 search_text/section/type 列 | 无法做标题/章节/相邻/父块/版本化与质量门禁 |
| 5 | 结构切分与嵌入文本耦合 | 旧 embedding 只吃正文，`splitter.py` 无 `build_search_text` | 标题/章节无法进检索文本（见 04） |

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart TD
  subgraph ING["rag-server 摄取（rag-http 文本条目 / rag-worker 文档）"]
    A1["上传/文本条目<br/>(bytes / content + title)"]
    A2["parser.parse_to_document (新增)<br/>bytes→DocumentIR(blocks+meta)"]
    A3["splitter.split_document (新增)<br/>DocumentIR→ChunkDraft[]<br/>content+search_text+section_path+chunk_type"]
    A4["ingestion._write_source (改造)<br/>按 search_text 调 embed"]
  end
  subgraph DEP["依赖/存储"]
    COS[("对象存储 COS/S3 原件")]
    PG[("PG rag.knowledge_base_chunks<br/>旧列 + search_text/title/section_path/<br/>chunk_type/page_start/page_end/content_hash/<br/>parser_version/chunker_version")]
    MV1[("Milvus knowledge_base_chunks (v1)<br/>vector+owner/kb/chunk")]
    MV2[("Milvus knowledge_base_chunks_v2<br/>vector + text + sparse(BM25)")]
    EMB["DashScope text-embedding-v4<br/>(缓存优先)"]
  end
  A1 --> COS
  COS --> A2
  A1 -->|"文本条目: text_to_blocks"| A3
  A2 --> A3
  A3 --> A4
  A4 --> EMB
  A4 --> PG
  A4 --> MV1
  A4 --> MV2
  A3 -->|"质量检查/单测 fixture"| Q["无标题孤块/句界/表格表头/FAQ 成对"]
```

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里 | 异常/重试 |
|---:|---|---|---|---|---|---|
| 1 | `rag-http`/`rag-worker` | `ingestion.ingest_document/ingest_item` | 文档 bytes/文本条目+标题 | 统一入口，判断 `knowledge_chunker_version` | 读 COS 原件/PG item | COS 读失败重试/失败置 failed；空文本抛错 |
| 2 | 同上（线程池） | `parser.parse_to_document` / `text_to_blocks` | bytes/filename/title | `DocumentIR(title, blocks, meta)` | 仅内存；meta 记 `parser_version=document-ir-v2` | PDF/DOCX 解析异常抛出；空文本 ValueError |
| 3 | 同上 | `splitter.split_document` | DocumentIR + `StructuredSplitOptions(target/max/overlap tokens, include_title/section)` | `list[ChunkDraft]`（按 heading 栈 section_path；表格重复表头/FAQ 保 Q+A/代码围栏/段落句界合并+句级 overlap；无标题孤块） | 仅内存 | 超长单句/单行硬切兜底；只有标题时产 1 个 `heading_only` 块供质量统计 |
| 4 | 同上 | `ingestion._write_source` | ChunkDraft 列表 | 按 `search_text` 调 `embed` 得分批向量；PG 行；Milvus 点 | PG `rag.knowledge_base_chunks`（旧列+10 新列）；Milvus v1/v2；SQLite 评测缓存 | embedding 数量不符抛错并 `_clear_source` 清场；429/欠费遵循 `prompt.md §3.1.1` |
| 5 | 迁移 | `alembic j1e4f8a2b3c5` | — | 新增 nullable 列 | PG schema rag | 迁移失败阻断启动；旧数据兼容（旧字段为空） |

### 3.2 数据落点表

| 产物 | 落点 | 说明 |
|---|---|---|
| 原文/解析结构 | COS 原件；DocumentIR 仅进程内存（不落库） | `parser_version` 写入 chunk 元数据；未做旁路审计表（边界） |
| chunk 展示正文 | PG `rag.knowledge_base_chunks.content` | 仍只用于展示/引用，不重复拼标题 |
| 检索文本 | PG `search_text` + Milvus v2 `text`（BM25 输入）；embedding 输入 | `search_text = title + "\n" + section_path + "\n" + content`（按开关） |
| 结构元数据 | PG `title/section_path/chunk_type/parent_chunk_id/page_start/page_end/content_hash/parser_version/chunker_version` | 新列 nullable；`content_hash` 用规范化文本 sha256 前 16 位 |
| 向量 | Milvus v1/v2 `vector`；评测 SQLite 缓存 | 1024d cosine；v2 额外 `sparse` 由 Milvus BM25 Function 从 `text` 自动生成 |
| 质量/测试 | 单测断言 + `archive/run_83..86_report.json` | v1 vs v2 chunk 数/指标；无独立质量门禁 CI 任务（待补） |

### 3.3 文件/函数与关键实现

- `parser.py`：`DocumentBlock`(L42)、`DocumentIR`(L56)、`parse_to_document`(L98)、`text_to_blocks`(L137)。Markdown 标题 `#` 层级、fenced code、pipe table（分隔行识别）、FAQ `Q:/A:`/`问：/答：`、list、quote、paragraph；PDF 按页保留 `page_start/page_end`；DOCX 沿用 XML 提取（含文本框、去 Fallback）+ 文本结构切分；`parse_to_text` 行为保持不变。
- `splitter.py`：`StructuredSplitOptions`(L109)、`ChunkDraft`(L122)、`estimate_tokens_precise`(L138：CJK*1+其他/4)、`build_search_text`(L148)、`split_document`(L324：heading 栈→section_path，table/faq/code 独立块，paragraph/list 跨 block 合并到 `target_tokens`，跨块句级 overlap≤`overlap_tokens`，超出 `max_tokens` 硬切兜底)、`split_text_v2`(L558)。旧 `split_text`(L31) 未改。
- `ingestion.py`：`_chunk_for_text`(L66) 与 `_chunk_for_document`(L134) 根据 `knowledge_chunker_version` 分派 v1/v2；`_write_source`(L295) 传 `search_text/title/section_path/chunk_type/page_start/page_end/content_hash/parser_version/chunker_version` 到 `repo.create_chunk` 并写 `KnowledgePoint.text`。
- `repository.create_chunk` 扩展 10 个可选参数；`db/models.py` `KnowledgeBaseChunk` 新增 10 列（L215 起）；迁移文件 `alembic/versions/j1e4f8a2b3c5_knowledge_chunk_structure_fields.py`。
- `settings.py`：`knowledge_chunker_version="splitter-v1"`、`knowledge_chunk_target_tokens=500`、`knowledge_chunk_max_tokens=800`、`knowledge_chunk_overlap_tokens=50`、`knowledge_parser_version="builtin-v1"`。
- 单测：`tests/test_knowledge_optimizations.py::test_document_ir_blocks_and_structural_chunks` / `test_chinese_sentence_boundary_and_search_text_dedupe`；旧 `tests/test_splitter.py`、`tests/test_parser.py` 回归通过。

## 4. 改动前后效果对比

| 验证 | 改动前 | 改动后 | 证据 |
|---|---|---|---|
| 切分结构 | 纯文本 recursion 800/100；标题孤块/表格无表头/FAQ 拆散 | DocumentIR block 结构 + 类型特化；fixture 断言全过 | 单测（245 passed） |
| 体积/数量（中文 v0，155 docs/91 万字符） | v1：1,467 chunks | v2：4,816 chunks（section 边界多、每块偏短） | `archive/run_83/84_report.json` `index_build.chunks` |
| 中文 v0 BM25（38 题） | v1 nDCG 91.88%、Hit 97.37%、MRR 90.79% | v2+title/section：nDCG 89.11%、Hit 97.37%、MRR 86.40%（p=0.227 不显著） | `archive/comparisons.json` `zh_bm25_v2_title vs zh_bm25_v1` |
| BEIR 官方 run | v1 12,281 chunks，基线 #30 0.7137 | 保持 v1 默认，复现 #72–#74 与 #29–#33 逐位一致 | `archive/run_72..74_report.json` |
| 中文 v0 dense | 未测（原阶段） | #99 dense v2+标题 86.55% vs #98 dense v1 96.86%（Δ-10.31pp p=0.001 显著）；v2 链路 hybrid/rerank 最高 95.14% | `archive/run_98/99/100/102/103_report.json`、`screenshots/13-zh-dense-hybrid-rerank.png` |
| 旧接口兼容 | `split_text` / `parse_to_text` | 行为与旧单测不变（`230` 原有单测全过） | `uv run pytest apps/rag-server/tests -q` |

## 5. 边界与未覆盖项

1. **BEIR 官方 run 未切换 v2**：为保持与旧基线/证据金标（由 v1 切分派生）逐题可比，BEIR 全部使用 `splitter-v1`；充值后已在中文 v0 上测 v2：dense v2+标题 #99（86.55%）显著低于 dense v1 #98（96.86%，-10.31pp p=0.001），沿 v2 链路 hybrid(#100 90.98%)→doc1(#102 91.92%)→rerank(#103 95.14%) 回升但未超 v1；v2 在长文/表格/FAQ 上的真实收益仍需按数据集调参复测。
2. **中文 v2 指标低于 v1（BM25 与 dense 均如此）**：BM25 #84 vs #83 -2.77pp（p=0.227 不显著）；dense #99 vs #98 -10.31pp（p=0.001 显著）；chunk 1,467→4,816（约 189 字/块）、标题/章节前缀重复、文本变长，38 题小样本；hybrid/doc1/rerank 可回升到 95.14%（未超 dense v1 96.86%）。需分离原因并网格调 `target_tokens`/`max_tokens`/标题策略；不得写成“v2 提升中文检索”或“v2 普遍无效”。
3. **PDF 版面/OCR/跨页表**：仍仅文本提取 + 页码，复杂版面/扫描件识别为 P2 未实现。
4. **质量门禁未接 CI**：仅有单测 fixture，尚无 chunk 长度分布/孤块率/表格表头率统计的独立报告与 CI 阻断。
5. **旧数据兼容**：新增 PG 列 nullable，旧 chunk 的 `search_text/title/section_path` 为空；历史 KB 若要使用标题/BM25 需离线 backfill + 重建 v2 集合（生产灰度方案见 07）。
