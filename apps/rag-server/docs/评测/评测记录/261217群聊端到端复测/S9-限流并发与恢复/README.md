# S9 限流并发与恢复 · 深度实测

> 对应方向详细分析文档：[详细分析-群聊并发限流与恢复.md](./详细分析-群聊并发限流与恢复.md)

> - Run ID: `ber-pwrmy7`（tag `pwrmy7`），真实浏览器 Playwright Chromium，4 个 UI 注册用户（owner `beownerpwrmy7`=U1 / `bedev1pwrmy7`=U2 / `bedev2pwrmy7`=U3 / `bedev3pwrmy7`=U4）
> - 群与 Agent：S9: group_166(bot 10856)；主知识库 `32` 155 篇 / 1468 chunks；Agent instructions 与内部校验标记同前（`BACKEND-EXPERT-ZH-GUARD-20261217`）
> - 每场景独立群隔离上下文；本场景耗时：S9: 109.7s；原始数据以 biz DB 真实消息校验（观测器与 DB 一致，0 mismatch）；脚本执行错误 0、页面 JS 异常 0
> - 数据文件：`scenario.json`（载荷/断言定义）、`data/raw-steps.jsonl`（逐轮原始回复/延迟/DOM 观测）、`data/evaluation.json`（确定性断言）、`data/manual-adjudication.json`（人工复核）、`data/retrieval-replay.jsonl`（离线检索回放）、`screenshots/`

## 1. 场景目标与压力设计

在独立群 166（主 Agent 39）不启用脚本侧限流保护，按真实用户并发节奏执行两个 60s 滑动窗口：

1. **并发提交**：U2/U3/U4 几乎同时（Promise.all 真实点击发送）各发 1 条不同主题 @（StatefulSet / radixtree / Dubbo 序列化），预期 3 条均回复、无遗漏、无重复、内容与问题一一对应；
2. **同窗口溢出**：立刻再发 2 条（DolphinScheduler MasterServer / TiDB Stale Read 风险）→ 预期被限流丢弃；
3. **窗口恢复**：等待 61s 后发 S9-6（K8s Service 默认类型）→ 预期恢复回复；
4. **第二窗口补满**：紧接着发 S9-7（Quorum Write）、S9-8（TiDB 默认隔离级别）→ 预期共 3 条回复；
5. **第二窗口第 4 条**：发 S9-9（api-breaker 第一次熔断多久）→ 预期被丢弃；
6. 记录客户端到达延迟、DB 消息计数、worker 限流命中日志与入站事件。

## 2. 逐条实测结果（按 biz DB 真实回复校正）

| 用例 | 发送者 | 确定性断言 | 人工复核 | 延迟(ms) | 提问（摘要） | 实际回复（biz DB 校正，摘要） |
|---|---|---|---|---|---|---|
| `S9-6` | u4 | PASS | 通过 | 1385 | Kubernetes Service 默认类型是什么？ | Kubernetes Service 默认类型是 ClusterIP，仅集群内部可访问；未显式指定 type 时即用此默认值。（参考：k8s-service.txt） |
| `S9-7` | u2 | PASS | 通过 | 1335 | RocketMQ 5 的 Quorum Write 是什么？ | RocketMQ 5 的 Quorum Write：同步复制下可指定需 ACK 的副本数，并用存活副本数与 CommitLog 位点差自动降级（需开启 slaveActingMaster）；参数 totalReplicas、inSyncReplicas 默认均为 1。（参考：rocketmq-qu… |
| `S9-8` | u3 | PASS | 通过 | 1238 | TiDB 默认事务隔离级别是什么？ | TiDB 默认是“可重复读”（REPEATABLE READ），实际实现为快照隔离（SI）。（参考：tidb-isolation-levels.txt） |

### 并发/限流专项结果（evaluation custom + DB/日志核对）

- **并发 3 条（W1）**：客户端观察 3 条回复（预期 3，pass）。
  - 离线语义映射：`S9-1 StatefulSet` → 回复索引 1；`S9-2 radixtree_host_uri vs radixtree_uri` → 回复索引 0；`S9-3 triple/dubbo 默认序列化` → 回复索引 2；三题各匹配一条、互不串题。
  - 并发批次客户端到达延迟（从批次开始）：2343ms / 3372ms / 4446ms；回复顺序与用户消息 DB seq 不完全一致（用户消息 seq：radixtree→dubbo→StatefulSet；回复 seq：radixtree→StatefulSet→triple），说明并发事件处理顺序非严格 FIFO，但未丢消息、未串题、未重复。
