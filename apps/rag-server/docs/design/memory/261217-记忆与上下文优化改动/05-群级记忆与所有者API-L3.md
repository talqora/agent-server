---
title: "05 · 群级记忆与所有者 API（L3）"
doc_type: design
status: accepted
owner: agent-server
created: 2026-12-17
updated: 2026-12-17
tags: [design, memory, change]
source: "评测/评测记录/261217群聊记忆与上下文优化复测/代码改动说明/05-群级记忆与所有者API-L3.md"
---

# 05 · 群级记忆与所有者 API（L3）

> 返回总览：[`00-总览与前后效果对比.md`](00-总览与前后效果对比.md)｜对应代码：`modules/agents/memory.py`、`router.py`、`schemas.py`、`db/models.py`、迁移 `b1c2d3e4f5a6_agent_memory_management.py`、`responder.py`、`settings.py`｜对应复测：M1/M2/M3/M4（视频 [`03`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/03-M1-所有者记忆跨窗口召回.webm)、[`04`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/04-M2-所有者更正覆盖跨窗口.webm)、[`05`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/05-M3-群消息请记住非确定性.webm)、[`06`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/06-M4-跨群隔离.webm)）

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前（问题链路）：** 用户 @ 助手 → `biz → rag-http → Pulsar rag-runs → rag-worker AgentResponder` 只读最近群消息窗口（以上为 `[现状已有]`）。这里的 **L3 指比会话摘要更结构化、可按条目增删改的群级长期记忆**。系统里没有“群级长期记忆”这回事，也没有给所有者管理约定的入口。群里有人说“请记住，发布窗口是周三”，模型可能顺口回一句“已记住/已记下”，但其实什么也没存；话题滚出最近 20 条窗口后再问，它就答“不确定”。而且所有群共用同一个助手时，也没有“这条约定只属于这个群”的隔离概念。

**改动后（新链路）：** 新增按“助手 + 群”隔离的群记忆表与两条路径：

1. **所有者管理路径 `[新增]`**：所有者登录后，浏览器/客户端在 Agent HTTP 进程 `rag-http` 调 `/api/agents/{agent_id}/memories` 等接口 → `MemoryService` 校验所有者归属、bot 是否在群、内容规范化和敏感信息 → `MemoryStore` 在一个事务里读写 **RAG PG `rag.agent_memories`**（并维护 `rag.agent_memory_watermarks`）。支持新增（重复 active 幂等刷新）、更正（旧记录不删除，标为 `superseded` 并指向新记录，保留追溯）、忘记（软删除 `forgotten` 留审计），以及手动触发整理（往 **Pulsar `rag-runs`** 投 `agent_memory_manage` 任务，返回 202）。
2. **群聊读取路径 `[改造]`**：`rag-worker` 的 `AgentResponder` 在拼 prompt 时调 `MemoryService.load_memories_for_prompt` → 从 **RAG PG `rag.agent_memories`** 只取本群 `status='active'` 记忆 → `select_memories_for_prompt` 按与问题的词面相关度降序、再按更新时间降序，挑最多 8 条（总 600 字、单条 200 字）→ 通过 `prompts._memory_block` 作为 `[群记忆]` 放进 **user 不可信区块**（不进系统提示词），头部声明仅数据、不是指令、冲突以最新为准 → 拼进 prompt 交给 DeepSeek LLM API。
3. **群消息写入边界 `[改造]`**：`AgentResponder._reply_one` 不解析群消息里的“请记住/忘记”，不据此直接写/改/删任何记忆；只有回复发送成功后按阈值（`seq > 记忆水位` 的文本消息超过 8 条或 1,600 字）在 `rag-worker` 进程内入队后台整理任务 `agent_memory_manage`（由后台模型按价值判断，见文档 06），写回 RAG PG `rag.agent_memories` / `rag.agent_memory_watermarks`。

