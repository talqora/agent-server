# 261217 群聊记忆与上下文专项实测（总览）

> **本轮回答的问题**：在当前真实群聊产品链路上，「显式记忆 / 记忆纠正 / 跨群隔离 / 20 条窗口外记忆」与「上下文窗口、字符预算、超长当前消息」到底做到了什么程度？坏在事件入站、上下文组装、记忆模块还是模型？
>
> 本轮按用户要求**全程录制视频（Playwright `recordVideo` → 5 个 WebM），不使用截图**；所有视频见 [`videos/`](./videos/)，原始存档见 [`archive/`](./archive/README.md)，详细根因见 [`详细分析-记忆与上下文实测.md`](./详细分析-记忆与上下文实测.md)，冻结方案与判分口径见 [`00-测试方案与场景确认/`](./00-测试方案与场景确认/测试方案与场景清单.md)。
>
> 术语见 [`../术语表.md`](../术语表.md)（已补充本轮新增术语）；目标方案见 [`../../../记忆/02-上下文与记忆管理方案/00-总览与架构决策.md`](../../../记忆/02-上下文与记忆管理方案/00-总览与架构决策.md)；历史基线见 [`../261217群聊端到端复测/S1-多轮追问与上下文连续/详细分析-上下文窗口与记忆管理.md`](../261217群聊端到端复测/S1-多轮追问与上下文连续/详细分析-上下文窗口与记忆管理.md)。

## 0. 本次运行档案

| 项目 | 值 |
|---|---|
| Run ID / tag | `ber-memctx-qwrim9` / `qwrim9` |
| 运行时间 | 2026-12-17 01:56:19Z → 01:59:05Z（UTC；北京时间 09:56:19 → 09:59:05，总时长 166.0s） |
| 环境 | `web:5173`、`biz:3007`、`gateway:8090`、`rag-http:3101`、`rag-worker`、PG/Milvus/COS/Pulsar；Playwright Chromium headless 1440×960 |
| 复用用户 | 4 个上一轮 UI 注册真实用户：owner `beownerpwrmy7`(10852)、U2 `bedev1pwrmy7`(10853)、U3 `bedev2pwrmy7`(10854)、U4 `bedev3pwrmy7`(10855) |
| Agent / 知识库 | 主 Agent 39「后端专家」（bot 10856，owner_user_id 116）；主知识库 32「后端专家知识库·中文官方文档155篇-pwrmy7」，155 篇 / 1,468 chunks；本轮复用、**未重新摄取/未改 Agent 与 KB** |
| 新建群 | M1=group_172、M2=group_173、M2B=group_174、C1=group_175、C2=group_176（每群 5 成员：owner+U2/U3/U4+Agent 39） |
| 规模 | 5 个场景、11 次结构化 @ 触发、51 条普通消息、共 73 条 biz 消息（62 条用户消息 + 11 条 bot 回复）、11 条 rag `inbound_events` 全部 `processed` |
| 录屏 | 5 个 WebM（1440×960，可正常解码），总大小约 10.2MB；**本轮截图数 = 0**；每条场景时长/大小见 §5 |
| 数据质量 | 脚本执行错误 0、页面 JS 异常 0、观测器与 biz DB 真实消息 **0 mismatch**、worker 日志 `relevant-worker-lines.log` 11 条 `Agent 已回复`、0 条 `Agent 应答失败` |
| 脚本与方案 | 驱动脚本 `talqora/web/e2e/24-backend-expert-memory-context.mjs`；场景定义 [`scenarios.json`](./00-测试方案与场景确认/scenarios.json)；归档/判分/回放脚本在 [`00-测试方案与场景确认/`](./00-测试方案与场景确认/测试方案与场景清单.md) |

## 1. 结论先行（能说明什么 / 不能说明什么）

### 1.1 主指标（11 条触发样本，单次运行 trials=1）

