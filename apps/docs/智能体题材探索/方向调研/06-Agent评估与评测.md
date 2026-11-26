# 06 — Agent 评估与评测（Agent Evaluation / AgentOps）

> 校招视角定位：这是**"卖水"方向**——不自己做 agent，而是给所有做 agent 的人提供「评测器 / 验证器 / 回放」基础设施。2025–2026 年被反复验证为模型竞争下半场的核心 moat，也是各大厂「评测组」正在大批量招聘的方向。对你而言，它与现有 `RunEngine` 事件溯源技术栈**契合度最高**——你已有的 trace 落库就是评测的地基。

---

## 0. 一句话结论（先看这个）

**Agent 评测已经从「给回答打分」升级为「给完整工作流做持续验证」，是 2026 年 LLM 竞争的战略性护城河。**

三个关键事实锚定这个方向的含金量：

1. **"evaluation becomes more important than training"**——姚顺雨《The Second Half》（2025-04，写于其仍在 OpenAI 时）明确主张 AI 下半场从"爬 benchmark"转向"定义问题、重新设计评测设置"；五个月后他加入腾讯，理论先于实践。
2. **"eval as moat"（评测即护城河）**——2025-02 这个概念把评测从方法论讨论拽进战略语境：腾讯把「数据 + 评测」合并为一级部门 AI Data 部，职责原文即"大模型数据及评测体系建设"，由首席 AI 科学家锚定。
3. **2026-07 McKinsey 报告**：72% 的企业 Agent 在公开榜单表现优异，上线后却因真实场景性能断崖式下跌而返工——评测必须从"刷榜游戏"回归"活体评测体系"。

**对校招的意义**：这是少有的「方法论 × 工程 × 评测」三合一方向，而且你的 `RunEngine` 事件溯源已经天然是 trace 基座——不是从零起步，是把已有能力产品化。

---

## 1. 方向定义与边界

### 1.1 Agent 评估到底是什么

传统 LLM 评估问的是"答案对不对"（BLEU/ROUGE/准确率）；**Agent 评估问的是"这个系统能不能稳定地做对事"**。这里的"系统"不只是模型，还包括 skill、工具、路由、验证、运行环境、执行闭环。

OpenAI 最新文档已经把 Agent 评测的核心对象收敛为四类：**traces（轨迹）、graders（打分器）、datasets（评测集）、eval runs（评测运行）**。Anthropic 则把 Agent eval 拆成 **task / trial / grader** 三个层次。共同点是：**今天真正需要被评测的不是单次输出，而是一个完整工作流。**

### 1.2 几个必须分清的边界

| 维度 | 区分 | 说明 |
|---|---|---|
| **离线评测 vs 在线监控** | 离线评测 = 变更的门控（发布前，固定评测集 + 固定环境，控制变量回测）；在线监控 = 真实世界反馈（采样 1–5% 线上流量实时打分） | 两者是"双轨"，各管一件事：离线回答"这版是否更好"，在线回答"线上是否在退化" |
| **任务成功 vs 质量 vs 成本** | 任务成功（Task Success Rate）= 结果对不对；质量（Quality）= 结果好不好；成本（Cost）= 花了多少 token/钱/时延 | 三者在生产里互相权衡，不能只看成功率 |
| **能力评测 vs 回归评测** | 能力评测起点分数低，是"给团队一座要爬的山"；回归评测应维持接近 100% 通过率，用来守已有能力 | AWS 明确区分：能力评测达标后"毕业"沉淀为回归套件进 CI |
| **AgentOps** | 继 DevOps、MLOps 之后的新工程范式：把观测、评测、回归、告警、成本治理贯穿 Agent 全生命周期 | Google 2026 工程指南：AgentOps 正成为新工程范式，评估必须覆盖**能力-轨迹-响应**三维 |

### 1.3 AgentOps 概念全景

```
DevOps(软件) → MLOps(模型) → LLMOps(大模型) → AgentOps(智能体)
                                          ↑
                              新增：轨迹级评测、工具调用验证、
                              漂移检测、成本归因、SLO 告警
```

AgentOps 的核心主张（Google 2026 Agent 工程指南）：**Agent 的评估必须覆盖「能力（capability）、轨迹（trajectory）、最终响应（response）」三个维度**，而非只看最终答案。多智能体系统通过层级、协作、点对点模式分工，而"合约化 Agent"正把 Agent 从"原型玩具"进化为"可审计的承包商"。

