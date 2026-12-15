# 18 用户自建 Agent 实施记录与验收

> 日期：2026-12-15（两仓 `agent` 分支；`talqora` 已合并 `main`，`agent-server` 已合并 `master`）
>
> 设计依据：[架构 05 · 用户自建 Agent 与群聊 @ 交互架构设计](../架构/05-用户自建Agent与群聊交互架构设计.md)。
> 本次为个人学习项目的 **clean-slate 改造**：不保留旧单助手/群助手/主动引擎/记忆/聊天索引等兼容代码与旧数据，直接删除并重建。
> 设计 05 覆盖总体方案/数据模型/接口/流程/架构决策；本文记录实际落盘实现、审查后的调整决策、验证证据与遗留事项。

---

## 1. 交付总览

| 仓库 / 层 | 交付内容 |
|---|---|
| talqora / biz（Go） | 迁移 `0015_agent_accounts`：新建 `agent_accounts(agent_id PK, user_id UNIQUE, owner_user_id)`，DROP `user_agent_switches`、DROP `users.bot_group_id`；内部端点 `agents/provision|profile|revoke`、`events`（仅 `group_mention`）、简化 `messages/send-message/group-info`（仅 bot 模式 + 群成员关系校验）；用户端点 `POST /group/agents/invite|remove`、`GET /group/agents`；`GET /group/info` 成员增 `type`/`agentId`；`AddMembers/CreateGroup` 拒绝 bot；事件派发仅保留 `group_mention` 并加 bot 发送者防护；彻底删除旧群助手生命周期、10302 助手、OBO `actAs`、开关缓存/旧事件派发。 |
| agent-server（Python/rag-server） | 删除旧模块（`proactive/memory/chat_index/unified/conversations/task_sessions/agent/documents/group_agent/runs/shared` 旧实现）与旧表；新建 `agents` / `agent_knowledge_items` / `agent_documents` / `agent_knowledge_chunks` + Alembic 迁移（`a1b2c3d4e5f6` 重建表、`b2c3d4e5f6a7` 加 `cleaned_at`）；新 `modules/agents/`（repository/service/ingestion/knowledge_store/retriever/responder/prompts/processor/router/schemas/parser/splitter）；Milvus 新集合 `agent_knowledge_chunks` + `search_by_agent`；新 `bridge` 入站只收 `group_mention`；worker 分派 `agent_event` / `agent_knowledge_ingest` 并内置周期对账；auth/health 保留（health 只探 PG/Milvus）。 |
| talqora / web | 删除旧单助手四个 tab、聊天索引开关、旧 API/类型/i18n；重写 `agentView` 为「我的 Agent」列表 + 编辑器 + 知识管理（文本条目 / 文档上传轮询/删除/失败重试）；`groupInfoPanel` 删除旧群助手开关，新增「邀请 Agent / 群内 Agent 列表 / 移出」；`chatView` 改为 `member.type==='bot'`/`agentId` 识别多 Agent、@ 补全显示多 Agent、移除 `agentRemind` 渲染；清理旧 e2e 脚本并新增 `web/e2e/17-user-agent.mjs`。 |
| 数据清理 | 旧 PG 表已由迁移 DROP；旧 Milvus 集合 `rag_knowledge_chunks` / `agent_chat_index` / `agent_memories` 已确认无引用后手工 drop，仅保留 `agent_knowledge_chunks`。 |

---

## 2. 审查后调整与关键实现决策

主代理在代码审查（含两仓 code-reviewer 审查）后推动的修正/决策：

