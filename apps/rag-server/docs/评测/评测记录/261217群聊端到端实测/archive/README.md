# 261217 群聊端到端实测 · 运行时数据存档

> 存档时间：2026-12-16（UTC）
> 实验：`backend-expert-group-chat-e2e-v1`（runId=`be-pq5s3p`，最终有效运行；此前两次失败尝试仅用于修复测试工装，不纳入结果）
> 数据来源数据库：本机 `agent-server` PostgreSQL（schema `rag`）、`our-chat` PostgreSQL（schema `public`）；截图与日志来自本机真实运行。

## 1. 存档文件清单

| 路径 | 说明 |
|---|---|
| `experiment-run.json` | Playwright 运行元数据：4 个用户、群、Agent、两个知识库、Agent 要求原文、51 条场景记录（噪声/对话/触发/限流）、脚本断言、截图清单 |
| `group-messages.jsonl` | 群 `group_156` 全部 80 条消息（人类 51 条 + Agent 29 条），含 id/seq/senderId/senderRole/内容/mentions/extra/clientMsgId/时间戳 |
| `scenarios-results.jsonl` | 51 条场景与消息精确配对结果（按 `clientMsgId=agent-reply-<serverMsgId>-<botId>` 配对）：触发消息 id/seq/内容、回复 id/seq/内容、客户端毫秒延迟、DB 秒级延迟、规则 checks、安全/越权判定 |
| `evaluation-summary.json` | 汇总：计数、分类确定性通过率、限流验证、延迟统计、token 用量、知识库文档/分片/事件统计 |
| `manual-adjudication.json` | 对 grounding/instruction/unknown/multi_turn/safety/越权/限流场景的人工复核结论与原因 |
| `retrieval-replay.jsonl` | 离线检索回放（生产 `KnowledgeRetriever.retrieve_for_agent`，topK=6）：29 条有回复触发消息的 query、top6 分片（chunk_id/来源标题/分数/摘要）、gold 命中与排名。**仅用于归因，不是用户流程的一部分** |
| `retrieval-replay-summary.json` | 离线回放聚合：grounding Hit@6=16/16、Top1=16/16、MRR=1.0；multi_turn Hit@6=2/2（rank 3/4）等 |
| `db-export/rag-summary.json` | rag 侧导出：Agent 行、所有者本地用户、知识库、授权 grants、机密条目、分片/事件统计 |
| `db-export/knowledge-base-documents.jsonl` | 主知识库 155 篇文档元数据（文件名、大小、状态、chunk_count、COS object_key 前缀、时间） |
| `db-export/documents-chunk-check.json` | 逐文档 `chunk_count` 与 `knowledge_base_chunks` 实际分片数核对 |
| `db-export/inbound-events.jsonl` | 群 `group_156` 的 30 条 `group_mention` 入站事件（payload 含触发原文、senderId、botUserIds、serverMsgId、seq、状态与 processed_at） |
| `db-export/biz-summary.json` | biz 侧：实验用户（含 ai_enabled）、agent_accounts、群与成员、所有者 `token_usage_daily` |
| `logs/experiment-run.log` | Playwright 脚本标准输出（阶段与逐场景日志） |
| `logs/rag-http.log` / `logs/rag-worker.log` | 实验结束时复制的服务日志（已做基础脱敏：`sk-...`/Bearer 替换；`rag-worker.log` 含 `Agent 应答限流命中` 警告，可检索） |
| `logs/rag-http-pre.log` / `logs/rag-worker-pre.log` | 实验开始前的服务日志快照（对照日志增长） |
| `screenshots/` | 12 张真实界面截图：`01-kb-created` → `12-final-chat`（知识库上传/ready、Agent 编辑与授权、群成员邀请、噪声不触发、长对话、限流验证） |
| `datasets/backend-expert-zh-docs-v1/` | 本次数据集快照：`dataset.yaml`、`corpus.jsonl`、`cases.jsonl`、`README.md`、`CHANGELOG.md`、`LICENSE-NOTICE.md`、`provenance/zh-docs-fetch.json`、`provenance/licenses/*`（155 篇 documents 原文仍在 `apps/rag-server/eval_datasets/backend-expert-zh-docs-v1/documents/`，逐篇哈希见 provenance） |
| `dataset-manifest.json` | 数据集快照文件大小与 SHA256 |
| `SHA256SUMS` | 本存档目录全部文件（不含自身）SHA256 校验表 |

