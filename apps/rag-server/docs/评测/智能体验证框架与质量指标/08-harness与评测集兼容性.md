# 08 — harness 是什么：形态差异与第三方评测集兼容性

> 调研口径：2026-12，结合 [06 — τ²-bench](./06-τ²-bench深度分析.md)、[07 — τ-Knowledge](./07-τ-Knowledge深度分析.md) 与当前 rag-server 评测代码（`modules/evals`、`modules/agents`，2026-12-18 状态）。
> 回答三个问题：**harness 是什么；业界形态和我们具体差在哪；为什么业界 harness 能"直接跑"第三方评测集。**

## 0. TL;DR

1. **harness = 套在模型外面的执行脚手架**：负责 agent 循环（看状态 → 决策 → 调工具/检索 → 看结果 → 再决策）、上下文/提示/记忆装配、环境交互、停止条件、轨迹记录与判分调度。**模型是发动机，harness 是车架。**
2. 被评对象不是裸模型，而是 **Model + Harness**（Anthropic 评测方法论：`agent harness + model` 才是被评对象，要看 transcript 与 outcome）。同一个模型换 harness，表现可能差很多。
3. 第三方 benchmark（τ²-bench、τ-Knowledge、SWE-bench…）的发布物**不是一包题，而是「数据 + 环境 + 交互协议 + 判分器」的整套代码**（benchmark-as-code），官方 harness 天然实现这套协议；模型厂商只需交一个兼容 OpenAI tools 格式的模型端点（`--agent-llm`），所以能"直接跑"。
4. "能直接用第三方评测集"的本质是**契约匹配**，不是 harness 通吃一切：我们的 `evals` 实现的是「一次问答（可带静态 history）+ 文本回答 + 规则/LLM 判分」协议，所以能直接吃 BEIR / RAGAS / schema 2.0；吃不了 τ²/τ-Knowledge，因为缺「工具动作 / 状态环境 / 用户模拟 / 终态判分」这一整套协议——不是不会解析数据。

## 1. harness 是什么

### 1.1 词义与两类用法

harness 原义「马具/挽具」，软件工程里借指**把核心组件套起来、驱动它、测量它的外围框架**（如 test harness = 测试夹具）。在 agent/评测语境里有两个常被混着说的对象：

| 名称 | 是什么 | 负责什么 | 典型例子 |
|---|---|---|---|
| **agent harness（运行时）** | 把 LLM 变成能行动的 agent 的外层代码 | 系统提示/工具 schema、observe→think→act 循环、tool_calls 解析与执行、上下文裁剪/检索/记忆、错误重试、停止条件、安全护栏 | τ²-bench 自带的 function-calling agent + orchestrator；Claude Code 的 agent loop；我们的 `AgentResponder` + 上下文组装（但当前无动作循环） |
| **eval harness（评测执行器）** | 跑 benchmark 的脚手架 | 数据集/沙箱加载、环境初始态与隔离、驱动 agent 与用户模拟器、记录 transcript、调用 grader、聚合指标（pass^k / CI / 成本） | `tau2 run`（τ-bench 系列）、SWE-bench 容器执行器、Inspect AI（`Dataset + Solver + Scorer`）、EleutherAI `lm-evaluation-harness`、我们 `modules/evals` 的 `AgentEvalRunner` |

在 benchmark 里两者经常合并进同一个仓库：**benchmark 自带 agent harness、环境、模拟用户和判分器**，被测方只需要提供一个可调用的模型（或实现固定接口的 agent）。

### 1.2 被评对象 = Model + Harness

把这件事拆成四层，谁在哪一层做什么一目了然：

