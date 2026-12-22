---
title: "09 · DeepEval 与 G-Eval:单元级评测框架"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-12
updated: 2026-12-16
tags: [research, evaluation, benchmark]
source: "评测/技术调研/09-DeepEval-G-Eval与单元级评测框架.md"
---

# 09 · DeepEval 与 G-Eval:单元级评测框架

> **一句话定位**:把「评测用例」变成像单元测试一样可以在 CI 里跑的东西——DeepEval 是其中工程化最成熟的开源框架,G-Eval 则是其「LLM 打分 + 自动定标准」指标的理论源头。两者代表评测从「离线研究」走向「工程流水线」的那条线。
> **出处**:DeepEval:Confident AI(2023,开源 Apache-2.0);G-Eval:arXiv:2303.16634(Microsoft)。

## 1. 背景与要解决的问题

基准(RAGAS 这类)解决「评什么、怎么打分」;但工程团队还缺一样东西:**把这些评测变成开发流程的一环**——每次改 prompt、换模型、调参数,都能自动跑一遍「质量回归」,不通过就挡住合并。DeepEval 的定位就是把 LLM 评测包装成 `pytest` 风格的测试:**一条用例 = 输入 + 指标 + 阈值断言**,与代码测试同仓、同 CI。

## 2. 评测什么:指标库与用例形态

DeepEval 内置 30+ 指标,大致四组:

| 组 | 代表指标 | 底层机制 |
|---|---|---|
| RAG 组 | faithfulness、answer relevancy、contextual precision/recall | LLM-as-judge(与 RAGAS 同源思想) |
| 摘要组 | summarization(含 alignment/coverage 子指标) | LLM-as-judge + 结构化解析 |
| 幻觉组 | hallucination(与「事实真相」比对) | LLM-as-judge |
| 对话组 | conversation completeness、tone | LLM-as-judge |
| 自定指标 | 任意 prompt 打分模板 | G-Eval 风格自定义 |

**G-Eval 的理论贡献**:让 LLM 自己生成评测标准(CoT 生成评分细则)再按标准打分,并验证了与人类一致度高于朴素的「给个分」;但后续研究也发现它的**同源偏见**(裁判倾向给自己同系列的输出高分)。DeepEval 的工程贡献:把指标做成可复用的「测试类」,支持并发跑、缓存、报告聚合与阈值断言。

## 3. 怎么测:CI 化的评测流水线

```mermaid
flowchart TD
    A["改代码/prompt/模型配置"] --> B["PR 触发 CI"]
    B --> C["跑评测集(DeepEval 用例)"]
    C --> D{"阈值断言<br/>全部通过?"}
    D -->|"否"| E["CI 失败,阻断合并<br/>(报告定位失败指标)"]
    D -->|"是"| F["合并;报告归档<br/>(分数趋势图)"]
    F --> G["定期全量跑基准集<br/>(非每次 PR)"]
```

关键工程模式:**分层节律**——便宜快速的用例(规则判定、AST、路由命中)每次 PR 跑;贵的用例(全量 LLM 裁判)夜间或每周跑;线上采样评测持续跑。这条「评测节律」设计是 2026 年业界反复强调的实战要点(见总览篇 §4)。

## 4. 业界影响与 2026 状态

- 是「LLM 应用单元测试」这一品类的代表(同类:promptfoo、OpenAI Evals、TruLens、CircleCI 系的 CI-Evals),与 Langfuse/LangSmith 的在线监控形成互补;
- 被批评点与 RAGAS 相同:裁判成本、裁判噪声;另外「阈值拍脑袋」是常见误用——**阈值应由历史基线 + 人工抽检校准,而非一次性设定**;
- 2026 年共识:单元级评测不能替代端到端评测,但它是「改一行敢上线」的前提。

## 5. 优点与局限

**优点**:与 CI 无缝集成,改动即回归;指标可组合、可自定义;失败可定位到具体用例与指标。
**局限**:只有框架,没有评测集——**题目得自己出**(这是所有单元级框架的共同前提,也是最容易被低估的工作量);指标粒度细但视野窄,测不出多步任务的整体成败。

## 6. 对 rag-server 的借鉴

| 我们的模块 | 借鉴点 |
|---|---|
| 开发流程 | 建立「改动 → 评测回归」的纪律:改 `retrieval.py`、改 system prompt、改工具描述,都必须跑对应评测集;CI 门禁(与我们 14-Agent服务开发计划里的 CI 目标衔接) |
| 评测分层 | 三层节律:每次 PR 跑「便宜层」(路由命中、AST 工具调用、事件契约);每日跑「中价层」(RAGAS 四指标 50 题);每周跑「高价层」(agent 端到端任务 + 裁判抽检) |
| 阈值治理 | 阈值不拍脑袋:先跑基线,阈值 = 基线 + 不劣化约束,人工抽检校准 |
| 自定指标 | 我们特有的指标用 G-Eval 风格自建:如「代答风格一致性」(pairwise)、「引用可溯源率」(执行判定)、「注入抵抗」(执行判定) |

**落地优先级**:高(工程载体)。RAGAS/BFCL 提供指标与题目方法论,DeepEval 提供跑它们的水管。