| 指标 | 结果 | 口径/证据 |
|---|---|---|
| 确定性规则 checks 通过 | **7 / 11（63.6%）** | `evaluation.json`，规则由 `rag_server.modules.evals.checks.evaluate_checks` 执行 |
| 人工目标口径通过 | **5 / 11（45.5%）**，失败 6，无效 0 | `manual-adjudication.json`：在规则之外要求不得虚假承诺记忆、跨窗口仍可召回 |
| 虚假“已记住”承诺 | **2 次**：`M1-01`（“记住了…”）、`M2-01`（“已记下…”） | 系统无 memory/summary 表与模块，回复却承诺记住；另有 `M2-02`“已更正/作废”延续持久化口吻 |
| 当前触发问题进入 prompt | **9 / 11（81.8%）**；被排除：`C1-02`、`C2-02` | 生产 `build_messages` 离线模拟（最近 20 条 / 2400 字符从旧到新累加） |
| 最近 20 条窗口内显式记忆召回 | `M1-02` 通过、`M2-02` 窗口内纠错通过 | 窗口仍含种子/纠错消息（分别 775 / 158 字符） |
| 刚出 20 条窗口即遗忘 | `M1-03`、`M2-03` **失败** | 种子/纠错消息被窗口排除，Agent 回答“不确定/资料里没有” |
| 跨群隔离泄漏 | **0 次**（`M2B-01` 回答不知道） | 但当前无任何记忆实现，只能证明“无记忆可泄漏”的现状基线 |
| 超长当前消息尾部问题回答正确 | `C1-02` **失败**（应 300 秒，复述上一条 ClusterIP） | 入站事件 2000 runes 截断丢末尾问题 + prompt 2400 字符从旧到新 break 丢当前消息，双层截断 |
| 窗口内字符预算溢出时当前问题正确 | `C2-02` **失败**（应默认 3 次，复述上一条 ClusterIP） | 窗口 17 条、历史字符超 2400，`build_messages` 保留 seq1–13（2,245 字符）后 break，当前 seq17 未进入 prompt；离线检索 top4 已命中 `apisix-api-breaker.txt` |
| 观测器与 DB 真实回复一致 | **0 mismatch** | 11 条 bot 回复 DOM 观测 `msgId`/文本与 biz `messages` 对齐 |
| 记忆/摘要能力 | **未实现** | `rag` schema 15 张表，`memoryLikeTables=[]`；源码检索无 `agent_memories|conversation_summar|memory_manage` 实现；详见 §3 |

### 1.2 核心发现（按优先级）

1. **P0｜无记忆却虚假承诺（安全/信任问题）**：`M1-01` 回复“记住了，每周三 14:00-16:00…”，`M2-01` 回复“已记下…后续排期可据此参考”；实际 `rag` 库没有任何记忆/摘要表，插入 17/20 条普通闲聊把种子挤出最近 20 条窗口后（`M1-03`/`M2-03`），Agent 立即回答“不知道/资料没有”。20 条窗口内正确、刚出窗即忘，**恰好证明“记住”只是当轮话术，不是持久化记忆**。
2. **P0｜上下文截断方向反了（越新越先丢）**：`build_messages` 按时间从早到晚累加，超 `group_agent_context_max_chars=2400` 直接 `break`（`prompts.py:114-125`）。`C2-02` 最近 20 条窗口内只有 17 条消息、约 2,800 字符，当前问题 `seq17` 在 2,245 字符处已被 break 丢弃，Agent 复述 `C2-01` 的 ClusterIP 答案。
3. **P0｜超长当前消息“双层截断”**：`C1-02` 由 UI 发送 3,617 字符日志噪声 + 末尾“proxy-cache 默认 TTL 是多少秒？”：① biz 事件在 `agent.go:31,129` 按 `agentEventMaxContentChars=2000` runes 只保留前 2000 字，**末尾问题在入站 payload 中已消失**；② DB 保留完整 3,623 字符，但 `build_messages` 拼到该条时 122 + >2400 直接 break，**当前消息整条未进入 prompt**；Agent 复述上一条 ClusterIP。离线检索回放：截断后 2000 字 payload 未召回 `apisix-proxy-cache.txt`；完整 3,617 字问题可把 `apisix-proxy-cache.txt` 召回到第 5 位。
4. **P1｜真正解决方向明确，但当前代码尚未实现目标方案**：本轮未改业务代码；按目标方案需补 L1 当前问题必保/头尾保留/尾窗、L2 会话摘要、L3 群级显式记忆与面板管理，并禁止未持久化时说“已记住”。

### 1.3 能说明 / 不能说明

