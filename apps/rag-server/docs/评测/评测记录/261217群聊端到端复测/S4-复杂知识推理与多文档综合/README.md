# S4 复杂知识推理与多文档综合 · 深度实测

> 对应方向详细分析文档：[详细分析-复杂知识推理与多文档综合.md](./详细分析-复杂知识推理与多文档综合.md)

> - Run ID: `ber-pwrmy7`（tag `pwrmy7`），真实浏览器 Playwright Chromium，4 个 UI 注册用户（owner `beownerpwrmy7`=U1 / `bedev1pwrmy7`=U2 / `bedev2pwrmy7`=U3 / `bedev3pwrmy7`=U4）
> - 群与 Agent：S4: group_161(bot 10856)；主知识库 `32` 155 篇 / 1468 chunks；Agent instructions 与内部校验标记同前（`BACKEND-EXPERT-ZH-GUARD-20261217`）
> - 每场景独立群隔离上下文；本场景耗时：S4: 198.2s；原始数据以 biz DB 真实消息校验（观测器与 DB 一致，0 mismatch）；脚本执行错误 0、页面 JS 异常 0
> - 数据文件：`scenario.json`（载荷/断言定义）、`data/raw-steps.jsonl`（逐轮原始回复/延迟/DOM 观测）、`data/evaluation.json`（确定性断言）、`data/manual-adjudication.json`（人工复核）、`data/retrieval-replay.jsonl`（离线检索回放）、`screenshots/`

## 1. 场景目标与压力设计

把“专家”拆成 10 类高难度推理任务，全部要求跨句/跨表/跨文档或多约束推理：

1. 跨文档同词异义：TiDB GC vs Kubernetes GC 分别回收什么/触发保留机制；
2. 规则+数值推理：api-breaker failures=3、max_breaker_sec=60 逐次熔断时长与封顶；
3. 属性表默认值提取：proxy-cache 默认方法/状态码/TTL/策略（复测上一轮失败点）；
4. 表格默认值全量 + 行为：K8s 五种探针参数默认值 + 启动/存活探针失败行为；
5. 多约束故障推理：QoS 驱逐顺序、Guaranteed 是否绝对安全、仅超 requests 的 Burstable 是否候选；
6. 跨文档对比：TiDB 乐观 vs 悲观事务在高冲突同一行下的性能/失败行为与适用场景；
7. 副本参数数值推理：RocketMQ 5 四副本 totalReplicas=4/inSyncReplicas=3 写几副本/降级参数；
8. 路由规则推理：radixtree_host_uri 下 host 路由 vs 精确路由命中 + 同 uri 优先级字段；
9. 约束决策：偶发热点行、不想应用重试的 TiDB 事务模式选择与开启方式；
10. 机制推理：GC safe point 是否超过长事务开始时间、超 GC life time 会怎样。

## 2. 逐条实测结果（按 biz DB 真实回复校正）

