"""规格生成:自然语言 → 结构化规格(机制族路由 + 参数抽取,一次 LLM 调用)。

关键设计(技术分析文档 §4.1 / §4.3):
- 机制族是封闭集合(好分类);参数是开放字段(LLM 自由抽取,但受 schema 硬约束);
- 输出必须是纯 JSON({"mechanism", "config"}),解析/校验失败 → 把错误喂回 LLM 重试
  (限 N 次),全部失败抛 SpecGenerationError;
- temperature=0 固定:结构确定性的第一道闸;内容漂移由评测集回归治理。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from agent_core.llm import ChatCompletionMessageParam, LlmClient

from game_server.mechanisms.registry import MechanismRegistry
from game_server.mechanisms.spec import GameSpec

logger = logging.getLogger("game_server.specgen")

_ROUTING_SYSTEM = """你是互动 H5 小游戏的"需求解析器":把用户一句话需求,映射到封闭的机制族并抽取玩法参数。

机制族是封闭集合(只能从下列选一个):
{mechanisms}

规则:
1. 只输出一个 JSON 对象,不要输出任何解释、markdown 代码块或其他文本;
2. JSON 结构:{{"mechanism": "<机制族 key>", "config": {{机制族参数}}}};
3. 参数必须符合该机制族的 schema:
{schemas}
4. 主题/文案要贴合用户需求(如"中秋节主题"→ 题目内容与配色体现中秋);
5. 题目要有确定唯一正确答案;answer_index 是正确选项下标(从 0 开始)。"""


class SpecGenerationError(RuntimeError):
    """规格生成失败(重试耗尽仍无法产出合法 JSON)。"""


def _extract_json(text: str) -> dict[str, Any]:
    """从 LLM 输出中提取 JSON(容忍 markdown 围栏与前后杂文本)。"""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"输出中找不到 JSON 对象: {text[:200]!r}")
        raw = text[start : end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"输出不是 JSON 对象: {raw[:200]!r}")
    return parsed


class SpecGenerator:
    """LLM 规格生成器(机制族路由 + 参数抽取)。"""

    def __init__(
        self, llm: LlmClient, registry: MechanismRegistry, *, max_attempts: int = 3
    ) -> None:
        self._llm = llm
        self._registry = registry
        self._max_attempts = max_attempts

    def _system_prompt(self) -> str:
        schemas = "\n".join(
            f"机制族 {m.key}:{m.config_model.model_json_schema()}"
            for m in self._registry.definitions()
        )
        return _ROUTING_SYSTEM.format(mechanisms=self._registry.describe(), schemas=schemas)

    async def generate(self, requirement: str, feedback: str | None = None) -> GameSpec:
        """把一句话需求解析为已校验规格;失败重试并携带错误信息。

        feedback:修复循环传入的上一轮失败原因(喂回 LLM 修正)。
        """
        user_content = (
            requirement
            if not feedback
            else f"{requirement}\n\n上一轮生成失败,原因:\n{feedback}\n请修正后重新输出。"
        )
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": self._system_prompt()},
            {"role": "user", "content": user_content},
        ]
        last_error = ""
        for attempt in range(1, self._max_attempts + 1):
            raw = ""
            try:
                raw = await self._llm.chat(messages, temperature=0)
                parsed = _extract_json(raw)
                mechanism = str(parsed["mechanism"])
                config_raw = parsed.get("config")
                if config_raw is None:
                    # 宽容 LLM 的扁平输出:除 mechanism 外的字段整体视作参数
                    config_raw = {k: v for k, v in parsed.items() if k != "mechanism"}
                if not isinstance(config_raw, dict):
                    raise ValueError(f"config 必须是 JSON 对象: {config_raw!r}")
                config = self._registry.validate_config(mechanism, config_raw)
                return GameSpec(mechanism=mechanism, config=config)
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"
                logger.warning(
                    "规格生成第 %s/%s 次失败: %s", attempt, self._max_attempts, last_error
                )
                # 把错误喂回 LLM:让它看到 schema 拒绝理由,下次修正
                messages.append({"role": "assistant", "content": raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"你的输出不合法,原因:{last_error}。请只输出修正后的 JSON。",
                    }
                )
        raise SpecGenerationError(f"规格生成失败(重试 {self._max_attempts} 次): {last_error}")
