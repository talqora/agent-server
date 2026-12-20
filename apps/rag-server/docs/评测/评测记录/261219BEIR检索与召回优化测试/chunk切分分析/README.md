# 261219 · chunk 切分专项分析

> 所属评测：[../README.md](../README.md) ｜ 评测总览：[../评测分析/00-总览与指标口径.md](../评测分析/00-总览与指标口径.md) ｜ 原始数据索引：[archive/README.md](./archive/README.md) ｜ 现状分析：[01-数据库原始数据导出与chunk切分现状分析.md](./01-数据库原始数据导出与chunk切分现状分析.md) ｜ 优化方案：[02-chunk切分优化方向与实验方案.md](./02-chunk切分优化方向与实验方案.md)
>
> 结论一句话：**BEIR 官方全部仍是 `splitter-v1`；中文 `#99` 真正启用了 `splitter-v2`，碎片化 + title/section 重复注入 + overlap 失效叠加，使 dense nDCG@10 从 96.86% 降到 86.55%（-10.31pp，p=0.001），但 Hit@10 仍 100%——问题主要是排序被同文档碎片挤占，而不是召回不到文档。**

> **评测业务逻辑与实际生效配置（必读 / 更正）**：本次是 retrieval-only 检索评测（无生成/裁判/LLM 改写）；**BEIR 20 个官方 run（含生产 #77/#78/#97）全部使用 `splitter-v1`（800/100 字符，12,281 chunks）**，`index_version=v2`（#78/#97）只是 Milvus schema/BM25，不等于 `splitter-v2`。因此 **BEIR #89 78.65% / #97 78.27% 等结果是在旧切分上取得的，不能算作 chunk 切分优化收益**；`splitter-v2` 仅在中文 v0 `#84–#86/#99–#103` 启用（38 题；#99 dense 显著低于 v1），BEIR 上只做过离线派生统计（5,746 chunks）没有检索评测。原方案固定 BEIR v1 是为与 #29–#33 同切分/同 `gold_evidence`/复用缓存可比，但缺少 BEIR v2 实验臂是本轮测试设计缺口；补测见 [02 E4](./02-chunk切分优化方向与实验方案.md)。

## 0. 本次分析做了什么

1. **导出原始评测数据**：从本地 PostgreSQL `agent_server`（schema `rag`）导出 dataset 3（BEIR SciFact）、dataset 9（zh-business-golden-v0）的 datasets/cases/corpus/runs/results，以及评测租户知识库 KB37/KB38 的 documents/chunks。共 15 个数据文件，压缩 102.8 MB；原始文件在 COS 同名目录，仓库只保留 [archive/README.md](./archive/README.md) 索引。
2. **精确重建并分析 chunk**：用 DB corpus + 当前代码重建 BEIR/中文 chunk，结果与 `#98/#99` 报告计数、380/380 条检索上下文内容逐字一致，从而把“切分实现做了什么”与“评测指标发生了什么”对上。
3. **给出诊断与优化方案**：[01](./01-数据库原始数据导出与chunk切分现状分析.md) 给出现状、指标口径、根因链与风险优先级；[02](./02-chunk切分优化方向与实验方案.md) 给出 P0/P1/P2 改造、控制变量实验矩阵（E1–E8）与验收门禁。

## 1. 核心结论

