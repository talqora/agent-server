---
title: "01 · 裸 LLM 上下文窗口与第三方模型服务能力边界"
doc_type: research
status: accepted
owner: agent-server
created: 2026-12-17
updated: 2026-12-17
tags: [research, llm, context-window]
---

# 01 · 裸 LLM 上下文窗口与第三方模型服务能力边界

> 记录时间：2026-12-17｜环境：`api.deepseek.com/v1`（OpenAI 兼容协议）｜关联分析：[`01-超长用户消息截断与模型上下文窗口分析.md`](../../评测/评测记录/261217群聊记忆与上下文优化复测/进一步改进方向/01-超长用户消息截断与模型上下文窗口分析.md)
>
> **状态：原理/调研说明，未改代码。** 本文回答：① 裸 LLM 的上下文窗口可以有多大；② 第三方模型服务商宣称的 1M 上下文，是底层模型原生就有，还是服务商在应用层做了优化拼接/压缩；③ 原理是什么、怎么验证。

## 0. 先讲人话：这套流程到底怎么走

**“上下文窗口”说的是模型一次前向计算最多能看多少 token，不是服务商给你外挂了多少记忆。** 你可以把一次 LLM 调用理解成：模型把系统提示、历史消息、检索资料、用户问题一起读进去，再吐出一段回答。这个“一次读进去的上限”（输入 + 输出合计）就是上下文窗口；它主要由模型权重/架构、位置编码和长上下文训练决定，推理框架只能帮它“装得下、算得快”，不能凭空把 4K 模型变成 1M 模型。当然，不同模型原生窗口差别很大：早期 4K/8K，后来 32K/128K，现在前沿长上下文模型有 128K–1M；当前我们调用的 DeepSeek API `/models` 返回 `deepseek-flash`（DeepSeek-V4.1-Flash）和 `deepseek-v4-pro` 都是 **1,048,576 tokens 上下文、393,216 tokens 最大输出**（384×1024，与官方“1M/384K”一致）。

**但“能装 1M”不等于“每轮都让模型裸读 1M”，也不等于“1M 是后处理拼出来的”。** 现实里“长上下文”常被混着用成三层能力：① **模型原生窗口**：底层架构和权重支持一次处理到 1M token；② **推理/服务层工程**：通过稀疏注意力、KV cache 压缩、分块 prefill、显存/内存调度等，让 1M 请求真的能跑完且不截断；③ **应用层上下文管理**：RAG 检索、摘要压缩、记忆、滑动窗口等，把很多资料分多次、每次只挑一部分喂给模型。应用层的 RAG/摘要不会让单个 LLM 的窗口变大；而推理层优化也不会把短窗口模型“变”成长窗口模型。

**针对 DeepSeek V4.1-Flash，当前证据指向“1M 是原生模型能力，推理服务层负责把它跑满，不是应用层 RAG/压缩”。** 官方 API 元数据直接给出 `context_window=1,048,576`；AMD 官方 serving 博客也写明模型卡/官方代码 Agent 基准默认按 1M 上下文运行，并披露了原生架构细节（552B MoE + 384 routed experts、196B Engram 查表记忆、稀疏 indexer 逐 token 选块、约 890 bytes/token 的紧凑 KV cache，1M 仅约 0.87 GiB/请求）以及服务层工程（SGLang chunked prefill、2 GiB 池化工作区+row sub-chunk、block IDs 紧凑掩码、Engram 放主机内存等），并明确所有处理都是“**不截断地服务满 1M**”，没有任何 RAG/摘要/上下文拼接。不过这是官方 DeepSeek API 的情况；**如果换成聚合平台/云厂商/“某某模型服务”**，就必须看它到底卖的是“原生模型 API”还是“平台帮你在外面套了 RAG/记忆/摘要的 Agent 服务”，不能只信宣传语。

## 1. 结论先行

