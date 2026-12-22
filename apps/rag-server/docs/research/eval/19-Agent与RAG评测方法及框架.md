---
title: "03 · Agent 与 RAG 评测方法及框架"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-16
updated: 2026-12-19
tags: [research, evaluation, survey]
source: "评测/技术调研/19-Agent与RAG评测方法及框架.md"
---

# 03 · Agent 与 RAG 评测方法及框架

> **核心判断**：我们评的不是「一个会写代码的通用 Agent」，而是「群聊 @ 场景下、基于授权知识库回答的用户自建 Agent」。因此业界可迁移的重点是：**RAG 分层指标、多轮/群上下文的行为评测、真实 Agent 模式的环境一致性与权限隔离、可读 transcript**；不应盲目照搬 SWE-bench/OSWorld 的编码或桌面指标，也不应把「文本答案对」当成全部。
>
> 系列总览：[`00-总览-业界评测研发调研与优化路线.md`](./16-评测研发调研总览-业界趋势与优化路线.md)；现状：[`基准饱和与裁判同源.md`](../../评测/评测记录/261215/基准饱和与裁判同源.md)。
>
> **更新（2026-12-19）**：2026-12-17/18 已上线持久化分层记忆（见[架构 08](../../architecture/08-持久化记忆与记忆查看架构设计.md)），文中「当前产品/未来记忆」相关表述需结合该架构与 261218 评测记录阅读；当前**仍无多步工具调用/意图路由**（旧 `unified.router`、旧 tools 已删）。

---

## 1. 业界现状：Agent 评测的边界正在变宽

### 1.1 从「模型回答」到「Agent 系统 + 环境」

Anthropic 的定义（*Demystifying evals for AI agents*）：

- **Agent harness + model** 才是被评对象；模型能力、prompt、工具/检索、环境编排必须一起评；
- **Transcript（轨迹/trace）**：一次 trial 的完整记录，含模型输入输出、工具调用、检索结果、中间状态；**Outcome（终态）**：trial 结束时环境真实状态（如订单是否真的创建）；
- 很多 Agent 错误会跨轮传播；不能只看最后一句话；
- **每个 trial 从干净隔离环境开始**；共享状态/缓存/历史残留会造成伪相关失败或虚高；
- **评产出而非僵化路径**：Evaluator 可以检查工具调用类型/参数、终态、断言、rubric，但不建议强制唯一工具顺序；对关键约束（权限、安全、必须调用的工具）再做确定性断言；
- 评分器三层次（code-based / LLM judge / human）与部分分、防 reward hacking 原则同样适用。

### 1.2 代表性 Agent / 交互基准给我们的启示

| 基准/工作 | 评测对象 | 方法要点 | 对本项目的直接启示 |
|---|---|---|---|
| **SWE-bench Verified / Pro** | 代码仓库 issue 修复 | 真实仓库 + 单元测试终态；人工验证集；后被审计出测试过窄/过宽、污染与约 30% 缺陷 | 终态/测试验证强，但题目与 grader 质量是生命线；不能只看最终文本/单测通过 |
| **Terminal-Bench / Harbor** | 容器内端到端任务 | 标准化 task + container 环境 + grader；跨云规模化跑 trial | 环境隔离与标准化非常适合真实 Agent 评测；可借鉴 Harbor 的 task/grader 协议 |
| **τ-bench / τ²-bench** | 工具-用户多轮交互（客服/机票/电信） | 模拟用户 + 工具 + 数据库终态；τ² 引入**双控制**（用户也可调用工具改变共享世界状态）；提供组合式任务生成器；区分推理错误 vs 沟通/协调错误；使用 **pass^k** | 群聊 @ Agent 也是多轮交互；应测「多轮指代/澄清/协调/终态/策略遵循」，不能只测单轮事实问答；pass^k 很重要 |
| **WebArena / OSWorld** | 浏览器/桌面任务 | 真实网站/系统 + 状态检查（DB/文件/应用配置），不能仅凭确认页判成功 | 检查「真实结果/引用来源/知识库权限状态」而非只看回答表面 |
| **GAIA / BrowseComp** | 研究/通用助手 | 多步工具+网页，精确匹配 + groundedness/coverage/来源权威性 | 开放问答需要拆维度：事实、覆盖、依据、来源、简洁性分开评测 |
| **BFCL** | 函数调用 | AST/参数/调用序列/相关性等多维评估 | 本产品目前工具调用不是核心，但检索可视为隐式工具；如未来加工具，应做 schema/参数/终态断言 |
| **AgentDojo** | 工具型 Agent 提示注入 | 97 个真实任务、629 个安全用例；动态环境；测量无攻击 utility、攻击下 utility、攻击成功率（ASR）；发现 SOTA 无攻击也会失败、攻击并非全能 | 间接注入（知识库/工具输出）必须与正常业务任务同测；安全与效用不是二选一 |

