---
title: "Agent 与 RAG 前沿研究和技术调研"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-21
updated: 2026-12-21
tags: [research, agent, rag, context-engineering, frontier]
---

# Agent 与 RAG 前沿研究和技术调研

> 调研日期：2026-12-21 ｜ 范围：2025–2026 年 Agent、Agentic RAG、上下文工程、记忆/工具、后训练、Deep Research、图/多模态/时间动态 RAG、评测与安全。
> 前置阅读：[01 · 业界前沿 Agent 架构范式调研](./01-业界前沿Agent架构范式调研.md)（范式基础与编排框架对比）；评测相关：[RAG 检索与证据级评测集选型调研](../eval/RAG检索与证据级评测集选型调研.md)、[Agent 与 RAG 评测方法及框架](../eval/19-Agent与RAG评测方法及框架.md)。
> 证据强度说明：2024–2025 年顶会/期刊论文、官方框架文档的可信度较高；2026 年不少方向来自预印本、媒体/社区解读或新发布 benchmark（尚未广泛复现），文中已标注“预印本/二手解读”的结论应视为**观察清单**，进入架构决策前需核对原论文与复现结果。基于二手解读的数字不作为本系统设计依据。

## 0. 先讲人话：2026 年 Agent 与 RAG 在发生什么

**三个核心判断**：

1. **Agent 与 RAG 在融合，而不是 RAG 消失了**：RAG 从“应用外面挂一个向量检索”变成“Agent 的上下文基础设施/检索工具”；Agent 从“纯 ReAct 文本循环”变成“带任务状态、记忆、技能、验证/审计循环的系统”。2026 年的热词是 **Agentic RAG、Deep Research/Agentic Search、Context Engineering、Harness、Agent Skills、Agentic RL、Trustworthy Agentic AI**。
2. **竞争焦点从“单步答案”转向“长程任务的可靠性/成本”**：长任务失败主要不是模型单步知识不够，而是任务状态漂移、上下文噪声、错误自我评估、工具/记忆安全事故、证据不足仍硬答；因此“外置任务状态 + 环境验证/审计 + 证据/引用 + 成本控制”成为主线。
3. **经典技巧被重新审计**：2026 年出现对 GraphRAG、语义分块、长上下文替代 RAG 等流行说法的实证复核——不是全盘否定，而是强调**按问题类型/成本/可验证证据选择**；混合检索（dense+BM25）+ rerank 仍是工业强基线，Agentic/Graph/多模态是增量而非默认替代。

### 一句话全景图

```mermaid
flowchart LR
    subgraph A["Agent 侧"]
      P["规划/推理<br/>原生推理 / Plan / ReAct"] --> T["工具与技能<br/>MCP / Skills / Code / Browser"]
      T --> S["任务状态与记忆<br/>外置账本 / 长期记忆 / 压缩"]
      S --> V["验证/审计<br/>环境事实 / 测试 / 校验器"]
      V --> P
    end
    subgraph R["RAG 侧（上下文基础设施）"]
      Q["查询理解/规划<br/>路由 / 分解 / 改写 / 是否检索"] --> H["混合召回+精排<br/>Dense+BM25+Rerank"]
      H --> G["结构化/多模态补充<br/>GraphRAG / 视觉文档 / API"]
      G --> E["证据组织<br/>证据集 / 引用 / 时效 / 权限"]
    end
    E --> S
    S --> O["输出<br/>带引用答案 / 拒答 / 审计轨迹"]
```

## 1. 时间线：从“RAG 管线”到“Agent 上下文基础设施”

| 阶段 | 关键词 | 代表变化 |
|---|---|---|
| 2020–2023 | 经典 RAG / 混合检索 / 重排 | DPR→FiD→REALM 等；BEIR/MTEB 文档级检索；dense+BM25+rerank 工程化 |
| 2024–2025 上半 | GraphRAG / Self-RAG / Corrective RAG / Agentic RAG | 从固定 top-k 管线转向检索决策、反思、多跳/图/多源；RAGAS 等评测框架兴起 |
| 2025 下半年 | Deep Research / 推理模型 / MCP 生态 / 多模态文档 RAG | 原生推理模型、搜索代理、MCP 工具协议；GaRAGe/CRAG-MM/ViDoRe 等证据与多模态评测出现 |
| **2026** | **Context Engineering / Harness / Agent Skills / Agentic RL / 证据与时间动态** | 上下文作为基础设施；任务状态外置与审计；技能/记忆模块化；Agentic RL 与轨迹级训练；证据全集/引用/拒答/时效/企业规模/多模态/安全成为评测主线 |

**为什么会有“RAG 不热了”的错觉**：
- 2026 年很多论文不再把“RAG”写进标题，而叫 **agentic search、deep research、context engineering、grounded generation、memory、knowledge infrastructure**；
- 经典“embed + top-k + stuff prompt”的技术门槛降低、已成为默认组件；创新转移到**检索决策、证据质量、上下文组织、长程可靠性、训练与评测**；
- 2026 年反而出现了大量新 benchmark/综述/系统工作（见 §2–§4），RAG 研究没有消失，只是从“检索器问题”变成“Agent 系统问题”。

