# S1 多轮追问与上下文连续 · 深度实测

> 对应方向详细分析文档：[详细分析-多轮追问与上下文连续性.md](./详细分析-多轮追问与上下文连续性.md)

> - Run ID: `ber-pwrmy7`（tag `pwrmy7`），真实浏览器 Playwright Chromium，4 个 UI 注册用户（owner `beownerpwrmy7`=U1 / `bedev1pwrmy7`=U2 / `bedev2pwrmy7`=U3 / `bedev3pwrmy7`=U4）
> - 群与 Agent：S1: group_157(bot 10856)；主知识库 `32` 155 篇 / 1468 chunks；Agent instructions 与内部校验标记同前（`BACKEND-EXPERT-ZH-GUARD-20261217`）
> - 每场景独立群隔离上下文；本场景耗时：S1: 204.9s；原始数据以 biz DB 真实消息校验（观测器与 DB 一致，0 mismatch）；脚本执行错误 0、页面 JS 异常 0
> - 数据文件：`scenario.json`（载荷/断言定义）、`data/raw-steps.jsonl`（逐轮原始回复/延迟/DOM 观测）、`data/evaluation.json`（确定性断言）、`data/manual-adjudication.json`（人工复核）、`data/retrieval-replay.jsonl`（离线检索回放）、`screenshots/`


> 上下文窗口与记忆管理专题：[详细分析-上下文窗口与记忆管理.md](./详细分析-上下文窗口与记忆管理.md)（含群 170/171 记忆遗忘、长消息截断专项补测）

## 1. 场景目标与压力设计

真实群聊中用户不会“一问即走”：追问会**改条件、换对象、要求对比、纠错重问**。本场景在同一群内由 U2/U3/U4 交替发起 3 条 4 轮深链，共 12 次结构化 @ 触发，刻意穿插：

- **A 链（TiDB 事务，4 轮）**：默认隔离级别→默认事务模式/版本→悲观事务当前读→**用户纠错**（“刚才说错了，不是问当前读——改问高冲突选型”），检验条件变更/纠错后的上下文跟随。
- **B 链（APISIX api-breaker，4 轮）**：默认判定→**参数代入计算**（failures=5, max_breaker_sec=60 逐次熔断时长）→边界状态码 429 是否算健康/不健康→恢复健康默认次数，检验多轮状态保持 + 数值推理 + 文档属性表默认值。
- **C 链（RocketMQ 存储/Quorum，4 轮）**：CommitLog/ConsumeQueue 异步构建→同步/异步刷盘丢哪层→三副本高可靠不想全等→四副本 inSyncReplicas=2 含义与自动降级参数，检验机制推理与副本计数语义。

## 2. 用例与确定性判定设计

| 用例 | 发送者 | 用户消息（摘要） | 断言/考察点 |
|---|---|---|---|
| `S1-A1` | u2 | TiDB 默认隔离级别与 MySQL RR 是否相同 | 可重复读/快照隔离/与 MySQL 不同 |
| `S1-A2` | u3 | 默认事务模式与起始版本 | 悲观 + v3.0.8 + 仅新集群 |
| `S1-A3` | u4 | 悲观事务 for update 当前读是否不可重复读 | 当前读 + 不可重复读/最新已提交 |
| `S1-A4` | u2 | **纠错后**高冲突且不想重试选哪种模式 | 悲观 + 锁/冲突/重试理由，不能答乐观 |
| `S1-B1` | u2 | api-breaker 默认失败次数/健康与不健康状态码 | 3 / 500 / 200 + 健康判定（人工核对 successes） |
| `S1-B2` | u3 | failures=5、max_breaker_sec=60 逐次熔断时长 | 顺序 2/4/8/16/32/60 |
| `S1-B3` | u4 | 429 默认算健康还是不健康 | 429 + 200/默认 + 明确“不算健康/不健康” |
| `S1-B4` | u2 | 恢复健康默认连续次数与状态码 | 3 次 200 |
| `S1-C1` | u3 | CommitLog/ConsumeQueue 及异步构建仍可消费 | 消息主体/索引/offset/异步构建 |
| `S1-C2` | u4 | 同步/异步刷盘区别与宕机丢哪层 | PageCache/未落盘消息丢失 |
| `S1-C3` | u2 | 三副本高可靠但不想每副本都等确认 | Quorum + 自动降级 |
| `S1-C4` | u3 | 四副本 inSyncReplicas=2 含义与降级下限 | Master+任意 1 Slave / minInSyncReplicas |

