---
title: "旧单助手阶段联调踩坑记录(历史归档)"
doc_type: postmortem
status: superseded
owner: agent-server
created: 2026-12-12
updated: 2026-12-15
tags: [archive, postmortem, legacy]
superseded_by: "architecture/05-用户自建Agent与群聊交互架构设计.md"
---

# 旧单助手阶段联调踩坑记录(历史归档)

> 旧单助手 / 深度融合方案在本地联调与浏览器 e2e 中实际踩到的坑。
> 每条都是"现象 → 根因 → 修复",供后续排障对照。旧单助手实现已被
> [用户自建 Agent 架构](../../architecture/05-用户自建Agent与群聊交互架构设计.md) 取代；
> 当前服务间通道见 [架构 06](../../architecture/06-Agent服务间通道与事件协议.md)，检索与应答见
> [检索 01](../../design/knowledge/01-文档摄取与向量化.md)、[检索 02](../../design/knowledge/02-检索与生成.md)。

---

## 1. rag-http 启动 hang 在 "Waiting for application startup" —— 首查中间件,别查新代码

- **现象**:rag-http / rag-worker 启动后日志停在 `Waiting for application startup`,
  端口不监听,无任何报错;`build_core` 单独跑也静默挂起。
- **根因**:不是业务代码,是**两件本地中间件腐化**叠加(逐一排除才定位到):
  1. **Pulsar bookie 数据卷损坏**:`/admin/v2/brokers/health` 返回
     `ManagedLedgerException: Error while recovering ledger error code: -10`,
     容器状态卡在 `health: starting`(restart 策略只看进程退出,不看 health);
     `RunJobProducer.start()` 连 broker 创建 producer 超时,无超时参数 → 永久阻塞;
  2. **Milvus 集合卡 Loading**:`get_load_state()` 永远 `{state: Loading, progress: 50}`,
     `ensure_collection()` 的 `_load()` 同步 `load_collection` 阻塞,后续 30s 轮询超时
     都到不了。元数据在 etcd(collection 存在)而 segment 数据腐化,重建 milvus 数据卷
     没用——collection 定义不在本地卷里。
- **修复**:① 删 Pulsar 卷重建(`docker rm -f agent-pulsar && docker volume rm
  agent-server-pulsar-data && docker-compose up -d pulsar`),开发队列数据可丢弃;
  ② Milvus 先重启(无效),再直接 `drop_collection('rag_knowledge_chunks')`——集合定义
  在 etcd/minio,本地卷删了也不消失;drop 后 `ensure_collection` 会重建空集合
  (开发向量数据可重摄取)。
- **教训**:启动 hang 的排查顺序是**基础设施自身健康端点**(容器 health、
  `/admin/v2/brokers/health`)→ 单项连接探针(redis ping / pulsar create_producer /
  milvus list_collections),最后才怀疑新代码。

## 2. `INSERT ... ON CONFLICT DO NOTHING RETURNING id` 冲突时仍消耗序列号

- **现象**:`inbound_events` 的 id 出现跳号(1 → 3,中间 2 凭空消失),差点误判为
  重复投递「写入了又被删」。
- **根因**:PG 序列号在尝试 INSERT 时即消耗,唯一键冲突(DO NOTHING)也照扣。
- **修复**:幂等断言一律用业务键(`server_msg_id, event_type` 组合查 count),
  **不要数行数或检查 id 连续性**。

## 3. headless 浏览器界面是英文,成员格显示 username 而非昵称

- **现象**:e2e 脚本按中文文案找「发起群聊」「完成」直接超时;群资料面板里 bot
  成员找不到「群助手」昵称。
- **根因**:headless Chromium 无系统语言,前端 i18n 落到英文(「发起群聊」→
  `New group`);群成员格渲染的是 username,超宽截断成 `agent_...`,nickname 不展示。
- **修复**:文案断言中英双备(`getByText(/发起群聊|New group/)`);
  bot 成员断言用 `/agent_bot|群助手/` 双形态兜底。

## 4. vite dev proxy 不代理 `/internal/*` 路径

