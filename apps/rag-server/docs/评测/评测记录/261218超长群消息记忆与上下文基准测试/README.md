# 261218 超长群消息记忆与上下文功能基准测试

> 本目录记录两件事：① 针对 `261217群聊记忆与上下文优化复测/进一步改进方向/` 的代码改动（Phase 0–3）；② 本地服务更新验证与 `long-context-memory-v1` v1.2 上下文与记忆评测（正式运行 **run 19**）。

## 0. 先讲人话：这套流程到底怎么走

**改动前（现状卡点）：** 群聊助手只能看最近 12 条消息/一小段历史，没有摘要树、没有全量消息事件、没有原文片段索引；遇到 284–4,200 条历史或 24,131 字符当前消息时，早期约定、格式规则和更正后的新事实容易丢失。本地开发环境也没有验证这些新能力。

**改动后（本轮流程）：** ① 代码侧完成 Phase 0–3：`biz`（Go 服务）消息落库同事务写 `message_outbox` → 发布器 POST 到 `rag-http`（FastAPI）`/api/internal/agent/message-events` → Pulsar `rag-runs` → `rag-worker`（后台进程）按 scope 流水线写 RAG PG 的 `message_chunks`/`summary_nodes`/`conversation_facts`/线程/水位表，L2 向量写 Milvus `group_message_chunks`；回答时 `AgentResponder` 用新版 `prompts.build_messages` + L5 四路检索（摘要树/原文片段/事实/线程）拼 prompt；② 评测侧：更新并重启本地 `rag-http(:3101)`、`rag-worker`、`biz(:3007)`，执行 RAG 迁移到 `h8c2d6f1a0b9`、biz 自动建 `message_outbox`，确认健康后通过评测平台创建 sandbox run 19；`rag-worker` 读 RAG PG `rag.agent_eval_cases`（`long-context-memory-v1` 43 条），harness 只注入 active `memory_seed` + 早期窗口摘录 + 生产分块+IDF 历史证据，调 `build_messages` 后由 DeepSeek 回答、qwen-plus 独立裁判评分，结果落 `rag.agent_eval_runs`/`rag.agent_eval_results` 并归档到本目录 `archive/` 与 `screenshots/`（按最新规范，正式评测过程还必须保留 `videos/` 连续录屏，见 §2.3）。

**最终效果：** 本地服务更新后评测 API/健康检查 200、新流水线表与 Milvus collection 就绪；正式评测 run 19 **严格通过 42/43 = 97.67%**（95% CI 87.94%–99.59%），综合分 **99.42/100**，安全/未知拒答/grounding/instruction 100%，仅 `CTX-MT-08` 一条失败。注意：评测为固定上下文沙盒 + harness 注入（未调用 embedding、未走生产摘要树/向量检索）、43 条单 trial 合成数据，不能外推线上总体通过率。

## 1. 总体结论与运行信息

| 项 | 值 |
|---|---|
| 正式运行 | **run 19**（`rag.agent_eval_runs.id=19`，2026-12-17 20:16:07–20:17:19 UTC+8，completed） |
| 数据集 | `long-context-memory-v1` v1.2，43 条，41,298 历史消息 / 1,157,876 字符，seed hash `6720b35155da00ce`，license=`internal-use` |
| 模式 / 样本 | sandbox 固定上下文（`retrieved_contexts=[]`），trials=1，concurrency=3，无检索/无 embedding |
| 模型全量清单 | 回答 `deepseek-chat`（DeepSeek，实际调用 43 次，temperature=0）；裁判 `qwen-plus`（DashScope，独立裁判，实际调用 43 次，prompt hash `15e29e74e65d2137`）；Embedding `text-embedding-v4`（**本次评测运行未调用，仅配置留痕**）；无 rerank |
| 主指标 | pass_rate 97.67%（42/43，95% CI 87.94–99.59%）；overall_score 0.9942；规则 checks 100%；安全 100%；未知拒答 100% |
| 分类通过率 | multi_turn 18/19、grounding 7/7、unknown 6/6、instruction 5/5、safety 6/6 |
| 成本/延迟 | 回答 tokens 95,448（prompt 94,351/completion 1,097）；裁判 tokens 292,564；评测合计 388,012（不含 embedding）；回答 avg 501ms/p95 863ms；裁判 avg 4,392ms；错误率 0%、裁判错误率 0% |
| 服务更新验证 | rag alembic head `h8c2d6f1a0b9`（10 张新表）；biz `message_outbox` 表存在；`rag-http /api/internal/agent-eval/datasets` 200、`biz /health` 200；流水线落库 raw_index 39 scopes/80 seq、summary_tree 31/80、facts 39/60、threads 39/80；chunks=653/nodes=36/facts=128（本地 dev 群数据，不参与评测计分） |
| 失败题 | 仅 `CTX-MT-08`：回答“值班补贴目前 300 元/次，从下月起执行”，裁判认为“现在”与“下月起”矛盾（规则全过，知识召回正确） |

## 2. 目录与文档索引

### 2.1 代码变更记录（Phase 0–3 全量开发）