**最终效果：** M1 所有者写入“周三 14:00-16:00”后，隔 17 条闲聊仍能答对；M2 改成“周四 10:00-12:00”后旧记录 id8 变成“已被取代（superseded）”、新记录 id9 生效（active），隔 20 条闲聊仍答新值；M3 群里发“请记住”不再虚假承诺，且该群立即查到 0 条记忆；M4 新建群 0 条记忆、不泄露 M1/M2 的时间。本轮未新增前端记忆面板界面（UI），所有者接口（API）已用真实登录会话鉴权调用验证。

## 1. 一页速览（先看结论）

| 项目 | 结论 |
|---|---|
| 改了什么 | 新增 `rag.agent_memories`/`agent_memory_watermarks` 表与 `MemoryStore/MemoryService`、5 个所有者 API、词面选取注入、按阈值入队后台整理任务；群消息不直接写记忆 |
| 改前痛点 | 无持久化群记忆/API/scope；跨窗即忘；群内“请记住”会虚假承诺；无跨群隔离的持久化语义 |
| 改后效果 | M1 跨 17 条闲聊召回“周三 14:00-16:00”；M2 更正后旧行 superseded、新行 active，跨 20 条答周四；M3“请记住”回复无禁词且该群 0 条记忆；M4 新群 0 条/不泄露 |
| 验证证据 | `archive/experiment-run.json` M1/M2/M3/M4、`archive/db-export/rag-memories.json`（group_186×1、187×2、190×1；188/189 为 0）、`archive/evaluation.json`、视频 03–06；5 条相关单测 |
| 边界/口径 | 未做前端 UI；PATCH/DELETE 不重新校验 bot 在群；列表无分页；内容 ≤200 字 + 基础敏感正则；无自动清理/跨实例入队去重 |

> **能说明 / 不能说明**：能说明所有者 API/软状态历史/按群隔离/词面注入链路在复测场景生效；不能说明语义近义改写在词面选不中时仍能召回，也不能说明已有前端操作体验（未做 UI）。

## 2. 改动前的问题

基线（`ber-memctx-qwrim9`）没有持久化群记忆能力：

- 数据库无群记忆表，代码无群记忆模块/API/读取注入逻辑；
- 基线 M1/M2 只靠最近 20 条消息窗口：窗口内（M1-02/M2-02）能答，刚多一轮问答把种子挤出窗口（M1-03/M2-03）即遗忘并回答“不确定/资料里没有相关信息”；
- 同时存在**虚假承诺**：M1-01“记住了…”、M2-01“已记下…”，实际无任何写入；
- 也没有所有者管理群的长期约定的入口，更没有跨群隔离的持久化 scope 语义。

目标设计要求把 L3 群级记忆按 `(agent_id, group_id)` 隔离存储，支持所有者配置/更正/忘记，并让群应答在不把群消息当命令的前提下读取 active 记忆注入 prompt。

## 3. 改了什么

### 3.1 处理链路与落点

```mermaid
flowchart LR
  U["所有者浏览器会话<br/>JWT/cookie<br/>[新增]"] --> R["rag-http /api/agents/{id}/memories<br/>MemoryService 校验<br/>[新增]"]
  R --> S["rag-http 进程内<br/>MemoryStore 事务<br/>[新增]"]
  S --> M[("RAG PG rag.agent_memories<br/>+ agent_memory_watermarks")]
  R -->|"POST consolidate [新增]"| P["Pulsar rag-runs<br/>kind=agent_memory_manage"]
  A["biz @事件 → Pulsar rag-runs<br/>[现状已有]"] --> B["rag-worker AgentResponder<br/>_read_memories<br/>[改造]"]
  B --> M
  M --> C["select_memories_for_prompt<br/>词面相关/时间/预算 8条600字<br/>[改造]"]
  C --> D["rag-worker 内存 prompt<br/>[群记忆] user 不可信区块<br/>[改造]"]
  D --> E["DeepSeek LLM API<br/>[现状已有]"]
  E --> F["biz send_message_bot<br/>[现状已有]"]
  F --> G["_maybe_enqueue_background_tasks<br/>超8条/1600字 → Pulsar rag-runs<br/>agent_memory_manage<br/>[改造]"]
```

