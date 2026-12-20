# 原始存档说明

> 本轮运行：`lctx-e2e-e2e261218` ｜ 最终口径生成：2026-12-17（文档审查修订后） ｜ 关联：[根 README](../README.md) ｜ [评测分析总览](../评测分析/00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md)

## COS 原始运行时记录（2026-12-20 全量快照）

- 原始记录目录：[COS 261218 端到端测试](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/)
- 说明 / 清单 / 校验：[README.md](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/README.md) · [manifest.json](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/manifest.json) · [SHA256SUMS](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/SHA256SUMS)
- 原始数据（43 个用例群完整消息 + 对应 RAG 表，共 16 个 gzip JSONL，清单见 README/manifest）：[`biz_messages.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/biz_messages.jsonl.gz)（41,384 条）· [`biz_conversations.jsonl.gz`](https://talqora-biz-1374053421.cos.ap-nanjing.myqcloud.com/评测/261218超长群消息记忆与上下文端到端测试/biz_conversations.jsonl.gz)（43 条）

## 文件清单

- `per-case-results.jsonl`：43 条用例完整逐题结果（问题、真实回复、规则 checks 明细、`qwen-plus` 四维与理由、分数、耗时、token、gap/L5/摘要/记忆审计字段、答题时 DB 水位/计数/记忆/死信、checkpoints、传给裁判的上下文来源摘要）。最终判分为历史范围非循环证据 + 完整 system prompt；`dbState` 已合并 `pre-doc-audit` 的答题时快照（排除恢复默认 worker 后回填 facts/问答增量）。
- `evaluation.json`：最终运行级指标（严格通过 39/43、90.7%、CI 78.4%–96.3%、平均分 0.9773）、模型全量清单、数据集规模、失败清单（4 条）、安全硬门禁（7/9）、裁判协议（final/firstPass/intermediate/finalSafe 说明）、证据链审计摘要与补充验证说明。
- `evidence-chain-audit.json`：逐题证据链审计——“历史埋点（biz.messages 实表核对）→摘要树历史节点/历史分块/滚动摘要/active 群记忆存储命中→L5 审计 counts 与按 prompt 预算重建的实际使用证据行→支持层结论”。
- `judge-contexts.json`：最终版传给 `qwen-plus` 的 Agent 答题时真实可见证据上下文（active 群记忆 + 滚动摘要 + 仅历史范围 seq<=N 的 L5 摘要树/历史原文/线程证据；排除答题后新索引的问答分块/回答本身与事后 facts）。`judge-cache.json`：最终版裁判原始返回缓存。
- `pre-doc-audit/`：文档审查前旧版存档（`per-case-results.jsonl`、`evaluation.json`、`judge-contexts.json`、`report.html`，当时严格 40/43）；旧版上下文误含答题后 Q/A 分块/回答本身，保留仅作对照，不作为最终结论。
- `db-export.json`：答题时 43 个隔离群的 biz 问答消息、rag 覆盖水位、摘要/记忆/分块/线程计数与死信快照（facts 答题时关闭）。
- `coverage-ready.json`：录制前 43 群历史覆盖/摘要水位快照（raw_index/threads/legacy 全部 ready 43/43，历史范围 summary_tree 200 active 节点）。
- `pipeline-fill.json`：并行补齐摘要树/原文分块耗时与逐群状态；`deadletters-before-repair.json`：测试提速 5000/tick 导致的 raw_index 参数上限与摘要树输出截断重试死信快照。
- `supplemental-memory-manage.json`：CTX-MT-16 自动记忆整理补充后端验证（独立 group 251，1,564 条历史一次产出 2 条 llm active 记忆，watermark 1564，不计入 43 条主指标）。
- `raw-e2e-results.json`：浏览器端逐场景起止时间、DOM 捕获、截图/录屏登记与耗时（43 条全部 reply=YES/error=NO，0 pageerror）。
- `prepared.json` / `prepare-evidence.json` / `scenarios.json`：43 群映射、真实 API 记忆夹具操作证据、冻结场景清单。
- `config-snapshot.json`：脱敏运行配置快照、worker E2E 覆盖项与数据集全文件 SHA256；`service-check.json`：rag-http/biz/web 健康检查。
- `report.html`：最终 39/43 真实结果数据渲染的可读报告页（供 `screenshots/00-report-*.png` 截图）。
- `logs/`：脱敏日志——`rag-worker-replies-e2e.log`（43 条应答审计与事件驱动流水线日志）、`rag-worker-prep.log`、`pipeline-fill.log`、`prepare.log`、`rag-worker-supplemental-memory.log`、`rag-http.log`、`biz.log`、`judge-firstpass-empty-context.log`（首轮 contexts=[] 30/43）、`judge-final-real-contexts.log`（中间版循环证据 40/43）、`judge-final-safe-contexts.log`（最终安全上下文 39/43）。
- `dataset-snapshot/`：数据集 manifest/README/CHANGELOG/fixtures/verify 脚本与 43 条 cases 快照。
- `SHA256SUMS`：本目录除自身外的全部文件校验和。

## 缺失/边界说明

- Pulsar broker 日志未纳入本存档；完整 worker/http/biz 日志仍在宿主机 `/tmp` 与业务仓 `logs/`，本目录仅保留脱敏副本。
- 未保存浏览器 cookie、agent token、`.env` 或任何 API Key；日志已正则脱敏（`sk-*`、Bearer、token=、x-agent-token）。
- 首轮 `contexts=[]` 仅留日志；中间版上下文/结果在 `pre-doc-audit/`；最终逐题结果以 `per-case-results.jsonl` 为准。
- 本轮媒体为 43 段 WebM + 135 张 PNG；WebM 原始无 ffprobe，时长以录制上下文墙钟时间登记（见 `../videos/video-metadata.json`）。
- 答题时 facts 通道关闭（`FACTS_TIMELINE_ENABLED=false`），收尾恢复默认 worker 后回填的 facts/问答增量已从最终上下文与答题时 dbState 排除；事件驱动的 `process_message_event` 在录制期间仍索引了新问答，判分/审计时以历史范围 seq<=N 隔离。
- 历史旧 4 场景尝试已移除/未用于本轮；本轮目录不含旧 run 的媒体或结果。
