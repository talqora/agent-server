# Run #13 / Run #14 运行时数据存档

> 存档时间：2026-12-16（UTC+8）
> 来源数据库：本机 `agent-server` PostgreSQL，schema `rag`（`rag.agent_eval_runs`、`rag.agent_eval_results`、`rag.agent_eval_datasets`）
> 结论：**运行数据还在**。Run #13（40 条）与 Run #14（300 条）的 run 记录、配置、指标、逐题问题、回答、检索上下文、裁判四维分/理由、case 快照、延迟与 token 统计都已完整落库，并已在存档时导出为文件。

## COS 原始运行时记录（2026-12-20 全字段重导出）

- 原始记录目录：[COS 261216](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/)
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/SHA256SUMS)
- 原始数据（全字段，含检索 chunk 正文、裁判、快照）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/eval_runs.jsonl.gz)（Run #13/#14，2 条）· [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261216/eval_results.jsonl.gz)（340 条）

## 1. 存档文件清单

| 文件 | 大小 | 内容 |
|---|---:|---|
| `run13-multihop-fixed-context.json` | ~401 KB | Run #13 完整档案：`archive_meta` + `run`（含 config/metrics/时间/状态）+ `dataset`（含 609 corpus rows / 40 case rows 统计与 manifest）+ `results`（40 条逐题完整结果，含回答/裁判理由/上下文/快照） |
| `run13-multihop-fixed-context-results.jsonl` | ~306 KB | Run #13 逐题结果 JSONL，一行一条（40 行），便于 grep / pandas / jq 分析 |
| `run14-beir-scifact.json` | ~4.0 MB | Run #14 完整档案：`run` + `dataset`（5,183 corpus rows / 300 case rows 统计）+ `results`（300 条逐题完整结果，含 10 条检索上下文、metrics、case_snapshot） |
| `run14-beir-scifact-results.jsonl` | ~3.2 MB | Run #14 逐题结果 JSONL，一行一条（300 行） |
| `runs-summary.json` | ~11 KB | 两个 Run 的摘要（run/status/时间/config/metrics/dataset 统计/结果条数/对应存档文件名） |
| `datasets/beir-scifact.*` | — | SciFact 评测集快照：`dataset.yaml`、`cases.jsonl`、`qrels.tsv`、`LICENSE-NOTICE.md` |
| `datasets/multihop-rag-fixed.*` | — | MultiHop fixed 评测集快照：`dataset.yaml`、`cases.jsonl`、`fixtures-instructions.txt`、`LICENSE-NOTICE.md` |
| `datasets/datasets-manifest.json` | ~3 KB | 两个数据集快照的来源、大小、SHA256；并记录未复制的 `corpus.jsonl` 原始路径、大小与 SHA256（约 7MB/个，仍在 `apps/rag-server/eval_datasets/...`） |
| `SHA256SUMS` | — | 本目录全部存档文件的 SHA256 校验表（不含自身） |

说明：`corpus.jsonl` 体积较大（beir-scifact 约 7.8 MB、multihop-rag-fixed 约 7.0 MB），未复制进 `archive/`，原始文件仍在 `apps/rag-server/eval_datasets/`；其大小和哈希见 `datasets/datasets-manifest.json`。上游原始下载包当前还在 `/tmp/scifact/scifact`、`/tmp/multihop-rag`，但 `/tmp` 不是永久存储，不作为长期存档依赖。

## 2. 当时运行记录核对（导出时数据库实查）

| Run | 数据集 | 状态 | 题数 / 完成 | trials | 创建时间 (UTC) | 完成时间 (UTC) | 逐题结果行数 |
|---|---|---|---:|---:|---|---|---:|
| #13 | MultiHop-RAG fixed-context sample (40) v1.0 | completed | 40 / 40 | 1 | 2026-12-16 02:55:11 | 2026-12-16 02:56:28 | 40 |
| #14 | BEIR SciFact v1.0 | completed | 300 / 300 | 1 | 2026-12-16 02:56:38 | 2026-12-16 03:02:17 | 300 |

数据集库内状态：

- `beir-scifact`（dataset_id=3）：`agent_eval_corpus` 5,183 行、`agent_eval_cases` 300 行，seed_hash=`b0c84dc33f04c699`
- `multihop-rag-fixed`（dataset_id=4）：`agent_eval_corpus` 609 行、`agent_eval_cases` 40 行，seed_hash=`13012d335e8177c0`