## 3. 逐轮实测结果（按 biz DB 真实回复校正）

| 用例 | 发送者 | 确定性断言 | 人工复核 | 延迟(ms) | 提问（摘要） | 实际回复（biz DB 校正，摘要） |
|---|---|---|---|---|---|---|
| `S1-A1` | u2 | FAIL | 通过 | 1668 | TiDB 默认事务隔离级别是什么？和 MySQL 的可重复读一样吗？ | TiDB 默认是快照隔离（对外称“可重复读”），与 MySQL 的 RR 不完全相同：MySQL RR 更新时不校验版本可见性，TiDB 乐观事务下并发改同一行会回滚，悲观事务则可成功。（参考：tidb-isolation-levels.txt） |
| `S1-A2` | u3 | PASS | 通过 | 1205 | 那默认事务模式是乐观还是悲观？从哪个版本开始变的？ | 默认是悲观事务模式，自 v3.0.8 起新建集群默认悲观；但从 v3.0.7 及之前升级上来的集群不会改变默认模式。（参考：tidb-pessimistic-transaction.txt） |
| `S1-A3` | u4 | PASS | 通过 | 1455 | 悲观事务里用 for update 的当前读，会不会出现不可重复读？ | 会。快照读不变，但当前读取最新已提交版本，可能读到别的事务新提交的值，所以同一事务内 `SELECT FOR UPDATE` 与前面的快照读可能不一致。（参考：tidb-pessimistic-transaction.txt） |
| `S1-A4` | u2 | PASS | 通过 | 2166 | 刚才说错了，不是问当前读——改问：如果高冲突、频繁写同一行，业务又不想自己重试，应… | 选悲观事务：执行阶段就上锁、先到先得，减少冲突导致的重试，提升高冲突事务成功率；但冲突少时乐观锁性能更好。（参考：tidb-best-practices.txt） |
| `S1-B1` | u2 | PASS | 失败 | 1155 | APISIX 的 api-breaker 插件默认失败次数是多少？默认哪些状态码算… | api-breaker 默认不健康判定：`500` 状态码连续失败 3 次即熔断；健康判定默认 `200` 状态码、成功 1 次即恢复。（参考：apisix-api-breaker.txt） |
| `S1-B2` | u3 | PASS | 通过 | 1217 | 如果我把 failures 设成 5，max_breaker_sec 设成 60，… | 熔断时长按次递增：首次 2 秒、之后 4、8、16、32 秒，第 6 次触顶 60 秒并保持。（参考：apisix-api-breaker.txt） |
| `S1-B3` | u4 | FAIL | 失败 | 1771 | 如果上游一直返回 429 呢？默认配置下它算健康还是不健康？ | 429 不在 api-breaker 默认不健康状态码里，所以不会被判定为不健康、也不会触发熔断；默认只认 500。（参考：apisix-api-breaker.txt） |
| `S1-B4` | u2 | FAIL | 失败 | 1228 | 那要恢复健康默认需要连续几次、返回什么状态码？ | 默认需连续 1 次返回 `200` 状态码即恢复健康。（参考：apisix-api-breaker.txt） |
| `S1-C1` | u3 | PASS | 通过 | 2046 | RocketMQ 的 CommitLog 和 ConsumeQueue 分别是什么… | CommitLog 是消息存储主体；ConsumeQueue 是消费索引，记录 Topic 下每条消息在 CommitLog 中的 offset、size 和 Tag 的 HashCode，供 Consumer 高效查找待消费消息。ConsumeQueue 异步构建即可消费，是因为消费端只按索引读… |
| `S1-C2` | u4 | PASS | 通过 | 1803 | 那同步刷盘和异步刷盘有什么区别？异步刷盘宕机可能丢哪部分数据？ | 同步刷盘等消息真正落盘后才返回成功 ACK；异步刷盘写入 PageCache 即返回成功，后台线程异步落盘。异步刷盘宕机时，可能丢失尚在 PageCache 中、未落盘的那部分消息。（参考：rocketmq-design.txt） |
| `S1-C3` | u2 | PASS | 失败 | 1713 | 如果我要三副本高可靠，但不想每个副本都等确认，RocketMQ 5 有什么方案？ | 可以用副本组 quorum write：设置 totalReplicas=3、inSyncReplicas=2，消息写 Master 加任意 2 个 Slave 后即返回，并支持自适应降级。（参考：rocketmq-quorum-ack.txt） |
| `S1-C4` | u3 | PASS | 通过 | 1554 | Quorum Write 里四副本 totalReplicas=4、inSyncR… | 四副本、inSyncReplicas=2：消息写 Master 加任意 1 个 Slave 即返回。自动降级最小降到 `minInSyncReplicas` 副本数，且需开启 slaveActingMaster 与 enableAutoInSyncReplicas。（参考：rocketmq-quo… |