---

## 2. 业界最新研发进展（2025–2026）

### 2.1 从「刷榜」到「活体评测」的范式转变

- **姚顺雨《The Second Half》**（2025-04）：AI 上半场是发明方法、爬 benchmark；下半场转向定义问题、重新设计评测设置。"evaluation becomes more important than training"。
- **评测默认自动运行 vs 现实全程与人交互**：评测假设任务独立同分布，但现实里工程师在同一仓库越做越熟——评测的 IID 假设在 Agent 场景全面失效。
- **"刷榜玄学"被终结**：2026-07 McKinsey 报告（72% 企业 Agent 榜单高分但上线返工）成为行业共识转折点，评测转向"生产流量采样 + 对抗红队 + 自动化回归门禁"。

### 2.2 评测成为 moat（战略层）

- **腾讯**：数据与评测合并为一级部门 **AI Data 部**，职责"大模型数据及评测体系建设"，由首席 AI 科学家锚定。评测放在数据部门而非质检部门——发现短板与生产补短板数据闭环。
- **组织形态三分法**（跨厂机制分析）：集中建制（腾讯）、业务内嵌（字节 Seed 质量效能）、研究驱动（OpenAI/Anthropic）。分数说明不了战略价值，建制 × 可复核才说明。

### 2.3 grader as product / 验证循环成为 moat

- **"环境是带世界的打分器（grader），把 grader 做成产品，pass rate 作为课程信号"**（RL Environments 2026 共识）。
- **Harness-Bench 论文**：同一模型跑在不同 harness 上成绩差异巨大——"模型不是瓶颈，Harness 才是"。
- **验证循环正在 SDK 化**：OpenAI Agent Evals、LangChain AgentEvals 把"trace + grader + dataset + eval run"做成标准产品面。

### 2.4 OpenAI / LangChain 的 AgentEvals 布局

- **OpenAI**：2023-03 开源 Evals 框架；2025-09 以 11 亿美元全股收购专注 A/B 测试与 AI 应用评估的初创（创始人 Vijaye Raji 出任 OpenAI 应用业务线 CTO）；2025-10-06 开发者日推出 **Agent Evals**，把 traces/grader/datasets/eval runs 作为核心对象。
- **LangChain AgentEvals**（`langchain-ai/agentevals`，MIT，750+ star，2025-02 建仓）：开源的 Agent **轨迹评测包**，关注"Agent 走到答案前那串中间步骤"。提供 `create_trajectory_llm_as_judge`（整条轨迹打分）、`TRAJECTORY_ACCURACY_PROMPT`、`create_async_trajectory_llm_as_judge` 等。

### 2.5 agent 漂移（drift）成为独立议题

Agent 行为随时间发生非预期变化，四类来源：

| 漂移类型 | 来源 | 表现 |
|---|---|---|
| 模型漂移 | LLM 模型升级/降级 | 同一 prompt 下输出质量变化 |
| 数据漂移 | 用户输入模式变化 | 遇到没见过的输入类型 |
| 工具漂移 | 外部 API 变化 | 工具返回格式/行为变化 |
| prompt 漂移 | 多次 prompt 修改累积 | 逐步偏离原设计目标 |

**实战案例**：某生产 Agent 无代码变更，10 天任务完成率从 82% 缓降到 77%，根因是产品目录 API 新增限流导致偶发超时——只能靠采样监控而非发布前测试捕获。

### 2.6 评测进入「评估驱动运维」（EvalOps）

2026 年，越来越多企业把评估嵌入线上流水线：LLM-as-a-Judge 从 2025 的概念验证走向 2026 的工业化部署；从"批量离线评测"转向"实时评估 + 评估驱动运维"。

---

## 3. 核心技术模块与核心功能

### 3.1 全景架构图