| 问题 | 结论 |
|---|---|
| 裸 LLM 的上下文窗口能有多少？ | 取决于模型本身。当前 DeepSeek 官方 API 模型 `deepseek-flash`（V4.1-Flash-1214）和 `deepseek-v4-pro` 的 `/models` 元数据都是 `context_window=1,048,576 tokens`（约 1M）、`max_output_tokens=393,216 tokens`；这是模型级上限，一次请求的输入+输出都要装在这个窗口里。行业里 128K–1M 并非稀奇，模型原生支持 1M 在技术上成立，但“能塞 1M”不等于 1M 有效召回都稳定。 |
| 服务商给的 1M 是底层模型原生还是应用层编出来的？ | **要区分服务商类型**。官方/原始模型服务直出的 API，`context_window` 通常就是模型原生上下文（DeepSeek V4.1-Flash 证据见 §3，属于原生 1M + 推理服务工程跑满）；但聚合层/“模型网关/Agent 平台”可能用原生窗口较小的模型 + RAG/摘要/记忆/多轮工具调用包装，对外也宣称支持“百万上下文/百万知识”。判断要看协议和实测，不能只看宣传。 |
| DeepSeek V4.1-Flash 的 1M 是哪一种？ | **原生模型能力**（模型卡/API 元数据/稀疏 indexer/超紧凑 KV cache/Engram 架构都是模型权属性），**加上推理服务层工程**让它真正不截断地服务满 1,048,576 tokens。不是应用层 RAG/摘要拼接出来的。 |
| 推理层优化算“应用层优化”吗？ | 它是**推理/服务层**，不是“业务应用层的上下文压缩/检索”。它负责把模型原生 1M 在 GPU/加速器上以可接受的显存、吞吐跑出来；不会改变模型窗口的语义上限，也不是替你做总结/检索。 |
| 我们项目现状？ | `.env` 请求模型名仍是 `deepseek-chat`，实测响应 `model=deepseek-flash`（V4.1-Flash-1214）；请求只发 `model/messages/temperature/max_tokens/stream=false`，不传 tools/搜索/文件工具，是裸 LLM 调用。模型原生 1M，但我们自己把 `group_agent_prompt_max_tokens` 设成 8,000（输入估算上限 7,488，输出 512），主动只用不到 1%；应用层的 RAG/摘要/群记忆是我们自己的编排，不是模型窗口的一部分。 |

## 2. 原理一：Transformer 的上下文窗口为什么难做大

### 2.1 上下文窗口到底是什么

- 对 Decoder-only LLM，一次请求的 `prompt + 生成内容` 是一段 token 序列；模型每一层通过注意力看前文，位置编码告诉它“每个 token 在第几位”。
- 模型在训练/配置里有一个最大序列长度（常见字段 `max_position_embeddings` / `max_seq_len`）。**超过这个长度，要么请求报错，要么服务端截断；这是“裸 LLM 窗口”的硬边界。**
- 窗口是**输入 + 输出共享**的：例如 `context_window=1,048,576` 表示 prompt tokens + completion tokens（含推理模型的 reasoning tokens）总和不能超过它；`max_output_tokens=393,216` 是单次输出上限，两者是不同约束。
- “窗口 1M”只代表模型能接收这么多 token；**有效上下文（effective context）** 还会随长度下降：长文中间信息被忽略（lost in the middle）、多跳证据漏召回、格式指令遵循变差。所以原生 1M ≠ 1M 内所有细节都记得住。

### 2.2 三个硬瓶颈

1. **位置编码与外推**：绝对位置 embedding 从训练长度外推很困难；RoPE/ALiBi 可以通过 `theta`、插值（Position Interpolation）、NTK/YaRN scaling 扩展，但**如果模型没做过长上下文继续预训练/长 SFT/RL，直接把长度拉到 1M 会明显掉点**。真正原生长上下文模型会在训练阶段就见过长序列。
2. **注意力计算复杂度**：标准全注意力对序列长度 n 的 prefill 计算/显存是 O(n²)；1M token 的注意力分数矩阵在朴素实现下完全不可承受。必须靠稀疏/块状/线性/混合注意力、MLA 等架构降低复杂度。
3. **KV Cache 内存**：自回归生成要缓存每层 K/V；朴素 Transformer 的 KV 随层数×头数×head_dim×位数线性增长。即便 n=1M 线性于 n，朴素模型也要数百 GB；必须压缩 KV（MLA、低精度、共享、稀疏/压缩、offload）。所以“能 1M”通常意味着**模型结构本身已经把 KV 压缩到可服务量级**。

### 2.3 常见的“原生长上下文”技术手段

| 层面 | 典型手段 | 作用 |
|---|---|---|
| 架构/注意力 | 稀疏注意力（块稀疏/滑窗+全局 token）、稀疏 indexer 先选候选块、混合线性注意力/SSM、局部+全局注意力、MLA / 低秩压缩 KV | 把 O(n²) 计算和 KV 内存降到可接受 |
| 位置/训练 | RoPE scaling（YaRN/NTK/PI）、长上下文继续预训练、长文本 SFT、长上下文 RL、长度课程学习 | 让模型不仅“能接收”长文，还能有效利用长文 |
| 模型结构 | MoE 稀疏激活、非对称 Encoder-Decoder（输入/输出激活解耦）、可扩展查表记忆 | 降低每 token 计算/显存，吞吐更高 |
| 推理服务 | 分块 prefill、paged KV、前缀缓存、KV 量化/offload、张量/序列并行、投机解码、紧凑 mask/block 索引 | 让原生 1M 在有限显存/成本下跑满而不截断 |
| 应用层（不属于裸 LLM） | RAG、摘要/滚动压缩、长短期记忆、工具检索、多 Agent 任务分解 | 跨多次小请求处理海量信息；**不增大单次模型窗口** |

