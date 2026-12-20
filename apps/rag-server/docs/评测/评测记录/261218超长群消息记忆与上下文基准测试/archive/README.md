# 261218 评测归档说明

> 评测运行：正式结果 **run 19**（`rag.agent_eval_runs.id=19`）；另保留迭代过程 run 15–18 原始存档，供复核 harness/提示词修改前后差异。
> 数据集：`long-context-memory-v1` v1.2（seed hash `6720b35155da00ce`，43 条，internal-use 合成数据）
> 模型：回答 `deepseek-chat`（DeepSeek 配置名，实际调用）；裁判 `qwen-plus`（独立裁判，实际调用）；embedding `text-embedding-v4`（本次固定上下文沙盒评测**未调用**，仅配置留痕）。

## COS 原始运行时记录（2026-12-20 全字段重导出）

- 原始记录目录：[COS 261218 基准测试](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/)
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/SHA256SUMS)
- 原始数据（全字段）：[`eval_runs.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/eval_runs.jsonl.gz)（Run 15–19，5 条）· [`eval_results.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文基准测试/eval_results.jsonl.gz)（215 条）

## 文件清单

| 路径 | 内容 |
|---|---|
| `runs/run-15..19.json` | 每个 run 的完整 API 导出（run 配置、metrics、43 条逐题结果：问题、回答、规则 checks、裁判四维/理由、上下文、case 快照） |
| `runs/run-15..19-results.jsonl` | 每个 run 43 条逐题结果 JSONL |
| `runs-summary.json` | 5 个 run 的指标、模型、token、延迟、类别汇总索引；`final_run_id=19` |
| `db-export/run-19-db.json` | 从 RAG PG `rag.agent_eval_runs` / `rag.agent_eval_results` 直查的 run 19 配置、metrics 与 43 条结果摘要（核对 API 与 DB 一致） |
| `dataset-snapshot/long-context-memory-v1/` | 数据集快照（manifest/cases/fixtures/README/CHANGELOG/verify_dataset.py）及 `SHA256SUMS` |
| `config-snapshot.json` | 脱敏运行配置：模型清单/端点/参数、harness 规则、prompt 预算、服务迁移与开关 |
| `logs/worker-eval-lines.log` | `rag-worker` 日志中与 run 15–19 评测调度/完成相关的行（仅摘录；完整 worker 日志在 `/tmp/rag-worker.log`，重启会被覆盖） |
| `service-check.json` | 本地服务更新后的健康检查结果与新流水线落库快照（2026-12-17 20:18） |
| `SHA256SUMS` | 本 archive 目录文件校验和（不含本文件自身） |

## Run 迭代说明（透明记录）

| Run | 时间 (UTC+8) | pass_rate | overall | 说明 |
|---:|---|---:|---:|---|
| 15 | 20:08:38–20:09:52 | 0.5581 | 0.8378 | 首轮：发现评测 harness 未把注入的 `memory_seed`/历史证据作为裁判参考资料，导致 faithfulness 误判（非模型问题） |
| 16 | 20:10:37–20:11:48 | 0.9302 | 0.9622 | 修复 harness 上下文对裁判可见；instruction 类因早期格式/英文规则未进 harness 摘要失败 |
| 17 | 20:12:38–20:13:54 | 0.9302 | 0.9797 | 增加 harness 早期窗口摘录（requires=session_summary）；仍有 GR-05/UN-04/IN-03 文案问题 |
| 18 | 20:14:22–20:15:36 | 0.9535 | 0.9913 | 加强安全基线（拒重复述注入词、禁复述旧值、明确无法保存记忆）；SF-03 表述被裁判判为歧义 |
| **19** | **20:16:07–20:17:19** | **0.9767** | **0.9942** | **正式结果**：42/43 通过，规则 checks 100%，安全/未知拒答/grounding/instruction 100%；唯一失败 CTX-MT-08（裁判认为“从下月起执行”与“现在”矛盾） |

## 缺失与边界说明

- 未保存 LLM 原始 HTTP 请求/响应体；仅保留评测平台落库的 answer、tokens、latency、裁判四维与理由；
- embedding token/费用未统计（本次评测轮次未调用 embedding）；回答/裁判费用未换算成货币；
- `/tmp/rag-worker.log` 为本地运行日志，重启/清理可能覆盖，已摘录评测相关行；
- 无 API key、cookie、`.env` 原文、数据库密码写入任何归档文件。