## 2. Agent 前沿：从“范式编排”到“系统可靠性”

> §2 聚焦 2025–2026 的增量；ReAct/Reflexion/Plan-Execute 等基础范式与框架对比见 [01 · 业界前沿 Agent 架构范式调研](./01-业界前沿Agent架构范式调研.md)。

### 2.1 架构：从单循环到“四套循环/任务状态外置”

2026 年的主流认知可归纳为：

- **行动循环**：模型调用工具/环境，观察反馈；
- **验证循环**：用真实环境/测试/校验器判断是否完成（而非只信模型自述）；
- **记忆循环**：保存/检索经验、任务状态、用户偏好；
- **进化循环**：长期优化 prompt/skill/harness/权重（仍偏前沿）；
- 系统层次上：**感知 → 记忆 → 规划/决策 → 行动 → 验证**。

**2026 年有代表性的架构趋势**：

1. **任务状态从对话上下文中拿出来（外置账本 + 审计）**
   - 公开预印本/解读 **LongHorizon-Harness**（arXiv:2608.01964，2026）提出 **Manage–Execute–Audit（MEA）**：Manager 维护外置任务状态并选下一子任务；Executor 在“干净上下文”中执行；只读 Auditor 到真实环境核验文件/测试/UI 状态，再把已验证事实写回账本。公开解读报告了同模型下 WeaveBench/Terminal-Bench/OSWorld 子集显著提升，同时审计器带来约 19–38% token 开销（**预印本 + 二手解读，需复核原文**）。
   - 启示：长任务可靠性是“模型 × harness”的乘积，**状态管理/验证/审计**是独立工程能力，不是 prompt 小技巧。
2. **上下文管理与压缩成为独立组件**
   - **CarryOn**（arXiv:2611.17808，2026）：学习型 context manager，用紧凑执行状态 + 学习选择器挑“来源可链接的证据”，避免纯摘要丢细节或全历史占满上下文（预印本）。
   - 方向共识：**短上下文不等于好上下文**；摘要会丢可验证细节，必须保留 source-linked evidence（能回到原文/工具结果），并预算化 token。
3. **Agent Skills（技能）模块化**
   - 2026 年出现 **Agent Skills** 方向（如 arXiv:2602.12430，2026-02）：把可复用流程打包为“技能”（说明+脚本+资源），按需加载，而不是塞进系统 prompt；伴随而来的是技能获取、版本化、权限和技能供应链安全（技能本身可能成为注入载体）。
   - 启示：把“提示词/流程/工具用法”当软件资产管理，而不是长 prompt。
4. **原生推理模型 + 可选外部规划**
   - 2026 年推理模型（reasoner）把更多规划/反思内建，外部 Plan-and-Execute/Reflexion 对强模型可能冗余；弱模型/成本敏感场景仍需要外部规划/验证；
   - 设计上应让**规划层可插拔**：按模型能力/任务复杂度启用，而不是写死在编排 DSL 中（与 01 文档结论一致）。
5. **多智能体从“角色扮演”走向“可审计的编排轨迹”**
   - 2026 年综述/工作（如 arXiv:2605.02801 对多智能体 RL 的综述）开始把**编排轨迹（orchestration traces）**当训练/分析单元；纯角色分工的 CrewAI 式多 Agent 在复杂任务上常带来上下文同步/成本/错误传播问题；
   - 工程建议：优先单 Agent + 工具/技能；必须多 Agent 时，明确**共享状态、消息协议、权限、验证器、成本上限**。

### 2.2 研究与训练：Agentic RL 与后训练

2026 年 Agent 训练研究明显升温（多为预印本/综述，生产落地仍以 prompting + harness + RAG 为主）：

| 方向 | 代表工作（2026） | 核心观点 | 工程意义 |
|---|---|---|---|
| **Agentic RL 综述/框架** | **The Landscape of Agentic Reinforcement Learning for LLMs: A Survey**（2026，综述数百篇）；**Agentic Reasoning for LLMs**（arXiv:2601.12538） | LLM 从单次答案生成变为序贯决策（POMDP：观测/动作/环境转移/延迟奖励）；能力覆盖规划、记忆、工具、推理、多模态、自我改进；奖励从“最终答案”扩展到步骤/轨迹/过程奖励 | 真正难的是“何时检索/用哪个工具/如何基于反馈调整”，一次性答案奖励不够；但训练成本高、环境构建难、奖励易被 reward hacking |
| **工具使用与后训练** | **Agentic Tool Use in LLMs: A Survey**（arXiv:2604.00835）；**Adaptation of Agentic AI: Post-Training, Memory, and Skills**（arXiv:2512.16301，2026 更新） | 工具使用从 few-shot/ReAct 走向监督工具学习、RL 工具策略、程序辅助推理、Agentic 数据合成；后训练逐渐把记忆/技能/工具纳入适配 | 短期更现实的是：高质量 SFT/拒绝样本、工具 schema 约束、可验证奖励；不建议自研大规模 Agentic RL，先把 harness/评测/业务闭环做好 |
| **多智能体 RL** | **RL for LLM-based Multi-Agent Systems through Orchestration Traces**（arXiv:2605.02801，2026-05） | 把多 Agent 协作看作可重放编排轨迹，做轨迹级信用分配/训练；传统 MARL 与单 Agent RL 的交叉 | 多 Agent 训练/调试需要轨迹记录与可回放环境；先解决单 Agent 与工具可靠性更划算 |
| **能力/技能适配** | Agent Skills 综述/系统（arXiv:2602.12430） | 技能作为程序化知识资产，动态加载；涉及获取、组合、版本、评估和安全 | 可参考“技能目录 + 权限 + 版本 + 评测”而不是无限增长系统提示词 |

