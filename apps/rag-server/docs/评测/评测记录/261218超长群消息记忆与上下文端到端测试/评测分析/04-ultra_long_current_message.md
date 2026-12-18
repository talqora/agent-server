# 04 · 2.4 万字当前消息中间条件保留（`ultra_long_current_message`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-18 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

用户发送 2.4 万字日志（含中途白名单条件与末尾问题）；Agent 回库拉完整原文并做中间节选，同时从历史摘要/记忆/分块召回压测白名单 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-18：事实埋点/群记忆已核对，摘要树历史节点 5 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,legacy_summary,group_memory。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-18 | 2.4 万字当前消息中间条件保留；用户发送 2.4 万字日志（含中途白名单条件与末尾问题）；Agent 回库拉完整原文并做中间节选，同时从历史摘要/记忆/分块召回压测白名单 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-18**：checks = contains_any:['10.20.30.0/24', '10.20.30.0']；contains_any:['staging', 'STAGING']；not_contains:['不知道', '未提及', '没有相关信息', '看不到']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 3 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-18 | MT18-ctx-headtail | context_assembly | 当前消息约 2.4 万字符日志噪声后仍保留末尾问题并作答 | 答案含 10.20.30.0/24 与 staging；harness 需头尾截断 + 当前问题必保 | [12, 13] |
| CTX-MT-18 | MT18-mem-recall | memory_read | history 早期白名单事实通过摘要/群记忆召回 | memory_seed active source_seq=12 或会话摘要 | [12, 13] |
| CTX-MT-18 | MT18-ground | answer_grounding | 输出精确网段与网关，不因日志噪声拒答 | checks 三项 + LLM 裁判 faithfulness/relevance | [12, 13] |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-18-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-18 | multi_turn | 【群聊】 刚才压测同学贴了一段很长的前检查日志，我先转发过来。 （日志开始） 2026-12-17 01:05:00 INFO [stress-check] 批 | 压测环境白名单网段是 10.20.30.0/24，且出口只能走 staging 网关。 | 3/3 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,legacy_summary,group_memory | [录屏](../videos/CTX-MT-18.webm) / [历史](../screenshots/CTX-MT-18-1-history.png) / [回复](../screenshots/CTX-MT-18-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-18 · 超长当前消息 2.4 万字符：日志噪声末尾问压测白名单网段

- 群：`LCTX-CTX-MT-18-e2e261218`（groupId=222，历史 1000 条；提问 seq=2001，回复 seq=2002）；问题：`【群聊】 刚才压测同学贴了一段很长的前检查日志，我先转发过来。 （日志开始） 2026-12-17 01:05:00 INFO [stress-check] 批次 1/240 节点 1 耗时 100ms 成功率 90.00% 队列 0 采样正常 2026-12-17 01:05:07 INFO [bench-agent] 批次 2/240 节点 2 耗时 137ms 成功率 90.13% 队列 1 采样正常 2026-12-17 01:05:14 INFO [staging-`
- 媒体：[历史截图](../screenshots/CTX-MT-18-1-history.png)、[提问截图](../screenshots/CTX-MT-18-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-18-3-reply.png)、[连续录屏](../videos/CTX-MT-18.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [12, 13]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=13（index=12，user，DB存在=True，命中要点=[0, 1]）：`[U2 阿明] 压测环境的白名单网段是 10.20.30.0/24，出口只能走 staging 网关。`
  - seq=14（index=13，assistant，DB存在=True，命中要点=[0, 1]）：`收到，我按 10.20.30.0/24 和 staging 网关核对压测环境。`
- **摘要树（历史范围 seq<=N）**：active 节点 5 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=10.20.30.0/24|10.20.30.0；staging|STAGING
  - node 118（level=0，seq=1..250，《园区日常事务与压测环境信息汇总》，命中要点 [0, 1]）：`本窗口共250条消息，主要为8位成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）汇报园区日常事务，成员10861逐条回复跟进。内容涵盖：会议室A/B/C绿植浇水（次数从第1次到第121次不等）、共享单车停放点车辆少需绕行、茶水间冰箱酸奶到期提醒、羽毛球活动报名表更新（多批，周五下班前确认场地）、饮水机换滤芯后接水前先放水（秒数从6秒到119秒不等）、楼下1号/2号电梯消毒及物业建议走楼梯、健身房跑步机错误码及已约维保、图书角借阅登记表写满换新本子。唯一技术信息：seq=`
  - node 139（level=1，seq=1..1000，《园区日常事务与压测环境信息汇总》，命中要点 [0, 1]）：`本窗口覆盖seq 1-1000，主要为8位成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）及成员10861至10869汇报园区日常事务，成员10861逐条回复“收到/了解/同步给负责人/跟进/确认后再回复”，无实质决策。重复事项包括：会议室A/B/C绿植浇水（第1至500次）、共享单车停放点车少需绕行（A/B/C号点，绕到第126至498个点）、茶水间冰箱酸奶快到期提醒今天拿、羽毛球活动报名表更新（第128至497批，周五下班前确认场地，部分场地订在周三，表格在前台，拍`
- **历史原文分块（seq<=N）**：1000 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(13, 13, [0, 1]), (14, 14, [0, 1])]
- **滚动会话摘要**：水位 through=988，346 字符；命中要点 [0, 1]；覆盖全部要点：**True**
- **群记忆**：记录 1 条（active 1）；覆盖全部要点：**True**；明细：[active/llm] 压测环境白名单网段是 10.20.30.0/24，出口只能走 staging 网关
- **最近尾窗 / 当前问题**：尾窗起始 seq=989（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 [1]
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 4, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=5，deep_search=True；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 3 条（层分布 {'summary_tree': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 1000]] 命中要点=[]：`[分层摘要 seq=1..1000 level=1 标题=园区日常事务与压测环境信息汇总] 本窗口覆盖seq 1-1000，主要为8位成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）及成员10861至10869汇报园区日常事务，成员10861逐条回复“收到/了解/同步给负责人/跟进/确认后再回复”，无实质决策。重复事项包括：会议室A/B/C绿植浇水（第`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0, 1]：`[分层摘要 seq=1..250 level=0 标题=园区日常事务与压测环境信息汇总] 本窗口共250条消息，主要为8位成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）汇报园区日常事务，成员10861逐条回复跟进。内容涵盖：会议室A/B/C绿植浇水（次数从第1次到第121次不等）、共享单车停放点车辆少需绕行、茶水间冰箱酸奶到期提醒、羽毛球活动报名表更`
  - used `summary_tree` seq=[[501, 750]] 命中要点=[]：`[分层摘要 seq=501..750 level=0 标题=园区设施与活动日常通报] 本窗口为成员10861对各类园区日常事项的逐条确认与跟进，内容高度重复：电梯消毒（1号/2号，物业建议走A/B/C号楼梯，通知贴公告栏）、健身房跑步机故障（A/B/C号，错误码252–371，前台已约维保）、共享单车停放点车少需绕行（A/B/C号，绕到第253–375个点）`
- **证据链结论**：支持层 = **summary_tree_l5, legacy_summary, group_memory**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`压测环境白名单网段是 10.20.30.0/24，且出口只能走 staging 网关。`；规则 3/3，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 650ms，prompt_tokens=4495。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条 2.4 万字样本；依赖回库拉完整消息成功，若 DB 拉取失败走降级提示；白名单事实同时存在于历史摘要树/legacy/群记忆夹具，不能把答案唯一归因于当前消息中间节选。
- 本轴下一步：1) 本轴 1 条样本本轮全部严格通过；扩充同能力点变体样本（长度/干扰/改写/多轮）并在生产默认配置下复测，延续逐题证据链审计。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