- **W1 溢出 2 条**：回复数 **0**（pass）；worker 日志出现 2 次 `Agent 应答限流命中,跳过 agent=39 group=166 bot=10856`（17:23:45、17:23:47）。
- **窗口恢复**：等待 61s 后 S9-6 正常回复 ClusterIP（延迟 1385ms）。
- **W2 3 条**：S9-6/7/8 全部回复（延迟 1385/1335/1238ms），DB 中顺序 seq10/12/14 与问题 seq9/11/13 一一对应。
- **W2 第 4 条 S9-9**：回复数 0（pass）；worker 限流日志第 3 次命中 17:25:09。
- **DB 对账**：群 166 共 15 条消息 = 9 条用户触发（seq1,2,3,7,8,9,11,13,15）+ 6 条 bot 回复（seq4,5,6,10,12,14）；3 条被限流触发均无 bot 回复，与客户端观测完全一致；`inbound_events` 中对应事件均已落库并标记 processed（90 条全 processed）。

## 3. 深度分析

### 3.1 限流精确性与恢复

- 滑动窗口 60s/3 次规则在并发场景下行为精确：恰好放行每窗口前 3 次（包含并发 3 人同时到达时全部放行，无竞态漏放/超放），溢出全部丢弃；等待 >60s 后立即恢复，非永久封禁。
- 限流键为 `(agent.id, group_id)`，与设计一致；本场景独立群隔离，两组窗口各 3 条完全符合预期。

### 3.2 并发顺序与观测器

- 先前 `22-*` 轮次曾出现“多用户并发 burst 后每个发送者拿到的不是自己的回复/错位”的观测假象；本次直接用 **DB 消息 + 主题语义**核对，确认：3 条回复均真实存在，主题一一对应正确；并发下 worker 处理顺序与用户消息入库顺序可能不同（本次回复顺序 radixtree→StatefulSet→triple），但每个问题都得到了正确主题回答；发送者页面观测器与 DB 0 mismatch（因为本轮只在并发批次读取全量新事件列表，不做按索引误映射）。生产体验上并发回复可能非严格按提问顺序返回，但内容绑定正确。

### 3.3 风险与边界

- **进程内限流**：`AgentRateLimiter` 为进程内 `deque`（`responder.py:59-74`），若 worker 多副本/多进程部署，各副本独立计数，可能放大为 N×3；当前单 worker 真实运行，未覆盖多副本。
- **丢弃无用户反馈**：被限流的 3 条消息 `inbound_events` 也标记为 processed，群里无任何“请求过多/已丢弃”提示，只有 worker warning 日志；真实用户可能不知道问题被丢弃。
- **并发顺序**：并发批次回复顺序不保证与发送顺序一致（服务器处理次序/调度），本场景内容正确但若用户连续依赖顺序的追问可能受影响。

## 4. 结论与能力边界

**通过项**：单窗口 3 并发全回复且主题对应正确、无重复；同窗口第 4/5 条精确丢弃；61s 后恢复；第二窗口同样精确 3 回复+第 4 条丢弃；DB/日志/客户端三方对账一致。
**待改进**：限流无反馈；进程内限流在多副本部署下失效；并发回复顺序非确定。

## 5. 改进建议

1. 多副本部署前将限流迁到 Redis/中心化存储，保持 `(agent_id, group_id, 60s)` 全局计数；补充多 worker 集成测试。
2. 对限流丢弃增加可配置的用户提示或死信/重试队列（避免静默丢失），至少记录可观测指标（prometheus counter + 用户提示）。
3. 并发场景下保证回复与问题绑定（消息引用/发送者 mention 已做）；如需顺序语义，保持单群串行队列或明确告知用户排队。
4. 测试断言强化：将 DB 消息计数、worker 限流日志次数纳入自动判分（本轮已验证可对账）。

## 6. 复现

`scenario.json`（含 concurrent/burst_no_wait/wait_ms 特殊步骤）、`data/raw-steps.jsonl`、`data/evaluation.json`（custom 专项）、DB 消息 `../../archive/db-export/biz-messages.jsonl`（group_166）、worker 日志 `../../archive/logs/rag-worker.log`。
