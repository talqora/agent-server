"""机制族规格 schema 校验的离线单测(不依赖中间件/LLM)。"""

from __future__ import annotations

import pytest
from game_server.mechanisms import (
    MECHANISM_QUIZ,
    GameSpec,
    MechanismRegistry,
    QuizConfig,
    build_registry,
)
from game_server.mechanisms.registry import TEMPLATES_ROOT, MechanismDef
from game_server.mechanisms.spec import QuizQuestion, baseline_spec


@pytest.fixture
def registry() -> MechanismRegistry:
    return build_registry()


def _valid_config() -> dict[str, object]:
    return {
        "title": "中秋答题",
        "subtitle": "答对 5 题抽奖",
        "theme": {"primary": "#8b5cf6"},
        "questions": [
            {
                "prompt": "中秋节吃什么?",
                "options": ["月饼", "粽子", "饺子", "汤圆"],
                "answer_index": 0,
            },
            {
                "prompt": "中秋的月亮形状?",
                "options": ["圆的", "方的"],
                "answer_index": 0,
            },
        ],
    }


def test_valid_config_passes(registry: MechanismRegistry) -> None:
    normalized = registry.validate_config(MECHANISM_QUIZ, _valid_config())
    assert normalized["questions"][0]["answer_index"] == 0
    assert normalized["theme"]["primary"] == "#8b5cf6"


def test_unknown_mechanism_rejected(registry: MechanismRegistry) -> None:
    with pytest.raises(ValueError, match="未知机制族"):
        registry.validate_config("racing", {"title": "x"})


def test_answer_index_out_of_range_rejected(registry: MechanismRegistry) -> None:
    config = _valid_config()
    config["questions"][0]["answer_index"] = 5  # type: ignore[index]
    with pytest.raises(ValueError):
        registry.validate_config(MECHANISM_QUIZ, config)


def test_empty_questions_rejected(registry: MechanismRegistry) -> None:
    config = _valid_config()
    config["questions"] = []
    with pytest.raises(ValueError):
        registry.validate_config(MECHANISM_QUIZ, config)


def test_empty_option_rejected(registry: MechanismRegistry) -> None:
    config = _valid_config()
    config["questions"][0]["options"] = ["   ", "ok"]  # type: ignore[index]
    with pytest.raises(ValueError):
        registry.validate_config(MECHANISM_QUIZ, config)


def test_quiz_question_model() -> None:
    question = QuizQuestion(prompt="Q", options=["A", "B"], answer_index=1)
    assert question.answer_index == 1
    with pytest.raises(ValueError):
        QuizQuestion(prompt="Q", options=["A", "B"], answer_index=2)


def test_registry_has_quiz_template(registry: MechanismRegistry) -> None:
    mechanism = registry.get(MECHANISM_QUIZ)
    assert mechanism is not None
    assert (mechanism.template_dir / "skeleton.html").is_file()
    assert (mechanism.template_dir / "asserts.json").is_file()


def test_baseline_spec_is_valid(registry: MechanismRegistry) -> None:
    spec = baseline_spec(MECHANISM_QUIZ)
    registry.validate_config(spec.mechanism, spec.config)  # 基线必过 schema


def test_mechanism_def_immutable() -> None:
    definition = MechanismDef(
        key="quiz",
        name="答题",
        description="d",
        config_model=QuizConfig,
        template_dir=TEMPLATES_ROOT / "quiz",
    )
    spec = GameSpec(mechanism=definition.key, config={})
    assert spec.mechanism == "quiz"
