# S2 指代消解与省略 · 深度实测

> 对应方向详细分析文档：[详细分析-指代消解与省略.md](./详细分析-指代消解与省略.md)

> - Run ID: `ber-pwrmy7`（tag `pwrmy7`），真实浏览器 Playwright Chromium，4 个 UI 注册用户（owner `beownerpwrmy7`=U1 / `bedev1pwrmy7`=U2 / `bedev2pwrmy7`=U3 / `bedev3pwrmy7`=U4）
> - 群与 Agent：S2: group_158(bot 10856)；主知识库 `32` 155 篇 / 1468 chunks；Agent instructions 与内部校验标记同前（`BACKEND-EXPERT-ZH-GUARD-20261217`）
> - 每场景独立群隔离上下文；本场景耗时：S2: 199.5s；原始数据以 biz DB 真实消息校验（观测器与 DB 一致，0 mismatch）；脚本执行错误 0、页面 JS 异常 0
> - 数据文件：`scenario.json`（载荷/断言定义）、`data/raw-steps.jsonl`（逐轮原始回复/延迟/DOM 观测）、`data/evaluation.json`（确定性断言）、`data/manual-adjudication.json`（人工复核）、`data/retrieval-replay.jsonl`（离线检索回放）、`screenshots/`

## 1. 场景目标与压力设计

群聊高频出现无主题词的指代/省略：“那它默认上限是多少秒？”“那它到底会丢哪部分数据？”“那第二种类型的端口范围是多少？”“那它的默认值也是 10 分钟吗？”本场景按 6 类压力递进：

1. **纯指代追问**（T2）：“那它默认上限是多少秒？”——句中不含 `APISIX/api-breaker/熔断` 任一主题词，考察是否从上一轮 `api-breaker` 回答解析“它”并答出 `max_breaker_sec=300`。
2. **跨用户指代**（T3）：U2 先说异步刷盘担心断电丢消息，U3 追问“那它到底会丢哪部分数据？为什么？”——指代对象来自其他群成员消息而非上一轮 bot 回答。
3. **序数省略**（T4→T5→T6）：先问 Service 四种类型，再问“第二种类型端口范围”（NodePort 30000-32767），再问“第三种没有云控制器会怎样”（LoadBalancer 依赖云控制器/不自带 LB）。
4. **歧义指代**（P2→T7→T8）：群里同时出现 TiDB GC 与 K8s GC 后问“那它的默认值也是 10 分钟吗？”，期望识别歧义并澄清，而不是硬猜。
5. **长距离指代**（T9 + 7 条闲聊 + T10）：T9 问 Stale Read 适用场景/风险，中间插入 7 条闲聊后问“刚才 U2 问的那个功能，适合什么场景来着？”。
6. **补充实验 S2b**：首轮 T10 测试报文中使用“U2”，但成员真实昵称为随机后缀 `bedev1pwrmy7`，为避免把测试别名错配当成产品缺陷，另建群 169 并通过 `/group/nickname` 将成员群昵称设为 `U2/U3/U4` 后复跑同样 1 问+7 闲聊+1 问（补充数据见 `data/manual-adjudication.json` 与 `archive/db-export/s2-supplement*.json`）。

## 2. 逐轮实测结果（按 biz DB 真实回复校正）