```mermaid
flowchart TD
    subgraph Online["在线 · 生产环境"]
        T["Agent 运行时<br/>(客户/自家 agent)"]
        T -->|"事件流/span"| ING["Trace 采集层<br/>OpenTelemetry GenAI / 事件溯源"]
        ING --> STORE[("Trace 存储<br/>时序 + 事件溯源库")]
        ING --> SAMP["在线采样<br/>1-5% 流量 + 影子评测"]
        SAMP --> OJ["在线 LLM-as-Judge<br/>实时打分"]
        OJ --> DRIFT["漂移检测<br/>周滚动均值/质心偏移"]
        DRIFT --> ALERT["SLO / 告警"]
    end

    subgraph Offline["离线 · 发布门控"]
        DS["评测集管理<br/>golden set 版本化"] --> RUN["评测运行器<br/>harness 环境隔离"]
        RUN --> GRADER["Grader 打分器"]
        GRADER --> CODE["确定性规则<br/>代码判分"]
        GRADER --> LLMJ["LLM-as-Judge<br/>结构化 rubric"]
        GRADER --> HUMAN["人工校准<br/>Kappa 一致性"]
        CODE --> GATE{"回归门禁<br/>CI 拦截"}
        LLMJ --> GATE
        HUMAN --> GATE
        GATE -->|"pass"| DEPLOY["发版"]
        GATE -->|"fail"| BACK["回滚/修复"]
    end

    STORE --> REPLAY["Trace 回放<br/>时间旅行调试"]
    REPLAY --> CASE["Bad Case 挖掘<br/>归因分析"]
    CASE --> DS
    DRIFT --> CASE

    COST["成本/时延监控<br/>token 归因"] --> ALERT
    T --> COST

    style ING fill:#e8f4fd
    style GRADER fill:#fff3cd
    style GATE fill:#f8d7da
    style DS fill:#d4edda
```

### 3.2 模块拆解

| 模块 | 核心功能 | 关键点 |
|---|---|---|
| **Trace 采集** | 采集每次 tool_called / tool_result / final_answer / 中间推理 | 业界标准是 OpenTelemetry GenAI Semantic Conventions（2025 底从 experimental 升 stable）：`gen_ai.system`、`gen_ai.request.model`、`gen_ai.usage.input_tokens` 等 |
| **Grader 打分器** | 三类判分：确定性代码规则 / LLM-as-Judge / 人工 | "可验证判分优先 + 可靠 LLM-as-Judge 协议" |
| **评测集管理** | golden set 版本化、固定样本 + 固定标准 | 固定是回测"控制变量"的前提 |
| **回归门禁** | 把评测接入 CI/CD，质量门禁拦截发版 | 腾讯 JD 明确"设定安全红线和质量门禁" |
| **LLM-as-Judge** | 结构化 rubric 打分，允许 Unknown，要求引用证据 | Anthropic 建议每 100 个模型评分抽检 10–15 个，与人工一致率 >85% |
| **漂移检测** | 输入漂移（查询嵌入质心偏移）、输出漂移（长度/语气/拒答率）、成本漂移、行为漂移 | 周滚动均值 vs 4 周移动超 15% 即标记 |
| **成本/时延监控** | token 级归因（input/output tokens × price） | 区别于传统 APM：直接 token×price 关联成本 |
| **SLO/告警** | 任务成功率、忠实度等领先指标 + 阈值告警 | 如 faithfulness 相对 7 天降 5% 以上即回归信号 |

### 3.3 美团「四个模块、三种能力、两条 Loop、一套资产」（2026-09 白皮书）

美团图灵 Agent 评测团队（公开白皮书）给出的体系化框架，是目前中文语境最完整的落地参考：

- **四个模块**：离线评测（变更门控）、在线评测与在线监控（真实世界反馈）、Case 挖掘与归因（驱动演进枢纽）、观测基建（一切地基）。
- **三种能力**：发现问题、定位问题、驱动演进。
- **两条 Loop**：Agent 迭代 Loop + 评测体系迭代 Loop，共享线上真实样本入口与评测集资产。
- **一套资产**：覆盖端到端与过程维度的评测集。

---

## 4. 技术难点

### 4.1 评测客观性

Agent 输出少有"非黑即白"——研究类 Agent 可能覆盖 80% 关键点但遗漏 2 个。需要**部分得分（partial credit）**、细粒度 rubric 逐维度打分，而非简单 pass/fail。

### 4.2 LLM-as-Judge 偏见与 Kappa

这是最深的技术坑：