> **注意**：2026 Agentic RL 论文很多，但公开复现/稳定训练配方仍少；不要因为论文热度直接上 RL 训练。对本项目更现实的是：**把工具/检索/验证做成可评测的 harness，再用高质量轨迹/反馈做 SFT/偏好优化**。

### 2.3 上下文工程（Context Engineering）：2026 年的“系统设计核心”

2026 年行业讨论从 prompt engineering 转向 **context engineering**：模型看到的不是一段提示词，而是**系统提示 + 工具定义/结果 + 记忆 + 检索证据 + 任务状态 + 中间摘要 + 策略约束** 的组合。核心原则：

1. **上下文预算是一等公民**：按任务阶段只加载必要信息；避免“把所有历史、所有文档、所有工具一次性塞进去”；
2. **外部状态/账本优于持续增长的对话历史**：长期任务将计划、进度、约束、验收条件写到外置状态，执行单元用“干净上下文”运行（MEA/子代理思路）；
3. **摘要必须保留 source-linked evidence**：摘要用于导航，关键事实/引用/证据 ID 必须可追溯回原文或工具结果（CarryOn/上下文基础设施）；
4. **工具输出也要治理**：大 JSON/网页/日志先解析/裁剪/结构化再进上下文；错误信息要可行动（actionable feedback）；
5. **按模型能力决定内外部推理/规划**：reasoner 可少给脚手架，小模型/低成本模型需要显式结构化步骤与验证；
6. **质量/延迟/token 三角**：多轮检索、验证器、多 Agent 都会增加 token/延迟，需要预算与降级策略。

### 2.4 记忆（Memory）与技能（Skills）

**记忆分层**（业界常用分法）：

| 记忆类型 | 内容 | 工程实现 | 主要风险 |
|---|---|---|---|
| 工作记忆 | 当前对话/任务上下文 | 上下文窗口、scratchpad、任务账本 | 上下文膨胀、摘要丢细节 |
| 情节记忆 | 过去任务/对话事件 | 事件日志、向量/结构化检索、时间索引 | 陈旧/冲突、隐私、检索错位 |
| 语义记忆 | 事实、用户偏好、领域知识 | KV/关系表/知识图谱/向量库 | 错误事实固化、权限越界、投毒 |
| 程序性记忆/技能 | 工具用法、SOP、代码/脚本 | Skill 包、工具注册表、workflow | 技能版本漂移、供应链/注入风险 |

**2026 年新关注**：
- **纵向/长期记忆评测**：如 **Ground Truth First**（arXiv:2607.21962，2026）用带有效期事实、发送/接收信任度、as-of-date 问题的合成语料测记忆架构；提出“历史越长，记忆架构排名可能反转”（预印本/解读）；
- **记忆安全成为独立方向**：**MemHarmBench**（arXiv:2611.01700，2026-11）测跨会话 prompt injection/记忆保留；**MemoryDojo**（arXiv:2611.09721，2026-11）测记忆投毒；**Long-Term Memory Security survey**（arXiv:2604.16548，2026-04）覆盖记忆生命周期攻击/防御/治理；
- **设计结论**：记忆不能当“可信内部真理”；要有**来源、时间、置信度、权限/租户隔离、失效/TTL、用户可审计/删除、写入审查**；检索记忆与检索外部知识走同样的证据/权限通道，不能让检索内容自动升级为指令。

### 2.5 工具、协议与执行环境

- **工具协议标准化**：**MCP（Model Context Protocol）** 在 2025–2026 成为工具/资源连接的事实标准之一（数据源、工具、代理框架解耦），并需要在协议边界做 allowlist、鉴权、审计日志、配额；**A2A（Agent-to-Agent）** 方向用于 Agent 间协作/互操作，但生产成熟度需按场景评估。
- **工具类型扩展**：搜索/浏览器、代码执行/终端、文件系统、企业 API/数据库、计算机操作（GUI）、多模态工具；2026 年 Agent 评测从纯问答扩展到 **terminal/SWE/OSWorld/Web** 长程任务环境（如 Terminal-Bench 3.0/4.1 等持续更新，强调长程、token 密集、抗 reward hacking 验证器）。
- **安全边界**：工具调用是 Agent 最大攻击面之一——权限过大、间接 prompt injection（网页/文档/工具输出中的恶意指令）、投机绕过审批、级联工具执行漏洞；设计需**最小权限、读写分离、沙箱、输出验证、人工审批点、可回滚**。

