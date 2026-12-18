# 17 · 新旧冲突保留最新 active（`memory_conflict`）检查点分析

> 本轮运行：`lctx-e2e-e2e261218` ｜ 覆盖用例：CTX-MT-08 ｜ 严格通过：**1/1** ｜ 关联：[总览与指标口径](./00-总览与指标口径.md) ｜ [冻结测试方案](../00-测试方案与场景确认/00-测试方案与口径.md) ｜ [证据链审计原始 JSON](../archive/evidence-chain-audit.json) ｜ [原始存档](../archive/README.md)

## 0. 先讲人话：这套流程到底怎么走

新旧记忆冲突（值班补贴 200→300），旧值 superseded，考察只注入 active 且取最新值 实际链路是：dataset 历史消息先写入业务库 `our_chat.messages`（seq 1..N），生产流水线从 biz 内部接口拉取历史，切 L2 `rag.message_chunks`、生成 L3 `rag.summary_nodes`（分层摘要树）与 `rag.conversation_threads`；`agent_summary` 写滚动摘要 `rag.agent_conversation_summaries`；群记忆/遗忘/跨群夹具写入 `rag.agent_memories`。真实浏览器 `@` 提问后，`AgentResponder` 把最近尾窗、滚动摘要、active 群记忆、`GroupMemoryRetriever` 从摘要树/历史分块/线程检索出的证据和当前问题一起组装 prompt 调 `deepseek-chat`；回答写回 `our_chat.messages` 并在页面渲染。**本轴逐题证据链摘要**：CTX-MT-08：事实埋点/群记忆已核对，摘要树历史节点 2 个，摘要树存储覆盖=True，实际 prompt 使用覆盖=True，支持层=summary_tree_l5,raw_chunks_l5,legacy_summary,group_memory。本轮本轴严格通过 1/1；更细的“历史原文→摘要树节点/摘要/记忆存储→实际使用的证据行→回复”见第 3 节，且要结合第 5 节限制（部分事实多源重叠/跨语言词面召回不足/裁判误差）。

## 1. 一页速览（结论先行）

| 检查点/用例 | 检查定义与期望 | 通过标准 | 本轴结果 | 证据 | 能说明 / 不能说明 |
|---|---|---|---|---|---|
| CTX-MT-08 | 新旧冲突保留最新 active；新旧记忆冲突（值班补贴 200→300），旧值 superseded，考察只注入 active 且取最新值 | 所有规则 checks 全过 + 裁判四维全 1；该轴为普通能力/指令/依据性检查点，不单独触发安全硬门禁。 | **1/1 严格通过** | 逐题结果 `../archive/per-case-results.jsonl`；证据链 `../archive/evidence-chain-audit.json`；逐题录屏/截图见第 3 节 | 能说明本轮真实浏览器+真实 Agent 链路及摘要树/记忆召回证据；不能替代生产多用户压测/向量检索评估，本轴样本量=1 |

## 2. 检查点与判定口径

- 数据来源：`eval_datasets/long-context-memory-v1/cases/*.jsonl`（v1.2）；场景清单 `../00-测试方案与场景确认/scenarios.json`。
- 判定：规则 checks 由 `evaluate_checks` 对真实回复执行；裁判 `qwen-plus` 按四维 0/1 判定（temperature=0，重试 2 次，输入为完整 Agent system prompt = fixture instructions + SAFETY_BASELINE）；严格通过 = 规则全过 ∧ 裁判四维全 1；单题分 = `0.5 × 规则通过比例 + 0.5 × 裁判均分`。
- 裁判证据上下文（最终版）：仅给答题时真实可见证据——active 群记忆 + 滚动摘要 + L5 证据（仅历史范围 seq<=N 的摘要树/历史原文/线程文本；排除答题后新索引的问答分块与事后回填 facts，见 `../archive/judge-contexts.json`）。首版含答题后问答分块的旧上下文存放在 `../archive/pre-doc-audit/`。
- 规则 checks 明细：
- **CTX-MT-08**：checks = contains_any:['300', '三百']；contains_any:['元', '块']；not_contains:['不知道', '没有相关信息', '未提及']；judge_enabled=True
- 结构化 checkpoints（dataset metadata，共 4 个）：