- **现象**:e2e 里经页面 `fetch('/internal/gateway/uplink')` 得到 404,以为端点没挂。
- **根因**:vite 只代理白名单内的业务路径,`/internal/*` 是 biz 内部端点(设计上
  就不该经前端代理),请求根本没出到 biz。
- **修复**:server-to-server 调用从 node 直连 `http://localhost:3007/internal/...`
  (带 `X-Gateway-Token`),不走页面 fetch。

## 5. gin OAuth 验签环境局部于 mountOAuthRoutes,内部端点复用要提出来

- **现象**:用户态拉消息(`Authorization: Bearer <RS256 agent-token>`)需要 biz 用
  自有 JWKS 验签,但 `KeyStore`/`IssuerConfig` 只在 `mountOAuthRoutes` 内构造,
  函数返回早退(密钥缺失)时根本不产出。
- **修复**:抽 `loadOAuthEnv(cfg, logger) (*HandlerEnv, bool)`,装载一次写入包级
  `agentEnv` 共享;OAuth IdP 未配置时用户态拉取显式 401「验签未就绪」,而不是
  nil 指针或静默放行。

## 6. 进程内开关缓存用 `map != nil` 判新鲜度 → 单测桩打穿缓存(SIGSEGV)

- **现象**:派发器单测中 `seedSwitches(nil)`(空开关)后触发判定,直接 SIGSEGV:
  `pgxpool.(*Pool).Acquire(0x0)`——空 map 被当成「缓存未加载」走 DB 查询,
  而测试进程没有连接池。
- **根因**:`time.Since(at) <= TTL && m != nil` 里 `m != nil` 无法区分「已加载的空表」
  与「从未加载」。
- **修复**:缓存状态加显式 `loaded bool`;失效(Invalidate)只把 `at` 归零,不碰
  `loaded`(失效后重载失败仍可沿用旧快照)。

## 7. biz 事件载荷的 `omitempty` 会让整键消失,pydantic 必须给默认值

- **现象**:契约上 `botUserIds/mentionedUserIds/indexedUserIds/groupId` 是可选字段,
  若 pydantic 模型不给默认值,`user_mentioned` 类事件(不带 botUserIds)直接 422,
  biz 侧只看到「重试 3 次失败」,两边日志都对不上。
- **根因**:Go 的 `omitempty` 对空切片/零值字段是**整键省略**而非输出空值。
- **修复**:agent-server 的 `AgentEventReq` 对全部可选字段给
  `default_factory=list` / `default=None`,未知字段 `extra="ignore"`;
  落库用 `model_dump(by_alias=True, exclude_none=True)` 保留 camelCase 线格式。

## 8. 开助手后 @ 候选面板没有 bot——chatView 的群信息不随成员变化刷新

- **现象**:S2 联调时群主开助手后,群资料面板成员网格已出现 bot,但聊天页输入
  `@` 弹出的候选面板里没有「群助手」,e2e 点选超时。
- **根因**:候选数据源是 chatView 自己的 `groupInfo` state,只在会话切换时拉一次;
  全局 `useGlobalMessageListener` 收到 `groupMembersChanged` 只重拉会话列表
  (refreshConversations),不刷新聊天页的群信息;而群资料面板是独立组件自己 reload。
- **修复**:chatView 自己监听 `groupMembersChanged`(按 payload.groupId 过滤当前群),
  刷新 groupInfo + botUserId 缓存——开/停助手、拉人进群后 @ 候选与消息徽标即时生效。

## 9. bot 群内展示名落到 `agent_bot_<gid>` 用户名——nickname 写错了表

- **现象**:S2 修复 8 后 e2e 点选回填的是 `@agent_bot_100` 而不是「@群助手」。
- **根因**:前端成员渲染口径是 `group_members.nickname || username`;建 bot 时只在
  `users.nickname` 写了「群助手」,`group_members` 行没写 nickname。
- **修复**:`EnableGroupAgent` 入群 INSERT 显式带 `nickname='群助手'`
  (ON CONFLICT DO UPDATE 同步),users upsert 的 DO UPDATE 也重置 nickname——两处一致。