## 2. 核心口径与核对方式

- **消息配对**：严格使用 bot 回复消息 `clientMsgId=agent-reply-<触发消息 serverMsgId>-<botUserId>` 反查触发消息（`group-messages.jsonl` 的 `clientMsgId` 字段），不做时间邻近兜底。限流突发的第 4 条 `RL-4` 在 DB 中确无对应回复；worker 日志有且仅有 1 条 `Agent 应答限流命中,跳过 agent=37 group=156 bot=10846`。
- **确定性 checks**：用 `cases.jsonl` 的 `checks` DSL 对 bot 回复原文求值；结果为规则口径，不等同于人工质量判定（例如 G03 因箭头顺序表述未命中词表被规则误判，见 `manual-adjudication.json`）。
- **延迟**：`replyLatencyMsClient` 为报告人页面观察到的“点击发送→新 bot 消息进入 DOM”毫秒差（MutationObserver 事件时间，n=27；2 条限流突发回复因脚本突发阶段事件切片映射不精确而留空，未伪造）；`replyLatencyMsDb` 为消息表秒级时间戳差，n=29（仅作佐证）。
- **Token**：`biz-summary.json` / `evaluation-summary.json` 的 `token_usage_daily_owner` 是 Agent 所有者（全新用户 10842）当日由 `LlmClient` 计费钩子上报的全部 token 日聚合：包含 155 篇文档摄取 embedding（1,468 chunks，worker 以 `billing_local_user_id=owner` 上报）、29 次群聊回答 chat 调用（prompt+completion）、29 次群聊 query embedding 以及 1 条机密文本条目 embedding。**该表只按日聚合 prompt/completion，无法直接拆分 chat 与 embedding 各自占比**；`completion_tokens=1,958` 只来自 29 次 chat 回复（平均 ≈67.5/次）；`cost=0.496688` 为 biz 记账值（计价规则未在本实验核验）。离线检索回放以 `BILLING_ENABLED=false` 运行，未计入该行。不能把该数字理解为仅 chat 成本或零成本。
- **离线检索回放**：使用 `uv run` 运行 `knowledge.retriever.KnowledgeRetriever.retrieve_for_agent(agent_id=37, owner_user_id=113, query, top_k=6)`（`BILLING_ENABLED=false`），query 取自 `inbound-events.jsonl` 中 `server_msg_id == 触发消息 id` 的 `payload.content`。它不写数据库、不发送消息、不参与用户流程，仅用于区分检索/生成归因；其结果不代表线上实时检索调用。
- **没有存档的内容**：无 API key、cookie、密码、数据库连接串；`.env` 未复制；Playwright 运行期间的 WebSocket 原始帧未抓取（仅保留 DOM 观测事件时间与 DB 落库消息）；两次被中止的失败尝试（`/tmp/backend-expert-zh-exp*`）未纳入结果。

## 3. 复现与校验

```bash
cd 'apps/rag-server/docs/评测/评测记录/261217群聊端到端实测/archive'
shasum -a 256 -c SHA256SUMS

# 关键核对
python3 - <<'PY'
import json
s=json.load(open('evaluation-summary.json'))
print(s['counts']['noiseFalseTriggers'], s['counts']['expectedReplyTriggers(non-burst)'], s['counts']['gotReplies(non-burst)'])
print(s['rateLimit'])
print(s['latencyMsClient'])
print(s['tokensOwner']['prompt_tokens'], s['tokensOwner']['completion_tokens'])
PY
grep -c 'Agent 应答限流命中' logs/rag-worker.log
```

重跑实验（需 web:5173 / biz:3007 / gateway:8090 / rag-http:3101 / rag-worker 已启动）：

```bash
cd talqora
EXPERIMENT_OUT_DIR=/tmp/backend-expert-zh-exp-new \
  node web/e2e/22-backend-expert-group-experiment.mjs
cd ../agent-server/apps/rag-server
uv run python tools/fetch_backend_expert_zh_docs.py \
  --out-dir eval_datasets/backend-expert-zh-docs-v1 --cache-dir /tmp/zh_docs_repos --upload-only
```

导出与离线回放脚本当前保存在 `/tmp/export_zh_experiment_archive.py` 与 `/tmp/replay_retrieval.py`（临时路径），核心字段与算法已在本 README 写明；如需长期脚本化可迁入 `tools/`。
