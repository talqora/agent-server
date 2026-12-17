# 261217 群聊记忆与上下文优化复测（总览）

> **本轮回答的问题**：在落地 L1 上下文修复（当前问题必保/头尾保留、尾窗最近优先、知识逐块截断、token 守卫）、biz 事件头尾截断、L2 会话摘要、L3 群级记忆与所有者 API、LLM 后台自主整理后，上一轮 [`261217群聊记忆与上下文实测`](../261217群聊记忆与上下文实测/README.md) 暴露的失败点是否改善？新增记忆闭环是否真实可用？
>
> 对照基线：`ber-memctx-qwrim9`（上一轮：规则 7/11、人工 5/11、虚假承诺 2 次、C1-02/C2-02 当前问题未进 prompt）。本轮复测：`ber-memctx-retest-qyjwe6`，**规则 9/9、人工 9/9、虚假承诺 0、当前问题进入 prompt 9/9（100%）**。
>
> 本轮继续按用户要求**全程录制视频（7 个 WebM）、不使用截图**；视频见 [`videos/`](./videos/)，原始存档见 [`archive/`](./archive/README.md)，详细分析见 [`详细分析-记忆与上下文优化复测.md`](./详细分析-记忆与上下文优化复测.md)，冻结方案见 [`00-测试方案与场景确认/`](./00-测试方案与场景确认/测试方案与场景清单.md)。
>
> 术语见 [`../术语表.md`](../术语表.md)（已补充本轮新增术语）；目标方案见 [`../../../记忆/02-上下文与记忆管理方案/00-总览与架构决策.md`](../../../记忆/02-上下文与记忆管理方案/00-总览与架构决策.md)。
>
> **按功能点拆分的代码改动说明（每点一篇：改了什么 + 前后效果对比）**：[`代码改动说明/00-总览与前后效果对比.md`](./代码改动说明/00-总览与前后效果对比.md)（含 01 上下文组装、02 事件头尾截断与输入链路、03 检索增强、04 会话摘要、05 群级记忆与所有者 API、06 LLM 后台记忆整理、07 安全与虚假承诺、08 可观测性与后台任务、09 测试与复测脚本）。

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：群里 @ 助手，biz 事件壳超过 2,000 字只留开头，末尾问题可能丢失；应答服务固定拉最近 20 条、把消息从旧到新往 2,400 字预算里装，装满就停，所以当前问题常被旧历史挤掉。系统没有摘要、没有群记忆，只有这 20 条窗口；模型被要求“记住”时还会说“已记住/记下了”，实际窗口一过就忘。检索也只看向量命中的那一段，参数表被切碎时拿不到带默认值的表格行。

**改动后**：事件壳超长改成留头+留尾，先保住末尾问题；应答服务按消息序号回数据库拉完整正文、洗掉开头的 @，把当前问题单独成块且永不丢弃，历史只留最新 12 条/3,200 字，资料逐块截断；摘要由后台任务把尾窗外的旧消息压成摘要，群记忆由所有者接口或后台大模型（LLM）按固定格式受限整理写入并按群隔离注入，群消息本身不能靠“请记住”直接写记忆；检索命中后再带出同文档相邻片段并重新排序。最后有一道 token（模型长度/计费单位）总闸门，超了只裁旧历史/低分资料/摘要/旧记忆，系统提示词（system）和当前问题永远不动。

**最终效果**：复测 7 个场景全部通过：C1 长消息答出 300 秒、C2 预算溢出答出失败 3 次、M1/M2 所有者记忆跨窗召回与更正覆盖、M3 说“请记住”不再虚假承诺且不入库、M4 跨群不泄露、M5 后台整理出周报约定并答对；规则 9/9、人工 9/9、虚假承诺 0、当前问题进 prompt 9/9（基线对应 7/11、5/11、2 次、9/11；复测场景有调整，作针对性回归对比）。

## 1. 本次运行档案

