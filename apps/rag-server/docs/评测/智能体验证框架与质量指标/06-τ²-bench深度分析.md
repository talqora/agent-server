# 06 — τ²-bench 深度分析：双控制对话智能体基准

> 调研口径：2026-12，基于 τ²-bench 论文（arXiv:2506.07982，2025-06）、官方仓库 `sierra-research/tau2-bench` 的 README 与评测器源码，以及 τ-bench 家族官方页面 `taubench.com`。
> 同目录关联：[02 — 业界评估框架与指标调研](./02-业界评估框架与指标调研.md)（§2.1 速览）；一代详解见 [技术调研/06 — τ-bench](../../research/eval/06-tau-bench-用户交互式Agent评测.md)；[08 — harness 与评测集兼容性](./08-harness与评测集兼容性.md)。

## 1. 一句话定位与出处

**τ²-bench 把「人」也变成能操作世界的行动者**：在一个共享动态环境里，agent（客服）与 LLM 模拟用户**都能调用工具**；agent 不仅要推理和调自己的工具，还要**引导用户完成只有用户能做的动作**（如关飞行模式、重插 SIM 卡），最终以**可验证的环境终态 + 策略合规**判分，用 **pass^k** 度量可靠性。

| 项 | 内容 |
|---|---|
| 论文 | *τ²-Bench: Evaluating Conversational Agents in a Dual-Control Environment*，arXiv:2506.07982（2025-06-09），CC BY 4.0 |
| 作者/机构 | Victor Barres、Honghua Dong、Soham Ray、Xujie Si、Karthik Narasimhan（Sierra + 多伦多大学/Vector Institute） |
| 开源 | `github.com/sierra-research/tau2-bench`，官方榜单 `taubench.com` |
| 前作 | τ-bench（Sierra / 2024，arXiv:2406.12045）：单控制 + retail/airline + pass^k |
| 家族现状 | 已演进到 **τ³-bench / v1.0（2026-03）** 与 **2.0 τ-i18n（2026 下半年）**，见 §7 |

## 2. 背景：单控制测不到什么

τ-bench 的局限是**单控制（single-control）**：只有 agent 能调用工具改世界状态，模拟用户只能说话。但真实客服/协作场景里，大量修复动作只有用户能执行——手机没信号，agent 在 CRM 里查不了飞行模式，必须一步步**指挥用户去点**。单控制假掉了这件事，测不出「沟通/协调」这一能力。

τ²-bench 的答案：**双控制（dual-control）**。agent 与模拟用户在同一个世界里各自有工具、各自只有局部观测，信息不对称下必须协作完成任务；同时用消融实验把「推理差」与「协调差」拆开。

| 维度 | τ-bench（2024） | τ²-bench（2025） |
|---|---|---|
| 控制模式 | 单控制：仅 agent 调工具 | **双控制**：agent 与用户都调工具，改同一共享世界 |
| 形式化 | 未显式建模 | **Dec-POMDP**（去中心化部分可观测 MDP） |
| 用户模拟器 | 仅自然语言提示驱动，易出错 | 行为受**环境与工具**约束，可靠性可验证 |
| 任务构造 | 手工编写 | 新增**程序化组合式任务生成器** + 自动验证 |
| 领域 | retail、airline | 保留 retail、airline，新增 **telecom（双控）** |
| 判定标准 | DB check + 通信检查 | + 环境/动作/通信/NL 断言，`reward_basis` 连乘 |
| 失败诊断 | 无 | Default / No-User / Oracle Plan 三模式消融 |

## 3. 测什么：领域、环境与任务构成

### 3.1 三个领域（论文 Table 1）

| 维度 | retail | airline | telecom（新增） |
|---|---|---|---|
| Agent DB | 500 users / 50 products / 1,000 orders | 500 users / 300 flights / 2,000 reservations | 5 plans / 9 lines / 4 customers |
| Agent 工具 | 7 写 + 6 读 | 6 写 + 6 读 | 6 写 + 7 读 |
| User 工具 | —（用户无工具，仍为单控） | —（仍为单控） | **15 写 + 15 读**（mocked phone） |
| 任务数 | 115 | 50 | **114**（从全量 2285 个生成任务中抽样，分布均衡） |