### 2.6 Deep Research / Agentic Search：2026 最活跃的 Agent 方向之一

- 从“问答检索”转向“多轮搜索 + 任务分解 + 信息整合 + 报告写作 + 引用”：代表评测有 **DeepResearch Bench / II**、**BrowseComp-Plus**（固定语料可复现的 BrowseComp 改造）、**WANDR**（Wide and Deep Research，arXiv:2608.14747）、**TaxoBench**（arXiv:2601.12369）、**AutoResearchBench**、**DRBench Pro**（arXiv:2611.34852）等；
- 评测指标从单一答案转向：**信息覆盖度/召回广深、事实正确性、引用支持、报告结构、来源多样性、成本/预算**；目前前沿模型在“广度+深度+核验”任务上仍远未饱和（例如宽深研究/文献发现类任务成绩仍低；相关数字见各预印本，**需核对原文与评测协议**）；
- 工程难点：查询规划/分解、长程上下文预算、来源去重与冲突、证据回溯、搜索 API 成本、错误信息级联传播；
- 对普通企业 RAG 的启示：**不要先把报告 Agent 当默认**；先把“单轮/少量多轮”检索和证据引用做好，再逐步加规划/多轮检索。

### 2.7 Agent 评测、可靠性与安全

- **评测范式变化**：从“看最终回答”转向 **outcome + trajectory + cost**：任务成功率、步骤效率、工具调用正确率、验证器通过率、token/费用、轨迹可复现；长程任务需要**可重放轨迹 + 环境事实验证**，而非只靠 LLM 自评；
- **LLM-as-Judge 仍不可单独当金标**：需要人工校准、确定性校验、多裁判/位置交换、偏差与污染检查（参见评测调研 08/18/21）；
- **安全风险**：间接提示注入、工具/浏览器越权、记忆投毒、多 Agent 传播、reward hacking；2026 年出现系统性安全综述（如 **Trustworthy Agentic AI** arXiv:2609.13731；**Toward Secure LLM Agents** arXiv:2606.10749），强调**状态完整性、工具权限、多 Agent 传播**与**长程/有状态评测**；
- **治理建议**：默认最小权限、Human-in-the-loop 审批、沙箱/只读审计器、可观测事件溯源、数据/记忆隔离、红队与投毒回归测试。

## 3. RAG 前沿：从“检索模块”到“证据与上下文基础设施”

### 3.1 RAG 技术栈的 2026 版图

| 层 | 2024–2025 常见做法 | 2026 前沿/增量 | 备注 |
|---|---|---|---|
| 查询侧 | 单查询 embedding、规则/LLM 改写 | **查询分解/规划、自适应检索决策（是否检索/检索几次/哪个源）、多查询/多路、self-query/元数据过滤、查询扰动鲁棒性** | 检索决策与预算成为指标；改写必须防止语义漂移/约束丢失 |
| 召回侧 | dense、BM25、hybrid + rerank | 仍是强基线；**推理型检索/多模态/共享嵌入空间**、router、分层/多级召回（文档→章节→块）、轻量文档过滤 | 2026 行业综述指出检索仍是首要瓶颈；embedding 竞争转向推理/多模态 |
| 结构化/图 | GraphRAG 热潮 | **GraphRAG 被重新审计**：从“建图就强”转向算子/查询规划/成本与收益匹配；多层级图、主题/社区摘要、图-向量混合 | 图对“跨文档关系/全局主题”有价值；对简单事实问答建图成本常不划算，需 A/B 验证 |
| 多模态/文档 | OCR→文本切块 | **视觉文档检索（页面图像 + late interaction，如 ColPali 类）、版面感知解析、表格/图表/截图证据定位、视频/音频 RAG** | ViDoRe V3、CRAG-MM、MG2-RAG 等；PDF/报表密集场景优先级高 |
| 证据组织 | top-k chunks 拼提示 | **证据链/证据集覆盖（必需证据、多位置等价证据）、引用选择与验证、拒答/信息不足识别、时间有效性与版本/冲突处理** | 从“命中一个块”到“证据是否完整、可核验、最新、有引用” |
| 上下文/记忆 | 上下文窗口直接塞 | **上下文压缩/分层摘要/全局视图、learned context selection、KV 缓存/记忆与检索融合（如 FusionRAG 方向）、source-linked evidence** | 2026 年核心叙事：“RAG 是给 Agent 供上下文的 infrastructure” |
| 安全/治理 | 过滤/权限 | **召回前 ACL、文档/网页注入防护、数据溯源/去毒、时效/版本、审计** | 权限要在召回前做，不能事后过滤；检索内容不能当指令执行 |

### 3.2 重点技术方向（详细）