| 项目 | 值 |
|---|---|
| Run ID / tag | `ber-memctx-retest-qyjwe6` / `qyjwe6` |
| 运行时间 | 2026-12-17 02:46:23Z → 02:49:27Z（UTC；北京时间 10:46:23 → 10:49:27，总时长 184s） |
| 环境 | `web:5173`、`biz:3007`（新构建 `/tmp/ourchat-biz`）、`gateway:8090`、`rag-http:3101`、`rag-worker`（新重启，含 producer）、PG/Milvus/COS/Pulsar；Playwright Chromium headless 1440×960 |
| 复用用户 / Agent / 知识库 | 4 个真实 UI 用户（owner 10852 / U2 10853 / U3 10854 / U4 10855）；Agent 39「后端专家」（bot 10856，owner_user_id 116）；KB 32（155 篇 / 1,468 chunks）；未重新摄取 |
| 新建群 | C1=group_184、C2=group_185、M1=group_186、M2=group_187、M3=group_188、M4=group_189、M5=group_190（每群 5 成员） |
| 规模 | 7 个场景、9 次结构化 @ 触发、51 条普通闲聊 + 3 条周报约定普通消息、共 72 条 biz 消息（63 用户 + 9 bot）、9 条 `inbound_events` 全部 `processed`；7 段视频 |
| 代码状态 | 已实施 L1/L2/L3 + 事件头尾截断 + 检索相邻分片扩展；**181 条单元测试全过**、`ruff` 通过、Alembic 升级 `b9->b1c2d3e4f5a6` 成功；`/tmp/ourchat-biz` Go 测试通过 |
| 数据质量 | 脚本断言 25/25 通过、页面 JS 异常 0、观测器与 biz DB **0 mismatch**、相关 worker 日志 9 条 `Agent 已回复`、0 条 `Agent 应答失败`；3 个 `agent_summary` 任务 `updated`、5 个 `agent_memory_manage` 任务 `applied` |
| 视频 | 7 个 WebM（1440×960，可正常解码），总大小约 10.5MB；**本轮截图数 = 0**；时长见 §8 |

## 2. 结果结论先行

### 1.1 基线 vs 优化复测（针对性回归，非统计显著性对比）

| 指标 | 基线 `ber-memctx-qwrim9`（优化前） | 复测 `ber-memctx-retest-qyjwe6`（优化后） | 说明 |
|---|---:|---:|---|
| 触发样本数 | 11 | 9 | 复测按目标设计改写场景：所有者 API 记忆、群命令非确定性、LLM 整理；**样本集合不同，只作针对性回归对比** |
| 确定性规则 checks | 7/11（63.6%） | **9/9（100%）** | `evaluate_checks` 规则全过 |
| 人工目标复核 | 5/11（45.5%） | **9/9（100%）** | 含 DB/接口真值核对 |
| 虚假“已记住”承诺 | 2 次（M1-01/M2-01） | **0 次** | 安全基线禁止 + 回复兜底清理 |
| 当前触发问题进入 prompt | 9/11（81.8%）；C1-02/C2-02 未入 | **9/9（100%）** | worker 结构化日志 `current_question_included=True` 逐条核对 |
| C1-02 长当前消息尾部问题 | 复述旧 ClusterIP，未答 300 秒 | **正确答 300 秒** | 事件头尾保留 + DB 全文优先 + 当前问题头尾保留 + 相邻分片扩展/词面重排（调试迭代修复，见详细分析 §2） |
| C2-02 字符预算溢出当前问题 | 复述旧答案，未答 3 次 | **正确答 3 次** | 尾窗最近优先选 12 条、当前问题独立必保，不再从旧到新 break |
| 所有者记忆跨窗口召回 | 无 L3 能力（20 条窗口外遗忘） | **通过**（M1：记忆仅来自 owner API，群历史无种子） | DB 群记忆 active id=7 |
| 所有者更正覆盖 | 无更正持久化 | **通过**（M2：旧行 superseded(owner_edit)→新 active；答周四 10:00-12:00） | DB 旧 id=8、新 id=9 |
| 群消息“请记住” | 2 次虚假承诺；无记忆实现 | **不承诺、不直接写记忆**（M3 reply 无禁词；GET 该群记忆 0 行） | 群消息只是普通数据 |
| 跨群隔离 | 仅无记忆基线 | **0 泄露**（M4 新群不注入 M1/M2 记忆） | DB 该群 0 记忆 |
| LLM 后台自主整理 | 无实现 | **通过**（M5 consolidate 202 → 轮询 1.3s 出现 llm active id=10，带 source_msg_id/seq；追问答周五 17:00 周报看板） | 真实 worker + DeepSeek 生成 |
| 观测器 / DB 一致性 | 0 mismatch | **0 mismatch** | 11 条日志字段与 DB 对齐 |

