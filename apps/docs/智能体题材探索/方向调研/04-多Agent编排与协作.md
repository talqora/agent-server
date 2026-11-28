# 多 Agent 编排与协作（Multi-Agent Orchestration）方向调研

> 调研日期：2026-11
> 调研对象：面向校招的项目方向选型，对标字节/阿里/腾讯/百度/Google/Meta/OpenAI/Anthropic 多 agent 团队招聘需求
> 前置结论：本方向是「Agent 赛道」里技术纵深最厚、最能体现分布式/系统设计/前沿工程能力的方向之一，且与候选人现有技术栈（FastAPI + Pulsar + Milvus + Redis + 事件溯源 RunEngine）高度契合。

---

## 一、方向定义与边界

### 1.1 什么是「多 Agent 编排」

**多 Agent 编排（Multi-Agent Orchestration）** 是指：将若干相对独立、职责不同的 AI Agent 组织起来，通过一套**显式的协调机制**（路由/交接/监督/协商），让它们分工协作完成单个 Agent 难以独立完成的复杂任务，并保证整个流程**可控制、可恢复、可观测**。

它回答的核心问题是四个：

1. **哪些 Agent 会运行**（谁参与）
2. **以什么顺序/拓扑运行**（怎么流转）
3. **谁来决策下一步交给谁**（谁说了算）
4. **如何保证整个协作是可靠、可追溯、可恢复的**（工程底座）

OpenAI Agents SDK 官方文档把「编排」精确定义为：*编排是应用中智能体的运行流程——哪些智能体会运行，以什么顺序运行，以及它们如何决定接下来要做什么*。这一定义是理解整个方向的锚点。

### 1.2 协作的四种形态

多 Agent 协作不是单一模式，而是四种形态的谱系：

| 形态 | 控制流 | 典型代表 | 适用场景 |
|------|--------|----------|----------|
| **交接（Handoff）** | 控制权在 agent 间整体转移，同一时刻只有一个活跃 | OpenAI Swarm/Agents SDK、LangGraph Swarm | 客服分流、按技能路由 |
| **分工（Division of Labor / 并行）** | 多个 agent 并行处理无依赖子任务，主控汇总 | Anthropic 多 agent 研究系统、MegaAgent | 多维度调研、代码审计 |
| **协作（Collaboration / 监督）** | 中心 supervisor 调度 worker，星型拓扑 | LangGraph Supervisor、MetaGPT SOP | 复杂工作流、软件生产 |
| **竞争（Competition / 对抗）** | 多个 agent 产出方案互相挑战、择优 | Anthropic「对抗式」策略、辩论式系统 | 高质量决策、自我纠错 |

### 1.3 与单 Agent 的本质区别

单 Agent 是「一个 LLM + 一组工具」的决策主体；多 Agent 则是「多个决策主体 + 一套协调协议」。关键差异不在「数量」，而在**工程边界**：

- **上下文隔离**：每个子 agent 拥有独立上下文窗口，避免「上下文污染」，也让并行处理成为可能。
- **职责边界**：专业化体现在不同的工具集、权限、输出契约和评测标准上，而非仅仅换一个 system prompt 人设。
- **状态显式化**：状态必须在 agent 之间**显式传递**（子 agent 不继承主 agent 的历史），这既是多 agent 的能力来源，也是成本来源。

### 1.4 什么时候才真正需要多 Agent（边界判断）

这是面试最容易被追问、也最体现工程判断力的地方。**默认起点永远是单 Agent**（LangChain 官方明确建议：先单 Agent + 良好提示工程 + 加工具）。升级为多 Agent 需要出现**明确的架构边界信号**：

1. **上下文溢出**：单个 Agent 的上下文窗口无法稳定承载任务所需的信息量。
2. **能力过载**：工具与职责过多导致决策困难（经验阈值：单 Agent 工具 ≤5 个左右，超过就应显式路由）。
3. **职责冲突**：任务天然存在目标冲突（如「激进生成」vs「保守审核」），单 Agent 会输出平庸折中。
4. **天然并行**：子任务可拆分为边界清晰的独立证据集合，且无相互依赖。
5. **团队/组织边界**：不同团队负责不同能力域，需独立演进（这是企业场景而非 Demo 场景）。

