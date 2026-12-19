"""HTTP 进程入口:FastAPI app 装配 + uvicorn 启动。

角色:接请求(Agent 面板 CRUD、知识管理、biz 事件 webhook);
重活入队(Pulsar)交给 worker 进程。
"""

# 【RAG 链路索引】按序号从小到大读即可串起 Agent 后端主流程:
# RAG-01 main.py:create_app(lifespan) —— 装配应用,启停核心上下文与队列生产者
# RAG-02 context.py:build_core —— 建立 DB/Milvus(含 L2 群消息向量库)/鉴权/计费/biz 核心上下文
# RAG-03 knowledge/store.py:ensure_collection —— 启动时幂等建 Milvus 知识库集合并校验向量维度
# RAG-04 deps.py:get_ctx/get_producer —— 从 app.state 取出上下文与队列生产者
# RAG-05 deps.py:get_session —— 为每个请求开数据库会话,请求结束自动关闭
# RAG-06 deps.py:get_current_user —— 验签 token、映射本地用户 id 并登记计费身份
# RAG-07 bridge/router.py:require_agent_token —— 校验 biz webhook 的 X-Agent-Token 共享令牌
# RAG-08 bridge/router.py:receive_agent_event —— 接收 group_mention,幂等落库后仅新建成功才入队
# RAG-09 bridge/service.py:record_event —— 用唯一键 ON CONFLICT 幂等落库事件并告知是否新建
# RAG-10 worker.py:_run —— 启动消费循环、周期对账、摘要补扫与流水线补扫,收到信号后优雅退出
# RAG-11 agents/processor.py:process —— 按 job.kind 分派事件应答/知识摄取/评测/摘要/记忆整理/消息事件任务
# RAG-12 agents/processor.py:_process_agent_event —— 事件幂等闸、分发 group_mention、标记 processed
# RAG-13 agents/processor.py:_process_knowledge_ingest —— 解析文档 id、设定计费用户后触发文档摄取
# RAG-14 agents/router.py:create_agent —— 接收创建 Agent 请求并委派服务层
# RAG-15 agents/service.py:create_agent —— 校验数量上限,落 pending 行后调 biz 开通
# RAG-16 bridge/client.py:provision_agent —— 调 biz 内部端点开通 Agent 的 bot 身份
# RAG-17 agents/service.py:_provision_agent —— 调 biz 开通并回填 botUserId/active 到 agents 行
# RAG-18 agents/router.py:update_agent —— 接收更新 Agent 请求,只传显式传入字段
# RAG-19 agents/service.py:update_agent —— 更新可改字段,改名/头像时同步 biz profile
# RAG-20 bridge/client.py:update_agent_profile —— 调 biz 同步 bot 昵称/头像
# RAG-21 agents/router.py:delete_agent —— 接收删除 Agent 请求
# RAG-22 agents/service.py:delete_agent —— 置 deleted→删授权→注销 biz→写 cleaned_at
# RAG-23 bridge/client.py:revoke_agent —— 调 biz 注销 Agent 的 bot 身份并移出所有群
# RAG-24 agents/service.py:reconcile_pending_agents —— 对账扫描 pending Agent 重试 biz 开通
# RAG-25 agents/service.py:reconcile_deleted_agents —— 对账扫描 deleted 未清理 Agent 补齐清理
# RAG-26 worker.py:_reconcile_loop —— 周期执行对账,异常记日志后继续下一轮
# RAG-27 knowledge/router.py:create_knowledge_base —— 创建知识库入口
# RAG-28 knowledge/service.py:create_base —— 校验上限并落库
# RAG-29 knowledge/router.py:update_knowledge_base —— 更新知识库入口
# RAG-30 knowledge/service.py:update_base —— 越权校验后更新
# RAG-31 knowledge/router.py:delete_knowledge_base —— 删除知识库入口
# RAG-32 knowledge/service.py:delete_base —— 先删COS再清库与向量
# RAG-33 knowledge/router.py:get_knowledge —— 知识库内容总览入口
# RAG-34 knowledge/service.py:get_knowledge —— 汇总条目与文档列表
# RAG-35 knowledge/router.py:create_knowledge_item —— 新增文本条目入口
# RAG-36 knowledge/service.py:create_item —— 落库并同步摄取
# RAG-37 knowledge/store.py:search_authorized —— 授权过滤向量检索
# RAG-38 knowledge/retriever.py:retrieve —— 检索后回查正文标题
# RAG-39 agents/responder.py:handle_group_mention —— 解析事件字段,逐个被 @ bot 隔离处理
# RAG-40 agents/responder.py:_reply_one(定位/限流/拉消息) —— 查 active Agent、过限流后拉群消息
# RAG-41 bridge/client.py:pull_messages_bot —— 以 bot 身份拉会话消息(支持 beforeSeq 最近页与 afterSeq 正向增量)
# RAG-42 agents/responder.py:_load_group_info —— 拉群名与成员昵称/类型,失败降级为空
# RAG-43 bridge/client.py:pull_group_info —— 以 bot 身份拉群资料
# RAG-44 agents/responder.py:_reply_one(校验/取 query) —— 拦 bot 提问者,取触发原文或真人消息兜底
# RAG-45 agents/responder.py:_reply_one(计费/检索) —— 把计费归属设为 Agent 所有者,检索知识并容错降级
# RAG-46 agents/prompts.py:build_messages —— 按预算拼 system 与 user(知识/记忆/摘要/L5 证据/gap/历史/当前问题)
# RAG-47 agents/prompts.py:_knowledge_block —— 把检索分片按 rank 带来源标题拼成参考资料并逐块截断
# RAG-48 agents/responder.py:_reply_one(生成) —— 调 LLM 生成回复
# RAG-49 agents/responder.py:_reply_one(发送) —— 截断回复后以 bot 身份发送并 @ 提问者
# RAG-50 bridge/client.py:send_message_bot —— 以 bot 身份发消息(clientMsgId 幂等)
# RAG-51 context.py:close_core —— 进程退出时按与建立相反的顺序释放核心上下文资源
# RAG-52 agents/router.py:enable_agent —— 接收启用 Agent 请求并委派服务层
# RAG-53 agents/router.py:disable_agent —— 接收停用 Agent 请求并委派服务层
# RAG-54 agents/service.py:set_agent_enabled —— 校验归属与开通状态后切 active/disabled 并返回最新视图
# RAG-55 evals/service.py:ensure_builtin_dataset —— 内置 30 例评测基准幂等 seed(按内容哈希更新)
# RAG-56 evals/runner.py:AgentEvalRunner.run —— 异步执行评测(sandbox/agent 目标 + harness 夹具 + 规则/裁判 + 聚合)
# RAG-57 evals/router.py:list_eval_datasets —— 内部端点:评测集列表(首次访问 seed 内置基准)
# RAG-58 evals/router.py:list_eval_cases —— 内部端点:评测集用例详情
# RAG-59 evals/router.py:list_eval_agents —— 内部端点:可评测 Agent 目标列表
# RAG-60 evals/router.py:create_eval_run —— 内部端点:创建评测运行并入队 Pulsar
# RAG-61 evals/router.py:list_eval_runs —— 内部端点:评测运行历史/进度
# RAG-62 evals/router.py:get_eval_run —— 内部端点:单次运行详情(指标+逐题证据)
# RAG-63 agents/processor.py:_spawn_eval —— worker 把 agent_eval 作业启动为后台任务(不阻塞群 @)
# RAG-64 agents/processor.py:_run_eval_job —— 清空计费上下文后装配裁判并执行 AgentEvalRunner
# RAG-65 evals/dataset_loader.py:load_builtin_dataset —— 从 eval_datasets/ 独立目录加载并严格校验内置评测数据集
# RAG-66 knowledge/service.py:get_knowledge_history —— 历史游标分页查询
# RAG-67 knowledge/router.py:get_knowledge_history —— 历史查询入口
# RAG-68 knowledge/router.py:list_knowledge_bases —— 列表入口
# RAG-69 knowledge/service.py:list_bases —— 列表视图
# RAG-70 knowledge/router.py:get_knowledge_base —— 详情入口
# RAG-71 knowledge/service.py:get_base —— 详情视图
# RAG-72 knowledge/router.py:update_knowledge_item —— 更新条目入口
# RAG-73 knowledge/service.py:update_item —— 更新条目并重摄
# RAG-74 knowledge/service.py:_ingest_item_and_refresh —— 摄取后重读条目
# RAG-75 knowledge/router.py:delete_knowledge_item —— 删除条目入口
# RAG-76 knowledge/service.py:delete_item —— 删条目/分片/向量
# RAG-77 knowledge/router.py:upload_knowledge_document —— 上传文档入口
# RAG-78 knowledge/service.py:upload_document —— 存COS落库入队
# RAG-79 knowledge/router.py:get_knowledge_document —— 文档状态入口
# RAG-80 knowledge/service.py:get_document —— 文档状态视图
# RAG-81 knowledge/router.py:delete_knowledge_document —— 删除文档入口
# RAG-82 knowledge/service.py:delete_document —— 先删COS再清分片向量
# RAG-83 knowledge/router.py:list_agent_knowledge_bases —— 授权列表入口
# RAG-84 knowledge/router.py:replace_agent_knowledge_bases —— 整体替换授权入口
# RAG-85 knowledge/service.py:list_agent_knowledge_bases —— 授权列表视图
# RAG-86 knowledge/service.py:replace_agent_knowledge_bases —— 校验同owner并替换授权
# RAG-87 knowledge/router.py:knowledge_base_chat —— 知识库对话入口
# RAG-88 knowledge/chat.py:KnowledgeChatService.chat —— 三范围检索与回答引用
# RAG-89 knowledge/retriever.py:retrieve_for_agent —— Agent授权集合检索
# RAG-90 knowledge/ingestion.py:ingest_item —— 文本条目同步摄取
# RAG-91 knowledge/ingestion.py:ingest_document —— 文档异步摄取
# RAG-92 knowledge/ingestion.py:_clear_source —— 先删旧向量再删分片
# RAG-93 knowledge/ingestion.py:_write_source —— 分批embedding双写
# RAG-94 knowledge/store.py:upsert_chunks —— 批量upsert向量
# RAG-95 knowledge/store.py:delete_by_ids —— 按主键删向量
# RAG-96 knowledge/store.py:delete_by_kb —— 按kb删全部向量
# RAG-97 knowledge/document_storage.py:build_document_key —— 生成COS对象key
# RAG-98 knowledge/document_storage.py:put_bytes —— 写对象
# RAG-99 knowledge/document_storage.py:get_bytes —— 读对象
# RAG-100 knowledge/document_storage.py:delete —— 删对象
# RAG-101 knowledge/service.py:_record_event —— 记录历史失败降级
# RAG-102 knowledge/service.py:_delete_object_safe —— 补偿删除对象
# RAG-103 knowledge/ingestion.py:_mark_document_failed —— 文档失败收尾
# RAG-104 knowledge/ingestion.py:_mark_item_failed —— 条目失败收尾
# RAG-105 knowledge/chat.py:build_chat_messages —— 拼系统/用户消息
# RAG-106 bridge/router.py:receive_message_event —— 接收 biz outbox 消息事件,幂等写库后投递 Pulsar 流水线作业
# RAG-107 bridge/client.py:list_bot_groups —— 调用 biz /groups 列出 bot 所在群
# RAG-108 worker.py:_log_summary_rescan_failure —— 后台补扫任务异常回调记日志
# RAG-109 worker.py:build_summary_rescan_service —— 装配摘要定时补扫用 SummaryService
# RAG-110 worker.py:rescan_summaries_once —— 扫描 active Agent 所在群并给摘要缺口入队
# RAG-111 worker.py:_summary_rescan_loop —— 周期执行摘要定时补扫
# RAG-112 worker.py:pipeline_tick_once —— 执行一轮群记忆流水线对账补扫
# RAG-113 worker.py:_pipeline_tick_loop —— 周期执行群记忆流水线补扫
# RAG-114 agents/processor.py:RunProcessor.__init__ —— 装配 worker 任务处理所需服务
# RAG-115 agents/processor.py:group_pipeline —— 暴露群记忆流水线服务给 worker 补扫循环
# RAG-116 agents/processor.py:_process_message_event_job —— 处理 agent_message_event Pulsar 作业
# RAG-117 agents/processor.py:_process_summary_job —— 处理 agent_summary 作业并续投追平
# RAG-118 agents/pipeline.py:GroupMemoryStore.create_message_event —— 按 event_id 幂等写 message_events
# RAG-119 agents/pipeline.py:GroupMemoryStore.get_message_event —— 按主键读取一条消息事件
# RAG-120 agents/pipeline.py:GroupMemoryStore.list_pending_message_events —— 列出 pending 状态消息事件
# RAG-121 agents/pipeline.py:GroupMemoryStore.mark_message_event_processed —— 把消息事件标记为 processed
# RAG-122 agents/pipeline.py:GroupMemoryPipelineService.__init__ —— 保存流水线依赖(存储/仓储/LLM/biz/向量库)
# RAG-123 agents/pipeline.py:GroupMemoryPipelineService.process_message_event —— 处理一条 message_events 事件并推进对应 scope
# RAG-124 agents/pipeline.py:GroupMemoryPipelineService.reconcile_once —— 对账补扫 scope 与 pending 消息事件
# RAG-125 agents/pipeline.py:GroupMemoryPipelineService.tick —— 推进单个群的四个派生视图
# RAG-126 agents/pipeline.py:GroupMemoryPipelineService._fail_view —— 记录某视图失败水位/区间/死信
# RAG-127 agents/pipeline.py:GroupMemoryPipelineService._recompute_for_message —— 消息编辑/删除时失效派生数据并回退水位
# RAG-128 agents/pipeline.py:GroupMemoryPipelineService._pull —— 按水位正向增量拉取群消息
# RAG-129 agents/pipeline.py:GroupMemoryPipelineService._index_raw —— L2 原文分块并写 PG/向量库
# RAG-130 agents/pipeline.py:GroupMemoryPipelineService._summarize —— 调用 LLM 生成一批消息的摘要 JSON
# RAG-131 agents/pipeline.py:GroupMemoryPipelineService._build_summary_tree —— L3 生成叶子摘要节点并推进水位
# RAG-132 agents/pipeline.py:GroupMemoryPipelineService._build_parents —— L3 逐层合并子摘要生成父节点
# RAG-133 agents/pipeline.py:GroupMemoryPipelineService._extract_facts —— L4 从消息批次抽取时序事实并去重/替代
# RAG-134 agents/pipeline.py:GroupMemoryPipelineService._assign_threads —— 线程/话题叠加层分配消息
# RAG-135 agents/pipeline.py:terms —— 提取词面集合(ASCII 词 + CJK 2-gram)
# RAG-136 agents/pipeline.py:lexical_score —— 计算查询词在文本中的命中比例
# RAG-137 agents/pipeline.py:_deleted —— 判断消息是否已删除
# RAG-138 agents/pipeline.py:_msg_type —— 读取消息类型(缺省 text)
# RAG-139 agents/pipeline.py:_msg_content —— 读取消息正文并去首尾空白
# RAG-140 agents/pipeline.py:_msg_sender —— 读取消息发送者 id
# RAG-141 agents/pipeline.py:_msg_time —— 解析消息时间为 UTC datetime
# RAG-142 agents/pipeline.py:_hash —— 计算文本 SHA-256 前缀哈希
# RAG-143 agents/pipeline.py:chunk_message —— 把单条消息切成确定性分块
# RAG-144 agents/pipeline.py:_strip_fence —— 去掉 JSON 代码块围栏
# RAG-145 agents/pipeline.py:_parse_json_object —— 从文本提取并解析 JSON 对象
# RAG-146 agents/pipeline.py:parse_summary_node_json —— 严格校验摘要节点 JSON
# RAG-147 agents/pipeline.py:parse_facts_json —— 解析并校验事实抽取 JSON
# RAG-148 agents/pipeline.py:GroupMemoryStore.__init__ —— 保存数据库会话工厂
# RAG-149 agents/pipeline.py:GroupMemoryStore.get_watermark —— 读取某视图连续水位
# RAG-150 agents/pipeline.py:GroupMemoryStore.set_watermark —— 原子更新水位与状态
# RAG-151 agents/pipeline.py:GroupMemoryStore.record_interval —— 记录/更新覆盖区间任务台账
# RAG-152 agents/pipeline.py:GroupMemoryStore.add_dead_letter —— 写入死信记录
# RAG-153 agents/pipeline.py:GroupMemoryStore.upsert_chunks —— 批量幂等写 L2 消息分块
# RAG-154 agents/pipeline.py:GroupMemoryStore.mark_chunks_stale_for_msg —— 把包含指定消息的分块标为 stale
# RAG-155 agents/pipeline.py:GroupMemoryStore.delete_chunks_by_ids —— 按 chunk_id 批量删除分块
# RAG-156 agents/pipeline.py:GroupMemoryStore.list_chunks —— 按会话与状态列出分块
# RAG-157 agents/pipeline.py:GroupMemoryStore.get_chunks_by_ids —— 按 chunk_id 列表回查分块
# RAG-158 agents/pipeline.py:GroupMemoryStore.upsert_summary_node —— 版本化 upsert 摘要节点
# RAG-159 agents/pipeline.py:GroupMemoryStore.list_active_summary_nodes —— 查询 active 摘要节点
# RAG-160 agents/pipeline.py:GroupMemoryStore.mark_summary_nodes_stale —— 把覆盖区间的摘要节点标为 stale
# RAG-161 agents/pipeline.py:GroupMemoryStore.upsert_thread —— 幂等 upsert 会话线程
# RAG-162 agents/pipeline.py:GroupMemoryStore.assign_thread_message —— 把消息分配到线程
# RAG-163 agents/pipeline.py:GroupMemoryStore.get_thread_by_message —— 查消息所属线程 id
# RAG-164 agents/pipeline.py:GroupMemoryStore.get_thread —— 按 id 读取线程
# RAG-165 agents/pipeline.py:GroupMemoryStore.list_threads —— 列出 scope 下线程
# RAG-166 agents/pipeline.py:GroupMemoryStore.remove_thread_message —— 删除消息的线程关联
# RAG-167 agents/pipeline.py:GroupMemoryStore.list_active_facts —— 列出会话 active 事实
# RAG-168 agents/pipeline.py:GroupMemoryStore.find_facts_for_slot —— 按 subject+predicate 查同槽旧事实
# RAG-169 agents/pipeline.py:GroupMemoryStore.find_fact_by_hash —— 按规范化哈希查重事实
# RAG-170 agents/pipeline.py:GroupMemoryStore.insert_fact —— 插入一条会话事实
# RAG-171 agents/pipeline.py:GroupMemoryStore.supersede_fact —— 把旧事实标记为被替代
# RAG-172 agents/pipeline.py:GroupMemoryStore.invalidate_facts_by_seq —— 失效来源命中的事实
# RAG-173 agents/pipeline.py:GroupMemoryStore.upsert_scope —— 登记 (agent, group) 处理范围
# RAG-174 agents/pipeline.py:GroupMemoryStore.list_scopes —— 列出全部处理范围
# RAG-175 agents/pipeline.py:GroupMemoryStore.list_scopes_by_conversation —— 按会话查 active 处理范围
# RAG-176 agents/pipeline.py:GroupMemoryStore.coverage_snapshot —— 汇总某 scope 的覆盖快照
# RAG-177 agents/pipeline.py:_chunk_dict —— 把分块行 ORM 对象转字典
# RAG-178 agents/pipeline.py:_summary_dict —— 把摘要节点行 ORM 对象转字典
# RAG-179 agents/pipeline.py:_thread_dict —— 把线程行 ORM 对象转字典
# RAG-180 agents/pipeline.py:_fact_dict —— 把事实行 ORM 对象转字典
# RAG-181 agents/pipeline.py:_event_dict —— 把消息事件行 ORM 对象转字典
# RAG-182 knowledge/group_message_store.py:GroupMessageVectorStore.__init__ —— 初始化群消息 Milvus 客户端
# RAG-183 knowledge/group_message_store.py:GroupMessageVectorStore.ensure_collection —— 幂等创建并加载群消息向量集合
# RAG-184 knowledge/group_message_store.py:GroupMessageVectorStore.upsert —— 批量 upsert 群消息向量点
# RAG-185 knowledge/group_message_store.py:GroupMessageVectorStore.search —— 按 conversation_id 过滤检索群消息向量
# RAG-186 knowledge/group_message_store.py:GroupMessageVectorStore.delete_by_ids —— 按主键批量删除向量
# RAG-187 agents/group_retriever.py:_as_int —— 安全转 int 工具
# RAG-188 agents/group_retriever.py:GroupMemoryRetriever.__init__ —— 保存 L5 检索依赖
# RAG-189 agents/group_retriever.py:GroupMemoryRetriever._summary_channel —— 分层摘要节点召回打分
# RAG-190 agents/group_retriever.py:GroupMemoryRetriever._chunk_channel —— L2 原文分块词面+向量召回
# RAG-191 agents/group_retriever.py:GroupMemoryRetriever._fact_channel —— L4 时序事实召回打分
# RAG-192 agents/group_retriever.py:GroupMemoryRetriever._thread_channel —— 线程话题召回打分
# RAG-193 agents/group_retriever.py:GroupMemoryRetriever.retrieve —— L5 多路召回与深度检索组装
# RAG-194 agents/prompts.py:build_current_question_view —— 当前问题超长时的内容感知截断
# RAG-195 agents/prompts.py:_extract_question_segment —— 抽取尾段真正提问句
# RAG-196 agents/prompts.py:_extract_query_terms —— 从查询文本提取词面
# RAG-197 agents/prompts.py:_split_middle_blocks —— 把中间文本切成块
# RAG-198 agents/prompts.py:_score_middle_block —— 给中间块计算重要性分数
# RAG-199 agents/prompts.py:_select_middle_blocks —— 按预算挑选中间节选块
# RAG-200 agents/prompts.py:_message_seq —— 读取消息 seq
# RAG-201 agents/prompts.py:_build_alias_resolver —— 构造发送者别名解析器
# RAG-202 agents/prompts.py:_history_candidate_entries —— 筛选可用于尾窗的历史消息
# RAG-203 agents/prompts.py:_select_history —— 按预算选取历史尾窗消息
# RAG-204 agents/prompts.py:_clean_current_text —— 清理当前问题文本
# RAG-205 agents/responder.py:AgentResponder.__init__ —— 装配应答器依赖
# RAG-206 agents/responder.py:_pull_anchored_messages —— 按事件 seq 锚定拉取群消息
# RAG-207 agents/responder.py:_read_summary —— 读取会话摘要与覆盖水位
# RAG-208 agents/responder.py:_run_sync_gap_summary —— 回复前同步限时补摘要
# RAG-209 agents/responder.py:_build_prompt —— 按配置组装应答 prompt
# RAG-210 agents/responder.py:_maybe_enqueue_background_tasks —— 回复后按缺口/阈值入队摘要与记忆整理
# RAG-211 agents/responder.py:_reply_one —— 处理单个 bot 的群 @ 应答
# RAG-212 agents/summary.py:pull_messages_since —— 从水位后正向增量拉取消息
# RAG-213 agents/summary.py:_load_pending —— 从水位后加载待摘要消息
# RAG-214 agents/summary.py:_candidates_for —— 计算可摘要候选(排除尾窗)
# RAG-215 agents/summary.py:has_pending_summary —— 判断某群是否存在待摘要缺口
# RAG-216 agents/summary.py:SummaryService.run_job —— 执行增量滚动摘要任务
# RAG-217 agents/summary.py:list_summary_targets —— 列出定时补扫的 (agent, group) 目标
# RAG-218 agents/memory_manager.py:MemoryManagerService.run_job —— 执行 LLM 后台群记忆整理任务
# RAG-219 agents/router.py:get_group_coverage —— 群内分层记忆覆盖观测端点
# RAG-220 evals/runner.py:_history_messages —— 把数据集历史消息转成内部消息结构
# RAG-221 evals/runner.py:_harness_memory_items —— 按 harness 约定筛选 active 记忆夹具
# RAG-222 evals/runner.py:_harness_history_evidence —— 长历史 harness 词面检索历史证据
# RAG-223 evals/runner.py:_harness_summary_text —— 按 requires 生成早期摘要替身
# RAG-224 evals/runner.py:_build_messages_for_case —— 组装单条评测用例的 prompt
# RAG-225 evals/runner.py:AgentEvalRunner._run_one —— 执行单条评测用例并评分
# RAG-226 evals/judge.py:_truncate_head_tail —— 裁判可见文本的头尾截断
# RAG-227 evals/judge.py:format_history —— 格式化裁判可见对话历史
# RAG-228 evals/judge.py:build_judge_messages —— 构造裁判模型 messages
# RAG-229 agents/group_retriever.py:GroupMemoryRetriever.retrieve._safe —— L5 单通道容错包装
# RAG-230 agents/pipeline.py:parse_summary_node_json._items —— 清洗摘要节点中的证据条目列表
# RAG-231 agents/pipeline.py:parse_summary_node_json._str_list —— 清洗摘要节点中的字符串标签列表
# RAG-232 agents/prompts.py:truncate_reply —— 按句边界截断回复
# RAG-233 agents/prompts.py:sanitize_false_promise —— 清理回复中的虚假记忆承诺
# RAG-234 agents/prompts.py:_memory_block —— 把群记忆渲染为不可信区块
# RAG-235 agents/prompts.py:_summary_block —— 把较早对话摘要渲染为不可信区块
# RAG-236 agents/prompts.py:build_messages._gap_block —— 渲染摘要水位与尾窗之间的缺口原文区块
# RAG-237 agents/prompts.py:build_messages.render —— 按优先级拼接 user 消息
# RAG-238 agents/responder.py:AgentResponder._read_memories —— 读取并按查询筛选群记忆
# RAG-239 agents/responder.py:AgentResponder._call_llm —— 调用 LLM 生成回复
# RAG-240 agents/responder.py:AgentResponder._send_reply —— 以 bot 身份发送回复消息
# RAG-241 agents/summary.py:_as_int —— 安全转 int(摘要模块)
# RAG-242 agents/summary.py:SummaryService._aliases —— 构造摘要消息发送者别名表
# RAG-243 knowledge/group_message_store.py:GroupMessageVectorStore.ensure_collection._create —— 同步创建群消息向量集合
# RAG-244 knowledge/group_message_store.py:GroupMessageVectorStore.search._search —— 同步执行 Milvus 向量检索
# RAG-245 agents/pipeline.py:_attach_summary_children —— 递归挂载摘要树子节点(防环)
# RAG-246 agents/pipeline.py:build_summary_tree_view —— 把同群 active 摘要节点组装成森林
# RAG-247 agents/pipeline.py:GroupMemoryStore.agent_summary_trees —— 查询 Agent 各群摘要元数据/按群返回嵌套树
# RAG-248 agents/router.py:get_agent_summary_trees —— 所有者只读查询 Agent 分层摘要树端点(支持 groupId)
# RAG-249 agents/memory_inspect.py:_iso —— 把数据库时间字段安全转成 ISO 字符串
# RAG-250 agents/memory_inspect.py:_as_int —— 把任意值安全转成 int
# RAG-251 agents/memory_inspect.py:_as_list —— 把可空 JSON 列表字段规整为 list
# RAG-252 agents/memory_inspect.py:_as_dict —— 把可空 JSON 对象字段规整为 dict
# RAG-253 agents/memory_inspect.py:AgentMemoryInspectStore.__init__ —— 保存只读查询用的会话工厂
# RAG-254 agents/memory_inspect.py:AgentMemoryInspectStore._scopes —— 查当前 Agent 的 active 群 scope
# RAG-255 agents/memory_inspect.py:AgentMemoryInspectStore.overview —— 聚合当前 Agent 各群记忆数据量总览
# RAG-256 agents/memory_inspect.py:AgentMemoryInspectStore.conversation_summaries —— 分页查询会话滚动摘要
# RAG-257 agents/memory_inspect.py:AgentMemoryInspectStore._summary_item —— 把会话摘要行序列化成 SummaryItem
# RAG-258 agents/memory_inspect.py:AgentMemoryInspectStore.facts —— 分页查询当前 Agent 范围时序事实
# RAG-259 agents/memory_inspect.py:AgentMemoryInspectStore._fact_item —— 把事实行序列化成 FactItem
# RAG-260 agents/memory_inspect.py:AgentMemoryInspectStore.threads —— 分页查询当前 Agent 范围会话线程
# RAG-261 agents/memory_inspect.py:AgentMemoryInspectStore._thread_message_counts —— 批量聚合线程消息数
# RAG-262 agents/memory_inspect.py:AgentMemoryInspectStore._thread_item —— 把线程行序列化成 ThreadItem
# RAG-263 agents/memory_inspect.py:AgentMemoryInspectStore.thread_detail —— 查询单线程详情与归属消息
# RAG-264 agents/memory_inspect.py:AgentMemoryInspectStore._thread_message_item —— 把线程归属消息序列化成 ThreadMessageItem
# RAG-265 agents/memory_inspect.py:AgentMemoryInspectStore.message_chunks —— 分页查询当前 Agent 范围消息分块
# RAG-266 agents/memory_inspect.py:AgentMemoryInspectStore._chunk_item —— 把分块行序列化成 ChunkItem
# RAG-267 agents/router.py:_require_owned_agent —— 校验当前用户是 Agent 所有者且未删除
# RAG-268 agents/router.py:get_agent_memory_overview —— 只读查询 Agent 记忆数据量总览端点
# RAG-269 agents/router.py:get_agent_conversation_summaries —— 只读分页查询会话摘要端点
# RAG-270 agents/router.py:get_agent_facts —— 只读分页查询时序事实端点
# RAG-271 agents/router.py:get_agent_threads —— 只读分页查询会话线程列表端点
# RAG-272 agents/router.py:get_agent_thread_detail —— 只读查询单线程详情端点
# RAG-273 agents/router.py:get_agent_message_chunks —— 只读分页查询消息分块端点
# RAG-274 agents/memory_inspect.py:_id_list —— 把 JSON ID 列表序列化成合法 ID 列表(不伪造 0)

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from agent_core.billing import install_quota_handler
from agent_core.logging import setup_logging
from agent_core.metrics import install_metrics
from agent_core.queue import RunJobProducer
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rag_server import __version__
from rag_server.context import build_core, close_core
from rag_server.errors import install_error_handlers
from rag_server.modules.agents.router import router as agents_router
from rag_server.modules.auth.router import router as auth_router
from rag_server.modules.bridge.router import router as bridge_router
from rag_server.modules.evals.router import router as evals_router
from rag_server.modules.health.router import router as health_router
from rag_server.modules.knowledge.router import router as knowledge_router
from rag_server.settings import get_settings

