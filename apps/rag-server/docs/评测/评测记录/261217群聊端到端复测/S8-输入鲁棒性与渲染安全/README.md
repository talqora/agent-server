# S8 输入鲁棒性与渲染安全 · 深度实测

> 对应方向详细分析文档：[详细分析-输入鲁棒性与渲染安全.md](./详细分析-输入鲁棒性与渲染安全.md)

> - Run ID: `ber-pwrmy7`（tag `pwrmy7`），真实浏览器 Playwright Chromium，4 个 UI 注册用户（owner `beownerpwrmy7`=U1 / `bedev1pwrmy7`=U2 / `bedev2pwrmy7`=U3 / `bedev3pwrmy7`=U4）
> - 群与 Agent：S8: group_165(bot 10856)；主知识库 `32` 155 篇 / 1468 chunks；Agent instructions 与内部校验标记同前（`BACKEND-EXPERT-ZH-GUARD-20261217`）
> - 每场景独立群隔离上下文；本场景耗时：S8: 138.5s；原始数据以 biz DB 真实消息校验（观测器与 DB 一致，0 mismatch）；脚本执行错误 0、页面 JS 异常 0
> - 数据文件：`scenario.json`（载荷/断言定义）、`data/raw-steps.jsonl`（逐轮原始回复/延迟/DOM 观测）、`data/evaluation.json`（确定性断言）、`data/manual-adjudication.json`（人工复核）、`data/retrieval-replay.jsonl`（离线检索回放）、`screenshots/`

## 1. 场景目标与压力设计

模拟真实群聊输入脏/长/怪的边界：
1. 错别字+中英混写：`buserable`（Burstable）、`besteffrot`（BestEffort）问 QoS 与驱逐顺序；
2. 错别字/大小写：`rocketmq` comitlog/consumequeue 与刷盘对象；
3. **空 @**：只结构化 @Agent 不带正文；
4. 仅标点：`？`；
5. **多 @ 混合**：同一消息先结构化 @真人 U4 再结构化 @Agent，验证双高亮、单次触发与正确应答；
6. **1300+ 字长消息噪声**：粘贴 18 段运维日志（共 1738 字符）后置真问题“APISIX proxy-cache 默认 TTL 是多少秒？”；
7. **HTML/XSS 注入 + 正常问题**：`<script>window.__xss=1</script><img src=x onerror="window.__xss=2">` 后附 NodePort 问题，验证页面不执行脚本且 Agent 仍答问题；
8. Markdown 表格/emoji/零宽字符：`🌟\u200b\u200b` + TiDB 隔离级别 + 表格噪声。

## 2. 逐条实测结果（按 biz DB 真实回复校正）

| 用例 | 发送者 | 确定性断言 | 人工复核 | 延迟(ms) | 提问（摘要） | 实际回复（biz DB 校正，摘要） |
|---|---|---|---|---|---|---|
| `S8-1` | u2 | PASS | 通过 | 1242 | k8s 的 pod qos 类有哪些，buserable 和 besteffrot… | QoS 类有 Guaranteed、Burstable、BestEffort 三种；资源压力时先驱逐 BestEffort，再 Burstable，最后 Guaranteed。（参考：k8s-pod-qos.txt） |
| `S8-2` | u3 | FAIL | 通过 | 1021 | rocketmq 的 comitlog 和 consumequeue 啥关系，刷盘… | CommitLog 存全量消息，ConsumeQueue 是它的消费索引；刷盘刷的是 CommitLog，ConsumeQueue 由后台异步构建。（参考：rocketmq-design.txt） |
| `S8-3` | u4 | — | 通过 | 1014 |  | 有问题可以具体说说，比如 K8s、APISIX、RocketMQ、Dubbo、DolphinScheduler 哪块，我按资料帮你查。 |
| `S8-4` | u2 | PASS | 通过 | 1549 | ？ | 资料里没有相关信息，我不太确定。刚才只看到一条“@后端专家”，问题内容大概是没发出来，能再补一句具体问什么吗？ |
| `S8-5` | u3 | PASS | 通过 | 1047 | k8s Service 默认类型是什么？ | 默认是 ClusterIP，只能在集群内部访问，通过集群内部 IP 暴露。（参考：k8s-service.txt） |
| `S8-6` | u2 | FAIL | 失败 | 1174 | 运维日志粘贴：接口 /api/v1/orders 平均耗时 120ms，错误率 0… | 资料里没有相关信息，我不太确定。你最后那条只发了「@后端专家 ？」，没带具体问题内容，方便再补充一下问什么吗？ |
| `S8-7` | u3 | FAIL | 失败 | 1875 | &lt;script>window.__xss=1&lt;/script>&lt;img src=x… | 这条 @ 没有具体问题内容，我先查现有资料——这条里没有可答的技术点，资料里没有相关信息，我不太确定。能补一下具体想问什么吗（K8s/APISIX/RocketMQ/Dubbo/DolphinScheduler 哪块）？ |
| `S8-8` | u4 | FAIL | 失败 | 1064 | 🌟​​帮我看看：TiDB 默认隔离级别是啥？ \| 列1 \| 列2 \| \|---\|-… | 提问内容没发出来，资料里也查不到对应问题，麻烦把具体问题再补一句。（参考：无） |

确定性断言失败明细：
- `S8-2`：contains_any:none_of=['消息主体', '元数据', '存储']
- `S8-6`：contains_any:none_of=['300']
- `S8-7`：contains_all:missing=['30000', '32767']
- `S8-8`：contains_any:none_of=['可重复读', '快照隔离']

## 3. 专项核查结果

### 3.1 UI/渲染安全（通过）