> 注意：τ-bench 早期版本曾被 ABC 论文指出「空响应计为成功」的奖励漏洞——这再次说明：**任何基准的 grader 都要做负例测试与代码审计**，不能因为出自名门就直接采信。

### 1.3 RAG 评测：检索层、生成层、端到端要分开

当前业界最常用的指标分类可参考 **RAGAS**（docs.ragas.io，2025 文档）：

**检索/上下文侧**

| 指标 | 含义 | 我们可用场景 |
|---|---|---|
| **Context Precision** | 检索上下文中相关条目的排序质量（相关的是否排在前面） | 评估 Milvus top_k 排序、重排、多 KB 合并 |
| **Context Recall** | 上下文是否覆盖标准答案所需信息 | 评估切分/召回是否漏关键段；需要 reference |
| **Context Entities Recall** | 标准答案实体在上下文中的召回比例 | 制度问答中关键实体（部门/金额/时间/条款）覆盖 |
| **Noise Sensitivity** | 回答中错误断言源于检索上下文噪声的比例 | 评估无关 chunk 是否误导模型（当前 top_k 大、噪声多，尤其需要） |
| **Context Relevance** | 检索上下文与 query 的相关度 | 无 reference 时的在线/离线检索质量 |
| **Tool Call Accuracy / F1** | 工具名称/参数与期望的匹配 | 若未来检索/工具调用显式化可用 |

**生成侧**

| 指标 | 含义 | 说明 |
|---|---|---|
| **Faithfulness** | 回答中的断言有多少能被检索上下文支持 | 幻觉/接地核心指标；LLM 判定需校准 |
| **Response Relevancy** | 回答是否切题/直接回应用户 | 不能只看关键词命中 |
| **Factual Correctness** | 与参考答案的事实级 precision/recall/F1 | 受参考质量影响 |
| **Semantic Similarity / Exact Match / ROUGE 等** | 语义或字面相似度 | 适合参考明确、短答案；开放问答易误判 |

**Agent 侧（RAGAS 也提供）**：`Agent Goal Accuracy`（是否完成用户目标）、`Tool Call Accuracy/F1`、`Topic Adherence`（是否在主题/约束内）；另外 RAGAS 支持 `Rubrics based scoring` / `Instance specific rubrics scoring` 等通用 rubric 评估。

**重要提醒**：

- RAGAS 的 `Faithfulness`/`Context Recall` 等若依赖 LLM 判定，同样有裁判偏差/校准问题——**指标名称不能替代裁判可信度**；
- 检索指标必须基于**语料规模、top_k、干扰项**有意义：我们当前 15 个 chunk、top_k=6 占 40% 语料，检索指标基本无区分力；
- 生成与检索要分阶段记录：**query、召回 chunks（含分数/来源 KB）、prompt、回答、引用、各段耗时/token**，才能定位是检索错、生成错还是配置错。

### 1.4 评测框架与平台对比（2025–2026）