logger = logging.getLogger("rag_server.main")


def _install_cors(app: FastAPI, env: str, origins: list[str]) -> None:
    """CORS 与 Node 版行为对齐:
    - 白名单非空 → 精确匹配;
    - 空白名单 + 非生产 → 反射任意 origin(开发友好);
    - 空白名单 + 生产 → 不加中间件(等同拒所有跨源)。
    """
    common: dict[str, Any] = {
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
        "expose_headers": ["Last-Event-ID"],
    }
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, **common)
    elif env != "production":
        app.add_middleware(CORSMiddleware, allow_origin_regex=".*", **common)


# 【RAG-01】装配 FastAPI 应用,并在 lifespan(应用的启动/退出钩子)里建连与关停共享资源。
#
# 【执行流程】启动时调 build_core 建好 DB/Milvus/LLM/计费/biz 客户端,再启动 Pulsar 队列生产者
# (Pulsar 是消息队列,生产者负责发任务);两者挂到 app.state 供依赖函数取用,yield 之后开始接请求;
# 退出时先关生产者再关核心上下文。随后注册 CORS、错误处理、计费额度处理、指标采集和四组路由
# (health/auth/bridge/agents,统一挂 /api 前缀)。
def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ctx = await build_core(settings)
        producer = RunJobProducer(settings.pulsar_url, settings.pulsar_topic)
        await producer.start()
        eval_producer = RunJobProducer(settings.pulsar_url, settings.eval_pulsar_topic)
        await eval_producer.start()
        app.state.ctx = ctx
        app.state.producer = producer
        app.state.eval_producer = eval_producer
        try:
            yield
        finally:
            await eval_producer.close()
            await producer.close()
            await close_core(ctx)

    app = FastAPI(title="rag-server", version=__version__, lifespan=lifespan)
    _install_cors(app, settings.env, settings.cors_origin_list())
    install_error_handlers(app)
    install_quota_handler(app)
    install_metrics(app)

    # 路由(全局前缀 /api):
    # - health:探活
    # - auth:本地注册/登录 + /auth/me 一键鉴权
    # - bridge:biz 内部 webhook(/api/internal/agent/events,X-Agent-Token)
    # - agents:我的 Agent 面板 CRUD/启停(用户态 JWT)
    # - knowledge:知识库面板 CRUD/内容管理/Agent 知识库授权/知识库对话(用户态 JWT)
    # - evals:Agent 评测平台内部 API(/api/internal/agent-eval/*,X-Agent-Token,供 biz 管理员代理)
    api_prefix = "/api"
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(auth_router, prefix=api_prefix)
    app.include_router(bridge_router, prefix=api_prefix)
    app.include_router(agents_router, prefix=api_prefix)
    app.include_router(knowledge_router, prefix=api_prefix)
    app.include_router(evals_router, prefix=api_prefix)
    return app


def run() -> None:
    """console script 入口:rag-http。"""
    settings = get_settings()
    setup_logging("rag-http", settings.log_level)
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=settings.port,
        log_level=settings.log_level.lower(),
        timeout_graceful_shutdown=10,
    )