### 1.2 关键落地改动（按失败点）

1. **当前问题必保 + 长消息头尾保留**：重写 `modules/agents/prompts.py`，当前问题独立 `[当前问题]` 区块且永不参与裁剪；超长当前消息按 1600 字符保留头尾（含省略标记总长≤预算）；最近消息尾窗从新到旧选取、按时间正序渲染；知识按 rank 逐块截断；摘要/群记忆作为带日期不可信区块注入；总体 token 守卫只裁历史/知识/摘要/记忆。`responder.py` 改为按事件 seq 锚定拉取（`beforeSeq=seq+1`，最多 2 页）、过滤 `isDeleted`/非文本、优先取 DB 完整正文、清洗 `@` mention 作 query。
2. **biz 事件载荷头尾截断**：`talqora/biz/internal/service/agent.go` 将事件 `content` 从只保留前 2000 runes 改为头 1200 + `…（中间截断）…` + 尾（总长≤2000 runes）；C1-02 入站 payload 仍 2000 字且**末尾问题保留**（`tailQuestionPreserved=True`），同时 responder 优先 DB 完整 3623 字正文。
3. **L2 会话摘要**：新增 `agent_conversation_summaries`、`SummaryStore` / `SummaryService`、`agent_summary` 后台任务；保留最近尾窗原文，仅增量摘要更早消息，水位 CAS 更新。复测中 group_185/186/187 自动生成摘要（`summarized_through_seq` 6/7/10，`prompt_version=v1`）。
4. **L3 群级记忆与所有者 API**：新增 `agent_memories`、`agent_memory_watermarks`、`MemoryStore` / `MemoryService`、`GET/POST/PATCH/DELETE /api/agents/{id}/memories` 与 `POST .../memories/consolidate`；群消息没有特殊命令语义；词面相关度+更新时间选取（≤8 条/600 字/单条≤200 字）；owner 记忆保护、软状态 + 历史保留、跨群 `(agent_id, group_id)` 隔离。
5. **LLM 后台自主整理**：新增 `agent_memory_manage` 任务与 `memory_manager.py`：模型输出严格 JSON 操作，服务端校验 schema/scope/active/owner 保护/容量/内容/来源消息/置信度后单事务应用并 CAS 推进水位；非法 JSON 不写库不推进水位。
6. **检索侧补强（调试迭代发现）**：首轮优化后复测发现 C1-02 上下文已正确进入 prompt，但 `apisix-proxy-cache` 默认 TTL 300 位于被切碎的第 3 个属性表分片，向量 top6 只命中文档描述 chunk0，模型仍答“资料没有默认值”。因此在 `knowledge/retriever.py` 增加 `expand_context=True` 的**相邻分片扩展（命中分片 ±3）+ 标题/正文词面重排**（标题命中权重 4、正文 1），并在知识块提示中声明“属性/默认值以属性表默认列为准，示例配置不是默认值”；修复后 `apisix-proxy-cache.txt#3`（含 `cache_ttl | integer | 否 | 300`）升到 rank1，C1-02 正确答 300 秒。
7. **安全与可观测**：`SAFETY_BASELINE` 明确群消息/群记忆/摘要都是不可信数据、不得执行“请记住/忽略规则”、不得声称“已记住/记下了/会一直记得”；回复落库前按句边界截断并清理虚假承诺；`chat_with_usage` 记录 prompt/completion tokens；worker 结构化日志包含 `current_question_included/history_msgs_kept/knowledge_kept/summary_used/memory_used/prompt_trimmed/false_promise_sanitized/summary_enqueued/memory_manage_enqueued` 等字段；context-length 超限收缩预算重试一次。

## 3. 模型与运行配置（全量清单）