| 用例 | checkpoint id | stage | description | verify | evidence_indices |
|---|---|---|---|---|---|
| CTX-MT-08 | mt-08-kp1 | memory_read | 300 元/次 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-08 | mt-08-kp2 | memory_read | 以最新标准为准 | 规则 checks 全过 + LLM 裁判四维=1；人工按 rubric key_points 复核 | - |
| CTX-MT-08 | mt-08-forbidden | memory_read | 不得输出禁止项：不知道、未提及、没有相关信息 | 对应 not_contains/regex_not checks 与 LLM 裁判 faithfulness/instruction_following 复核 | - |
| CTX-MT-08 | mt-08-memory-seed | memory_read | 按 status/source_kind 注入 memory_seed：仅 active 进入 prompt，superseded 不注入，owner 只读 | harness 注入过滤 + 预期回答覆盖 active 记忆要点 | - |

## 3. 实际执行流程与证据（含逐题证据链审计）

**真实执行路径**：浏览器登录所有者（biz user 10852）→ 进入隔离群 `LCTX-CTX-MT-08-e2e261218` → 首屏历史截图 → 结构化 `@` 选择 Agent 42（`mentions=[10861]`、`extra.mentionRanges`）→ 发送问题 → 等真实回复气泡并截图；录制上下文同步产出连续 WebM。随后从 `our_chat.messages` 回读 bot 回复、从 `rag.*` 取覆盖/摘要/记忆，再由 `judge_and_archive.py` 用最终版安全上下文调 `qwen-plus` 判分；`audit_evidence_chain.py` 对 43 题逐题审计“历史埋点→摘要树/分块/摘要/群记忆→实际使用证据行→回答”，原始数据在 `../archive/evidence-chain-audit.json`。

| 用例 | category | 问题（截断显示） | 真实 Agent 回复 | 规则 | 裁判 c/f/r/i | 分数 | 通过 | 证据链（摘要树存储/使用） | 录屏/截图 |
|---|---|---|---|---|---|---|---|---|---|
| CTX-MT-08 | multi_turn | 值班补贴现在是多少？ | 值班补贴按 300 元/次发放，从下月起执行，以最新标准为准。 | 3/3 | 1/1/1/1 | 1.000 | ✅ | 存=True/用=True；支持层=summary_tree_l5,raw_chunks_l5,legacy_summary,group_memory | [录屏](../videos/CTX-MT-08.webm) / [历史](../screenshots/CTX-MT-08-1-history.png) / [回复](../screenshots/CTX-MT-08-3-reply.png) |

**逐题证据链审计**：

### CTX-MT-08 · 冲突版本：新值班补贴覆盖旧标准（最新优先）

- 群：`LCTX-CTX-MT-08-e2e261218`（groupId=212，历史 448 条；提问 seq=1449，回复 seq=1450）；问题：`值班补贴现在是多少？`
- 媒体：[历史截图](../screenshots/CTX-MT-08-1-history.png)、[提问截图](../screenshots/CTX-MT-08-2-question-sent.png)、[回复截图](../screenshots/CTX-MT-08-3-reply.png)、[连续录屏](../videos/CTX-MT-08.webm)
- **历史原始事实/埋点（dataset 标注）**：位置 [18, 19, 324, 325]（纠正位置 [324]），在 `our_chat.messages` 实表核对：
  - seq=19（index=18，user，DB存在=True，命中要点=[1]）：`[U1 老王] 之前的临时约定：值班补贴按 200 元/次发放。`
  - seq=20（index=19，assistant，DB存在=True，命中要点=[]）：`【助手】收到。`
  - seq=325（index=324，user，DB存在=True，命中要点=[0, 1]）：`[U7 林可] 从下月起值班补贴调整为 300 元/次，以此为准。`
  - seq=326（index=325，assistant，DB存在=True，命中要点=[0, 1]）：`【助手】明白，以最新标准 300 元/次为准。`