**过度设计的典型信号**（反面清单）：任务线性强依赖、纯粹为了「显得高级」而拆、单 Agent 还没打磨好、对成本/延迟敏感。经验法则：**「很多所谓需要多 Agent 的问题，本质是单 Agent 的上下文管理或工具设计没做好。」** 这条判断标准本身，就是校招面试的加分答案。

---

## 二、业界最新研发进展（2025–2026）

### 2.1 时间线（关键节点）

| 时间 | 事件 | 意义 |
|------|------|------|
| 2024-10-12 | OpenAI 开源实验性框架 **Swarm** | 首次提出「agent + handoff」极简原语 |
| 2025-03-11 | OpenAI 发布 **Agents SDK**（Swarm 生产级升级） | Handoff/Guardrails/Tracing 三原语标准化 |
| 2025-01 | Microsoft Research 发布 **AutoGen v0.4** | 基于 actor 模型全重写，事件驱动 |
| 2025-03 | 新加坡国立大学等发表 **MegaAgent**（ACL 2025 Findings） | 无预定义 SOP 的大规模自治多 agent 系统 |
| 2025-04-09 | Google 发布 **ADK** + **A2A 协议**（Cloud Next 25） | A2A 成为跨厂商 agent 互操作标准 |
| 2025-06-23 | A2A 捐献给 Linux Foundation | 标准进入中立治理 |
| 2025-10-01 | 微软发布 **Microsoft Agent Framework** 公开预览 | AutoGen 与 Semantic Kernel 合并，AutoGen 进入维护模式 |
| 2026-04-03 | Microsoft Agent Framework **1.0 GA** | 正式取代 AutoGen，企业级多 agent 编排 |
| 2026-05 | LangGraph **1.2** 发布 | 持久化执行（Durable Execution）成为生产底座 |
| 2026-07-07 | Anthropic 在开发者大会发布**多智能体编排**（公测） | 主 agent + subagent + advisor + dynamic workflow |

### 2.2 OpenAI Swarm / Agents SDK 的 Handoff 原语

OpenAI Agents SDK 的设计哲学是「极简主义」——用**三个原语**覆盖大多数场景：

- **Agent**：带配置的模型实例（instructions + tools + 可选子 agent）。
- **Handoff（交接）**：agent 之间转移控制权的机制——当前 agent 判断「这事该同事管」，就把**整个对话上下文**移交给子 agent，接手的 agent 以自己的指令和工具继续。**多 agent 协作被简化为「像调用工具一样的移交」**。
- **Guardrails（护栏）**：输入/输出的并行校验器（独立轻量模型或规则），与主逻辑并行跑，不合格直接拦截。
- 另有 **Tracing（追踪）** 作为可观测性底座。

核心思想：**「大多数 Agent 应用的核心是一个主 Agent + 几个专业子 Agent + 每边一道护栏」**——不需要图、不需要显式状态机。这是对 LangGraph 重量级图模型的一种回应：handoff 用「LLM 决策」取代「代码硬编码的复杂状态机」。

### 2.3 LangGraph：Supervisor / Swarm / Subgraph

LangGraph 以**图**为核心抽象（节点 = 一次模型/工具调用，边 = 控制流，状态 = 显式对象），提供了三类多 agent 预构建实现：

- **Supervisor（监督者）**：中心化星型拓扑。一个 supervisor agent 把 worker agents 当作「工具」通过函数调用来选择/激活，路由逻辑明确、可预期。
- **Swarm（蜂群）**：去中心化点对点。基于 `langgraph-swarm` 包，agent 根据专长**动态交接控制权**，系统记住「上一个活跃 agent」保证对话连续性；同一时刻只有一个 agent 活跃。
- **Subgraph（子图）**：把已构建的 agent 图作为子图嵌入更大的图，支持层级化组合与复用。