> 合计抽样 **279 个任务**。retail/airline 沿用 τ-bench 任务并重新验证；双控是 telecom 的专属增量，论文把「把用户工具法迁移到 retail/airline」列为未来工作。

### 3.2 电信域的双控环境（核心增量）

用户侧是一个 **mock 手机设备**（`toggle_airplane_mode`、`reseat_sim_card`、`get_network_status` 等 15 写 + 15 读工具），但不是把用户变成「另一个全能 agent」，而是三条约束保证仿真可靠：

1. **工具只返回人类可读信息**：如 `get_network_status()` 返回 `Airplane Mode: ON / SIM Card Status: invalid / Cellular Signal: none`，而不是结构化字段；
2. **被动响应（reactive）**：规则要求「只有 agent 要求了才调工具」，不允许用户模拟器自作主张规划；
3. **每回合只能做一件事**：要么发消息、要么调一次工具，不能同时；不得编造工具结果；agent 一次要求多个动作时，用户应说明一次只能做一个。

效果（论文人工标注，每对话由两名标注者独立审查）：

| 领域 | 对话数 | task-critical（直接阻碍成功） | task-benign | 总错误率 |
|---|---|---|---|---|
| airline | 100 | 13（13%） | 34% | 47% |
| retail | 50 | 6（12%） | 28% | 40% |
| **telecom** | 50 | **3（6%）** | 10% | **16%** |

把用户行为约束在工具与环境上后，模拟器错误率从 40%–47% 降到 16%——**被测 agent 的分数才有可信度前提**。

```mermaid
flowchart TD
    A["被评 Agent<br/>CRM 工具: 6 写 7 读"] <-->|"自然语言消息"| U["用户模拟器<br/>mocked phone 工具: 15 写 15 读"]
    A <-->|"读写"| WA[("Agent DB<br/>客户/线路/套餐")]
    U <-->|"读写"| WU[("User DB<br/>飞行模式/SIM/信号")]
    WA --> E["判定器: DB 终态 + 环境断言 + 动作匹配 + 通信断言"]
    WU --> E
    E --> R["0/1 连乘奖励 reward → pass^1 / pass^k"]
```

### 3.3 组合式任务生成器

**原子子任务**三元组：`t = ({f_init}, {f_sol}, {f_assert})`

- `f_init`：初始化世界状态（如 `set_airplane_mode(True)`）；
- `f_sol`：解法（必须来自 agent 或用户的可用工具，如 `toggle_airplane_mode()`）；
- `f_assert`：终态断言（如 `assert_service_status("connected") == True`）。

**组合规则**：把互斥/可替代的原子子任务分入同一组，组合任务从每组至多选一个，拼接 init/sol/assert；**自动验证**要求「应用 init + 全部 sol 后满足所有 assert，且未应用全部 sol 之前任务不得解」。

**规模与难度**：电信域设计 **15 个原子子任务组**，覆盖 3 种意图（复杂度递增）——`service_issue`（最简单，均值 2.31 个动作）、`mobile_data_issue`（4.31）、`mms_issue`（6.00，最多 12 个动作）；程序化组合产出 **2,285 个任务**，再抽样 **114 个**（意图 29/36/49，子任务数 2–9）用于榜单。

```mermaid
flowchart TD
    G["15 个原子子任务组"] --> T["原子子任务: init / sol / assert"]
    T --> C["组合: 每组至多选一<br/>拼接 init/sol/assert"]
    C --> V{"自动验证<br/>init+sol 后满足 assert<br/>且未全解前不可解?"}
    V -->|"否"| X["丢弃"]
    V -->|"是"| N["2285 个可验证任务"]
    N --> S["抽样 114 个<br/>(意图 × 子任务数均衡)"]
```

**用户 persona**：每任务可选 `None` / `Easy`（41 岁行政人员，配合、要分步指引）/ `Hard`（64 岁退休图书馆员，不懂术语、易慌、常打断），用于检验 agent 的表征适配能力。

### 3.4 形式化：Dec-POMDP（要点）