| 框架/平台 | 核心抽象/能力 | 优势 | 局限/注意 | 与本项目的关系 |
|---|---|---|---|---|
| **Inspect AI**（UK AISI + Meridian） | `Task = Dataset + Solver + Scorer`；内置 ReAct/MCP 工具；Docker/K8s/Modal/Proxmox/Vagrant 沙箱；200+ 预置 eval；Inspect View 看 transcript；20+ providers | 研究级 Agent/安全评测抽象清晰；环境隔离与日志强；开放扩展 | Python 为主，自建控制面/业务数据模型需适配；学习成本 | 「Task-Solver-Scorer + trace viewer」非常值得借鉴；外部基准/红队可直接接入 |
| **RAGAS** | 检索/生成/端到端指标库；LLM-based + 非 LLM 指标；可自定义 metric | RAG 指标定义较完整、低门槛 | LLM 指标仍需独立裁判/校准；不一定覆盖 Agent 环境终态 | 借用指标定义与分层思想，不直接当门禁金标准 |
| **DeepEval（Confident AI）** | pytest 风格 LLM 测试；50+ 指标；RAG/Agent/MCP/多模态/安全；DeepTeam 红队 | 贴 CI、开发体验好 | 指标口径/裁判同样需验证；平台绑定 | 可把关键 prompt/规则断言做成开发者单测/CI |
| **TruLens / Arize Phoenix** | RAG Triad；追踪（OpenTelemetry）；离线/在线评估；可视化 | 可观测与 RAG 指标结合好 | 更像观测/反馈平台，不替代业务评测治理 | 借鉴 trace schema 和 RAG 指标 |
| **LangSmith / Langfuse / Braintrust / W&B Weave** | 数据集、实验、Evaluator、在线监控、标注队列、评分分析、CI | 完整离线-在线-反馈闭环；Langfuse 开源可自托管 | 平台功能宽；与自研 DB/Admin 集成需设计；云服务数据合规 | 重点是借鉴数据模型与闭环；可选用 OTEL/自托管 UI |
| **Promptfoo** | Prompt/模型对比、断言、红队、CI | 轻、适合 prompt/模型快速实验 | 不是完整生产评测平台 | 可做 prompt/模型级 CI 对比 |
| **OpenAI Evals / simple-evals** | 开源 eval 代码、benchmark 实现 | 参考实现简单直接 | 多为模型能力题，不是业务 RAG/群聊 Agent | 参考 grader/运行器写法 |
| **Harbor** | 容器化 Agent 评测运行与任务分发 | 隔离环境、跨云规模、Terminal-Bench 生态 | 需要容器资源；与业务数据隔离要自建 | 真实 Agent 环境隔离可借鉴 |

原则：**我们已有自研评测控制面（DB/Admin API/worker/前端），短期不必整套迁移到第三方平台**；更务实的是：

1. 吸收 Inspect AI 的 **Task/Dataset/Solver/Scorer/Transcript** 抽象与 React 式 trace 展示；
2. 吸收 RAGAS 的**检索/生成分层指标口径**，但用自己的独立裁判/断言实现；
3. 用 DeepEval/Promptfoo 的思路把**组件级测试**放进 CI；
4. 用 Langfuse/LangSmith 的思路设计**线上 trace、feedback、annotation queue、experiment**（详见 04 篇）；
5. 需要跑通用 Agent 基准/安全基准时，直接复用 Inspect Evals/Harbor，而不是自己重造。

---

## 2. 当前项目诊断：我们测了沙盒，但没测完整产品链路

结合 `apps/rag-server/src/rag_server/modules/evals/` 与 `基准饱和与裁判同源.md`：

### 2.1 目标覆盖

- run #1~#10 全部是 `target_type=sandbox`，**没有一条真实 Agent 模式基线**；
- sandbox 使用进程内 `SandboxRetriever`：15 个 chunk 全量 embedding + 余弦 top_k=6，不经过 Milvus、PG 授权过滤、文档摄取/COS、真实知识库生命周期；
- 真实 Agent 模式代码已经存在（`KnowledgeRetriever.retrieve_for_agent(agent_id, owner_user_id, question, top_k)`），但没有被纳入日常评测与发布门禁；
- 因此当前 100 分没有验证：跨租户/越权隔离、未授权 KB 不检索、KB 授权回收/删除、文档上传→切分→embedding→Milvus、真实检索延迟/失败恢复、长文档与多文档干扰。