LangGraph 的关键差异化能力是 **Checkpoint / 持久化执行（Durable Execution）**：每个 super-step 后序列化全程序状态，进程崩溃后可从中断点精确恢复（而非重来），支持无限期挂起等待人类审批、time travel 回放调试。这使其成为 Uber、LinkedIn、Klarna 等生产环境的选择。

> 关键对比：LangGraph 用「显式状态图」保证可控性；OpenAI Agents SDK 用「handoff 原语」追求极简。前者适合复杂长流程生产系统，后者适合中等复杂度、快速迭代。二者并非替代关系，而是「图 vs 原语」两种编排哲学。

### 2.4 AutoGen 事件驱动与「多 Agent 何时是过度设计」

AutoGen 是 Microsoft Research 2023 年开创「多 agent 对话协作」范式的框架，核心思想是把多 agent 系统建成一场**「群聊」**。2025-01 的 **v0.4** 围绕 **actor 模型（演员模型）** 全重写：

- **异步消息传递**：agent 即 actor，消息是唯一的进程间通信（IPC）。
- **事件驱动**：通过事件总线实现订阅/发布，消息投递与消息处理解耦。
- **故障隔离**：故障按 actor 隔离，天然并发。
- 三层 API：Core / AgentChat / Extensions；支持 Python + .NET 跨语言。

**重要演进**：2025-10 起 AutoGen 与 Semantic Kernel 合并为 **Microsoft Agent Framework**，AutoGen 进入**维护模式**。2026-04 发布 MAF 1.0 GA。这意味着**新项目不应再选 AutoGen**，这是「框架选型」里必须注意的时间敏感事实。

AutoGen 的另一个启示是它对「多 agent 何时过度设计」的早期反思：**任务简单、步骤线性时，多 agent 只是徒增 token 成本与协调开销**。微软系的演进轨迹本身（从群聊式 → actor 模型 → 并入企业框架）也印证了「多 agent 的价值在于工程可靠性，而非角色数量」。

### 2.5 Anthropic：2026 年多 agent 编排的「新范式」

Anthropic 2026-07 在开发者大会发布的多智能体编排，代表了**大模型原厂的最新方向**，其理念与开源框架显著不同：

- **主 agent + subagents（子代理）**：主 agent 自行委派任务给子 agent，每个子 agent 在**隔离的上下文**中并行运行。
- **advisor（顾问）模式**：agent 卡住时「呼叫一个更聪明的朋友」——用一个更强的模型提供建议。
- **dynamic workflows（动态工作流）**：主 agent 编写一个「在后台运行多个 agent 并合并结果」的程序。
- **对抗式（competitive）策略**：两个 agent 互相挑战求解，择优。

Anthropic 官方工程团队的判断极具指导价值：**「Agent 的脚手架（编排层/harness）正在变薄」**——模型推理和工具调用能力增强后，过去需要大量 if-else 流程控制代码的地方，现在可以让模型自主决策；**编排的重点正在从「控制每一步」转向「设计 agent 之间如何协作」**。

Anthropic 2025 年发布的多 agent 研究系统（orchestrator-worker 架构）实测数据：在广度优先查询上**性能提升高达 90%，但产生更高的 token 成本**——这是「并行换取时间、以成本为代价」的直接证据。

### 2.6 学术前沿（2025–2026）

- **MegaAgent（ACL 2025 Findings）**：无预定义 SOP 的大规模自治多 agent 系统。采用「boss agent → admin agent → worker」的分层任务管理 + 每个 agent 生产-消费者模式，实现大规模 agent 间的自主合作与故障容忍。
- **M-GRPO**：多 agent 强化学习的训练侧创新，用 Trajectory Alignment 解决各 agent 调用频率不同的反向传播中断问题，在 GAIA、XBench-DeepSearch、WebWalkerQA 上持续优于单 agent GRPO。
- **动态角色分配（2026）**：比「所有角色用同一模型」最多高 74.8%，说明角色与结构本身的灵活性是下一个研究前沿。
- **MANTA（2026）**：在信息检索、工具使用、规划、工作流执行、数学推理五个基准上平均 74.0 分。