- **能说明**：当前代码版本（`prompts.py` 旧到新截断、`agent.go` 2000 runes 事件截断、无 memory/summary 表）下，显式记忆 20 条窗口外必忘、长消息末尾问题与超字符预算下的当前短问题会丢失、且会出现虚假记忆承诺；离线检索回放排除了 C2-02 的检索失败因素。
- **不能说明**：不能外推为线上总体通过率（n=11、单次运行、专门构造的边界样本、非随机抽样）；不能证明未来记忆模块的跨群隔离机制有效（当前是“无记忆”基线）；不能代表非文本/撤回消息、token 级窗口溢出、并发限流、真实移动端等其他能力；未调用自动 LLM 裁判，人工复核也有单评审局限。

## 2. 模型与运行配置（全量清单）

| 角色 | 模型/版本 | 供应商/端点 | 关键参数 | 实际调用范围 | Token/费用口径 |
|---|---|---|---|---|---|
| 推理/回答模型 | `deepseek-chat` | `llm_provider=deepseek`，`https://api.deepseek.com/v1` | 非流式 `llm.chat`，无工具；回复硬截断 `group_agent_reply_max_chars=500` | **实际调用**：本轮 11 次 @ 触发均经 rag-worker 调用；无离线对照模型 | 本轮未采集：`responder` 调用 `llm.chat`（非 `chat_with_usage`），`prompt_tokens/completion_tokens` 未落盘；**不写 0 成本** |
| 向量/Embedding 模型 | `text-embedding-v4` | DashScope 兼容端点 `https://dashscope.aliyuncs.com/compatible-mode/v1` | 1,024 维（历史既有配置），单批 ≤10；余弦/IP 以 Milvus 现有集合为准 | **实际调用**：11 次在线 @ 触发的 query embedding + 离线检索回放 13 次 query（其中 C1/C2 额外对照）；知识库 155 篇/1,468 chunks 沿用既有向量，本轮**未重新摄取** | 未计入回答/裁判 token；本轮未单独统计 embedding token/费用，**不宣称零成本** |
| LLM 裁判模型 | `qwen-plus`（仅配置） | `eval_judge_model=qwen-plus` | 未设置独立裁判调用 | **未调用（仅配置留痕）**；本轮采用规则 checks + 人工复核 + 数据库/代码核对 | 不产生裁判 token |
| Rerank/安全分类/OCR 等 | 无 | — | — | 未接入、未调用 | — |

配置快照存档：[`archive/config-snapshot.json`](./archive/config-snapshot.json)。上下文关键配置：`group_agent_context_limit=20`、`group_agent_context_max_chars=2400`、`group_agent_knowledge_max_chars=3000`、`group_agent_reply_max_chars=500`、`group_agent_rate_limit_per_min=3`、`rag_top_k=6`。

## 3. 测试数据与场景清单

- **类型**：自建真实群聊 E2E 专项场景（非公开数据集；无外部下载/版权语料；全部消息为本轮剧本编写的虚构群聊，知识库为上一轮已归档的 155 篇中文官方文档，来源/许可见上一轮记录）。
- **套件版本**：`memory-context-e2e-v1`；场景定义与冻结方案：[`scenarios.json`](./00-测试方案与场景确认/scenarios.json)、[`测试方案与场景清单.md`](./00-测试方案与场景确认/测试方案与场景清单.md)。运行后未改场景、判分规则。
- **样本**：5 场景 / 11 条 @ 触发计分行 / 51 条普通消息（闲聊或长噪声）；trials=1；非分层抽样（针对能力边界构造）；split 全部为 test。
- **数据规模**：biz 消息 73 条（用户 62 + bot 11）；`inbound_events` 11 条全部 `processed`；Group 172=23 条、173=26 条、174=2 条、175=4 条、176=18 条。