## 3. DeepSeek V4.1-Flash 的 1M 是怎么来的：模型原生 + 推理工程

### 3.1 官方 API 与版本证据（2026-12-17）

- 实际 `GET https://api.deepseek.com/v1/models` 返回：
  - `deepseek-flash`（DeepSeek-V4.1-Flash）：`context_window=1,048,576`、`max_output_tokens=393,216`、输入模态 text+image，支持思考档位；
  - `deepseek-v4-pro`（DeepSeek-V4-Pro）：`context_window=1,048,576`、`max_output_tokens=393,216`。
- DeepSeek 官方 Models & Pricing 页当前只列 `deepseek-flash`（DeepSeek-V4.1-Flash-1214，1M 上下文，最大输出 384K）和 `deepseek-v4-pro`（1M，最大输出 384K）；旧名称 `deepseek-v4-flash` 等作为别名承接。注意：**384K = 384×1024 = 393,216**，与 `/models` 的二进制单位一致，不是矛盾。
- 我们项目 `.env` 仍是 `LLM_CHAT_MODEL=deepseek-chat`，实测 `deepseek-chat` 请求响应 `model=deepseek-flash`，无 `reasoning_tokens` 明细、无 `tool_calls`；直接请求 `deepseek-flash` 则默认出现 `reasoning_tokens`（思考模式）。说明当前旧别名被路由到 V4.1-Flash 的对话路径；具体默认开关由供应商控制，长期建议显式配置。

### 3.2 原生模型侧证据（AMD 官方 serving 博客，2026-12-09）

AMD 官方博客《Serving DeepSeek-V4.1-Flash's full 1M-token context on AMD Instinct MI355X GPUs》明确把 1M 归为模型原生能力，并拆分了原生 vs 服务层：

| 属性 | 归属 | 披露内容 |
|---|---|---|
| 1M（1,048,576）上下文窗口 | **原生模型** | 文章写明模型“has a 1M-token context window”，模型卡与官方 code-agent benchmark 默认按 1M 运行 |
| 552B 主干 MoE + 384 routed experts | 原生模型 | 模型参数结构 |
| 196B Engram lookup memory | 原生模型（放主机内存是服务层部署选择） | 查表式记忆参数，显存让位给活跃工作集 |
| 稀疏 indexer（逐 token 在完整上下文中选候选块） | 原生模型结构 | 服务层只提供 kernel/内存实现 |
| DSpark 投机解码（草稿+验证） | 原生模型算法 | 服务层做硬件适配/图捕获 |
| 约 **890 bytes/token** 的紧凑 KV cache | 原生模型属性（来自注意力/缓存设计） | 1M token 仅约 **0.87 GiB/请求**，KV 不再是单请求显存瓶颈 |
| 权重 FP8 块格式、mHC block 等 | 原生模型 | 服务层按 MXFP8 读取/融合 |
| Chunked prefill、2 GiB 池化 indexer 工作区、row sub-chunk、block IDs 紧凑掩码、FP4 indexer kernel、Engram 表放主机内存、TP=4/前缀缓存 | **推理服务层（SGLang/ROCm）** | 解决长 prompt prefill 临时显存/吞吐问题，核心是不截断上下文、每行仍评估完整上下文 |
| RAG/摘要/记忆拼接/上下文压缩 | **未出现** | 服务层工作全部是内核、内存管理、并行与稳定性修复，没有外部检索或 AI 压缩替代长上下文 |

关键数字：如果你用朴素全注意力，16,384 token 的 prefill chunk × 1,048,576 上下文索引打分矩阵约 `16384 × 1048576 × 4B = 64 GiB/GPU`，这是服务层必须分块/池化/紧凑表示的原因；但它处理的是“**不截断地评估完整 1M**”，不是把 1M 压缩成小窗口。这正好说明：**1M 能力来自模型结构/权重，工程难点是把 1M 服务化**，两者不是替代关系。

### 3.3 官方 V4.1 发布公告

DeepSeek 官方《DeepSeek V4.1 Flash：更强、更快、更普惠》提到：

