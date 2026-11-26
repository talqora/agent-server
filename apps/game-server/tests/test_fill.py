"""骨架填充的离线单测:占位符替换 / config 回读一致 / 转义安全。"""

from __future__ import annotations

import json

import pytest
from game_server.mechanisms import (
    MECHANISM_QUIZ,
    GameSpec,
    QuizConfig,
    TemplateFiller,
    build_registry,
)
from game_server.mechanisms.fill import decode_config_block

filler = TemplateFiller()
registry = build_registry()
mechanism = registry.get(MECHANISM_QUIZ)
assert mechanism is not None

SPEC = GameSpec(
    mechanism=MECHANISM_QUIZ,
    config={
        "title": "中秋答题",
        "subtitle": "",
        "theme": {},
        "questions": [
            {
                "prompt": "中秋节吃什么?",
                "options": ["月饼", "粽子"],
                "answer_index": 0,
            },
        ],
    },
)


def test_fill_replaces_placeholders() -> None:
    html = filler.fill(mechanism, SPEC)
    assert "__H5_CONFIG__" not in html
    assert "__H5_TITLE__" not in html
    assert "<title>中秋答题</title>" in html


def test_fill_config_roundtrip_matches_spec() -> None:
    html = filler.fill(mechanism, SPEC)
    decoded = decode_config_block(html)
    assert decoded["mechanism"] == SPEC.mechanism
    assert decoded["title"] == "中秋答题"
    assert decoded["questions"][0]["answer_index"] == 0


def test_fill_escapes_hostile_content() -> None:
    hostile = GameSpec(
        mechanism=MECHANISM_QUIZ,
        config={
            "title": "题目</script><script>alert(1)</script>",
            "subtitle": "",
            "theme": {},
            "questions": [
                {
                    "prompt": "<img src=x onerror=alert(1)> & 符号",
                    "options": ["</script>", "ok"],
                    "answer_index": 1,
                },
            ],
        },
    )
    html = filler.fill(mechanism, hostile)
    # 恶意内容不得提前闭合 script 块:config 仍可完整解析且原文还原
    decoded = decode_config_block(html)
    assert decoded["questions"][0]["prompt"] == "<img src=x onerror=alert(1)> & 符号"
    assert decoded["questions"][0]["options"][0] == "</script>"
    # 原文不出现裸的 </script> 注入(仅骨架自身的闭合标签)
    assert html.count("</script>") == 2  # h5-config 块 + 骨架主脚本块


def test_fill_missing_skeleton_raises() -> None:
    from game_server.mechanisms.registry import MechanismDef

    broken = MechanismDef(
        key="quiz",
        name="答题",
        description="d",
        config_model=QuizConfig,
        template_dir=mechanism.template_dir.parent / "missing",
    )
    with pytest.raises(FileNotFoundError):
        filler.fill(broken, SPEC)


def test_config_json_is_stable() -> None:
    # 同一规格多次序列化结果一致(填充确定性)
    assert SPEC.config_json() == SPEC.config_json()
    parsed = json.loads(SPEC.config_json())
    assert parsed["mechanism"] == "quiz"
