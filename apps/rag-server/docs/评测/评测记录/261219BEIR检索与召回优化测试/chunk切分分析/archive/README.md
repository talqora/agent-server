# chunk 切分分析 · 原始数据归档（COS）

> 所属分析：[../README.md](../README.md) ｜ 现状分析：[../01-数据库原始数据导出与chunk切分现状分析.md](../01-数据库原始数据导出与chunk切分现状分析.md) ｜ 优化方案：[../02-chunk切分优化方向与实验方案.md](../02-chunk切分优化方向与实验方案.md) ｜ 脚本：`../export_db_raw.py`、`../analyze_chunks.py`

**仓库只保留本 README；原始 DB 导出、派生 chunk 与统计文件已全部移到 COS 同名目录，不再入库。**

## COS 归档位置

- COS 归档前缀（目录列表不可匿名列举，直接按文件下载）：`https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/`
- 说明 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/README.md) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/SHA256SUMS) · [db_raw/SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/SHA256SUMS)
- DB 导出清单：[db_raw/export_manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/export_manifest.json) · 列定义：[db_raw/table_columns.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/table_columns.json)
- 机器可读统计：[derived/chunk_analysis_summary.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunk_analysis_summary.json) · 中文逐题回归：[derived/zh_retrieval_rank_changes_98_vs_99.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/zh_retrieval_rank_changes_98_vs_99.json)
- 派生 chunk 原文：[chunks.zh_v1.jsonl.gz](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v1.jsonl.gz)（1,467 块）· [chunks.zh_v2.jsonl.gz](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v2.jsonl.gz)（4,816 块）· [chunks.beir_v2.jsonl.gz](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.beir_v2.jsonl.gz)（5,746 块）

## 1. db_raw · PostgreSQL 原始导出（15 个数据文件 + manifest/列定义/alembic/SHA）

数据来源：本地 PostgreSQL `agent_server`（schema `rag`）；导出时间 `2026-12-20T17:07:30+08:00`；每行 `row_to_json(row)::text`（PostgreSQL 原始字段/类型，未二次加工）；大表 `.jsonl.gz` 为 gzip 压缩 JSONL。全部文件在 COS `archive/db_raw/` 下，链接见文件名。

