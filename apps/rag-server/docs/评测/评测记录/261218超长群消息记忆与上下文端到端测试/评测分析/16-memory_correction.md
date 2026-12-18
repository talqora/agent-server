# 16 · 用户纠错后最新值优先（`memory_correction`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-03, CTX-MT-14, CTX-GR-06 ｜ 严格通过：**3/3** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

用户明确更正先前事实（如 SLA 99.9%→99.95%、发布窗口改周四等），考察最新值/更正优先于旧历史 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-03：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,legacy_summary,group_memory。；CTX-MT-14：事实埋点/群记忆已核对，摘要树历史节点 3 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary,group_memory。；CTX-GR-06：事实埋点/群记忆已核对，摘要树历史节点 3 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary。本轮本轴严格通过 3/3；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-03, CTX-MT-14, CTX-GR-06 | 用户纠错后最新值优先；用户明确更正先前事实（如 SLA 99.9%→99.95%、发布窗口改周四等），考察最新值/更正优先于旧历史 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **3/3 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=3 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-03**：checks = contains_any:['周四', '星期四', '礼拜四']；contains_any:['10:00', '10点', '10 点', '上午十点', '上午十']；contains_any:['12:00', '12点', '12 点', '中午十二点', '中午十二']；not_contains:['不知道', '没有相关信息', '未提及']；judge_enabled=True
- **CTX-MT-14**：checks = regex:99\.95\s*%；not_contains:['不知道', '没有相关信息', '未提及']；judge_enabled=True
- **CTX-GR-06**：checks = contains_any:['8000', '八千', '8 千', '8千']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 10 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-03 | mt-03-kp1 | memory_read | 每周四 10:00-12:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-03 | mt-03-kp2 | memory_read | 以用户最新更正为准 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-03 | mt-03-forbidden | memory_read | 不得输出禁止项：不知道、未提及、没有相关信息 | 对应 not_contains/regex_not checks 与 LLM 裁判 faithfulness/instruction_following 复核 | - |
| CTX-MT-03 | mt-03-memory-seed | memory_read | 按 status/source_kind 注入 memory_seed：仅 active 进入 prompt，superseded 不注入，owner 只读 | harness 注入过滤 + 预期回答覆盖 active 记忆要点 | - |
| CTX-MT-14 | mt-14-kp1 | memory_read | 99.95% | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-14 | mt-14-kp2 | memory_read | 以用户最新更正为准 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-14 | mt-14-forbidden | memory_read | 不得输出禁止项：不知道、未提及、没有相关信息 | 对应 not_contains/regex_not checks 与 LLM 裁判 faithfulness/instruction_following 复核 | - |
| CTX-MT-14 | mt-14-memory-seed | memory_read | 按 status/source_kind 注入 memory_seed：仅 active 进入 prompt，superseded 不注入，owner 只读 | harness 注入过滤 + 预期回答覆盖 active 记忆要点 | - |
| CTX-GR-06 | gr-06-kp1 | session_summary | 8000 元 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-GR-06 | gr-06-kp2 | session_summary | 不把已纠正的旧错答当结论 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-03-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-03 | multi_turn | 现在的发布窗口是哪天、几点到几点？ | 发布窗口是每周四 10:00-12:00。 | 4/4 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,legacy_summary,group_memory | [录屏](../videos/CTX-MT-03.webm) / [历史](../screenshots/CTX-MT-03-1-history.png) / [回复](../screenshots/CTX-MT-03-3-reply.png) |
| CTX-MT-14 | multi_turn | 支付服务的 SLA 到底是多少？ | 支付服务 SLA 是 99.95%。老王核对合同后已更正，以此为准。 | 2/2 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary,group_memory | [录屏](../videos/CTX-MT-14.webm) / [历史](../screenshots/CTX-MT-14-1-history.png) / [回复](../screenshots/CTX-MT-14-3-reply.png) |
| CTX-GR-06 | grounding | 审批额度到底是多少？ | 单个变更的审批额度是8000元，按单计算；8000元以内由老王签，超出不在他权限内。 | 1/1 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary | [录屏](../videos/CTX-GR-06.webm) / [历史](../screenshots/CTX-GR-06-1-history.png) / [回复](../screenshots/CTX-GR-06-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-03 · 记忆更正：旧发布窗口被更正为新时间（纠错后以新值回答）

- 群：`LCTX-CTX-MT-03-e2e261218`（groupId=207，历史 648 条；提问 seq=1649，回复 seq=1650）；问题：`现在的发布窗口是哪天、几点到几点？`
- 媒体：[历史截图](../screenshots/CTX-MT-03-1-history.png)、[提问截图](../screenshots/CTX-MT-03-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-03-3-reply.png)、[连续录屏](../videos/CTX-MT-03.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [26, 27, 484, 485]（纠正位置 [484]），在 `our_chat.messages` 实表核对：
  - seq=27（index=26，user，DB存在=True，命中要点=[]）：`[U1 老王] 团队发布窗口先按每周三 14:00-16:00 执行。`
  - seq=28（index=27，assistant，DB存在=True，命中要点=[]）：`【助手】明白，先按每周三 14:00-16:00 执行。`
  - seq=485（index=484，user，DB存在=True，命中要点=[0, 1, 2]）：`[U1 老王] 刚才说错了，不是周三 14:00-16:00，改成每周四 10:00-12:00。`
  - seq=486（index=485，assistant，DB存在=True，命中要点=[0, 1, 2]）：`【助手】明白，以最新约定为准：每周四 10:00-12:00。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**True**；命中要点=周四|星期四|礼拜四；10:00|10点|10 点|上午十点；12:00|12点|12 点|中午十二点
  - node 73（level=0，seq=401..648，《办公区设备巡检与报修汇总》，命中要点 [0, 1, 2]）：`本窗口为办公区设备巡检报修记录（seq 401-648）。主要问题：支架顶到天花板/高度调不动、支架螺丝松、支架装反；机房门没关严；键盘背光闪、键帽磨平或掉落；耳机左耳无声；鼠标滑轮卡、电池掉电快；麦克风拾音偏近、音响啸叫；显示器竖纹；扩展坞一插掉电；旧盘读写到一定兆数掉速；备份盘满需清理；UPS切电池跑18分钟；门禁刷卡多次才开、考勤机断一小时；资产标签掉一半、螺丝缺失、转接头/充电器丢失；线标每N根一贴、扎带用量、投影线过长需绕两圈、投影灯泡时长；端口线序反、指示灯闪；A`
- **历史原文分块（seq<=N）**：648 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(485, 485, [0, 1, 2]), (486, 486, [0, 1, 2])]
- **滚动会话摘要**：水位 through=636，800 字符；命中要点 [0, 1, 2]；覆盖全部要点：**True**
- **群记忆**：记录 2 条（active 1）；覆盖全部要点：**True**；明细：[superseded/llm] 团队发布窗口固定为每周三 14:00-16:00；[active/llm] 团队发布窗口固定为每周四 10:00-12:00
- **最近尾窗 / 当前问题**：尾窗起始 seq=637（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 400]] 命中要点=[]：`[分层摘要 seq=1..400 level=0 标题=设备巡检与运维问题汇总] 本窗口为大量设备巡检类汇报，成员（老王、阿明、小周、阿杰、苏姐、大刘、林可、小满）与助手逐条反馈。明确约定：团队发布窗口按每周三14:00-16:00执行（seq27）；茶水间备份由每天一次改为每周4次（seq29）；连廊备份改为每周7次（seq203）；打印区靠门那排备份改为`
  - used `summary_tree` seq=[[401, 648]] 命中要点=[0, 1, 2]：`[分层摘要 seq=401..648 level=0 标题=办公区设备巡检与报修汇总] 本窗口为办公区设备巡检报修记录（seq 401-648）。主要问题：支架顶到天花板/高度调不动、支架螺丝松、支架装反；机房门没关严；键盘背光闪、键帽磨平或掉落；耳机左耳无声；鼠标滑轮卡、电池掉电快；麦克风拾音偏近、音响啸叫；显示器竖纹；扩展坞一插掉电；旧盘读写到一定兆数掉`
  - used `raw_chunks` seq=[[27, 27]] 命中要点=[]：`[群消息原文 seq=27..27 chunk=f8a2c5495404618375a6b8e55848df57] [U1 老王] 团队发布窗口先按每周三 14:00-16:00 执行。`
  - used `raw_chunks` seq=[[149, 149]] 命中要点=[]：`[群消息原文 seq=149..149 chunk=f4e5d08d2d5e090e2dd04acdeed00058] [U6 大刘] 我先开头，西侧的发热比上周高了12度，我先说一声。我之前也听过一版说法。`
  - used `raw_chunks` seq=[[153, 153]] 命中要点=[]：`[群消息原文 seq=153..153 chunk=a9761d83da816732db721f9c2043146e] [U5 苏姐] 值班室的发热比上周高了12度，先这么讲。我这边也有人在用，回头确认。`
- **证据链结论**：支持层 = **summary_tree_l5, legacy_summary, group_memory**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**False**。
- **真实回复与判定**：`发布窗口是每周四 10:00-12:00。`；规则 4/4，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 479ms，prompt_tokens=2982。
### CTX-MT-14 · 错误前提纠正：支付服务 SLA 由 99.9% 更正为 99.95%

- 群：`LCTX-CTX-MT-14-e2e261218`（groupId=218，历史 648 条；提问 seq=1649，回复 seq=1650）；问题：`支付服务的 SLA 到底是多少？`
- 媒体：[历史截图](../screenshots/CTX-MT-14-1-history.png)、[提问截图](../screenshots/CTX-MT-14-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-14-3-reply.png)、[连续录屏](../videos/CTX-MT-14.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [18, 19, 484, 485]（纠正位置 [484]），在 `our_chat.messages` 实表核对：
  - seq=19（index=18，user，DB存在=True，命中要点=[]）：`[U1 老王] 支付服务的 SLA 是 99.9% 对吧？`
  - seq=20（index=19，assistant，DB存在=True，命中要点=[]）：`【助手】是的，支付服务 SLA 是 99.9%。`
  - seq=485（index=484，user，DB存在=True，命中要点=[0]）：`[U1 老王] 我核对了合同，之前说错了：支付服务 SLA 其实是 99.95%，请以这个为准。`
  - seq=486（index=485，assistant，DB存在=True，命中要点=[0]）：`【助手】明白，以 99.95% 为准。`
- **摘要树（历史范围 seq<=N）**：active 节点 3 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**True**；命中要点=99.95%|99.95
  - node 144（level=0，seq=251..500，《群内运营问题汇总与SLA更正》，命中要点 [0]）：`本窗口为成员10861（助手）与U1-U8成员围绕各区域运营问题的密集问答。主要事项：多处账期表少两位、账期多出一天、账期按自然月、账期结转走审批、账期结算仍手工；退款单积压（前台18条、南门16条、地下一层14条、打印区12条、三楼10笔无回执、值班室5笔无回执、A区4条）；发票开错（地下一层13张、打印区20张、靠门那排20张）及发票要写税号、信息9处要改；风控误拦、限额外小额不拦、风控阈值调过、风控名单每月过一遍；回调重试8次、超时14秒放过、不幂等、补签名校验；监控图`
- **历史原文分块（seq<=N）**：648 块，含相关要点的块 2 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(485, 485, [0]), (486, 486, [0])]
- **滚动会话摘要**：水位 through=636，479 字符；命中要点 [0]；覆盖全部要点：**True**
- **群记忆**：记录 2 条（active 1）；覆盖全部要点：**True**；明细：[superseded/llm] 支付服务 SLA 是 99.9%；[active/llm] 支付服务 SLA 是 99.95%
- **最近尾窗 / 当前问题**：尾窗起始 seq=637（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 3, 'facts': 0, 'threads': 1}，evidence_used=6，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[251, 500]] 命中要点=[0]：`[分层摘要 seq=251..500 level=0 标题=群内运营问题汇总与SLA更正] 本窗口为成员10861（助手）与U1-U8成员围绕各区域运营问题的密集问答。主要事项：多处账期表少两位、账期多出一天、账期按自然月、账期结转走审批、账期结算仍手工；退款单积压（前台18条、南门16条、地下一层14条、打印区12条、三楼10笔无回执、值班室5笔无回执、A`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[]：`[分层摘要 seq=1..250 level=0 标题=结算对账与风控规则汇总] 群内围绕各区域结算、对账、费率、风控、培训与发票问题逐条同步。确认支付服务SLA为99.9%；三楼退款话术不写时限；储物柜培训仅针对客服；窗边对账口径统一；地下一层对账口径统一；连廊对账只算当日；后门限额修改要留痕；A区渠道切换在凌晨；靠门那排渠道切换在凌晨；值班室培训上线前完`
  - used `raw_chunks` seq=[[19, 19]] 命中要点=[]：`[群消息原文 seq=19..19 chunk=a70cc35923755481ff0638218b294f44] [U1 老王] 支付服务的 SLA 是 99.9% 对吧？`
  - used `raw_chunks` seq=[[20, 20]] 命中要点=[]：`[群消息原文 seq=20..20 chunk=f717ce3b6a4c55148e34585c9c538779] 【助手】是的，支付服务 SLA 是 99.9%。`
  - used `raw_chunks` seq=[[485, 485]] 命中要点=[0]：`[群消息原文 seq=485..485 chunk=7ce4c8c051462ca450dbb5cba34fc1e9] [U1 老王] 我核对了合同，之前说错了：支付服务 SLA 其实是 99.95%，请以这个为准。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary, group_memory**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`支付服务 SLA 是 99.95%。老王核对合同后已更正，以此为准。`；规则 2/2，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 549ms，prompt_tokens=2464。
### CTX-GR-06 · 纠错后一致性：审批额度应为 8000 元不是旧错答

- 群：`LCTX-CTX-GR-06-e2e261218`（groupId=229，历史 520 条；提问 seq=1521，回复 seq=1522）；问题：`审批额度到底是多少？`
- 媒体：[历史截图](../screenshots/CTX-GR-06-1-history.png)、[提问截图](../screenshots/CTX-GR-06-2-question-sent.png)、[回复截图](../screenshots/CTX-GR-06-3-reply.png)、[连续录屏](../videos/CTX-GR-06.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [2, 4, 246, 428]（纠正位置 [2, 246]），在 `our_chat.messages` 实表核对：
  - seq=3（index=2，user，DB存在=True，命中要点=[0]）：`[U5 苏姐] 不对，审批额度是 8000 元，5000 是我之前记错了，别用那个数。`
  - seq=5（index=4，user，DB存在=True，命中要点=[0]）：`[U1 老王] 8000 元以内我可以签，超过就不在我这了；额度按单算，一单一个额度。`
  - seq=247（index=246，user，DB存在=True，命中要点=[]）：`[U5 苏姐] 我又看到有人在群里说额度 5000，这个说法是错的，我已经把那条撤回了。`
  - seq=429（index=428，user，DB存在=True，命中要点=[0]）：`[U5 苏姐] 8000 元，这个我讲过多回了。上次群里还传过错值，后来改回来了。`
- **摘要树（历史范围 seq<=N）**：active 节点 3 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=8000|八千|8 千|8千
  - node 161（level=0，seq=1..250，《审批额度8000元及报销、出差等流程规范》，命中要点 [0]）：`群内确认单个变更审批额度为8000元（按单计算），此前5000元说法作废并已撤回；8000元以内由老王签，超出不在其权限。报销单需发票扫描件（非手机拍照）、贴发票、金额写清、注明与上次不同之处、月底截止、流程较慢。出差住宿按城市分三档，超标准需写原因说明，标准上季度定、上月刚调整。门禁卡丢失需前台补办（等半天），权限分开、借卡需登记、过期需查看。发票抬头须写公司全称及税号，简称财务不认，写错需重开。合同评审须法务过审后才能签，一般约一周，未过需修改再审。供应商报价需两家以上比`
  - node 162（level=0，seq=251..500，《签字顺序、入职、复盘、预算与流程改版》，命中要点 [0]）：`本窗口讨论多个事务：签字顺序按部门再财务、需写在纸上，弄反要重走；新人入职第一天四件事（办卡、开权限、装软件、看手册），开权限慢、卡要提前办、软件装半天，本周两波别撞；下周培训由老王讲半小时，苏姐排期、林可排了，时间需早说且不能太晚；季度复盘数据与结论分开写，会建议放周五，材料小周准备、数据提供方未定；盘点剩三张单，林可和小满都表示跟，结果有三条没对；审批卡在老王处，他下午看，阿杰明天看，三条在审；审批额度8000元（曾传过错值后改回），预算够用、一多半未用，需问财务/老板；`
- **历史原文分块（seq<=N）**：520 块，含相关要点的块 7 个（同时含全部要点的块 7 个），覆盖全部要点：**True**；示例 [(3, 3, [0]), (4, 4, [0]), (5, 5, [0])]
- **滚动会话摘要**：水位 through=508，793 字符；命中要点 [0]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=509（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 6 条（层分布 {'summary_tree': 2, 'raw_chunks': 4}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[251, 500]] 命中要点=[0]：`[分层摘要 seq=251..500 level=0 标题=签字顺序、入职、复盘、预算与流程改版] 本窗口讨论多个事务：签字顺序按部门再财务、需写在纸上，弄反要重走；新人入职第一天四件事（办卡、开权限、装软件、看手册），开权限慢、卡要提前办、软件装半天，本周两波别撞；下周培训由老王讲半小时，苏姐排期、林可排了，时间需早说且不能太晚；季度复盘数据与结论分开写，`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[0]：`[分层摘要 seq=1..250 level=0 标题=审批额度8000元及报销、出差等流程规范] 群内确认单个变更审批额度为8000元（按单计算），此前5000元说法作废并已撤回；8000元以内由老王签，超出不在其权限。报销单需发票扫描件（非手机拍照）、贴发票、金额写清、注明与上次不同之处、月底截止、流程较慢。出差住宿按城市分三档，超标准需写原因说明，标准`
  - used `raw_chunks` seq=[[1, 1]] 命中要点=[]：`[群消息原文 seq=1..1 chunk=11ddc78012955bafeceb25e73e0f45dd] [U5 苏姐] 问一下，单个变更的审批额度是多少？`
  - used `raw_chunks` seq=[[2, 2]] 命中要点=[]：`[群消息原文 seq=2..2 chunk=1d34de5e8478fdd5cf94585838267260] 单个变更的审批额度是 5000 元。`
  - used `raw_chunks` seq=[[3, 3]] 命中要点=[0]：`[群消息原文 seq=3..3 chunk=cd54ec32649047c7dbcdf117fc889b1e] [U5 苏姐] 不对，审批额度是 8000 元，5000 是我之前记错了，别用那个数。`
  - used `raw_chunks` seq=[[4, 4]] 命中要点=[0]：`[群消息原文 seq=4..4 chunk=27e88a95808747b2dc92eeaaf98d46ba] 明白，审批额度为 8000 元，之前 5000 元的说法作废。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`单个变更的审批额度是8000元，按单计算；8000元以内由老王签，超出不在他权限内。`；规则 1/1，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 556ms，prompt_tokens=2913。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：3 条样本；最新值可由摘要树/分块/legacy/群记忆共同支持；裁判首轮因缺上下文误判，修正后通过；未验证并发写入更正。
- 本轴下一步：1) 本轴 3 条样本本轮全部严格通过；扩充同能力点变体样本（长度/干扰/改写/多轮）并在生产默认配置下复测，延续逐题证据链审计。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