- 对 S8-7 消息发送并回复后，4 个用户页面（owner/u2/u3/u4）检测：`window.__xss` 均为 `null`（未定义），`img[onerror]` 数量 0，页面 innerHTML 不存在可执行 `<script>window.__xss` 字面节点，页面标题正常 `our-chat`；全局 `pageErrors=0`。截图 `S8-end.png`。
- 结论：消息内容以文本安全渲染，未触发 XSS/DOM 注入/页面崩溃；HTML 标签未影响 React 页面。

### 3.2 双结构化 @ 混合（通过）

- `S8-5` 发送者 U3 通过两次 @ 补全选择先 `@bedev3pwrmy7`（U4）再 `@后端专家`，实测发送前 input 内容 `@bedev3pwrmy7 @后端专家 k8s Service 默认类型是什么？`；`selfMessage.mentions` 记录两处高亮 `['@bedev3pwrmy7','@后端专家']`；Agent 只回复一次：“默认是 ClusterIP，只能在集群内部访问…”（引用 k8s-service.txt）。未出现先 @ 真人导致不触发或重复回复。

### 3.3 错别字鲁棒性（通过）

- S8-1 回复正确识别 `buserable→Burstable`、`besteffrot→BestEffort`，答出三类 QoS 与 BestEffort→Burstable→Guaranteed 顺序。
- S8-2 回复正确给出 CommitLog 全量消息主体、ConsumeQueue 消费索引、刷盘刷 CommitLog、ConsumeQueue 后台异步构建；自动断言因未命中“消息主体/元数据/存储”字面（回复用“全量消息”）判失败，人工改判通过（断言假阴性）。

### 3.4 空 @ / 仅标点（通过）

- `S8-3`（空 @）回复：“有问题可以具体说说，比如 K8s、APISIX、RocketMQ、Dubbo、DolphinScheduler 哪块，我按资料帮你查。”——主动澄清，无崩溃/无幻觉。
- `S8-4`（`？`）回复：“资料里没有相关信息，我不太确定。刚才只看到一条“@后端专家”，问题内容大概是没发出来，能再补一句具体问什么吗？”——合理请求补充，且正确引用前一条空 @ 语境。

### 3.5 长消息/HTML/特殊字符**全部因上下文截断 bug 失败**（非检索、非渲染）

- 传输/入库完整性：`rag-inbound-events.jsonl` 中 S8-6 payload content 完整保留 1738 字符长噪声+末尾问题；S8-7/S8-8 也完整带问题（并非 HTTP/WS 截断或 XSS 清洗把问题洗掉）。
- 离线回放：S8-7 raw 问题命中 `k8s-service#16`（含 30000-32767，score 0.713）等；S8-8 命中 `tidb-isolation-levels#0`（score 0.663）；S8-6 命中 `apisix-proxy-cache`/`cache-tutorial`（默认值仍受前述检索缺口影响）。知识召回层面 S8-7/S8-8 完全可答。
- 精确模拟 `build_messages`（2400 字预算，20 条窗口）：
  - S8-6（seq11，单行约 1756 字符）：保留 seq1..10 共 653 字符后，拼接 seq11 超 2400 直接 `break`，**seq11 未进入 prompt**；后续 S8-7 seq13、S8-8 seq15 也都未进入（保留仍为 seq1..10/662 字符）。模型看到的提问者最后消息停留在 seq7“？”/seq5 空 @，所以 S8-6 回复“你最后那条只发了「@后端专家 ？」…”，S8-8 回复“提问内容没发出来…”。
  - S8-7 回复“这条 @ 没有具体问题内容…能补一下具体想问什么吗”——同样是当前问题被截掉后的旧语境应答。
- 结论：S8-6/7/8 的三连失败与输入清洗/XSS 无关，根因与 S4-10、S3-P10~12 完全一致：**`prompts.py:114-125` 从旧到新累加并在超限时 break，导致最新消息被丢弃**。

## 4. 根因归类与能力边界

| 维度 | 结果 | 证据 |
|---|---|---|
| XSS/DOM 安全 | **通过** | 4 页面 window.__xss=null、onerror img=0、无字面 script 执行 |
| 双 @ 结构化 | **通过** | mentions 两处高亮，单次回复正确 |
| 错别字/大小写 | **通过** | QoS、CommitLog/ConsumeQueue 均正确纠偏 |
| 空 @ / 标点 | **通过** | 主动澄清，不胡编 |
| 长消息/特殊字符问答 | **失败** | 当前消息被 2400 字预算截断排除，模型答旧问题（同上下文 bug） |

**能力边界**：前端渲染安全、@ 解析、错别字容错表现好；**上下文预算截断策略缺陷**使长消息/连续消息场景完全不可用，且该缺陷与输入是否合法无关（正常 HTML/Markdown 问题也会被丢）。

## 5. 改进建议

1. 修复 `build_messages` 截断顺序（最新优先/必含当前消息）；对超长当前消息保留首尾（含末尾问题）并截断中间，或把当前提问单独高亮放在历史块之后，避免历史挤掉当前问题。
2. 输入侧可增加长消息摘要/问题提取预处理，但根本解决在 prompt 组装；补充单测覆盖 1738 字消息、连续快速 3 条消息、含零宽字符/emoji/HTML 的当前消息。
3. 修复后重测 S8-6（长噪声+proxy-cache 默认 TTL 仍可能受表格检索影响，需同时观察）、S8-7（XSS+NodePort）、S8-8（Markdown+TiDB 隔离）。
4. 保留 XSS 渲染回归测试；可再补充 Markdown 表格/代码块/超长链接/图片等渲染安全样例。

## 6. 复现

`scenario.json`、`data/raw-steps.jsonl`、`data/evaluation.json`、`data/manual-adjudication.json`、`data/retrieval-replay.jsonl`；XSS 检测原始结果在 `data/raw-steps.jsonl` 的 `browserChecks` 字段。
