"""LLM 厂商预设解析的离线单测(agent-core llm_providers 纯函数)。"""

from __future__ import annotations

from agent_core.llm_providers import (
    CUSTOM_PROVIDER,
    LLM_PROVIDER_PRESETS,
    resolve_llm_base_url,
)

EXPLICIT = "http://localhost:11434/v1"


def test_preset_deepseek() -> None:
    assert resolve_llm_base_url("deepseek", EXPLICIT) == "https://api.deepseek.com/v1"


def test_preset_openai() -> None:
    assert resolve_llm_base_url("openai", EXPLICIT) == "https://api.openai.com/v1"


def test_preset_anthropic_uses_openai_sdk_compat_endpoint() -> None:
    # Claude 走官方 OpenAI SDK 兼容端点,同一套 LlmClient 直连
    assert resolve_llm_base_url("anthropic", EXPLICIT) == "https://api.anthropic.com/v1"


def test_custom_falls_back_to_explicit_base_url() -> None:
    assert resolve_llm_base_url(CUSTOM_PROVIDER, EXPLICIT) == EXPLICIT


def test_unknown_provider_falls_back_to_explicit() -> None:
    # 未知/拼错的 provider 不抛错,退回显式配置(向后兼容,启动不炸)
    assert resolve_llm_base_url("unknown-provider", EXPLICIT) == EXPLICIT


def test_presets_cover_major_vendors() -> None:
    assert {"openai", "deepseek", "dashscope", "anthropic", "moonshot", "zhipu", "ollama"} <= set(
        LLM_PROVIDER_PRESETS
    )
