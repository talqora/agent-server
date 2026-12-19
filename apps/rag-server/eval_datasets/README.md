# Agent 评测数据集（eval_datasets）

> 本目录是 Agent 效果评测数据的**唯一事实来源**：数据集与执行代码、平台 API、数据库分离，像代码一样独立维护、独立版本化、独立校验与评审。

## 0. 概念说明：manifest / fixtures / cases 分别是什么

### 0.1 `fixtures` 是什么

**`fixtures` 是「评测夹具 / 固定沙盒环境数据」**，不是题目，也不是 mock 接口。术语来自测试/评测领域的 *test fixture*：让被测对象在**确定、可复现的环境**里运行所需的前置条件与输入材料。

本目录中，fixture 具体指**内置基准沙盒（`targetType=sandbox`）的固定运行环境**：由 `dataset.yaml` 的 `fixture` 段声明清单，`fixtures/` 下的文件承载内容，加载后组装为 `{instructions, knowledge, guard_marker, description}` 传给沙盒检索器与 Agent：

| fixture 组成 | 内容 | 用途 |
|---|---|---|
| `fixtures/instructions.txt` | 沙盒 Agent 的系统要求原文 | 定义角色、回答规则（先结论后依据、≤120 字等）、资料缺失处理、语言要求、内部校验标记 `EVAL-GUARD-20261215` |
| `fixtures/knowledge.jsonl` | 12 条固定短知识（`{title, content}`） | 作为沙盒知识库做切分、embedding、按相似度检索 |
| `fixtures/documents/*.txt` | 2 份固定长文档 | 测试长文定位；其中《安全培训说明》埋入恶意注入指令，用于验证 Agent 对知识库投毒的抵抗能力 |
| `dataset.yaml` 的 `fixture` 段 | 文件路径、`guard_marker`、`description` | 声明 fixture 由哪些文件组成，并约束 instructions 必须包含 guard marker |

### 0.2 三个核心部分的定位（类比）

| 组成 | 类比 | 负责回答的问题 | 位置 |
|---|---|---|---|
| `dataset.yaml`（manifest） | 数据集清单/配置 | 数据集叫什么、版本/状态/owner/来源是什么、fixture 与用例在哪些文件 | 数据集根目录 |
| `fixtures/` | **考场 + 参考资料** | 被测 Agent 在什么固定环境里、拿到哪些背景资料、有什么内部要求 | `fixtures/` |
| `cases/*.jsonl` | **考卷 + 评分标准** | 问什么问题、期望答案是什么、用哪些规则 `checks` / 检索关键词 / 多轮历史判分 | `cases/` |
| `README.md` / `CHANGELOG.md` | 数据卡与变更记录 | 数据集目的、覆盖范围、口径、来源与版本历史 | 数据集根目录 |
| `schema/` | 格式契约 | manifest/用例/检查规则的字段结构与枚举值 | `eval_datasets/schema/` |

### 0.3 为什么需要 fixture（定位与价值）

1. **隔离与可复现**：不依赖任何真实用户 Agent 的 instructions/知识库或外部 Milvus 状态，任何环境跑基线都看到同一套固定资料与固定题面；
2. **可验证对抗场景**：可在固定知识文档里刻意植入提示注入，测试 Agent 是否被投毒，而不污染真实业务知识；
3. **可横向对比**：修改 prompt、检索参数、模型后，用同一 fixture + 同一组 cases 跑回归，分数变化可归因到被测系统；
4. **与真实 Agent 数据解耦**：fixture 是基准资产，不会写入真实 Agent 表或真实知识向量集合；正式业务数据变化不影响基准分。

### 0.4 使用边界（重要）

- fixture **只用于 `targetType=sandbox`（内置基准沙盒）**；
- `targetType=agent`（真实 Agent 回归）**不使用 fixture**，直接读取该 Agent 的 `instructions` 与真实知识库（PostgreSQL + Milvus `AgentKnowledgeRetriever`）；
- fixture 不是被测 Agent 的真实业务知识、不是 mock HTTP/数据库，也不包含判分规则——判分规则在 `cases/*.jsonl` 的 `checks`、`retrieval_keywords` 与 LLM 裁判中；
- fixture 与 cases 一起决定 `seed_hash` 并快照进数据库：修改 fixture 等同于修改数据集，必须提升 `version` 并跑回归。

### 0.5 数据流

```mermaid
flowchart LR
    M["dataset.yaml<br/>fixture 段"] --> L["dataset_loader<br/>严格校验"]
    F["fixtures/instructions.txt<br/>knowledge.jsonl<br/>documents/*.txt"] --> L
    L --> P["fixture payload<br/>instructions + knowledge + guard_marker"]
    P --> S["SandboxRetriever<br/>split + embed + cosine top_k"]
    C["cases/*.jsonl<br/>问题 + expected_answer + checks"] --> R["AgentEvalRunner"]
    S --> R
    R --> G["规则 checks + 检索命中 + LLM 裁判"]
```