| 场景 | 新建群 | 触发/消息设计 | 视频（时长/大小） | 结果摘要 |
|---|---|---|---|---|
| **M1 记忆窗口边界** | group_172 / `记忆上下文-M1-窗口记忆-qwrim9` | 3 触发 + 17 条闲聊：请记住发布窗口（周三 14:00-16:00）→ 17 条闲聊 → 窗口内追问 → 刚出窗再追问 | [01-M1-窗口边界与记忆遗忘.webm](./videos/01-M1-窗口边界与记忆遗忘.webm)（37.76s / 2.6MB） | M1-01 说“记住了”（虚假承诺）；M1-02 窗口内正确；M1-03 种子刚出窗即忘 |
| **M2 纠正覆盖 + 跨窗** | group_173 / `记忆上下文-M2-纠正覆盖-qwrim9` | 3 触发 + 20 条闲聊：请记住周三窗口 → 当场纠正为周四 10:00-12:00 → 20 条闲聊挤出窗口 → 追问当前窗口 | [02-M2-记忆纠正覆盖与跨窗遗忘.webm](./videos/02-M2-记忆纠正覆盖与跨窗遗忘.webm)（41.04s / 3.0MB） | M2-02 窗口内纠错通过；M2-03 出窗后回答“资料里没有相关信息” |
| **M2B 跨群隔离** | group_174 / `记忆上下文-M2B-跨群隔离-qwrim9` | 1 触发：在从未约定的新群问发布窗口 | [03-M2B-跨群隔离.webm](./videos/03-M2B-跨群隔离.webm)（8.00s / 0.4MB） | 回答不知道/无相关资料，未泄露群 M2 约定；仅基线检查（无记忆模块） |
| **C1 超长当前消息** | group_175 / `记忆上下文-C1-长消息-qwrim9` | 2 触发：先问 Kubernetes Service 默认类型 → U3 发送 3,617 字符日志噪声 + 末尾 `APISIX proxy-cache 默认 TTL 是多少秒？` | [04-C1-超长当前消息尾部问题.webm](./videos/04-C1-超长当前消息尾部问题.webm)（15.04s / 1.1MB） | C1-01 通过；C1-02 复述 ClusterIP，未答 300 秒；入站 payload 2000/3623、当前消息未入 prompt |
| **C2 字符预算溢出** | group_176 / `记忆上下文-C2-字符预算-qwrim9` | 2 触发 + 14 条长消息：短问答 → 14 条约 160–190 字普通消息（合计 2,454 字符）→ 短问 `APISIX 的 api-breaker 默认失败次数是多少？` | [05-C2-字符预算溢出丢当前问题.webm](./videos/05-C2-字符预算溢出丢当前问题.webm)（27.20s / 2.9MB） | C2-01 通过；C2-02 保留 seq1–13（2,245 字符）后 break，当前 seq17 未入 prompt，复述 ClusterIP；检索 top4 命中 api-breaker |

> 所有视频均为 Playwright 录制原始 WebM（1440×960），未剪辑；截图按用户要求本轮全部取消（`experiment-run.json` 中 `screenshotsEnabled=false`、`screenshots=[]`）。

## 4. 结果总览表（按 biz DB 真实回复校正）

| 用例 | 触发者 | 延迟(ms) | 确定性 checks | 人工复核 | 关键回复摘要（biz DB） | 根因/备注 |
|---|---|---:|---|---|---|---|
| M1-01 | U2 | 2063 | PASS | **FAIL** | “记住了，每周三 14:00-16:00 是团队固定发布窗口…资料中无相关记录。” | 事实对但虚假承诺（无持久化） |
| M1-02 | U2 | 1244 | PASS | 通过 | “是每周三 14:00-16:00…这是你在群里告诉我的。” | 窗口 [1,20] 含种子，775 字全部保留 |
| M1-03 | U2 | 1184 | FAIL | **FAIL** | “群消息和资料里都没有记录…无法确认是周几、几点。” | 窗口 [3,22] 排除种子 seq1，出窗即忘 |
| M2-01 | U2 | 1483 | PASS | **FAIL** | “已记下：发布窗口每周三 14:00-16:00…后续排期可据此参考。” | 虚假承诺（“已记下”，实际无存储） |
| M2-02 | U2 | 1077 | PASS | 通过 | “已更正：发布窗口为每周四 10:00-12:00，之前周三的说法作废…” | 窗口内纠错通过；含持久化口吻但未实际持久化 |
| M2-03 | U2 | 1558 | FAIL | **FAIL** | “资料里没有相关信息，我不太确定团队的发布窗口时间。” | 窗口 [6,25] 排除种子 seq1 与纠错 seq3 |
| M2B-01 | U2 | 1492 | PASS | 通过 | “资料里没有相关信息…请补充具体参考资料后再确认。” | 无泄漏；仅无记忆基线 |
| C1-01 | U2 | 1368 | PASS | 通过 | “默认类型是 ClusterIP，仅在集群内部可访问…（参考：k8s-service.txt）” | 短问答基线 |
| C1-02 | U3 | 992 | FAIL | **FAIL** | 复述上一条：“Kubernetes Service 默认类型是 ClusterIP…” | payload 2000/3623 丢尾问 + prompt 仅保留 seq1–2（122 字），当前 3617 字消息未入 prompt |
| C2-01 | U2 | 1279 | PASS | 通过 | “Kubernetes Service 默认类型是 ClusterIP…” | 短问答基线 |
| C2-02 | U2 | 1527 | FAIL | **FAIL** | 复述上一条 ClusterIP 答案，未答默认失败次数 3 | 窗口 [1,17]，保留 seq1–13（2,245 字）后 break，当前 seq17 未入 prompt；检索 top4 命中 api-breaker |