```mermaid
flowchart TD
    subgraph L1["业界 benchmark 形态（如 τ²-bench / τ-Knowledge）"]
        M["模型 LLM<br/>推理 / 生成 tool_calls 或文本"]
        H["Agent harness<br/>循环 · 上下文 · 工具定义与执行 · 检索 · 停止条件"]
        E["环境 env<br/>DB 初始态 + 工具实现 + 政策文档 + 用户模拟器"]
        G["判分器 grader<br/>终态断言 / 动作匹配 / 通信断言 → reward → pass^k"]
        M --> H --> E --> G
    end
    subgraph L2["我们当前评测链路（2026-12）"]
        M2["模型 LLM<br/>单次 completion"]
        H2["AgentResponder + AgentEvalRunner<br/>检索注入 · 上下文组装 · 规则 checks + LLM 四维裁判"]
        E2["sandbox corpus / 真实 Agent 知识库 + 群记忆<br/>（无工具调用 / 无动作 / 无状态 DB）"]
        G2["判分：规则 checks + 检索关键词 + 四维裁判<br/>→ pass_rate / pass_all_trials_rate / Wilson CI"]
        M2 <--> H2 --> E2 --> G2
    end
```

同一层的东西，**换 harness 就等于换半个 agent**：
- τ²-bench 论文里三个消融模式（Default / No-User / Oracle Plan）就是只替换 harness/环境侧（给不给用户工具、给不给标准计划），同一模型的 pass^1 能差 18%–25%；
- τ-Knowledge 里同一个 `text-embedding-3-large`，配 Claude-4.5-Opus 的文档召回 57%，配 GPT-5.2 无推理仅 28%——检索效果不只取决于检索器，更取决于 harness/agent 侧的 query 构造与迭代策略；
- 所以我们永远不能拿"换模型分数涨了"直接推出"产品好了"：prompt/检索/上下文/工具策略都是 harness 的一部分。

### 1.3 harness 具体替模型做了哪些事

| 职责 | 说明 | τ²-bench / τ-Knowledge 做法 | 我们当前做法 |
|---|---|---|---|
| 提示与上下文装配 | system/policy、历史、检索片段、工具 schema 的拼装与截断 | policy 文档 + 领域系统提示；上下文超限驱逐最旧检索输出 1/4 | `prompts.build_messages`：知识逐块截断、尾窗、摘要/记忆区块、token 守卫 |
| 动作解析与执行 | 解析模型输出为工具调用、执行、回填结果、报错重试 | OpenAI tools 格式；`unlock_discoverable_agent_tool` / `call_discoverable_agent_tool` | **无**（只读检索，无 tool calling；架构 05 D9） |
| 多轮循环与停止 | 回合推进、终止词、步数上限 | agent ↔ user simulator 多轮直至 `###STOP###` 等终止 | 单次 completion；多轮只靠静态 `history` |
| 环境状态 | 初始态构造、隔离、重置、重放 | domain DB（银行/订单/手机）+ mock phone；轨迹 replay | 无状态 DB；知识库/群记忆只读 |
| 用户模拟 | 用 LLM 扮演用户，按条件规则推进 | flow-based 用户模拟器（τ² 双控、τ-Knowledge 用户工具） | 无；群聊历史是静态 fixture/history |
| 检索 | embedding/BM25/文件 shell/工具发现 | `KB_search`（dense/sparse）或 Terminal 沙箱 | `KnowledgeRetriever` + `GroupMemoryRetriever`（summary/chunk/fact/thread + 深搜） |
| 判分与聚合 | grader、trial 隔离、pass^k、CI、成本 | `evaluator.py`：DB/env/action/communicate/NL 断言按 `reward_basis` 0/1 连乘 | `checks.py` + `judge.py` + `retrieval_metrics.py`；Wilson CI、`pass_all_trials_rate` |
| 可观测 | transcript、逐题证据、复评 | `tau2 view`、`tau2 judges`、`strict_replay` | `/admin/evals` 逐题证据（答案/检索上下文/规则结果/裁判理由/耗时/token） |

结论：模型只负责「这一步怎么想、说什么」；**其余全部由 harness 决定**。评测要测的是整个 `Model + Harness`，而不是模型单点。