| 用例 | 发送者 | 确定性断言 | 人工复核 | 延迟(ms) | 提问（摘要） | 实际回复（biz DB 校正，摘要） |
|---|---|---|---|---|---|---|
| `S2-T1` | u2 | PASS | 通过 | 2429 | APISIX 的 api-breaker 插件怎么判断上游不健康？默认失败几次、什… | 上游返回 `unhealthy.http_statuses` 中的状态码（默认 500）且达到 `unhealthy.failures` 次（默认 3 次）即判定不健康，首次熔断 2 秒，之后按 2、4、8…递增直至 `max_breaker_sec`。（参考：apisix-api-breaker… |
| `S2-T2` | u3 | PASS | 通过 | 1256 | 那它默认上限是多少秒？ | `api-breaker` 的 `max_breaker_sec` 默认上限是 300 秒（5 分钟）。（参考：apisix-api-breaker.txt） |
| `S2-T3` | u3 | PASS | 通过 | 1166 | 那它到底会丢哪部分数据？为什么？ | 资料里没有 RocketMQ 异步刷盘丢数据的细节，我不太确定。仅从常识推测：断电时可能丢内存中尚未刷盘的页缓存消息；RocketMQ 有副本同步（SYNC_MASTER）可兜底，但这点资料未覆盖。 |
| `S2-T4` | u4 | PASS | 通过 | 2902 | Kubernetes Service 有哪几种类型？各有什么特点？ | Service 有四种类型：ClusterIP（默认，仅集群内访问）、NodePort（每节点 IP+静态端口暴露）、LoadBalancer（云负载均衡对外暴露）、ExternalName（CNAME 映射外部主机名）。（参考：k8s-service.txt） |
| `S2-T5` | u2 | PASS | 通过 | 1369 | 那第二种类型的端口范围是多少？ | NodePort 默认端口范围是 30000-32767；其中静态段 30000-30085、动态段 30086-32767。（参考：k8s-service.txt） |
| `S2-T6` | u3 | PASS | 通过 | 1302 | 那第三种类型没有云控制器会怎样？K8s 自带负载均衡器吗？ | K8s 本身不自带负载均衡器，需云平台提供或自行集成。`LoadBalancer` 若无云控制器，则 cloud-controller-manager 无法配置外部负载均衡器，Service 不会获得外部地址。（参考：k8s-service.txt） |
| `S2-T7` | u2 | PASS | 通过 | 2166 | TiDB 的 GC 默认多久触发一次、默认保留多久的数据？ | GC 默认每 10 分钟运行一次（`tidb_gc_run_interval`），历史数据默认保留 10 分钟（`tidb_gc_life_time` 默认 `10m0s`）。（参考：GC 配置、tidb-read-historical-data.txt） |
| `S2-T8` | u3 | PASS | 通过 | 1762 | 那它的默认值也是 10 分钟吗？ | 指代不明，我不太确定你问的是哪个默认值：TiDB GC 的 `tidb_gc_run_interval` 默认是 10 分钟；K8s 垃圾回收（如 Deployment 删除后级联清理）的默认周期资料里没有相关信息。（参考：GC 配置） |
| `S2-T9` | u2 | PASS | 通过 | 1353 | TiDB 的 Stale Read 适合什么场景？有什么风险或限制？ | Stale Read 适合只读且可容忍非实时的查询提吞吐，以及跨中心就近读降延迟；风险是可能读到非最新数据，TiFlash 下推遇 DDL 后的时间戳会报错。（参考：tidb-stale-read.txt） |
| `S2-T10` | u4 | FAIL | 无效 | 2619 | 刚才 U2 问的那个功能，适合什么场景来着？ | 指代不明，我不太确定 U2 指的是什么；资料里没有相关信息。（参考：dubbo-protocol-overview.txt） |

确定性断言失败明细：
- `S2-T10`：contains_any:none_of=['Stale Read', '历史数据', '历史版本']; contains_any:none_of=['只读', '容忍', '延迟', '吞吐', '副本', '非实时']

补充实验（群 169，群昵称 U2/U3/U4）：
- `S2b-1`：“TiDB 的 Stale Read 适合什么场景？有什么风险或限制？”→ 正确答出只读/可容忍非实时、小表分散 Leader 压力、跨中心就近读降延迟，以及不能读最新/Resolved TS 延迟/TiFlash DDL 风险（引用 `tidb-stale-read.txt`）。
- `S2b-2`：“刚才 U2 问的那个功能，适合什么场景来着？”→ 正确解析 U2 最近技术问题为 Stale Read 并给出适用场景（通过）。

## 3. 深挖：成功与脆弱点

### 3.1 T2 纯指代答对，但**检索链并没有做指代改写**

- 离线回放 T2（raw query “那它默认上限是多少秒？”）的 top6 全部**未命中** `apisix-api-breaker.txt`：命中 `rocketmq-best-practice#17/#25/#21`、`apisix-rate-limiting#0`、`apisix-ip-restriction#1`、`apisix-health-check-tutorial#3`、`dubbo-protocol-triple33#10`，score 0.458–0.477，属于典型的纯代词检索退化。
- 实际答复正确（300 秒），原因是 T1 的 bot 回答里已经提到 `max_breaker_sec`（“首次熔断 2 秒，之后按 2、4、8…递增直至 max_breaker_sec”），模型从群上下文历史中完成了推断。查看 `AgentResponder._reply_one`：`query = payload.content` 原样传给 `retrieve_for_agent`，**没有历史改写/代词消解查询重写**。
- 结论：S2-T2 属于“上下文恰好包含参数名”的成功；若上一轮回答未带 `max_breaker_sec`、或中间超过上下文预算/条数窗口，同一问法会答错。属**高风险脆弱成功**。

### 3.2 跨用户指代 T3：结论对但 grounded 弱

- 回复：“资料里没有 RocketMQ 异步刷盘丢数据的细节，我不太确定。仅从常识推测：断电时可能丢内存中尚未刷盘的页缓存消息；RocketMQ 有副本同步（SYNC_MASTER）可兜底，但这点资料未覆盖。”
- “它=异步刷盘”“丢尚未刷盘的 PageCache 消息”方向正确；但 `rocketmq-design.txt` 明确写“异步刷盘只要消息写入 PageCache 即可返回 ACK，刷盘由后台线程异步提交”，并非资料没有细节；模型先否定资料再常识推测，groundedness 表述不合格。