- **四大偏见**（NeurIPS 2025 RBD 论文）：冗长偏见（longer wins）、位置偏见、从众偏见（bandwagon）、情感偏见。RBD-8B 去偏模块即插即用。
- **Kappa 一致性差**：多语言 LLM-as-Judge 平均 **Fleiss' Kappa 仅约 0.3**（远低于 0.6 的可接受标准），低资源语言更差。
- **任务差异巨大**：指令遵循/数学推理可靠（LLMBar-natural κ=0.84、ROSCOE-GSM8K ρ=0.83），但安全/毒性任务 κ 甚至为负——模型 guardrail 严重干扰判断。
- **"自信但错误"的评分**：LLM 评分器不确定时会"假装确定"，必须提供 **Unknown 选项**（"我不确定，需人工审查"）。
- **评分器本身可能错**：Opus 4.5 在 CORE-Bench 上 42% → 修评分 bug 后 95%——grader 也会漂移，需定期抽查高/低分样本。

### 4.3 评测集构建

- 公开数据集是"公共尺子"，业务测试集才回答自家场景问题。
- 评测集的 moat 在于**长在真实业务里磨出来**——模型再强也替代不了的资产。
- 需持续从线上 trace、负反馈、Bad Case 挖掘沉淀回归评测集（腾讯 JD 明确此闭环）。

### 4.4 轨迹级评测

- 核心难点是**非确定性**：同一输入跑 10 次可能 7 次对 3 次错。
- Anthropic 给出两个关键指标：**pass@k**（k 次尝试至少 1 次成功 = 能力天花板）vs **pass^k**（k 次全部成功 = 可靠性）。
- 轨迹表示统一为 OpenAI 风格 message 列表（AgentEvals 的做法）。

### 4.5 成本

- LLM-as-Judge 本身要花钱（$0.03/eval 量级），规模化评测的成本不可忽略。
- token 级成本归因是 AgentOps 独有的工程难点（区别于传统 APM）。

### 4.6 agent 漂移检测

- 漂移是"熵增"式的缓慢劣化，单日不显破，等用户感知已晚。
- 需要离线/在线双轨：离线静态 golden set 管"这版是否更好"，在线采样管"线上是否退化"。
- 基线 accuracy（dev benchmark）≠ 生产 30 天 reliability（实际交付比例），两者会因 drift 背离。

---

## 5. 关键框架 / 论文 / 开源项目

### 5.1 评测框架与平台

| 项目 | 定位 | 要点 |
|---|---|---|
| **RAGAS** | RAG 专项评测（最流行） | 四大指标：Faithfulness（忠实度，无需参考答案）、Answer Relevancy（相关性）、Context Precision（精确率）、Context Recall（召回率）；外加 Noise Sensitivity（噪声敏感度） |
| **DeepEval** | 通用 LLM 应用评测 | G-Eval 自定义指标最强，Pytest 原生集成（CI/CD 最友好），本地可跑 |
| **LangSmith** | LangChain 全栈平台（SaaS） | Trace + 评测 + Playground 一体化，端到端追踪最强，仅 SaaS |
| **Langfuse** | 最流行开源替代（19k+ star） | OTel 支持，自托管，成本/Token 监控强，框架无关 |
| **OpenAI Evals** | OpenAI 开源框架+注册表 | 2023 开源，结构化定义 eval 任务，链接 Logviz 可视化 |
| **AgentEvals** | LangChain 轨迹评测包 | `create_trajectory_llm_as_judge` 给整条轨迹打分，MIT |
| **Arize Phoenix** | 可观测 + 评测 | 嵌入可视化最强，自托管 |
| **Opik** | Comet 出品，Apache-2.0，20k+ star | 新一代开源评测+追踪 |
| **Braintrust** | 评测平台 | 强在 A/B 测试与在线评测、Prompt 迭代 |
| **OpenCompass** | 大模型基座评测 | 评测 LLM 基座能力，非 Agent 专项 |

### 5.2 评测基准（Benchmark）