| # | 结论 | 关键证据 |
|---:|---|---|
| 1 | **BEIR 的“v2”不是 splitter-v2** | 官方 BEIR 全部 `splitter-v1`；KB37/KB38 均 12,281 块且 content 12,281/12,281 完全相同；KB38 只是 Milvus `index_version=v2`（BM25 sparse schema）+ `search_text=title+"\n"+content`。目前代码 `splitter-v2` 的 BEIR 派生结果 5,746 块仅用于评估对照，尚未做官方质量结论 |
| 2 | **中文 `#99` 是真正的 v2，且明显碎片化** | 155 篇文档：1,467→4,816 块（3.28×）；平均 content 653.3→188.8 字、估算 token 314.6→92.9；每文档平均 9.46→31.07 块（max 36→122）；`<50` 字块 6→882（18.3%），min 7→1 字 |
| 3 | **调大 `target/max` 治不了碎片化** | v2 从 `target=500/max=800` 调到 `1000/1600`：块数仅 4,816→4,761（-1.1%），平均 content 188.8→199.2 字；瓶颈在 `(section_path, chunk_type)` 强制 flush 与结构块不合并，而非目标块大小 |
| 4 | **title/section 重复注入抬高索引成本** | v2 每块额外平均 64.87 字 = search_text 的 36.8%（p50 34.0%、p95 76.2%；1,223/4,816=25.4% 块 >50%）；仅 title 占 24.3%，section 再占 12.5pp；23.5% section_path 含 `{#anchor}`；实际索引 tokens 418,270→552,087（+32.0%），embed 时间 58.3s→158.9s（2.73×） |
| 5 | **v2 overlap 几乎失效，且 top10 无文档去重** | v2 相邻对有重叠仅 224/4,661=4.81%（中文 v1 67.30%，BEIR v1 100%）；58.10% 相邻对无重叠且前块不以句末标点结尾（v1 17.76%）。`#99` 未开 doc cap，top10 平均不同文档 3.42→2.16，单文档最多块数均值 6.11→7.71 |
| 6 | **#98→#99 是排序退化而非召回退化** | nDCG@10 96.86%→86.55%（-10.31pp，p=0.001）；Hit@1 94.74%→65.79%；MRR 96.14%→81.67%；但 Hit@10/Recall@10 均保持 100%，零命中 0→0。11/38 题 gold 从 rank1 掉到 rank2/5，0 题升到 rank1 |

## 2. 关键数字速览

**切分侧（中文 v1 vs v2）**

| 指标 | v1（`#98` 配置） | v2（`#99` 配置） | 变化 |
|---|---:|---:|---:|
| chunks / 文档 | 1,467 / 155 | 4,816 / 155 | 3.28× |
| content 均长（字）/ 估算 token | 653.3 / 314.6 | 188.8 / 92.9 | -71% / -70% |
| chunks/doc 均值 / max | 9.46 / 36 | 31.07 / 122 | 3.28× |
| `<50 字` / `<20 字` 块 | 6 / 2 | 882（18.3%）/ 235（4.9%） | 碎片化 |
| search_text 额外开销均值 | 0 | 64.87 字 / 36.8% | 1,223 块 >50% |
| 实际索引 embedding tokens（均/块） | 418,270（285.1） | 552,087（114.6） | +32.0% |
| 相邻对有 overlap 比例 | 67.30% | 4.81% | 几乎失效 |
| 无 overlap 且前块非句末比例 | 17.76% | 58.10% | 跨块断句风险大增 |
| 重复 content_hash 组 / 块 | 2 / 5 | 78 / 262 | 重复小块增多 |

**检索侧（中文 `#98` vs `#99`，同一 38 题 / 同一 embedding 模型 / 同一 dense 参数）**

| 指标 | #98 dense v1 | #99 dense v2 | 变化 |
|---|---:|---:|---:|
| nDCG@10 | 96.86% | 86.55% | **-10.31pp（p=0.001）** |
| Hit@1 / Hit@3 / Hit@10 | 94.74% / 97.37% / 100% | 65.79% / 97.37% / 100% | Hit@1 -28.95pp |
| MRR | 96.14% | 81.67% | -14.47pp |
| Recall@1 / Recall@10 | 92.11% / 100% | 64.47% / 100% | Recall@1 -27.64pp |
| top10 平均不同文档数 | 3.42 | 2.16 | -37% |
| top10 单文档最多块数均值 | 6.11 | 7.71 | 个别 9 块/10 槽 |
| top10 平均块长（字） | 679.1 | 224.2 | -67% |
| top10 中 `<50 字` 块占比 | 0% | 14.7% | 碎片进入 top10 |

> 关键限制：`#99` 相对 `#98` 同时改变了切分粒度、overlap、title+section 注入与 top10 多块占比，**-10.31pp 不能直接归因给单一因素**；需按 [02](./02-chunk切分优化方向与实验方案.md) 的 E1（同块 search_text 消融）/ E3（检索阶段文档去重）/ E2（新组装参数）拆分贡献。

## 3. 文档与数据导航

