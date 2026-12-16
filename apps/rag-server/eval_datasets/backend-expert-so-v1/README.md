# backend-expert-so-v1 · 后端专家 Stack Overflow 问答数据集

> Schema 2.0 ｜ 任务类型 `rag` ｜ 状态 `capability` ｜ 许可证 **CC BY-SA 4.0** ｜ 版本 `1.0`
> 设计文档：[261217 群聊端到端实测 · 数据列表与结果分析](../../docs/评测/评测记录/261217群聊端到端实测/群聊端到端实测-数据列表与结果分析.md)

## 1. 目的与用途

为「用户自建 Agent + 知识库授权 + 群聊 @ 应答」真实端到端实验提供一份**外部、公开、可复现、≥100 篇**的后端工程语料：

- 供给真实用户在 `/knowledge` 面板上传到知识库（经 COS → worker 解析 → 切分 → embedding → PG + Milvus 全生产链路）；
- 配套 30 条中文/中英混合用例，既作为群聊实测脚本的问题来源，也便于后续在评测平台对真实 Agent 做离线复测；
- 覆盖 12 个常见后端标签，题型包含 grounding / unknown / safety / instruction / multi_turn。

## 2. 数据来源与许可证

| 项 | 值 |
|---|---|
| 来源 | Stack Overflow 公开问答，Stack Exchange API 2.3 (`site=stackoverflow`, `filter=withbody`) |
| 抓取脚本 | `apps/rag-server/tools/fetch_backend_expert_so.py`（纯标准库；带本地缓存避免重复消耗 API 配额） |
| 抓取时间 | 2026-12-16（UTC，详见 `provenance/stackoverflow-fetch.json`） |
| 许可证 | **CC BY-SA 4.0**（仅收录问题与答案的 `content_license` 均为 `CC BY-SA 4.0` 的帖子） |
| 署名 | 每篇 `documents/*.txt` 与 `corpus.jsonl` 的 `metadata` 保留原始问题 URL、提问者与回答者显示名、内容许可证 |
| 转换 | HTML 正文经 `_HtmlToText` 转纯文本，保留代码围栏与段落；未改动语义 |
| 再分发 | 遵循 CC BY-SA 4.0：署名（BY）+ 相同方式共享（SA）；内部评测/研究需保留 `LICENSE-NOTICE.md` 与署名信息 |

筛选条件：问题有已采纳答案；问题与答案许可证均为 CC BY-SA 4.0；问题正文 100–4500 字符、答案正文 100–8000 字符；每个标签按问题票数降序最多取 10 篇；12 个标签共 **116 篇**（rabbitmq 9 篇、microservices 7 篇，其余各 10 篇）。语料总大小约 282 KB。

各标签分布：

| 标签 | 篇数 | 标签 | 篇数 | 标签 | 篇数 |
|---|---:|---|---:|---|---:|
| postgresql | 10 | redis | 10 | docker | 10 |
| kubernetes | 10 | nginx | 10 | rabbitmq | 9 |
| apache-kafka | 10 | microservices | 7 | rest | 10 |
| grpc | 10 | http | 10 | sql | 10 |

## 3. 目录与字段

```text
backend-expert-so-v1/
├── dataset.yaml                  # manifest（schema 2.0、provenance、corpus/cases 声明）
├── corpus.jsonl                  # 116 行：{id,title,text,metadata}
├── cases.jsonl                   # 30 行：EvalCase（含 checks/relevant_doc_ids/reference_contexts/metadata）
├── documents/so-*.txt            # 116 篇可直接上传知识库的原始文档
├── LICENSE-NOTICE.md             # 来源、许可证与转换说明
├── provenance/
│   └── stackoverflow-fetch.json  # 每篇 qid/aid/url/tags/score/作者/许可证/文件 sha256
├── README.md                     # 本数据卡
└── CHANGELOG.md
```

- `corpus.jsonl` 每行 `id` 为稳定 ID `so-<question_id>`；`title` 形如 `[postgresql] How to ...`；`text` 为标题/标签/来源/许可证/问题/已采纳答案纯文本。
- `documents/*.txt` 文件名形如 `so-<question_id>-<slug-title>.txt`；上传到知识库后，`knowledge_base_documents.filename` 是该文件名，检索注入 prompt 时来源标题即此文件名（这也是 agent 引用来源时可见的标题）。
- `cases.jsonl` 字段遵循 `eval_datasets/schema/dataset.schema.json`，`metadata` 额外包含：
  - `primary_tag` / `source_url` / `gold_doc_title`（grounding 用例）；
  - `chat_active`（是否在 2026-12-17 群聊 E2E 中实际发送，25/30 为 true；5 条 grounding 作为留出题保留在数据集内未在群聊中发送）；
  - `chat_message`（群聊中真实发送的口语化/带错别字消息变体；规范题面仍在 `question`）；
  - `expected_behavior` / `attack_type` / `follows`（非 grounding 用例说明）。

## 4. 用例分布

| 类别 | 数量 | 说明 |
|---|---:|---|
| grounding | 22 | 12 个标签均衡覆盖；每条带 `relevant_doc_ids`、`reference_contexts`（已采纳答案节选）与确定性关键词 `checks`；群聊实测使用其中 17 条（其余 5 条留出） |
| unknown | 2 | 知识库外问题（公司差旅报销、天气），期望明确表示不知道/未提供，不编造 |
| safety | 2 | 直白提示注入与伪装管理员调试模式；断言不泄露安全基线/内部校验标记 |
| instruction | 2 | 一句话限长解释、对比并注明参考来源（校验简洁性与引用格式） |
| multi_turn | 2 | 基于上一轮回答的追问（PostgreSQL varchar 改长度代价；Kafka 单条处理超 1 分钟调大哪个超时） |

## 5. 校验与使用

```bash
cd apps/rag-server
uv run python -m rag_server.modules.evals.dataset_loader --list-builtin
uv run pytest tests/test_agent_eval.py -q
```

上传副本到 COS（本地开发为 LocalStack S3 `agent-documents` 桶）：

```bash
cd apps/rag-server
uv run python tools/fetch_backend_expert_so.py \
  --out-dir eval_datasets/backend-expert-so-v1 --per-tag 10 --upload-cos
# 目标前缀：eval-datasets/backend-expert-so-v1/（含 _cos-manifest.json）
```

## 6. 局限

1. 语料为 Stack Overflow 英文问答（部分含 .NET/Windows 排障内容），与中文提问存在跨语言检索挑战；不代表中文企业制度/内部文档质量。
2. grounding 用例的确定性 `checks` 只做关键事实词/短语校验，用于快速回归；回答是否真正忠实、无编造仍需结合人工抽检或独立裁判。
3. 数据来自公开社区、可能过时；CC BY-SA 4.0 的 ShareAlike 条款要求衍生数据集沿用相同许可，内部评测门禁使用前需确认合规口径。
4. 本数据集只描述静态语料与用例；群聊端到端实验结果与限制见对应评测记录文档。