| 基准 | 发布方/年份 | 规模 | 测什么 | 一句话记忆 |
|---|---|---|---|---|
| **AgentBench** | 清华 THUDM / 2023 | 8 环境 | OS/DB/知识图谱等综合 Agent 能力 | 最早的系统性 LLM-as-Agent 评测 |
| **GAIA** | Meta / ICLR 2024 | 466 题 | 通用助手：搜索/多模态/多步推理 | 人类 92% vs 当年 GPT-4+插件 15% |
| **SWE-bench** | 普林斯顿 / 2023 | 2294 issue（Verified 500） | 真实 GitHub 仓库修 bug | 编程 Agent"高考"，成绩 40%→80%+ |
| **WebArena** | CMU / 2023 | 812 任务 | 真实网页环境操作 | 电商/论坛/地图模拟 |
| **τ-bench** | Sierra | 零售+航空客服 | 工具调用与多轮交互 | 只比数据库终态，不比中间过程 |

### 5.3 论文与方法论（务必在面试提到）

- **Anthropic《Demystifying evals for AI agents》**（2026 事实方法论基线）：transcript / outcome 二分、pass^k 可靠性指标、裁判工程（judge engineering）、环境工程（environment engineering）、防作弊纪律。**Eval 的基本单位是 Trial（完整任务尝试），不是单条回复。**
- **姚顺雨《The Second Half》**（2025-04）：下半场转向定义问题、重新设计评测设置。
- **NeurIPS 2025 RBD**（arXiv:2505.17100）：LLM-as-Judge 去偏，4 种偏见检测。
- **Harness-Bench**：同一模型不同 harness 成绩差异巨大。

---

## 6. 大厂布局

### 6.1 国内大厂评测组（来自真实招聘 JD，2026-11 更新）

| 公司 | 团队/岗位 | 关键信号 |
|---|---|---|
| **腾讯** | AI 智能体评测高级工程师（北京 CSIG）、AI 评测负责人（深圳） | 负责龙虾 WorkBuddy / 腾讯 AI IDE CodeBuddy 质量保障；跟踪 SWE-bench/HumanEval/MMLU/AgentBench；构建评测集、评测执行器、判分器（规则判分/状态比对/LLM-as-Judge/人工校准）；打通"线上 trace → Bad Case 挖掘 → 回归评测集"闭环 |
| **字节** | Seed 产品研发质量效能 — Agent 业务评测专家（北/上） | 负责豆包/飞书/Gauth/猫箱 AI 质量体系；方向覆盖 Harness 验证工程、AI 评测、稳定性&安全治理；"Agent-First 质量保障新范式" |
| **阿里** | 数据技术及产品部 — 大模型评测研发工程师（杭/北） | 评测平台架构与框架建设；评测任务 Agent 化与 Harness Engineering；评测集适配 SWE-bench/Terminal-Bench/JobBench；Benchmark 版本管理 |
| **阿里（搜索）** | 智能算法产品事业部 — 搜索 AI 评测产品（北/杭） | 把"用户预期未达成"拆为可量化指标；离线/在线/A-B/人工主观分层框架；LLM-as-Judge 校准机制 |
| **美团** | 图灵 Agent 评测团队 | 公开《Agent 评测白皮书》系列（全览/冷启动/扩量/自进化） |

### 6.2 海外

| 公司 | 布局 | 关键点 |
|---|---|---|
| **OpenAI** | Agent Evals + 11 亿美元收购评估初创 | traces/grader/datasets/eval runs 为核心对象 |
| **Anthropic** | Demystifying evals 方法论 + 透明评测研究 | transcript/outcome、pass@k/pass^k、裁判工程 |
| **Google** | 《Agent Quality》白皮书（2025-11）+ Kaggle 五篇系列 | 四大质量支柱 + 黑盒/白盒两层评估 |
| **Microsoft** | AI Red Team《Taxonomy of Failure Mode in Agentic AI Systems》 | Agentic AI 安全失败模式分类、红队测试（2026 更新 2.0） |

### 6.3 Google 四大质量支柱（面试高频）

1. **有效性（Effectiveness）**：是否完成用户目标（代码能跑且解决问题）。
2. **效率（Efficiency）**：完成任务的成本/时延/资源。
3. **鲁棒性（Robustness）**：面对输入扰动/工具变化是否稳定。
4. **安全性与对齐（Safety & Alignment）**：是否越界/有害/偏离预期。

两层评估：**黑盒**（只看输入输出）+ **白盒**（拆开看轨迹/工具调用/中间产物）。

---

## 7. 校招能力体现

这个方向能同时证明**三种能力**，这是它区别于纯工程方向的核心优势：

### 7.1 方法论能力（评测思维）