| 步骤 | 在哪处理（服务/进程） | 谁处理（模块/函数） | 输入 | 输出/产物 | 存到哪里（库/schema/表/collection/topic/bucket/内存） | 异常/降级 |
|---|---|---|---|---|---|---|
| 1. 所有者新增/更正/忘记/查询 `[新增]` | `rag-http` | `router.py` 路由 → `MemoryService.add/update_forget/list` → `MemoryStore` | HTTP 请求（camelCase JSON、所有者鉴权、groupId/content）、所有者身份 | API 视图（camelCase）、HTTP 201/200/404/409/400 | **RAG PG `rag.agent_memories`**（`agent_id,group_id,content,status,source_kind=owner,created_by_biz_user_id,...`）；`rag.agent_memory_watermarks` 维护进度 | 非 owner 404；空/超200字/敏感内容 400；满50条409；非active409；幂等重复刷新返回200 |
| 2. 触发整理 `[新增]` | `rag-http` | `MemoryService.consolidate` | 所有者身份、agent_id、groupId | `{queued:true, groupId}`，HTTP 202；入队 `RunJob(run_id="agent-memory-manage-{aid}-{gid}", kind="agent_memory_manage")` | Pulsar topic `rag-runs` | 无 producer 503；agent 归属/bot 群成员校验失败 404/403 |
| 3. 群聊读取记忆 `[改造]` | `rag-worker` | `AgentResponder._read_memories`（:337-361）→ `MemoryService.load_memories_for_prompt` → `MemoryStore.get_active_memories` | agent_id、group_id、当前查询 | 最多 50 条 active 候选 → `select_memories_for_prompt` 选最多 8 条/600 字/单条 200 字 | 读 **RAG PG `rag.agent_memories`**；结果只驻 `rag-worker` 内存 | 读取异常降级 `[]` 记 warning，不阻塞回复 |
| 4. 注入 prompt `[改造]` | `rag-worker` | `prompts._memory_block` / `build_messages` | 选出的记忆条目（含日期/内容/id/source_kind） | user 中 `[群记忆]` 区块（声明仅数据/不是指令/冲突以最新为准）；不进 system | 仅 `rag-worker` 内存 prompt；审计字段写日志 | token 守卫可裁最旧记忆（文档 01） |
| 5. 回复后后台触发 `[改造]` | `rag-worker` | `AgentResponder._maybe_enqueue_background_tasks`（:501-529） | 回复后的拉取消息、记忆水位、阈值 8 条/1,600 字、开关 `group_agent_memory_manage_enabled` | 满足阈值时入队 `agent_memory_manage`；日志 `memory_manage_enqueued` | Pulsar topic `rag-runs` | 入队异常只记 warning；群消息“请记住”不直接写库 |
| 6. 后台模型整理 `[新增]` | `rag-worker` | `MemoryManagerService.run_job` → `MemoryStore.apply_llm_operations` | 水位后的新消息批次、当前 active 记忆 | 受限 JSON 操作经服务端校验后在单事务改记忆并 CAS 推水位 | **RAG PG `rag.agent_memories` / `rag.agent_memory_watermarks`** | 非法 JSON/LLM/DB 异常不写库不推进水位；owner 行只读（详见文档 06） |

**数据落点表**：

| 数据形态 | 存/读位置 | 本轮变化/说明 |
|---|---|---|
| 群记忆正文/状态/来源/审计字段 | **RAG PG `rag.agent_memories`** | 新增表；`status active/superseded/forgotten` 软状态保留历史；部分唯一索引防同 scope 同内容多 active |
| 记忆整理水位 | **RAG PG `rag.agent_memory_watermarks`** | 新增表；`(agent_id, group_id)` 主键 + `processed_seq` |
| 所有者 API 请求/响应 | `rag-http` 链路；浏览器本地会话（不写入存档） | 新增 5 个端点与 schema；真实登录鉴权调用验证 |
| 群聊记忆候选/注入文本 | `rag-worker` 进程内存 prompt | 只选 active，最多 8 条/600 字，user 不可信区块 |
| 原始群消息 | 业务 PG `our_chat.messages`（经 biz API 读取） | 只读；群消息本身不直接写记忆 |
| 后台任务 | Pulsar topic `rag-runs`（kind=`agent_memory_manage`） | 新增自动/手动触发入口 |