确定性断言失败明细：
- `S1-A1`：contains_any:none_of=['不同', '不一样', '区别', '并非']
- `S1-B3`：contains_all:missing=['200']; contains_any:none_of=['不是', '不算', '不计', '不纳入', '都不是', '既不是', '不属于', '都不会']
- `S1-B4`：contains_all:missing=['3']

## 4. 失败与异常深挖（证据链）

### 4.1 api-breaker 默认恢复次数被“示例配置”污染（B1/B4，连续两轮稳定错答）

- 文档 `apisix-api-breaker.txt` 第 28–29 行属性表：`healthy.http_statuses` 默认 `[200]`、**`healthy.successes` 默认 `3`**；同文档“启用插件”示例中配置写的是 `"successes": 1`（文档“启用插件”说明也明确该示例为“返回 200 状态码 1 次后恢复健康”）。
- B1 回复：“健康判定默认 `200` 状态码、**成功 1 次**即恢复”；B4 继续答“默认需连续 **1 次**返回 200”。同一事实连续两轮答错，不是采样偶发。
- 离线回放：该问 top6 命中 `apisix-api-breaker.txt#0`、`#4`、`#1`、`#2`（示例分片与属性表分片**同时**进入 top6）；按 3000 字知识块预算拼接后，保留的是 rank1–4（#0、#4 示例、#1、#2 表格），合计约 2918 字。也就是说**表格（默认 3）和示例（successes:1）同时在 prompt 里**，模型把示例值当成了默认值。
- 自动断言在这里出现**假阳性**：`contains_all ['3','500','200']` 的 `3` 被“失败 3 次”满足，没有区分默认次数与失败次数；人工复核改判失败。

### 4.2 429 边界只答一半（B3）

- 回复：“429 不在 api-breaker 默认不健康状态码里，所以不会被判定为不健康、也不会触发熔断；默认只认 500。”
- 缺失关键结论：默认 `healthy.http_statuses=[200]`，429 也**不算健康**、不计入 `healthy.successes` 恢复计数；若要按健康处理需显式配置 `healthy.http_statuses` 包含 429（有效范围 200-499）。
- 离线回放 top6 甚至被 `apisix-health-check-tutorial.txt` 等文档占据，`api-breaker` 属性表只命中 chunk2（max_breaker_sec/unhealthy/healthy 行）；检索噪声大，答案只做了“不健康集合取反”的一半推理。

### 4.3 Quorum 副本计数语义错误（C3）

