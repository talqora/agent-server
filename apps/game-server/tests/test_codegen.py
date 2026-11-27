"""代码生成的离线单测(_extract_code_and_playlist + 提示词 marker)。"""

from __future__ import annotations

from typing import Any, cast

import pytest
from agent_core.llm import ChatCompletionMessageParam, LlmClient
from game_server.mechanisms.codegen import (
    ROLE_MARKER,
    CodeGenerationError,
    CodeGenerator,
    _build_system_prompt,
    _extract_code_and_playlist,
)

_HTML = "<!DOCTYPE html><html><head></head><body></body></html>"
_PLAYLIST_JSON = (
    '{"title":"点击挑战","win":"点击 5 次通关","steps":['
    '{"name":"就绪","op":"wait","ms":500,"expect":"window.__H5_STATE__.ready === true"},'
    '{"name":"点击得分","op":"click","selector":"body","expect":"window.__H5_STATE__.score === 1"}],'
    '"final":"window.__H5_STATE__.finished === true"}'
)


def test_extract_fenced() -> None:
    text = f"```html\n{_HTML}\n```\n```json\n{_PLAYLIST_JSON}\n```"
    code, playlist = _extract_code_and_playlist(text)
    assert "<html" in code
    assert playlist.title == "点击挑战"


def test_extract_no_fence_fallback() -> None:
    text = f"前缀废话 {_HTML} 中间 {_PLAYLIST_JSON} 后缀"
    code, playlist = _extract_code_and_playlist(text)
    assert "<!DOCTYPE" in code
    assert playlist.title == "点击挑战"


def test_extract_missing_json_raises() -> None:
    text = f"```html\n{_HTML}\n```"
    with pytest.raises(ValueError):
        _extract_code_and_playlist(text)


def test_extract_missing_html_raises() -> None:
    text = f"```json\n{_PLAYLIST_JSON}\n```"
    with pytest.raises(ValueError):
        _extract_code_and_playlist(text)


def test_system_prompt_contains_marker() -> None:
    prompt = _build_system_prompt()
    assert ROLE_MARKER in prompt
    assert "H5 小游戏开发专家" in prompt


class FakeLlm:
    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    async def chat(
        self, messages: list[ChatCompletionMessageParam], *, temperature: float | None = None
    ) -> str:
        self.calls.append({"messages": list(messages), "temperature": temperature})
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[index]


def _system_content(call: dict[str, Any]) -> str:
    return " ".join(
        str(m.get("content", "")) for m in call["messages"] if m.get("role") == "system"
    )


async def test_generator_prompt_contains_phrase() -> None:
    fake = FakeLlm([f"```html\n{_HTML}\n```\n```json\n{_PLAYLIST_JSON}\n```"])
    gen = CodeGenerator(cast(LlmClient, fake))
    await gen.generate("做个贪吃蛇")
    assert "H5 小游戏开发专家" in _system_content(fake.calls[0])


async def test_retry_then_success() -> None:
    bad = "这不是合法输出"
    good = f"```html\n{_HTML}\n```\n```json\n{_PLAYLIST_JSON}\n```"
    fake = FakeLlm([bad, good])
    gen = CodeGenerator(cast(LlmClient, fake))
    code, playlist = await gen.generate("做个贪吃蛇")
    assert "<html" in code
    assert playlist.title == "点击挑战"
    assert len(fake.calls) == 2


async def test_retries_exhausted_raises() -> None:
    fake = FakeLlm(["坏输出一", "坏输出二"])
    gen = CodeGenerator(cast(LlmClient, fake), max_attempts=2)
    with pytest.raises(CodeGenerationError):
        await gen.generate("做个贪吃蛇")
    assert len(fake.calls) == 2