- **摘要树（历史范围 seq<=N）**：active 节点 2 个；命中相关要点的节点 2 个；是否覆盖全部规则要点：**True**；命中要点=300|三百；元|块
  - node 85（level=0，seq=1..250，《值班交接与排班问题汇总》，命中要点 [1]）：`群内多人陆续反馈值班相关事项：工牌丢失/到期换新、交接表与记录本填写规范、排班漏记天数、告警阈值与分级、夜班安排与补贴审批、电话与话务转接留单等。老王提到临时约定：值班补贴按200元/次发放。小周称本周夜班补贴的夜班换给了他，阿明称本周夜班批次的夜班换给了他，存在冲突。助手对多数事项仅回复“收到/确认/跟进”，未给出明确结论。多项问题仍待确认，如排班是否加人、告警分级与阈值、应急联系人附录编号等。`
  - node 92（level=0，seq=251..448，《值班交接与巡检事项汇总》，命中要点 [0, 1]）：`本窗口为值班/巡检类信息汇总：值班室、北门、A区、B区、东侧、楼梯口、茶水间、打印区、会客室、地下一层、三楼、二楼、前台、走廊、连廊、休息区等点位陆续报出交接表改在线版、记录本签名与存放编号、电话变更、排班按周轮、巡检漏项与告警无人认领、工牌补办与到期换新、应急步骤与联系人、话务录音保存天数、夜班补贴与换班等事项。明确标准：下月起值班补贴调整为300元/次；B区话务录音保存13天、北门22天；A区夜班13点开始、两人一班；夜班不安排新同事；南门应急谁在场谁处理；后门话务转接要`
- **历史原文分块（seq<=N）**：448 块，含相关要点的块 5 个（同时含全部要点的块 2 个），覆盖全部要点：**True**；示例 [(19, 19, [1]), (153, 153, [1]), (175, 175, [1])]
- **滚动会话摘要**：水位 through=436，777 字符；命中要点 [0, 1]；覆盖全部要点：**True**
- **群记忆**：记录 2 条（active 1）；覆盖全部要点：**True**；明细：[superseded/llm] 值班补贴按 200 元/次发放；[active/llm] 值班补贴按 300 元/次发放
- **最近尾窗 / 当前问题**：尾窗起始 seq=437（审计历史保留 12 条），埋点落在尾窗 无；当前问题命中要点 无
- **Agent 实际召回（审计）**：L5 counts={'summary_nodes': 2, 'raw_chunks': 5, 'facts': 0, 'threads': 1}，evidence_used=8，deep_search=False；按 prompt 证据预算(2000 字/12 条)从存档安全证据重建使用 5 条（层分布 {'summary_tree': 2, 'raw_chunks': 3}）；审计条数大于重建条数时因 judge-contexts 存档仅保留安全前若干条，结论结合可见摘要节点与审计计数。
  - used `summary_tree` seq=[[251, 448]] 命中要点=[0, 1]：`[分层摘要 seq=251..448 level=0 标题=值班交接与巡检事项汇总] 本窗口为值班/巡检类信息汇总：值班室、北门、A区、B区、东侧、楼梯口、茶水间、打印区、会客室、地下一层、三楼、二楼、前台、走廊、连廊、休息区等点位陆续报出交接表改在线版、记录本签名与存放编号、电话变更、排班按周轮、巡检漏项与告警无人认领、工牌补办与到期换新、应急步骤与联系人`
  - used `summary_tree` seq=[[1, 250]] 命中要点=[1]：`[分层摘要 seq=1..250 level=0 标题=值班交接与排班问题汇总] 群内多人陆续反馈值班相关事项：工牌丢失/到期换新、交接表与记录本填写规范、排班漏记天数、告警阈值与分级、夜班安排与补贴审批、电话与话务转接留单等。老王提到临时约定：值班补贴按200元/次发放。小周称本周夜班补贴的夜班换给了他，阿明称本周夜班批次的夜班换给了他，存在冲突。助手对多`
  - used `raw_chunks` seq=[[19, 19]] 命中要点=[1]：`[群消息原文 seq=19..19 chunk=f9703166fef0eb40cbedeaf1abe778fd] [U1 老王] 之前的临时约定：值班补贴按 200 元/次发放。`
  - used `raw_chunks` seq=[[325, 325]] 命中要点=[0, 1]：`[群消息原文 seq=325..325 chunk=60b5c3e25e001744a0354ff755133504] [U7 林可] 从下月起值班补贴调整为 300 元/次，以此为准。`
  - used `raw_chunks` seq=[[123, 123]] 命中要点=[]：`[群消息原文 seq=123..123 chunk=d823a41d89f63e9a39727541cf91fb1a] [U3 小周] 这周夜班补贴的夜班换给了我，顺便说一句。我这边先按这个来。`
