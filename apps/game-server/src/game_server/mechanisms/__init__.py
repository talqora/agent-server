"""机制族层(技术核心):注册表 / 规格 / 生成 / 填充 / 校验 / 沙箱。

给上层(生成编排 service)一个稳定入口:build_registry() 装配封闭机制族集合,
其余按需导入。
"""

from __future__ import annotations

from game_server.mechanisms.fill import TemplateFiller
from game_server.mechanisms.registry import (
    MECHANISM_QUIZ,
    TEMPLATES_ROOT,
    MechanismDef,
    MechanismRegistry,
)
from game_server.mechanisms.spec import (
    GameSpec,
    QuizConfig,
    QuizQuestion,
    ThemeConfig,
    baseline_spec,
)

__all__ = [
    "MECHANISM_QUIZ",
    "TEMPLATES_ROOT",
    "GameSpec",
    "MechanismDef",
    "MechanismRegistry",
    "QuizConfig",
    "QuizQuestion",
    "TemplateFiller",
    "ThemeConfig",
    "baseline_spec",
]


def build_registry() -> MechanismRegistry:
    """装配封闭机制族集合(新机制族在此注册:骨架 + 钩子契约 + 断言集)。"""
    return MechanismRegistry(
        [
            MechanismDef(
                key=MECHANISM_QUIZ,
                name="答题闯关",
                description="题干/选项/计分/闯关:适合知识测验、答题抽奖类互动(P0 唯一机制族)",
                config_model=QuizConfig,
                template_dir=TEMPLATES_ROOT / "quiz",
            ),
        ]
    )
