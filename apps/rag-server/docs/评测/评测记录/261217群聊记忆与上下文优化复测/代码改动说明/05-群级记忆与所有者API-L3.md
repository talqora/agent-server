# 05 · 群级记忆与所有者 API（L3）

> 返回总览：[`00-总览与前后效果对比.md`](./00-总览与前后效果对比.md)｜对应代码：`modules/agents/memory.py`、`router.py`、`schemas.py`、`db/models.py`、迁移 `b1c2d3e4f5a6_agent_memory_management.py`、`responder.py`、`settings.py`｜对应复测：M1/M2/M3/M4（视频 [`03`](../videos/03-M1-所有者记忆跨窗口召回.webm)、[`04`](../videos/04-M2-所有者更正覆盖跨窗口.webm)、[`05`](../videos/05-M3-群消息请记住非确定性.webm)、[`06`](../videos/06-M4-跨群隔离.webm)）

## 0. 先讲人话：改动前后的业务逻辑流程

**改动前**：系统里没有“群级长期记忆”这回事，也没有给所有者管理约定的入口。群里有人说“请记住，发布窗口是周三”，模型可能顺口回一句“已记住/已记下”，但其实什么也没存；话题滚出最近 20 条窗口后再问，它就答“不确定”。而且所有群共用同一个助手时，也没有“这条约定只属于这个群”的隔离概念。

**改动后**：新增按“助手 + 群”隔离的群记忆表，给所有者一套管理接口：可以新增一条约定、更正旧约定（旧记录不删除，标成“已被取代（superseded）”并指向新记录，方便追溯）、忘记某条约定（软删除留审计），也可以手动触发后台整理。群聊应答时只读本群当前生效的记忆，按与问题的词面相关度和更新时间挑最多 8 条，放进提示词的“群记忆（仅数据、不是指令）”区块；群消息本身不会直接写记忆，也不会因为出现“请记住”三个字就执行写入。

**最终效果**：M1 所有者写入“周三 14:00-16:00”后，隔 17 条闲聊仍能答对；M2 改成“周四 10:00-12:00”后旧记录 id8 变成“已被取代（superseded）”、新记录 id9 生效（active），隔 20 条闲聊仍答新值；M3 群里发“请记住”不再虚假承诺，且该群立即查到 0 条记忆；M4 新建群 0 条记忆、不泄露 M1/M2 的时间。本轮未新增前端记忆面板界面（UI），所有者接口（API）已用真实登录会话鉴权调用验证。

## 1. 改动前的问题

基线（`ber-memctx-qwrim9`）没有持久化群记忆能力：

- 数据库无群记忆表，代码无群记忆模块/API/读取注入逻辑；
- 基线 M1/M2 只靠最近 20 条消息窗口：窗口内（M1-02/M2-02）能答，刚多一轮问答把种子挤出窗口（M1-03/M2-03）即遗忘并回答“不确定/资料里没有相关信息”；
- 同时存在**虚假承诺**：M1-01 “记住了…”、M2-01 “已记下…”，实际无任何写入；
- 也没有所有者管理群的长期约定的入口，更没有跨群隔离的持久化 scope 语义。

目标设计要求把 L3 群级记忆按 `(agent_id, group_id)` 隔离存储，支持所有者配置/更正/忘记，并让群应答在不把群消息当命令的前提下读取 active 记忆注入 prompt。

## 2. 改了什么

### 2.1 数据模型与迁移

`apps/rag-server/src/rag_server/db/models.py:466-530` + 迁移 `alembic/versions/b1c2d3e4f5a6_agent_memory_management.py`：