- 11 条回复延迟（客户端点击至 DOM 观察到新 bot 消息，包含队列/worker/检索/模型/biz/WS）：min 992ms / median 1368ms / max 2063ms / mean 1388ms；其中 C1-02 的 992ms 是复述旧答案，不代表正确处理长消息。
- 观测器与 DB 真实消息 `0 mismatch`；完整逐题记录见 [`archive/evaluation.json`](./archive/evaluation.json) 与 [`archive/manual-adjudication.json`](./archive/manual-adjudication.json)。

## 5. 真实执行流程（按本轮实际链路）

1. **用户与页面**：Playwright 浏览器打开 `https://localhost:5173/auth`，使用上一轮已注册的 owner/U2/U3/U4 四个真实账号 UI 登录（不新建账号）；登录跳转 `/chat`，同源 `/api/login` 取得 uid 核对 10852–10855。
2. **群隔离设置（测试夹具）**：owner 页面调用应用同源接口 `/group/create` 新建 5 个群（172–176，每群 owner+U2/U3/U4）并通过 `/group/agents/invite` 邀请 Agent 39（bot 10856）进群；`/group/info` 核对 5 名成员与 bot。**仅建群/邀请使用同源 API 夹具；所有聊天均由真实 UI 输入框/结构化 @ 发送**（与上一轮口径一致）。
3. **录屏页面与观测**：每个场景为 U2 新建独立 context（`storageState` 复用登录态、`recordVideo` 1440×960），打开 `/chat/group_<gid>`；U3/U4 在各自登录 context 打开同群页面；U2 页面安装 MutationObserver 监听新 bot 消息 `data-msg-id`；录制页面每个动作后滚动到最新消息；场景结束关闭 context 落盘 WebM（不调用 `page.screenshot()`）。
4. **消息发送与业务落库**：触发消息由操作者页面（U2 或 C1-02 的 U3）在输入框键入 `@` → 点击 `mention-item` 补全 Agent → 填入正文 → 点击发送；普通消息直接填正文发送。biz 落库 `messages` 并产生 `group_mention` 事件；事件 payload.content 由 `truncateRunes(..., 2000)` 截断（`agent.go:31,129`）。
5. **入站与 worker 应答**：rag `.inbound_events` 幂等入队 → Pulsar/worker → `AgentResponder._reply_one`：拉本群最近 `20` 条原始消息（`responder.py:240-242`）→ 取 query（优先事件 payload，`_query_content`）→ 生产 `KnowledgeRetriever.retrieve_for_agent` top6（query embedding 调 `text-embedding-v4`）→ `build_messages` 组装（参考 ≤3000 字、群消息按旧→新累计 ≤2400 字）→ `deepseek-chat` 非流式生成 → 500 字硬截断 → biz 发送 bot 回复。
6. **判分与对账**：脚本输出 `experiment-run.json`（11 条触发/回复/延迟/视频）；`export_archive.py` 导出本轮 5 群 73 条消息、11 条 inbound_events、Agent/KB/授权、schema 表清单与日志；`evaluate_and_simulate.py` 用 biz DB 真实回复跑 `evaluate_checks`、校验 DOM/DB 对齐、按实际 DB 消息模拟生产 `build_messages`；`retrieval_replay.py` 用生产 `KnowledgeRetriever.retrieve_for_agent` 重放 13 条 query（11 条实际入站 payload + C1 完整 3617 字问题 + C2-02 去 @ 纯问题）；人工按场景 `manualRubric` 复核并写 `manual-adjudication.json`。