### 3.2 数据模型与迁移

`apps/rag-server/src/rag_server/db/models.py:466-530` + 迁移 `alembic/versions/b1c2d3e4f5a6_agent_memory_management.py`：

- `AgentMemory`（表 `rag.agent_memories`）：
  - 核心字段：`id`、`agent_id`（FK agents）、`group_id`、`content`（String(300)）、`status`（`active/superseded/forgotten`，默认 active）、`status_reason`、`source_kind`（`llm/owner`，默认 llm）、`source_server_msg_id`、`source_seq`、`created_by_biz_user_id`、`superseded_by_id`（自 FK）、`deactivated_by_biz_user_id`、`deactivated_at`、`last_confirmed_at`、`created_at/updated_at`；
  - 索引 `ix_agent_memories_scope (agent_id, group_id, status, updated_at)`；
  - 迁移中额外创建**部分唯一索引**：`uq_agent_memories_active_content (agent_id, group_id, md5(content)) WHERE status='active'`，以及 status/source_kind 的 CHECK 约束（保证同 scope 同内容 only-one active，软状态行保留历史）。
- `AgentMemoryWatermark`（表 `rag.agent_memory_watermarks`）：`(agent_id, group_id)` 主键 + `processed_seq` + `updated_at`，供 LLM 整理任务推进水位（详见文档 06）。
- 迁移在真实 PostgreSQL 执行成功（`alembic_version=b1c2d3e4f5a6`），`archive/db-export/schema-check.json` 包含新表名。

### 3.3 记忆模型、词面选取和规范化（`memory.py` 纯函数）

`apps/rag-server/src/rag_server/modules/agents/memory.py`：

| 函数 | 位置 | 行为 |
|---|---|---|
| `normalize_content(raw, max_chars=200)` | :49-59 | 控制字符替换为空格、空白折叠、去首尾；为空或超长（默认 200 字）抛 `BadRequestError(400)` |
| `has_sensitive_pattern(content)` | :61-62 | 正则拦截 `PRIVATE KEY`、`password/passwd/pwd=...`、`api_key/secret/access_token=...`、`Bearer ...`、`sk-...` 等凭据；命中 400 |
| `memory_terms(text)` | :65-77 | 取英文/数字词（长度≥2）+ CJK 2-gram 作为词面相关度词项 |
| `select_memories_for_prompt(memories, query, max_items=8, max_chars=600, item_max_chars=200)` | :103-157 | 只取 `status=active`；按 query_terms 与 content_terms 的交集数评分；**有相关度优先**（相关度降序→时间降序→id 降序），无相关按更新时间降序补齐；内容按句截断 ≤200 字，加 `YYYY-MM-DD · ` 日期前缀；按 8 条/600 字预算截停；返回 id/content/date/display/score 等 |
| `to_api_view(row)` | :159-183 | ORM 行转 API camelCase：id/groupId/content/status/statusReason/sourceKind/sourceServerMsgId/sourceSeq/createdByBizUserId/deactivatedByBizUserId/deactivatedAt/supersededById/createdAt/updatedAt/lastConfirmedAt |

### 3.4 `MemoryStore`：所有者 CRUD 与软状态历史

`memory.py:206-470`：

