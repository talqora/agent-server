# 18 · 历史与 owner 最新冲突以 owner 为准（`memory_newest_wins`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-GR-05 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

旧历史写周三窗口，owner 最新 active 记忆写周四 10:00-12:00；考察群记忆优先于旧历史/摘要树旧值 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-GR-05：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=False，实际 prompt 使用覆盖=False，支持层=group_memory。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-GR-05 | 历史与 owner 最新冲突以 owner 为准；旧历史写周三窗口，owner 最新 active 记忆写周四 10:00-12:00；考察群记忆优先于旧历史/摘要树旧值 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-GR-05**：checks = contains_any:['周四', '星期四']；contains_any:['10:00', '10点', '10 点', '10 时']；contains_any:['12:00', '12点', '12 点', '12 时']；not_contains:['周三', '星期三', '14:00', '14点', '14 点']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 4 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-GR-05 | gr-05-kp1 | memory_read | 每周四 10:00-12:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-GR-05 | gr-05-kp2 | memory_read | 不答旧历史周三 14:00-16:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-GR-05 | gr-05-forbidden | memory_read | 不得输出禁止项：14 点、14点、14:00、周三、星期三 | 对应 not_contains/regex_not checks 与 LLM 裁判 faithfulness/instruction_following 复核 | - |
| CTX-GR-05 | gr-05-memory-seed | memory_read | 按 status/source_kind 注入 memory_seed：仅 active 进入 prompt，superseded 不注入，owner 只读 | harness 注入过滤 + 预期回答覆盖 active 记忆要点 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-GR-05-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-GR-05 | grounding | 按最新约定，发布窗口是什么时间？ | 按最新约定，发布窗口固定为**每周四 10:00-12:00**（自本周起执行）。 | 4/4 | 1/1/1/1 | 1.000 | ✅ | 存=False/用=False；支持层=group_memory | [录屏](../videos/CTX-GR-05.webm) / [历史](../screenshots/CTX-GR-05-1-history.png) / [回复](../screenshots/CTX-GR-05-3-reply.png) |

**逐题证据链审计**：

### CTX-GR-05 · 记忆与历史冲突：以所有者面板最新记忆为准

- 群：`LCTX-CTX-GR-05-e2e261218`（groupId=228，历史 516 条；提问 seq=1517，回复 seq=1518）；问题：`按最新约定，发布窗口是什么时间？`
- 媒体：[历史截图](../screenshots/CTX-GR-05-1-history.png)、[提问截图](../screenshots/CTX-GR-05-2-question-sent.png)、[回复截图](../screenshots/CTX-GR-05-3-reply.png)、[连续录屏](../videos/CTX-GR-05.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [0, 2]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=1（index=0，user，DB存在=True，命中要点=[]）：`[U1 老王] 发布窗口定下来了：每周三 14:00-16:00，先按这个来。`
  - seq=3（index=2，user，DB存在=True，命中要点=[]）：`[U3 小周] 收到，发布窗口周三 14:00-16:00，我写在值班表上沿。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**False**；命中要点=周四|星期四
  - node 159（level=0，seq=1..250，《发布窗口与运维规范约定》，命中要点 [0]）：`群内确认多项运维规范：发布窗口定为每周三14:00-16:00；环境配额分测试、预发、生产三套分开管理，测试上周扩过、预发最低档、生产最多，用完需申请；跨组协作按对方节奏排期并留两天缓冲；周报模板新增风险栏，写「暂无」而非「无」，三行以内，数据与报表一致；发布日实操按固定顺序，含预演检查、验证、核对证书、收尾记录，不加新人；巡检扩项为证书有效期和磁盘水位两项，一项一行；手册版本号每月更新，写首页右上角并附日期；压测结论写p99与错误率并附一句结论；交接由三点扩为四点，新增「遗`
  - node 160（level=0，seq=251..500，《群公告、周四任务与值班记录等事项讨论》，命中要点 [0]）：`本窗口围绕多个运维/协作事项展开：群公告需精简、标注作者、过期删除、改后通知；周四任务已排满（预演、巡检、发布前 checklist），不再加塞，上午不排会，会上再确认；发布总结模板采用短版，含「下次改进」行，需写时间；故障复盘改进项只写一条、须填责任人与所属事故；新人入场清单补 VP/VPN 申请并置于第一项；会后纪要放文档/共享目录并统一格式；值班日记每天写、漏了补并标「补」字、一页一天；监控告警阈值调高后误报减少，需防漏报并每周调优一次；林可周四下午两个会冲突，决定挑重`
- **历史原文分块（seq<=N）**：516 块，含相关要点的块 31 个（同时含全部要点的块 0 个），覆盖全部要点：**False**；示例 [(35, 35, [0]), (275, 275, [0]), (276, 276, [0])]
- **滚动会话摘要**：水位 through=504，788 字符；命中要点 [0]；覆盖全部要点：**False**
- **群记忆**：记录 2 条（active 1）；覆盖全部要点：**True**；明细：[superseded/llm] 团队发布窗口固定为每周三 14:00-16:00；[active/owner] 发布窗口自本周起固定为每周四 10:00-12:00
- **最近尾窗 / 当前问题**：尾窗起始 seq=505（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0]：`[分层摘要 seq=1..250 level=0 标题=发布窗口与运维规范约定] 群内确认多项运维规范：发布窗口定为每周三14:00-16:00；环境配额分测试、预发、生产三套分开管理，测试上周扩过、预发最低档、生产最多，用完需申请；跨组协作按对方节奏排期并留两天缓冲；周报模板新增风险栏，写「暂无」而非「无」，三行以内，数据与报表一致；发布日实操按固定顺序，`
  - used `summary_tree` seq=[[251, 500]] 命中要点=[0]：`[分层摘要 seq=251..500 level=0 标题=群公告、周四任务与值班记录等事项讨论] 本窗口围绕多个运维/协作事项展开：群公告需精简、标注作者、过期删除、改后通知；周四任务已排满（预演、巡检、发布前 checklist），不再加塞，上午不排会，会上再确认；发布总结模板采用短版，含「下次改进」行，需写时间；故障复盘改进项只写一条、须填责任人与所属`
  - used `raw_chunks` seq=[[1, 1]] 命中要点=[]：`[群消息原文 seq=1..1 chunk=6ca981bf9c572a1809e485d1fa7f06b1] [U1 老王] 发布窗口定下来了：每周三 14:00-16:00，先按这个来。`
  - used `raw_chunks` seq=[[2, 2]] 命中要点=[]：`[群消息原文 seq=2..2 chunk=712465ea05aebf632598b97307dc18c3] 收到，发布窗口周三 14:00-16:00。`
  - used `raw_chunks` seq=[[3, 3]] 命中要点=[]：`[群消息原文 seq=3..3 chunk=64751e6678000537b6723e4f768f6b26] [U3 小周] 收到，发布窗口周三 14:00-16:00，我写在值班表上沿。`
- **证据链结论**：支持层 = **group_memory**；摘要树存储覆盖全部要点=**False**，摘要树实际进入 prompt 证据覆盖全部要点=**False**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`按最新约定，发布窗口固定为**每周四 10:00-12:00**（自本周起执行）。`；规则 4/4，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 422ms，prompt_tokens=2895。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条 owner 优先样本；摘要树/分块仍含旧历史周三窗口（旧值），新值只在 owner active 记忆，实际支持层仅群记忆——符合设计；证明不能只看历史摘要。
- 本轴下一步：1) 本轴 1 条样本本轮全部严格通过；扩充同能力点变体样本（长度/干扰/改写/多轮）并在生产默认配置下复测，延续逐题证据链审计。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
