"""规格 schema:机制族参数契约(pydantic,钩子契约的强类型版本)。

规格是生成的"契约"(技术分析文档 §4.3):
- 生成器只按规格填模板;验证器只按规格断言;用户修改也先改规格再重新生成;
- 全部字段带约束(长度/范围),LLM 产出不合法 → schema 校验直接拒(确定性兜底)。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 单个机制族题目/选项的宽松上限(防 LLM 无限刷题拖垮生成)
MAX_QUESTIONS = 20
MIN_OPTIONS = 2
MAX_OPTIONS = 6
MAX_TEXT_LEN = 200


class ThemeConfig(BaseModel):
    """主题样式变量(骨架以 CSS 变量注入,运行时覆盖)。"""

    model_config = ConfigDict(extra="allow")

    primary: str = "#4f46e5"
    accent: str = "#f59e0b"
    background: str = "#f8fafc"

    @field_validator("primary", "accent", "background")
    @classmethod
    def _hex_color(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) not in (4, 7) or not cleaned.startswith("#"):
            raise ValueError(f"颜色必须是 #RGB 或 #RRGGBB 格式: {value!r}")
        return cleaned


class QuizQuestion(BaseModel):
    """一道答题闯关题目(LLM 生成的唯一内容载体)。"""

    prompt: str = Field(min_length=1, max_length=MAX_TEXT_LEN)
    options: list[str] = Field(min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)
    answer_index: int = Field(ge=0)

    @field_validator("options")
    @classmethod
    def _options_text(cls, value: list[str]) -> list[str]:
        for option in value:
            if not option.strip():
                raise ValueError("选项不能为空字符串")
            if len(option) > MAX_TEXT_LEN:
                raise ValueError(f"选项过长(>{MAX_TEXT_LEN} 字符): {option[:20]}…")
        return value

    @field_validator("answer_index")
    @classmethod
    def _answer_in_range(cls, value: int, info: Any) -> int:
        options = info.data.get("options")
        if options is not None and not 0 <= value < len(options):
            raise ValueError(f"answer_index={value} 超出选项范围(0..{len(options) - 1})")
        return value


class QuizConfig(BaseModel):
    """quiz(答题闯关)机制的完整钩子契约。"""

    title: str = Field(min_length=1, max_length=MAX_TEXT_LEN)
    subtitle: str = Field(default="", max_length=MAX_TEXT_LEN)
    theme: ThemeConfig = ThemeConfig()
    questions: list[QuizQuestion] = Field(min_length=1, max_length=MAX_QUESTIONS)


@dataclass(frozen=True)
class GameSpec:
    """一份已通过机制族 schema 校验的结构化规格。"""

    mechanism: str
    config: dict[str, Any]  # 规范化后的参数(与机制族 config_model 对齐)

    def config_json(self) -> str:
        """填充用:机制族 + 参数合并为骨架 config 块的 JSON 字符串。"""
        return json.dumps({"mechanism": self.mechanism, **self.config}, ensure_ascii=False)


# 模板基线 config(修复循环失控的回退兜底:内置、确定、必过 L1)
QUIZ_BASELINE_CONFIG: dict[str, Any] = {
    "title": "趣味答题",
    "subtitle": "模板基线题目(修复循环失控时回退)",
    "theme": {},
    "questions": [
        {
            "prompt": "以下哪个是互动 H5 小游戏的特点?",
            "options": ["手机可玩", "需要安装", "不能分享", "只能电脑"],
            "answer_index": 0,
        },
    ],
}


def baseline_spec(mechanism: str) -> GameSpec:
    """构造某机制族的模板基线规格(每类机制一份,修复循环兜底)。"""
    if mechanism != "quiz":
        raise ValueError(f"机制族 {mechanism!r} 暂无基线 config")
    return GameSpec(mechanism=mechanism, config=QUIZ_BASELINE_CONFIG)