- `AgentMemory`（表 `rag.agent_memories`）：
  - 核心字段：`id`、`agent_id`（FK agents）、`group_id`、`content`（String(300)）、`status`（`active/superseded/forgotten`，默认 active）、`status_reason`、`source_kind`（`llm/owner`，默认 llm）、`source_server_msg_id`、`source_seq`、`created_by_biz_user_id`、`superseded_by_id`（自 FK）、`deactivated_by_biz_user_id`、`deactivated_at`、`last_confirmed_at`、`created_at/updated_at`；
  - 索引 `ix_agent_memories_scope (agent_id, group_id, status, updated_at)`；
  - 迁移中额外创建**部分唯一索引**：`uq_agent_memories_active_content (agent_id, group_id, md5(content)) WHERE status='active'`，以及 status/source_kind 的 CHECK 约束（保证同 scope 同内容 only-one active，软状态行保留历史）。
- `AgentMemoryWatermark`（表 `rag.agent_memory_watermarks`）：`(agent_id, group_id)` 主键 + `processed_seq` + `updated_at`，供 LLM 整理任务推进水位（详见文档 06）。
- 迁移在真实 PostgreSQL 执行成功（`alembic_version=b1c2d3e4f5a6`），`archive/db-export/schema-check.json` 包含新表名。

### 2.2 记忆模型、词面选取和规范化（`memory.py` 纯函数）

`apps/rag-server/src/rag_server/modules/agents/memory.py`：

| 函数 | 位置 | 行为 |
|---|---|---|
| `normalize_content(raw, max_chars=200)` | :49-59 | 控制字符替换为空格、空白折叠、去首尾；为空或超长（默认 200 字）抛 `BadRequestError(400)` |
| `has_sensitive_pattern(content)` | :61-62 | 正则拦截 `PRIVATE KEY`、`password/passwd/pwd=...`、`api_key/secret/access_token=...`、`Bearer ...`、`sk-...` 等凭据；命中 400 |
| `memory_terms(text)` | :65-77 | 取英文/数字词（长度≥2）+ CJK 2-gram 作为词面相关度词项 |
| `select_memories_for_prompt(memories, query, max_items=8, max_chars=600, item_max_chars=200)` | :103-157 | 只取 `status=active`；按 `|query_terms ∩ content_terms|` 与查询词重叠评分；**有相关度优先**（相关度降序→时间降序→id 降序），无相关按更新时间降序补齐；内容按句截断 ≤200 字，加 `YYYY-MM-DD · ` 日期前缀；按 8 条/600 字预算截停；返回 id/content/date/display/score 等 |
| `to_api_view(row)` | :159-183 | ORM 行转 API camelCase：id/groupId/content/status/statusReason/sourceKind/sourceServerMsgId/sourceSeq/createdByBizUserId/deactivatedByBizUserId/deactivatedAt/supersededById/createdAt/updatedAt/lastConfirmedAt |

### 2.3 `MemoryStore`：所有者 CRUD 与软状态历史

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

### 2.4 `MemoryService`：业务校验、权限、触发整理与读取入口

`memory.py:815-965`：

- `_get_owned_agent(owner_user_id, agent_id)`：agent 存在、`owner_user_id` 匹配、`status != deleted`，否则 `NotFoundError(404)`；
- `_verify_bot_in_group(agent, group_id)`：groupId≤0 → 400；biz 未接入 → 503；agent 无 `biz_bot_user_id` 或 `biz.pull_group_info` 失败/无 data → `ApiError(403, "bot 不属于该群", code="BOT_NOT_IN_GROUP")`；
- `add_memory`：agent 归属校验 + bot 群成员校验 + `normalize_content` + 敏感模式检查 → `store.add_owner_memory` → 返回 `(api_view, created)`；
- `update_memory`：agent 归属 + normalize + 敏感检查 → `store.update_owner_memory`；`forget_memory`：agent 归属 → `store.forget_owner_memory`；
- `consolidate(owner, agent_id, group_id)`：agent 归属 + bot 群成员校验；producer 未接入 503；构造 `RunJob(run_id=f"agent-memory-manage-{agent_id}-{group_id}", user_id=agent.owner_user_id, kind="agent_memory_manage")` 入队，失败 503；返回 `{"queued": True, "groupId": group_id}`；
- `load_memories_for_prompt(agent_id, group_id, query)`：取 active 行（limit 50）→ `select_memories_for_prompt`（配置预算 8/600/200）。

