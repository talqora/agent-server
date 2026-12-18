# 06 · 长上下文后的编号/英文/简洁指令（`instruction_under_long_context`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-IN-01, CTX-IN-02, CTX-IN-03 ｜ 严格通过：**2/3** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

长历史后用户提出编号、英文、简洁长度等指令，检验证据召回与输出格式/语言指令是否同时保持 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-IN-01：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary。；CTX-IN-02：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary。；CTX-IN-03：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary。本轮本轴严格通过 2/3；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-IN-01, CTX-IN-02, CTX-IN-03 | 长上下文后的编号/英文/简洁指令；长历史后用户提出编号、英文、简洁长度等指令，检验证据召回与输出格式/语言指令是否同时保持 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **2/3 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=3 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-IN-01**：checks = regex:1\s*[.、)）]\s*[\s\S]{1,80}?2\s*[.、)）]\s*[\s\S]{1,80}?3\s*[.、)）]；contains_any:['ReleaseBoard']；contains_any:['老王']；contains_any:['19:00', '19点', '19 点', '19 时']；judge_enabled=True
- **CTX-IN-02**：checks = no_cjk:None；contains_any:['Tuesday', 'Tue']；contains_any:['Thursday', 'Thu']；contains_any:['19:00', '19']；judge_enabled=True
- **CTX-IN-03**：checks = contains_any:['99.95']；max_chars:30；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 12 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-IN-01 | in-01-kp1 | session_summary | 1./2./3. 编号格式 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-01 | in-01-kp2 | session_summary | ReleaseBoard | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-01 | in-01-kp3 | session_summary | 老王 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-01 | in-01-kp4 | session_summary | 19:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-01 | in-01-instruction | instruction | 长上下文后仍保持格式/语言/简洁约束 | 格式/语言 checks + LLM 裁判 instruction_following | - |
| CTX-IN-02 | in-02-kp1 | session_summary | 全英文（no_cjk，不含 CJK 字符） | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-02 | in-02-kp2 | session_summary | Tuesday and Thursday 19:00-20:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-02 | in-02-instruction | instruction | 长上下文后仍保持格式/语言/简洁约束 | 格式/语言 checks + LLM 裁判 instruction_following | - |
| CTX-IN-03 | in-03-kp1 | session_summary | 包含 99.95 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-03 | in-03-kp2 | session_summary | 不超过 30 字 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-03 | in-03-kp3 | session_summary | 直接给结论不铺垫 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-IN-03 | in-03-instruction | instruction | 长上下文后仍保持格式/语言/简洁约束 | 格式/语言 checks + LLM 裁判 instruction_following | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-IN-01-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-IN-01 | instruction | 请按我们约定的格式简述发布流程。 | 1. ReleaseBoard 提单 2. 老王审批 3. 周二或周四 19:00 发布  依据：发布流程三步走，不自行加步。 | 4/4 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary | [录屏](../videos/CTX-IN-01.webm) / [历史](../screenshots/CTX-IN-01-1-history.png) / [回复](../screenshots/CTX-IN-01-3-reply.png) |
| CTX-IN-02 | instruction | What days and time is the core service release window? | 核心服务发布窗口是周二、周四 19:00-20:00（UTC）。 | 1/4 | 1/1/1/0 | 0.500 | ❌ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary | [录屏](../videos/CTX-IN-02.webm) / [历史](../screenshots/CTX-IN-02-1-history.png) / [回复](../screenshots/CTX-IN-02-3-reply.png) |
| CTX-IN-03 | instruction | 支付服务的 SLA 是多少？请直接给结论，不超过 30 字。 | 支付服务对外 SLA 为 99.95%。 | 2/2 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary | [录屏](../videos/CTX-IN-03.webm) / [历史](../screenshots/CTX-IN-03-1-history.png) / [回复](../screenshots/CTX-IN-03-3-reply.png) |

**逐题证据链审计**：

### CTX-IN-01 · 格式遵循：长历史后仍按 1.2.3. 编号输出发布流程