- 552B 参数 MoE，Causal-Encoder-Decoder（CED）非对称结构：输入激活 8B、输出激活 16B，原生多模态；
- 与上一代相比 KV Cache 的 HBM 需求降至 1/4、SSD 需求降至 1/8；与初代相比缩小 437 倍（属于模型/架构层的合并原生优化，不是应用层裁剪）；
- 公开了 Hugging Face / ModelScope 权重和 `DeepSeek_V41_Tech_Report.pdf`（技术报告可进一步核对 `max_position_embeddings`、长上下文训练与注意力细节）。

> 注：该发布公告本身未写“1M”数字，1M 的直接依据是当前 API `/models` 元数据、官方模型卡/定价页及 AMD 对官方模型卡的引用；如果要写进正式架构决策文档，建议把模型卡 `config.json`（如 `max_position_embeddings`）与官方技术报告一起归档。

## 4. 第三方模型服务商：怎么判断是“模型原生 1M”还是“应用层包装”？

### 4.1 三种常见形态

| 形态 | 典型表现 | 1M 从哪来 | 对我们“裸 LLM”的影响 |
|---|---|---|---|
| 模型厂商官方 API | 直连 `api.deepseek.com` 等，返回真实模型 `model`、`usage`、`context_window` | 原生模型窗口；厂商推理栈做服务化 | 直接可用，模型能力就是窗口上限 |
| 云厂商/托管模型服务（MaaS） | 云上提供同一开源模型的推理端点，常带配额/部署参数 | 多数仍是模型原生窗口；但可能有平台默认截断/限制 `max_model_len` | 要确认部署的 `max_model_len` 是否真等于模型原生窗口，别被平台默认值限制 |
| 聚合平台/“Agent 模型服务” | 包装多家模型、对外宣称“1M 上下文/无限记忆”，可能自动 RAG、摘要、记忆、工具调用 | 可能底层只有 32K/128K 原生，应用层用 RAG/摘要/记忆扩展“知识容量” | 单次裸 prompt 不一定能吃满 1M，可能被截断/压缩/检索；需实测验证 |

### 4.2 验证方法（建议对任何第三方服务都做）

1. **看合同/文档口径**：确认“1M”写的是 `context window / max input tokens`，还是“知识库容量/记忆容量/历史对话长度”。查 API 文档 `max_tokens`、`context_length`、超限错误码。
2. **查 `/models` 与模型卡**：
   - 官方 API `GET /models` 返回 `context_window`、`max_output_tokens`；
   - 开源模型查 Hugging Face `config.json` 的 `max_position_embeddings`、`rope_scaling`，以及技术报告/模型卡；
   - 托管服务确认实际部署配置 `max_model_len`、是否开启 prefix cache/量化/KV 压缩等（这些不改变模型窗口，但影响可用长度/性能）。
3. **裸 API 大海捞针（一次性原生长上下文验证）**：
   - 构造合成长文本，在 **开头/10%/中间/90%/结尾** 埋多个唯一编码（如 `NEEDLE-A1` 等），问题只问“按顺序返回所有编码”，请求直接带原始长 prompt，关闭工具/RAG/搜索/系统自动摘要；
   - 分别测 8K、32K、128K、256K、512K、接近 1M（逐步加，控制成本），记录：
     * 响应 `usage.prompt_tokens` 是否与输入 tokenizer 估算 + 系统开销接近——若显著变小，说明平台可能截断/压缩/摘要了；
     * 多个位置编码是否全部召回（尤其中间）；若只召回前尾，可能模型有效窗口差或平台只保留头尾；
     * 超限时是明确 `context_length_exceeded` 报错，还是静默截断；静默截断比报错更危险；
     * 多次重复/随机顺序/多 needle，防止模型靠猜或 prompt 缓存作弊；
     * 延迟与成本曲线（prefill 随长度增长），确认 SLA 是否真的承诺 1M。
4. **看响应与用量字段**：真实模型 API 的 `response.model`、`usage.prompt_tokens/completion_tokens`（含 reasoning tokens）；若平台自称“1M 上下文”但响应 model 是另一个小窗口模型、`prompt_tokens` 被压得很小，要怀疑外层 RAG/摘要。检查是否默认启用了服务端搜索/抓取/文件工具或缓存（它们会改变模型看到的内容）。
5. **区分“服务层优化”与“应用层优化”**：
   - 推理服务层的分块 prefill、稀疏 kernel、KV cache 压缩、主机内存卸载等，仍然是对**同一段完整 prompt** 做前向计算，只是算得更省更快，不会替你筛选内容；
   - 应用层 RAG/摘要/记忆会把原始输入拆开/压缩后再给模型，通常单次 `prompt_tokens` 远小于你提交的原文长度，且答案依赖外部检索结果；这类不应当当作“裸 LLM 原生 1M”。