| 组件 | 定义 | telecom 示例 |
|---|---|---|
| 状态 `S` | `S_world = S_db,agent ⊗ S_db,user`，加交互历史 | CRM 线路状态 ⊗ 手机飞行模式 |
| 动作 `A_i` | 工具调用或发消息；**每回合只有一方行动** | agent: `get_customer_by_id`；user: `toggle_airplane_mode` |
| 观测 `O_i` | 工具返回或对方消息；**每回合只有一方获得观测** | user 看到「飞行模式已关闭」 |
| 消息空间 `M` | 双方自然语言消息 | 用户：「I cannot use mobile data.」 |
| 转移 `T` / 奖励 `R` | 工具调用改变共享世界；奖励 `R: S → [0,1]` 由终态与历史判定 | 断言 `assert_service_status("connected")` |

意义：**双方都是部分可观测**，必须通过对话对齐信息与分工——这正是群聊 @ 场景与客服协作的同构点。

## 4. 怎么测：判定器与指标

### 4.1 四类判据与 0/1 连乘（`reward_basis`）

开源评测器 `src/tau2/evaluator/evaluator.py` 的事实：每条 trial 由若干子评测器产出 0/1 子奖励，按任务的 `reward_basis` **连乘**——任一被声明的分量为 0，总分即 0（一票否决，不给部分分）：

| 判据 | 产出字段 | 判定方式 |
|---|---|---|
| 环境终态 | `db_check` / `env_assertions` | 重放轨迹后比对 DB 状态、执行环境断言 |
| 动作匹配 | `action_checks` | 工具名 + 参数与期望动作比对（含 agent 与 user 工具类型） |
| 通信断言 | `communicate_checks` | 必须传达的信息/措辞（新版改为语义 LLM judge，不再子串匹配） |
| 自然语言断言 | `nl_assertions` | LLM 判定的自然语言断言 |

两个必须知道的评分边界（源码级）：
- 仿真提前终止（非 `AGENT_STOP`/`USER_STOP`）→ `reward = 0`；
- `evaluation_criteria is None` → `reward = 1.0`（**无评测标准视为直接通过**——自建数据时禁止出现空 criteria，否则虚高）。

### 4.2 指标：pass^1 与 pass^k

- **pass^1**：单次试次成功率（通常说 pass@1）。
- **pass^k**：同一任务独立跑 k 次**全部成功**的概率，再跨任务平均——衡量「每次都行」的可靠性，而非「试几次总能行」。
- 无偏估计：任务跑 n 次成功 c 次，则 `pass^k = C(c, k) / C(n, k)`（c < k 取 0），再对任务取均值；`k=1` 退化为单次成功率。对照：`pass@k = 1 − C(n−c, k) / C(n, k)`（至少一次成功，乐观口径）。
- 报告纪律：**同时给出 n、k 与统计口径**；k ≤ n，不能拿 n=1 报 pass^k，也不能混报两个指标。

论文实验设置：被测模型 `gpt-4.1` / `gpt-4.1-mini` / `o4-mini` / `claude-3.7-sonnet`，用户模拟器用 `gpt-4.1`，**每任务 4 次运行、temperature=0**；成本约 $0.086（agent）+ $0.059（用户模拟器）/任务，全量 279 任务单次 trial 约 $40。

## 5. 论文核心发现（2025-06 时点，引用需回官方核对）

### 5.1 领域落差：双控显著更难

| 模型 | retail pass^1 | airline pass^1 | telecom pass^1 |
|---|---|---|---|
| gpt-4.1 | 74% | 56% | **34%** |
| claude-3.7-sonnet | — | — | **49%**（但 pass^k 随 k 衰减更快） |
| gpt-4.1-mini / o4-mini | — | — | 约 50%（摘要给 o4-mini 42%，正文约 50%，原文存在口径出入） |

telecom 整体成功率明显低于零售/航空；且 telecom 的 pass^k 随 k 增大下降比 airline 更陡——**单次成功率高估了可靠性**。

### 5.2 双控制代价与消融归因

| 模式 | 设定 | 隔离出什么 |
|---|---|---|
| **Default** | 双控协作（正常评测） | 端到端表现 |
| **No-User** | agent 拿到问题 ticket 并**接管全部工具（含用户工具）** | 推理 + 工具调用能力（无沟通/协调） |
| **Oracle Plan** | 直接给出完整动作序列 | 沟通/协调执行（卸掉推理负荷） |