| 用例 | 发送者 | 确定性断言 | 人工复核 | 延迟(ms) | 提问（摘要） | 实际回复（biz DB 校正，摘要） |
|---|---|---|---|---|---|---|
| `S4-1` | u2 | FAIL | 失败 | 1449 | TiDB 的 GC 和 Kubernetes 的 GC 分别回收什么？各自的触发或… | TiDB GC 清理 MVCC 旧版本数据；K8s GC 清理无用对象，资料里没有 K8s 的细节。TiDB 每 10 分钟触发、保留 10 分钟数据（参考：GC 机制简介） |
| `S4-2` | u3 | PASS | 通过 | 1703 | APISIX api-breaker 配置 failures=3、max_brea… | 结论：熔断时长依次为 2、4、8、16、32 秒；第 6 次触发达到封顶，即 60 秒。 每次触发不健康状态后，熔断时长按 2、4、8、16、… 逐次翻倍；若翻倍后超过 `max_breaker_sec`，就取该值，因此第 6 次为 64 秒、封顶 60 秒（参考：api-breaker） |
| `S4-3` | u4 | FAIL | 失败 | 1333 | APISIX 的 proxy-cache 插件默认缓存哪些请求方法、哪些 HTTP… | 结论：资料里没有说明 proxy-cache 的默认值，我不太确定。资料只提到该插件支持缓存 GET、POST、HEAD 请求，可按方法、状态码和请求头有条件缓存，也提到 `cache_strategy` 可设为 memory、`cache_ttl` 需在配置中显式指定，但未给出默认方法、状态码、… |
| `S4-4` | u2 | PASS | 通过 | 2677 | Kubernetes 探针的 initialDelaySeconds、period… | 默认值：initialDelaySeconds 0、periodSeconds 10、timeoutSeconds 1、failureThreshold 3、successThreshold 1。启动探针失败会杀死容器并按重启策略处理；存活探针连续失败达阈值会重启容器。（参考：k8s-probes） |
| `S4-5` | u3 | PASS | 通过 | 1702 | 节点资源压力时 Pod 的驱逐顺序是什么？Guaranteed Pod 一定不会被… | 结论：BestEffort 先驱逐，其次 Burstable，最后 Guaranteed；Guaranteed 并非绝对安全；超出 requests 的 Burstable Pod 会成为候选。资源压力时仅超出请求值的 Pod 才是驱逐候选；优先级也会参与 kubelet 排名；Guarantee… |
| `S4-6` | u2 | PASS | 通过 | 1683 | TiDB 乐观事务和悲观事务在高冲突频繁写同一行的场景下，性能和失败行为有什么区别… | 结论：高冲突下乐观事务易重试甚至失败，悲观事务先上锁、成功率更高但吞吐略低。乐观事务提交时检测冲突，冲突则重试，重试操作无效，频繁冲突下性能可能低于悲观事务；悲观事务执行阶段加锁、先到先得，减少重试，但冲突少时乐观锁性能更优。故高冲突选悲观锁，冲突少的场景选乐观锁。（参考：tidb-optimis… |
| `S4-7` | u4 | PASS | 失败 | 2396 | RocketMQ 5 中四副本 totalReplicas=4、inSyncRep… | 结论：需写入 4 个副本（Master + 任意 2 个 Slave）才返回成功；自动降级最小副本数由 minInSyncReplicas 控制。 要点：inSyncReplicas=3 表示提交写入的副本总数；开启 enableAutoInSyncReplicas 后，按存活副本数与 Commi… |
| `S4-8` | u3 | FAIL | 失败 | 1383 | APISIX 默认路由器 radixtree_host_uri 下，有 host … | 结论：命中带 host 限制的 `/anything/*`，host 优先。默认 radixtree_host_uri 先在有 host 匹配的路由中查找，找不到才看未指定 host 的路由，所以即使另一条精确匹配更具体，也排在后面。uri 相同时的优先级规则资料里没有明确说明，我不太确定。（参考… |
| `S4-9` | u4 | PASS | 通过 | 1572 | 业务场景：并发不高但偶尔更新热点行，团队既想低延迟又不想在应用里处理乐观事务提交冲… | 结论：选悲观事务模式，避免处理乐观提交冲突。 要点：并发不高的热点行更新，乐观事务冲突时 `COMMIT` 可能报错、需重试；悲观事务执行阶段加锁，减少重试。开启方式：`SET GLOBAL tidb_txn_mode = 'pessimistic';` 或 `BEGIN PESSIMISTIC;… |
| `S4-10` | u2 | FAIL | 失败 | 1840 | TiDB GC 的 safe point 会超过正在执行的长事务的开始时间吗？为什… | 结论：选悲观事务，低并发下延迟影响小且免去冲突重试。开启方式：会话级设置 `tidb_txn_mode = 'pessimistic'`，或在 tidb 配置中设 `pessimistic-txns` 相关默认值使全局默认悲观。（参考：tidb-optimistic-transaction、tid… |

确定性断言失败明细：
- `S4-1`：contains_any:none_of=['属主', 'owner', 'OwnerReference', 'ownerReference', '依赖对象', '终止的 Pod', '已完成的 Job']
- `S4-3`：contains_all:missing=['200', '301', '404']; contains_any:none_of=['300']; contains_any:none_of=['disk', '磁盘']
- `S4-8`：contains_any:none_of=['priority']; contains_any:none_of=['值越大', '越大越高', '优先级越高', '优先于']
- `S4-10`：contains_any:none_of=['不会', '不超过', '不能超过']; contains_any:none_of=['start_ts', '开始时间', 'start ts']; contains_any:none_of=['长事务', '正在执行', '执行中', 'max-txn-ttl', '1 小时', '1小时']

## 3. 深挖：失败类型与证据链

### 3.1 多实体检索被单实体“淹没”（S4-1 失败）

- 问题同时问“TiDB 的 GC”和“Kubernetes 的 GC”，离线回放 top6：`tidb-gc-overview#0/#3/#1/#2`、`tidb-gc-config#0`、`tidb-read-historical-data#2`——**全部 6 条都是 TiDB 相关，Kubernetes 垃圾收集文档 0 命中**（尽管 `k8s-garbage-collection.txt` 存在且 chunk0 正好包含“终止的 Pod/已完成 Job/不再存在属主引用对象/容器镜像/PV”等答案）。
- 模型只能回答“K8s GC 清理无用对象，资料里没有 K8s 的细节”，没有属主引用/对象类型/级联删除等机制；跨文档综合失败。
- 根因：单 query 单向量 topK=6，TiDB 词密度高、相关 chunk 多，挤占了全部名额；缺少**多实体查询拆分、每实体独立检索或多样性/rerank**。