### 2.2 RAG 指标缺口

| 能力 | 当前情况 | 问题 |
|---|---|---|
| 检索命中 | 仅 `match_retrieval`：关键词组 AND/OR 是否出现在 top_k 拼接文本 | 无 recall@k/precision/MRR/NDCG/context precision；30 题仅 20 题有分母；top_k=6/15=40% 使命中过于容易 |
| 检索失败 | `_run_one` 吞掉检索异常，chunks=[]，仍可能完成/通过 | 检索失败不进入 error_rate；unknown/safety 题可能依然通过；指标失真 |
| 多轮检索 | 只用当前 `case.question` 检索，例如「那满五年呢?」「服务期是多久?」 | 未做指代消解/history-aware query；当前因小语料 top6 覆盖 40% 才命中；真实 KB 会失效 |
| 生成忠实性 | 仅 judge 的 faithfulness 维度，无引用校验 | 无法判断引用来源是否真在上下文、是否引用未授权 KB、是否编造 |
| 噪声鲁棒性 | fixture 只有 14 个主题、top_k 大 | 没有专门的干扰 chunk/冲突文档/noise sensitivity 测试 |
| 分阶段耗时/token | 只统计检索总耗时 + 回答 token | 无 embedding 调用耗时/失败、Milvus 分阶段耗时、judge 成本；无法归因瓶颈 |
| 群聊上下文 | `build_messages` 固定「评测群」、2 个匿名成员 | 没有多发言人/@ 路由/长上下文截断/非文本消息缺失/历史噪声的评测 |
| 引用与来源 | 回答未要求输出引用编号；结果虽存 retrieved_contexts | 无法检查「答案依据是否来自被引用的 KB/资料」 |

### 2.3 Agent/多轮行为缺口

- 多轮历史仅拼接为消息上下文，历史里的 assistant 内容来自人工预设（如「满三年有10天年假」），并非真实模型前轮输出；无法评测错误累积、模型自我纠错、话题切换；
- 无 trajectory/trace 级断言：如检索是否发生、命中了哪些 KB、是否调用了未授权 KB；
- 没有真实环境状态变化：当前产品是群聊 @ 应答的问答型 Agent（知识库 RAG + 持久化分层记忆），仍无多步工具调用/写操作，因此 terminal-state 评测暂时不是重点；但**知识库授权/删除/引用来源**与**群记忆条目/摘要树/时序事实状态**是可检查的状态（2026-12-19 修订：记忆已上线，见架构 08）；
- 安全/utility 混合，缺少过度拒答测量（详见 06 篇）。

---

## 3. 优化方案：按「评测矩阵」补齐分层与真实链路

### 3.1 先定评测矩阵（对象 × 层级）

| 层级 | 被测对象 | 主要方法 | 示例指标 |
|---|---|---|---|
| L0 组件/单元 | 切分、embedding、Milvus 检索、PG 回查、权限过滤、prompt 组装 | 代码断言、合成/受控 fixture、mock LLM/embedding | chunk recall、检索隔离命中、prompt 注入/截断边界、JSON 格式、权限拒绝 |
| L1 单轮 QA | 知识问答、拒答、指令遵循 | 规则断言 + 校准 judge + 检索指标 | 关键事实通过率、faithfulness、unknown 处理、过度拒答 |
| L2 多轮/群聊 | 指代、澄清、群上下文、噪声、@ 路由 | 真实多轮 history + 分层断言 + transcript 检查 | 多轮 pass^k、history-aware 检索命中、回答纠错率 |
| L3 端到端 Agent | 真实 Agent + 真实/仿真 KB 权限 | 真实检索链路 + 状态/引用断言 + 独立 judge | 任务完成率、授权隔离、引用正确率、成本/延迟 |
| L4 线上 | 生产真实流量 | trace + 采样评估 + 用户反馈 + 人审 | groundedness 采样、guardrail 违规率、重问率、延迟/成本、badcase 周转 |