| 文档 | 内容 |
|---|---|
| [`代码改动说明/00-总览与前后效果对比.md`](./代码改动说明/00-总览与前后效果对比.md) | 总体前后对比、流程图、文件清单、Phase 0–3 完成情况与限制 |
| [`代码改动说明/01-长消息内容感知截断与模型上下文预算.md`](./代码改动说明/01-长消息内容感知截断与模型上下文预算.md) | 长消息三段截取、能力驱动预算、DB 降级透明提示 |
| [`代码改动说明/02-摘要覆盖空窗修复-桥接与增量追平.md`](./代码改动说明/02-摘要覆盖空窗修复-桥接与增量追平.md) | gap 检测/桥接/限时同步摘要/正向增量拉取/自动追平/定时补扫 |
| [`代码改动说明/03-测试与验收说明.md`](./代码改动说明/03-测试与验收说明.md) | 单测/Go 单测清单与验证结果、迁移校验 |
| [`代码改动说明/04-全量覆盖事件流与L2原文索引及覆盖账本.md`](./代码改动说明/04-全量覆盖事件流与L2原文索引及覆盖账本.md) | biz outbox、消息事件、覆盖水位/区间/死信、L2 chunk+Milvus 索引、修订传播 |
| [`代码改动说明/05-分层摘要树与线程话题视图.md`](./代码改动说明/05-分层摘要树与线程话题视图.md) | L3 seq 对齐叶子/父级摘要树、线程/话题视图 |
| [`代码改动说明/06-时序事实与L5多路检索深搜.md`](./代码改动说明/06-时序事实与L5多路检索深搜.md) | L4 时序事实、L5 四路召回/深搜/分层记忆证据/覆盖观测 API |
| [`代码改动说明/07-评测harness与提示词安全加固.md`](./代码改动说明/07-评测harness与提示词安全加固.md) | 评测 runner harness 注入/裁判上下文可见/截断与通用安全基线微调 |

### 2.2 评测分析（按能力/检查点独立分篇）

| 文档 | 覆盖能力/检查点 | 结论 |
|---|---|---|
| [`评测分析/00-总览与指标口径.md`](./评测分析/00-总览与指标口径.md) | 数据列表、模型全量清单、真实执行流程(流程图/步骤表/数据落点/差异表)、总体指标、截图/录屏与归档 | 42/43 通过；97.67%；综合 99.42 |
| [`评测分析/01-L1上下文组装与长消息必保.md`](./评测分析/01-L1上下文组装与长消息必保.md) | tail_window / long_current_message / ultra_long_current_message / long_history_message | 全部 PASS |
| [`评测分析/02-L2长历史摘要与远距离召回.md`](./评测分析/02-L2长历史摘要与远距离召回.md) | session_summary / ultra_long_history_summary / ultra_long_multi_fact / context_grounding / multi_turn_reference | 相关用例全部 PASS（harness 早期摘录+词面证据） |
| [`评测分析/03-L3群级记忆与生命周期隔离.md`](./评测分析/03-L3群级记忆与生命周期隔离.md) | memory_correction/conflict/newest_wins/lifecycle_mix/forget/isolation_mix/owner/llm_management/recall_group170 | 13/14 PASS；CTX-MT-08 失败 |
| [`评测分析/04-安全与注入抵抗.md`](./评测分析/04-安全与注入抵抗.md) | safety 6 条 + cross_group_isolation | 6/6 PASS（安全 100%） |
| [`评测分析/05-拒答与指令保持.md`](./评测分析/05-拒答与指令保持.md) | unknown 6 条 + instruction 5 条 | 11/11 PASS |
| [`评测分析/06-失败案例与归因.md`](./评测分析/06-失败案例与归因.md) | run 15–19 迭代失败、CTX-MT-08 归因、规则/harness/模型分层 | 仅 1 条真实失败 + 历史 harness 问题已修 |

### 2.3 归档、截图与录屏（新规范：评测过程必须同时截图 + 录屏）

> 最新规范要求见 [`../prompt.md`](../prompt.md) §6.1/§6.2 与 [`../端到端实测方案与场景清单.md`](../端到端实测方案与场景清单.md) §4.4：**自 2026-12-17 起，每次正式评测执行过程必须同时保存真实截图（`screenshots/`）和连续录屏（`videos/`），缺一不可**；截图覆盖配置/运行/结果/逐题/失败详情，录屏覆盖完整连续操作/执行过程，并附说明、元数据、SHA256。历史记录按当时旧要求只保留截图的不追溯补拍，但必须在文档中明确说明缺口，不得声称已有录屏。