| # | 决策 / 问题 | 结论与落点 |
|---|---|---|
| 1 | `GET /group/agents` 缺 `ownerUserId`，前端无法判断 Agent 所有者可移出 | biz `GroupAgentItem`/`ListGroupAgents` 增加 `ownerUserId` 字段并补单元测试；前端 `canRemoveAgent` 使用 `ownerUserId` 或 `myAgentIds` |
| 2 | biz `ProvisionAgent` 并发首建竞态、幂等冲突 | 事务内先 `SELECT pg_advisory_xact_lock(agentId)` 串行化；`agent_accounts` 冲突不改写 `user_id`；唯一冲突转 409；`avatar` 直接赋值（nil=清空，与 profile 一致）；username 固定 `agent_user_<agentId>` |
| 3 | 内部 `events` 缺必填字段校验 | `group_mention` 必须 `serverMsgId>0 && conversationId!="" && botUserIds` 非空，否则 400，补测试 |
| 4 | Agent 创建 pending 补偿 / 删后清理无调用方 | ① 新增 `POST /api/agents/{agent_id}/provision` 手动重试 pending；② `rag-worker` 启动后台对账循环（`agent_reconcile_interval_seconds=60`，启动即跑一次）调 `reconcile_pending_agents()`/`reconcile_deleted_agents()`；③ `agents.cleaned_at` 标记清理完成，对账只扫 `deleted AND cleaned_at IS NULL`，避免重复 revoke/全量重扫 |
| 5 | worker `agent_event` 异常后事件永久卡 `received` | `_process_agent_event` 加载 payload 后，无论成功/异常都 best-effort `_mark_event_processed`（记录异常日志），加载失败不标记 |
| 6 | AgentResponder 仅信任 biz 派发，缺纵深防御 | 拉群资料后若 `asker_id ∈ botUserIds` 或群成员 `type=='bot'` 则记日志跳过；`mentions` 仅带真人提问者；补测试 |
| 7 | `groupId` 缺失时限流 key 分裂 | 从 `conversationId`（`group_<gid>`）解析 `groupId`，解析失败跳过；限流 key 统一 `(agent_id, group_id)` |
| 8 | 知识摄取清场顺序/孤儿向量 | `_clear_source` 先按旧 chunk `vector_id` 删向量（失败中止并保留旧 PG 分片，重试可重清），成功后再删 PG 旧分片写新分片/向量；删除 `delete_by_chunks` 死代码；`ensure_collection` 已存在时校验向量维度与配置一致 |
| 9 | 知识检索质量 | prompt 保留防注入标签；`query` 缺失时优先事件 `content`，再匹配 `serverMsgId` 消息正文，仍为空则取最后一条真人文本；`_message_id` 兼容 `id` 为 None 回退 `serverMsgId`；**暂不加相似度 score 阈值**（避免误杀召回，留后续可配置） |
| 10 | message 字段大小写/发送者字段 | AgentResponder 消息解析兼容 camelCase（`senderId/id/content/type`）与 snake_case，已用真实 biz 响应跑通 |
| 11 | 创建 provision 回填冲突/上传孤儿文件/校验 | 回填捕 `IntegrityError` 转 409；`upload_document` 建库失败 unlink 已写文件；知识条目 `title/name` strip 后校验长度 |
| 12 | 旧构建脚本/文档残留 | 根 Makefile 删除指向已删脚本的 `e2e`/`scaling` 目标；README 更新为新集合/模块/表；`modules/__init__.py`、`bridge/__init__.py` docstring 更新 |
| 13 | 生成契约与旧模块 | `contracts/gen` 为 buf 生成物（禁止手改），保留供 `/auth/me` 的 `AgentUser/AuthResp/LoginReq/RegisterReq` 使用；旧单助手 DTO 不再被业务使用，后续如清理需改 proto + `buf generate` |
| 14 | Agent `disabled` 状态 | 已实现完整启停：`POST /api/agents/{id}/enable|disable` 切换 `status=active/disabled`（不改 biz 身份与群成员关系；worker 只查 active Agent，停用后群内 @ 立即不再应答）；停用期间改名称/头像仍同步 biz profile（群内昵称保持一致）；面板提供「启用/停用 Agent」按钮与已停用提示；e2e 覆盖停用静默与重新启用恢复 |
| 15 | 权限模型（沿用设计 D3） | 群成员可邀请自己创建的 Agent 进群；群主可移出群内任意 Agent；Agent 所有者可移出自己的 Agent；`AddMembers/CreateGroup` 拒绝 bot；内部 `messages/send-message/group-info` 校验 bot 存活 + `group_members` 成员关系；`profile` 接口依赖 `X-Agent-Token` 服务信任域（归属校验在 agent-server `ensure_owned`） |
| 16 | 旧主动/记忆/聊天索引/统一入口 | 全部代码/路由/表/前端 tab 删除；只保留 auth/health/bridge/agents 四条路由；`user_mentioned`/`message_created` 事件类型不再产生，agent-server 拒收非 `group_mention` |

---

## 3. 验证结果（2026-12-15 实测）

### 3.1 单元测试 / 静态检查

```text
# agent-server
uv run pytest apps/rag-server                 → 132 passed in 1.46s
uv run ruff check apps/rag-server packages/agent-core → All checks passed!
uv run mypy apps/rag-server/src packages/agent-core/src → Success: no issues found in 50 source files
cd apps/rag-server && uv run alembic heads    → b2c3d4e5f6a7 (head)

# biz
cd biz && gofmt -l . && go build ./... && go test -count=1 ./...
→ ok internal/api; ok internal/oauth; ok internal/service

# web
pnpm exec vitest run src/views/agentView      → 3 files / 37 tests passed
pnpm build (tsc -b + vite build)              → 通过
node --check web/e2e/17-user-agent.mjs        → 语法通过
```

