# archive · 261217 群聊记忆与上下文优化复测原始存档

> 对应总览：[`../README.md`](../README.md)｜详细分析：[`../详细分析-记忆与上下文优化复测.md`](../详细分析-记忆与上下文优化复测.md)｜冻结方案：[`../00-测试方案与场景确认/测试方案与场景清单.md`](../00-测试方案与场景确认/测试方案与场景清单.md)
>
> Run：`ber-memctx-retest-qyjwe6`（tag `qyjwe6`）｜实验时间：2026-12-17T02:46:23.166Z → 2026-12-17T02:49:27.209Z（总时长 184s）｜视频位于 [`../videos/`](../videos/)。

## 1. 存档说明

- 全部聊天通过 Playwright 真实 UI 登录/输入/结构化 @/发送；群创建与 Agent 邀请使用上一轮同源 API 夹具；所有者记忆管理通过 owner 浏览器会话铸造的 agent JWT 调用真实 `http://localhost:3101/api` 接口；token 仅保存在测试进程内存，**不写入任何存档/日志**；
- 按用户要求**本轮录制 7 个 WebM 视频、不做任何截图**；`experiment-run.json` 中 `screenshotsEnabled=false`、`screenshots=[]`，本记录目录无新生成 png/jpg；
- 判分以 biz DB 真实消息、rag 新表（`agent_memories` / `agent_conversation_summaries` / `agent_memory_watermarks`）、入站事件、worker 结构化日志与真实 API 响应为准；DOM 观测器与 DB 0 mismatch；
- 存档不包含 API key、cookie、登录密码、bearer token、`.env` 或数据库密码。

## 2. 文件清单

| 文件 | 内容 |
|---|---|
| `experiment-run.json` | 优化复测原始记录：环境/复用用户/Agent/KB、7 个场景定义、群 184–190、所有者 API setup 响应（add/patch/列表）、`memoryListCheck`、M5 `consolidate` 轮询结果、9 条触发问题/回复/延迟/msgId、51+3 条普通消息、7 段视频信息、25 条断言、页面异常（0） |
| `evaluation.json` | 离线判分与基线对比：9 条规则 checks、人工口径、虚假承诺扫描、DB 场景真值核对（owner active/superseded/0 写入/跨群 0/llm 记忆）、worker 日志字段解析（current_question_included 等）、摘要/水位统计、observer/DB mismatch=0、与基线 `ber-memctx-qwrim9` 对比 |
| `manual-adjudication.json` | 逐条人工复核 + worker 可观测字段（current_question_included / history / knowledge / memory / summary / prompt_trimmed / tokens 等） |
| `config-snapshot.json` | 优化后 `rag-server` 模型与 30+ 上下文/记忆配置快照（不含密钥）：`deepseek-chat`（回答/摘要/整理）、`text-embedding-v4`、`qwen-plus` 仅配置未调用 |
| `c1-retrieval-replay.json` | C1-02 真实 query 的生产检索回放（`expand_context=True`）：`apisix-proxy-cache.txt#3`（默认 300 秒）rank1、`#0` rank2 等 |
| `db-export/biz-users-groups.json` | 4 用户、7 新群（184–190）、35 条成员关系、7 会话 |
| `db-export/biz-messages.jsonl` | 本轮 7 群全部 72 条消息（63 用户 + 9 bot，含 C1 完整 3,623 字符长消息） |
| `db-export/rag-agents-kbs.json` | Agent 39、KB 32、授权、1,468 chunks |
| `db-export/rag-inbound-events.jsonl` | 9 条入站事件（C1-02 payload 2000 字且末尾问题保留/含截断标记） |
| `db-export/rag-memories.json` | 本轮 4 条群记忆：id7 owner active；id8 owner superseded(owner_edit)→9；id9 owner active；id10 **llm** active（周报约定，source_server_msg_id/seq） |
| `db-export/rag-summaries.json` | 3 条摘要：group_185/186/187（watermark 6/7/10，prompt_version v1） |
| `db-export/rag-watermarks.json` | 5 条记忆整理水位：group_184=4、185=18、186=19、187=22、190=3 |
| `db-export/schema-check.json` | 本轮 `rag` schema 表清单（证明新表已创建） |
| `db-export/summary.json` | 归档汇总（biz 72 消息、9 事件、4 记忆、3 摘要、5 水位、48 条相关日志、7 视频） |
| `logs/experiment-retest.log` | Playwright 脚本完整输出（登录、群创建、记忆 API 断言、逐条消息、回复、视频落盘） |
| `logs/relevant-worker-lines.log` | 本轮相关 worker 日志摘录（过滤 `group_184..190`/`group=184..190`/任务 run_id）：48 行，含 9 条 `Agent 已回复`、3 条 `摘要任务完成`、5 条 `记忆整理完成`、0 条 `Agent 应答失败` |
| `logs/rag-worker.log`、`logs/rag-http.log`、`logs/ourchat-biz.log` | 服务完整会话日志拷贝（包含此前运行记录，**不是仅本轮**；本轮证据见 `relevant-worker-lines.log` 与时间范围 02:46–02:49Z） |
| `SHA256SUMS` | `archive/` 内文件与 `../videos/*`、`../videos/video-metadata.json` 的 SHA256 |

视频（位于 `../videos/`，另有 `../videos/SHA256SUMS` 与 `video-metadata.json`）：

| 视频 | 时长（Chromium 解码校验） | 大小 | 内容 |
|---|---:|---:|---|
| `01-C1-长当前消息尾部问题.webm` | 16.08s | 1,320,664 B | C1 长消息答 300 秒 |
| `02-C2-字符预算溢出丢当前问题.webm` | 30.60s | 3,155,780 B | C2 预算溢出答 3 次 |
| `03-M1-所有者记忆跨窗口召回.webm` | 29.80s | 1,924,938 B | M1 owner 记忆跨窗召回 |
| `04-M2-所有者更正覆盖跨窗口.webm` | 35.36s | 2,300,439 B | M2 更正覆盖 |
| `05-M3-群消息请记住非确定性.webm` | 9.68s | 480,192 B | M3 非确定性/不承诺 |
| `06-M4-跨群隔离.webm` | 9.56s | 474,281 B | M4 跨群隔离 |
| `07-M5-LLM后台整理与所有者触发.webm` | 16.36s | 821,284 B | M5 LLM 整理+召回 |

## 3. 缺失/未采集项说明

- **未调用 LLM 裁判**：`qwen-plus` 仅配置未调用，因此无 judge 分/理由/token；
- **Embedding token/费用未单独统计**：在线 query embedding 9 次 + C1 回放 1 次；KB 向量沿用既有数据；回答/摘要/整理 chat tokens 已从 worker 日志采集并写入 README；
- **未记录组装后完整 prompt 原文**：结构化日志已记录各块 kept/dropped/字符/current_question_included/prompt_trimmed/tokens；C1 辅以检索回放与 DB 证据；
- **完整服务日志覆盖会话期**，可能含更早运行；本轮精准证据以 `relevant-worker-lines.log`、DB 导出、`evaluate_retest.py` 输出为准；
- 视频 7 个均通过 Chromium 解码校验；无截图。

## 4. 校验

```bash
cd /Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文优化复测/archive && shasum -a 256 -c SHA256SUMS
cd ../videos && shasum -a 256 -c SHA256SUMS
```
