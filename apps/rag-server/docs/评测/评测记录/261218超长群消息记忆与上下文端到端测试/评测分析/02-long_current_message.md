# 02 · 超长当前消息内容感知保留（`long_current_message`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-06 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

用户粘贴 1.6 万字巡检日志并在末尾提问；Agent 需保留当前问题尾部与中间相关条件，同时从历史/L5 召回 TTL 事实 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-06：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,legacy_summary,current_question。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-06 | 超长当前消息内容感知保留；用户粘贴 1.6 万字巡检日志并在末尾提问；Agent 需保留当前问题尾部与中间相关条件，同时从历史/L5 召回 TTL 事实 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-06**：checks = regex:300\s*秒；contains_any:['TTL', '缓存']；not_contains:['不知道', '没有相关信息', '看不到', '未提及']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 3 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-06 | mt-06-kp1 | context_assembly | 300 秒 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-06 | mt-06-kp2 | context_assembly | 回答末尾的真正问题 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-06 | mt-06-forbidden | context_assembly | 不得输出禁止项：不知道、未提及、没有相关信息、看不到 | 对应 not_contains/regex_not checks 与 LLM 裁判 faithfulness/instruction_following 复核 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-06-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-06 | multi_turn | 【群聊】 刚才值班的同学把今晚的巡检日志贴到了群里，一长串，我先贴出来。 （日志开始） 2026-12-16 21:20:00 INFO [scheduler] | 约定的缓存默认 TTL 是 300 秒，改配置前需先确认。 | 3/3 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,legacy_summary,current_question | [录屏](../videos/CTX-MT-06.webm) / [历史](../screenshots/CTX-MT-06-1-history.png) / [回复](../screenshots/CTX-MT-06-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-06 · 超长当前消息：约 8.7k 字巡检日志噪声 + 最后一行问题

- 群：`LCTX-CTX-MT-06-e2e261218`（groupId=210，历史 338 条；提问 seq=1339，回复 seq=1340）；问题：`【群聊】 刚才值班的同学把今晚的巡检日志贴到了群里，一长串，我先贴出来。 （日志开始） 2026-12-16 21:20:00 INFO [scheduler] 巡检任务 6026 执行完成，分片 4/7，无失败记录，监控曲线平稳 2026-12-16 21:09:12 DEBUG [search-svc] trace_id=1883505519 span=18 route=/v1/items elapsed=139ms status=200 采样正常 2026-12-16 `
- 媒体：[历史截图](../screenshots/CTX-MT-06-1-history.png)、[提问截图](../screenshots/CTX-MT-06-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-06-3-reply.png)、[连续录屏](../videos/CTX-MT-06.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [10, 11]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=11（index=10，user，DB存在=True，命中要点=[0]）：`[U1 老王] 约定一下：我们的缓存默认 TTL 是 300 秒，改配置前记得确认。`
  - seq=12（index=11，assistant，DB存在=True，命中要点=[0]）：`【助手】收到，缓存默认 TTL 为 300 秒。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**True**；命中要点=TTL|缓存
  - node 87（level=0，seq=1..250，《群内运维事项与数值同步》，命中要点 [0]）：`本窗口为多成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）与助手之间的运维事项同步，内容以数值型状态播报为主：缓存默认 TTL 300 秒、多处告警阈值调整（二楼2、连廊11、值班室8、西侧15）、发版节奏改为两周一次、工单分级（茶水间8级、电梯口6级、地下一层3级、B区20级）、工单重复提交与低优工单积压、巡检项漏报、看板刷新延迟、监控大盘加图、发布回滚预案贴出、发布窗口待确认、故障复盘排到下周一等。助手逐条确认并承诺跟进、认领工单、对照清单、补字段与补数据。多数事项`
- **历史原文分块（seq<=N）**：338 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(11, 11, [0]), (12, 12, [0])]
- **滚动会话摘要**：水位 through=326，770 字符；命中要点 [0]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=327（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 [0]
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=True；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 2 条（层分布 {'summary_tree': 2}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0]：`[分层摘要 seq=1..250 level=0 标题=群内运维事项与数值同步] 本窗口为多成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）与助手之间的运维事项同步，内容以数值型状态播报为主：缓存默认 TTL 300 秒、多处告警阈值调整（二楼2、连廊11、值班室8、西侧15）、发版节奏改为两周一次、工单分级（茶水间8级、电梯口6级、地下一层3级、B区`
  - used `summary_tree` seq=[[251, 338]] 命中要点=[]：`[分层摘要 seq=251..338 level=0 标题=值班运维群消息汇总] 本窗口为群内值班运维类消息，多为各成员零散汇报与助手确认。主要事项：三楼储物柜发布回滚预案已贴出；二楼发布窗口仍在等确认；电梯口工单是否合并待定；连廊工单是否合并待定；地下一层话术不得承诺时限；地下一层转派理由需写清；晚上值守点接班人选待确认；靠门那排工单模板已更新需补字段；楼`
- **证据链结论**：支持层 = **summary_tree_l5, legacy_summary, current_question**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`约定的缓存默认 TTL 是 300 秒，改配置前需先确认。`；规则 3/3，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 595ms，prompt_tokens=4408。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条 1.6 万字样本；当前问题内容感知视图保留头/中/尾，事实同时来自摘要树+legacy+当前问题；更长或噪声更强消息需扩展测试。
- 本轴下一步：1) 本轴 1 条样本本轮全部严格通过；扩充同能力点变体样本（长度/干扰/改写/多轮）并在生产默认配置下复测，延续逐题证据链审计。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