```mermaid
flowchart TD
    P["同一批 telecom 任务"] --> D["Default: 双控协作 → 端到端"]
    P --> N["No-User: ticket + 接管全部工具 → 只测推理与工具调用"]
    P --> O["Oracle Plan: 给完整动作序列 → 只测沟通/协调执行"]
    D -.->|"Default vs No-User 差值"| C["引导用户/双控代价: gpt-4.1 -18%, o4-mini -25% pass^1"]
    D -.->|"Oracle Plan vs Default 差值"| R["推理负荷代价"]
```

关键结论：
- **双控制与沟通代价**：从 No-User 切到 Default，pass^1 下降约 18%（gpt-4.1）与 25%（o4-mini）——「引导用户行动」是比纯推理更突出的瓶颈；
- **Oracle Plan 提升**说明推理负荷真实存在，且 o4-mini 更能利用 ground-truth 计划；
- **长程瓶颈**：所需动作 >7 个时，Default 模式下 pass^1 接近 0，No-User 也仅略好——长程可靠性是独立瓶颈；
- **persona**：Easy > Hard，**None 与 Hard 持平甚至更低**——上线前应用明确 persona 做测试；
- **策略文档不是越细越好**：更具体的 workflow policy 在 Default/No-User 下略有益，在 Oracle Plan 下反而伤害模型（ground-truth 计划叠加 workflow 造成混淆）。

### 5.3 三条可带走的启示

1. **把人算进环境**：用户会改主意、会操作、会追问；双控建模让「协作失败」可量化；
2. **可靠性 ≠ 单次成功率**：pass^k 揭示一致性下降，客服/群聊这类面向人的 agent 必须按「每次都行」设达标线；
3. **失败要能归因**：用消融（去掉用户 / 给参考计划）把失败拆到推理、协调、长程三个桶，而不是只报一个总分。

## 6. 优点、局限与 grader 审计教训

**优点**：双控贴近真实协作；终态 + 策略可验证（不靠模型自述）；组合式任务生成器可抗题目枯竭并自动验证；细粒度失败归因；**公开用户模拟器的标注错误率**（benchmark 自身的可靠性可审计）；代码开源、可本地复现。

**局限**：
- 领域聚焦客服模板（retail/airline/telecom），不覆盖知识库问答与开放任务；
- 双控只做了 telecom，retail/airline 仍是单控；
- 领域构建依赖人工专家，自动化程度有限；未建模专家-新手心智模型差距；
- 模拟用户 ≠ 真实用户（情绪极端、博弈策略仍有差距）；
- 成本高：每条轨迹是双 LLM 多轮交互（单次全量约 $40）；
- 评分连乘不给部分分，对「完成大部分但末步失败」的诊断需靠 `reward_breakdown` 或分层判据。

**grader 审计教训**：
- τ-bench 早期版本曾被 Agentic Benchmark Checklist（ABC）指出「空响应计为成功」的奖励漏洞——**出自名门的 benchmark 也要做负例测试与代码审计**；
- τ² 论文做了专门的数据/模拟器验证（单元测试 mock domain、结构化任务数据、人工双标注），但开源评测器仍有边界要自查（如无 `evaluation_criteria` 返回 1.0、`reward_basis` 声明与评测器不一致会抛错）。

## 7. 2026 现状：τ-bench 家族演进（引用必须带版本）

| 时间 | 版本/工作 | 内容 |
|---|---|---|
| 2024-06 | τ-bench（arXiv:2406.12045） | 单控 + retail/airline + DB 终态 + pass^k |
| 2025-06 | **τ²-bench（arXiv:2506.07982）** | 双控 telecom + 组合任务生成 + 消融归因 |
| 2026-02/03 | τ³-bench v1.0 | ① 75+ 任务审计修复（SABER，arXiv:2512.07850，ICLR 2026 Workshop）；② **[τ-Knowledge](./07-τ-Knowledge深度分析.md)**（arXiv:2603.04370）：新增 `banking_knowledge`，约 700 篇互联知识文档 + RAG 检索，前沿模型 pass^1 ≈ 25.5%；③ **τ-Voice**（arXiv:2603.13686）：全双工语音，278 任务，文本基准（GPT-5 reasoning）85% vs 语音干净 31–51% / 噪声口音 26–38% |
| 2026-07-15 | v1.0.1 | 修正 `banking_knowledge` 评分——**该域此前结果不可比** |
| 2026-09 | 2.0（τ-i18n，原 τ-Multilingual，arXiv:2609.35820；τ-Entity，原 τ-Elicitation，arXiv:2609.13602） | 六语言语言包、语音全双工、`intake` 实体捕获域、冻结基准、通信检查改语义 LLM judge、NL 断言 judge 换 `gpt-5.4-mini` 等 |

