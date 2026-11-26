"""机制族注册表:封闭集合(可枚举)+ 三件套(骨架/钩子契约/断言集)。

设计思想(技术分析文档 §4.2):
- **机制族是封闭集合**:路由不是开放式生成,而是"分类 + 参数抽取"——分类可靠、
  生成可控(参数有 schema 约束)、验证可断言(每类机制有既定断言集);
- **三件套**:
  - 骨架代码(skeleton.html):稳定的游戏循环 + 渲染 + 状态机,禁止 LLM 触碰;
  - 钩子契约(config_model):LLM 只填这里的 JSON 参数(题目/主题/文案);
  - 断言集(asserts.json):该机制的 L3 交互断言模板(确定性,无 LLM 参与)。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

# 机制族模板资产根目录:src/game_server/templates/<mechanism>/
TEMPLATES_ROOT = Path(__file__).resolve().parents[1] / "templates"

MECHANISM_QUIZ = "quiz"


@dataclass(frozen=True)
class MechanismDef:
    """一个机制族的完整定义(三件套)。"""

    key: str  # 机制族标识,出现在规格 JSON 的 mechanism 字段
    name: str  # 中文名,进 LLM 路由提示词
    description: str  # 一句话能力描述,进 LLM 路由提示词
    config_model: type[BaseModel]  # 钩子契约:参数 JSON schema(pydantic)
    template_dir: Path  # 骨架资产目录(含 skeleton.html / asserts.json)


class MechanismRegistry:
    """机制族注册表(进程内单例,启动时构建)。"""

    def __init__(self, mechanisms: list[MechanismDef]) -> None:
        self._by_key = {m.key: m for m in mechanisms}

    def keys(self) -> list[str]:
        return list(self._by_key)

    def definitions(self) -> list[MechanismDef]:
        """全部机制族定义(注册顺序)。"""
        return list(self._by_key.values())

    def get(self, key: str) -> MechanismDef | None:
        return self._by_key.get(key)

    def describe(self) -> str:
        """给 LLM 路由提示词用的机制族描述(封闭集合清单)。"""
        lines = [f"- {m.key}({m.name}):{m.description}" for m in self._by_key.values()]
        return "\n".join(lines)

    def validate_config(self, key: str, raw: dict[str, object]) -> dict[str, object]:
        """按机制族 schema 校验参数;返回规范化后的 dict(非法即抛 ValueError)。

        这是规格的"硬校验"——规格即契约:生成器只按规格填模板,验证器只按规格断言。
        """
        mechanism = self._by_key.get(key)
        if mechanism is None:
            raise ValueError(f"未知机制族 {key!r};封闭集合为 {self.keys()}")
        validated = mechanism.config_model.model_validate(raw)
        return validated.model_dump()