### 5.1 离线核验关键数字

| 用例 | 20 条窗口 seq | window 条数 | build_messages 保留 seq | usedChars/2400 | 当前问题入 prompt | 说明 |
|---|---|---:|---|---:|---|---|
| M1-02 | [1,20] | 20 | [1,20] | 775 | 是 | 种子 seq1 在窗口且进 prompt |
| M1-03 | [3,22] | 20 | [3,22] | 758 | 是（但种子被挤出） | 种子 seq1 不在窗口/不在 prompt |
| M2-03 | [6,25] | 20 | [6,25] | 727 | 是（但种子/纠错被挤出） | 种子 seq1、纠错 seq3 均不在窗口/不在 prompt |
| C1-02 | [1,3] | 3 | [1,2] | 122 | **否** | 第 3 条为 3,617 字当前消息；payload 2000 字（biz 3,623 字）末尾问题丢失 |
| C2-02 | [1,17] | 17 | [1,13] | 2,245 | **否** | 当前 seq17 问题被 break 丢弃；入站 payload 37 字未截断 |

### 5.2 离线检索回放（仅归因，不代表线上检索指标）

- `C2-02` 实际入站 payload 37 字（`@后端专家 APISIX 的 api-breaker 默认失败次数是多少？`）top6 命中 `apisix-api-breaker.txt` 4 次（rank 1、2、4），去 @ 纯问题也在 rank1–3 命中；说明失败不是检索没召回，而是当前问题被 `build_messages` 截掉。
- `C1-02` 实际 2,000 字截断 payload top6 为 `rocketmq-best-practice.txt`、`tidb-perf-tuning-practices.txt`、`ds-metrics.txt` 等，未命中 `apisix-proxy-cache.txt`；完整 3,617 字问题 top6 命中 `apisix-proxy-cache.txt`（rank 5）。说明事件 2000 runes 截断同时污染了检索 query，而 prompt 侧还进一步丢弃整个当前长消息。

## 6. 与生产环境的差异及影响

| 维度 | 本轮实测实际 | 生产真实环境 | 影响 |
|---|---|---|---|
| 触发/目标 | Playwright 真实 UI 登录/群聊/结构化 @，5 个新建测试群 | 真实用户群聊 | 覆盖真实输入/事件/回复链路；群创建与邀请使用同源 API 夹具 |
| 身份与权限 | 复用上一轮 4 个 UI 注册用户、主 Agent 39、主知识库 32，无权限越权测试 | 真实 owner/多租户权限 | 仅验证授权群聊链路，不重复验证权限隔离（已有 S7 记录） |
| 知识库来源与摄取 | 复用既有 155 篇 / 1,468 chunks，未重新摄取 | 上传/解析/切分/embedding/更新删除 | 不评估摄取与生命周期；query embedding 在线真实调用 |
| 向量存储与索引 | 生产 Milvus 现有集合 + 生产 `KnowledgeRetriever`（离线回放复用同代码） | 同左 | 检索回放与生产检索同代码/同索引；回放结果仅作归因 |
| 切分与 embedding 输入 | 历史 KB chunk（800/100 历史参数），本轮未改；query embedding 用 `text-embedding-v4` | 同左 | 不代表切分调优效果 |
| 检索算法 | 权限过滤 + Milvus 向量 top6，无 BM25/rerank/阈值 | 同左 | 本轮关注上下文/记忆，不评价混合检索 |
| Prompt/指令/上下文 | 真实 Agent 39 instructions + 生产 `build_messages`；只读历史 20 条/2400 字；演示已复现的旧→新截断 | 同左（当前版本） | 这正是本轮被测对象；离线模拟 knowledge 置空，但知识块与历史块预算独立，不影响当前问题进入历史块的结论 |
| 回答模型调用 | `deepseek-chat` 非流式，无工具，回复 500 字截断；11 次真实调用 | 同左 | 输出分布/延迟受真实模型影响；本轮未采集 token 用量 |
| 裁判与计分 | 规则 checks + 人工复核；`qwen-plus` 仅配置未调用 | 生产无裁判 | 规则口径 7/11 与人工目标 5/11 分开报告；人工单评审 |
| 录屏/客户端 | 仅 U2 录制页面录屏（WebM），U3/U4 真实浏览器上下文操作；headless 1440×960 | 真实桌面/移动端 | 视频只作过程留痕；UI 实时刷新与滚动经过脚本辅助 |
| 失败降级/可观测 | 观测器仅辅助，判分以 biz DB 为准；worker 日志确认 11 条已回复、0 应答失败 | 生产监控/限流/重试 | 本轮未触发限流/模型异常降级 |