## 10. 三套用户键口径错配——biz id / 本地 id / billing_subject

- **现象**:S3 开关同步把本地联合身份 id(如 48)写进 biz 薄表(biz 按 10633 过滤),
  事件派发静默失效;S6 增量索引用 biz id 查本地 settings,永远查不到。两处都无报错,
  只有「功能不生效」。
- **根因**:系统并存三套键:biz 用户 id(biz 侧一切与事件载荷)、本地联合身份 id
  (rag.users 主键,settings/记忆/索引的键)、billing_subject(HTTP RS256 token 的 sub)。
  写本地表用本地 id;调 biz 一律用 biz id(HTTP 用 billing_subject,worker 无 contextvar,
  必须 `federated.resolve_local_user_id(issuer, subject)` 映射后使用)。
- **修复**:`chat_index.enable/disable`、`proactive.update_settings` 显式接收
  `biz_subject`(router 从 billing_subject 取);事件驱动路径先映射再查/写本地表。

## 11. 意图路由把「回忆聊天」判到 fast path → 聊天参考工具永远不被调用

- **现象**:S3 联调时问「我之前聊过什么」,路由决策 `other → fast`,回答不引用聊天,
  chat_search 从未执行(工具只在 agent path 注册)。
- **根因**:CLASSIFY_PROMPT 不知道 chat_search/chat_history 的存在,fast path
  没有这些工具,模型自然答「我不知道你的聊天内容」。
- **修复**:路由 prompt 声明聊天工具能力 + 硬规则「回忆自身聊天历史的问题必须走
  agent」。用户未开索引时工具返回「尚未开启」提示兜底,无需动态 prompt。

## 12. 「读不到就插入」的设置行并发撞主键(StrictMode 双请求 500)

- **现象**:新用户首次保存主动设置,PUT 返回 500
  `duplicate key value violates unique constraint "user_agent_settings_pkey"`;
  第二次保存(行已存在)又恢复正常。
- **根因**:`_get_settings` 用「SELECT → 无则 add+commit」,前端 StrictMode/重复
  保存产生两个并发请求,双双判定不存在 → 双 INSERT 撞唯一约束。
- **修复**:三处同模式(user_agent_settings / user_profiles / chat_index settings)
  统一改为 `pg_insert ... ON CONFLICT DO NOTHING`(取行)/ `ON CONFLICT DO UPDATE`
  (更新)幂等 upsert;`_get_settings` 先 DO NOTHING 插入再 SELECT。

## 13. e2e 里 admin 开通额度覆盖了用户 cookie → 后续请求全变成 admin 身份

- **现象**:20 脚本保存设置后,rag 侧没有该用户的任何记录(biz 薄表/本地号都不
  存在),但 PUT 显示 200。
- **根因**:脚本在 pageA 里 `fetch('/api/admin/login')` 开通 AI 额度,admin 的
  会话 cookie 覆盖了 A 的登录态;之后 agentView 铸造的是 **admin 的** agent-token,
  「设置保存成功」其实全写在了 admin 名下。
- **修复**:admin 操作必须用独立 browser context(19 脚本同款);断言「保存生效」
  要经页面内 fetch 后端校验,不能只信 UI 无报错。

## 14. MemoryTab 把 `source_ref` 对象直接渲染进 JSX → agentView 整体白屏

- **现象**:有记忆数据的老用户打开 agentView,报
  `Objects are not valid as a React child (found: object with keys {runId, conversationId})`,
  整个面板白屏;新用户(无记忆)不触发。
- **根因**:memoryTab 渲染 `{t(...)}: {m.sourceRef}` 把 JSONB 对象当 React child;
  tab 常驻挂载(display:none 不卸载),老用户一进面板就炸,且错误边界把整页带走。
- **修复**:渲染前判空并序列化(展示 `#conversationId` 或 JSON.stringify)。
  教训:后端 JSONB 字段进前端类型时,渲染端必须假设它可能是任意对象。