---

## 三、核心技术模块与核心功能拆解

一个完整的多 Agent 编排系统，应拆解为以下模块：

### 3.1 Agent 抽象
- 统一的 agent 定义（instructions + tools + 输出契约）。
- 关键是**输出契约（schema）**：每个 agent 返回结构化结果而非自由文本，这是后续路由、评测、组合的前提。
- 区分「agent」与「工具」：agent 是决策主体，工具是被动能力。多 agent 的本质是「多个决策主体」。

### 3.2 Handoff / 路由
- **确定性路由**（代码决定下一步）vs **LLM 路由**（模型决定下一步）vs **混合**。
- Handoff 的三种粒度：整体上下文移交（OpenAI）、状态显式传递（LangGraph）、消息传递（AutoGen）。
- 路由决策需要记录在案（用于追踪和调试）。

### 3.3 通信协议
- **框架内**：handoff、消息、共享状态、函数调用。
- **跨框架/跨厂商**：**A2A 协议**（Agent Card 能力发现 + task 生命周期 + artifact 产物）、**MCP**（agent 与工具/数据之间）、**ANP**（Agent Network Protocol，中国信通院主导的国产标准）。
- 一句话分工：**MCP 连接 agent 与工具，A2A 连接 agent 与 agent**。

### 3.4 共享状态
- 状态 schema 设计（哪些 channel、每个 channel 的 reducer：append/overwrite）。
- 状态的作用域：全局共享 vs 会话隔离 vs agent 局部。
- 状态的显式传递与序列化（可恢复执行的前提）。

### 3.5 任务分配
- Supervisor 中心分配、Swarm 自治分配、动态角色分配。
- 任务分解（planning）与子任务依赖图（DAG）。

### 3.6 监督者模式（Supervisor）
- 中心决策者 + worker 工具化。
- 决策记录、任务进度跟踪、异常兜底。

### 3.7 会话管理
- thread_id / session 关联、多轮上下文管理。
- 跨 agent 的会话连续性（谁在上一个活跃）。
- 长短期记忆（短期工作记忆 + 跨会话长期记忆）。

### 3.8 可观测性（Observability）
- Tracing：每次 handoff、每次工具调用、每个 agent 的输入输出全程记录。
- 结构化日志、事件溯源、检查点（checkpoint）。
- 评测闭环（见第四节）。

---

## 四、技术难点

多 Agent 的难点几乎全部是**分布式系统**的经典难点在 LLM 场景下的复现，这正是它能体现工程硬实力的原因。

### 4.1 Agent 间通信
- 上下文传递的**信息丢失**：交接时如何压缩、选择传递哪些上下文（子 agent 不继承父历史）。
- 通信协议的不统一：跨框架需要 A2A 之类标准，框架内需要一致的消息 schema。
- 通信开销：每次交接都是 token 成本 + 延迟。

### 4.2 状态一致性
- 多个 agent 并发读写共享状态时的竞态。
- 状态 schema 演进与向后兼容。
- 「有效一次」（exactly-once）语义：崩溃重试不能重复副作用。

### 4.3 错误传播
- **级联错误**：上游 agent 的幻觉/失误被下游当成事实继续处理，越滚越大（MetaGPT 论文称其为「级联幻觉」，用 SOP 缓解）。
- **错误归因（failure attribution）**：谁错了、哪一步错了。这是 2025 年 ICML Spotlight 论文 **Who&When** 提出的全新任务——首个自动化失败归因基准（127 个失败日志 + 细粒度 who/when/why 标注），**当前最优方法正确率仅 53.5%**，说明这是公认的硬问题。

### 4.4 成本爆炸
- 多 agent 的 token 消耗随 agent 数和交接次数线性甚至超线性增长。
- Anthropic 实测：并行多 agent 性能提升 90% 但 token 成本更高。
- 单 Agent 可省 2–10 倍 token（当无需真并行时）。