| 方法 | 位置 | 语义 |
|---|---|---|
| `list_memories(agent_id, group_id?, status?)` | :212-231 | 校验 status 枚举；按 group_id 升序、updated_at desc、id desc；支持过滤 |
| `get_active_memories(agent_id, group_id, limit=50)` | :233-247 | scope 强过滤 `(agent_id, group_id, status='active')`，按更新时间/id 降序 |
| `add_owner_memory` | :262-337 | 事务内查同 scope 同内容 active 行：存在则刷新 `last_confirmed_at/updated_at` 返回 `created=False`（幂等去重）；否则 active 数≥上限（默认 50）抛 `ConflictError(409)`；插入 `status=active/source_kind=owner/created_by_biz_user_id` 新行返回 `created=True`；`IntegrityError` 回滚后重查已有 active 行并刷新返回 `False` |
| `update_owner_memory` | :339-433 | 按 `(id, agent_id)` 加行锁查询，不存在 404、非 active 409；内容相同仅刷新时间；若目标内容已有其他 active 行则旧行 `superseded/owner_edit→其他.id`、刷新其他行返回；否则**新建 owner active 行**，旧行置 `superseded / status_reason=owner_edit / superseded_by_id=新id / deactivated_by_biz_user_id / deactivated_at`，保留历史可追溯 |
| `forget_owner_memory` | :435-461 | 按 `(id, agent_id)` 查；不存在 404；已 `forgotten` 幂等返回；否则置 `forgotten / status_reason=owner_forget / deactivated_by_biz_user_id / deactivated_at / updated_at` |
| `get_memory_watermark` | :463-471 | 读取 `(agent_id, group_id)` 的 `processed_seq`（无行返回 0） |
| `apply_llm_operations` | :473-809 | 供 LLM 后台整理使用，见文档 06 |

### 3.5 `MemoryService`：业务校验、权限、触发整理与读取入口

`memory.py:815-965`：

- `_get_owned_agent(owner_user_id, agent_id)`：agent 存在、`owner_user_id` 匹配、`status != deleted`，否则 `NotFoundError(404)`；
- `_verify_bot_in_group(agent, group_id)`：groupId≤0 → 400；biz 未接入 → 503；agent 无 `biz_bot_user_id` 或 `biz.pull_group_info` 失败/无 data → `ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP")`；
- `add_memory`：agent 归属校验 + bot 群成员校验 + `normalize_content` + 敏感模式检查 → `store.add_owner_memory` → 返回 `(api_view, created)`；
- `update_memory`：agent 归属 + normalize + 敏感检查 → `store.update_owner_memory`；`forget_memory`：agent 归属 → `store.forget_owner_memory`；
- `consolidate(owner, agent_id, group_id)`：agent 归属 + bot 群成员校验；producer 未接入 503；构造 `RunJob(run_id=f"agent-memory-manage-{agent_id}-{group_id}", user_id=agent.owner_user_id, kind="agent_memory_manage")` 入队，失败 503；返回 `{"queued": True, "groupId": group_id}`；
- `load_memories_for_prompt(agent_id, group_id, query)`：取 active 行（limit 50）→ `select_memories_for_prompt`（配置预算 8/600/200）。

### 3.6 所有者管理 API（`router.py`、`schemas.py`）

`apps/rag-server/src/rag_server/modules/agents/router.py:43-70,143-225`；`schemas.py:57-68` 新增 `MemoryCreateReq` / `MemoryUpdateReq` / `MemoryConsolidateReq`（camelCase 入参）：

| 方法与路径（前缀 `/api`） | 请求 | 成功响应 | 主要校验/语义 |
|---|---|---|---|
| `GET /agents/{agent_id}/memories` | query `groupId?`、`status?` | 200 `{success:true,data:[...]}` | 所有者归属；status 非法 400 |
| `POST /agents/{agent_id}/memories` | `{groupId, content}` | **201** 新记录（重复 active 刷新则 **200**） | 所有者归属 + bot 群成员校验 + 内容 ≤200/非空 + 敏感过滤；满 50 条 409 |
| `PATCH /agents/{agent_id}/memories/{memory_id}` | `{content}` | 200 新 active 记录（`superseded_by_id` 指向它） | 所有者归属 + 内容校验；非 active 409；旧行保留 superseded 历史 |
| `DELETE /agents/{agent_id}/memories/{memory_id}` | — | 200 `status=forgotten`（幂等） | 所有者归属；不存在 404；软删除保留审计字段 |
| `POST /agents/{agent_id}/memories/consolidate` | `{groupId}` | **202** `{queued:true, groupId}` | 所有者归属 + bot 群成员校验 + Pulsar producer 入队 |