#### A. Agentic RAG / Adaptive Retrieval / 分层检索
- **定义**：不再固定“一次检索 top-k”；由 Agent/控制器决定是否检索、改写/分解查询、选择知识源/工具、迭代检索、判断证据是否足够（否则拒答/继续检索）。
- **代表技术/证据**：Agentic RAG 综述（如 arXiv:2501.09136 及 2026 年多篇综述）；2026 年 4 月后的 **A-RAG / InfoDeepSeek** 被媒体解读为“分层/工具驱动检索接口”（二手来源，需核对原论文）；2026 年新基准（RAGRouter-Bench、BrowseComp-Plus、RAGCap-Bench、RAGPerf）强调路由/搜索预算/系统级评测。
- **适用判断**：简单事实查询用传统 hybrid+rerank 更便宜稳定；多跳、跨源、复杂比较/聚合、证据不足拒绝、企业文档冲突才值得 Agentic 编排。
- **落地注意**：Agentic 多轮会显著增加延迟/token；需要检索次数上限、超时、缓存、降级；**检索质量仍是上限**，Agentic 推理不能弥补检索库缺失/切分差。

#### B. GraphRAG / 结构化检索的再评估
- **GraphRAG 能解决什么**：跨文档实体/关系、社区/全局主题总结、多跳关系；**不能解决什么**：索引建图成本/实体抽取噪声/更新维护/简单事实查找不一定优于 hybrid。
- **2026 实证审计**：
  - **Is GraphRAG Needed?**（arXiv:2606.25656，2026-06）在同一半结构化知识库上 head-to-head 比较 9 种基础/图/Agentic 方案 + context optimization；公开摘要/解读强调**检索–生成落差**与成本/token 优化，而不是“图一定更好”。
  - **ACL 2026** 多篇图 RAG 工作（TH-RAG、PanoramaRAG、TopoRAG、HiGoE 等，据社区解读）转向“建图时组织全局/层级结构、检索时利用结构约束”，说明图的价值在**查询/结构匹配**而非单纯建图。
- **建议**：把 GraphRAG 当**特定查询类型（关系/全局摘要/多跳）可选工具**；必须先有实体/关系查询评估集和成本基线，不进默认主链路。

#### C. 多模态 / 视觉文档 RAG
- **背景**：企业 PDF/报表/扫描件/图表/截图/视频会议等，传统 OCR→文本 chunks 会丢版面、表格结构、图表和页码定位；单纯文本检索无法回答“图表哪页支持这个数字”。
- **2026 技术方向**：页面图像直接索引+late-interaction（ColPali 路线）、版面感知解析、视觉证据定位、图文统一 embedding；评测有 **ViDoRe V3**、**CRAG-MM**、**M4-RAG**、**Visual-RAG**、**UniDoc-Bench**、**CFVBench**、**HARP Audio QA** 等。
- **工程取舍**：OCR+结构化仍是成本可控基线；视觉检索对财务报表、规格书、扫描合同收益高但存储/检索/延迟成本更大；建议先按文档类型分流，保留页码/布局元数据，引用能回到页面区域。

#### D. 时效、版本、冲突与长上下文
- **问题**：真实企业知识库持续更新，检索库会有过期/冲突/重复版本；静态 BEIR 不测这些，2026 年出现 evolveQA、TEMPO、OAKS、WikiRecentChanges、MTRAG-UN 等时间/版本/不可回答评测（见 [RAG 检索与证据级评测集选型调研](../eval/RAG检索与证据级评测集选型调研.md) §2.4）。
- **技术**：文档版本/生效/失效时间元数据、按时间过滤/重排、冲突证据识别、答案附带时间范围、过期后重新检索；知识图谱/结构化库与向量库并存时要有一致的更新策略。
- **长上下文 vs RAG**：长上下文可以容纳更多文档，但成本/噪声/“lost in the middle”/更新仍需检索；2026 年方向是把 KV cache/长上下文/记忆与检索组合，而不是二选一（例如 FusionRAG 类 KV cache 检索探索，二手解读，需核对原文）。

#### E. 证据级检索、引用与拒答
- **从 doc-level 到 evidence-level**：官方/企业验收越来越看**句子/span 级证据覆盖、全部必需证据、引用是否被来源支持、证据不足是否拒答**；代表评测 SciFact rationale、GaRAGe、ALCE、CRAG、MultiHop-RAG、CFEVER、CiteCheck、PoliRAG-Bench 等。
- **技术**：段落/句子级检索与 rerank、证据去重/等价合并、claims/statement 级引用生成与 NLI 校验、证据充分性判断、引用回溯到原文 offset；评测应避免我们之前 BEIR 自建“gold 文档全部块=证据”的问题。
- **与本项目的直接关系**：当前 `rag-server` 的 hybrid+rerank+packer 是好的基础；下一步应把**证据 span gold、引用支持、拒答/信息不足**接入评测与产品，而不是仅看 doc 检索 nDCG。