### 4.5 评测
- 传统静态 benchmark 无法覆盖多步、工具使用、协作的失效模式。
- 专用评测框架：**AgentCompass**（部署后监控 + 调试）、**TRAIL**、**Who&When**（失败归因）。
- 评估维度：任务完成率、错误恢复能力、成本、延迟、一致性。

### 4.6 调试
- 多条交织执行轨迹的追责与归因。
- 需要 time travel 回放、检查点恢复、可视化轨迹（LangGraph/LangSmith 提供）。
- 分布式 agent 的断点续跑与人在环中断。

---

## 五、关键框架 / 论文 / 开源项目

| 项目 | 定位 | 核心要点 |
|------|------|----------|
| **OpenAI Agents SDK** | OpenAI 官方，轻量多 agent | 三原语：Agent/Handoff/Guardrails + Tracing；Swarm 的生产级升级 |
| **LangGraph** | LangChain，图状态机 | Supervisor/Swarm/Subgraph；Checkpoint 持久化执行；生产级可追踪可调试 |
| **AutoGen (v0.4)** | Microsoft，actor 模型 | 事件驱动、异步消息、故障隔离；已并入 MAF 进入维护模式 |
| **Microsoft Agent Framework** | 微软，企业级 | AutoGen + Semantic Kernel 合并；2026-04 1.0 GA；顺序/并发/交接/群聊编排 |
| **CrewAI** | 角色协作 | Crew（自治团队）+ Flow（确定性生产编排）两层；角色扮演、动态任务分配 |
| **MetaGPT** | SOP 软件公司 | 「Code = SOP(Team)」；产品经理+架构师+工程师流水线；缓解级联幻觉 |
| **Google ADK** | 代码优先、模型中立 | 事件驱动运行时（Runner）；原生 MCP + A2A；多语言；「把 agent 当微服务设计」 |
| **A2A 协议** | Google，agent 互操作标准 | Agent Card 能力发现 + task 生命周期 + artifact；已捐 Linux Foundation |
| **MegaAgent** | 大规模自治多 agent | 无预定义 SOP；分层任务管理（boss/admin/worker）+ 生产者-消费者 |
| **CAMEL** | 角色扮演协同 | 早期经典；双 agent 对话协同；研究群体行为 |
| **Magentic-One** | 微软通用 agent | 通用编排器 + 专用 agent 团队 |

**时间敏感的选型提醒（2026-11 时点）**：
- 新项目**不要选 AutoGen**（维护模式），改选 MAF 或 LangGraph。
- 轻量快速 → OpenAI Agents SDK；复杂长流程生产 → LangGraph；Google 生态 → ADK；跨厂商互操作 → A2A。

---

## 六、大厂布局

### 6.1 国外大厂

| 公司 | 团队/产品 | 多 agent 相关动作 |
|------|-----------|-------------------|
| **OpenAI** | Agents SDK 团队 | Swarm → Agents SDK；handoff 原语标准化 |
| **Anthropic** | Claude 平台团队 | 2026-07 多 agent 编排（subagent/advisor/dynamic workflow/对抗式）；Agent Teams |
| **Google** | Google Cloud / DeepMind | ADK + A2A 协议；Vertex AI Agent Engine；Who&When 合作 |
| **Microsoft** | Microsoft Research + Agent Framework 团队 | AutoGen → Microsoft Agent Framework |
| **Meta** | FAIR | 多 agent 研究（M-GRPO 等论文）；LLM agent 协作 |

### 6.2 国内大厂

| 公司 | 团队/产品 | 多 agent 相关动作 |
|------|-----------|-------------------|
| **字节跳动** | 扣子（Coze）、火山引擎 HiAgent | HiAgent 2.0「Agent DevOps」理念（策略规划/能力开发/评测全链路）；扣子零代码编排 + 800+ 插件 |
| **阿里巴巴** | 阿里云百炼、钉钉 | 百炼全生命周期 MCP 服务；多专家 Agent 协作（用户研究专家等）；多款智能体整合为千问办公 |
| **腾讯** | 元器、WorkBuddy、混元 | 元器 Agent 平台；「用户提出需求后系统自动调度多位专家 Agent 协同」 |
| **百度** | 文心智能体、千帆、心响 App | 心响「主智能体拆解需求为可执行子任务」；文心 AgentBuilder |