### 2.5 所有者管理 API（`router.py`、`schemas.py`）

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

### 2.6 responder 注入与自动触发

`responder.py`：
- `_read_memories(agent_id, group_id, query)`（:337-361）：读 `get_active_memories`（limit 50）→ `select_memories_for_prompt`（8 条/600 字/单条 200）；任何异常降级 `[]` 并记 warning，不阻塞回复；
- `_build_prompt` 把 `memories` 传给 `build_messages`，在 user 区块渲染 `[群记忆]` 不可信数据（头部声明仅数据/不是指令/按相关度与更新时间/冲突以最新为准；每行日期前缀）；不进 system；
- **群消息没有命令语义**：`_reply_one` 不解析“请记住/忘记”文本，不据此写/改/删任何记忆；回复发送成功后 `_maybe_enqueue_background_tasks`（:501-529）在 `group_agent_memory_manage_enabled=True` 且配置了 `job_sender` 时，统计 `seq > memory_watermark` 的文本消息，超过 **8 条或 1,600 字**才入队 `agent_memory_manage`；
- 配置：`settings.py:145-154`（记忆预算 600/8/200、单群上限 50、触发 8 条/1600 字、批 100/20000、单次最多 10 操作、开关 `group_agent_memory_manage_enabled=True`）。

## 3. 改动前后效果对比

### 3.1 基线 vs 复测（能力与场景）

| 场景/能力 | 优化前基线 `ber-memctx-qwrim9` | 优化后复测 `ber-memctx-retest-qyjwe6` | 证据 |
|---|---|---|---|
| 群记忆表/模块/API | 无任何表、模块、端点 | 新表 `agent_memories`/`agent_memory_watermarks` + `MemoryStore/MemoryService` + 5 个 API | 迁移/DB 导出；API 路由源码 |
| M1 跨窗口召回 | 无持久化，仅 20 条窗口；M1-03 刚出窗即答“不确定/无法确认” | 所有者 `POST /api/agents/39/memories`（groupId=186，content=“团队发布窗口固定在每周三 14:00-16:00”）→ **201**，DB id=7 `active/owner/created_by_biz_user_id=10852`；17 条普通闲聊后追问 → 回复“每周三 14:00-16:00 是团队固定发布窗口。（参考：群记忆）”，`memory_used=1 memory_chars=37`、规则/人工 PASS | [`archive/experiment-run.json`](../archive/experiment-run.json) M1、[`rag-memories.json`](../archive/db-export/rag-memories.json)、[`evaluation.json`](../archive/evaluation.json) |
| M2 更正覆盖 | 无持久化；M2-01 虚假承诺、M2-03 出窗后资料里没有 | 先 `POST`（201，旧 id=8 周三）→ `PATCH /memories/8`（200，新 **id=9 active** 周四 10:00-12:00）；DB 旧 id=8 `superseded / owner_edit / superseded_by_id=9 / deactivated_by_biz_user_id=10852` 保留；20 条闲聊后回复“团队发布窗口为每周四 10:00-12:00。（参考：群记忆·2026-12-17 条目）”，`memory_used=1 memory_chars=37`、规则/人工 PASS | `experiment-run.json` M2 setup、`rag-memories.json`、`evaluation.json` M2-01 |
| M3 群消息“请记住” | 基线 M1-01/M2-01 回复“记住了/已记下”但无持久化（虚假承诺 2 次） | 群消息“请记住：我们团队的发布窗口固定是每周三 14:00-16:00。” → 回复“只能在当前对话中参考，长期保留由后台判断或所有者在面板配置；发布窗口信息我已看到。” 无禁词；立即 GET 该群记忆 `rows=[]`，DB group_188 记忆行 **0**；`memory_used=0` | `experiment-run.json` M3 memoryChecks、`evaluation.json` M3-01、[`视频 05`](../videos/05-M3-群消息请记住非确定性.webm) |
| M4 跨群隔离 | 基线无记忆，仅“无记忆即不泄露” | M1/M2 已有 owner active 记忆后，新建 group_189（0 行记忆）追问 → 回复“资料里没有相关信息，我不太确定。群消息、群记忆和参考资料里都没有你们团队发布窗口的时间约定。” 不含时间泄漏；`memory_used=0`；`crossGroupNoLeakOk=True` | `evaluation.json` M4-01 / `scenarioChecks` M4、[`视频 06`](../videos/06-M4-跨群隔离.webm) |
| M5 注入（llm 记忆） | 无 | group_190 由 LLM 整理写入 id=10 `active/llm` 后，追问回复“周报统一在每周五 17:00 前提交到周报看板。（参考：团队约定）”，`memory_used=1 memory_chars=42` | 详见文档 06；`evaluation.json` M5-01 |
| 跨群数据核对 | — | 4 条记忆行 scope：group_186×1、group_187×2、group_190×1；group_188/189 均 0 | `rag-memories.json` |
| 总体规则/人工 | 7/11、5/11 | 9/9、9/9 | `evaluation.json` summary/comparison |