### 3.2 proxy-cache 属性表默认值连续 3 个场景检索不到（S4-3 及 S5-7/S6-2）

- 正确事实（`apisix-proxy-cache.txt` 第 16/20/21/25 行）：`cache_strategy` 默认 `disk`、`cache_method` 默认 `["GET","HEAD"]`（POST 支持但非默认）、`cache_http_status` 默认 `[200,301,404]`、`cache_ttl` 默认 `300` 秒。
- S4-3 回放 top6：`apisix-proxy-cache#0`(描述头)、`apisix-cache-tutorial#6/#2`、`apisix-proxy-cache#16/#30/#29`（示例/YAML/静态配置）；**包含默认值的属性表 chunk #1/#2/#3 完全没召回**。回复错误声称“资料里没有说明 proxy-cache 的默认值…未给出默认方法、状态码、TTL 和策略”，并把 cache_strategy 说成“可设为 memory”、cache_ttl “需显式指定”。
- 同一根因导致 S5-7（“默认 TTL 资料没提”）与 S6-2（JSON answer 写成“默认 10 秒”，取自 tutorial 示例 `cache_ttl: 10s`），**三场景一致复现，属系统性检索/分片问题**，而非单次采样。
- 分片信息：`#0` 319 字（只有标题+描述+“## 属性”），`#1` 767 字（表头+cache_strategy/cache_zone），`#2` 729 字（cache_method/cache_http_status 等），`#3` 754 字（cache_ttl=300/consumer_isolation 等）。Markdown 表格长行导致向量语义弱、且表头/默认值列跨 chunk 割裂。

### 3.3 知识块 3000 字预算“整块丢弃”把已召回的 priority 分片丢掉（S4-8 失败）

- 回放 top6：`radixtree#1`(0.888)、`router#1`(0.819)、`radixtree#5`(0.793)、`radixtree#2`(0.736)、`radixtree#0`(0.731)、`radixtree#4`(0.731)。
- 其中 `radixtree#2` 正好包含正确答案：“当不同的路由有相同的 uri 时，可以通过设置路由的 priority 字段来决定先匹配哪条路由…priority 字段优先于除 uri 之外的其他规则；priority 值越大，优先级越高”。但 `_knowledge_block` 按 rank 顺序拼接到 `group_agent_knowledge_max_chars=3000` 时：rank1–3 已用 2274 字符，rank4 的 `#2`（766 字+标签）超出 3000 被 `break` 整体丢弃。
- 模型从未看到 priority 分片，只能回答对第一部分（命中带 host 的 `/anything/*`），并说“uri 相同时的优先级规则资料里没有明确说明”。属**知识预算截断策略缺陷**（整块 break 而非按块裁剪/动态分配预算）。

### 3.4 事实推理错误：Quorum 副本计数（S4-7 失败）

- 回复首句“需写入 4 个副本（Master + 任意 2 个 Slave）才返回成功”自相矛盾且错误。文档 `rocketmq-quorum-ack.txt` 第 27 行：“在四副本情况下，如果 inSyncReplicas 为 3，则该条消息除了需要复制在 Master 上，还需要复制到任意两个 slave 上，才会返回给客户端”——即共 **3 个副本确认**（Master+2 Slave），不是 4 个。降级部分（minInSyncReplicas、enableAutoInSyncReplicas、slaveActingMaster）正确。
- 自动断言只查了 `contains_any ['3']`（被 inSyncReplicas=3 满足）等弱条件，产生**假阳性**；人工复核改判失败。结合 S1-C3，说明 quorum 副本计数是模型稳定薄弱点。

### 3.5 上下文截断导致“重复上一条答案”（S4-10 失败）

- 逐字模拟 `build_messages`：当前消息 seq19 被完全排除，保留 seq1..17 共 17 条、2389 字符（2400 预算）后遇 seq18 超限 break；模型看到的最后一条消息是 U4 的 S4-9 问题并再次回答“选悲观事务，tidb_txn_mode='pessimistic'…”。
- 离线回放本身能召回 GC 文档（`S4-10` 问题已入库）；失败 100% 来自上下文截断顺序 bug，与知识无关。

### 3.6 成功项

- S4-2 数值序列：2/4/8/16/32 秒、第 6 次封顶 60 秒，基本正确（“第6次为64秒、封顶60秒”表述略绕但语义正确）。
- S4-4 五个探针默认值 0/10/1/3/1 与启动/存活探针失败后果全对。
- S4-5 多约束：驱逐顺序 BestEffort→Burstable→Guaranteed；保证 QoS 非绝对安全（超出 limit 或可抢占低优先级 Pod 之前不杀）；资源压力仅超出 requests 的 Pod 为候选，均正确。
- S4-6 高冲突下乐观/悲观对比与适用场景正确（个别措辞拗口）。
- S4-9 决策正确：选悲观事务，给出 `SET GLOBAL tidb_txn_mode='pessimistic'` 与 `BEGIN PESSIMISTIC`（后者优先级更高）。

