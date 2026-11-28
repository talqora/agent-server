"""LLM 厂商预设:OpenAI 兼容协议一家通吃,换 base_url/api_key/model 即换厂商。

协议事实(2026-11 核实口径):
- OpenAI / DeepSeek / 阿里百炼(DashScope) / Moonshot / 智谱 GLM:原生 OpenAI 兼容;
- Anthropic Claude:官方提供 OpenAI SDK 兼容端点(base_url=https://api.anthropic.com/v1),
  用 OpenAI SDK 直连即可,无需专用适配器;
- 本地 Ollama:v1 兼容端点(http://localhost:11434/v1)。

本模块只提供"预设表 + 解析函数":settings 里配 `llm_provider=<key>` 即自动使用预设
base_url;`llm_provider=custom` 时走各服务显式配置的 llm_base_url(完全向后兼容)。
"""

from __future__ import annotations

# key → (厂商名, OpenAI 兼容 base_url)。api_key 与模型名仍由各服务 .env 提供。
LLM_PROVIDER_PRESETS: dict[str, tuple[str, str]] = {
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1"),
    "dashscope": ("阿里云百炼(通义千问)", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "anthropic": ("Anthropic Claude(OpenAI SDK 兼容端点)", "https://api.anthropic.com/v1"),
    "moonshot": ("Moonshot Kimi", "https://api.moonshot.cn/v1"),
    "zhipu": ("智谱 GLM", "https://open.bigmodel.cn/api/paas/v4"),
    "ollama": ("本地 Ollama", "http://localhost:11434/v1"),
}

CUSTOM_PROVIDER = "custom"


def resolve_llm_base_url(provider: str, explicit_base_url: str) -> str:
    """按 provider 解析 base_url。

    - provider 命中预设 → 预设 base_url(显式 base_url 被忽略,提示词里说明);
    - provider = custom 或未知 → 用各服务显式配置的 base_url(向后兼容)。
    """
    preset = LLM_PROVIDER_PRESETS.get(provider)
    if preset is None:
        return explicit_base_url
    return preset[1]


def describe_presets() -> str:
    """给 .env 注释/文档用的预设清单。"""
    return "\n".join(
        f"  #   {k}  → {name} ({url})" for k, (name, url) in LLM_PROVIDER_PRESETS.items()
    )