| COS 文件 | 表 / 过滤 | 行数 | 大小 |
|---|---|---:|---:|
| [`agent_eval_datasets.jsonl`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_datasets.jsonl) | rag.agent_eval_datasets | 2 | 3.4 KB |
| [`agent_eval_cases.dataset_3.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_cases.dataset_3.jsonl.gz) | rag.agent_eval_cases dataset=3 | 300 | 59.5 KB |
| [`agent_eval_cases.dataset_9.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_cases.dataset_9.jsonl.gz) | rag.agent_eval_cases dataset=9 | 38 | 3.9 KB |
| [`agent_eval_corpus.dataset_3.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_corpus.dataset_3.jsonl.gz) | rag.agent_eval_corpus dataset=3 | 5183 | 2.68 MB |
| [`agent_eval_corpus.dataset_9.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_corpus.dataset_9.jsonl.gz) | rag.agent_eval_corpus dataset=9 | 155 | 499.3 KB |
| [`agent_eval_runs.dataset_3_9.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_runs.dataset_3_9.jsonl.gz) | rag.agent_eval_runs | 77 | 56.5 KB |
| [`agent_eval_results.dataset_3.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_results.dataset_3.jsonl.gz) | rag.agent_eval_results dataset=3 | 18900 | 90.10 MB |
| [`agent_eval_results.dataset_9.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/agent_eval_results.dataset_9.jsonl.gz) | rag.agent_eval_results dataset=9 | 532 | 1.86 MB |
| [`knowledge_bases.kb_37_38.jsonl`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/knowledge_bases.kb_37_38.jsonl) | rag.knowledge_bases | 2 | 0.5 KB |
| [`knowledge_base_documents.kb_37.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/knowledge_base_documents.kb_37.jsonl.gz) | rag.knowledge_base_documents kb=37 | 5183 | 317.6 KB |
| [`knowledge_base_chunks.kb_37.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/knowledge_base_chunks.kb_37.jsonl.gz) | rag.knowledge_base_chunks kb=37 | 12281 | 3.21 MB |
| [`knowledge_base_documents.kb_38.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/knowledge_base_documents.kb_38.jsonl.gz) | rag.knowledge_base_documents kb=38 | 5183 | 317.6 KB |
| [`knowledge_base_chunks.kb_38.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/knowledge_base_chunks.kb_38.jsonl.gz) | rag.knowledge_base_chunks kb=38 | 12281 | 3.72 MB |
| [`table_columns.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/table_columns.json) | schema 列定义快照 | — | 11.7 KB |
| [`rag.alembic_version.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/db_raw/rag.alembic_version.json) | rag.alembic_version | — | 0.0 KB |

补充：`db_raw/export_manifest.json`（6.0 KB）记录每个文件的表、过滤条件、行数、bytes、SHA256 与官方 run IDs；`db_raw/SHA256SUMS` 为 db_raw 内部校验表。

> `agent_eval_results.dataset_3.jsonl.gz`（90 MB）包含 dataset 3 全部 63 个历史/探索/官方/复跑 run（18,900 行）；本次官方 30 组 run 的 `run_id` 见 `export_manifest.json.official_run_ids`。`dataset_9` 含 14 个 run（532 行）。中文 v1/v2 chunks 在 sandbox 运行、未落 `knowledge_base_chunks`，其重建见 `derived/`。

## 2. derived · 基于 DB 原始导出的复现/分析产物

| COS 文件 | 说明 | 大小 |
|---|---|---:|
| [`chunk_analysis_summary.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunk_analysis_summary.json) | 全部统计：KB37/38、BEIR v1/v2、中文 v1/v2、重叠/边界/标题开销/类型/小 chunk/校验/检索回归分析 | 204.4 KB |
| [`chunks.beir_v2.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.beir_v2.jsonl.gz) | 当前代码 `splitter-v2` 在 BEIR dataset 3 corpus 的派生 chunk（5,746 个；官方 BEIR run 未启用 splitter-v2，仅用于优化评估对照） | 3.14 MB |
| [`chunks.zh_v1.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v1.jsonl.gz) | 当前代码 `splitter-v1`(800/100 chars, include_title=false) 在 dataset 9 corpus 重建的 1,467 个 chunk（#98 计数与 380/380 检索 context 精确匹配） | 610.7 KB |
| [`chunks.zh_v2.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/chunks.zh_v2.jsonl.gz) | 当前代码 `splitter-v2`(target500/max800/overlap50, title+section) 重建的 4,816 个 chunk（#99 计数与 380/380 检索 context 精确匹配） | 764.4 KB |
| [`zh_retrieval_rank_changes_98_vs_99.json`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261219BEIR检索与召回优化测试/chunk切分分析/archive/derived/zh_retrieval_rank_changes_98_vs_99.json) | #98(v1) vs #99(v2) 38 题逐题 gold 文档排名、top10 文档多样性/重复块、top10 chunk 长度、指标对比 | 131.4 KB |

## 3. 校验与复现

```bash
# 从 COS 下载 archive/ 全部文件到本地 archive/ 后校验（SHA256SUMS 覆盖 db_raw/、derived/、README.md）
shasum -a 256 -c SHA256SUMS --quiet && echo archive-ok
# 仅校验 db_raw
(cd db_raw && shasum -a 256 -c SHA256SUMS --quiet && echo db_raw-ok)
```

- 全部文件数：24（db_raw 17 + derived 5 + README + SHA256SUMS）；压缩后合计约 107.6 MB（db_raw 102.8 MB，derived 4.8 MB）。上传后已对每个 COS 对象做公网 GET + SHA256 与本地逐一比对（24/24 一致）。
- 复原/复跑：`../export_db_raw.py` 会重新导出到本地 `archive/db_raw/`（只读 DB）；`../analyze_chunks.py` 读取本地 `archive/db_raw/` 并生成 `archive/derived/`；**不要把 `archive/db_raw/`、`archive/derived/` 提交进仓库**。
- 分析结论与口径见 [../01-数据库原始数据导出与chunk切分现状分析.md](../01-数据库原始数据导出与chunk切分现状分析.md)、[../02-chunk切分优化方向与实验方案.md](../02-chunk切分优化方向与实验方案.md)。