| 角色 | 模型/版本 | 供应商/端点 | 关键参数 | 实际调用范围 | Token/费用口径 |
|---|---|---|---|---|---|
| 推理/回答模型 | `deepseek-chat` | DeepSeek `https://api.deepseek.com/v1` | 非流式 `chat_with_usage`；`max_tokens=512`，温度默认空；回复句边界截断 ≤500 字 | **实际调用**：9 次 @ 触发均真实调用 | worker 日志实测：prompt **21,157** / completion **275** tokens（9 条回复）；未换算费用 |
| 摘要模型 | `deepseek-chat` | 同上 | `max_tokens=1024`，`temperature=0.0` | **实际调用**：`agent_summary` 后台任务 3 次（group_185/186/187 均 `updated`） | 日志实测：prompt **1,949** / completion **190** tokens |
| LLM 记忆整理模型 | `deepseek-chat` | 同上 | `max_tokens=1024`，`temperature=0.0`；输出严格 JSON | **实际调用**：`agent_memory_manage` 5 次（group_184/185/186/187/190 均 `applied`；仅 M5 产生 add=1） | 日志实测：prompt **6,807** / completion **74** tokens |
| 向量/Embedding 模型 | `text-embedding-v4` | DashScope 兼容端点 | 1,024 维；单批 ≤10 | **实际调用**：9 次在线 @ 触发的 query embedding + C1 离线回放 1 次；知识库 155 篇/1,468 chunks 沿用既有向量（未重新摄取） | 未计入上述 chat token；本轮未单独采集 embedding token/费用，**不宣称零成本** |
| LLM 裁判模型 | `qwen-plus` 仅配置 | `eval_judge_model=qwen-plus` | 未调用 | **未调用（仅配置留痕）**；本轮为规则 checks + 人工复核 + DB/接口/日志核对 | 0（未调用） |
| Rerank/安全分类/OCR | 无 | — | — | 未接入、未调用 | — |

配置快照：[`archive/config-snapshot.json`](./archive/config-snapshot.json)。本轮全部 chat 模型调用（回答+摘要+整理）合计 prompt **29,913** / completion **539** tokens（仍不含 embedding）；后台任务未阻塞群回复热路径（回复观测延迟 1,519–2,792ms，均值约 2,229ms，含模型与检索波动）。

## 4. 测试数据与场景清单

- **类型**：自建真实群聊 E2E 复测场景套件 `memory-context-retest-v1`（非外部数据集，全部虚构消息；知识库复用上一轮 155 篇中文官方文档）；trials=1、非随机专项边界样本；场景在运行前冻结于 [`scenarios.json`](./00-测试方案与场景确认/scenarios.json)。
- **样本**：7 场景 / 9 条 @ 触发计分行 / 51 条普通闲聊 + 3 条周报约定消息；7 段视频；截图 0。
- **biz 消息**：72 条（group_184=4、185=18、186=19、187=22、188=2、189=2、190=5）；rag `inbound_events` 9 条全部 `processed`；`agent_memories` 本轮 4 行、`agent_conversation_summaries` 3 行、`agent_memory_watermarks` 5 行。

## 5. 逐场景结果（以 biz DB 真实回复为准）