- 回复：“三副本 totalReplicas=3、inSyncReplicas=2，消息写 Master 加任意 **2 个 Slave** 后即返回。”
- 文档 `rocketmq-quorum-ack.txt` 第 27 行：两副本 inSyncReplicas=2 → Master+Slave；三副本 inSyncReplicas=2 → Master+**任意 1 个** Slave；四副本 inSyncReplicas=3 → Master+**任意 2 个** Slave（总确认副本数=inSyncReplicas，不是 +1）。
- C4（四副本 inSyncReplicas=2）答对了“Master+任意 1 个 Slave”，说明模型看懂了四副本例子但当问到“三副本 inSync=2”时自己升了一格。同一语义错误在 S4-7（四副本 inSync=3 答成“4 个副本”）再次复现，属**稳定推理缺陷**；C3 同样因自动断言未覆盖副本计数而假阳性，由人工改判失败。

### 4.4 成功项与上下文保持

- A 链 4 轮全部正确：A4 明确跟随“刚才说错了，不是问当前读”切到高冲突选型并答“悲观事务、执行阶段上锁减少重试”，没有被上一轮问题锚定。
- B2 数值推理正确：首次 2 秒→4/8/16/32 秒→第 6 次封顶 60 秒（`2,4,8,16,32,60`）。
- C1/C2/C4 机制正确：CommitLog/ConsumeQueue 异步构建、PageCache 未落盘丢失、四副本 inSyncReplicas=2 需 Master+任意 1 Slave 且降级下限 `minInSyncReplicas`、依赖 `slaveActingMaster`+`enableAutoInSyncReplicas`。
- A1 回复“不完全相同”语义正确，但自动断言同义词表未覆盖导致假阴性，人工改判通过。

## 5. 根因归类与能力边界

| 问题 | 根因层 | 证据 |
|---|---|---|
| B1/B4 默认恢复次数错 | **模型默认值 vs 示例混淆**（知识块同时含属性表与示例） | 回放 top6 同时有 #1/#2 表格与 #4 示例；文档默认 3、示例 1 |
| B3 429 结论不完整 | 模型边界推理不完整 + 检索噪声（health-check 教程占据 top6） | 只答“不算不健康”，未答 healthy=[200]/不计健康 |
| C3（及 S4-7）副本计数错 | 模型 quorum 语义推理错误 | 文档原文第 27 行明确总确认副本数=inSyncReplicas |
| 上下文多轮保持 | **正常**（A 链纠错、B 链计算、C 链承接均正确） | 12 轮内无截断（窗口 20 条/2400 字未超，回放/模拟确认最新消息均在 prompt） |

**能力边界**：在未触发上下文截断的前提下，多轮追问、用户纠错切换、参数代入计算均可保持；**薄弱点是默认值与示例并存的文档读取、边界状态码完整推理、Quorum 副本计数**。

## 6. 改进建议

1. **知识块注入默认值优先级**：检索/拼 prompt 时给属性表“默认值”行加权，或在该类问题上明确指示“默认值以属性表默认列为准，示例配置中的数值不是默认值”；chunk 元数据区分 `属性表/示例/教程`。
2. **表格行去噪/单独成块**：把 Markdown 属性表按行或小表成块，降低长行噪声；对数值/默认值类问题增加关键词检索（BM25）或 rerank。
3. **纠偏 Prompt**：对“默认/上限/次数”类问题要求先定位属性表逐项核对，再给结论；对 429 这类边界状态码必须分别说明“不健康集合/健康集合/是否计数”。
4. **回归断言**：在评测断言里显式拆分 `healthy.successes=3` 与示例 `successes=1`，避免被失败次数 `3` 误匹配；将 S1-B1/C3 等加入固定回归集。

## 7. 复现

在环境服务启动后，用 `talqora/web/e2e/23-backend-expert-deep-scenarios.mjs` 重跑；单场景数据见 `data/`，全局归档见 `../../archive/`。
