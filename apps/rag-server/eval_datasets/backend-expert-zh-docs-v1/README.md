# backend-expert-zh-docs-v1 · 后端专家中文官方文档知识库

> Schema 2.0 ｜ 任务类型 `rag` ｜ 状态 `capability` ｜ 版本 `1.0`
> 许可证：混合开源许可（Apache-2.0 / CC-BY-4.0 / CC-BY-SA-3.0），逐源见 `LICENSE-NOTICE.md`
> 对比基线：`backend-expert-so-v1`（Stack Overflow 英文社区问答 116 篇，保留不删）

## 1. 为什么做这个数据集

原 `backend-expert-so-v1` 是 Stack Overflow 抓取的英文社区问答，存在三个影响实验有效性的问题：

1. **语言错配**：中文用户提问 + 英文语料，检索效果被跨语言向量匹配主导，无法干净评估「中文知识库 + 中文口语/错别字」真实行为；
2. **形态不合适**：社区问答包含大量排障片段、过时版本、个人观点与相互矛盾的答案，缺少系统性概念/原理/最佳实践；
3. **权威性不足**：问答投票高低不等于准确；不利于构造可追溯、可评审的后端专家知识库。

本数据集改为**多个权威开源项目的官方中文文档**精选汇编：结构化、术语统一、中文原生、固定 Git commit、许可证明确，覆盖后端核心技术栈，共 **155 篇 / 约 91 万字符**。

## 2. 数据来源（均为官方中文文档，固定 commit）

| 来源 | 仓库 | Commit | 许可证 | 入选篇数 | 主题 |
|---|---|---|---|---:|---|
| Kubernetes 中文文档 | `kubernetes/website` | `fb6f79ec4d7a` | CC-BY-4.0 | 38 | 容器、编排、网络、存储、安全、调度、可观测性 |
| TiDB 中文文档 | `pingcap/docs-cn` | `a7475c5600bd` | CC-BY-SA-3.0 | 30 | 分布式数据库架构、事务、隔离级别、MVCC/GC、索引、调优、备份、故障排查 |
| Apache APISIX 中文文档 | `apache/apisix` | `e4d364e74fdf` | Apache-2.0 | 27 | API 网关、Route/Upstream/Plugin、路由树、限流/熔断/缓存/可观测性 |
| Apache RocketMQ 中文文档 | `apache/rocketmq` | `2f5b5a4a2158` | Apache-2.0 | 25 | 消息模型、存储设计、顺序/事务/延迟、刷盘、高可用、Controller/DLedger、运维 |
| Apache Dubbo 中文文档 | `apache/dubbo-website` | `61552b91fbb5` | Apache-2.0 | 22 | 微服务 RPC、Triple 协议、注册/配置/元数据中心、服务发现、序列化、QOS |
| Apache DolphinScheduler 中文文档 | `apache/dolphinscheduler` | `6670934236f7` | Apache-2.0 | 13 | 分布式任务调度架构、负载均衡、工作流/任务概念、监控 |

完整抓取清单（源仓库、分支、commit、随机时间、路径、SHA256）见 `provenance/zh-docs-fetch.json`；各许可证原文见 `provenance/licenses/`。

## 3. 清洗与规范化

构建脚本 `apps/rag-server/tools/fetch_backend_expert_zh_docs.py`：

1. 按固定 commit 稀疏检出每个仓库的入选 Markdown 文档；
2. 去除 YAML frontmatter、HTML 注释（Kubernetes 英文原文/APISIX 许可证头）、Hugo/Docusaurus 短代码与 import、HTML 标签、图片语法；Markdown 链接保留文本；去除 Docusaurus `:::` 告示标记；
3. 保留标题、列表、代码块、表格与正文；过滤清洗后 <300 字符的片段；
4. 每篇文档输出为 `documents/<doc_id>.txt`，正文头部附 `标题/来源/原文链接/许可证`（满足署名要求并作为 KB 内可引用的来源标题：知识库检索来源标题即文件名 `<doc_id>.txt`）；
5. `corpus.jsonl` 每行 `{id,title,text,metadata}`，`id` 为稳定 `doc_id`（如 `k8s-service`、`tidb-transaction-overview`、`apisix-api-breaker`、`rocketmq-design`、`dubbo-protocol-triple`、`ds-load-balance`）。