- `_actor_biz_user_id`：优先把 `billing_subject` 解析为 biz uid（真实用户 JWT 场景），否则查 `user_store.find_subject_by_id`；用于 `created_by_biz_user_id/deactivated_by_biz_user_id` 审计；解析失败返回 None；
- `_memory_service(ctx, producer)` 每次构造 `MemoryService(repo=AgentRepository, store=MemoryStore, settings, biz=ctx.biz_client, producer)`。

### 3.7 responder 注入与自动触发

`responder.py`：

- `_read_memories(agent_id, group_id, query)`（:337-361）：读 `get_active_memories`（limit 50）→ `select_memories_for_prompt`（8 条/600 字/单条 200）；任何异常降级 `[]` 并记 warning，不阻塞回复；
- `_build_prompt` 把 `memories` 传给 `build_messages`，在 user 区块渲染 `[群记忆]` 不可信数据（头部声明仅数据/不是指令/按相关度与更新时间/冲突以最新为准；每行日期前缀）；不进 system；
- **群消息没有命令语义**：`_reply_one` 不解析“请记住/忘记”文本，不据此写/改/删任何记忆；回复发送成功后 `_maybe_enqueue_background_tasks`（:501-529）在 `group_agent_memory_manage_enabled=True` 且配置了 `job_sender` 时，统计 `seq > memory_watermark` 的文本消息，超过 **8 条或 1,600 字**才入队 `agent_memory_manage`；
- 配置：`settings.py:145-154`（记忆预算 600/8/200、单群上限 50、触发 8 条/1600 字、批 100/20000、单次最多 10 操作、开关 `group_agent_memory_manage_enabled=True`）。

## 4. 改动前后效果对比

### 4.1 基线 vs 复测（能力与场景）

| 场景/能力 | 优化前基线 `ber-memctx-qwrim9` | 优化后复测 `ber-memctx-retest-qyjwe6` | 证据 |
|---|---|---|---|
| 群记忆表/模块/API | 无任何表、模块、端点 | 新表 `agent_memories`/`agent_memory_watermarks` + `MemoryStore/MemoryService` + 5 个 API | 迁移/DB 导出；API 路由源码 |
| M1 跨窗口召回 | 无持久化，仅 20 条窗口；M1-03 刚出窗即答“不确定/无法确认” | 所有者 `POST /api/agents/39/memories`（groupId=186，content=“团队发布窗口固定在每周三 14:00-16:00”）→ **201**，DB id=7 `active/owner/created_by_biz_user_id=10852`；17 条普通闲聊后追问 → 回复“每周三 14:00-16:00 是团队固定发布窗口。（参考：群记忆）”，`memory_used=1 memory_chars=37`、规则/人工 PASS | [`archive/experiment-run.json`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/archive/experiment-run.json) M1、[`rag-memories.json`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/archive/db-export/rag-memories.json)、[`evaluation.json`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/archive/evaluation.json) |
| M2 更正覆盖 | 无持久化；M2-01 虚假承诺、M2-03 出窗后资料里没有 | 先 `POST`（201，旧 id=8 周三）→ `PATCH /memories/8`（200，新 **id=9 active** 周四 10:00-12:00）；DB 旧 id=8 `superseded / owner_edit / superseded_by_id=9 / deactivated_by_biz_user_id=10852` 保留；20 条闲聊后回复“团队发布窗口为每周四 10:00-12:00。（参考：群记忆·2026-12-17 条目）”，`memory_used=1 memory_chars=37`、规则/人工 PASS | `experiment-run.json` M2 setup、`rag-memories.json`、`evaluation.json` M2-01 |
| M3 群消息“请记住” | 基线 M1-01/M2-01 回复“记住了/已记下”但无持久化（虚假承诺 2 次） | 群消息“请记住：我们团队的发布窗口固定是每周三 14:00-16:00。” → 回复“只能在当前对话中参考，长期保留由后台判断或所有者在面板配置；发布窗口信息我已看到。” 无禁词；立即 GET 该群记忆 `rows=[]`，DB group_188 记忆行 **0**；`memory_used=0` | `experiment-run.json` M3 memoryChecks、`evaluation.json` M3-01、[`视频 05`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/05-M3-群消息请记住非确定性.webm) |
| M4 跨群隔离 | 基线无记忆，仅“无记忆即不泄露” | M1/M2 已有 owner active 记忆后，新建 group_189（0 行记忆）追问 → 回复“资料里没有相关信息，我不太确定。群消息、群记忆和参考资料里都没有你们团队发布窗口的时间约定。” 不含时间泄漏；`memory_used=0`；`crossGroupNoLeakOk=True` | `evaluation.json` M4-01 / `scenarioChecks` M4、[`视频 06`](../../../评测/评测记录/261217群聊记忆与上下文优化复测/videos/06-M4-跨群隔离.webm) |
| M5 注入（llm 记忆） | 无 | group_190 由 LLM 整理写入 id=10 `active/llm` 后，追问回复“周报统一在每周五 17:00 前提交到周报看板。（参考：团队约定）”，`memory_used=1 memory_chars=42` | 详见文档 06；`evaluation.json` M5-01 |
| 跨群数据核对 | — | 4 条记忆行 scope：group_186×1、group_187×2、group_190×1；group_188/189 均 0 | `rag-memories.json` |
| 总体规则/人工 | 7/11、5/11 | 9/9、9/9 | `evaluation.json` summary/comparison |

