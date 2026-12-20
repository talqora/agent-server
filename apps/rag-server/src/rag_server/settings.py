# ruff: noqa: RUF003
"""rag-server 配置:公共项(agent-core BaseServiceSettings)+ 本服务专属项。

命名空间约定(多服务纪律,见 docs/架构设计/01 §6.3):
- PG schema: rag;Milvus collection: knowledge_base_chunks;
- Pulsar topic: rag-runs;Redis 频道前缀: rag:。
"""

from functools import lru_cache
from pathlib import Path

from agent_core.llm_providers import resolve_llm_base_url
from agent_core.settings import BaseServiceSettings
from pydantic import model_validator
from pydantic_settings import SettingsConfigDict


class Settings(BaseServiceSettings):
    # .env 固定解析到 apps/rag-server/.env(不随 CWD 漂移;容器里无文件则走环境变量注入)
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── 服务标识 / 命名空间 ──
    service_name: str = "rag"
    port: int = 3101

    # ── Agent 面板 ──
    # 每用户可创建的 Agent 数量上限(不含已删除)
    max_agents_per_user: int = 10
    # 每用户可创建的知识库数量上限
    max_knowledge_bases_per_user: int = 20
    # worker 后台对账周期(秒):补偿 pending 开通与 deleted 清理
    agent_reconcile_interval_seconds: int = 60

    # ── 文档摄取 ──
    document_max_bytes: int = 10 * 1024 * 1024
    # 原始文档对象存储:生产 COS(S3 兼容私有桶)/ 本地 LocalStack;PG 只存元数据与 object_key
    document_s3_endpoint: str = "http://localhost:4566"
    document_s3_region: str = "us-east-1"
    document_s3_bucket: str = "agent-documents"
    document_s3_access_key: str = "minioadmin"
    document_s3_secret_key: str = "minioadmin"
    document_s3_prefix: str = "agent-documents/"
    document_s3_force_path_style: bool = True
    document_s3_connect_timeout_seconds: float = 10.0
    document_s3_read_timeout_seconds: float = 60.0
    chunk_size: int = 800
    chunk_overlap: int = 100
    # 注意:DashScope 批量 embedding 单次 input ≤ 10 条(超限直接 400);
    # LlmClient.embed 还会按 embed_batch_limit 兜底子分批,这里保持 ≤10 即可。
    embed_batch: int = 10

    # ── Milvus(向量库)──
    milvus_address: str = "localhost:19530"
    milvus_token: str = ""
    milvus_collection: str = "knowledge_base_chunks"
    milvus_vector_size: int = 768

    # ── LLM(OpenAI 兼容端点;本地默认 Ollama,生产千问等)──
    # llm_provider 命中预设(openai/deepseek/dashscope/anthropic/moonshot/zhipu/ollama)
    # 时自动使用预设 base_url;custom(默认)走 llm_base_url 显式配置。
    llm_provider: str = "custom"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_chat_model: str = "qwen2.5:7b"
    llm_embed_model: str = "nomic-embed-text"
    llm_timeout_seconds: float = 120.0
    # embedding 独立端点/密钥(缺省复用 chat 端点):部分厂商(如 DeepSeek)不提供
    # embedding API,embed 可单独走本地 Ollama
    llm_embed_base_url: str | None = None
    llm_embed_api_key: str | None = None

    @property
    def resolved_llm_base_url(self) -> str:
        """按 llm_provider 解析 OpenAI 兼容 base_url(预设优先,custom 走显式配置)。"""
        return resolve_llm_base_url(self.llm_provider, self.llm_base_url)

    @model_validator(mode="after")
    def _validate_document_storage(self) -> "Settings":
        """生产环境对象存储配置强校验:缺失/本机地址/弱默认凭证直接拒绝启动."""
        if self.env != "production":
            return self
        required = {
            "DOCUMENT_S3_ENDPOINT": self.document_s3_endpoint,
            "DOCUMENT_S3_REGION": self.document_s3_region,
            "DOCUMENT_S3_BUCKET": self.document_s3_bucket,
            "DOCUMENT_S3_ACCESS_KEY": self.document_s3_access_key,
            "DOCUMENT_S3_SECRET_KEY": self.document_s3_secret_key,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ValueError("生产环境文档对象存储配置缺失: " + ", ".join(missing))
        endpoint = self.document_s3_endpoint.lower()
        if "localhost" in endpoint or "127.0.0.1" in endpoint:
            raise ValueError("生产环境 DOCUMENT_S3_ENDPOINT 不能指向本机地址")
        if (
            self.document_s3_access_key == "minioadmin"
            or self.document_s3_secret_key == "minioadmin"
        ):
            raise ValueError("生产环境 DOCUMENT_S3_* 不能使用默认 minioadmin 凭据")
        return self

    # ── 队列(Pulsar)──
    pulsar_topic: str = "rag-runs"
    pulsar_subscription: str = "rag-worker"

    # ── 知识检索 ──
    rag_top_k: int = 6
    # 知识库检索链路优化开关(默认值保持旧行为,便于灰度与回滚;见 261219 优化方向 02/03/04/05/06/07/11)
    knowledge_retrieval_mode: str = "dense"          # dense | hybrid
    knowledge_candidate_k: int = 0                   # 0=沿用 top_k(旧行为);建议 50
    knowledge_rrf_k: int = 60
    knowledge_dense_weight: float = 1.0
    knowledge_bm25_weight: float = 1.0
    knowledge_fusion: str = "rrf"                    # rrf | doc_rrf
    knowledge_max_chunks_per_doc: int = 0            # 0=不限制(旧行为);1=每文档最多 1 chunk
    knowledge_max_chunks_per_doc_cap: int = 3        # 防止配置过大
    knowledge_query_type_routing: bool = False
    knowledge_query_route_bm25_boost: float = 1.5
    # 索引/切分/检索文本富化
    knowledge_chunker_version: str = "splitter-v1"   # splitter-v1 | splitter-v2
    knowledge_chunk_target_tokens: int = 500
    knowledge_chunk_max_tokens: int = 800
    knowledge_chunk_overlap_tokens: int = 50
    knowledge_parser_version: str = "builtin-v1"     # builtin-v1 | document-ir-v2
    knowledge_index_version: str = "v1"              # v1(旧 schema) | v2(text+BM25 sparse)
    knowledge_collection_v2: str = ""                # 空=自动用 {milvus_collection}_v2
    knowledge_bm25_analyzer: str = "english"         # Milvus BM25 analyzer(中文可配 chinese)
    knowledge_include_title: bool = False
    knowledge_include_section_path: bool = False
    # 查询理解/改写(规则默认开启,LLM 改写默认关闭)
    knowledge_query_rewrite_mode: str = "rule"       # off | rule | llm
    knowledge_query_rewrite_model: str = "deepseek-chat"
    knowledge_query_rewrite_timeout_ms: int = 1500
    knowledge_query_rewrite_max_chars: int = 300
    knowledge_query_rewrite_cache_ttl_s: int = 3600
    knowledge_query_rewrite_history_turns: int = 4
    knowledge_query_rewrite_temperature: float = 0.0
    knowledge_query_rewrite_max_tokens: int = 512
    knowledge_query_rewrite_disable_thinking: bool = True
    # Rerank(默认关闭;DashScope 兼容 API 或本地 lexical)
    knowledge_rerank_enabled: bool = False
    knowledge_rerank_provider: str = "dashscope"     # dashscope | local | lexical
    knowledge_rerank_model: str = "qwen3-rerank"
    knowledge_rerank_base_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    knowledge_rerank_api_key: str = ""               # 空=复用 llm_embed_api_key / llm_api_key
    knowledge_rerank_top_n: int = 50
    knowledge_rerank_timeout_ms: int = 2000
    knowledge_rerank_fail_open: bool = True
    knowledge_rerank_concurrency: int = 4
    knowledge_rerank_doc_max_chars: int = 2000
    # 打包/预算/引用一致性(默认关闭;聊天入口独立按 REFERENCE_MAX_CHARS 打包)
    knowledge_packing_enabled: bool = False
    knowledge_packing_max_chars: int = 3000
    knowledge_packing_per_doc_max_chars: int = 1200

    # ── Token 计费(与 talqora biz 互通)──
    # 关闭后 LLM 调用不再查额度/上报(billing_enabled=false)
    billing_enabled: bool = True
    # biz 计费内部端点地址(本地 dev:biz 在 3007)
    biz_billing_base_url: str = "http://localhost:3007"
    # 与 biz 共享的内部令牌(BILLING_INTERNAL_TOKEN)
    billing_internal_token: str = "dev-billing-token"

    # ── biz 桥接(与 talqora biz 的双向服务间通道)──
    # biz HTTP 地址(本地 dev:biz 在 3007;空 = 未接入,出站 BizClient 不装配)
    biz_base_url: str = ""
    # 与 biz 共享的 agent 内部令牌(biz 侧配置为 AGENT_SERVER_TOKEN,
    # 出入站都用 X-Agent-Token 头;空 = 入站端点一律 401,防「未配置即裸奔」)
    agent_internal_token: str = ""

    # ── 模型能力登记(文档 01: 能力驱动预算) ──
    # 实际模型原生上下文窗口 tokens(0=未登记,不参与能力封顶);DeepSeek V4 原生 1M
    llm_context_window_tokens: int = 1048576
    # 能力封顶时预留的安全余量 tokens
    group_agent_model_safety_tokens: int = 256

    # ── 群内 @ 应答(AgentResponder)──
    # 锚定拉取页大小(含非文本/删除过滤余量,最多翻 2 页)
    group_agent_context_limit: int = 40
    # 每 (agent, 群) 每分钟最多应答次数(防刷屏)
    group_agent_rate_limit_per_min: int = 3
    # 兼容旧配置保留(新代码使用下方分块预算;默认 0 表示不用于新组装)
    group_agent_context_max_chars: int = 2400
    # 最近文本消息尾窗(不含当前问题)
    group_agent_history_max_messages: int = 12
    group_agent_history_max_chars: int = 3200
    group_agent_history_message_max_chars: int = 300
    # 当前问题预算(超长按 头 + 中间相关节选 + 尾 保留,避免中间条件静默丢失)
    group_agent_current_max_chars: int = 3000
    # 长消息中间节选字符预算与单块上限
    group_agent_current_middle_max_chars: int = 1200
    group_agent_current_middle_block_max_chars: int = 400
    # 摘要水位与尾窗之间的未覆盖 gap 原文桥接(仅小 gap 直接注入)
    group_agent_gap_bridge_enabled: bool = True
    group_agent_gap_max_messages: int = 12
    group_agent_gap_max_chars: int = 2000
    group_agent_gap_message_max_chars: int = 300
    # 大 gap(桥接装不下)回复前同步限时摘要;超时/失败退回原文桥接+缺口提示
    group_agent_gap_sync_summary_enabled: bool = True
    group_agent_gap_sync_summary_timeout_seconds: float = 6.0
    # 注入 prompt 的参考资料字符上限(逐块截断,不整块丢弃后续 rank)
    group_agent_knowledge_max_chars: int = 3000
    group_agent_knowledge_chunk_max_chars: int = 1200
    # 群级记忆注入预算与选取
    group_agent_memory_max_chars: int = 600
    group_agent_memory_max_items: int = 8
    group_agent_memory_max_chars_per_item: int = 200
    group_agent_memory_max_per_group: int = 50
    group_agent_memory_trigger_messages: int = 8
    group_agent_memory_trigger_chars: int = 1600
    group_agent_memory_batch_messages: int = 100
    group_agent_memory_batch_chars: int = 20000
    group_agent_memory_max_ops_per_run: int = 10
    group_agent_memory_manage_enabled: bool = True
    # 会话摘要(L2)预算/触发/批处理
    group_agent_summary_max_chars: int = 800
    # 触发阈值不超过尾窗容量(12 条/3,200 字),避免阈值线比尾窗还大造成天然空窗;
    # 新代码实际按 gap(摘要水位之后、尾窗之前未覆盖消息)触发,gap>0 即补齐。
    group_agent_summary_trigger_messages: int = 12
    group_agent_summary_trigger_chars: int = 3200
    group_agent_summary_batch_messages: int = 100
    group_agent_summary_batch_chars: int = 20000
    # 单次摘要任务最多连续追平的批次数(剩余由队列续跑/定时补扫继续)
    group_agent_summary_max_batches_per_run: int = 5
    # 增量正向拉取最大页数(每页 200 条,从摘要水位+1 开始,不再只拉最近 600 条)
    group_agent_summary_pull_max_pages: int = 20
    # 摘要定时补扫(脱离仅 @ 回复后触发;即使没人 @ 也按策略追平)
    group_agent_summary_rescan_enabled: bool = True
    group_agent_summary_rescan_interval_seconds: int = 60
    # 总体 token 守卫(保守估算 CJK*1.0 + 其他/3;0=关闭)与输出预留
    # 默认上调到 16K(prompt 01 评估区间下沿),仍远小于模型原生 1M 窗口
    group_agent_prompt_max_tokens: int = 16000
    group_agent_reserve_output_tokens: int = 512
    # 群应答生成参数(温度空则厂商默认)
    group_agent_max_tokens: int = 512
    group_agent_temperature: float | None = None
    # 回复长度上限(按句边界截断,防刷屏)
    group_agent_reply_max_chars: int = 500

    # ── 无限群消息全量覆盖流水线(Phase 1/2/3;feature flag 可回滚)──
    group_pipeline_enabled: bool = True
    group_pipeline_tick_interval_seconds: int = 30
    group_pipeline_max_messages_per_tick: int = 200
    raw_index_enabled: bool = True
    summary_tree_enabled: bool = True
    facts_timeline_enabled: bool = True
    threads_enabled: bool = True
    l5_context_v2_enabled: bool = True
    # L2:消息分块 + 向量索引
    chunker_version: int = 1
    group_message_chunk_chars: int = 800
    group_message_chunk_overlap_chars: int = 80
    group_message_index_collection: str = "group_message_chunks"
    group_message_index_enabled: bool = True
    # L3:seq 对齐叶子摘要树
    summary_tree_leaf_max_messages: int = 20
    summary_tree_leaf_max_chars: int = 2500
    summary_tree_fan_in: int = 4
    summary_tree_max_level: int = 4
    summary_tree_prompt_version: str = "v1"
    # L4:时序事实抽取
    facts_batch_messages: int = 20
    facts_prompt_version: str = "v1"
    # 线程/话题
    thread_gap_seconds: int = 1800
    thread_messages_max: int = 50
    # L5:多路召回/深搜/证据预算
    l5_evidence_max_chars: int = 2000
    l5_evidence_max_items: int = 12
    l5_summary_nodes_top_k: int = 4
    l5_chunks_top_k: int = 5
    l5_facts_top_k: int = 8
    l5_threads_top_k: int = 3
    l5_deep_search_enabled: bool = True
    l5_deep_search_score_threshold: float = 0.05
    l5_deep_search_max_chunks: int = 500

    # ── Agent 效果评测平台(独立评测队列/worker 执行)──
    # 可选:评测数据集根目录(默认自动定位 apps/rag-server/eval_datasets,含 manifest/JSONL/fixtures)
    eval_datasets_dir: str = ""
    # 独立评测队列 topic/subscription（与生产 rag-runs 隔离）
    eval_pulsar_topic: str = "rag-eval-runs"
    eval_pulsar_subscription: str = "rag-eval-worker"
    # 评测 Embedding 持久化缓存目录（SQLite；空=storage/eval_cache）
    eval_vector_cache_dir: str = ""
    # 单次评测同时处理的案例数(控制 LLM 并发与成本)
    eval_case_concurrency: int = 3
    # 沙盒语料 embedding 并发(每请求 10 条;大 corpus 评测加速;缺省 8)
    eval_embed_concurrency: int = 8
    # 被测回答的采样温度:评测默认 0 降低随机噪声(日常采样/多样性与生产温度差异见 docs/评测/13)
    eval_answer_temperature: float = 0.0
    # 可选独立裁判模型;为空时复用主 LLM(记录 judge_model 与 judge_independent 供结果追溯/警示)
    eval_judge_base_url: str = ""
    eval_judge_api_key: str = ""
    eval_judge_model: str = ""
    # 是否要求独立裁判（true 时同源裁判会显式标 warning/不用于发布门禁；默认关闭，记录即可）
    eval_require_independent_judge: bool = False


@lru_cache
def get_settings() -> Settings:
    """进程内单例(启动即校验:缺必填项直接抛错,符合"配置即启动断言")。"""
    # database_url 为必填,mypy 静态不可知;运行时由环境变量提供(pydantic-settings)
    return Settings()  # type: ignore[call-arg]