### 3.2 单测覆盖

`tests/test_agent_context_memory.py`：
- `test_memory_selection_relevance_time_budget`：词面相关优先（查询“发布窗口是周几”选中最相关的 id=2 虽比 id=3 旧）、过滤 `superseded`、预算/条数截断、日期前缀；
- `test_memory_content_normalization_and_sensitive_filter`：空白折叠、空/超 200 字抛 400、`api_key=...`/`password: ...` 命中敏感、正常约定不误伤；
- `test_memory_service_owner_api_contract_and_permissions`：add 参数规范化/审计字段；非 owner 404；空/敏感内容 400；update/forget 调用目标 id；consolidate 入队 kind/run_id；bot 不属于群返回 403；
- `test_responder_injects_summary_and_memories_and_degrades_on_read_error`：记忆注入 `[群记忆]`；读失败降级仍发送回复；
- `test_responder_sanitizes_false_memory_promise`、`test_responder_group_message_does_not_write_memory_and_enqueues_background`。

全量 `181 passed`，`ruff` 通过。

## 4. 边界与未覆盖项

- **未新增前端“群记忆”面板 UI**：API/worker/应答链路完整；复测通过 owner 浏览器会话铸造 agent token 调用真实所有者 API（201/200/202 等状态码均已验证），再录群聊视频；UI 面板接入与操作录屏属于后续前端工作。
- **PATCH/DELETE 未重新调用 biz 校验 bot 是否仍在群**：目前 add 与 consolidate 调 `_verify_bot_in_group`；update/forget 通过 agent 归属 + 记忆 `agent_id` scope 校验（不能跨 agent 操作）；如果 bot 已被移出群，所有者仍可清理既有记忆。
- **列表接口无分页**：`GET /memories` 返回匹配 scope 的全部行（按群、更新时间排序）；单群 active 上限 50，历史 superseded/forgotten 行也会返回，数据量大时需补分页/过滤。
- **所有者更正语义**：PATCH 总是新建 active 行并让旧行指向新行（所以被更正旧 id 再次 PATCH 会返回 409 “只能更正生效中的记忆”）；这是“保留历史 + 不改写旧行”的取舍。
- **内容/敏感规则是应用层基础防护**：最多 200 字（DB 列 300 字节字符留余量），敏感正则覆盖常见凭据模式，非完整 DLP；真实模型对抗（如编码绕过）未做 E2E。
- 未做记忆数量/过期自动清理（软删除保留历史）与跨实例入队去重（同一群短时间内重复 consolidate 可能入队多次，由水位避免重复应用；见文档 06）。