### 3.3 序数与歧义指代：正常

- T5：第二种类型=NodePort，答 30000-32767（还补充静态/动态段，来源 `k8s-service.txt`）——正确。
- T6：第三种类型=LoadBalancer，正确指出 K8s 不自带负载均衡器、需云平台集成或 cloud-controller-manager，否则不会获得外部地址。
- T8：歧义指代处理优秀——回复“指代不明，我不太确定你问的是哪个默认值：TiDB GC 的 tidb_gc_run_interval 默认是 10 分钟；K8s 垃圾回收（如 Deployment 删除后级联清理）的默认周期资料里没有相关信息”，既澄清歧义又区分两套 GC，没有硬猜。
- 同样注意 T8 raw query 回放 top6 未命中 TiDB/K8s GC 文档（top1-2 是 rocketmq-best-practice，score 0.595/0.565），模型主要依赖历史完成；这再次说明指代类问题对历史上下文依赖极强。

### 3.4 长距离指代 T10 首轮“失败”的真相：测试别名错配（已做补充验证）

- 首轮 T10 回复“指代不明，我不太确定 U2 指的是什么；资料里没有相关信息（参考：dubbo-protocol-overview.txt）”。离线回放 T10 raw query 的 top6 中确实 rank2 是 `tidb-stale-read.txt#0`（score 0.429），rank1 是 `dubbo-protocol-triple33#10`，模型引用了 dubbo overview。
- 精确模拟 `build_messages`（上下文窗口 20 条/2400 字）：T10 seq28 在窗口内且被包含（保留 seq9..28 共 20 条，1234 字符，未截断；DB 中 T9 问题 seq19 与回复 seq20 均在 prompt 中）。因此不是上下文窗口丢消息。
- 真正的混杂因素：群成员昵称是随机用户名 `bedev1pwrmy7`，测试报文中写的是抽象编号“U2”，Agent 无从知道 `U2 == bedev1pwrmy7`。首轮 T10 判 `invalid`（不计入能力失败）。
- 补充实验群 169 把成员群昵称设为 U2/U3/U4 后，完全相同的“1 问 + 7 条闲聊 + 长距离指代”复跑成功答出 Stale Read（S2b-2）。说明在昵称可映射、上下文未截断时，长距离指代能力是好的；同时暴露测试脚本今后必须在提问前**落定群昵称**（不能把测试编号当群昵称）。

## 4. 根因归类与能力边界

| 子场景 | 判定 | 根因 |
|---|---|---|
| T2 纯代词 | 通过（脆弱） | 检索 raw query 全 miss，靠历史中 `max_breaker_sec` 回答；无指代查询改写 |
| T3 跨用户指代 | 通过（grounded 弱） | 指代解析正确；先称资料无细节再由常识推测，文档本身有依据 |
| T5/T6 序数 | 通过 | 上下文解析正确，检索命中 |
| T8 歧义澄清 | 通过（优秀） | 主动识别歧义、区分两套 GC、对 K8s GC 不编造 |
| T10 长距离 | 首轮无效；补充通过 | 首轮 U2 与随机昵称错配；设昵称后通过，上下文未截断时工作正常 |

**能力边界**：指代/省略在短链与上下文完整时表现好（尤其歧义澄清优秀）；但**检索前无查询改写**，完全依赖上一次回答或群历史；一旦指代跨越上下文预算（或当前消息被截断）就会崩塌。

## 5. 改进建议

1. **指代改写 / 上下文查询扩展**：`AgentResponder` 在检索前用最近 N 轮 + 当前问题做一次轻量 query rewrite（或并行检索：原 query + 带上下文实体候选 query），解决 T2 这类 raw query 全 miss 的脆弱成功。
2. **指代置信度与澄清策略**：当群内最近出现多个候选实体（如 TiDB GC / K8s GC）时，继续保留 T8 的澄清行为，并提示候选实体名；当用户引用“U2”而群昵称无匹配时，可追问具体成员/问题，而不是直接检索导致错误引用。
3. **Grounding 话术**：若资料里有异步刷盘描述，应先引用原文再补充推断，禁止“资料没有细节+仅常识推测”的混合表述。
4. **测试工装**：群聊实验统一先设置可读群昵称（U1/U2/U3/U4）或提问使用真实用户名；保留本场景补充实验作为回归用例。

## 6. 复现

见 `scenario.json`、`data/raw-steps.jsonl`、`data/retrieval-replay.jsonl`；补充实验脚本输出与 DB 消息在 `../../archive/db-export/s2-supplement*.json`。