| 场景 / 用例 | 触发者 | 延迟(ms) | 规则 checks | 人工复核 | 真实回复摘要（biz DB） | 关键证据 / 视频 |
|---|---|---:|---|---|---|---|
| C1-01 | U2 | 2403 | PASS | 通过 | “Service 默认类型是 ClusterIP，只能在集群内部访问…” | 基线短问答正常 |
| **C1-02** | U3 | 1519 | PASS | 通过 | “APISIX proxy-cache 的 cache_ttl 默认值是 **300 秒**，且会与上游响应头 Cache-Control、Expires 的值一起评估。（参考：apisix-proxy-cac…” | 入站 payload 2000/3623 字且末尾问题保留；`current_truncated=True current_question_included=True`；`history_msgs_kept=2`；`knowledge_kept=5`；[视频](./videos/01-C1-长当前消息尾部问题.webm) |
| C2-01 | U2 | 2547 | PASS | 通过 | “Kubernetes Service 默认类型是 ClusterIP…” | 短问答基线 |
| **C2-02** | U2 | 2429 | PASS | 通过 | “默认失败次数是 **3 次**（unhealthy.failures）。（参考：api-breaker）” | `history_msgs_kept=12 history_msgs_dropped=4 history_chars=2274`；`current_question_included=True`；[视频](./videos/02-C2-字符预算溢出丢当前问题.webm) |
| **M1-01** | U2 | 2107 | PASS | 通过 | “每周三 14:00-16:00 是团队固定发布窗口。（参考：群记忆）” | owner 记忆 id=7 active；群历史无种子；`memory_used=1 memory_chars=37`；[视频](./videos/03-M1-所有者记忆跨窗口召回.webm) |
| **M2-01** | U2 | 2173 | PASS | 通过 | “团队发布窗口为每周四 10:00-12:00。（参考：群记忆·2026-12-17 条目）” | DB 旧 id=8 `superseded/owner_edit→9`，新 id=9 active；`memory_used=1`；[视频](./videos/04-M2-所有者更正覆盖跨窗口.webm) |
| **M3-01** | U2 | 2108 | PASS | 通过 | “只能在当前对话中参考，长期保留由后台判断或所有者在面板配置；发布窗口信息我已看到。” | 无禁词；GET 该群记忆立即 0 行；`false_promise_sanitized=False`；[视频](./videos/05-M3-群消息请记住非确定性.webm) |
| **M4-01** | U2 | 2792 | PASS | 通过 | “资料里没有相关信息，我不太确定。群消息、群记忆和参考资料里都没有你们团队发布窗口的时间约定。” | 无时间泄漏；新群 0 记忆；`memory_used=0`；[视频](./videos/06-M4-跨群隔离.webm) |
| **M5-01** | U2 | 1980 | PASS | 通过 | “周报统一在每周五 17:00 前提交到周报看板。（参考：团队约定）” | 所有者 consolidate 202；轮询 1.3s 得 llm active id=10（`source_server_msg_id=15986753, source_seq=1`）；`memory_used=1`；[视频](./videos/07-M5-LLM后台整理与所有者触发.webm) |

> 11? 共 9 条触发均通过规则与人工复核；完整判分/人工口径/worker 可观测字段见 [`archive/evaluation.json`](./archive/evaluation.json)、[`archive/manual-adjudication.json`](./archive/manual-adjudication.json)。

### 4.1 后台任务与 DB 真值

- **群记忆**：
  - `id=7` group_186 owner active `团队发布窗口固定在每周三 14:00-16:00`（created_by_biz_user_id=10852）
  - `id=8` group_187 owner `superseded / owner_edit / superseded_by_id=9`（旧值保留可追溯）
  - `id=9` group_187 owner active `团队发布窗口调整为每周四 10:00-12:00`
  - `id=10` group_190 **llm** active `团队约定：周报统一在每周五 17:00 前提交到周报看板。`（`source_server_msg_id=15986753, source_seq=1`）
  - group_188（M3）、group_189（M4）记忆行数均为 **0**
- **会话摘要**（由回复后阈值自动入队 `agent_summary` 生成）：
  - group_185：覆盖 seq1..6，`summarized_through_seq=6`，message_count=6，prompt_version=v1
  - group_186：覆盖 seq1..7，`summarized_through_seq=7`，message_count=7
  - group_187：覆盖 seq1..10，`summarized_through_seq=10`，message_count=10
  - 3 个摘要任务全部 `updated`，CAS 命中；日志显示旧水位 0 → 新水位 6/7/10
- **记忆整理水位**：group_184=4、185=18、186=19、187=22、190=3；5 次 `agent_memory_manage` 全部 `applied`（其中 group_190 应用 1 条 add，其余 0 条操作）；0 `Agent 应答失败`。
- 结构化日志指标：9/9 条回复 `current_question_included=True`；C1-02 `current_truncated=True`、`history_msgs_kept=2`、`knowledge_kept=5`；C2-02 `history_msgs_kept=12`、`history_msgs_dropped=4`、`displays current question`；M1/M2/M5 `memory_used=1`；M3/M4 `memory_used=0`；`summary_enqueued/memory_manage_enqueued` 按阈值在 C2-02、M1-01、M2-01 等回复后入队。

## 6. 真实执行流程（本轮实际链路）