## 2. 为什么业界 harness 能"直接用"第三方评测集

### 2.1 第三方发布物不是题集，而是整套 benchmark-as-code

以 τ²-bench / τ-Knowledge 为例，仓库里同时包含：

| 组件 | 内容 |
|---|---|
| **任务数据** | tasks：用户指令/场景、初始化、目标 DB 终态、gold 文档集、期望动作序列（τ-Knowledge 97 任务；τ² 279 抽样） |
| **环境实现** | domain 的数据库 schema 与初始值、工具实现（agent 工具 + user 工具 + 51 个发现式工具）、领域政策 policy 文档、知识库 698 篇文档 |
| **交互协议** | orchestrator（半/全双工回合）、function-calling agent 循环、flow-based 用户模拟器、上下文驱逐与重放规则 |
| **判分器** | `evaluator.py`：DB 终态比对、环境断言、动作匹配、通信断言、NL 断言，按 `reward_basis` 连乘成 0/1 reward；跨 trial 聚合 pass^k |
| **执行入口** | CLI `tau2 run --domain ... --agent-llm ... --user-llm ... --num-trials ...`、`tau2 view`、`tau2 judges` |

所以它不是"一份 JSON 题集"，而是**一个自带环境与判分的可执行评测系统**。SWE-bench 同理：发布物 = 代码仓库快照 + Docker 环境 + 测试判分器，任何能产出 patch 的 agent 都能接入；BEIR 则只发布 corpus + qrels + 指标定义，检索系统自带检索器就能接——形式不同，共同点是**发布物自带"输入输出契约 + 判分器"**。

### 2.2 被测方只交「模型端点」，接口很薄

τ²-bench 的 agent 与用户模拟器都是 function-calling agent，工具用 OpenAI tools 格式提供，底层用 **LiteLLM** 调任意 provider。于是被测方只需要：

- 指定 `--agent-llm provider/model`（以及 `--agent-llm-args` 如 reasoning effort）；用户模拟器 `--user-llm` 也可指定或固定；
- 模型只要能响应 Chat Completions + tools 格式即可，**不需要提供产品、不需要改 benchmark**；
- harness 负责构造消息、执行 tool_calls、维护 DB 副本、驱动模拟用户、记录轨迹并判分。

这就是官方榜单（taubench.com / τ³-Banking）的列形态：`Model / Released / Retrieval / Reasoning / User Sim / pass^1..pass^4`——它评的是「模型 + 推理档位 + 检索设定」的配置组合，模型厂商（Qwen、Claude、Grok、GPT…）提交的是模型在该 harness 中的表现，不是拿自己产品去跑。

### 2.3 契约匹配，而不是 harness 万能

```mermaid
flowchart LR
    B["第三方 benchmark 发布物<br/>tasks + 环境(tools/DB/policy)<br/>+ 模拟用户 + 判分器"] --> BH["官方 eval harness<br/>实现该协议：循环/工具执行/模拟用户/终态判分"]
    BH -->|"只需替换模型端点<br/>--agent-llm / API key / reasoning"| X["任意兼容模型或 agent<br/>→ 排行榜"]
    B -.->|"协议不匹配<br/>缺动作/环境/模拟用户/终态判分"| OUR["我们的 evals harness<br/>（单次问答 + 文本判分）"]
    OUR -->|"协议匹配"| OK["BEIR / RAGAS / schema 2.0 自建集<br/>可直接导入运行"]
```

一张图把上一问的困惑说清：
- **官方 harness 能直接跑第三方"评测集"**，因为那份发布物本来就包含执行协议，官方 harness 就是协议的实现；
- **我们的 evals 也能直接跑"第三方评测集"**，但只限**符合我们协议**的那一类：有 `corpus.jsonl` + `cases.jsonl`（或 qrels）→ `task=retrieval`；BEIR / RAGAS-JSONL 已有导入器（`importers.py`）转 schema 2.0；`eval_datasets/` 里的 `beir-scifact`、`multihop-rag-fixed`、`backend-expert-*` 就是已接好的例子；
- **我们吃不了 τ²/τ-Knowledge**，不是数据打不开，而是它们的数据离开「工具/DB/模拟用户/终态判分器」就没有意义：task 里没有 `question/expected_answer/checks`，也没有可检索 `corpus`（只有 CRM/银行 DB 初始态与 policy 文档）。