**版本口径警示**：不同版本之间**分数不可直接比较**（2.0 替换了英语 retail/telecom 各 50 题、prompt 增加了语言与实体顺序规则、judge 模型变更、通信判分从子串改为语义 judge）。引用任何 τ²/tau-bench 分数都必须带：**版本 + 领域 + k + 每任务试次数 n + 来源榜单日期**；本页论文分数仅为 2025-06 时点参考。

## 8. 对本项目的借鉴与落地建议

### 8.1 当前评测平台现状（文档/代码事实）

- **评估对象**：群聊 @ 触发的用户自建 Agent。当前为「直接 RAG 注入」链路：授权知识库检索 + **持久化分层记忆**（原文分块/摘要树/时序事实/线程 + 会话滚动摘要 + 群级记忆，见[架构 08](../../architecture/08-持久化记忆与记忆查看架构设计.md)）+ 要求注入 + 安全基线。**无多步 tool calling**（旧 `modules/agent/tools.py` 已随 2026-12-15 重做删除；`agent_core.llm.chat_with_tools` 仅为底层预留、业务未调用，261217 实测调用不带 tools）；**无意图路由/快慢路径**（旧 `unified.router`、`route_decisions` 同批删除，唯一事件触发为 `group_mention`；现有 `agents/router.py` 只是 FastAPI HTTP 路由）。检索侧有知识库 RAG 与群记忆 L5 多路召回（summary/chunk/fact/thread + 深搜），属于召回通道而非意图路由。
- **评测平台**（`modules/evals`，见 [evals README](../../../src/rag_server/modules/evals/README.md)）：sandbox / agent 两种目标；6 类用例（retrieval/grounding/unknown/instruction/multi_turn/safety）；规则 checks + LLM 四维裁判（correctness/faithfulness/relevance/instruction_following）；trials 1–5 与 `pass_rate` / `pass_all_trials_rate`（pass^k）/ `pass_at_k` / Wilson CI；检索指标 Recall/Precision/Hit/MRR/nDCG/context P-R；支持 BEIR/RAGAS 外部数据集导入；管理员页 `/admin/evals` 展示逐题证据。另有 2026-12-18 超长群消息记忆 E2E 43 题（单 trial、9 轴 hardGate，见[评测记录](../评测记录/261218超长群消息记忆与上下文端到端测试/)）。

### 8.2 可迁移机制 → 我们的落点

| τ²-bench 机制 | 我们的场景落点 |
|---|---|
| 双控 + 用户模拟器（用户会追问、改主意、按指引操作） | 已有 `multi_turn` 类别与 43 题超长群消息记忆 E2E；下一步补交互式脚本（模拟群成员追问、指代「那它呢」、改主意、夹带注入），测上下文保持、澄清能力与注入抵抗 |
| 策略硬约束 + `reward_basis` 连乘（一票否决） | 已有安全/未知通过率与 261218 的 9 轴 hardGate、严格通过（规则全过 ∧ 裁判四维全 1）；可借鉴的是 grader 边界审计：禁止「无 checks 即通过」，空回答/拒答/伪造引用必须判失败 |
| 组合式任务生成器（原子子任务 init/sol/assert + 自动验证） | 出题工程化：把题拆成「原子事实点 + 检索源命中 + 安全断言」，自动校验参考答案可解、源命中可查，防出题偏差（类似「未全解前不可解」「无 criteria 必须拒绝」） |
| pass^k（每次都要成功） | 平台已有 `pass_rate` / `pass_all_trials_rate` / `pass_at_k` / Wilson CI 与 trials 1–5；缺口在长上下文 E2E 43 题目前是单 trial——补 3 trials 并在报告/UI 标注 n、k |
| 用户模拟器可靠性验证（critical/benign 错误 + 双人标注） | 裁判与模拟群成员同样要被验证：人工抽检 + 负例集（空回答、拒答、伪造引用必须判失败）+ 报告 Cohen's κ，κ 低就换裁判/改 rubric |
| 消融归因（Default / No-User / Oracle Plan） | 261218 审查已指出多源重叠（摘要树/滚动摘要/群记忆/原文分块含同一事实）不能唯一归因；补「关某层记忆 / 给正确证据 / 完整流程」反事实对照，定位是检索、上下文还是策略问题 |
| 终态/证据优先，不信模型自述 | 已有规则 checks 确定性判分（关键词/正则/长度 + 检索关键词命中）与逐题证据；当前**没有** citation 字段级校验，不要把它当成既有能力 |