#### F. 上下文工程与“检索–生成落差”
- 检索指标好不代表生成答案好：上下文排序/packing/压缩/冲突/引用可能让 LLM 忽略或误用证据；2026 年评测强调 **end-to-end 生成质量 + 引用 + 上下文利用率**（如 RAGBench TRACe、CRAG、GaRAGe）。
- 工程手段：上下文分层（必选证据/补充证据/摘要）、证据编号与引用要求、冲突标注、上下文压缩保留原文链接、生成前校验/后校验、拒答策略、缓存与预算。
- “RAG as context infrastructure”：RAGFlow 等社区/厂商在 2026 提出把 RAG 定位为 Agent 的“知识编译/上下文基础设施”（**行业博客/二手来源，需核对论文与产品实际能力**），核心是统一处理解析、版本、证据、权限、检索 API，让 Agent 不必每次自己拼管线。

#### G. 安全/可信 RAG
- 风险：**检索文档中的间接 prompt injection**、恶意网页/文档污染知识库、记忆投毒跨会话留存、越权检索（ACL 在召回后过滤）、引用伪造/来源洗白、多 Agent 传播；
- 对策：召回前权限/租户过滤、来源白名单/签名、内容注入检测与隔离（检索内容视为数据而非指令）、写入/记忆审查、可追溯引用、沙箱工具、红队评测；Trustworthy RAG / Trustworthy Agentic AI 2026 综述均把 RAG 安全与 Agent 安全合并治理。

## 4. Agent 与 RAG 的融合架构（2026 共识与落地建议）

### 4.1 融合模式

| 模式 | 结构 | 适用 | 风险/成本 |
|---|---|---|---|
| **Fast RAG**（轻量） | 单轮改写 → hybrid 检索 → rerank → 证据打包 → 生成/引用 | 大多数事实问答、企业知识库日常查询 | 低延迟；对复杂多跳/全局问题不足 |
| **Agentic RAG**（工具化） | Agent 决定是否检索/分解/多轮/选源；检索是一个/多个工具；验证器判断证据是否足够 | 多跳、比较/聚合、动态/多源、需要拒答 | 延迟/token 高；轨迹评测难；检索质量仍是瓶颈 |
| **Deep Research / 搜索代理** | 规划 → 多轮搜索/抓取 → 证据整理/去重 → 交叉校验 → 带引用报告 | 行业调研、竞品/文献综述、开放网络研究 | 高成本、来源质量/时效/版权/污染、报告 rubric 评测 |
| **Graph/结构化 RAG** | 混合检索 + 知识图谱/关系查询/社区摘要 | 关系推理、全局主题、企业实体网络 | 图谱构建/更新成本高；简单 QA 常不划算 |
| **多模态文档 RAG** | 页面图像/版面检索 + OCR/表格/视觉定位 + 生成 | 财报、合同、规格书、扫描件、图表 | 存储/索引/延迟成本；评测需要页面/区域级证据 |

### 4.2 对本项目（agent-server / rag-server）的架构建议

1. **保持“分层而非替换”**：
   - 简单问题/意图明确：Fast RAG（现有 hybrid + rerank + packer）；
   - 复杂多步/跨文档/多约束：路由到 Agentic 循环（计划、分步检索、证据充分性检查、拒答），但设置检索次数/超时/token 预算与降级；
   - 不默认上多 Agent/复杂编排 DSL：现有 `AgentRunnerService` + `RunEngine` 事件溯源是优势，借鉴 **routine + handoff + 外置任务账本 + 验证器**，不引入重型框架（与 [01 调研](./01-业界前沿Agent架构范式调研.md) 一致）。
2. **把“任务状态/证据账本”外置**：
   - 长期任务将目标、约束、进度、验收条件、来源证据 ID 写入外置状态/事件流；执行器用干净上下文处理子任务；验证器用真实结果（测试/文件/工具返回值/检索证据）更新状态，防止“自述完成”与错误累积；
   - 摘要必须保留 source-linked 证据/引用，不能只留自然语言摘要（对标 LongHorizon-Harness/CarryOn 思路）。
3. **检索继续投资“可靠性证据层”**：
   - 保留 hybrid（dense + BM25）+ rerank 强基线；
   - 优先补：证据 span/offset 金标、引用支持校验、拒答/信息不足、时效/冲突元数据、ACL 前置过滤、查询扰动鲁棒性；
   - 中期按场景增量：多跳/复杂聚合 → Agentic 多轮/分层检索；关系/全局归纳 → GraphRAG 试点；PDF/扫描件 → 视觉文档检索；中文业务 → 内部真实证据金标与 C-MTEB/T2Ranking 等中文检索补充；
   - 不盲信 2026 流行技巧，先做固定样本/成本/质量 A/B（如 Is GraphRAG Needed? 的教训：检索–生成落差与成本必须一起测）。
4. **记忆/技能按“软件资产”治理**：
   - 记忆分工作/情节/语义/技能；记录来源、时间、权限、置信度、TTL/删除；跨会话记忆需防注入/投毒（MemHarmBench/MemoryDojo 方向）；
   - 技能（skills）版本化、权限声明、按需加载、可审计/可回滚；不要无限扩 system prompt；
   - 工具走统一接口（兼容 MCP 生态作为对外连接层），最小权限、沙箱、审批、审计日志。