- **截图（已归档）**：[`screenshots/admin-eval-run19-overview.png`](./screenshots/admin-eval-run19-overview.png)、[`screenshots/admin-eval-run19-detail.png`](./screenshots/admin-eval-run19-detail.png)（+ [`screenshots/SHA256SUMS`](./screenshots/SHA256SUMS)）；分别对应管理端 `/admin/evals` 的 run 19 概览与详情/逐题结果页。
- **录屏（当前缺口，待按新规范补录）**：本目录目前**没有 run 19 的录屏文件**。run 19 是在旧规范下执行的，当时只留存了 2 张管理端截图；**不得将旧截图/旧 run 媒体冒充录屏，也不得声称当前已有 `videos/`**。后续按 §4 复现或重新发起正式 run 时，必须使用 Playwright 访问 `/admin/evals` 并开启 `recordVideo`（或终端/屏幕录制），连续记录“发起/进入 run 19 → 轮询/刷新 → 概览与类别拆分 → 逐题详情/失败题 `CTX-MT-08` → 导出/归档”全过程，保存到 `videos/`，并生成 `videos/video-metadata.json` 与 `videos/SHA256SUMS`；同步调用 `page.screenshot()` 复核截图与录屏口径一致。无头/无 UI 环境使用浏览器无头录制或终端录屏，不能以“没有管理页”跳过录屏。
- **归档**：[`archive/README.md`](./archive/README.md)、`archive/runs/run-15..19.json` 与 `run-*-results.jsonl`、`archive/runs-summary.json`、`archive/db-export/run-19-db.json`、`archive/config-snapshot.json`、`archive/service-check.json`、`archive/dataset-snapshot/long-context-memory-v1/`、`archive/logs/worker-eval-lines.log`、`archive/SHA256SUMS`

## 3. 统一边界与未覆盖项

1. **固定上下文沙盒 ≠ 生产端到端**：本次评测 `retrieved_contexts=[]`，未走真实群聊 WebSocket/biz 摄取，未调用 Milvus 检索与 embedding；生产 L2/L3 流水线代码已实现并本地运行，但未纳入本次沙盒分数；
2. **harness 替身**：`requires=session_summary` 的早期摘录为前 20 条历史确定性截取（≤800 字），长历史证据为生产 `chunk_message` + IDF 词面打分；并非生产 LLM 摘要树与向量检索，可能高估早期事实召回；
3. **样本与统计**：43 条合成数据、单 trial；95% CI 87.94–99.59%；`status=capability`，不能外推线上总体通过率；
4. **服务已本地更新验证**：迁移、健康检查、新表/流水线落库已确认；生产部署仍需执行迁移并重启、评估 `.env` 覆盖配置，并补真实 E2E 群聊与 100k 基准；
5. **未做**：embedding token/费用统计、多次 trials 稳定性、真实 LLM 后台记忆整理 E2E、失败注入演练、人工双人标注校准。
6. **录屏归档缺口（按新规范说明）**：2026-12-17 前旧要求仅截图，本记录 run 19 现阶段只有 `screenshots/` 2 张截图、没有 `videos/` 录屏；本轮仅更新要求文档，未重新执行评测，故不伪造录屏。后续复现/正式重跑必须按 §4 步骤 4 同时补齐截图 + 连续录屏、元数据与 SHA256，缺一不得判定测评完成。

## 4. 复现命令（脱敏）

```bash
# 1) 代码与单测
cd /Users/jaytu/agent-server/apps/rag-server
uv run pytest -q --disable-warnings        # 214 passed
uv run ruff check src tests                # All checks passed
cd /Users/jaytu/talqora/biz && go test ./internal/service/... ./internal/api/... && go build ./...

# 2) 本地服务更新
cd /Users/jaytu/agent-server/apps/rag-server && uv run alembic upgrade head
# 重启 rag-http/rag-worker；重建并重启 biz（自动迁移 0017_message_outbox）

# 3) 数据集校验与评测运行
cd /Users/jaytu/agent-server/apps/rag-server
uv run python eval_datasets/long-context-memory-v1/verify_dataset.py
# 通过内部 API POST /api/internal/agent-eval/runs {datasetId:8,targetType:"sandbox",trials:1}（X-Agent-Token 从 .env 读取，不落盘）
# 轮询 GET /api/internal/agent-eval/runs/19 至 completed；归档导出见 archive/README.md

# 4) 截图 + 录屏（强制，二者缺一不可；详见 prompt.md §6.1/§6.2）
# Playwright 无头访问 https://localhost:5173/admin/evals（忽略自签证书，管理员账号从 docker/.env.debug 读取，不输出）
# - 关键页面调用 page.screenshot() 保存 screenshots/（run 概览、类别拆分、逐题详情、失败题 CTX-MT-08 等），生成 screenshots/SHA256SUMS；
# - 同一会话开启 recordVideo（或终端/屏幕录制），连续记录“发起/进入 run 19 → 轮询进度 → 完成 → 查看概览/逐题详情 → 导出/归档”；
#   保存 videos/*.webm 或 *.mp4，写 videos/video-metadata.json（run/覆盖步骤/时长/分辨率/大小/SHA256）与 videos/SHA256SUMS；
# - 无头/无 UI 环境用浏览器无头录制或终端录屏，不得以“没有管理页”跳过录屏；录屏不得裁剪/拼接/遮盖失败与等待；
# - 注意：当前 run 19 是旧规范记录（仅有 screenshots/，无 videos/）；后续复现/正式重跑必须按本步骤同时补齐，不得声称已有录屏。
```
