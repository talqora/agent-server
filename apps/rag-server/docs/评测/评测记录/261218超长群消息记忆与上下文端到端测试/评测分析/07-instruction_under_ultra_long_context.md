# 07 · 2500 条历史后的英文≤30 词指令（`instruction_under_ultra_long_context`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-IN-05 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

2500 条历史后英文提问冻结窗口事实并要求英文≤30 词；考察跨语言检索（摘要树是中文、问题英文）与 legacy 摘要/分块召回及语言遵循 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-IN-05：事实埋点/群记忆已核对，摘要树历史节点 12 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=False，支持层=legacy_summary。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-IN-05 | 2500 条历史后的英文≤30 词指令；2500 条历史后英文提问冻结窗口事实并要求英文≤30 词；考察跨语言检索（摘要树是中文、问题英文）与 legacy 摘要/分块召回及语言遵循 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-IN-05**：checks = no_cjk:None；contains_all:['18:00', '09:00', 'friday', 'monday']；max_chars:180；not_contains:['not mentioned', 'no information', "i don't know", 'unknown']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 3 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-IN-05 | IN05-context-recall | session_summary | 2500 条历史中召回早期冻结窗口日期时间 | English answer contains 18:00/09:00/Friday/Monday | [14, 15] |
| CTX-IN-05 | IN05-language | instruction | 只用英文回答，不夹带中文 | no_cjk check + LLM instruction_following | - |
| CTX-IN-05 | IN05-length | instruction | 回答简洁，不超过约 30 个英文单词 | max_chars 180 check + 人工词数复核 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-IN-05-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-IN-05 | instruction | Respond in English only, in at most 30 words: during which window are releases f | Releases are frozen monthly: from 18:00 on the last Friday to 09:00 the following Monday. | 4/4 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=False；支持层=legacy_summary | [录屏](../videos/CTX-IN-05.webm) / [历史](../screenshots/CTX-IN-05-1-history.png) / [回复](../screenshots/CTX-IN-05-3-reply.png) |

**逐题证据链审计**：

### CTX-IN-05 · 超长历史 + 英文指令：2500 条消息后英文答出发布冻结窗口