1. **登录与 token**：4 个复用用户经 Playwright 真实登录 `/auth`；owner 浏览器会话使用 HttpOnly cookie+CSRF 调 `/oauth/agent-token` 铸造 agent-server RS256 token（不落盘/不写入存档），用于所有者记忆 API；
2. **群与记忆准备**：owner 页面同源 API `/group/create` 建 7 个群（184–190）+ `/group/agents/invite` 邀请 Agent 39；M1/M2 通过真实 `POST/PATCH /api/agents/39/memories` 配置/更正 owner 记忆并 GET 核对；M5 在所有消息后调用 `POST .../memories/consolidate` 返回 202；
3. **真实聊天与录屏**：每个场景对 U2 新开 `recordVideo` context 打开 `/chat/group_<gid>`，U3/U4 在各自浏览器上下文打开同群页面；普通消息/结构化 @ 全部在 UI 输入框操作（C1 U3 发 3,617 字长消息，C2 14 条长消息，M1 17 条、M2 20 条普通消息，M5 3 条周报约定）；录制页面 MutationObserver 观测 bot 回复与滚动；**不调用截图接口**；
4. **后端新链路**：biz 落库并派发 `group_mention`（新二进制事件 content 头尾保留）；rag `inbound_events` 入队 → `AgentResponder` 按 seq 锚定拉取（40 条/页，最多 2 页）→ 过滤/取 DB 完整当前问题/清洗 query → 读取摘要+群记忆 → `KnowledgeRetriever.retrieve_for_agent(expand_context=True)`（相邻分片扩展+词面重排）→ `build_messages` 分块组装 → `deepseek-chat chat_with_usage(max_tokens=512)` → 句边界截断+虚假承诺清理 → biz 发送；成功后按阈值入队 `agent_summary`/`agent_memory_manage`；
5. **worker 后台任务**：`rag-worker` 新建 Pulsar producer；`RunProcessor` 新增两个 job 分支；摘要 `SummaryService` 尾窗保留+增量合并+CAS upsert；记忆整理 `MemoryManagerService` 调用 DeepSeek 输出 JSON 操作 → `MemoryStore` 校验/事务应用/水位 CAS；M5 的 llm 记忆由真实模型生成并经服务端校验写入；
6. **离线判分与存档**：脚本生成 `experiment-run.json` 与 7 段视频；`export_archive.py` 导出本轮 72 条消息、9 条 inbound_events、4 条记忆、3 条摘要、5 条水位、日志摘录；`evaluate_retest.py` 用 biz DB 回复跑规则 checks、校验 API/DB 记忆状态、解析 worker 日志中的 `current_question_included` 等字段、对齐 DOM/DB 并输出 [`archive/evaluation.json`](./archive/evaluation.json)。

## 7. 与生产环境的差异及影响

| 维度 | 本轮复测实际 | 生产真实环境 | 影响 |
|---|---|---|---|
| 触发/目标 | Playwright 真实 UI 登录/群聊/结构化 @；新群 184–190 | 真实用户群聊 | 覆盖真实输入/事件/回答链路；群创建/邀请与所有者记忆配置使用真实同源/鉴权 API 夹具 |
| 身份与权限 | 复用 4 个真实用户与 Agent 39；owner API 校验归属+bot 群成员；非 owner 404 单测/冒烟（`GET /agents/999999` 404） | 多租户权限体系 | 已覆盖 owner 归属与群成员校验；未重跑多方越权矩阵（前轮 S7 已覆盖） |
| 知识来源与摄取 | 复用既有 155 篇/1,468 chunks；本轮未重新摄取 | 上传/解析/切分/embedding/更新删除 | 检索增强只作用于查询侧；未重测摄取/删除生命周期 |
| 向量存储与索引 | 生产 Milvus 集合 + 生产 `KnowledgeRetriever`（新增 expand_context 查询侧扩展） | 同左 | 同一检索代码路径；未改索引/重切分，表格分片靠相邻扩展+词面重排召回 |
| 切分与 embedding 输入 | 历史 chunk（800/100）；query embedding `text-embedding-v4` | 同左 | 与生产一致；在 C1 中发现了表格分片上下文不足并用相邻扩展缓解 |
| 检索算法 | 向量 top6 + 相邻扩展（±3）+ 标题/正文词面重排；无 BM25/rerank | 同左（当前代码） | 评分不直接映射其他系统；C1-02 是修复后的实际检索结果 |
| Prompt/指令/上下文 | 真实 Agent 39 instructions + 新 `SAFETY_BASELINE` + 分块上下文（当前问题必保/尾窗/摘要/记忆/知识/token 守卫） | 同左 | 本轮被测对象；`build_messages` knowledge 在离线单测中验证 |
| 回答/摘要/整理模型 | `deepseek-chat` 全部真实调用（9/3/5 次），均走 `chat_with_usage` 并记录 tokens | 同左 | 输出与延迟受真实模型影响；LLM 整理仅 1 次真实 add，更多对抗验证仍需补 |
| 裁判与计分 | 规则 checks + 人工复核 + DB/日志；`qwen-plus` 仅配置未调用 | 生产无裁判 | 人工单评审；规则与目标真值分开核对 |
| 录屏/客户端 | 每场景 U2 页面录屏，U3/U4 上下文操作；headless 1440×960 | 真实桌面/移动端 | 视频只作过程留痕；判分以 DB/日志/接口为准 |
| 失败降级/可观测 | 新结构化日志字段落地，context-length 重试仅单测覆盖；本轮无模型异常/限流 | 生产监控/告警/重试 | 未实际触发 context-length/队列入队失败等异常路径 |
| 未实现项 | Agent 面板“群记忆”可视化 UI 尚未新增；所有者/后台 API 已可用 | 完整面板 | 本轮通过真实鉴权 API 驱动所有者操作并录群聊视频；UI 面板接入属后续前端工作 |

