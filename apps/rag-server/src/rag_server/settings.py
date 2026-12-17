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
    # 当前问题预算(超长保留头 800 + 尾 800)
    group_agent_current_max_chars: int = 1600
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
    group_agent_summary_trigger_messages: int = 16
    group_agent_summary_trigger_chars: int = 4000
    group_agent_summary_batch_messages: int = 100
    group_agent_summary_batch_chars: int = 20000
    # 总体 token 守卫(保守估算 CJK*1.0 + 其他/3;0=关闭)与输出预留
    group_agent_prompt_max_tokens: int = 8000
    group_agent_reserve_output_tokens: int = 512
    # 群应答生成参数(温度空则厂商默认)
    group_agent_max_tokens: int = 512
    group_agent_temperature: float | None = None
    # 回复长度上限(按句边界截断,防刷屏)
    group_agent_reply_max_chars: int = 500

    # ── Agent 效果评测平台(异步 worker 执行)──
    # 可选:评测数据集根目录(默认自动定位 apps/rag-server/eval_datasets,含 manifest/JSONL/fixtures)
    eval_datasets_dir: str = ""
    # 单次评测同时处理的案例数(控制 LLM 并发与成本)
    eval_case_concurrency: int = 3
    # 沙盒语料 embedding 并发(每请求 10 条;大 corpus 评测加速;缺省 8)
    eval_embed_concurrency: int = 8
    # 被测回答的采样温度:评测默认 0 降低随机噪声(日常采样/多样性与生产温度差异见 docs/评测/13)
    eval_answer_temperature: float = 0.0
    # 可选独立裁判模型;为空时复用主 LLM(记录 judge_model 供结果追溯)
    eval_judge_base_url: str = ""
    eval_judge_api_key: str = ""
    eval_judge_model: str = ""


@lru_cache
def get_settings() -> Settings:
    """进程内单例(启动即校验:缺必填项直接抛错,符合"配置即启动断言")。"""
    # database_url 为必填,mypy 静态不可知;运行时由环境变量提供(pydantic-settings)
    return Settings()  # type: ignore[call-arg]