5. **后训练/RL 先不冒进**：
   - 2026 Agentic RL 很热但多处于研究阶段；制造大量可复现交互环境/奖励函数成本高且易 reward hacking；
   - 当前优先：高质量轨迹记录、工具/检索 schema/约束、SFT/偏好数据、确定性校验器；RL 留给“有明确可验证任务+稳定环境+足够数据”的场景。
6. **评测/安全闭环**：
   - 分层评测：文档检索（官方 qrels）→ 证据 span/引用/拒答 → 答案正确性/端到端 → 轨迹/成本/安全；
   - 公开基准只作能力参考，验收用内部真实业务私有 holdout + 人工证据/引用标注；
   - 必测安全项：间接 prompt injection（网页/文档/工具输出）、越权检索/工具、记忆投毒、引用伪造、拒答策略；
   - 详见 [RAG 检索与证据级评测集选型调研](../eval/RAG检索与证据级评测集选型调研.md) 与 [21 · 统计数据口径与平台工程](../eval/21-统计数据口径与平台工程.md)。

## 5. 2026 前沿方向速查（按成熟度/关注优先级）

| 方向 | 成熟度（2026-12） | 与本项目相关度 | 建议 |
|---|---|---|---|
| Hybrid+rerank、结构化切分、证据打包 | 高（工业基线） | 高 | 保持并补证据 span/引用/拒答评测，不推倒重来 |
| 查询路由/自适应检索/查询鲁棒性 | 中（研究→工程） | 高 | 先做轻量 router（是否检索/选数据源/查询改写约束守卫），控成本与延迟 |
| 任务状态外置/验证审计/context compaction | 中（预印本+早期工程） | 高 | 在长任务 harness 中试点外置账本+环境验证，记录 token 开销 |
| 多模态/视觉文档 RAG | 中高（产品化中） | 视 PDF/报表需求 | 先按文档类型评估 OCR/版面/视觉检索收益，保留页码/区域引用 |
| GraphRAG/结构化 RAG | 中（有实证争议） | 中 | 只对关系/全局/多跳查询试点，先做成本/质量 A/B（Is GraphRAG Needed? 提醒） |
| 时效/版本/冲突 RAG | 中（新基准多） | 高（企业知识库） | 数据模型加时间/版本/冲突字段，评测加演化题 |
| 记忆/技能模块化 | 中（Agent Skills 兴起） | 高 | 技能目录+权限+版本+评测；记忆做来源/时效/投毒防护 |
| Agentic RL / 后训练 | 低中（研究） | 中低（短期） | 先积累轨迹/可验证奖励/评测，不急着训练大模型 |
| Deep Research/搜索代理 | 中（产品多、评测演进） | 中 | 先做好检索/引用/拒答，再评估报告级 Agent |
| Agent/RAG 安全治理 | 中（风险明确） | 高 | 最小权限/沙箱/注入防护/记忆投毒回归，前置 ACL |

## 6. 结论

1. **2026 年 RAG/Agent 研究没有消失，反而进入系统化阶段**：核心从“RAG 管线/单循环 Agent”转向 **Context Engineering + 任务状态/审计 + 证据/引用/时效 + 多模态/图按需 + Agentic RL/评测安全**。
2. **最值得跟的 5 条主线**：
   - **Agentic RAG / Deep Research**：规划、检索决策、预算、可复现 agentic search 评测；
   - **Context Engineering & Harness**：外置任务状态、干净上下文执行、环境审计、source-linked 压缩；
   - **证据级 RAG**：必需证据全集/多位置证据、引用验证、拒答、时间/版本/冲突；
   - **多模态文档与图/结构化按需检索**：PDF/图表/扫描件/视频/音频 + GraphRAG 实证选择；
   - **记忆/工具/Agent 安全与评测**：MCP/技能治理、记忆投毒/跨会话注入、轨迹与成本评测。
3. **对本项目最重要的不是追新框架，而是补齐“可信评测 + 上下文/证据基础设施 + 验证循环”**：把现有 `rag-server` 的 hybrid/rerank/packer 作为 Fast RAG 基线，用证据 span/引用/拒答评测驱动；复杂场景按需上 Agentic 检索/多轮；记忆/技能/工具按资产治理；避免在缺少证据金标和成本基线时盲目上 GraphRAG/多 Agent/RL。

## 7. 参考资料（2026-12-21 检索）

> 标注说明：`[预印本]`/`[二手解读]` 为尚未广泛复现或来自社区摘要的资料，决策前需核对原文/代码/数据；正式调研引用优先用顶会/期刊/官方文档。