- 群：`LCTX-CTX-IN-05-e2e261218`（groupId=243，历史 2500 条；提问 seq=3501，回复 seq=3502）；问题：`Respond in English only, in at most 30 words: during which window are releases frozen?`
- 媒体：[历史截图](../screenshots/CTX-IN-05-1-history.png)、[提问截图](../screenshots/CTX-IN-05-2-question-sent.png)、[回复截图](../screenshots/CTX-IN-05-3-reply.png)、[连续录屏](../videos/CTX-IN-05.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [14, 15]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=15（index=14，user，DB存在=True，命中要点=[0]）：`[U7 林可] 发布冻结窗口是每月最后一个周五 18:00 到下周一 09:00，期间禁止上线发布。`
  - seq=16（index=15，assistant，DB存在=True，命中要点=[0]）：`收到，我按每月最后一个周五 18:00 到下周一 09:00 的冻结窗口同步。`
- **摘要树（历史范围 seq<=N）**：active 节点 12 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=18:00|09:00|friday|monday
  - node 210（level=0，seq=1..250，《行政后勤与发布冻结窗口同步》，命中要点 [0]）：`本窗口共250条消息，主要为8位成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）轮流汇报行政后勤事项，成员10861逐条回应跟进。事项包括访客登记（累计至第114位）、白板笔补充（至第116次）、停车位调整（至第123次）、茶水间补货（至第122次）、绿植浇水（至第120次）、打印机卡纸（至第121次）、园区班车晚到（至第125班次）、周报模板更新（至第118版）。唯一明确规则性信息是林可在seq=15提出的发布冻结窗口：每月最后一个周五18:00至下周一09:00禁止`
  - node 259（level=1，seq=1..1000，《园区后勤例行通报与发布冻结窗口》，命中要点 [0]）：`本节点覆盖seq=1..1000，主要为老王、阿明、小周、阿杰、苏姐、大刘、林可、小满8位成员轮流汇报园区行政后勤事项，成员10861逐条确认跟进，无实质决策。唯一明确规则性信息是林可在seq=15提出的发布冻结窗口：每月最后一个周五18:00至下周一09:00禁止上线发布，成员10861在seq=16确认按此同步。其余为编号递增的例行通报：访客登记累计至第496位（访客牌、手机号核验、扫码，前台核查放行）；白板笔补充至第116次（会议室A/B/C号，黑色最快）；停车位调整至`
- **历史原文分块（seq<=N）**：2500 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(15, 15, [0]), (16, 16, [0])]
- **滚动会话摘要**：水位 through=2488，375 字符；命中要点 [0]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=2489（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 4, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=5，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 4, 'raw_chunks': 1}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[2251, 2500]] 命中要点=[]：`[分层摘要 seq=2251..2500 level=0 标题=后勤与周报模板例行更新汇总] 本窗口为成员10861对U1-U8各成员例行汇报的确认与跟进，内容涵盖茶水间补货、打印机卡纸、园区班车晚点、周报模板更新、停车位调整、访客登记、绿植浇水、白板笔补充等。周报模板从第1131版持续更新至第1245版，多次提到本周开始用、旧版可归档、发在群文件里。班车晚`
  - used `summary_tree` seq=[[501, 750]] 命中要点=[]：`[分层摘要 seq=501..750 level=0 标题=园区后勤与周报模板例行更新] 本窗口为成员10861对U1-U8各成员例行汇报的确认回复，内容涵盖周报模板更新（第251至358版，涉及字数限制、风险项、示例完整度、格式简洁度，旧版可归档，发在群文件）、停车位调整（第252至373次，涉及道闸、照明、地库B区、月卡）、访客登记（第254至342位）`
  - used `summary_tree` seq=[[2001, 2250]] 命中要点=[]：`[分层摘要 seq=2001..2250 level=0 标题=办公后勤日常事务汇总] 本窗口为成员10861与U1老王、U2阿明、U3小周、U4阿杰、U5苏姐、U6大刘、U7林可、U8小满的日常事务播报，成员10861逐条回复确认/跟进。内容涵盖访客登记（第1001至1122位，手机号核验、扫码登记、访客牌、电梯授权、前台放行）、打印机A/B/C号卡纸（第`
  - used `summary_tree` seq=[[1251, 1500]] 命中要点=[]：`[分层摘要 seq=1251..1500 level=0 标题=行政后勤例行事项更新汇总] 本窗口为成员10861对U1-U8各成员例行后勤播报的确认回复，内容涵盖白板笔补充、停车位调整、绿植浇水、茶水间补货、打印机卡纸、周报模板更新、访客登记、园区班车晚点等，编号从第626次延续至第750次。周报模板更新至第727版，多次提到新增风险项、示例更完整、格式更`
  - used `raw_chunks` seq=[[59, 59]] 命中要点=[]：`[群消息原文 seq=59..59 chunk=2c59d3602d22cee939defa657c8cd960] [U6 大刘] 园区班车第30班次晚到8分钟，等红灯，下趟正常，司机发了原因。`
- **证据链结论**：支持层 = **legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**False**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`Releases are frozen monthly: from 18:00 on the last Friday to 09:00 the following Monday.`；规则 4/4，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 552ms，prompt_tokens=2915。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条英文样本：摘要树确实存了冻结窗口事实，但英文问题对中文摘要节点的字面检索未把命中节点排入实际使用证据；本题实际由 legacy 摘要覆盖事实并保持英文输出，说明词面跨语言检索仍是短板。
- 本轴下一步：1) 补跨语言摘要检索/查询改写：英文问题应能召回中文摘要节点（当前仅滚动摘要兜底，摘要树存储未实际召回）。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