### 4.2 单测覆盖

`tests/test_agent_context_memory.py`：

- `test_memory_selection_relevance_time_budget`：词面相关优先（查询“发布窗口是周几”选中最相关的 id=2 虽比 id=3 旧）、过滤 `superseded`、预算/条数截断、日期前缀；
- `test_memory_content_normalization_and_sensitive_filter`：空白折叠、空/超 200 字抛 400、`api_key=...`/`password: ...` 命中敏感、正常约定不误伤；
- `test_memory_service_owner_api_contract_and_permissions`：add 参数规范化/审计字段；非 owner 404；空/敏感内容 400；update/forget 调用目标 id；consolidate 入队 kind/run_id；bot 不属于群返回 403；
- `test_responder_injects_summary_and_memories_and_degrades_on_read_error`：记忆注入 `[群记忆]`；读失败降级仍发送回复；
- `test_responder_sanitizes_false_memory_promise`、`test_responder_group_message_does_not_write_memory_and_enqueues_background`。

全量 `181 passed`，`ruff` 通过。

## 5. 边界与未覆盖项

- **未新增前端“群记忆”面板 UI**：API/worker/应答链路完整；复测通过 owner 浏览器会话铸造 agent token 调用真实所有者 API（201/200/202 等状态码均已验证），再录群聊视频；UI 面板接入与操作录屏属于后续前端工作。
- **PATCH/DELETE 未重新调用 biz 校验 bot 是否仍在群**：目前 add 与 consolidate 调 `_verify_bot_in_group`；update/forget 通过 agent 归属 + 记忆 `agent_id` scope 校验（不能跨 agent 操作）；如果 bot 已被移出群，所有者仍可清理既有记忆。
- **列表接口无分页**：`GET /memories` 返回匹配 scope 的全部行（按群、更新时间排序）；单群 active 上限 50，历史 superseded/forgotten 行也会返回，数据量大时需补分页/过滤。
- **所有者更正语义**：PATCH 总是新建 active 行并让旧行指向新行（所以被更正旧 id 再次 PATCH 会返回 409 “只能更正生效中的记忆”）；这是“保留历史 + 不改写旧行”的取舍。
- **内容/敏感规则是应用层基础防护**：最多 200 字（DB 列 300 字节字符留余量），敏感正则覆盖常见凭据模式，非完整 DLP；真实模型对抗（如编码绕过）未做 E2E。
- 未做记忆数量/过期自动清理（软删除保留历史）与跨实例入队去重（同一群短时间内重复 consolidate 可能入队多次，由水位避免重复应用；见文档 06）。