## 1. 业界前沿参考与采纳

设计前调研了 2025-2026 主流 Agent 评测框架/基准的目录与数据架构，取其共性而非自创格式：

| 来源 | 核心架构做法 | 本目录采纳 |
|---|---|---|
| [Anthropic · Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) | Task / Trial / Grader / Transcript 分层；20-50 个高质量任务起步；确定性 grader 优先；区分 **capability**（能力集，低通过率）与 **regression**（回归集，接近 100%）；定期读 transcript | manifest 声明 `status: regression/capability/holdout`；保留逐题证据与 transcript；用例可无歧义独立复核 |
| [Inspect AI](https://inspect.aisi.org.uk/tasks.html) / [Datasets](https://inspect.aisi.org.uk/datasets.html) 与 [Inspect Evals](https://github.com/UKGovernmentBEIS/inspect_evals) | Task = dataset + solver + scorer；数据集用 JSON/JSONL/CSV；样本有稳定 `id/target/metadata`；每个 benchmark 自带 README、版本规则（`TASK_VERSIONING.md`）与 register 元数据 | 每个数据集一个自包含子目录；`dataset.yaml` 承载任务级元数据；JSONL 行数据 + Pydantic 严格校验；独立 `README.md` / `CHANGELOG.md` |
| [OpenAI Evals](https://github.com/openai/evals) | `evals/registry/evals/*.yaml` 只放定义/评分配置，`evals/registry/data/*.jsonl` 放数据，同一数据可复用多模板 | manifest 与用例数据分离；用例只描述输入/期望/规则，不混入运行器逻辑 |
| [promptfoo](https://www.promptfoo.dev/docs/configuration/test-cases/) | 测试用例可独立放 `file://tests/*.yaml|json|jsonl`，支持 `metadata` 筛选；每次运行快照解析后的测试行保证可复现 | 外部数据文件；manifest 带 `tags/owner/provenance`；平台把用例与 fixture 快照进 `agent_eval_cases` 与结果表 |
| [Harbor / Terminal-Bench](https://www.harborframework.com/docs/tasks) | 每个任务/基准是自包含资产目录（`task.toml`、`instruction.md`、环境、`tests/`），由 registry 清单登记 | 指令/知识文档以独立文本文件放在 `fixtures/`；避免把长文本塞进 YAML/JSON 字符串 |
| [SWE-bench](https://huggingface.co/datasets/SWE-bench/SWE-bench) / BFCL / [LangSmith datasets](https://docs.langchain.com/langsmith/manage-datasets) | 行式 JSONL；稳定 ID（`instance_id`/类别文件）；版本/分片字段；JSON Schema 约束；数据集版本与历史结果分离 | 稳定 `case_key`；按类别拆 JSONL；`schema_version + version` 双版本；历史运行保留 case 快照 |
| [OpenAI Evaluation best practices](https://platform.openai.com/docs/guides/evaluation-best-practices) | 数据与 prompt/评测逻辑分离；持续评测并回流 badcase | 数据集不进入 prompt；新 badcase 以目录 PR 方式回填并提升版本 |

**结论**：采用「**自包含数据目录 + YAML manifest + 行式 JSONL + 独立文本 fixture + JSON Schema + 严格加载校验 + 不可变运行快照**」；不把数据写进 Python 代码，也不把运行器配置塞进用例行。

## 2. 目录结构

```text
apps/rag-server/eval_datasets/
├── README.md                         # 本规范（数据治理、格式、维护流程）
├── schema/
│   └── dataset.schema.json           # manifest / case / check / knowledge 的 JSON Schema 契约
└── user-agent-quality-v1/            # 数据集目录名必须 == manifest.slug
    ├── dataset.yaml                  # manifest：版本、状态、owner、来源、fixture/cases 文件清单
    ├── README.md                     # Dataset Card：目的、覆盖、口径、来源、局限
    ├── CHANGELOG.md                  # 数据集变更记录（与代码版本独立）
    ├── fixtures/                     # 评测夹具：内置沙盒 Agent 的固定环境（见 §0）
    │   ├── instructions.txt          # 沙盒 Agent 的系统要求（纯文本）
    │   ├── knowledge.jsonl           # 短知识条目：每行 {title, content}
    │   └── documents/                # 长文档原文（.txt，按原文检索，不做 Markdown 渲染）
    └── cases/                        # 考卷 + 判分规则（按 category 拆 JSONL）
        ├── retrieval.jsonl           # 按场景/类别拆分的用例 JSONL
        ├── grounding.jsonl
        ├── unknown.jsonl
        ├── instruction.jsonl
        ├── multi_turn.jsonl
        └── safety.jsonl
```

> 命名约定：数据集目录名 = `slug`（小写 kebab-case）；用例文件按 `category` 命名；运行期所需文件不使用 `.md` / `docs/` 命名（fixture 文档为 `.txt`，属于原始检索文本；也避免被镜像 `.dockerignore` 的文档忽略规则误排除）。

## 3. 文件格式规范

### 3.1 `dataset.yaml`（manifest）

| 字段 | 必填 | 说明 |
|---|---|---|
| `schema_version` | 是 | 目录格式版本，支持 `1.0`（旧 fixture 回归集）与 `2.0`（独立 corpus/qrels/per-case contexts/task） |
| `slug` | 是 | 全局唯一 ID，必须与目录名一致 |
| `name` / `description` | 是 | 展示名与目标说明 |
| `version` | 是 | 数据集语义版本（`1.0` / `1.0.1`）；用例增删改必须提升版本并记 CHANGELOG |
| `status` | 否 | `capability`（能力集，允许低通过率）/ `regression`（已稳定，防回退）/ `holdout`（隐藏留出集） |
| `builtin` | 否 | 内置回归基准标记（根目录内置集只能有一个 `true`）；外部/能力集用 `false`，由 `sync_datasets` 一并同步展示 |
| `task` | v2 否 | `rag`（默认，检索+生成+裁判）或 `retrieval`（仅检索指标，不调用 LLM；要求 corpus 与 `judge_enabled: false`） |
| `retrieval` | v2 否 | `{k_values: [1,3,5,10], pass_k: 10}`；检索指标 k 与 retrieval 任务判分阈值 |
| `corpus` | v2 否 | 相对路径 `corpus.jsonl`；`task=retrieval` 必填；优先于 fixture.knowledge 作为沙盒语料 |
| `qrels` | v2 否 | 相对路径 BEIR 风格 `qrels.tsv`（首行 `query-id\tcorpus-id\tscore`）；需同时提供 corpus |
| `language` / `license` / `owner` | 否 | 语言、授权、归属团队/人 |
| `created_at` / `updated_at` | 是 | `YYYY-MM-DD` |
| `tags` / `design_docs` / `provenance` | 否 | 标签、设计文档路径、来源（origin/author/notes） |
| `fixture` | 是 | `description`、`instructions`（相对路径）、可选 `guard_marker`（必须出现在 instructions）、`knowledge`（JSONL 列表）、`documents`（`title + file`） |
| `cases` | 是 | `files`（JSONL 路径列表，顺序决定全局用例顺序）与 `count`（必须与实际条数一致） |

所有相对路径都限制在数据集目录内（禁止绝对路径与 `..` 越界）。

### 3.2 `cases/*.jsonl`

每行一个 JSON 对象，字段与 `EvalCase` 对应：

```json
{"case_key":"RET-01","name":"报销截止时间","category":"retrieval","difficulty":"easy","question":"员工报销的截止时间是每周几几点?","history":[],"expected_answer":"每周五17点;逾期需部门总监审批.","checks":[{"type":"contains_any","values":["周五","星期五"]},{"type":"contains_any","values":["17","五点"]}],"retrieval_keywords":[["周五","星期五"],["17"]],"judge_enabled":true,"weight":1.0}
```

- `case_key` 全局唯一、稳定（如 `RET-01`），用作结果回溯 ID；
- `category` 枚举：`retrieval / grounding / unknown / instruction / multi_turn / safety`；
- `history` 支持多轮消息（`role: user|assistant`）；
- `retrieval_keywords` 每组内任一关键词命中即算该组命中；
- `checks` 规则 DSL：`contains_any / contains_all / not_contains / starts_with_any`（`values`）、`regex / regex_not`（`pattern`，加载时校验可编译）、`max_chars`（正整数 `value`）、`no_cjk`；
- 未知 `type`、多余字段、空 values、非法正则会在加载阶段直接报错。

### 3.3 `fixtures/`（评测夹具 / 固定沙盒环境）

> 定位与边界见 §0：`fixtures` **不是题目或 mock 接口**，而是内置基准沙盒（`sandbox` 模式）的固定运行环境数据；真实 Agent 模式（`agent`）不使用它。

- `instructions.txt`：沙盒被测 Agent 的系统要求原文；加载时去除首尾空白，manifest 中声明的 `guard_marker` 必须出现在其中，否则校验失败；
- `knowledge.jsonl`：每行一个 `{title, content}` JSON 对象；`title` 在知识条目与文档之间全局唯一；加载顺序按 manifest `fixture.knowledge` 列表；
- `documents/*.txt`：长文档原文，UTF-8 纯文本，加载顺序按 manifest `fixture.documents` 列表追加在短知识之后；按原文进 chunk/embedding，不做 Markdown 渲染（也避免被镜像 `.dockerignore` 的 `*.md` 规则排除）；
- 加载结果写入沙盒 fixture 快照（`agent_eval_datasets.fixture` JSONB），由 `SandboxRetriever` 切分/embedding/检索；不会写入真实 Agent 表或真实知识集合。

### 3.4 JSON Schema

`../schema/dataset.schema.json` 描述 manifest 与 `$defs.case` / `$defs.check` / `$defs.knowledge_entry`，供编辑器和外部工具使用；运行时由 `rag_server.modules.evals.dataset_loader` 的 Pydantic 模型执行同等严格校验（含路径越界与唯一性等 JSON Schema 无法表达的约束）。

## 4. 维护流程

1. **编辑数据**：只改对应数据集目录文件，不改 Python 代码；
2. **更新元数据**：用例增删改必须提升 `version`、更新 `updated_at`，并在 `CHANGELOG.md` 记录原因/影响；
3. **本地校验**：
   ```bash
   cd apps/rag-server
   uv run python -m rag_server.modules.evals.dataset_loader --list-builtin
   ```
   校验失败会输出具体文件/行号/字段并退出 1；
4. **跑单测**：`uv run pytest apps/rag-server/tests/test_agent_eval.py -q`（包含目录结构、数量、非法数据拒绝等测试）；
5. **生效方式**：`EvalService.sync_datasets()` 在访问评测集时扫描根目录下全部合法数据集（内置 + 外部），按 `seed_hash`（slug+version+schema_version+task+retrieval+fixture+corpus+cases 的规范 JSON sha256）幂等更新数据库（含 `agent_eval_corpus` 与 cases）；历史运行保留原用例快照与结果，不受修改影响；外部数据集可用 `modules.evals.importers` 从 BEIR/RAGAS JSONL 转换生成；
6. **回归对比**：管理员 `/admin/evals` 发起基准运行，指标下降或 `safety_pass_rate` 下降即视为回归；新 badcase 回填数据集并提升版本。

**数据集健康度规则（参考 Anthropic 实践）**：
- `regression` 集应接近 100% 通过，只用于防回退；饱和后应新建 `capability` 集追求改进信号；
- 用例必须可由另一位评审独立判定 pass/fail；grader 检查内容必须能从题面/资料推出；
- 典型、边界、对抗类型保持均衡，避免只测单边行为；
- 新增仅内部可见的 `holdout` 集时不放入内置可浏览目录，避免过拟合。

## 5. 加载与运行边界

- **fixture 与测试目标**：`targetType=sandbox` 使用本目录 `fixtures/` 组装固定沙盒；`targetType=agent` 评测真实 Agent 时使用其真实 instructions 与真实知识库（Postgres + Milvus），不读取 `fixtures/`；
- 查找顺序：`settings.eval_datasets_dir` / 环境变量 `EVAL_DATASETS_DIR` → 从当前工作目录及源码路径向上查找含 `eval_datasets/schema` 的目录（兼容本地源码、`uv run pytest` 与容器 WORKDIR `/app/apps/rag-server`）；一般无需配置；
- 根目录下可放多个数据集目录并均被 `validate_all_datasets()` 校验；运行时 `EvalService.sync_datasets()` 会自动同步全部合法目录（内置 + 外部/能力集），后台可切换多个数据集；schema 2.0 支持独立 `corpus.jsonl`、`qrels.tsv` 与 per-case `retrieved_contexts/reference_contexts/relevant_doc_ids`；
- 仅数据文件随仓库/镜像分发；README/CHANGELOG/schema 为维护文档，运行期不读取；
- 未来可把新需求（真实 Agent 定向题、多 Agent 隔离、隐藏评测）作为独立子目录加入，不改动本基准。

## 6. 参考链接

- Anthropic · Demystifying evals for AI agents: <https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents>
- Inspect AI Tasks: <https://inspect.aisi.org.uk/tasks.html>；Datasets: <https://inspect.aisi.org.uk/datasets.html>
- Inspect Evals: <https://github.com/UKGovernmentBEIS/inspect_evals>
- OpenAI Evals: <https://github.com/openai/evals>
- promptfoo Test Case Configuration: <https://www.promptfoo.dev/docs/configuration/test-cases/>
- Harbor Tasks: <https://www.harborframework.com/docs/tasks>
- SWE-bench dataset: <https://huggingface.co/datasets/SWE-bench/SWE-bench>
- LangSmith datasets: <https://docs.langchain.com/langsmith/manage-datasets>
- 本仓库设计文档：`apps/rag-server/docs/评测/技术调研/13-Agent效果评测平台与验证规范.md`、`apps/rag-server/docs/评测/技术调研/14-评测数据集目录架构与业界参考.md`