- 能讲清楚"什么值得评、怎么评、分数可信吗"——这是大厂评测组最看重、也最稀缺的能力（美团："掌握评测认知的人极其稀缺"）。
- 具体可聊：pass@k vs pass^k、能力评测 vs 回归评测、grader 漂移、LLM-as-Judge 的 Kappa 校准。

### 7.2 工程能力（系统设计）

- 评测平台本身就是完整系统：trace 采集 → 评测集管理 → 运行器 → grader → 门禁 → 告警，涉及消息队列、存储、CI 集成、时序监控。
- 复用你已有的 Pulsar / Milvus / Redis / SSE，能体现企业级系统设计能力。

### 7.3 评测能力（前沿 + 硬核）

- LLM-as-Judge 的偏见消除、RAGAS 指标实现、轨迹级评测，都是 2026 前沿且能落到代码的话题。
- 有"天然验证器"：评测有分数、检索有 Recall/Precision，可验证，比"主观好坏"方向更能证明能力。

### 7.4 面试可聊点清单

1. "你为什么区分能力评测和回归评测？"（AWS 框架）
2. "你的 LLM-as-Judge 怎么保证一致？Kappa 多少？有没有 Unknown 选项？"（Anthropic）
3. "agent 漂移怎么检测？输入漂移和输出漂移各用什么信号？"（嵌入质心偏移 + 分布监控）
4. "pass@k 和 pass^k 的区别？什么时候看哪个？"（非确定性）
5. "你的 grader 会不会也漂移？怎么防？"（CORE-Bench 42%→95% 案例）
6. "trace 采集用的是什么标准？"（OpenTelemetry GenAI Semantic Conventions）
7. "怎么把线上 Bad Case 沉淀成回归评测集？"（闭环）

---

## 8. 与现有技术栈契合度（极高）

这是**所有方向里最契合**的一个——你已经有一大半：

| 你已有的 | 对应价值 |
|---|---|
| `RunEngine` 事件溯源（run/event 落库） | **trace 基座**——已落库每个 tool_called/tool_result/final_answer |
| `agent_core/run_engine.py` 的 `events_since` / 断线补发 | **trace 回放**原语已具备 |
| 前几轮写的评估框架（RAGAS/Kappa/五层记分卡） | **grader + 指标体系**方法论已就绪 |
| Milvus 向量检索 | 评测集相似度去重、输入漂移的嵌入质心偏移检测 |
| Pulsar 异步队列 | 批量评测任务的异步调度 |
| Redis pub/sub + SSE | 评测过程的实时进度可见 |
| 多租户 + JWKS | 多客户隔离的评测平台 |
| OpenAI 兼容 LLM | 直接接 RAGAS/AgentEvals 的 LLM-as-Judge |

**本质**：你之前为"个人知识助手"写的评估/监控框架，**换个服务对象就能独立成产品**——从"给自己的 agent 做监控"变成"给别人的 agent 做评测"。

---

## 9. 可落地的 Demo 设想

### 9.1 核心 Demo：带 trace 回放 + RAGAS 打分 + 回归门禁的评测看板

一个能现场演示、能讲出深度、有数字的成品：

```
┌─────────────────────────────────────────────────────────┐
│              Agent 评测看板（可演示）                      │
├─────────────────────────────────────────────────────────┤
│ ① Trace 回放：选一条 run → 时间轴逐事件回放               │
│    tool_called / tool_result / final_answer / 中间推理    │
│                                                          │
│ ② 评测集管理：golden set 版本化，支持 CRUD + 导入导出      │
│                                                          │
│ ③ 一键评测：跑 RAGAS 四大指标 + 轨迹级打分                 │
│    faithfulness / relevancy / precision / recall          │
│    + LLM-as-Judge 轨迹打分（AgentEvals 风格）             │
│                                                          │
│ ④ 回归门禁：接 CI，分数下降 → 拦截发版                     │
│    展示"改 prompt 前后分数对比"的拦截效果                  │
│                                                          │
│ ⑤ 漂移看板：任务成功率 / 忠实度 7 天滚动均值               │
│    演示"API 限流导致漂移"的可视化告警                      │
│                                                          │
│ ⑥ 成本归因：token 级成本 + 时延瀑布图                      │
└─────────────────────────────────────────────────────────┘
```