| 路径 | 内容 |
|---|---|
| [01-数据库原始数据导出与chunk切分现状分析.md](./01-数据库原始数据导出与chunk切分现状分析.md) | 导出范围与校验、指标口径、切分链路与官方 run 映射、BEIR KB37/38 与 v2 派生、中文 v1/v2 结构与根因、`#98 vs #99` 退化证据与归因边界、问题优先级 |
| [02-chunk切分优化方向与实验方案.md](./02-chunk切分优化方向与实验方案.md) | 验收目标、P0/P1/P2 改造方案与代码清单、E1–E8 控制变量实验矩阵、风险/回退/下一步 |
| [archive/README.md](./archive/README.md) | 本地数据索引：COS 目录、全部文件链接/大小/行数、校验命令（仓库不放原始数据） |
| [chunk_analysis_summary.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunk_analysis_summary.json)（COS） | 全部统计与逐题 rank 变化汇总（机器可读） |
| [zh_retrieval_rank_changes_98_vs_99.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/zh_retrieval_rank_changes_98_vs_99.json)（COS） | 38 题逐题 gold 排名、top10 文档分布、多块占比、指标变化 |
| `export_db_raw.py` / `analyze_chunks.py` | 原始导出与派生/统计脚本（均留在仓库，只读 DB；输出目录 `archive/db_raw`、`archive/derived` 不入库） |

## 4. 复现与校验

```bash
# A. 如本地没有原始导出：从 COS 下载 archive/ 全部文件到本地 archive/（文件清单与链接见 archive/README.md）
# B. 或重新从 DB 导出 + 重建（输出写入本地 archive/，不要提交）
cd /Users/jaytu/agent-server
uv run python "apps/rag-server/docs/评测/评测记录/261219BEIR检索与召回优化测试/chunk切分分析/export_db_raw.py"
uv run python "apps/rag-server/docs/评测/评测记录/261219BEIR检索与召回优化测试/chunk切分分析/analyze_chunks.py"
# C. 下载/导出后校验（SHA256SUMS 在 COS archive/ 根目录）
cd "apps/rag-server/docs/评测/评测记录/261219BEIR检索与召回优化测试/chunk切分分析/archive"
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
```

- **COS 归档**：`https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/`（24 个文件，压缩后约 107.6 MB；上传后已逐文件公网 GET + SHA256 校验 24/24 一致）。
- **仓库内**：`chunk切分分析/archive/` 只保留 [README.md](./archive/README.md)；`db_raw/`（17 个文件：15 个导出/schema 文件 + `export_manifest.json` + `SHA256SUMS`）与 `derived/`（5 个文件）均在 COS。
- **已完成的正确性校验**：
  - 重建计数：中文 v1 1,467 == `#98.metrics.index_build.chunks`；v2 4,816 == `#99.metrics.index_build.chunks`；BEIR v1 重建与 DB KB37 content 12,281/12,281 一致。
  - 重建内容：`#98/#99` 全部 `38×10=380` 条 `retrievedContexts` 的 `(doc_id, chunk_index, content)` 与派生 chunk 380/380 精确一致。

## 5. 结论边界

- **中文 chunk 是派生数据**：中文 v0 全部在 `sandbox_baseline` 进程内建块，未写 PG `knowledge_base_chunks`；DB 原表中的 chunks 只有 BEIR 的 KB37/KB38。中文派生 chunk 已用计数 + 380/380 检索上下文内容校验，可用于分析，但不是数据库原始行。
- **因果拆分未完成**：当前是“代码机制 + 强相关统计 + 同批对照”的证据链；精确贡献占比需 E1/E2/E3 控制变量实验确认。
- **样本与外部效度**：中文 v0 只有 38 题，单题权重约 2.63pp；BEIR v2 尚未做质量评测，BEIR 结论不能由中文外推，也不能反向否定 BEIR v2。
- **未改生产默认**：`knowledge_chunker_version` 默认仍为 `splitter-v1`；任何实验参数都应在开关后验证，不直接改默认、不混用 embedding 模型。
- **概念不要混淆**：Milvus `index_version=v2`（schema/BM25）≠ `chunker_version=splitter-v2`；当前生产 KB38/官方 BEIR run 仍是 `splitter-v1`。