### 6.3 市场数据（用于论证「热度」）

- IDC：2025 年中国企业级 Agent 市场规模约 **190 亿元**，2025–2028 复合增长率超 **110%**。
- 新声研究院：2025 年中国 AI Agent 整体市场超 **580 亿元**，企业级占七成以上。
- 麦肯锡《2026 企业级 AI 代理经济报告》：多 agent 协作系统任务完成率较单体提升 **4.2 倍**，错误恢复能力增强 **67%**。
- 中国信通院数字原生推进方阵（DNA）发布《2025 AI Cloud Agent 技术及产业应用洞察报告》，系统解析 MetaGPT/CrewAI/AutoGen 与 MCP/ANP/A2A。

> 结论：多 agent 是当前国内外大厂 Agent 团队**都在投入**的共识方向，不是小众玩具，校招简历写这个方向有真实的对口招聘需求。

---

## 七、校招能力体现：这个方向能体现什么

多 Agent 编排是「AI 前沿」与「经典系统设计」的交汇点，能同时体现三方面能力，这是它作为校招方向的最大价值：

### 7.1 分布式系统能力（核心亮点）
- 并发/并行控制、消息传递、故障隔离、崩溃恢复、幂等、exactly-once。
- 这直接映射到分布式系统八股：一致性、可用性、容错、负载均衡。
- 候选人已有 Pulsar + 事件溯源 RunEngine，天然是「分布式底座」，可以讲「如何用消息队列实现 agent 间可靠的异步通信」。

### 7.2 系统设计能力
- 从单机到多机、从同步到异步、从内存到持久化的架构演进判断力。
- 「什么时候需要多 agent、什么时候是过度设计」的边界判断——这是资深工程师才有的 trade-off 思维。
- 状态 schema 设计、路由策略、可恢复执行的工程化。

### 7.3 前沿工程能力
- 对 2025–2026 最新框架（Agents SDK/LangGraph/ADK/A2A）的实操与横向对比。
- 对「编排层变薄」「agent 即微服务」等前沿工程理念的理解。
- 评测与可观测性（tracing、failure attribution）——这是当前最稀缺的能力。

### 7.4 面试可聊点（具体到话术）

1. **「你为什么用多 agent 而不是单 agent + 工具？」** → 背出边界信号（上下文溢出/能力过载/职责冲突/真并行），并主动说「大多数场景单 agent 就够，这是过度设计陷阱」。
2. **「你的 agent 之间怎么通信？」** → handoff vs 消息 vs 共享状态 vs A2A 的区别与选型。
3. **「系统挂了怎么恢复？」** → 检查点、持久化执行、幂等、事件溯源、Pulsar 重试。
4. **「多 agent 怎么保证结果一致/正确？」** → 级联错误、失败归因（Who&When）、对抗式/监督式纠错。
5. **「怎么评测你的系统？」** → 任务完成率 + 错误恢复 + 成本 + 延迟，AgentCompass/Who&When。

---

## 八、与现有技术栈的契合度（极高）

候选人现有：**FastAPI + Pulsar + Milvus + Redis + OpenAI 兼容 LLM + 事件溯源 RunEngine + 队列**。这套栈与多 agent 编排是**天作之合**，契合点如下：