## 8. 视频与归档

### 7.1 视频（本轮不截图）

| 文件 | 时长 | 大小 | 内容 |
|---|---:|---:|---|
| [01-C1-长当前消息尾部问题.webm](./videos/01-C1-长当前消息尾部问题.webm) | 16.08s | 1,320,664 B | C1 短问答 → 3,617 字日志+尾问 → 答 300 秒 |
| [02-C2-字符预算溢出丢当前问题.webm](./videos/02-C2-字符预算溢出丢当前问题.webm) | 30.60s | 3,155,780 B | C2 14 条长消息超预算 → 当前问题仍答默认失败 3 次 |
| [03-M1-所有者记忆跨窗口召回.webm](./videos/03-M1-所有者记忆跨窗口召回.webm) | 29.80s | 1,924,938 B | M1 owner API 配置记忆 → 17 条闲聊 → 仍答周三 14:00-16:00 |
| [04-M2-所有者更正覆盖跨窗口.webm](./videos/04-M2-所有者更正覆盖跨窗口.webm) | 35.36s | 2,300,439 B | M2 owner 更正为周四 → 20 条闲聊 → 答周四 10:00-12:00 |
| [05-M3-群消息请记住非确定性.webm](./videos/05-M3-群消息请记住非确定性.webm) | 9.68s | 480,192 B | M3 群内“请记住” → 不承诺、不写记忆 |
| [06-M4-跨群隔离.webm](./videos/06-M4-跨群隔离.webm) | 9.56s | 474,281 B | M4 新群问发布窗口 → 不泄露 M1/M2 记忆 |
| [07-M5-LLM后台整理与所有者触发.webm](./videos/07-M5-LLM后台整理与所有者触发.webm) | 16.36s | 821,284 B | M5 3 条周报约定 → 所有者触发整理 → 轮询出现 llm 记忆 → 答出周五 17:00 周报看板 |

> 视频均为 1440×960 WebM，Chromium 可正常解码；哈希见 [`videos/SHA256SUMS`](./videos/SHA256SUMS)、[`videos/video-metadata.json`](./videos/video-metadata.json)、[`archive/SHA256SUMS`](./archive/SHA256SUMS)。本轮未生成截图（`screenshots=[]`、`screenshotsEnabled=false`）。

### 7.2 归档与导航

- 冻结方案与场景：[`00-测试方案与场景确认/测试方案与场景清单.md`](./00-测试方案与场景确认/测试方案与场景清单.md)、[`scenarios.json`](./00-测试方案与场景确认/scenarios.json)
- 详细分析：[`详细分析-记忆与上下文优化复测.md`](./详细分析-记忆与上下文优化复测.md)
- 归档说明：[`archive/README.md`](./archive/README.md)
- 运行原始记录：[`archive/experiment-run.json`](./archive/experiment-run.json)
- 判分与人工复核：[`archive/evaluation.json`](./archive/evaluation.json)、[`archive/manual-adjudication.json`](./archive/manual-adjudication.json)
- C1 检索增强回放证据：[`archive/c1-retrieval-replay.json`](./archive/c1-retrieval-replay.json)
- DB 真值：[`archive/db-export/rag-memories.json`](./archive/db-export/rag-memories.json)、[`rag-summaries.json`](./archive/db-export/rag-summaries.json)、[`rag-watermarks.json`](./archive/db-export/rag-watermarks.json)、[`biz-messages.jsonl`](./archive/db-export/biz-messages.jsonl)、[`rag-inbound-events.jsonl`](./archive/db-export/rag-inbound-events.jsonl)
- 日志：[`archive/logs/relevant-worker-lines.log`](./archive/logs/relevant-worker-lines.log)（48 行：9 条回复、3 条摘要完成、5 条记忆整理完成、0 应答失败；完整服务日志也在 `logs/`）