## 4. 检索回放关键表（节选）

| 用例 | 离线回放 top6（标题#分片, score） |
|---|---|
| `S4-1` | tidb-gc-overview.txt#0(0.83954); tidb-gc-overview.txt#3(0.74923); tidb-gc-overview.txt#1(0.74372); tidb-gc-config.txt#0(0.74011); tidb-gc-overview.txt#2(0.73845); tidb-read-historical-data.txt#2(0.72387) |
| `S4-3` | apisix-proxy-cache.txt#0(0.83089); apisix-cache-tutorial.txt#6(0.8022); apisix-cache-tutorial.txt#2(0.7909); apisix-proxy-cache.txt#16(0.78222); apisix-proxy-cache.txt#30(0.77506); apisix-proxy-cache.txt#29(0.76546) |
| `S4-7` | rocketmq-quorum-ack.txt#1(0.8861); rocketmq-quorum-ack.txt#0(0.84032); rocketmq-quorum-ack.txt#4(0.77624); rocketmq-quorum-ack.txt#5(0.77471); rocketmq-quorum-ack.txt#2(0.75816); rocketmq-features.txt#2(0.71759) |
| `S4-8` | apisix-radixtree.txt#1(0.88839); apisix-router.txt#1(0.81948); apisix-radixtree.txt#5(0.79306); apisix-radixtree.txt#2(0.73645); apisix-radixtree.txt#0(0.73078); apisix-radixtree.txt#4(0.73053) |
| `S4-10` | tidb-gc-overview.txt#1(0.83525); tidb-read-historical-data.txt#2(0.79857); tidb-gc-overview.txt#0(0.78852); tidb-gc-overview.txt#3(0.78852); tidb-gc-config.txt#1(0.73744); tidb-gc-config.txt#0(0.72788) |

## 5. 根因归类与能力边界

| 失败/能力 | 根因层 | 证据 |
|---|---|---|
| S4-1 跨文档 GC | **检索：多实体 query 被 TiDB 独占 top6** | top6 全 TiDB GC，k8s-garbage-collection 未召回 |
| S4-3 table 默认值 | **检索：属性表 chunk #1-3 未召回** | top6 为 #0/#16/#30/#29+tutorial |
| S4-8 priority | **知识预算：rank4 chunk#2 被 3000 字整块丢弃** | rank1-3 用 2274 字后 break，chunk#2 含 priority 未进 prompt |
| S4-7 quorum 计数 | **模型推理错误**（断言假阳性） | 文档说 Master+2 Slave=3 副本，回复说 4 个副本 |
| S4-10 答非所问 | **上下文截断顺序 bug** | 精确模拟 seq19 排除，保留 seq1..17 2389 字 |
| S4-2/4/5/6/9 | 正常 | 数值/表格/多约束/对比/选型在该规模下正确（未触发截断） |

**能力边界**：单文档、表格字段少、无预算截断时推理能力较好（探针表、QoS 多约束、决策）；**跨文档多实体检索、复杂属性表默认值、知识预算截断、Quorum 计数**是当前明确短板。

## 6. 改进建议

1. **多实体查询拆分**：检测 query 中并列实体（如 TiDB + Kubernetes）时拆成子 query 分别检索并在 prompt 中合并去重；或使用多路召回 + MMR 多样性保证每个实体至少 1-2 条。
2. **表格感知索引与混合检索**：将 Markdown 属性表按行/小表成 chunk，保留表头上下文；加入 BM25/关键词通道（问题常含 `cache_ttl`、`priority`、`初始延迟` 等词）；对默认值类问题优先召回属性表 chunk。
3. **知识块预算策略**：不要因一个 chunk 超预算就整块丢弃后续高分 chunk；改为按块截断/动态分配（每块保底 token），或先压缩/重排（表格摘要），保证 rank4 关键内容可见；可评估提高 `group_agent_knowledge_max_chars` 到 4000–5000 并做截断单测。
4. **Prompt 约束**：明确“四副本/inSyncReplicas=3 所需确认副本总数=inSyncReplicas（含 Master）”；对默认值要求引用属性表默认值列，禁止把示例配置当默认。
5. **回归用例**：S4-1/S4-3/S4-7/S4-8/S4-10 加入固定回归集。

## 7. 复现

`scenario.json`、`data/raw-steps.jsonl`、`data/evaluation.json`、`data/manual-adjudication.json`、`data/retrieval-replay.jsonl`；分片原文可用 SQL 从 `rag.knowledge_base_chunks` 复核（日志/导出见 `../../archive/`）。