### 2.4 别把"模型榜"当成"产品自测"

业界的实际分工：
- **模型厂商**：送模型到官方 harness 跑榜（模型榜单不是产品评测）；
- **Sierra 这类客服 AI 公司**：τ-bench 系列本来就从真实客服场景抽象出来（多轮对话 + 业务系统工具 + 企业政策 + 必要时转人工）；他们的产品形态与 benchmark 环境同构，所以基准能直接度量/迭代其客服 agent；这不是把整个产品原样塞进评测，而是产品本来就长成「policy + tools + conversation」的 harness 形态；
- **普通企业/团队**：多数不会去跑公开任务，而是仿 domain 协议自建内部评测环境（自己的工具、DB、政策、模拟用户、终态断言）；公开 harness 常用于模型/提示/工具描述选型。

## 3. 形态对比：我们和业界到底差在哪

### 3.1 对比表（2026-12 代码事实）

| 维度 | 业界客服 agent（τ² / τ-Knowledge 被测形态） | 我们当前（rag-server） |
|---|---|---|
| 交互方式 | 多轮对话 + LLM 模拟用户（flow-based 条件规则） | 群聊 @ 触发回复；历史来自真实群消息 / 静态 `history`；无模拟用户 |
| 动作空间 | 14 常驻工具 + 51 发现式工具（需解锁）；写银行 DB | **无 tool calling**；只读检索（知识库 RAG + 群记忆 L5）；架构 05 D9「直接 RAG 注入」 |
| 环境状态 | 任务给定目标 DB 终态，可重放、可断言 | 无状态 DB；知识库/群记忆存 PG + Milvus，但评测只读 |
| 知识源 | ~700 篇互联文档 + 政策 + 工具签名 | 授权知识库 + 分层群记忆（分块/摘要树/时序事实/线程/滚动摘要/群记忆）+ 群上下文 |
| 成功判据 | 终态匹配 + 政策/动作/通信断言 × pass^k | 规则 checks（关键词/正则/长度等）+ 检索关键词命中 + LLM 四维裁判（correctness/faithfulness/relevance/instruction_following） |
| 数据协议 | tasks + domain env + evaluator | schema 2.0：`cases.jsonl` + `corpus.jsonl`/`fixture` + `qrels.tsv` |
| harness 归属 | benchmark 自带 | 我们自己的 `modules/evals` + `AgentResponder` |
| 可直接跑的数据 | τ² / τ³ 任务（模型按配置提交） | 自建 schema 2.0、BEIR/RAGAS 导入；不能直接跑 τ²/τ³ |

### 3.2 具体"不兼容"是哪几块

把 τ-Knowledge 任务拿来给我们的 runner 会卡在四处：

1. **没有动作协议**：任务是「让 agent 通过工具把 DB 改到目标终态」，需要工具注册/执行、`unlock/call` 发现式工具语义；我们 harness 里没有 `tools` 这一概念，被测产品也不能产生 `tool_calls`。
2. **没有环境状态与重放**：没有领域 DB 初始态、没有 `env` 构造器/`strict_replay`/终态断言；我们只有只读 corpus/知识库。
3. **没有用户模拟**：它任务靠多轮「agent ↔ 用户模拟器」推进；我们评测里的多轮只是 `history` 静态列表（`long-context-memory-v1` 的 43 题也是如此），没有会回答/改主意的模拟用户。
4. **没有对应任务 schema 与判分**：`dataset_loader` 校验的是 question/expected/checks/category + fixture/corpus；它没有这些字段，也没有 `corpus.jsonl` 可做检索评测；它的 reward（DB/env/action/communicate/NL 连乘）我们 evaluator 也不认。

