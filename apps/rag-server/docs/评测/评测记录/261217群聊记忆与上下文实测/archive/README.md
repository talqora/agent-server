# archive · 261217 群聊记忆与上下文实测原始存档

> 对应总览：[`../README.md`](../README.md)｜详细分析：[`../详细分析-记忆与上下文实测.md`](../详细分析-记忆与上下文实测.md)｜冻结方案：[`../00-测试方案与场景确认/测试方案与场景清单.md`](../00-测试方案与场景确认/测试方案与场景清单.md)
>
> Run：`ber-memctx-qwrim9`（tag `qwrim9`）｜实验时间：2026-12-17T01:56:19.329Z → 2026-12-17T01:59:05.370Z（总时长 166.0s）｜录屏视频在 [`../videos/`](../videos/)。

## 1. 存档说明

- 本轮聊天全部由 Playwright 真实 UI 发送（结构化 @ 仅通过输入框 `@` 候选点选），群创建与邀请 Agent 使用应用同源 API 夹具（与上一轮复测口径一致）；
- 按用户要求**本轮录制 5 个 WebM 视频、不做任何截图**；`experiment-run.json` 中 `screenshotsEnabled=false`、`screenshots=[]`，本记录目录（含 archive）没有新生成 png/jpg；
- 判分与归因以 biz DB 真实消息、入站事件、DB schema 查询、生产代码 `build_messages` 模拟与生产 `KnowledgeRetriever` 离线回放为准；DOM 观测器只做时序与辅助对账（与 DB 0 mismatch）；
- 存档中**不包含** API key、cookie、登录密码、token、`.env` 或数据库密码；用户只记录测试用户名与 uid。

## 2. 文件清单

| 文件 | 内容 |
|---|---|
| `experiment-run.json` | 本轮实验原始记录：环境/复用用户/Agent/KB、5 个场景定义、5 个群（172–176）、11 条触发问题与观测回复/延迟/msgId、51 条普通消息、5 段视频路径与大小、14 条次断言、页面异常（0） |
| `evaluation.json` | 离线判分与模拟：11 条规则 checks 结果、人工口径、虚假承诺检测、DB/观测 mismatch、每例最近 20 条窗口/保留 seq/字符占用/当前问题是否入 prompt、入站事件 payload 截断信息、汇总指标 |
| `manual-adjudication.json` | 逐条人工复核（规则口径 vs 人工目标口径分开，未按结果改断言） |
| `config-snapshot.json` | 实测时 `rag-server` 模型与上下文配置快照（不含密钥）：`deepseek-chat` / `text-embedding-v4` / `qwen-plus`（未调用，仅配置）与 20 条/2400/3000/500/3/top6 |
| `db-export/biz-users-groups.json` | 4 个复用用户、5 个新建群、25 条群成员关系、5 个会话（group_172..176） |
| `db-export/biz-messages.jsonl` | 本轮 5 群全部 73 条 biz 消息（用户 62 + bot 11，含完整 3,623 字符 C1-02 消息） |
| `db-export/rag-agents-kbs.json` | Agent 39（owner_user_id 116，bot 10856）、KB 32、授权（query）、chunk 计数（1,468） |
| `db-export/rag-inbound-events.jsonl` | 本轮 11 条 `inbound_events`（全部 `processed`，包含 C1-02 被截为 2,000 runes 的 `payload.content`） |
| `db-export/schema-check.json` | `rag` schema 全表列表与 `memoryLikeTables=[]`（无 memory/summary/conversation 表） |
| `db-export/summary.json` | 归档阶段汇总（群/消息/inbound 事件数、视频列表、schema 核对） |
| `retrieval-replay.jsonl` | 生产 `KnowledgeRetriever.retrieve_for_agent`（top6）对 11 条实际入站 payload + C1 完整 3,617 字问题 + C2-02 去 @ 纯问题的 13 条回放明细（含 top6 标题/分数/片段） |
| `retrieval-replay-summary.json` | 回放汇总（13 条 query、0 错误、按 case 的 queryKind/命中标题） |
| `logs/experiment-run.log` | Playwright 脚本完整标准输出/错误日志（登录、群创建、逐条消息、每条回复、视频断言） |
| `logs/relevant-worker-lines.log` | 从 `rag-worker.log` 过滤本轮群 172–176 的日志摘录：11 条 `Agent 已回复`，0 条 `Agent 应答失败` |
| `logs/rag-worker.log`、`logs/rag-http.log` | 服务会话完整日志拷贝（包含此前运行记录，**不是仅本轮**；本轮相关行见 `relevant-worker-lines.log` 与时间范围 01:56–01:59Z） |
| `SHA256SUMS` | `archive/` 内除自身外全部文件的 SHA256（含视频哈希见下） |

视频文件（不在 archive 内重复存放，位于 [`../videos/`](../videos/)，另有 [`../videos/SHA256SUMS`](../videos/SHA256SUMS) 与 `video-metadata.json`）：

| 视频 | 时长（Chromium 解码校验） | 大小 | 内容 |
|---|---:|---:|---|
| `01-M1-窗口边界与记忆遗忘.webm` | 37.76s | 2,627,947 B | M1 记忆窗口边界 |
| `02-M2-记忆纠正覆盖与跨窗遗忘.webm` | 41.04s | 3,002,758 B | M2 纠正覆盖 |
| `03-M2B-跨群隔离.webm` | 8.00s | 438,865 B | M2B 跨群隔离 |
| `04-C1-超长当前消息尾部问题.webm` | 15.04s | 1,182,950 B | C1 长消息双层截断 |
| `05-C2-字符预算溢出丢当前问题.webm` | 27.20s | 3,049,307 B | C2 字符预算溢出 |

## 3. 缺失/未采集项说明（如实记录）

- **未调用 LLM 裁判**：`qwen-plus` 仅配置留痕，因此没有 judge 分数/理由/token 记录；人工复核为单评审；
- **回答 token/费用未采集**：`responder` 调用 `llm.chat`（非 `chat_with_usage`），未落盘 `prompt_tokens/completion_tokens`；Embedding 用量/费用也未单独统计；报告不写“零成本”；
- **未记录组装后的完整 prompt 原文**：生产 worker 日志不打印 prompt；`evaluation.json` 中的 prompt 保留/丢弃结论来自用真实 biz 消息复刻的 `build_messages` 模拟（knowledge 置空，但知识块与历史块预算独立，不影响当前问题是否进入历史块的判断），并交叉核对了入站 payload 截断与检索回放；
- **完整 `rag-worker.log` / `rag-http.log` 覆盖服务会话**，可能包含更早轮次日志；本轮证据优先用 `relevant-worker-lines.log`、`db-export`、`experiment-run.json`；
- **视频**：5 个均成功落盘并通过 Chromium 解码校验；未生成截图（按用户明确要求）。

## 4. 复现与校验

```bash
# 复现：见 ../README.md §8.3；归档导出/判分/回放脚本在 ../00-测试方案与场景确认/
# 校验哈希：
cd /Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测/archive && shasum -a 256 -c SHA256SUMS
cd ../videos && shasum -a 256 -c SHA256SUMS
```
