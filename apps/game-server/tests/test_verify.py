"""L1 静态校验与 L3 断言步骤生成的离线单测。"""

from __future__ import annotations

from game_server.mechanisms import MECHANISM_QUIZ, GameSpec, TemplateFiller, build_registry
from game_server.mechanisms.sandbox import load_l2_asserts, make_quiz_l3_steps
from game_server.mechanisms.verify import verify_l1

filler = TemplateFiller()
registry = build_registry()
mechanism = registry.get(MECHANISM_QUIZ)
assert mechanism is not None

SPEC = GameSpec(
    mechanism=MECHANISM_QUIZ,
    config={
        "title": "答题闯关",
        "subtitle": "",
        "theme": {},
        "questions": [
            {"prompt": "1+1=?", "options": ["1", "2"], "answer_index": 1},
            {"prompt": "2+2=?", "options": ["3", "4"], "answer_index": 1},
        ],
    },
)


def test_l1_passes_for_valid_artifact() -> None:
    html = filler.fill(mechanism, SPEC)
    result = verify_l1(html, SPEC)
    assert result.passed, result.errors


def test_l1_fails_when_config_mismatch() -> None:
    html = filler.fill(mechanism, SPEC)
    tampered = GameSpec(mechanism=SPEC.mechanism, config={**SPEC.config, "title": "别的标题"})
    result = verify_l1(html, tampered)
    assert not result.passed
    assert any("不一致" in error for error in result.errors)


def test_l1_fails_when_state_anchor_missing() -> None:
    html = filler.fill(mechanism, SPEC).replace("window.__H5_STATE__ = {", "window.__OTHER__ = {")
    result = verify_l1(html, SPEC)
    assert not result.passed
    assert any("锚点" in error for error in result.errors)


def test_l1_fails_on_external_resource() -> None:
    html = filler.fill(mechanism, SPEC) + '<script src="https://evil.example/x.js"></script>'
    result = verify_l1(html, SPEC)
    assert not result.passed
    assert any("外部资源" in error for error in result.errors)


def test_l2_asserts_load_from_mechanism() -> None:
    steps = load_l2_asserts(mechanism)
    assert steps, "asserts.json 的 l2_asserts 不能为空"
    assert all(step.kind == "eval" for step in steps)


def test_l3_steps_follow_answer_index() -> None:
    steps = make_quiz_l3_steps(SPEC)
    # 每道题:点击正确选项 + 得分断言;最后一条是通关断言
    clicks = [step for step in steps if step.kind == "click"]
    assert [step.selector for step in clicks] == [
        'button.option[data-index="1"]',
        'button.option[data-index="1"]',
    ]
    evals = [step for step in steps if step.kind == "eval"]
    assert evals[-1].js == (
        "window.__H5_STATE__.finished === true && window.__H5_STATE__.screen === 'finished'"
    )