## 3. 关键字段说明

### 3.1 `run` 对象

- `id` / `dataset_id` / `dataset_name` / `dataset_version` / `target_type` / `target_agent_name`
- `status`：`completed`
- `trials` / `total_cases` / `completed_cases`
- `config`：创建 run 时的配置（task、topK、kValues、passK、concurrency、schemaVersion、datasetSeedHash）
- `metrics`：聚合指标完整 JSON（pass_rate、overall_score、CI95、判分维度/分类、检索 Recall/Hit/Precision/nDCG/MRR、延迟、token、模型名、judge_independent、judge_prompt_hash、dataset_seed_hash、retrieval_config、errors 等）
- `error_msg`、`created_at`、`started_at`、`finished_at`、`updated_at`

### 3.2 `results[]` 对象（逐题原始结果）

来自 `rag.agent_eval_results`，字段原样导出：

| 字段 | 说明 |
|---|---|
| `id` / `run_id` / `case_id` / `order_index` / `trial_index` | 结果主键/顺序/trial |
| `case_key` / `case_name` / `category` | 题号/名称/分类（grounding、unknown、retrieval） |
| `question` | 题目文本 |
| `answer` | 回答模型输出；Run #13 有完整中文回答，Run #14 为 retrieval 任务固定为空字符串 |
| `retrieved_contexts` | 上下文列表 JSON：Run #13 为题目 fixed-context（evidence fact + 元数据头）归一化结果；Run #14 为 top10 检索 chunk（含 doc_id、context_id、title、content、score、rank） |
| `deterministic_checks` | 规则 checks 结果（两 run 的 checks 均为空） |
| `judge_scores` | 裁判完整输出：`reason` + 四维 0/1 + model + judge_latency_ms + prompt/completion tokens；Run #14 为 `{"enabled": false}` |
| `metrics` | 逐题指标：检索原始指标（recall/precision/hit/ndcg/mrr/context_precision/context_recall）、延迟拆解、回答/裁判 token、error 标记、fixed/sandbox 标记等 |
| `case_snapshot` | 运行时的 case 完整快照（问题、expected_answer、history、checks、relevant_doc_ids、reference_contexts、retrieved_contexts、metadata 等），即使未来数据集被改动也可追溯当时输入 |
| `error_msg` / `created_at` | 错误与结果落库时间 |

## 4. 哪些还在、哪些不在

**仍在：**

- PostgreSQL 中 `rag.agent_eval_runs`（13、14）、`rag.agent_eval_results`（40、300）、`rag.agent_eval_cases`、`rag.agent_eval_corpus` 全量记录（截至导出时均可查询）；
- `eval_datasets/beir-scifact`、`eval_datasets/multihop-rag-fixed` 目录（manifest/cases/corpus/qrels/fixtures/license）；
- 上游原始下载包 `/tmp/scifact/scifact`、`/tmp/multihop-rag`（临时目录，可能随时被清理）；
- 管理端截图（上一级目录 `run14-scifact-overview.png`、`run14-scifact-detail.png`、`run13-multihop-detail.png`、`eval-runs-history.png`）与三篇分析文档。

**不在/未归档：**

- 运行当时的 `rag-worker` / `rag-http` 原始进程日志：`/tmp/rag-worker.log` 在 11:03:44 服务重启时被重新打开覆盖，目前只保留重启后的启动/统计日志，已不含 Run #13/#14 的执行日志；未伪造/未归档不存在的日志。权威运行时数据以数据库导出的本目录 JSON/JSONL 为准。
- `.env`、API key、cookie、数据库密码等没有导入任何存档文件（安全要求；本存档只包含公开数据集内容与模型评测输出）。

## 5. 校验与使用

```bash
cd archive
shasum -a 256 -c SHA256SUMS
# 查看摘要
python3 -m json.tool runs-summary.json | head -80
# 按题过滤，例如 Run #13 失败题
python3 - <<'PY'
import json
rows=[json.loads(l) for l in open('run13-multihop-fixed-context-results.jsonl', encoding='utf-8')]
print('total', len(rows), 'passed', sum(r['passed'] for r in rows))
for r in rows:
    if not r['passed']:
        print(r['case_key'], r['score'], r['judge_scores'].get('correctness'), r['judge_scores'].get('reason','')[:80])
PY
```

存档 JSON 中时间字段为数据库原始 ISO 字符串（UTC）；`archive_meta.exported_at_utc` 为导出时间。