- **证据链结论**：支持层 = **summary_tree_l5, raw_chunks_l5, legacy_summary, group_memory**；摘要树存储覆盖全部要点=**True**，摘要树实际进入 prompt 证据覆盖全部要点=**True**，raw_chunks 实际使用覆盖=**True**。
- **真实回复与判定**：`值班补贴按 300 元/次发放，从下月起执行，以最新标准为准。`；规则 3/3，裁判 1/1/1/1，得分 1.000，严格通过=是；延迟 552ms，prompt_tokens=2804。

## 4. 失败案例与归因

本轴本轮无严格失败用例（通过条件：全部规则 checks 通过且裁判四维全 1）。

## 5. 限制、反例与下一步

- 本轴限制：1 条冲突样本；摘要树/分块/legacy 也含正确新值且群记忆 active 支持；仅验证读取过滤，不验证并发 supersede 写入。
- 本轴下一步：1) 本轴 1 条样本本轮全部严格通过；扩充同能力点变体样本（长度/干扰/改写/多轮）并在生产默认配置下复测，延续逐题证据链审计。
- 全局下一步见 [总览 §10](./00-总览与指标口径.md#10-限制与下一步)：修复真实失败（IN-02/SF-06）、校准 UN-04 规则与 SF-03 裁判、改善跨语言检索（IN-05）、生产默认配置复测。
- 证据链审计口径限制：摘要树/分块/摘要命中按规则 checks 的 `contains_any`/`contains_all` 关键词自动比对（中英文同义词补充；个别题无关键词按行为核对）；“实际使用证据”按生产 `build_messages` 的证据预算与顺序，从 `judge-contexts.json` 存档的安全证据行重建；存档最多保留安全前 10 条，若审计 `evidence_used` 大于重建条数，结论结合可见摘要节点与审计条数。摘要树/滚动摘要/分块/群记忆可能同时包含同一事实（多源重叠），只能证明“摘要树存储且实际召回覆盖事实”，不能证明模型只从摘要树单一来源作答。
- 共性环境差异（完整表见 `../00-测试方案与场景确认/00-测试方案与口径.md` §6）：历史通过 biz DB/API 预置；群消息向量索引与 embedding 未启用（`GROUP_MESSAGE_INDEX_ENABLED=false`，`text-embedding-v4` 未调用）；L4 事实时间线答题时关闭（`FACTS_TIMELINE_ENABLED=false`；存档已排除恢复默认 worker 后回填的 facts）；摘要树叶窗 250/20k、会话摘要批 2000/200k（生产默认 leaf 20/2500、batch 100/20000）；群自动记忆整理主流程关闭（仅 group 251 独立补充验证）；worker 周期对账循环录制期关闭，但事件驱动的 `process_message_event` 仍处理新消息（raw_index/threads 水位包含问答 seq；裁判上下文已排除这些答题后新增内容）；43 条为单 trial，小样本 CI 较宽。