| 现有组件 | 在多 agent 编排中的角色 | 契合说明 |
|----------|------------------------|----------|
| **Pulsar 队列** | agent 间异步通信总线 | 天然支持发布/订阅、消息持久化、重试、DLQ（死信队列）；对应 AutoGen v0.4 的「事件总线」、MegaAgent 的「消息传递」 |
| **事件溯源 RunEngine** | 持久化执行 + 检查点 + 时间旅行调试 | 与 LangGraph 的 Checkpoint/Durable Execution 是**同一套思想**——事件日志即状态真相，可重放、可恢复、可审计 |
| **Redis** | 共享状态缓存、会话状态、分布式锁、限流 | agent 间共享状态、session 存储、并发控制 |
| **Milvus** | agent 的记忆/检索 | 长期记忆、跨会话事实库、agent 技能检索 |
| **FastAPI** | 编排器/agent 服务的接入层 | A2A 协议本身就是 HTTP + JSON-RPC，FastAPI 天然适配 |
| **OpenAI 兼容 LLM** | 各 agent 的模型后端 | 直接对接任意 OpenAI 兼容模型，模型无关 |

**核心卖点**：候选人的**事件溯源 + 队列**底座，恰好是当前多 agent 领域最前沿、最稀缺的能力——**持久化执行（Durable Execution）**。业界（LangGraph 1.2、Microsoft Agent Framework）2026 年才把「持久执行」作为生产底座力推，而候选人的 RunEngine 已经是这个思想的实现。这不是「从零开始」，而是「已有硬核底座 + 补一个编排层」。

---

## 九、可落地的 Demo 设想

### 9.1 核心 Demo：「多 Agent 编排器」—— 一个分工完成复杂任务的编排引擎

**目标**：做一个可演示的、带持久化执行能力的多 agent 编排器，展示「handoff + supervisor + 事件溯源 + 队列」的完整闭环。

**Demo 场景建议（选其一深做）**：

- **方案 A：深度调研/报告生成器**（最贴合「调研」题材）
  一个 Planner agent 拆解调研主题 → 并行派发给多个 Researcher agent（各查不同维度，Milvus 检索 + 工具调用）→ Critic agent 交叉验证 → Writer agent 汇总成报告。展示：supervisor 编排、并行、对抗式纠错、handoff。

- **方案 B：代码审计/生成流水线**（MetaGPT 风格）
  Architect → Coder → Reviewer → Tester 的 SOP 流水线，展示确定性编排 + 状态传递。

- **方案 C：客服/任务分流系统**（Swarm/Handoff 风格）
  展示 LLM 驱动的动态 handoff 路由。

**技术亮点（务必体现，这是 Demo 的差异化）**：

1. **持久化执行**：任务跑一半崩溃，重启后从检查点续跑（复用 RunEngine），这是 90% 的 Demo 项目做不到的。
2. **Pulsar 异步编排**：agent 间通过 Pulsar 消息通信，支持并行、重试、DLQ，展示「可靠异步」而非「内存循环」。
3. **A2A 兼容接口**：把每个 agent 暴露为 Agent Card，支持跨 agent 能力发现（对标 Google A2A）。
4. **Tracing + 失败归因**：全程事件溯源记录每次 handoff/工具调用，出错时能定位「是哪个 agent 在哪一步错了」。
5. **成本可控**：展示「何时并行、何时串行」的决策，以及 token 成本统计。

**可演示的量化效果**（对标业界数据）：并行多 agent 相对串行单 agent 的延迟降低、任务完成率提升、以及「崩溃后可恢复」的现场演示（这是最有记忆点的）。

### 9.2 进阶 Demo：跨框架/跨厂商互操作

用 A2A 协议把「自己的 agent」和「第三方 agent（如调用外部 API 的 agent）」编排起来，展示标准协议层，对标 Google A2A 的核心理念。

---

## 十、结论：对校招的含金量评估

### 10.1 含金量评级：★★★★★（高，推荐作为首选方向）

**理由：**

