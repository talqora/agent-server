"""LLM 写游戏代码 + 试玩清单(围栏输出解析 + 重试/修复)。

关键设计(技术方案 02 / 06):
- LLM 直接写单文件 HTML 游戏代码,零中间层(无构件/DSL/模板);
- 输出两段 markdown 围栏:```html(完整单文件游戏)+ ```json(试玩清单);
- temperature=0 固定;每次调用 = 全新 messages(修复/编辑只带「当前代码 + 错误报告/指令」);
- 解析失败 / L0 失败 → 喂回重试 ≤3(debug/03 教训:raw 变量作用域),耗尽抛 CodeGenerationError。

三方契约对齐(debug/05 教训):系统提示词必须包含固定短语「H5 小游戏开发专家」——
仓库根 tools/llm_stub.py 按该短语识别 game 场景。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from agent_core.llm import ChatCompletionMessageParam, LlmClient

from game_server.mechanisms.playlist import Playlist, parse_playlist

logger = logging.getLogger("game_server.codegen")

# 三方契约对齐的固定 marker(生成/修复/编辑共用;llm-stub 据此识别 game 场景)
ROLE_MARKER = "H5 小游戏开发专家"

# 产物契约教学(观测外壳用法 + 单文件自包含)
_CONTRACT_GUIDE = """## 产物契约(必须遵守)
- 单文件自包含:所有 CSS/JS 内联在同一个 HTML 里,不引用任何外部资源(src/href 只能指向 data:/#/javascript:void),不加载外网;
- 观测外壳:框架会注入 window.__H5_STATE__({ready, finished, screen, score})。DOMContentLoaded 后 ready 会自动置 true;游戏通关/结束时必须调用 window.H5.finish(score)(传分数,没有分数可传 null);得分变化可调用 window.H5.setScore(n);
- DOM 随意:用什么元素、画布、动画、结构,框架一概不管。
"""

# 试玩清单教学(op 受控集合 + 断言规范 + 精确字段示例)
_PLAYLIST_GUIDE = """## 试玩清单(JSON)教学
清单是你游戏的可玩性测试用例,框架会按清单在浏览器里逐步实测。
**字段名必须与下例完全一致**(每个 step 都要有 name 字段,取值随意):
- 顶层只有 4 个键:title / win / steps / final;
- steps 是步骤数组,每条 = {"name": 步骤名, "op": ..., ...参数},op 只允许四种:
  - click:需 selector(CSS 选择器);
  - key:需 key(如 "ArrowRight" / " ");
  - wait:需 ms(毫秒,50..10000);
  - eval:需 js(要执行的 JS 表达式);
- expect(可选)写在 step 里(不是顶层),与 final(必填,顶层)都是 JS 表达式,
  可引用 window.__H5_STATE__ 与 document,沙盒求值真值即通过;
- 别写恒真断言(如 "1===1");别在 expect 里做"未来才会发生"的强假设,用 wait 铺路。

完整示例(结构与字段名照此,内容换成你的游戏):
    {
      "title": "贪吃蛇",
      "win": "蛇吃到食物得分",
      "steps": [
        { "name": "开局就绪", "op": "wait", "ms": 800, "expect": "window.__H5_STATE__.ready === true" },
        { "name": "向右移动", "op": "key", "key": "ArrowRight" },
        { "name": "吃到食物", "op": "wait", "ms": 2500, "expect": "window.__H5_STATE__.score > 0" }
      ],
      "final": "window.__H5_STATE__.finished === true"
    }
"""

# 常见自检清单
_SELF_CHECK_GUIDE = """## 常见自检
- 无 console 错误;事件已正确绑定;胜负路径可达(能真正玩到通关);
- 单文件无外链;清单步骤与代码实际行为一致。
"""


def _build_system_prompt(*, editor: bool = False) -> str:
    head = (
        f'你是互动 H5 小游戏的"{ROLE_MARKER}",根据用户需求直接编写可玩的单文件 HTML 游戏。'
        if not editor
        else f'你是互动 H5 小游戏的"{ROLE_MARKER}":根据用户的新要求,在当前游戏代码基础上修改,输出修改后的完整代码与清单。'
    )
    return (
        head
        + "\n\n"
        + _CONTRACT_GUIDE
        + "\n\n"
        + _PLAYLIST_GUIDE
        + "\n\n"
        + _SELF_CHECK_GUIDE
        + "\n\n## 输出格式(严格)\n"
        + "只输出两段 markdown 围栏,不要任何其它文字:\n"
        + "第一段 ```html(完整单文件游戏);第二段 ```json(试玩清单)。"
    )


class CodeGenerationError(RuntimeError):
    """代码生成/修复/编辑失败(重试耗尽仍无法产出合法代码+清单)。"""


def _extract_code_and_playlist(text: str) -> tuple[str, Playlist]:
    """从 LLM 输出中提取 html 代码与 json 清单;失败抛 ValueError(中文)。

    容错顺序:优先围栏;html 无围栏取 <!DOCTYPE/<html 起至 </html> 止;
    json 无围栏取首 { 至末 }。
    """
    code = _extract_code(text)
    if not code.strip() or ("<html" not in code.lower() and "<!doctype" not in code.lower()):
        raise ValueError("输出中找不到完整 HTML 游戏代码(<html 或 <!DOCTYPE 缺失)")
    playlist_raw = _extract_json(text)
    playlist = parse_playlist(playlist_raw)
    return code, playlist


def _extract_code(text: str) -> str:
    fenced = re.search(r"```html\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        return fenced.group(1)
    lowered = text.lower()
    doctype = lowered.find("<!doctype")
    html_open = lowered.find("<html")
    start = doctype if doctype != -1 else html_open
    if start == -1:
        return ""
    end = lowered.find("</html>", start)
    if end == -1:
        return text[start:]
    return text[start : end + len("</html>")]


def _extract_json(text: str) -> dict[str, Any]:
    fenced = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("输出中找不到试玩清单 JSON 对象")
        raw = text[start : end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("输出中试玩清单不是 JSON 对象")
    return parsed


class _CodeLLMBase:
    """CodeGenerator / CodeRepairer / CodeEditor 共享:提示词 + 解析重试循环。"""

    def __init__(self, llm: LlmClient, *, max_attempts: int = 3) -> None:
        self._llm = llm
        self._max_attempts = max_attempts

    async def _chat_for_code(
        self, system_prompt: str, user_content: str, *, tag: str
    ) -> tuple[str, Playlist]:
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        last_error = ""
        for attempt in range(1, self._max_attempts + 1):
            raw = ""  # debug/03 教训:循环内先声明默认值
            try:
                raw = await self._llm.chat(messages, temperature=0)
                code, playlist = _extract_code_and_playlist(raw)
                return code, playlist
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"
                # 诊断:失败时记录原始输出摘要(定位提取/解析问题,不含敏感信息)
                logger.warning(
                    "%s 第 %s/%s 次失败: %s; raw 前 300 字符=%r",
                    tag,
                    attempt,
                    self._max_attempts,
                    last_error,
                    raw[:300],
                )
                messages.append({"role": "assistant", "content": raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"你的输出不合法,原因:{last_error}。请只输出修正后的两段围栏(html + json)。",
                    }
                )
        raise CodeGenerationError(f"{tag}失败(重试 {self._max_attempts} 次): {last_error}")


class CodeGenerator(_CodeLLMBase):
    """一句话需求 → (code, Playlist)。"""

    def _system_prompt(self) -> str:
        return _build_system_prompt()

    async def generate(self, requirement: str, feedback: str | None = None) -> tuple[str, Playlist]:
        user_content = (
            requirement
            if not feedback
            else f"{requirement}\n\n上一轮生成失败,原因:\n{feedback}\n请修正后重新输出。"
        )
        return await self._chat_for_code(self._system_prompt(), user_content, tag="代码生成")


class CodeRepairer(_CodeLLMBase):
    """验证失败 → 修复后的 (code, Playlist)。"""

    def _system_prompt(self) -> str:
        return _build_system_prompt()

    async def repair(self, code: str, playlist: Playlist, errors: str) -> tuple[str, Playlist]:
        user_content = (
            f"你的游戏未通过验证。错误报告:\n{errors}\n\n"
            f"当前试玩清单:\n{json.dumps(playlist.model_dump(mode='json'), ensure_ascii=False)}\n\n"
            f"当前代码:\n{code}\n\n"
            "请修复代码(保持清单与实际一致,必要时同步修正清单),只输出修复后的两段围栏。"
        )
        return await self._chat_for_code(self._system_prompt(), user_content, tag="代码修复")


class CodeEditor(_CodeLLMBase):
    """多轮:当前代码 + 清单 + 指令 → (code, Playlist)。"""

    def _system_prompt(self) -> str:
        return _build_system_prompt(editor=True)

    async def edit(
        self, code: str, playlist: Playlist, instruction: str, feedback: str | None = None
    ) -> tuple[str, Playlist]:
        user_content = (
            f"当前代码:\n{code}\n\n"
            f"当前试玩清单:\n{json.dumps(playlist.model_dump(mode='json'), ensure_ascii=False)}\n\n"
            f"修改要求:\n{instruction}"
        )
        if feedback:
            user_content += f"\n\n上一轮修改失败,原因:\n{feedback}\n请修正后重新输出。"
        return await self._chat_for_code(self._system_prompt(), user_content, tag="代码编辑")


__all__ = [
    "ROLE_MARKER",
    "CodeEditor",
    "CodeGenerationError",
    "CodeGenerator",
    "CodeRepairer",
    "_extract_code_and_playlist",
]