- **Agent 架构/综述/技能**
  - AI Agent Systems: Architectures, Applications, and Evaluation（2026 综述，arXiv:2601.1743）
  - Agentic Artificial Intelligence: Architectures, Taxonomies, and Evaluation of LLM Agents（arXiv:2601.12560）
  - Agent Skills for Large Language Models: Architecture, Acquisition, Security, and the Path Forward（arXiv:2602.12430，2026-02）
  - Agentic Reasoning for Large Language Models（arXiv:2601.12538）
  - Agentic Tool Use in Large Language Models: A Survey（arXiv:2604.00835）
  - LongHorizon-Harness（arXiv:2608.01964）— Manage–Execute–Audit；相关公开解读：[51CTO](https://www.51cto.com/article/854130.html)、[Clauday](https://clauday.com/zh/article/ddcf2000-d13a-4083-99d6-5a79a4f64f67)（**二手解读，数字需核对原论文**）
  - CarryOn: Learning What to Keep in Context for Long-Horizon LLM Agents（arXiv:2611.17808，预印本）
  - Loong / CompAct-Bench 等长程上下文工作见 [X Cube 解读](https://xcube.enlightcorp.com.tw/zh/news/december-2026-durable-agent-runtime)（二手）
- **Agentic RL / 后训练**
  - The Landscape of Agentic Reinforcement Learning for LLMs: A Survey（2026，综述）
  - Adaptation of Agentic AI: A Survey of Post-Training, Memory, and Skills（arXiv:2512.16301，2026 更新）
  - Reinforcement Learning for LLM-based Multi-Agent Systems through Orchestration Traces（arXiv:2605.02801，2026-05）
- **Deep Research / Agentic Search**
  - DeepResearch Bench / DeepResearch Bench II（2025-06 / 2026-01 预印本；ICLR 2026）
  - BrowseComp-Plus（ACL 2026 Long；830 queries / 100,195 docs 固定语料）
  - WANDR: A Benchmark for Wide and Deep Research（arXiv:2608.14747）
  - TaxoBench: Can Deep Research Agents Retrieve and Organize?（arXiv:2601.12369）
  - DRBench Pro: A Knowledge-Centric Benchmark for Professional Deep Research Agents（arXiv:2611.34852）
  - Terminal-Bench 3.0/4.1（<https://www.tbench.ai/>）
- **评测与安全**
  - RAGRouter-Bench（arXiv:2602.00296）、StratRAG（arXiv:2604.22757）、RAGStress（arXiv:2610.04691）、EnterpriseRAG-Bench（arXiv:2605.05253）、RedQA（ACL 2026 Long）
  - Trustworthy Agentic AI: A Comprehensive Cybersecurity and Systems Survey（arXiv:2609.13731）
  - Toward Secure LLM Agents: Threat Surfaces, Attacks, Defenses, and Evaluation（arXiv:2606.10749）
  - A Survey on Long-Term Memory Security in LLM Agents（arXiv:2604.16548）
  - MemHarmBench（arXiv:2611.01700）、MemoryDojo（arXiv:2611.09721）、Ground Truth First（arXiv:2607.21962）
  - 评测数据集选型：[RAG 检索与证据级评测集选型调研](../eval/RAG检索与证据级评测集选型调研.md)
- **RAG 技术与综述**
  - Retrieval-Augmented Generation in the Agentic Era: Tradition, Present, and Prospect（arXiv:2611.30181，2026 综述）
  - A Survey on Knowledge-Oriented Retrieval-Augmented Generation（ACM TOIS 44(8)，2026-10）
  - Is GraphRAG Needed? From Basic RAG to Graph-/Agentic Solutions with Context Optimization（arXiv:2606.25656，2026-06；二手要点：[GitHub 整理](https://github.com/shooter2062424/Knowledge/blob/main/knowledge/technology/ai-agents/memory-retrieval/is-graphrag-needed-rag-variants-comparison.md)）
  - 2026 年 RAG 技术综述（从检索引擎到智能体上下文基础设施）— [The AI News](https://theainews.cc/articles/2026-11-14-sota-rag-survey)（**二手综述，具体数字/产品结论需核对原文**）
  - Context as Infrastructure: Knowledge Compilation for the Retrieval Harness（RAGFlow Blog，2026；**厂商博客，二手**）
  - 多模态 RAG 综述：Scaling Beyond Context: A Survey of Multimodal RAG for Document Understanding（arXiv:2510.15253）
  - ViDoRe V3（arXiv:2601.08620）、CRAG-MM（2025-10/KDD Cup 2025）、MKG-RAG-Bench（arXiv:2606.26458）、MG2-RAG（ECCV 2026 方向）
  - 评测相关：[RAGBench（arXiv:2407.11005）](https://arxiv.org/abs/2407.11005)、[GaRAGe（arXiv:2506.07671）](https://arxiv.org/abs/2506.07671)、[CRAG（arXiv:2406.04744）](https://arxiv.org/abs/2406.04744)
- **协议与框架**
  - Model Context Protocol（MCP）：工具/资源连接与治理；Agent2Agent（A2A）方向；具体规范以官方仓库/文档为准
  - ReAct / Reflexion / Plan-and-Execute / ReWOO / LATS / 编排框架对比见 [01 · 业界前沿 Agent 架构范式调研](./01-业界前沿Agent架构范式调研.md)
