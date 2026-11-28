"""game-server 配置:公共项(agent-core BaseServiceSettings)+ 本服务专属项。

命名空间约定(多服务纪律,见 _template 清单):
- PG schema: game;Pulsar topic: game-runs;Redis 频道前缀: game:(由 service_name 决定);
- 无向量需求,不依赖 Milvus(相比 rag-server 更轻)。
"""

from functools import lru_cache
from pathlib import Path

from agent_core.llm_providers import resolve_llm_base_url
from agent_core.settings import BaseServiceSettings
from pydantic_settings import SettingsConfigDict


class Settings(BaseServiceSettings):
    # .env 固定解析到 apps/game-server/.env(不随 CWD 漂移;容器里无文件则走环境变量注入)
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── 服务标识 / 命名空间 ──
    service_name: str = "game"
    port: int = 3102

    # ── LLM(OpenAI 兼容协议,一家通吃;仅 chat 生成规格,无需 embedding 模型)──
    # llm_provider 命中预设(openai/deepseek/dashscope/anthropic/moonshot/zhipu/ollama)
    # 时自动使用预设 base_url;custom(默认)走 llm_base_url 显式配置。
    llm_provider: str = "custom"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_chat_model: str = "qwen2.5:7b"
    llm_timeout_seconds: float = 120.0

    @property
    def resolved_llm_base_url(self) -> str:
        """按 llm_provider 解析 OpenAI 兼容 base_url(预设优先,custom 走显式配置)。"""
        return resolve_llm_base_url(self.llm_provider, self.llm_base_url)

    # ── 队列(Pulsar)──
    pulsar_topic: str = "game-runs"
    pulsar_subscription: str = "game-worker"

    # ── 生成 / 验证 ──
    # 验证层级:l1(静态) / l2(运行时) / l3(按清单实测)
    game_verify_levels: str = "l1"
    # 修复循环上限(沙箱/L1 验证失败 → 喂回 LLM 修复的轮数;耗尽回退兜底小游戏)
    game_max_fix_rounds: int = 3
    # 单次生成/修复/编辑任务的 LLM 输出解析重试上限(解析失败/L0 失败喂回重试)
    game_max_gen_attempts: int = 3
    # 产物落盘目录(单文件 HTML;P2 换对象存储)
    game_artifact_dir: str = "./storage/artifacts"

    # ── 浏览器沙箱(P1 启用)──
    game_sandbox_headless: bool = True
    game_sandbox_timeout_ms: int = 15000

    # ── 分享(公开试玩链接)──
    # 匿名访问分享链接的 IP 限流:每分钟最大请求数(Redis 固定窗口,超限 429)
    game_share_rate_limit_per_min: int = 60

    # ── Token 计费(与 talqora biz 互通)──
    billing_enabled: bool = True
    biz_billing_base_url: str = "http://localhost:3007"
    billing_internal_token: str = "dev-billing-token"

    def verify_levels(self) -> list[str]:
        """解析验证层级配置,例如 'l1' → ['l1'],'l1,l2,l3' → ['l1','l2','l3']。"""
        return [
            level.strip().lower() for level in self.game_verify_levels.split(",") if level.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    """进程内单例(启动即校验:缺必填项直接抛错,符合"配置即启动断言")。"""
    # database_url 为必填,mypy 静态不可知;运行时由环境变量提供(pydantic-settings)
    return Settings()  # type: ignore[call-arg]
