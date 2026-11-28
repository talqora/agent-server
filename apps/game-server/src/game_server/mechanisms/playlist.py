"""试玩清单 schema(LLM 自产的确定性测试用例,强类型)。

清单是「可玩性裁判」的唯一载体:LLM 写代码的同时,必须产出它自己游戏的
可玩性测试清单。框架不解读它的玩法,只执行它的测试(op 是受控集合,
expect/final 是 JS 表达式,沙盒求值真值即通过)。

契约(主代理裁定,勿改):
- ``PlaylistStep``:单步(op ∈ {click,key,wait,eval} + 参数一致性 + 可选 expect);
- ``Playlist``:title / win / steps(1..30) / final(通关断言,必填);
- ``parse_playlist``:model_validate 包装,非法抛 ValueError(中文)。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# 单步支持的受控操作集合(沙盒执行器的分派依据)
_OPS = ("click", "key", "wait", "eval")


class PlaylistStep(BaseModel):
    """试玩清单的一步操作 + 可选断言。

    op 与参数一致性由 model_validator 强制:
    - click 需 selector;key 需 key;wait 需 ms;eval 需 js。
    非法即抛 ValueError(中文),供 codegen 喂回 LLM 修正。
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    op: Literal["click", "key", "wait", "eval"]
    selector: str | None = None  # op=click 必填
    key: str | None = None  # op=key 必填
    ms: int | None = Field(default=None, ge=50, le=10000)  # op=wait 必填
    js: str | None = None  # op=eval 必填
    expect: str | None = None  # 可选断言(JS 表达式,真值即过)

    @model_validator(mode="after")
    def _op_param_consistency(self) -> PlaylistStep:
        if self.op == "click" and not self.selector:
            raise ValueError("op=click 的步骤必须提供 selector(选择器)")
        if self.op == "key" and not self.key:
            raise ValueError("op=key 的步骤必须提供 key(按键名)")
        if self.op == "wait" and self.ms is None:
            raise ValueError("op=wait 的步骤必须提供 ms(等待毫秒数)")
        if self.op == "eval" and not self.js:
            raise ValueError("op=eval 的步骤必须提供 js(要执行的 JS 表达式)")
        return self


class Playlist(BaseModel):
    """一份完整试玩清单(标题 + 通关描述 + 步骤 + 通关断言)。

    顶层 extra=ignore:LLM 偶尔把 expect 等字段误放到顶层,宽容忽略(无语义歧义);
    功能字段(steps 的 op/参数、final)仍强校验,结构漂移照样被 L0 拒。
    """

    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=100)
    win: str = Field(min_length=1, max_length=200)  # 通关条件描述
    steps: list[PlaylistStep] = Field(min_length=1, max_length=30)
    final: str = Field(min_length=1, max_length=300)  # 通关断言(必填)

    @model_validator(mode="before")
    @classmethod
    def _fill_step_names(cls, data: Any) -> Any:
        """LLM 偶尔漏写 step 的 name——它是错误报告定位用的诊断字段,缺失时自动补全,
        不因这类无害漂移拒掉整份清单(op/参数等功能字段仍严格)。"""
        if isinstance(data, dict):
            steps = data.get("steps")
            if isinstance(steps, list):
                for i, step in enumerate(steps, start=1):
                    if isinstance(step, dict) and not step.get("name"):
                        step["name"] = f"步骤{i}"
        return data


def parse_playlist(raw: dict[str, Any]) -> Playlist:
    """把 LLM 产出的清单 JSON 解析为强类型 Playlist;非法抛 ValueError(中文)。"""
    return Playlist.model_validate(raw)


__all__ = ["Playlist", "PlaylistStep", "parse_playlist"]