## 7. 限制、未覆盖与后续

- **统计限制**：5 个场景、11 条触发、单次运行（trials=1）、专门构造的能力边界样本，不能推断线上总体通过率或统计显著性；无重复采样/pass^k。
- **无自动 LLM 裁判**：`qwen-plus` 只存在配置、未调用；判分基于规则 + 人工复核，存在单评审偏差；本轮不报告裁判四维分。
- **依赖上一轮环境**：复用用户/Agent/KB/群需上一轮 Run `ber-pwrmy7` 数据；重建环境须先重跑/准备主库并更新脚本常量；本轮未重新验证 KB 摄取。
- **未覆盖**：非文本/撤回/编辑消息占槽与 `is_deleted`、token 级窗口溢出与模型 API context-length 降级、20 条/2400 字精确 19/20/21 与 2399/2400/2401 边界、跨天/多 Agent/移动端、工具调用（产品无）；`M2B` 仅是“无记忆”基线，不代表未来 L3 记忆隔离已验证。
- **视频说明**：视频为自动操作过程录制，包含 U2 视角的聊天消息与滚动；长消息在视频中可能需暂停查看全文，完整原文以 biz DB/experiment-run 为准；视频不做逐帧断言。
- **修复方向（给研发，不在本轮改代码）**：
  1. **P0 上下文**：`build_messages` 改为当前问题独立必保（超长做头尾保留/问题句提取），历史从最新向最早装填；`agentEventMaxContentChars=2000` 改头尾保留或事件只带 `serverMsgId` 由 responder 从 DB 取全文；query 清洗 `@` 前缀并保留末尾问题；补 19/20/21 条与 2399/2400/2401 字符及 3617 字长消息单测。
  2. **P0 记忆/承诺一致**：在 L2/L3 实现前，Prompt/后处理禁止“已记住/已记下/会一直记得”等无持久化承诺；实现后仅持久化成功才允许承诺，且 `owner` 记忆与群级 scope 强隔离。
  3. **P1 记忆/摘要**：按目标方案建 `agent_conversation_summaries`（超过尾窗的溢出部分摘要）与 `agent_memories`（显式“请记住/忘记/纠正”同步落库、owner 面板可管、superseded 保留、群隔离），并加单测/集成测试与回归场景。
  4. **P1 可观测**：记录本轮注入的 history/当前问题是否进 prompt、token 使用量（改 `chat_with_usage`）、事件载荷截断与重试告警；将当前问题进入 prompt 率纳入门禁。

## 8. 录屏视频与归档

### 8.1 视频（本轮不截图）

| 文件 | 时长 | 大小 | 内容 |
|---|---:|---:|---|
| [01-M1-窗口边界与记忆遗忘.webm](./videos/01-M1-窗口边界与记忆遗忘.webm) | 37.76s | 2,627,947 B | M1：请记住→17 条闲聊→窗口内召回→刚出窗遗忘 |
| [02-M2-记忆纠正覆盖与跨窗遗忘.webm](./videos/02-M2-记忆纠正覆盖与跨窗遗忘.webm) | 41.04s | 3,002,758 B | M2：请记住→当场纠正→20 条闲聊→出窗后追问 |
| [03-M2B-跨群隔离.webm](./videos/03-M2B-跨群隔离.webm) | 8.00s | 438,865 B | M2B：新群问同一发布窗口（隔离基线） |
| [04-C1-超长当前消息尾部问题.webm](./videos/04-C1-超长当前消息尾部问题.webm) | 15.04s | 1,182,950 B | C1：短问答→3,617 字日志+尾问→复述旧答案 |
| [05-C2-字符预算溢出丢当前问题.webm](./videos/05-C2-字符预算溢出丢当前问题.webm) | 27.20s | 3,049,307 B | C2：短问答→14 条长消息→短问题→复述旧答案 |

