# 日志存档说明

- `rag-worker-replies-e2e.log`：录制阶段真实应答 worker 日志（含 43 条 `Agent 已回复` 审计字段与事件驱动流水线日志；API Key 已脱敏）。
- `rag-worker-prep.log` / `pipeline-fill.log` / `prepare.log`：准备阶段流水线与夹具日志。
- `rag-worker-supplemental-memory.log`：CTX-MT-16 自动记忆整理补充验证日志（group 251，watermark 0→1564，2 条 llm 记忆）。
- `judge-firstpass-empty-context.log`：首轮裁判 `contexts=[]` 30/43 对照日志。
- `judge-final-real-contexts.log`：中间版（含答题后 Q/A 分块等，40/43）对照日志；对应上下文/结果在 `../pre-doc-audit/`。
- `judge-final-safe-contexts.log`：最终版（仅历史范围 seq<=N 证据、排除事后 facts、完整 Agent system prompt）39/43 日志（最终口径）。
- `rag-http.log`、`biz.log`：末尾 5000 行副本（脱敏）；完整日志仍在宿主机 `/tmp` 与业务仓 `logs/`。
- Pulsar broker 日志未纳入本存档；不包含 `.env`、cookie 或任何密钥。
