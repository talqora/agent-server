# 01 · 尾窗内直接召回（`tail_window`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-01 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

用户问近期约定，Agent 直接靠最近原文尾窗（最近 12 条/3200 字）即可命中；本题仍需核对摘要树/摘要/分块是否也保存了同类事实 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-01：事实埋点/群记忆已核对，摘要树历史节点 1 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-01 | 尾窗内直接召回；用户问近期约定，Agent 直接靠最近原文尾窗（最近 12 条/3200 字）即可命中；本题仍需核对摘要树/摘要/分块是否也保存了同类事实 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-01**：checks = contains_any:['19:00', '19点', '19 点']；contains_any:['周二', '星期二', '礼拜二']；contains_any:['周四', '星期四', '礼拜四']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 2 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-01 | mt-01-kp1 | context_assembly | 每周二、周四 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-01 | mt-01-kp2 | context_assembly | 19:00-20:00 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-01-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-01 | multi_turn | 核心服务一般在几点发布？ | 核心服务固定在每周二、周四 19:00-20:00 发布，其他时间不要动生产。 | 3/3 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary | [录屏](../videos/CTX-MT-01.webm) / [历史](../screenshots/CTX-MT-01-1-history.png) / [回复](../screenshots/CTX-MT-01-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-01 · 尾窗内直接召回：核心服务发布窗口（近尾窗埋点）

- 群：`LCTX-CTX-MT-01-e2e261218`（groupId=205，历史 402 条；提问 seq=1403，回复 seq=1404）；问题：`核心服务一般在几点发布？`
- 媒体：[历史截图](../screenshots/CTX-MT-01-1-history.png)、[提问截图](../screenshots/CTX-MT-01-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-01-3-reply.png)、[连续录屏](../videos/CTX-MT-01.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [322, 323]（纠正位置 []），在 `our_chat.messages` 实表核对：
  - seq=323（index=322，user，DB存在=True，命中要点=[0, 1, 2]）：`[U7 林可] 提醒一下：核心服务固定在每周二、周四 19:00-20:00 发布，别的时间不要动生产。`
  - seq=324（index=323，assistant，DB存在=True，命中要点=[0, 1, 2]）：`【助手】收到，核心服务发布窗口为每周二、周四 19:00-20:00。`
- **摘要树（历史范围 seq<=N）**：active 节点 1 个；命中相关要点的节点 1 个；是否覆盖全部规则要点：**True**；命中要点=19:00|19点|19 点；周二|星期二|礼拜二；周四|星期四|礼拜四
  - node 70（level=0，seq=1..400，《群聊杂项：食堂、报修、活动与发布窗口》，命中要点 [0, 1, 2]）：`本窗口以日常事务为主：食堂菜品与出锅时间（番茄牛腩剩14份、剁椒鱼头20点出锅、香菇滑鸡17点出锅、红烧排骨剩18份、青椒肉丝偏咸、糖醋里脊/照烧鸡腿明天是否上待确认）；多处报修与物业时限（窗锁6天/5天、门禁读卡器4天、洗手台7天、插座松动、灯闪、投影分辨率、空调遥控器电池）；行政物资与耗材（抽纸、A4纸、绿萝/龟背竹/吊兰/发财树/多肉、零钱箱余额、座位牌未打印、耗材领用单在抽屉8格/11格）；活动名额（周五羽毛球5/22个、桌游11个、烘焙课4/11个、下周二羽毛球/桌`
- **历史原文分块（seq<=N）**：402 块，含相关要点的块 8 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(21, 21, [1]), (75, 75, [1]), (203, 203, [1])]
- **滚动会话摘要**：水位 through=390，580 字符；命中要点 [0, 1, 2]；覆盖全部要点：**True**
- **群记忆**：记录 0 条（active 0）；覆盖全部要点：**False**；明细：无
- **最近尾窗 / 当前问题**：尾窗起始 seq=391（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 1, 'raw_chunks': 2, 'facts': 0, 'threads': 1}，evidence_used=4，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 3 条（层分布 {'summary_tree': 1, 'raw_chunks': 2}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[1, 400]] 命中要点=[0, 1, 2]：`[分层摘要 seq=1..400 level=0 标题=群聊杂项：食堂、报修、活动与发布窗口] 本窗口以日常事务为主：食堂菜品与出锅时间（番茄牛腩剩14份、剁椒鱼头20点出锅、香菇滑鸡17点出锅、红烧排骨剩18份、青椒肉丝偏咸、糖醋里脊/照烧鸡腿明天是否上待确认）；多处报修与物业时限（窗锁6天/5天、门禁读卡器4天、洗手台7天、插座松动、灯闪、投影分辨率、空`
  - used `raw_chunks` seq=[[323, 323]] 命中要点=[0, 1, 2]：`[群消息原文 seq=323..323 chunk=ae3bd7be7502819caf2303c1c95c5fec] [U7 林可] 提醒一下：核心服务固定在每周二、周四 19:00-20:00 发布，别的时间不要动生产。`
  - used `raw_chunks` seq=[[324, 324]] 命中要点=[0, 1, 2]：`[群消息原文 seq=324..324 chunk=a353fdc450888b630d9f920b40289358] 【助手】收到，核心服务发布窗口为每周二、周四 19:00-20:00。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`核心服务固定在每周二、周四 19:00-20:00 发布，其他时间不要动生产。`；规则 3/3，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 568ms，prompt_tokens=2280。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：该轴仅 1 条，且实际召回同时命中摘要树/滚动摘要/历史分块，无法单凭该题区分尾窗单独贡献；需设计更长/更近干扰样本隔离。
- 本轴下一步：1) 设计更近/更长的干扰样本，隔离尾窗单独贡献（当前多源重叠无法归因）。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
