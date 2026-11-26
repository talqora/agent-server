"""SpecGenerator 的离线单测(用 FakeLlm 覆盖成功/重试/耗尽/markdown 围栏路径)。

不依赖中间件与真实 LLM;重试用例是开发记录 debug/03 教训的闭环。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from agent_core.llm import ChatCompletionMessageParam, LlmClient
from game_server.mechanisms import MECHANISM_QUIZ, build_registry
from game_server.mechanisms.specgen import SpecGenerationError, SpecGenerator

# LLM 输出线格式(嵌套):{"mechanism", "config"}
VALID_SPEC_JSON = (
    '{"mechanism": "quiz", "config": {"title": "测试答题", "subtitle": "", "theme": {},'
    ' "questions": [{"prompt": "1+1=?", "options": ["1", "2"], "answer_index": 1}]}}'
)


class FakeLlm:
    """按序返回预置回复的 LLM 假件,并记录每次调用(含 temperature)。"""

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    async def chat(
        self, messages: list[ChatCompletionMessageParam], *, temperature: float | None = None
    ) -> str:
        self.calls.append({"messages": list(messages), "temperature": temperature})
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[index]


def _generator(fake: FakeLlm, *, max_attempts: int = 3) -> SpecGenerator:
    return SpecGenerator(cast(LlmClient, fake), build_registry(), max_attempts=max_attempts)


def _user_content(call: dict[str, Any], *, role: str) -> str:
    return " ".join(str(m.get("content", "")) for m in call["messages"] if m.get("role") == role)


async def test_success_passes_temperature_zero() -> None:
    fake = FakeLlm([VALID_SPEC_JSON])
    spec = await _generator(fake).generate("做个答题闯关")
    assert spec.mechanism == MECHANISM_QUIZ
    assert spec.config["questions"][0]["answer_index"] == 1
    assert len(fake.calls) == 1
    assert fake.calls[0]["temperature"] == 0


async def test_retry_then_success_feeds_error_back() -> None:
    """首轮非法输出 → 错误喂回 → 次轮成功(debug/03 教训:重试必须真实生效)。"""
    fake = FakeLlm(["这不是 JSON", VALID_SPEC_JSON])
    spec = await _generator(fake).generate("做个答题闯关")
    assert spec.mechanism == MECHANISM_QUIZ
    assert len(fake.calls) == 2
    # 第二轮必须携带"输出不合法"的具体原因
    assert "不合法" in _user_content(fake.calls[1], role="user")


async def test_schema_invalid_then_fixed() -> None:
    """schema 校验失败(answer_index 越界)→ 喂回 → 修正成功。"""
    invalid = VALID_SPEC_JSON.replace('"answer_index": 1', '"answer_index": 9')
    fake = FakeLlm([invalid, VALID_SPEC_JSON])
    spec = await _generator(fake).generate("做个答题闯关")
    assert spec.config["questions"][0]["answer_index"] == 1
    assert len(fake.calls) == 2


async def test_retries_exhausted_raises() -> None:
    fake = FakeLlm(["坏输出一", "坏输出二"])
    with pytest.raises(SpecGenerationError, match="重试 2 次"):
        await _generator(fake, max_attempts=2).generate("做个答题闯关")
    assert len(fake.calls) == 2


async def test_accepts_markdown_fence() -> None:
    fenced = f"```json\n{VALID_SPEC_JSON}\n```"
    spec = await _generator(FakeLlm([fenced])).generate("做个答题闯关")
    assert spec.mechanism == MECHANISM_QUIZ


async def test_feedback_prefixed_to_requirement() -> None:
    """修复循环路径:feedback 必须与原始需求一起喂给 LLM。"""
    fake = FakeLlm([VALID_SPEC_JSON])
    await _generator(fake).generate("做个答题闯关", feedback="L1 失败: config 块不一致")
    assert "做个答题闯关" in _user_content(fake.calls[0], role="user")
    assert "上一轮生成失败" in _user_content(fake.calls[0], role="user")