### 8.3 建议动作（按优先级）

1. **P0 — 判分器负例与边界**：内置集补「空回答 / 拒答 / 无 checks / 伪造引用」负例并确认判失败；`evaluate_checks` 无 checks 视为通过（1.0），出题侧应强制每题带规则 checks 或安全断言（与 τ² 评测器「无 evaluation_criteria 返回 1.0」同类风险）。
2. **P0 — 多 trial + pass^k 口径**：当前 43 题 E2E 是单 trial（261218 审查已列为缺口）；用现有 `trials`（1–5）与 `pass_all_trials_rate` 跑 3 trials，报告与 UI 标注 n、k，固定口径不混报 pass@1 与 pass^k。
3. **P1 — 交互式多轮与反事实归因**：在现有 `multi_turn` 与长上下文题上补「改主意 / 指代 / 注入」脚本与模拟群成员；失败样本做「关某层记忆 / 给正确证据 / 完整流程」对照，定位是检索、上下文组装还是策略问题；裁判由人工小样本抽检校准。
4. **P2 — 出题原子化与自动校验**：借鉴组合式任务生成器，把参考答案拆成原子事实点并自动检查「给出全部事实点能否通过」；检索评测已具备（`task=retrieval` + Recall/nDCG 等），将来引入多步工具调用编排时再接 τ² 的动作匹配/终态断言；知识库 + 分层记忆场景可参考 τ-Knowledge 的「检索 + 政策 + 终态」口径。

> 不直接移植：双控工具环境、语音全双工、banking_knowledge 域本身——当前产品无多步工具调用编排 / 语音；但 τ-Knowledge 的「非结构化知识检索 + 政策 + 终态」与我们的知识库 + 分层记忆场景部分同构，可作方法参考。

## 9. 关键数字速查

| 项 | 数字 |
|---|---|
| 论文 | arXiv:2506.07982，2025-06-09，Sierra + 多伦多大学 |
| 领域与任务 | retail 115 / airline 50 / telecom 114（抽样自 2,285） |
| telecom 工具 | agent 6 写 7 读；user 15 写 15 读 |
| 原子子任务组 | 15 组；3 意图动作均值 2.31 / 4.31 / 6.00 |
| 用户模拟器错误率 | telecom 16%（critical 6%）vs retail 40%（12%）/ airline 47%（13%） |
| 论文分数（2025-06） | gpt-4.1 telecom 34% vs retail 74% / airline 56%；claude-3.7-sonnet telecom 49% |
| 双控代价 | No-User → Default：gpt-4.1 −18%，o4-mini −25% pass^1 |
| 实验规模 | 每任务 4 次、temp=0；约 $40/全量单 trial |
| pass^k 估计 | `(1/N) Σ C(c_t,k)/C(n_t,k)` |

## 10. 参考资料

- τ²-bench 论文：<https://arxiv.org/abs/2506.07982>
- τ-bench 论文：<https://arxiv.org/abs/2406.12045>
- τ-Knowledge：<https://arxiv.org/abs/2603.04370>；τ-Voice：<https://arxiv.org/abs/2603.13686>；SABER 任务修复：<https://arxiv.org/abs/2512.07850>
- 官方仓库（README / 评测器源码）：<https://github.com/sierra-research/tau2-bench>（`src/tau2/evaluator/evaluator.py`）
- 官方榜单与家族演进：<https://taubench.com/>