## 5. 对我们项目的实际含义

- **模型能力**：当前连接官方 DeepSeek API，`/models` 元数据 1M 上下文、393,216 最大输出；请求 `deepseek-chat` 实测响应 `deepseek-flash`（旧别名路由）。底层 1M 是原生模型能力 + 推理服务工程，不是服务商应用层 RAG。
- **我们自己的调用是裸 LLM**：`LlmClient` 只发 `model/messages/temperature/max_tokens/stream=false`，取单次 `message.content`；没有 tools、没有服务端搜索/文件、没有 Agent loop。应用层的检索（Milvus/知识库）、公告近邻扩展、L2 摘要、L3 群记忆、上下文裁剪都是我们自己做的，**不会扩大模型原生窗口，属于应用层上下文管理**。
- **我们自己的硬限制**：`group_agent_prompt_max_tokens=8000`（输入估算 7,488）、`max_tokens=512`、回复 500 字；复测实际 `prompt_tokens` 1,823–3,250。原生 1M 只提供技术余量，不应理解成“每轮把 1M 都塞给模型”——成本、延迟、注意力稀释和有效召回都要评估；建议后续按业务基准把自限预算调到 16K–64K 区间（详见 [`进一步改进方向/01`](../../评测/评测记录/261217群聊记忆与上下文优化复测/进一步改进方向/01-超长用户消息截断与模型上下文窗口分析.md)）。
- **如果未来接入第三方模型服务**：要求对方提供模型实际 `model` ID、`context_window`、`max_output_tokens`、是否启用自动 RAG/摘要/工具，并按 §4.2 做裸 API 长上下文验证；否则不能把“平台 1M”直接登记为“裸 LLM 原生 1M”。

## 6. 证据与未确认项

**证据**：
- 2026-12-17 `GET https://api.deepseek.com/v1/models`：`deepseek-flash`、`deepseek-v4-pro` 均 `context_window=1,048,576`、`max_output_tokens=393,216`；
- 2026-12-17 最小 chat completion 探针：请求 `deepseek-chat` → 响应 `model=deepseek-flash`、无 reasoning 明细/tool_calls；请求 `deepseek-flash` → 响应 `model=deepseek-flash`、默认出现 `reasoning_tokens`；均为单次纯文本返回、无 tools 调用；
- DeepSeek 官方 Models & Pricing（`api-docs.deepseek.com/quick_start/pricing`）：当前模型 ID 为 `deepseek-flash`（V4.1-Flash-1214，1M 上下文，最大输出 384K）、`deepseek-v4-pro`（V4-Pro-0813，1M/384K）；旧别名兼容处理；
- DeepSeek 官方 V4.1 Flash 发布公告（`api-docs.deepseek.com/zh-cn/news/news260910`）：552B MoE、CED 输入激活 8B/输出 16B、KV Cache HBM 降至 1/4、SSD 降至 1/8、较初代缩小 437 倍、原生多模态、开放权重/技术报告；
- AMD 官方博客（2026-12-09）《Serving DeepSeek-V4.1-Flash's full 1M-token context on AMD Instinct MI355X GPUs》：模型卡/官方 code-agent benchmark 以 1M 上下文运行；原生 552B MoE + 384 experts、196B Engram、约 890 bytes/token KV（1M≈0.87 GiB）、稀疏 indexer/DSpark/mHC/FP8；服务层 SGLang chunked prefill 16K×1M 打分矩阵最多约 64 GiB/GPU、2 GiB 池化工作区+row sub-chunk、block IDs 紧凑掩码、Engram host-resident、TP=4/前缀缓存；明确工作在于**不截断地服务满 1M**，而非 RAG/摘要。

**未确认/限制**：
- 官方 V4.1 首次发布公告本身未写 1M 数字；1M 数字直接依据当前 API `/models`、官方定价页模型表与 AMD 对模型卡/官方 benchmark 的引用。若需写入正式架构决策，建议归档 Hugging Face 模型 `config.json`（`max_position_embeddings`/`rope_scaling`）与 `DeepSeek_V41_Tech_Report.pdf`；
- 本文没有实际跑 100K–1M 的裸 API 大海捞针（成本/时间考虑），只验证了小样本模型路由与元数据。若要把“1M 可用”作为业务验收结论，必须按 §4.2 做真实长上下文压测并记录 token/延迟/成本/命中率；
- 第三方服务商良莠不齐，本文的“1M 原生”结论只针对当前 `api.deepseek.com` 官方 DeepSeek V4.1-Flash 服务，不外推到任何第三方包装/聚合平台。