1. **技术纵深最厚**：横跨 AI 前沿 + 分布式系统 + 系统设计，是 Agent 赛道里「最能体现硬核工程能力」的方向（相比之下，「生成即运行」「数据分析 Agent」等更偏应用层）。
2. **与现有栈零成本契合**：事件溯源 + Pulsar 已经是「持久化执行 + 异步编排」的实现，不是从零开始，而是「给已有硬核底座补一个 AI 编排层」——简历上可以写「基于事件溯源与 Pulsar 构建了带持久化执行能力的多 agent 编排引擎」。
3. **大厂真实对口**：字节扣子/HiAgent、阿里百炼、腾讯元器、Google ADK、OpenAI Agents SDK、Anthropic 多 agent 编排，几乎每一家都在做，且有明确团队和产品。
4. **面试可聊点密集**：分布式一致性、故障恢复、成本权衡、评测、失败归因，每个都能展开成有深度的技术对话。
5. **前沿时效性**：Durable Execution、A2A、handoff 原语、编排层变薄——这些都是 2025–2026 最新话题，掌握它们本身就是「跟得上前沿」的证明。

### 10.2 风险与注意

1. **「过度设计」质疑**：面试官极可能问「你为什么要多 agent」。必须能清晰论证边界，否则显得「为了概念而堆概念」。**务必把单 agent 作为对照基线，用数据说话**。
2. **成本与复杂度**：Demo 需要控制 agent 数量和规模，避免 token 成本失控；建议用较小模型做 worker。
3. **框架选型要跟得上**：不要用 AutoGen（已维护模式），优先 LangGraph（持久执行）或 OpenAI Agents SDK（handoff），并主动展示「为什么选这个」的判断。

### 10.3 最终建议

**推荐将「多 Agent 编排与协作」作为校招项目首选方向**，定位为「分布式多 agent 编排引擎」而非「又一个 Agent 应用」。核心叙事是：

> 「我基于事件溯源和 Pulsar 消息队列，构建了一个带**持久化执行、可靠异步通信、可观测追踪**的多 agent 编排引擎，支持 supervisor/handoff/并行协作三种模式，并实现了 agent 间的失败归因。」

这条叙事同时命中了：**分布式系统（硬核）+ 前沿 AI（时效）+ 系统设计（trade-off 判断）**，是校招 Agent 赛道里含金量最高的组合。

---

## 附：架构参考图

```mermaid
flowchart TD
    User[用户请求] --> Orchestrator[编排器 / Supervisor Agent]

    Orchestrator -->|任务分解 planning| Planner[Planner Agent]
    Planner -->|生成子任务 DAG| Router{路由决策<br/>确定性 / LLM 动态}

    Router -->|handoff| WorkerA[Worker Agent A<br/>专业能力 + 工具集]
    Router -->|handoff| WorkerB[Worker Agent B<br/>专业能力 + 工具集]
    Router -->|handoff| WorkerC[Worker Agent C<br/>专业能力 + 工具集]

    WorkerA --> Bus[(消息总线<br/>Pulsar 队列)]
    WorkerB --> Bus
    WorkerC --> Bus

    Bus -->|异步消息 / 事件| StateStore[(共享状态<br/>Redis + 事件溯源)]
    StateStore -->|状态快照 / 检查点| Orchestrator

    WorkerA --> Memory[(记忆 / 检索<br/>Milvus)]
    WorkerB --> Memory
    WorkerC --> Memory

    Orchestrator --> Critic[Critic / Advisor Agent<br/>交叉验证 / 纠错]

    Critic -->|失败 / 需重做| Router
    Critic -->|通过| Aggregator[结果聚合]
    Aggregator --> Output[最终产物]

    Orchestrator -.->|全程 tracing<br/>事件溯源日志| Trace[(可观测层<br/>Tracing + 失败归因)]

    style Orchestrator fill:#e8f0fe,stroke:#4285f4
    style WorkerA fill:#fef7e0,stroke:#f9ab00
    style WorkerB fill:#fef7e0,stroke:#f9ab00
    style WorkerC fill:#fef7e0,stroke:#f9ab00
    style Bus fill:#e6f4ea,stroke:#34a853
    style StateStore fill:#fce8e6,stroke:#ea4335
    style Trace fill:#f3e8fd,stroke:#a142f4
```

> 图中红色虚线框（事件溯源/检查点）与紫色虚线框（Tracing/失败归因）是**与业界通用多 agent 系统的差异化点**，也是候选人现有技术栈能直接贡献价值的地方。