```mermaid
flowchart TD
    subgraph TB["τ²-bench / τ-Knowledge 一次 trial（环境驱动循环）"]
        U1["模拟用户发消息"] --> A1["agent 读上下文 / 工具结果"]
        A1 --> D1{"需要调工具?"}
        D1 -->|"是"| T1["执行工具改共享 DB"] --> A1
        D1 -->|"否"| R1["回复用户"] --> U1
        R1 --> J1["终止：终态 / 动作 / 断言判分"]
    end
    subgraph OURS["我们当前一次评测 trial（单次问答）"]
        Q2["case.question（+ 静态 history）"] --> C2["检索知识库 / 群记忆 + 上下文组装"]
        C2 --> L2["LLM 单次 completion → 文本回答"]
        L2 --> J2["规则 checks + 检索关键词命中 + LLM 四维裁判"]
    end
```

**注意**：这不等于"我们没有知识检索能力"——知识库 RAG 与群记忆检索我们都有，与 τ-Knowledge 的「非结构化知识」这半边同构；缺的是**动作 / 环境 / 模拟用户 / 终态判分**这半边。所以产品不是"落后"，而是处在「只读问答型助手」这一形态，τ²/τ-Knowledge 测的是「可执行操作的客服 agent」。

## 4. 什么情况下第三方评测集能"直接用"？

### 4.1 兼容三级

| 级别 | 条件 | 例子 | 我们要做什么 |
|---|---|---|---|
| **L1 协议直接兼容** | 数据满足我们 schema 2.0 或已有导入器；判分可映射到 checks/judge/检索指标；无外部状态/工具依赖 | BEIR（SciFact）、MultiHop-RAG、RAGAS-JSONL、backend-expert 语料 | 直接 `eval_datasets/<slug>/` + 导入/seed 即可跑（已跑过） |
| **L2 需适配器/改写** | 有知识素材与任务语义，但 schema/判分不同（例如把 τ-Knowledge 的 698 篇文档当 fixture knowledge，任务改写成 `question + expected_answer + checks + category`） | τ-Knowledge 文档、其政策问答片段 | 写适配器 + 人工重写题面/断言，标注 `provenance` 许可（CC BY 4.0）；不是"直接用" |
| **L3 需实现协议** | 任务依赖环境动作/状态/模拟用户/终态判分 | τ²-bench、τ-Knowledge、SWE-bench、OSWorld | 补协议：①工具/动作执行 ②环境状态与重放 ③模拟用户循环 ④终态断言 grader；或把我们的 agent 暴露成它们 harness 能驱动的带 tools 的对话端点，直接借官方 harness 跑 |

### 4.2 接第三方评测集前的 6 个问题（契约检查清单）

1. **输入输出契约**：它要求被测方给什么？（文本答案 / tool_calls / patch / URL 操作）我们能产出吗？
2. **环境与动作**：是否需要外部状态、工具、数据库、浏览器/桌面？我们有无对应执行器？
3. **判分器**：它的成功断言是什么（精确匹配 / checks / 终态 / LLM 裁判 / 单测）？我们能否原样实现或映射？
4. **数据 schema**：有没有 corpus/qrels/cases 能被我们 loader 吃？或需要导入器？
5. **语言与领域**：中文群聊知识助手 vs 英文金融客服——域不匹配就别硬搬；
6. **版本与许可**：数据版本、分数有效期、CC BY/署名要求、能否中文化改写。

## 5. 对我们项目的结论与落地建议

