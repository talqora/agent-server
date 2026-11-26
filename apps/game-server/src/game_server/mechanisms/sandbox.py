"""Playwright 浏览器沙箱:L2 运行时校验 / L3 交互校验(P1 启用,骨架已就位)。

设计(技术分析文档 §4.5 / §4.6 / §5):
- **延迟导入 playwright**:模块级不 import → 只开 L1 的部署(CI/未装浏览器)完全不受影响;
- **沙箱安全**:只加载本地 set_content(无外网导航权限)+ 页面级超时 + 用完即关;
- **断言全部确定性**:JS 表达式求值/点击选择器,无 LLM 参与;
  L2 = 无 console error + 游戏循环就绪(__H5_STATE__.ready);
  L3 = 按 config 的 answer_index 注入正确点击 → 得分/通关状态断言。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from game_server.mechanisms.registry import MechanismDef
from game_server.mechanisms.spec import GameSpec

logger = logging.getLogger("game_server.sandbox")

# quiz 骨架与断言集的 DOM/状态契约(与 templates/quiz/skeleton.html 严格一致)
OPTION_SELECTOR = 'button.option[data-index="{index}"]'


@dataclass(frozen=True)
class AssertStep:
    """一次沙箱断言步骤。"""

    name: str
    kind: str  # eval(JS 表达式求值,真值即通过)/ click(点击选择器)
    js: str = ""
    selector: str = ""


@dataclass(frozen=True)
class StepResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class SandboxReport:
    """一次沙箱校验的完整报告(L2 的 console_errors + 逐步断言结果)。"""

    passed: bool
    console_errors: list[str] = field(default_factory=list)
    steps: list[StepResult] = field(default_factory=list)


def load_l2_asserts(mechanism: MechanismDef) -> list[AssertStep]:
    """加载机制族断言集的静态部分(asserts.json 的 l2_asserts)。"""
    raw = json.loads((mechanism.template_dir / "asserts.json").read_text(encoding="utf-8"))
    return [
        AssertStep(
            name=str(item["name"]),
            kind=str(item["kind"]),
            js=str(item.get("js", "")),
        )
        for item in raw.get("l2_asserts", [])
    ]


def make_quiz_l3_steps(spec: GameSpec) -> list[AssertStep]:
    """按规格实例化 quiz 的 L3 交互断言:逐题点击正确答案 → 得分递增 → 通关。

    这是"每类机制自带断言集"的实例化:断言模板与机制族绑定,正确答案下标由
    config 驱动(确定性生成,不经 LLM)。
    """
    questions = spec.config.get("questions", [])
    steps: list[AssertStep] = []
    for i, question in enumerate(questions, start=1):
        answer = int(question["answer_index"])
        steps.append(
            AssertStep(
                name=f"q{i}_click_correct",
                kind="click",
                selector=OPTION_SELECTOR.format(index=answer),
            )
        )
        steps.append(
            AssertStep(
                name=f"q{i}_score_is_{i}",
                kind="eval",
                js=f"window.__H5_STATE__.score === {i}",
            )
        )
    steps.append(
        AssertStep(
            name="finished",
            kind="eval",
            js="window.__H5_STATE__.finished === true && window.__H5_STATE__.screen === 'finished'",
        )
    )
    return steps


class SandboxRunner:
    """Playwright 无头浏览器沙箱(骨架版:L2 就绪 + L3 注入已实现)。"""

    def __init__(self, *, headless: bool = True, timeout_ms: int = 15000) -> None:
        self._headless = headless
        self._timeout_ms = timeout_ms

    async def verify(self, html: str, steps: list[AssertStep]) -> SandboxReport:
        """在隔离页面中运行断言步骤;收集 console/page 错误。"""
        # 延迟导入:未安装 playwright 或只跑 L1 时,本模块可正常 import
        from playwright.async_api import async_playwright

        console_errors: list[str] = []

        def _on_console(msg: object) -> None:
            text = getattr(msg, "text", "")
            if getattr(msg, "type", "") == "error":
                console_errors.append(str(text))

        def _on_pageerror(exc: object) -> None:
            console_errors.append(str(exc))

        results: list[StepResult] = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=self._headless)
            page = await browser.new_page()
            page.on("console", _on_console)
            page.on("pageerror", _on_pageerror)
            # 本地加载(不导航外网):沙箱隔离 + 单文件产物
            await page.set_content(html, wait_until="load")
            for step in steps:
                results.append(await self._run_step(page, step))
            await browser.close()

        passed = not console_errors and all(result.passed for result in results)
        logger.info(
            "沙箱校验 %s(console 错误 %s 条,步骤 %s/%s 通过)",
            "通过" if passed else "失败",
            len(console_errors),
            sum(1 for r in results if r.passed),
            len(results),
        )
        return SandboxReport(passed=passed, console_errors=console_errors, steps=results)

    async def _run_step(self, page: object, step: AssertStep) -> StepResult:
        try:
            if step.kind == "eval":
                value = await page.evaluate(step.js)  # type: ignore[attr-defined]
                return StepResult(step.name, bool(value), f"eval 结果={value!r}")
            if step.kind == "click":
                await page.click(step.selector, timeout=self._timeout_ms)  # type: ignore[attr-defined]
                return StepResult(step.name, True, f"click {step.selector}")
            return StepResult(step.name, False, f"未知断言类型 {step.kind!r}")
        except Exception as exc:
            return StepResult(step.name, False, f"{exc.__class__.__name__}: {exc}")