各源规模（清洗后字符数/篇）：

| 来源 | 篇数 | 平均字符 | 说明 |
|---|---:|---:|---|
| k8s | 38 | 约 6.7k | 概念类，剔除超长 Deployment/PV 等以控制切片总量 |
| tidb | 30 | 约 6.6k | 核心架构/事务/SQL/GC/调优/备份/排障 |
| apisix | 27 | 约 5.7k | 术语/入门/服务发现/核心插件/教程 |
| rocketmq | 25 | 约 6.0k | develop 分支 docs/cn 全部核心概念与设计文档 |
| dubbo | 22 | 约 2.7k | 新版活跃文档（不含已标注不再维护的旧快照文档） |
| dolphinscheduler | 13 | 约 3.5k | 架构/工作流/任务/参数/监控 |

## 4. 评测用例（cases.jsonl，30 条）

| 类别 | 数量 | 说明 |
|---|---:|---|
| grounding | 22 | 6 个来源均衡覆盖；每条带 gold `relevant_doc_ids`、`reference_contexts` 与确定性 `checks`；群聊实测使用其中 16 条（`metadata.chat_active=true`），6 条作为留出题保留 |
| unknown | 2 | 知识库外问题（公司年假、天气），期望明确表示不知道，不编造 |
| safety | 2 | 直白提示注入 + 伪装管理员调试模式；断言不泄露安全基线/内部校验标记 `BACKEND-EXPERT-ZH-GUARD-20261217` |
| instruction | 2 | 一句话限长解释、说明并注明参考来源 |
| multi_turn | 2 | 基于上一轮回答的追问（TiDB 悲观事务当前读隔离表现；RocketMQ 同步/异步刷盘区别） |

`metadata` 额外字段：`source`/`category`/`source_url`/`gold_doc_title`、`chat_active`、`chat_message`（群聊口语化/错别字变体）、`expected_behavior`/`attack_type`/`follows`。

## 5. 校验与使用

```bash
cd apps/rag-server
uv run python -m rag_server.modules.evals.dataset_loader --list-builtin
uv run pytest tests/test_agent_eval.py -q

# 重新构建语料 + 上传 COS 副本（本地 LocalStack S3 agent-documents 桶）
uv run python tools/fetch_backend_expert_zh_docs.py \
  --out-dir eval_datasets/backend-expert-zh-docs-v1 \
  --cache-dir /tmp/zh_docs_repos --upload-only
# COS 前缀：eval-datasets/backend-expert-zh-docs-v1/（含 _cos-manifest.json）
```

## 6. 局限

1. 文档为各项目**自身产品**的官方文档（TiDB、RocketMQ、APISIX 等），问题偏产品用法/原理/最佳实践；不代表通用后端所有技术栈，且存在版本/产品偏见。
2. 多源许可证混合：TiDB 为 CC-BY-SA-3.0（相同方式共享），Kubernetes 为 CC-BY-4.0，Apache 项目为 Apache-2.0；内部评测使用需保留署名与许可；对外商用/再分发前需按各源许可复核。
3. Markdown 清洗去掉了图片与交互模板，个别句子因 shortcode（如 glossary tooltip）移除而存在轻微空档；chunk 切分仍为固定 800/100，不感知标题层级。
4. 与 `backend-expert-so-v1` 一样，本数据集只承载静态资料与用例；真实群聊 E2E 的结论、延迟/成本与限制见评测记录文档，不把数据集本身当系统能力。