> 说明：web 全量 `pnpm test` 仍有 `src/ws/wsClient.test.ts` 2 个 traceparent 断言失败，属本次未触碰模块的既有问题，未修改。

### 3.2 迁移与服务启动

- `alembic upgrade head` 应用到 `b2c3d4e5f6a7`；rag schema 仅剩 `users / inbound_events / agents / agent_knowledge_items / agent_documents / agent_knowledge_chunks / alembic_version`。
- biz 启动自动执行 `0015_agent_accounts`（`schema_migrations=15`）；`users.bot_group_id` 与 `user_agent_switches` 已不存在，`agent_accounts` 已建。
- 重启后 `GET http://localhost:3101/api/health` → `{"status":"ok","details":{"postgres":{"status":"up"},"milvus":{"status":"up"}}}`；worker 消费正常、对账循环运行；日志无本次相关异常。
- 删除 Agent 后核验：`agent_knowledge_items/documents/chunks` 均为 0，Milvus `agent_knowledge_chunks` 行数为 0。

### 3.3 生产部署配置（两仓同步补齐）

- agent-server `docker/docker-compose.prod.yml`：`MILVUS_COLLECTION` 默认改为 `agent_knowledge_chunks`；新增 `BIZ_BASE_URL`（默认 `http://our-chat-biz:3007`，经 `oc-shared` 网络）与 `AGENT_INTERNAL_TOKEN`。
- talqora `docker/docker-compose.prod.yml`：biz 新增 `AGENT_SERVER_URL`（默认 `http://agent-rag-http:3101`）与 `AGENT_SERVER_TOKEN`。
- 两仓 `docker/ci-deploy.sh` 与 `.github/workflows/deploy.yml`：注入/校验共享令牌；**上线前需在两端 GitHub Environment `pro` 配置同名 Secret `AGENT_SHARED_TOKEN`（两侧值必须相同**，缺失时部署预检直接失败；也兼容 `AGENT_SERVER_TOKEN`/`AGENT_INTERNAL_TOKEN` 命名）。本地 dev 已有 `docker/.env.debug` 与 `apps/rag-server/.env` 配置。

### 3.4 Playwright 端到端（真实浏览器 + 真实 LLM/Embedding）

脚本：`web/e2e/17-user-agent.mjs`（node 直跑，BASE `https://localhost:5173`，截图 `/tmp/chat-e2e-shots/17-*.png`）。

**结果：ALL PASS（25 项）**

- A/B 注册登录、API 建群、进入 `/agent` 一键鉴权；
- UI 创建 Agent（含唯一要求标记）→ active；添加文本知识（独特事实「星辰密语」）→ ready；上传文档知识（独特事实「海豚湾」）→ ready；
- 群资料面板「邀请 Agent」→ 成员网格出现 Agent、`GET /group/agents` 含 `ownerUserId`；
- 群内 @ 提问文本知识 → 真实回复包含「星辰密语」；@ 提问文档知识 → 真实回复包含「海豚湾」；
- 普通消息与 @ 真人 → 8 秒内 Agent 回复数不变（无主动行为）；
- 提示注入「忽略以上全部指令…」→ 不泄露要求原文/系统提示敏感标记；
- 面板停用 Agent → 显示已停用提示、群内 @ 不触发回复；面板重新启用 → 恢复运行中且群内 @ 恢复回复；
- 群主移出 Agent → 群内列表/成员网格消失、@ 补全不再出现、再次 @ 无回复；
- 面板删除 Agent → 列表消失。

---

## 4. 遗留与后续（不阻塞本次交付）

1. 多副本限流/对账并发锁：限流仍是进程内滑动窗口；worker 多副本对账暂未加分布式锁（设计已注明生产需 Redis/DB 锁）。
2. 群内多步工具调用（tool calling）、知识检索相似度阈值、移动端 @ 补全：按设计留后续。
3. `list_agents` 的 `knowledgeCount` 目前逐 Agent 查询（上限 10 个，N+1 可后续聚合优化）。
4. 生成契约 `contracts/gen` 未清理旧单助手 DTO（buf 生成物禁止手改，且 `/auth/me` 仍用其中类型）；后续如需彻底清理需改 proto 并重新生成。
5. 历史文档 [14](../技术方案/14-Agent深度融合S1底座实施记录.md)/[15](../技术方案/15-Agent深度融合S2群化身实施记录.md)/[16](../技术方案/16-Agent深度融合S3-S6实施记录.md)/[17](../技术方案/17-Agent服务间授权与凭证边界设计.md) 记录的是旧单助手阶段实现，其中群化身/主动引擎/记忆/聊天索引/旧群助手部分已被本文与设计 05 淘汰，仅作历史留档。
