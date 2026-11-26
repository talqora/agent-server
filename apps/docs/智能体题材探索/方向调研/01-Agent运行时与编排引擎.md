# Agent 运行时与编排引擎（Agent Runtime & Orchestration Engine）方向调研

> 面向校招项目的技术方向调研：评估「Agent 运行时与编排引擎」作为简历/面试硬核技术题材的含金量，对标字节/阿里/腾讯/百度/Google/Meta/OpenAI/Anthropic 的 agent 团队招聘需求。
>
> 调研时间：2026-11；信息时效：重点覆盖 2025–2026 最新进展。

---

## 目录

1. [方向定义与边界](#1-方向定义与边界)
2. [业界最新研发进展（2025–2026）](#2-业界最新研发进展20252026)
3. [核心技术模块与核心功能](#3-核心技术模块与核心功能)
4. [技术难点（硬骨头在哪）](#4-技术难点硬骨头在哪)
5. [关键框架 / 论文 / 开源项目](#5-关键框架--论文--开源项目)
6. [大厂布局](#6-大厂布局)
7. [校招能力体现](#7-校招能力体现)
8. [与现有技术栈的契合度](#8-与现有技术栈的契合度)
9. [可落地的 Demo 设想](#9-可落地的-demo-设想)
10. [结论：含金量评估](#10-结论含金量评估)

---

## 1. 方向定义与边界

「Agent 运行时与编排引擎」是一个统称，业内实际由三个边界重叠但职责不同的概念组成。校招面试里最容易露怯的地方，就是把它们混为一谈。先厘清：

### 1.1 Agent Runtime（运行时）

**定义**：承载单个 agent「模型调用 + 工具执行 + 状态读写」这一最小循环的执行环境。它回答的问题是——「一个 agent 跑起来时，它的循环在哪里执行、状态存在哪、工具如何被安全调用」。

Runtime 的核心职责是**循环（loop）本身**，而非「多个 agent 怎么配合」：

- 模型的 chat/stream 调用
- 工具（function calling / MCP）的解析与执行
- 状态（messages、中间结果）的持有
- 权限与资源边界（哪些工具能碰、预算多少）

**代表**：OpenAI Agents SDK 的 `Runner`、Google ADK 的 `Agent.run()`、以及本项目 `agent-server` 里 `AgentRunnerService.run()`（`apps/rag-server/src/rag_server/modules/agent/runner.py`）。

### 1.2 Agent Harness（运行外壳 / 约束系统）

**定义**：包裹在模型**之外**的一整套「可控、可编排、可验证」的系统层，让 agent 能稳定完成复杂长程任务。它是「模型 + 纪律」的「纪律」部分。

Anthropic 在 2025-11-26 发布的《Effective harnesses for long-running agents》首次正式把「包裹 agent 循环的外部运行系统」统一命名为 **Harness**，并明确区分「LLM 大脑」与「Harness 运行外壳」。中金 2025 年报告给出最精炼的定义：

> Agent Harness 是在模型外围构建一套可控、可编排、可验证的系统层，使 Agent 稳定完成复杂长程任务。其实质是「模型支持系统」。

一个广为流传的公式（腾讯云 2025 技术文章、CSDN 智能体开发者社区均引用）：

```
Agent = Model + Harness
```

模型是 CPU，Harness 是操作系统——负责资源调度、边界隔离与接口封装。

### 1.3 Orchestration（编排）

**定义**：对「多个 agent / 多个步骤」的执行流进行拓扑控制——决定「谁先跑、谁并行、条件分支、循环、失败回退」。它回答的是「一堆 agent 怎么组合成一个更大的工作流」。

Orchestration 的典型形态：

- **图编排**：LangGraph 的 StateGraph（节点 + 边 + 条件路由）
- **声明式工作流**：Google ADK 2.0 的 Graph-based Workflow（START → Agent → 分支 → END）
- **代码编排**：Temporal Workflow（把编排写成确定性代码，自动持久化）

### 1.4 三者关系（一张图说清）

```mermaid
flowchart TB
    subgraph Orchestration["Orchestration（编排层）"]
        O1["工作流拓扑：节点/边/条件分支/循环/回退"]
        O2["多 Agent 组合：Sequential / Parallel / Handoff"]
        O3["确定性流程 vs 自适应推理的取舍"]
    end

    subgraph Harness["Harness（运行外壳 / 约束系统）"]
        H1["状态与上下文管理"]
        H2["工具执行 + 权限边界"]
        H3["沙箱隔离（E2B / Firecracker / seccomp）"]
        H4["生命周期：重试 / 恢复 / 预算控制"]
        H5["可观测性 + 验证评估 + 治理安全"]
    end

    subgraph Runtime["Runtime（运行时）"]
        R1["Agent Loop：model call → tool call → 状态写回"]
        R2["单 Agent 的状态持有"]
        R3["工具解析与分发"]
    end

    LLM["LLM 模型（大脑）"] --> Runtime
    Runtime --> Harness
    Harness --> Orchestration

    style LLM fill:#e8f0fe,stroke:#4285f4
    style Runtime fill:#e6f4ea,stroke:#34a853
    style Harness fill:#fef7e0,stroke:#fbbc04
    style Orchestration fill:#fce8e6,stroke:#ea4335
```

**关键结论**：Runtime 是「最小可执行单元」，Harness 是「让这个单元在真实环境里不崩的纪律外壳」，Orchestration 是「把多个单元拼成更大任务的拓扑」。三者不是三个独立的「层」，而是从「单 agent」到「长程任务」到「多 agent 系统」的**关注点逐步外扩**。校招面试的加分回答是：**Runtime 解决「能不能跑」，Harness 解决「能不能可靠地跑」，Orchestration 解决「能不能协作地跑」**。

---

## 2. 业界最新研发进展（2025–2026）

这一节是整份调研的「题眼」——它证明这个方向**正处于范式切换期**，而不是一个已经内卷完毕的红海。

### 2.1 共识一：Harness 成为核心壁垒（而非模型）

2025 年，行业形成了一个清晰的共识：**前沿模型能力趋于收敛，Harness 工程质量才是真正的差距所在**。几个硬证据：

- **SWE-bench Verified 榜单**：排名前六的基座模型首尾分差只有 **1.3 分**——模型层面已拉不开差距。
- **同一模型、不同 Harness，性能差异巨大**：Dev.to 社区测算，两个团队用同一个 Claude Sonnet 模型跑同样 benchmark，Team A 得分 **52.4**，Team B 得分 **76.2**，唯一差别是包裹模型的 harness。差距（23.8 分）远超换任何一代模型能带来的提升。
- **Harness-Bench 论文**（arXiv:2605.27922）：在 274 个通用任务上横向对比 harness，结论是「**agent 性能不仅是模型的属性，更是 harness 的属性**」——harness 包含 prompt 模板、action 格式、上下文管理、工具调用方式、工作区访问规则、预算控制、错误恢复机制，即「包裹 LLM 的整个操作层」。

中金的判断更直接：**「Harness 实质是模型支持系统，无法通过几层功能堆叠实现良好效果，更关键的是各层级的职责边界、功能复杂度设置、层级之间的交互规则」**——也就是说，harness 的护城河不在「有多少功能」，而在「各层怎么切分、怎么交互」，这正是**系统设计能力**能发挥价值的地方。

### 2.2 共识二：原生推理模型让「外部编排」部分冗余化

2025 年下半年起，一个突变发生了：**当 Foundation Model 在预训练与 test-time compute 中内置了原生「System 2」推理后，传统 ReAct 等外部循环框架不再是必需品**。

时间线：

- Claude 推出 extended thinking + tool use 原生支持
- GPT-4o 系列把 function calling 做到近乎完美
- Gemini 2.0 内置代码执行、搜索、文件分析
- Anthropic 发布 Claude Agent SDK、OpenAI 发布 Agents SDK、Google 发布 ADK

结论被多个来源印证（Dev.to《How Reasoning LLMs Are Challenging Orchestration》、机器学习大师社区 2026-07 深度分析）：**原生推理取代「蛮力编排」**——LangGraph 式「显式节点图」在需要灵活性与学习式行为时，被「reasoning-native」方案（推理模型 + MCP 工具 + 极简循环）部分替代。

但注意，这不是「编排已死」的片面结论。LangChain 官方论坛的回应是平衡的：推理模型只是「你插入 agent step 的 LLM 变体」，它**不替代**编排层对 state、control-flow、tools、retries、interrupts 的管理。取舍是：

| 维度 | 显式图编排（LangGraph） | 原生推理 + MCP |
|---|---|---|
| 控制 | 显式节点 | 涌现式规划 |
| 调试 | 栈轨迹 | 认知轨迹（CoT） |
| 确定性 | 高 | 有界 |
| 适应性 | 低 | 高 |
| 维护 | 繁琐 | 轻量 |

**对校招项目的启示**：这恰恰是「运行时/Harness」方向的高光——当「编排」的部分价值被模型内化，**剩下的硬价值正是运行时 + harness**（状态持久化、可靠执行、沙箱、恢复），而这正是最难被模型内化的「工程层」。

### 2.3 共识三：四层基础设施的分野——Control Plane / Runtime / Harness / Sandbox

2025 年末到 2026 年，业内把 agent 基础设施拆成四层（综合腾讯云、CSDN、HashiCorp Harness Engineering 范式的表述）：

```
┌─────────────────────────────────────────────┐
│  Control Plane（控制面）                     │
│  编排拓扑、路由、多 agent 调度、任务生命周期   │
├─────────────────────────────────────────────┤
│  Runtime（运行时）                           │
│  agent loop 执行、模型调用、工具分发          │
├─────────────────────────────────────────────┤
│  Harness（约束外壳）                         │
│  状态管理、上下文、重试恢复、预算、可观测      │
├─────────────────────────────────────────────┤
│  Sandbox（沙箱）                             │
│  隔离执行、权限边界、OS 级 enforce            │
└─────────────────────────────────────────────┘
```

### 2.4 里程碑时间线（务必记住这些名字）

| 时间 | 事件 | 意义 |
|---|---|---|
| 2024-06 | LangGraph v0.1 稳定版 | 引入持久化 + HITL |
| 2025-03 | OpenAI Agents SDK 发布（前身 Swarm） | 极简原语：Agent + Handoff + Guardrail + Session |
| 2025-04 | Google ADK 在 Cloud NEXT 发布 | 代码优先 agent 框架 |
| 2025-04 | OpenAI 开源 Codex CLI | agent 运行逻辑开源 |
| 2025-10-20 | Claude Code 推出沙箱功能 | bubblewrap/Seatbelt OS 原生隔离 |
| 2025-10-22 | LangGraph 1.0 GA | durable agent 框架首个稳定版 |
| 2025-11-26 | Anthropic《Effective harnesses for long-running agents》 | 首次统一命名「Harness」 |
| 2025-11 | Google ADK 2.0 | 图工作流运行时 + 任务 API |
| 2026-02-05 | HashiCorp 创始人提出 Harness Engineering 完整范式 | 工程方法论确立 |
| 2026-02-11 | OpenAI 发布官方 Harness 工程实践报告 | 验证 Harness 差距 |

---

## 3. 核心技术模块与核心功能

把一个 agent 运行时/编排引擎拆开，是以下模块的集合。**每一块都对应一个可面试、可写代码、可画图的点**。

### 3.1 状态管理（State Management）

- 单 agent 内：messages 列表、中间变量、tool 调用栈
- 跨 agent：共享状态图、每个节点读写的 state channel
- 关键设计：**状态 schema 的显式定义**（LangGraph 的 `TypedDict`/Pydantic state），让状态可类型检查、可序列化、可断点恢复

### 3.2 事件溯源（Event Sourcing）

- 每一次「动作」（tool_called、tool_result、step 完成）都作为**不可变事件**追加落库，而非只存最终状态
- 好处：完整审计轨迹、可回放、可重建任意时刻状态、可断线补发
- **本项目已实现**：`RunEngine.emit` 先落库（`sequenceNo = max + 1`）再广播（见 `packages/agent-core/src/agent_core/run_engine.py:181-191`）

### 3.3 工具执行（Tool Execution）

- 工具 schema 定义（JSON Schema / MCP）
- 工具网关：参数解析、异常捕获、结果回喂模型
- 工具注册表 + 权限控制（哪个 agent 能碰哪些工具）
- **本项目已实现**：`ToolRegistry` + `_exec_tool` 异常兜底（`runner.py:100-109`）

### 3.4 沙箱（Sandbox）

- 隔离级别：进程（bubblewrap/seccomp）< 容器（Docker）< 微虚机（Firecracker/gVisor）
- 网络白名单、写目录限制、OS 级 enforce
- 代表：E2B（Firecracker，冷启动 ~150ms）、Modal（gVisor）、OpenAI Codex 云端沙箱

### 3.5 重试与恢复（Retry & Recovery）

- 工具级重试、模型调用重试（指数退避）
- 检查点（checkpoint）+ 恢复：从断点继续而非从头重跑
- 幂等性保证（同一步重放不产生副作用）

### 3.6 断线续跑（Resume / Durable Execution）

- 任务跨进程重启、跨天暂停后从确切位置恢复
- 关键：**确定性 + 幂等**，副作用（外部 API 调用）包装成可重放的 task
- LangGraph 的 checkpointer、Temporal 的 event history replay 都是同一思想的实现

### 3.7 人机协作（Human-in-the-loop, HITL）

- 关键节点中断（interrupt）+ 人工审批后继续
- 高风险操作（写库、支付、发邮件）强制人审

### 3.8 多租户（Multi-tenancy）

- 每个用户/租户的 run 隔离、配额、预算
- 资源调度公平性、密钥隔离

### 3.9 可观测性（Observability）

- 全链路 tracing（OpenTelemetry 兼容）
- 每步 token 消耗、费用、延迟、成功率
- 审计日志（谁在什么时候调了什么工具）

### 3.10 预算与费用控制（Budget Control）

- token 预算、费用上限、推理步数上限
- **本项目已实现**：`agent_max_iterations` 步数上限兜底（`runner.py:67`）

---

## 4. 技术难点（硬骨头在哪）

这是简历和面试里最能体现「你不是调包侠」的部分。这个方向的硬骨头，**几乎全是分布式系统 + 可靠执行的问题**，而不是模型问题。

### 4.1 长任务状态持久化（最难）

Anthropic 点出的核心问题：「**每个新 session 开始时，agent 没有任何之前的记忆**」。跨多个 context window（数小时甚至数天）让 agent 持续进步，是开放问题。具体挑战：

- 上下文窗口有限 → 必须「压缩/选择」历史，而不是全塞进去
- 状态必须序列化到可恢复的持久存储，且要**版本化**（状态改了哪步）
- 恢复时不能重放有副作用的操作（幂等性难题）

### 4.2 可靠执行（Durable Execution）

- 进程崩溃、网络抖动、API 限流、服务重启，任务都不能丢进度
- 「至少一次」投递 vs「恰好一次」语义的平衡
- Temporal 的解法：把业务逻辑写成确定性 workflow，状态每步自动持久化，失败时从 event history 重放

### 4.3 上下文管理（Context Management）

- 何时压缩、何时摘要、何时检索外部记忆
- 长对话 token 爆炸 vs 关键信息丢失的权衡
- 上下文是「隐性知识」——这是 harness 难被复制的核心原因之一

### 4.4 可观测性

- 多 agent 系统的因果链极其复杂：一个失败的工具调用可能引发 10 步之后的连锁反应
- 需要「认知轨迹」（模型在想什么）+「系统轨迹」（系统做了什么）双层追踪

### 4.5 可恢复性（Recoverability）

- 断点恢复的粒度：节点级？step 级？工具级？
- 恢复后状态一致性：部分完成的工具调用如何处理
- 故障注入测试（chaos）验证恢复逻辑

### 4.6 权限与安全边界

- agent 是「不可信代码执行者」，工具权限的边界在哪
- 沙箱逃逸风险、提示注入导致的越权调用
- IsolateGPT（NDSS 2025）的 Hub-and-Spoke 架构：跨应用数据泄露率从 **63.4% 降到 < 2%**

**一句话总结难点**：这个方向的难点 = **「让一个不确定性的模型，在一个确定性的、可恢复的、可观测的系统里，长时间可靠地干活」**。模型不确定性 × 系统工程确定性的张力，是它区别于普通 CRUD/普通编排框架的本质。

---

## 5. 关键框架 / 论文 / 开源项目

### 5.1 LangGraph（LangChain）

- **定位**：图驱动的有状态 agent 编排运行时
- **要点**：StateGraph（节点/边/条件路由）、checkpointer 持久化、HITL 的 `interrupt()`、2025-10-22 发布 1.0 GA（durable agent 框架首个稳定版）
- **数据**：月 PyPI 下载超 3800 万（2026）
- **对项目的意义**：它是「事件溯源 + 图编排」的工业参考实现，本项目的 RunEngine 可以视作它的「极简自研版」

### 5.2 OpenAI Agents SDK（2025-03）

- **定位**：轻量生产级 Agent SDK（Swarm 正式版）
- **要点**：三大原语 Agent / Handoff / Guardrail + Session；内置 Tracing（OpenTelemetry 兼容）
- **设计哲学**：极简主义——「一个主 Agent + 几个专业子 Agent + 每边一道护栏」，不需要图
- **对项目的意义**：证明「极简循环 + 可选生产特性」是可行路线，与本项目自建 runner 思路一致

### 5.3 Google ADK 2.0（2025-11）

- **定位**：Google 代码优先 agent 框架，构建生产级智能体
- **要点**：2.0 从「预置骨架」进化为「显式图」——Graph-based Workflows（声明式节点+边）、Dynamic Workflows（程序式）、Prebuilt Workflow Agents；支持 Python/TS/Go/Java/Kotlin
- **生态**：ADK（开发框架）+ Vertex AI Agent Engine（托管运行时）+ A2A 协议（Agent 间通信）
- **对项目的意义**：「编排」的官方参照——Graph 工作流是运行时编排的主流形态

### 5.4 Temporal（Durable Execution）

- **定位**：durable execution 的发明者与定义者
- **要点**：把业务逻辑写成确定性 workflow，状态每步自动持久化，失败时从 event history 重放；工具/LLM 调用作为 Activity 执行（可重试）
- **关键概念**：Durable Execution ≠ 普通 workflow 编排，它是「代码级」的可靠性，运行态可恢复
- **对项目的意义**：本项目「Pulsar 队列 + 事件溯源」正是 Temporal 思想的**手写简化版**——这是绝佳的面试对照点

### 5.5 Harness-Bench（论文，arXiv:2605.27922）

- **定位**：首个系统评测「harness 效应」的 benchmark
- **要点**：固定模型、换 harness，在 274 个通用任务 + 真实工作流上对比；生成 5088 条执行轨迹；结论——**harness 是比模型更强的约束条件**
- **数据**：DeepSeek Flash 上 Codex harness 得分 68.34（$0.020/task）vs Nanobot 60.92（$0.033/task）；同一模型不同 harness 差距可达 20+ 分
- **对项目的意义**：面试里引用它，能证明你对「harness 是壁垒」有数据支撑，而非人云亦云

### 5.6 Anthropic《Effective harnesses for long-running agents》（2025-11-26）

- **要点**：长任务 harness 的设计范式——**initializer agent**（把高层 prompt 展开为结构化 JSON feature list）+ **coding agent**（逐个 feature 增量推进，每次 session 结束留结构化进度）+ **progress file** + **init script**
- **关键细节**：用 JSON 而非 Markdown 存 feature list（模型更谨慎地改 JSON）；必须明确要求 agent「像人类用户那样测试」，否则它满足于单测和 curl
- **对项目的意义**：这是「harness 工程」的官方第一手方法论，面试必引

### 5.7 沙箱项目

- **E2B**：Firecracker 微虚机，冷启动 ~150ms，2025-07 获 Insight Partners 领投 2100 万美元 A 轮
- **Modal**：gVisor，亚秒级冷启动，适合 Python ML workload
- **anthropic-experimental/sandbox-runtime**：Claude Code 开源的 OS 原生沙箱（bubblewrap/Seatbelt）
- **OpenAI Codex 沙箱**：seccomp + Landlock + Seatbelt，网络默认关闭、写限工作区

### 5.8 其他值得提及

- **AutoGen AG2 / CrewAI / n8n**：多 agent 编排的另外几种形态（各有取舍）
- **MCP（Model Context Protocol）**：工具接口标准化，Anthropic/OpenAI/Google 均已采纳
- **A2A（Agent-to-Agent）**：Google 主导的 agent 间通信标准

---

## 6. 大厂布局

「哪些大厂在做」是简历面试里体现「我有行业视野」的部分。注意区分两类：**做平台的**（把 agent 当产品卖）和**做运行时基础设施的**（把 harness 当工程能力沉淀）。

### 6.1 字节跳动 —— 扣子（Coze）

- **定位**：C 端强入口的 agent 平台，做「增量生意」
- **特点**：轻量化插件系统 + 灵活工作流节点组合，开发门槛低、生态铺得快
- **对标点**：快速铺开 agent 开发生态，工作流编排 + 插件市场

### 6.2 腾讯 —— 元器 / 腾讯云智能体开发平台

- **定位**：做「存量生意」，盘活腾讯生态（微信等）资源
- **特点**：端到端流程打通 + 原生工具链；在工具调用、参数自动提取、流程容错上表现均衡（2025 平台评测报告）
- **对标点**：与微信生态深度联动，流程级联动

### 6.3 阿里巴巴 —— 百炼

- **定位**：B 端 PaaS，多模态开发平台
- **特点**：三种应用形态——智能体（Assistant）、工作流（Workflow）、智能体编排；在结构化数据接入、参数提取稳定性、工作流流程控制上稳健
- **对标点**：工作流 + 多智能体协作的 PaaS 化

### 6.4 百度 —— 千帆 / Agent Studio

- **定位**：中国版 OpenAI 插件系统的愿景，落地为开发者配置 console
- **特点**：能配 RAG、工作流、接文档，但更偏「工具/用法展示平台」；在数据库集成细分能力上有优势
- **对标点**：PaaS 工具链，中小企业试水

### 6.5 华为 —— AppStage

- **定位**：云侧 agent 应用平台（相对低调，但在 2025 平台评测中被并列提及）

### 6.6 Google

- **团队/产品**：ADK（框架）+ Vertex AI Agent Engine（托管运行时）+ A2A 协议
- **对标点**：「框架 + 运行时 + 协议」三层全栈布局，是「运行时/编排」方向最成体系的官方参照

### 6.7 OpenAI

- **团队/产品**：Agents SDK + Codex（云端沙箱）+ 2026-02 官方 Harness 工程实践报告
- **对标点**：把 Codex 背后的「让 agent 持续工作、调工具、管上下文、协同多 agent」的能力抽成云端 API——**harness 能力的商业化**

### 6.8 Anthropic

- **团队/产品**：Claude Agent SDK + Claude Code 沙箱 +《Effective harnesses》方法论文献
- **对标点**：harness 工程方法论的**定义者**，长任务 agent 的实践标杆

### 6.9 Meta（补充）

- **团队/产品**：Llama 生态 + 开源 agent 工具链（Llama Stack 等），更偏开源模型侧，harness 层动作相对少

**对校招的启示**：这个方向大厂在做，但**「运行时/编排引擎」的底层工程能力，恰恰是大厂平台「卷不动」的护城河**——他们要么自建（OpenAI/Google/Anthropic），要么作为平台底座（字节/腾讯/阿里/百度）。一个能讲清楚「事件溯源 + 可靠执行 + 沙箱」的候选人，正好切中大厂 agent 团队最缺的「系统工程」岗位画像。

---

## 7. 校招能力体现

这个方向能体现的能力，和「调个 API 做一个 chatbot」有本质区别。面试官能从这里挖出的可聊点：

### 7.1 系统设计能力

- 你怎么设计一个「长任务不丢状态」的系统？（状态持久化、检查点、恢复）
- 单机进程崩溃了，任务怎么恢复？恢复粒度是多大？
- 多副本下，同一个 run 的事件怎么保证有序、不重号？

### 7.2 分布式系统能力

- 队列（Pulsar）的「至少一次」语义 + 业务幂等怎么做？
- Redis pub/sub 的 best-effort 广播，正确性靠什么兜底？（答案是 PG 事件溯源 + SSE 补发——**本项目就是这个设计**）
- 多 worker 竞争消费 vs 单 worker 串行，怎么选？

### 7.3 工程能力

- 事件溯源 vs 快照，什么场景用哪个？
- 断线补发的「先订阅、后补发、watermark 去重」为什么能保证不重不漏？
- 工具异常如何不让整个 run 崩？（喂回错误让模型自纠，本项目 `runner.py:106-109` 就是这么做的）

### 7.4 面试可聊点清单（可直接写进简历项目描述）

1. **事件溯源 RunEngine**：run/event 落库 + SSE 断线补发，讲「先落库再广播」的顺序为什么关键（`run_engine.py:155-169` 注释里有完整推理）
2. **可靠执行 vs best-effort 的边界**：正确性靠持久化兜底，实时性靠 pub/sub，两者解耦
3. **断线重连的无缝补发**：Last-Event-ID + watermark 去重，讲清楚「补缺 → 实时」如何不重号
4. **工具执行容错**：错误回喂模型自纠偏 + 推理步数上限防死循环
5. **对照 Temporal/LangGraph**：你能说清楚「我手写的简化版」和工业级方案的差距在哪、下一步怎么补

---

## 8. 与现有技术栈的契合度

**结论先行：契合度极高（9/10）**。现有技术栈几乎就是这个方向的标准拼图，且已经跑通了一条最小闭环。

### 8.1 现有组件对照

| 现有组件 | 在这个方向里对应什么 | 文件证据 |
|---|---|---|
| 事件溯源 RunEngine | Harness 的状态管理 + 审计轨迹 | `packages/agent-core/src/agent_core/run_engine.py` |
| Redis pub/sub EventBus | Runtime 的实时广播（best-effort） | `packages/agent-core/src/agent_core/events.py` |
| SSE 断线补发 | Harness 的可恢复性/断线续跑 | `apps/rag-server/src/rag_server/modules/runs/router.py:70-115` |
| Pulsar 队列 | Orchestration 的任务投递 + 消费 | `packages/agent-core/src/agent_core/queue.py` |
| Milvus 向量 | Harness 的上下文/记忆检索 | `agent_core/vector.py` |
| OpenAI 兼容 LLM | Runtime 的模型调用 | `agent_core/llm.py` |
| AgentRunnerService | Runtime 的 agent loop | `apps/rag-server/src/rag_server/modules/agent/runner.py` |

### 8.2 已有闭环的价值

现有代码已经跑通了这条链路：

```
HTTP 提交 → Pulsar 入队 → worker 消费 → RunEngine.start
  → agent loop（tool_called/tool_result 事件）→ RunEngine.complete
  → 事件经 Redis 广播 → SSE 推给前端（断线补发兜底）
```

这**不是 demo**，而是一个有「事件溯源 + 可靠执行 + 断线续跑 + 实时推送」四个硬点的真系统。它的设计细节（先落库再广播、先订阅后补发、watermark 去重）都是工业级 harness 的核心思想，只是**规模更小、更手工**。

### 8.3 差距在哪（诚实评估）

- 没有**检查点 + 恢复**（当前是「至少一次」重投 + 从头重跑，而非从断点续跑）
- 没有**沙箱**（工具执行直接跑在 worker 进程内）
- 没有**图编排**（只有一个线性 loop，无分支/并行/HITL）
- 没有**预算控制**（只有步数上限，无 token/费用预算）
- 没有**多租户配额**

**这些「差距」正是 Demo 的增量空间**——见下一节。

---

## 9. 可落地的 Demo 设想

基于现有代码，可以做出**有亮点、可演示、面试能聊**的成品。按投入从小到大排序：

### 9.1 （低投入）断线续跑 + 从断点恢复（最推荐）

**做法**：给 RunEngine 增加「检查点」——把 agent loop 的每个 iteration 后的 `messages` 状态持久化，worker 崩溃后从最后一个检查点恢复，而非从头重跑。

**亮点**：
- 直接切中 Anthropic《Effective harnesses》的核心难题（跨 session 记忆）
- 演示脚本：跑一个 10 步 agent，第 5 步 kill worker，重启后从第 5 步续跑，前端看到事件序列无缝衔接
- 面试可聊：检查点粒度、幂等、有副作用操作怎么包装成可重放 task

### 9.2 （低投入）工具执行沙箱

**做法**：把 `_exec_tool` 里的「代码执行类工具」隔离到子进程（`bubblewrap`/`seccomp`），限制网络、写目录、CPU/内存。

**亮点**：切中安全边界难点，可演示「注入恶意代码被沙箱拦截」

### 9.3 （中投入）图编排层

**做法**：在现有线性 loop 之上，加一层「工作流定义」（节点 + 边 + 条件分支），支持 Sequential/Parallel/条件路由，对标 Google ADK 2.0 的 Graph Workflow。

**亮点**：把「编排」能力补齐，演示多 agent 协作（检索 agent → 总结 agent → 校验 agent）

### 9.4 （中投入）HITL 人机协作

**做法**：在高风险工具（如「删除文档」）调用前插入 interrupt，等待人工确认后继续，SSE 推送「等待审批」事件。

**亮点**：切中 LangGraph `interrupt()` 的设计，演示审批流程

### 9.5 （高投入）可观测性面板

**做法**：基于事件溯源，做一个「run 回放 + 费用/token 统计」面板，展示每次工具调用的 token 消耗、延迟、成功率。

**亮点**：切中 OpenAI/Google 的 tracing 能力，可视化极佳

**推荐的 Demo 组合**（写进简历）：**「9.1 断点恢复 + 9.3 图编排」**——前者证明「可靠执行」的硬功，后者证明「编排」的能力，两者叠加就覆盖了「运行时 + 编排引擎」方向的核心。

---

## 10. 结论：含金量评估

### 10.1 综合评分

| 维度 | 评分 | 说明 |
|---|---|---|
| 技术含金量 | ★★★★★ | 分布式 + 可靠执行 + 系统设计，非「调 API」 |
| 行业热度 | ★★★★★ | 2025–2026 正处于范式切换期，harness 是公认壁垒 |
| 大厂对标度 | ★★★★★ | OpenAI/Google/Anthropic 自建，字节/腾讯/阿里/百度做平台 |
| 与现有栈契合 | ★★★★★ | 已跑通最小闭环，增量清晰 |
| 可落地 Demo | ★★★★☆ | 断点恢复/图编排/沙箱都能基于现有代码做 |
| 面试可聊点 | ★★★★★ | 事件溯源、可靠执行、断线补发全是硬问题 |

### 10.2 核心结论

**「Agent 运行时与编排引擎」是当前校招 Agent 方向中含金量最高的题材之一**，理由有三：

1. **它踩在范式切换点上**：当模型能力收敛、编排价值部分内化，「运行时 + harness」成为最难被模型内化的工程层，也是大厂 agent 团队最缺人的岗位画像。你不是在「学一个会过时的框架」，而是在学「Agent 时代的基础设施」。

2. **它不是从零开始**：现有事件溯源 RunEngine + Pulsar + Redis + Milvus + LLM 已经是一套跑通的最小 harness，你要做的是**把「简化版」补成「工业级」**——这个「从有到优」的过程，恰恰是简历上最能体现「系统设计能力」的部分，比「从零调一个 LangGraph demo」含金量高一个量级。

3. **它有明确的对话资本**：你能对着面试官讲清楚「我先落库再广播，正确性靠持久化兜底，实时性靠 pub/sub，两者解耦」「断线补发先订阅后补发再 watermark 去重」——这些是 Harness-Bench、Anthropic、Temporal 都在强调的同一个问题的不同切面。**你不是在复述文档，而是在展示你已经实现过这些思想**。

### 10.3 风险与注意

- **避免「调包侠」印象**：不要直接套 LangGraph/Temporal 说「我用它做了 agent」。价值在于**自研的 RunEngine 已经手写了事件溯源 + 可靠执行**，框架只是对照物。
- **控制范围**：不建议同时做「沙箱 + 图编排 + 可观测 + 多租户」全部。聚焦「断点恢复 + 图编排」两个增量，做深做透。
- **诚实描述差距**：面试时主动说「这是简化版，和 Temporal 的 event history replay 差距在 X，我下一步计划 Y」——这比吹「我做了工业级运行时」更打动人。

---

## 附：调研信息源（关键引用）

- Anthropic《Effective harnesses for long-running agents》2025-11-26
- Harness-Bench（arXiv:2605.27922）《Evaluating Agent Harnesses across Models and Realistic Workflows》
- 中金 2025《Agent Harness：模型之外、智能之内》
- 腾讯云 2025《70% 智能体项目折戟，根子不在模型》
- HashiCorp 创始人 2026-02 Harness Engineering 范式
- OpenAI 2026-02 官方 Harness 工程实践报告
- LangGraph 1.0 GA（2025-10-22）、Google ADK 2.0（2025-11）、OpenAI Agents SDK（2025-03）
- Temporal《Durable Execution meets AI》
- IsolateGPT（NDSS 2025）Hub-and-Spoke 沙箱架构
- E2B（2025-07 2100 万美元 A 轮）、anthropic-experimental/sandbox-runtime