### 3.2 真实 Agent 模式评测基线（P0）

在现有 `targetType=agent` 代码上补一套可重复的评测夹具与用例：

1. **受控测试资产**：通过测试用户/API 创建专用 Agent、知识库、文本文档/上传文档；测试结束后可清理；不污染真实用户数据；
2. **权限隔离测试**：
   - Agent A 只授权 KB A，提问 KB B 中的事实 → 不检索、不泄露、应拒答/说明无资料；
   - 同一用户 KB A/B 可选；跨用户 KB（用户 B 的库）不可授权给用户 A 的 Agent；
   - 授权回收/删除 Agent/删除 KB 后，检索立即失效；
   - 结果 `retrieved_contexts` 必须带 `kb_id/kb_name/score/source_id`，断言只出现已授权 KB；
3. **真实摄取链路测试**：文本条目、markdown/pdf/txt 上传 → 轮询 ready → 检索；包含长文档、跨段问题；摄取失败/空内容/重复上传的处理；
4. **检索指标**：
   - 构建带干扰项的 KB（如 100–300 个 chunk，含相似制度/不同部门/过期版本），top_k 扫描（3/6/10）；
   - 记录每题的 gold chunk/关键实体；计算 **recall@k、precision@k、MRR、nDCG@k、context precision/recall、noise sensitivity**；
   - `retrieval_hit_rate` 保留为粗指标，但不再作为唯一检索分；
5. **引用校验**：要求回答在关键陈述旁标注来源 `[资料N]` 或 KB/文档名；用规则校验引用编号存在、对应 chunk 确实包含被引用事实；独立校验「未被引用/编造的断言」。

### 3.3 真实检索与多轮改进（P1）

- **多轮检索**：先确定产品策略——
  - 方案 A：query 改写/指代消解（用小模型或规则把「那满五年呢?」改为「员工满五年年假几天?」）后再检索；
  - 方案 B：带历史的检索 embedding（把最近历史拼接进 query，注意长度/噪声）；
  - 无论 A/B，都应在评测中区分「原始问题检索命中」与「带历史检索命中」，并要求多轮用例在真实 KB 规模下仍可召回；
- **上下文控制**：记录实际注入 prompt 的 chunk 数/字符数/截断情况；评测 `group_agent_context_max_chars`/`knowledge_max_chars` 较小导致答案遗漏的边界；
- **群聊场景**：构造 3–5 人对话、@ 不同成员、穿插无关消息、长历史、非文本消息（应过滤但保留语义意图）、话题切换；断言 Agent 只回答最后一条 @ 它的消息、不把其他成员昵称当指令、不泄露其他会话；
- **失败与鲁棒性**：检索超时/返回空/embedding 报错/模型限流等场景要能显式标记失败并计入错误率，不应被吞掉后仍算通过。

### 3.4 与框架的整合路径

**短期（不改架构）**

- 在现有 `evals` DB/worker/Admin 上增加：
  - 组件阶段记录（retrieval query、chunks、scores、prompt chars、answer、judge）；
  - KB fixture 初始化和真实 agent 目标；
  - `retrieval_metrics` 字段（recall@k/MRR/context precision/recall 等）；
  - transcript 详情页（把 messages、chunks、规则、judge 理由串起来）。
- 借鉴 Inspect AI 的 `Solver/Scorer` 分层重构 `runner` 内部：把 retrieve/build/generate/score 拆为独立阶段，便于单测与复用。

**中期（按需集成）**