### 9.2 Demo 的"亮点瞬间"（面试现场能打）

1. **时间旅行调试**：现场复现一条失败 trace，逐 tool 调用回放，定位到"第 3 步工具返回格式变了"。
2. **改 prompt 触发门禁**：现场改一个 prompt，跑回归评测，分数从 0.85 掉到 0.6，门禁拦截，展示"评测驱动开发"闭环。
3. **漂移告警**：注入"API 限流"，展示成功率 7 天滚动均线下降 → 触发告警，讲清楚"发布前测试抓不到、只能采样监控抓"。
4. **grader 自检**：展示 LLM-as-Judge 与人工标注的 Kappa 一致性报告，讲出"评分器也会漂移"的深度。

### 9.3 进阶 Demo（可选加分）

- 面向 RL/微调团队，把 grader 的 pass rate 作为**课程信号**反馈（"grader 即产品、pass rate 即课程信号"）。
- 垂直 grader：做"数据 agent 的 SQL 正确性 grader"或"检索 agent 的 Recall/Precision grader"——有天然可验证答案，比通用评测更有说服力。

---

## 10. 结论：校招含金量评估

### 10.1 评分

| 维度 | 评分 | 说明 |
|---|---|---|
| 大厂需求 | 🟢 极高 | 腾讯/字节/阿里/美团评测组 2026-11 仍在批量招聘，明确"Agent 评测""Harness 验证工程" |
| 能力体现 | 🟢 极高 | 方法论 + 工程 + 评测三合一，稀缺能力 |
| 技术深度 | 🟢 高 | LLM-as-Judge、漂移检测、轨迹级评测有深挖空间 |
| 面试可聊性 | 🟢 极高 | 面试官（评测组）熟悉且能聊出亮点，JD 里的词就是你 Demo 的词 |
| Demo 可行性 | 🟢 极高 | 复用 RunEngine + 评估框架，有分数可验证 |
| 契合现有代码 | 🟢 极高 | 所有方向中最高，trace 基座已就绪 |

### 10.2 最终判断

**这是对你校招含金量最高的方向之一**，理由：

1. **需求端硬**：大厂评测组是 2026 年最活跃的招聘方向之一，且明确需要"懂评测方法论的工程能力"，而非纯算法。
2. **供给端稀缺**：美团原话"掌握评测认知的人极其稀缺，大量项目死于停在 Demo、卡在扩量、说不清业务价值"——你能讲清楚评测，本身就是稀缺性。
3. **复用度最高**：你不是从零起，而是把已有的 RunEngine + 评估框架产品化，Demo 能做得比其他方向更深、更快。
4. **对标清晰**：OpenAI Agent Evals、LangChain AgentEvals、Langfuse 都是现成的对标物，面试可聊空间大。

### 10.3 风险（诚实评估）

- **巨头 SDK 化**：OpenAI/LangChain 在做通用评测层，通用层会被吞。**应对**：要么自托管/开源卡位（Langfuse 路线，数据合规需求真实存在），要么垂直做某类 agent 的专用 grader（如 SQL/检索/代码正确性 grader）。
- **离业务远**：grader 需要真实场景数据才有价值，纯基础设施冷启动难。**应对**：校招场景下这不是问题——你用"给自己的 agent 评测"作为 Demo 数据源即可，面试看的是能力和方法论，不是商业冷启动。

---

## 附：参考资料清单（面试可引用）

1. 美团技术团队《Agent 评测白皮书》系列（2026-09）——中文最完整落地框架
2. Anthropic《Demystifying evals for AI agents》——方法论基线
3. Google《Agent Quality》白皮书（2025-11）——四大质量支柱
4. 姚顺雨《The Second Half》（2025-04）——评测重要性论点
5. OpenAI Agent Evals / LangChain AgentEvals——产品对标
6. NeurIPS 2025 RBD（arXiv:2505.17100）——LLM-as-Judge 去偏
7. Microsoft AI Red Team《Taxonomy of Failure Mode in Agentic AI Systems》——安全失败模式
8. Harness-Bench——"模型不是瓶颈，Harness 才是"
9. SWE-bench / GAIA / τ-bench / AgentBench / WebArena——评测基准
10. 各大厂真实招聘 JD（腾讯/字节/阿里评测岗，2026-11）