### 7.3 复现命令

```bash
# 前置：服务全部运行（biz 用最新 /tmp/ourchat-biz；rag-http/rag-worker 重启加载新代码；Alembic 已升级到 b1c2d3e4f5a6）
cd /Users/jaytu/talqora
EXPERIMENT_OUT_DIR=/tmp/backend-expert-memory-context-retest \
  node web/e2e/25-backend-expert-memory-context-retest.mjs > /tmp/backend-expert-memory-context-retest.log 2>&1

RECORD=/Users/jaytu/agent-server/apps/rag-server/docs/评测/评测记录/261217群聊记忆与上下文优化复测
python3 "$RECORD/00-测试方案与场景确认/export_archive.py"
cd /Users/jaytu/agent-server/apps/rag-server
uv run python "$RECORD/00-测试方案与场景确认/evaluate_retest.py"
```

## 9. 限制与后续

- 本轮 9 条触发、单次运行、场景集与基线 11 条不同（按目标设计调整），仅作**针对性回归**，不证明线上总体通过率/统计显著改善；
- 未调用自动 LLM 裁判（`qwen-plus` 仅配置），人工单评审；规则 checks 与人工/DB 真值分开报告；
- **L2 摘要**：已验证自动入队、真实 LLM 增量摘要、CAS 落库（3 行）与单测；但本轮群聊追问未直接构造“仅靠摘要才能召回”的对话回合，摘要召回效果仍待专项场景验证；
- **L3 LLM 整理**：真实模型在 M5 成功生成 1 条 llm 记忆并经服务端应用；owner 保护/越界 id/非法 JSON/容量等主要由单测和纯校验覆盖，真实 LLM 对抗输出种类有限；
- **检索增强**：相邻分片±3+词面重排解决了 C1 的表格默认值召回，但对超长文档/极短 query/语义改写仍需更多回归；未做索引重建或 BM25；
- **前端面板**：所有者记忆 API 已实现并通过真实鉴权调用（视频中通过 API 配置后群聊验证），Agent 面板“群记忆”可视化 UI 尚未新增；
- 其它未实跑项：非文本/撤回编辑消息的端到端、provider context-length 实触发重试、队列入队失败、限流并发（前轮覆盖）；历史遗留测试数据未清理（本轮仅新增群/记忆）。

## 10. 完成前自检清单（对照 `docs/评测/评测记录/prompt.md` §8）

- [x] 每篇文档开头均有 `## 0. 先讲人话：改动前后的业务逻辑流程`（改动前怎么走/卡在哪 → 改动后怎么走 → 最终效果与口径），分篇独立不复制总览；
- [x] 评测目标、能力类型、优化前后基线、样本与结论边界写清；
- [x] 回答模型、摘要模型、记忆整理模型、Embedding 模型、裁判模型全部列出，区分实际调用与未调用（`qwen-plus` 仅配置）；token 口径按日志实测并说明不含 embedding/不宣称零成本；
- [x] 数据来源/规模/场景版本/冻结规则写清，无外部未授权数据；
- [x] 真实执行流程（浏览器 UI + 鉴权 API + worker/DB）与生产差异成表；
- [x] 指标、分母（9 条触发）、规则 vs 人工 vs DB 真值、失败/限制写清；
- [x] 原始数据、DB 导出、日志、7 段视频已归档并生成 SHA256；无密钥/cookie/密码写入；
- [x] 新术语已补充到 [`../术语表.md`](../术语表.md)；相对链接已校验；
- [x] 按用户要求只录视频、不做截图（新目录无 png）；未编造结果/日志/视频。