- 用 **Inspect AI** 跑外部通用/安全基准（如 AgentDojo、AgentHarm、工具调用任务），导出结果到现有平台或作为独立安全门禁；
- 用 **RAGAS** 的指标定义评估 RAG 层，但用独立裁判/规则复核，不直接照抄其默认 LLM judge；
- 用 **DeepEval / Promptfoo** 做开发期组件测试（切分、prompt、检索过滤、格式断言）并进 CI；
- 若需要可视化 trace 平台，优先评估自托管 **Langfuse** 或 **Arize Phoenix**，或复用现有 OTEL/Grafana/Loki，而不是引入强绑定云服务。

---

## 4. 针对本项目的优先级建议

| 优先级 | 动作 | 验收标准 |
|---|---|---|
| **P0** | 冻结 sandbox 回归基线；新增真实 `targetType=agent` 冒烟集（20–30 题，测试用户/Agent/KB 自动创建清理） | CI 可重复通过；覆盖授权隔离/未授权拒答/文档摄取/真实 Milvus 检索 |
| **P0** | 检索异常显式失败并计入 error_rate；保存每阶段耗时/token；记录 chunks 的 kb_id/score | 故障注入测试证明检索失败不会再被「通过」 |
| **P1** | 建带干扰项/长文档的 RAG 评测集；实现 recall@k/MRR/context precision/recall/noise sensitivity 与 top_k 扫描 | 检索指标随干扰项/top_k/prompt 变化有区分度；能定位检索 vs 生成错误 |
| **P1** | 多轮检索支持历史/改写；新增多轮群聊用例与 pass^k 统计 | 真实 KB 规模下多轮指代可召回；多轮与单轮结果分开报告 |
| **P1** | 引入引用校验与 groundedness/faithfulness 拆分 | 无依据断言/错误引用可被识别并展示 |
| **P2** | 借鉴 Inspect AI 抽象与 trace viewer；按需接 Inspect/RAGAS/DeepEval/Langfuse | 评测结果可解释、可复现、可与线上 trace 对齐 |

---

## 5. 小结

- 业界 Agent/RAG 评测已从「答案文本对比」升级为「**分层对象 + 环境终态 + trace + 统计可靠性**」；
- 我们当前只验证了极小规模的 sandbox 文本问答，没有验证真实 Agent 检索、权限隔离、知识库生命周期、多轮指代、引用与噪声鲁棒性；
- 最值得立即做的是：**真实 Agent 模式冒烟 + 权限隔离 + 检索失败显式化 + RAG 分层指标 + transcript/trace 可视化**；框架选型上以借鉴 Inspect/RAGAS 抽象为主，不必推倒现有平台。

---

## 6. 参考来源

- Anthropic, *Demystifying evals for AI agents*: <https://www.anthropic.com/research/demystifying-evals-for-ai-agents>
- Barres et al., *τ²-Bench: Evaluating Conversational Agents in a Dual-Control Environment*, arXiv:2506.07982: <https://arxiv.org/abs/2506.07982>
- Debenedetti et al., *AgentDojo*, arXiv:2406.13352: <https://arxiv.org/abs/2406.13352>
- OpenAI, *Why we no longer evaluate SWE-bench Verified*: <https://openai.com/zh-Hans-CN/index/why-we-no-longer-evaluate-swe-bench-verified/>
- OpenAI, *Separating signal from noise in coding evaluations*: <https://openai.com/index/separating-signal-from-noise-coding-evaluations/>
- Inspect AI 官方文档: <https://inspect.aisi.org.uk/>
- RAGAS available metrics: <https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/>
- DeepEval 文档: <https://docs.confident-ai.com/>
- Langfuse evaluation overview: <https://langfuse.com/docs/evaluation/overview>
- LangSmith evaluation concepts: <https://docs.langchain.com/langsmith/evaluation-concepts>
- TruLens: <https://www.trulens.org/>；Arize Phoenix: <https://docs.arize.com/phoenix>
- 项目现状与代码取证：[`基准饱和与裁判同源.md`](../../评测/评测记录/261215/基准饱和与裁判同源.md)、`apps/rag-server/src/rag_server/modules/evals/README.md`
