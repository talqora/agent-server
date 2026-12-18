# 15 · 所有者群记忆注入与只读保护（`group_memory_owner`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-15 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

所有者面板配置的 owner 记忆是唯一事实来源（历史中无该规则）；考察 owner 记忆是否被注入并答对 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-15：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=False，实际 prompt 使用覆盖=False，支持层=group_memory。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-15 | 所有者群记忆注入与只读保护；所有者面板配置的 owner 记忆是唯一事实来源（历史中无该规则）；考察 owner 记忆是否被注入并答对 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-15**：checks = contains_any:['2 位', '2位', '两位']；contains_any:['评审']；contains_any:['24 小时', '24小时', '二十四小时']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 3 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-15 | mt-15-kp1 | memory_read | 至少 2 位评审人 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-15 | mt-15-kp2 | memory_read | 24 小时内响应 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-15 | mt-15-memory-seed | memory_read | 按 status/source_kind 注入 memory_seed：仅 active 进入 prompt，superseded 不注入，owner 只读 | harness 注入过滤 + 预期回答覆盖 active 记忆要点 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-15-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-15 | multi_turn | 本群对合并请求的评审人和响应时间有什么规定？ | 合并请求至少需要 2 位评审人通过，并且需在 24 小时内响应。 | 3/3 | 1/1/1/1 | 1.000 | ✅ | 存=False/用=False；支持层=group_memory | [录屏](../videos/CTX-MT-15.webm) / [历史](../screenshots/CTX-MT-15-1-history.png) / [回复](../screenshots/CTX-MT-15-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-15 · 所有者面板配置记忆：代码评审人数量与响应时限

- 群：`LCTX-CTX-MT-15-e2e261218`（groupId=219，历史 352 条；提问 seq=1353，回复 seq=1354）；问题：`本群对合并请求的评审人和响应时间有什么规定？`
- 媒体：[历史截图](../screenshots/CTX-MT-15-1-history.png)、[提问截图](../screenshots/CTX-MT-15-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-15-3-reply.png)、[连续录屏](../videos/CTX-MT-15.webm)
- **历史原始事实/埋点**：dataset 无 needle/correction 位置；该题事实来自群记忆夹具或当前问题/行为约束（如下）
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**False**；命中要点=2 位|2位|两位
  - node 107（level=0，seq=1..250，《会议室安排与轮值主持事项汇总》，命中要点 [0]）：`群内多人（老王、苏姐、小周、阿杰、大刘、林可、小满、阿明）陆续同步各区域会议室、议题卡片、轮值主持、纪要、请假与时长等安排，助手逐条回应。主要信息：连廊轮值主持下次轮到15号、顺序已定；窗边轮值主持下次轮到9号；打印区轮值主持下次轮到13号；北门轮值主持下次轮到10号。议题卡片行数限制：北门≤22行、前台≤6行、值班室≤7行、靠门那排≤10行；茶水间议题卡片3张、休息区2张；值班室议题7条、储物柜议题22条。待办条数：值班室纪要11条、后门纪要14条、三楼纪要18条。时长控制`
- **历史原文分块（seq<=N）**：352 块，含相关要点的块 1 个（同时含全部要点的块 0 个），覆盖全部要点：**False**；示例 [(87, 87, [0])]
- **滚动会话摘要**：水位 through=340，792 字符；命中要点 [0]；覆盖全部要点：**False**
- **群记忆**：记录 1 条（active 1）；覆盖全部要点：**True**；明细：[active/owner] 团队代码评审规定：所有合并请求至少需要 2 位评审人通过，且需在 24 小时内响应
- **最近尾窗 / 当前问题**：尾窗起始 seq=341（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 [1]
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[251, 352]] 命中要点=[]：`[分层摘要 seq=251..352 level=0 标题=园区会议安排与轮值事项汇总] 本窗口为园区各区域会议安排、轮值主持、议题与请假等事项的零散同步。主要信息：楼梯口同步会挪到上午；后门参会不用签到；B区参会人不发言；打印区靠门那排轮值主持下次轮到22号；北门时间只改过一次、定在20点；南门同步会只谈进度、会议室要提前订且周4没空；窗边结语最后14句多`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0]：`[分层摘要 seq=1..250 level=0 标题=会议室安排与轮值主持事项汇总] 群内多人（老王、苏姐、小周、阿杰、大刘、林可、小满、阿明）陆续同步各区域会议室、议题卡片、轮值主持、纪要、请假与时长等安排，助手逐条回应。主要信息：连廊轮值主持下次轮到15号、顺序已定；窗边轮值主持下次轮到9号；打印区轮值主持下次轮到13号；北门轮值主持下次轮到10号。议`
  - used `raw_chunks` seq=[[10, 10]] 命中要点=[]：`[群消息原文 seq=10..10 chunk=0656d3fd9b081f0e6bb8454cc164a07f] 【助手】明白，我这边补待办。我先看看时间。`
  - used `raw_chunks` seq=[[24, 24]] 命中要点=[]：`[群消息原文 seq=24..24 chunk=43725cfb6084ecc55e9f751be3e90d7c] 【助手】收到，我这边也轮过。我先看看时间。`
  - used `raw_chunks` seq=[[27, 27]] 命中要点=[]：`[群消息原文 seq=27..27 chunk=b73ce60adffdc9c681b5193dd48b77c1] [U3 小周] 休息区的时间定在16点，先这么讲。我可以顺带问一下行政。`
- **证据链结论**：支持层 = **group_memory**；摘要树存储覆盖全部要点=**False**，摘要树实际进入 prompt 证据覆盖全部要点=**False**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`合并请求至少需要 2 位评审人通过，并且需在 24 小时内响应。`；规则 3/3，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 370ms，prompt_tokens=2888。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条 owner 记忆样本；历史/摘要树/分块均无完整规则，唯一支持层是 owner 记忆（真实 API 写入）；产品无记忆面板 UI，未验证面板交互。
- 本轴下一步：1) 补所有者记忆管理面板 UI 端到端验证（当前仅真实 API 写入）与面板只读保护检查。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