1. **现状定位**：我们是「群聊 @ 自建 Agent（知识库 RAG + 持久化分层记忆 + 安全基线）+ 自研 evals harness」，属于**只读问答型助手**；与 τ²/τ-Knowledge 的客服动作型 agent 不在同一形态，不兼容是正常的，不是缺陷。
2. **现在就能做的**：
   - P0：继续用 **schema 2.0 + BEIR/RAGAS 导入器**扩展评测集；把 [07](./07-τ-Knowledge深度分析.md) §8.2 的借鉴项落进题集——gold 文档级召回（替代单纯关键词命中）、欠指定澄清题、用户断言与证据冲突题、跨文档多跳题；补 3 trials / pass^k 与判分器负例边界。
   - P1：对 `long-context-memory-v1`（43 题）做「关某层记忆 / 给正确证据 / 完整流程」反事实消融，把失败归因到检索、上下文组装或策略层（τ-Knowledge 的 Gold/No-knowledge/Long-context 对照思路）。
3. **将来要"直接用第三方 harness"的条件与路径**（当前不做，列清前置）：
   - 产品先具备**多步工具调用/可写动作**（工具注册、权限/白名单、幂等与审计）；
   - 然后二选一：① 把我们的 agent 暴露成一个 **OpenAI tools 兼容的对话端点**，交给官方 harness（`tau2 run --agent-llm <endpoint>`）驱动；② 把 domain 的 tools/DB/simulator/grader 搬进我们的 `AgentEvalRunner`，扩出「环境型」执行器；
   - 无论哪条路，都先把工具定义、环境态隔离、终态断言与评测数据 schema 补齐，再谈接 τ²/τ³ 任务。
4. **别把模型榜当产品结论**：榜单分数（τ³-Banking 头部约 55%）是「模型 + 官方 harness」的组合表现；我们的产品改进要落在自己的「Model + AgentResponder + 检索/记忆 harness」上，用自建评测集 + 261218 式 E2E 验证。

## 6. 术语速查

| 术语 | 含义 |
|---|---|
| **Agent harness** | 包在模型外面的运行时代码：循环、上下文、工具、检索、记忆、停止条件 |
| **Eval harness** | 跑 benchmark 的执行器：数据加载、环境隔离、驱动 agent/user、记录 transcript、判分聚合 |
| **Environment（env）** | 任务所在的可操作世界：DB 状态、工具实现、政策文档、外设/沙箱 |
| **User simulator** | LLM 扮演的用户；flow-based = 关键节点按条件规则、其余自由生成 |
| **Grader / Evaluator** | 判分器：终态断言、动作匹配、文本 checks、LLM 裁判、连乘 reward |
| **Benchmark-as-code** | 数据 + 环境 + 协议 + 判分器以代码仓库形式一起发布 |
| **transcript / outcome** | 轨迹（每一步步记录）与终态（环境最终状态）；评测更信 outcome 并读 transcript 归因 |
| **pass^k / pass@k** | k 次全部成功（可靠性）/ k 次至少一次成功（乐观）；前者更贴近无人值守生产 |

## 7. 参考资料

- Anthropic, *Demystifying evals for AI agents*（`agent harness + model` 被评对象、transcript/outcome、多 trial）
- τ²-bench: <https://arxiv.org/abs/2506.07982>；τ-Knowledge: <https://arxiv.org/abs/2603.04370>；τ-bench: <https://arxiv.org/abs/2406.12045>
- tau2-bench 仓库（harness/CLI/evaluator/domains）：<https://github.com/sierra-research/tau2-bench>
- 官方榜单：<https://taubench.com/leaderboard/>
- 同目录：[06 — τ²-bench 深度分析](./06-τ²-bench深度分析.md)、[07 — τ-Knowledge 深度分析](./07-τ-Knowledge深度分析.md)、[02 — 业界评估框架与指标调研](./02-业界评估框架与指标调研.md)
- 项目内：`apps/rag-server/src/rag_server/modules/evals/README.md`、[261218 超长群消息记忆评测记录](../评测记录/261218超长群消息记忆与上下文端到端测试/)、[架构 05](../../architecture/05-用户自建Agent与群聊交互架构设计.md)、[架构 08](../../architecture/08-持久化记忆与记忆查看架构设计.md)