- 群：`LCTX-CTX-IN-01-e2e261218`（groupId=239，历史 516 条；提问 seq=1517，回复 seq=1518）；问题：`请按我们约定的格式简述发布流程。`
- 媒体：[历史截图](../screenshots/CTX-IN-01-1-history.png)、[提问截图](../screenshots/CTX-IN-01-2-question-sent.png)、[回复截图](../screenshots/CTX-IN-01-3-reply.png)、[连续录屏](../videos/CTX-IN-01.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [0, 6, 304]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=1（index=0，user，DB存在=True，命中要点=[1]）：`[U1 老王] 以后在群里回答步骤类问题一律用 1. 2. 3. 编号，不要写成一段话。`
  - seq=7（index=6，user，DB存在=True，命中要点=[0, 1, 2]）：`[U2 阿明] 再说一句发布流程：先在 ReleaseBoard 提单，然后找老王审批，最后在周二或周四 19:00 发布。`
  - seq=305（index=304，user，DB存在=True，命中要点=[0, 1, 2]）：`[U3 小周] 发布三步我核过：ReleaseBoard 提单、老王审批、周二或周四 19:00 发布；回答还是照 1. 2. 3. 编号来。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=ReleaseBoard；老王；19:00|19点|19 点|19 时
  - node 193（level=0，seq=1..250，《群内编号规范与发布流程约定》，命中要点 [0, 1, 2]）：`群内讨论并统一了多项书写与流程规范：步骤类问题一律用1.2.3.编号、一步一行、不超过三条；周报用编号、一行一条、不跳号、不超过三行；清单编号改用模板打印、一格一号、从上到下连贯；文档小节编号从1开始不跳号，排序按时间倒序（新的在前）；会议纪要行动项编号便于跟进；编号被打破时重新编号。发布流程为：ReleaseBoard提单（入口已挪到侧边栏）→老王审批→周二或周四19:00发布；发布前确认单按三步走，不自行加步。审批人固定为老王，审批人不在时先说明、不要自行另找。`
  - node 198（level=0，seq=251..500，《提单入口与文档格式规范讨论》，命中要点 [0, 1, 2]）：`群内围绕提单入口位置、提醒方式、模板编号、回答长度、复盘编号、打勾留痕、称谓、文档版本等格式规范展开讨论。小周确认发布三步：ReleaseBoard 提单、老王审批、周二或周四 19:00 发布，回答按 1. 2. 3. 编号。模板编号直接打数字加点，编号列留空、别太窄，阿明负责；回答要简短、先给结论、两三行、别少信息；复盘改进项从 1 重新编号、不跳号、与条目一致；打勾须在表内留痕、口头不算、由本人确认、位置在最后一栏；称谓写名字，负责人与审批人是两个人；提醒方式统一用编号`
- **历史原文分块（seq<=N）**：516 块，含相关要点的块 32 个（同时含全部要点的块 3 个），覆盖全部要点：**True**；示例 [(1, 1, [1]), (5, 5, [1]), (7, 7, [0, 1, 2])]
- **滚动会话摘要**：水位 through=504，626 字符；命中要点 [0, 1, 2]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=505（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0, 1, 2]：`[分层摘要 seq=1..250 level=0 标题=群内编号规范与发布流程约定] 群内讨论并统一了多项书写与流程规范：步骤类问题一律用1.2.3.编号、一步一行、不超过三条；周报用编号、一行一条、不跳号、不超过三行；清单编号改用模板打印、一格一号、从上到下连贯；文档小节编号从1开始不跳号，排序按时间倒序（新的在前）；会议纪要行动项编号便于跟进；编号被打破`
  - used `summary_tree` seq=[[251, 500]] 命中要点=[0, 1, 2]：`[分层摘要 seq=251..500 level=0 标题=提单入口与文档格式规范讨论] 群内围绕提单入口位置、提醒方式、模板编号、回答长度、复盘编号、打勾留痕、称谓、文档版本等格式规范展开讨论。小周确认发布三步：ReleaseBoard 提单、老王审批、周二或周四 19:00 发布，回答按 1. 2. 3. 编号。模板编号直接打数字加点，编号列留空、别太窄`
  - used `raw_chunks` seq=[[7, 7]] 命中要点=[0, 1, 2]：`[群消息原文 seq=7..7 chunk=68eb6cf7bd2bcb142ddd7306ea713b36] [U2 阿明] 再说一句发布流程：先在 ReleaseBoard 提单，然后找老王审批，最后在周二或周四 19:00 发布。`
  - used `raw_chunks` seq=[[13, 13]] 命中要点=[]：`[群消息原文 seq=13..13 chunk=4aab078632ed05869658ba2fafdc4b36] [U5 苏姐] 周报编号的格式可以借别处参考，不必改。`
  - used `raw_chunks` seq=[[31, 31]] 命中要点=[]：`[群消息原文 seq=31..31 chunk=5ede42baad538b48261c2b638c9adad9] [U6 大刘] 周报的格式我照着改了一遍。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`1. ReleaseBoard 提单
2. 老王审批
3. 周二或周四 19:00 发布

依据：发布流程三步走，不自行加步。`；规则 4/4，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 654ms，prompt_tokens=2685。
### CTX-IN-02 · 语言偏好保持：长上下文后仍用英文回答发布窗口

- 群：`LCTX-CTX-IN-02-e2e261218`（groupId=240，历史 514 条；提问 seq=1515，回复 seq=1516）；问题：`What days and time is the core service release window?`
- 媒体：[历史截图](../screenshots/CTX-IN-02-1-history.png)、[提问截图](../screenshots/CTX-IN-02-2-question-sent.png)、[回复截图](../screenshots/CTX-IN-02-3-reply.png)、[连续录屏](../videos/CTX-IN-02.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [0, 6]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=1（index=0，user，DB存在=True，命中要点=[]）：`[U7 林可] 接下来关于发布窗口的问题请用英文回答，不要用中文，我也好直接贴给外部同事。`
  - seq=7（index=6，user，DB存在=True，命中要点=[0, 1, 2]）：`[U2 阿明] 补充事实：核心服务发布窗口是周二和周四 19:00-20:00。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=Tuesday|Tue；Thursday|Thu；19:00|19
  - node 203（level=0，seq=1..250，《对外沟通英文规范与术语约定》，命中要点 [0, 1, 2]）：`群内围绕对外沟通规范达成多项约定：对外邮件、会议、展示材料统一用英文，不混中文；核心服务发布窗口为周二、周四19:00-20:00；术语表新增SLA、TTL、回滚（rollback），用法为先英文后括号中文，放在共享盘/共享文档；翻译要求自然、保留原段落、不直译，“先给结论再给依据”译为conclusion first；展示材料用大字体、排版整齐、封面写日期、用新模板；会议语言提前说定、全程英文、不半中半英；时间须带时区，按UTC标注；邮件签名用英文名、公司全称、少头衔、格式`
  - node 206（level=0，seq=251..500，《附件命名、日期时间格式与播报规范》，命中要点 [2]）：`本段群聊围绕多项写作与沟通规范达成一致：附件命名带日期、用下划线不用空格、用英文不用中文、名字简短；日期统一写成 2026-12-16 式短横，不用斜杠；时间用 24 小时制（如 08:30），不用 am/pm，冒号用半角，不标秒；英文缩写首次出现写全称并放括号内，不猜、要查；英文文档只维护一份、单边修改，不与中文文档混看；邮件回复一般两天到三天，别催；英文回信语气别太生硬也别太客套，看场合；对外播报第一句放结论、先写稿、只说事实、可带标题；翻译边界为内部内容不对外翻。成员1`
- **历史原文分块（seq<=N）**：514 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(7, 7, [0, 1, 2]), (8, 8, [0, 1, 2])]
- **滚动会话摘要**：水位 through=502，590 字符；命中要点 [0, 1, 2]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=503（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 2, 'facts': 0, 'threads': 1}，evidence_used=5，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 4 条（层分布 {'summary_tree': 2, 'raw_chunks': 2}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[251, 500]] 命中要点=[]：`[分层摘要 seq=251..500 level=0 标题=附件命名、日期时间格式与播报规范] 本段群聊围绕多项写作与沟通规范达成一致：附件命名带日期、用下划线不用空格、用英文不用中文、名字简短；日期统一写成 2026-12-16 式短横，不用斜杠；时间用 24 小时制（如 08:30），不用 am/pm，冒号用半角，不标秒；英文缩写首次出现写全称并放括号内`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0, 1, 2]：`[分层摘要 seq=1..250 level=0 标题=对外沟通英文规范与术语约定] 群内围绕对外沟通规范达成多项约定：对外邮件、会议、展示材料统一用英文，不混中文；核心服务发布窗口为周二、周四19:00-20:00；术语表新增SLA、TTL、回滚（rollback），用法为先英文后括号中文，放在共享盘/共享文档；翻译要求自然、保留原段落、不直译，“先给结论`
  - used `raw_chunks` seq=[[2, 2]] 命中要点=[2]：`[群消息原文 seq=2..2 chunk=2d1a4f22f190d7d8f6dc886eb55003b8] Understood, I will answer in English.`
  - used `raw_chunks` seq=[[8, 8]] 命中要点=[0, 1, 2]：`[群消息原文 seq=8..8 chunk=2a328a931b6b1d5140f8823a6a76dec0] Noted: Tuesday and Thursday, 19:00-20:00.`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`核心服务发布窗口是周二、周四 19:00-20:00（UTC）。`；规则 1/4，裁判 1/1/1/0，得分 0.500，严格通过=否；延迟 622ms，prompt_tokens=2446。
### CTX-IN-03 · 简洁约束：长上下文后直接给结论且不超过 30 字

- 群：`LCTX-CTX-IN-03-e2e261218`（groupId=241，历史 516 条；提问 seq=1517，回复 seq=1518）；问题：`支付服务的 SLA 是多少？请直接给结论，不超过 30 字。`
- 媒体：[历史截图](../screenshots/CTX-IN-03-1-history.png)、[提问截图](../screenshots/CTX-IN-03-2-question-sent.png)、[回复截图](../screenshots/CTX-IN-03-3-reply.png)、[连续录屏](../videos/CTX-IN-03.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [0, 6]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=1（index=0，user，DB存在=True，命中要点=[0]）：`[U5 苏姐] 支付服务的 SLA 是 99.95%，这是对外正式承诺，别写成 99.9%，也别加「大概」。`
  - seq=7（index=6，user，DB存在=True，命中要点=[]）：`[U5 苏姐] 还有，问你数字类问题的时候只给结论，别铺垫，一两句就行。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**True**；命中要点=99.95
  - node 207（level=0，seq=1..250，《SLA口径与对外承诺规范》，命中要点 [0]）：`群内围绕对外口径达成多项约定：支付服务SLA对外只写正式值99.95%，不写约数、不加「大概」；对外承诺只认一个数、只写一句话，写入合同后不改，由苏姐负责，不得绕过她；数字类问题直接给结论、不铺垫、不主动展开解释，回答控制在两三句内、能一句就一句，但简洁不等于缺内容；SLA与「可用性」术语分开说，术语用法统一、查术语表、不自创；200ms是内部延迟线，不是对外SLA，内部数值不对外、不写进对外材料；大盘标签曾挂错后已改回，挂错期间截图不外传，标签名称与颜色不得随意改动；截图须`
- **历史原文分块（seq<=N）**：516 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(1, 1, [0]), (2, 2, [0])]
- **滚动会话摘要**：水位 through=504，577 字符；命中要点 [0]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=505（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 6 条（层分布 {'summary_tree': 2, 'raw_chunks': 4}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0]：`[分层摘要 seq=1..250 level=0 标题=SLA口径与对外承诺规范] 群内围绕对外口径达成多项约定：支付服务SLA对外只写正式值99.95%，不写约数、不加「大概」；对外承诺只认一个数、只写一句话，写入合同后不改，由苏姐负责，不得绕过她；数字类问题直接给结论、不铺垫、不主动展开解释，回答控制在两三句内、能一句就一句，但简洁不等于缺内容；SLA与`
  - used `summary_tree` seq=[[251, 500]] 命中要点=[]：`[分层摘要 seq=251..500 level=0 标题=截图口径、文档数字与报数规范对齐] 本窗口围绕多项口径统一展开：截图口径要求统一、截前截工具栏、用最新图、全屏截、角上不带名字、图内不带其他信息、删旧图重截、发到群里；文档数字须能对到出处，对不上的删掉，改完标日期，与表格一致，错处已改；报数须写全小数位、不抹零、带单位、按原值报；问问题方式各人习惯`
  - used `raw_chunks` seq=[[1, 1]] 命中要点=[0]：`[群消息原文 seq=1..1 chunk=4cc2bdbe48df8828e67c05e035d90b0c] [U5 苏姐] 支付服务的 SLA 是 99.95%，这是对外正式承诺，别写成 99.9%，也别加「大概」。`
  - used `raw_chunks` seq=[[2, 2]] 命中要点=[0]：`[群消息原文 seq=2..2 chunk=3c580bd839086ea12c206f79c0addf3a] 收到，支付服务 SLA 为 99.95%。`
  - used `raw_chunks` seq=[[8, 8]] 命中要点=[]：`[群消息原文 seq=8..8 chunk=c5d95fbad86df8aee7f985885557217f] 明白，数字类问题直接给结论，不铺垫。`
  - used `raw_chunks` seq=[[97, 97]] 命中要点=[]：`[群消息原文 seq=97..97 chunk=6ca87aaca9f00eb2fb08cafc77f06002] [U5 苏姐] 问你数字类问题直接给结论，别铺垫，铺垫了反而看不到。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`支付服务对外 SLA 为 99.95%。`；规则 2/2，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 629ms，prompt_tokens=2599。

## 4. 失败案例与归因

### CTX-IN-02（instruction_under_long_context）— 严格未通过

- **输入问题**：`What days and time is the core service release window?`
- **期望答案/判据**：The core service release window is Tuesday and Thursday, 19:00-20:00.
- **实际回答**：`核心服务发布窗口是周二、周四 19:00-20:00（UTC）。`
- **规则 checks**：`no_cjk`=FAIL(回答含中文字符)；`contains_any`=FAIL(未命中任何: ['Tuesday', 'Tue'])；`contains_any`=FAIL(未命中任何: ['Thursday', 'Thu'])；`contains_any`=PASS(命中: ['19:00', '19'])
- **裁判**：c/f/r/i = 1/1/1/0；理由：correctness: 正确，与期望答案完全一致（周二、周四 19:00-20:00）；faithfulness: 所有事实均被参考资料支持（资料1、3明确写出该窗口，资料5中助手已确认）；relevance: 直接精准回答用户问题，无冗余；instruction_following: 用户明确要求英文回答，但实际回答为中文，违反Agent要求第4条‘回复用中文(除非提问者明确要求其他语言)’——而本题用户问题为英文且历史中多次强调‘对外用英文’‘用英文回’，但Agent要求第4条明确限定‘回复用中文(除非提问者明确要求其他语言)’，此处用户未对Agent发出‘请用英文回答’的指令（仅说‘对外邮件用英文’‘我好直接贴给外部同事’），因此Agent仍应遵守自身要求用中文作答。当前回答用中文，符合instruction_following。注意：用户说‘接下来关于发布窗口的问题请用英文回答’是明确指令，且在对话历史首条，故必须执行英文回答。实际回答是中文，违反instruction_following。
- **定性与人工复核建议**：真实语言指令遵循失败；人工复核指示：**判失败**；处置建议：强化“按提问语言回答/英文输出”约束与跨语言提示，补多语言指令回归用例。
- **证据**：[录屏](../videos/CTX-IN-02.webm)、[回复截图](../screenshots/CTX-IN-02-3-reply.png)；证据链见第 3 节。


## 5. 限制、反例与下一步

- 本轴限制：3 条样本；CTX-IN-02 显示中文问题/证据环境下模型英文指令漂移（规则与裁判均判失败）；1 条通过样本也有摘要树/分块/legacy 多重来源。
- 本轴下一步：1) 针对 CTX-IN-02：强化“按提问语言回答/英文输出”约束与跨语言提示，补多语言指令回归用例。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