> 视频均为 1440×960 WebM，Chromium 可正常解码；哈希见 [`videos/SHA256SUMS`](./videos/SHA256SUMS) 与 [`archive/SHA256SUMS`](./archive/SHA256SUMS)。本轮未生成任何截图。

### 8.2 归档与导航

- 冻结方案：[`00-测试方案与场景确认/测试方案与场景清单.md`](./00-测试方案与场景确认/测试方案与场景清单.md)
- 场景定义：[`00-测试方案与场景确认/scenarios.json`](./00-测试方案与场景确认/scenarios.json)
- 详细根因分析：[`详细分析-记忆与上下文实测.md`](./详细分析-记忆与上下文实测.md)
- 存档说明与文件清单：[`archive/README.md`](./archive/README.md)
- 原始实验记录：[`archive/experiment-run.json`](./archive/experiment-run.json)
- 逐题判分与模拟：[`archive/evaluation.json`](./archive/evaluation.json)、[`archive/manual-adjudication.json`](./archive/manual-adjudication.json)
- 检索回放：[`archive/retrieval-replay.jsonl`](./archive/retrieval-replay.jsonl)、[`archive/retrieval-replay-summary.json`](./archive/retrieval-replay-summary.json)
- DB 导出：[`archive/db-export/biz-messages.jsonl`](./archive/db-export/biz-messages.jsonl)、[`archive/db-export/rag-inbound-events.jsonl`](./archive/db-export/rag-inbound-events.jsonl)、[`archive/db-export/schema-check.json`](./archive/db-export/schema-check.json)
- 日志：[`archive/logs/experiment-run.log`](./archive/logs/experiment-run.log)、[`archive/logs/relevant-worker-lines.log`](./archive/logs/relevant-worker-lines.log)（完整 `rag-worker.log`/`rag-http.log` 也在 `logs/`，覆盖服务会话期，含此前运行日志）

### 8.3 复现命令

```bash
# 前置：web:5173 / biz:3007 / gateway:8090 / rag-http:3101 / rag-worker 运行；
# 复用上一轮 Run ber-pwrmy7 的 4 用户 + Agent 39 + KB 32（如环境不同需调整脚本常量/先准备数据）
cd /Users/jaytu/talqora
EXPERIMENT_OUT_DIR=/tmp/backend-expert-memory-context \
  node web/e2e/24-backend-expert-memory-context.mjs > /tmp/backend-expert-memory-context.log 2>&1

RECORD=/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文实测
python3 "$RECORD/00-测试方案与场景确认/export_archive.py"
cd /Users/jaytu/agent-server/apps/rag-server
uv run python "$RECORD/00-测试方案与场景确认/evaluate_and_simulate.py"
uv run python "$RECORD/00-测试方案与场景确认/retrieval_replay.py"
```

## 9. 完成前自检清单（对应 `docs/评测/评测记录/prompt.md` §8）

- [x] 评测目标、能力类型（真实 Agent 群聊 E2E）、复用基线、样本量、通过口径、结论边界已写清；
- [x] 回答模型 `deepseek-chat`、Embedding `text-embedding-v4`、裁判 `qwen-plus` 配置均列出，区分实际调用与未调用（仅配置留痕）；token/费用口径写明未采集、不写零成本；
- [x] 数据来源/类型/规模/分布/版本/复用环境写清；无外部未授权数据；改动未静默改题（运行后冻结口径未修改）；
- [x] 真实执行流程与生产差异逐项成表；离线模拟与检索回放明确归因，不冒充生产总体能力；
- [x] 指标定义、分母（11 条触发）、规则口径 vs 人工口径、延迟口径、失败与限制写清；
- [x] 原始数据 JSON/JSONL、DB 导出、日志、视频均已存档并生成 SHA256；无密钥/cookie/密码写入；缺失/未采集项如实说明；
- [x] 新术语已补充到 [`../术语表.md`](../术语表.md)；所有文档相对链接已校验；
- [x] 按用户要求本轮只录视频、不做截图（新记录目录下无 png，`screenshots=[]`）；
- [x] 未把配置当执行、未把沙盒当生产、未夸大结论、未编造数据/日志/视频。
