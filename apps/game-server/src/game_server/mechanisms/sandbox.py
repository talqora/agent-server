"""Playwright 浏览器沙箱:L2 运行时校验 / L3 按清单实测。

设计(技术方案 03):
- **延迟导入 playwright**:模块级不 import → 未装浏览器时模块可正常 import;
- **沙箱安全**:只加载本地 set_content(无外网导航)+ 页面级超时 + 用完即关;
- L2 = 无 console/page error + ready=true(一条断言);
- L3 = 按试玩清单逐步执行(click/key/wait/eval + expect),最后执行 final。

注意(debug/12 教训):执行器本身不加 sleep,节奏由清单声明(清单作者写 wait)。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from game_server.mechanisms.playlist import Playlist, PlaylistStep

logger = logging.getLogger("game_server.sandbox")


@dataclass(frozen=True)
class StepResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class SandboxReport:
    """一次沙箱校验的完整报告(console_errors + 逐步结果)。"""

    passed: bool
    console_errors: list[str] = field(default_factory=list)
    steps: list[StepResult] = field(default_factory=list)


class SandboxRunner:
    """Playwright 无头浏览器沙箱(L2 就绪 + L3 清单执行)。"""

    def __init__(self, *, headless: bool = True, timeout_ms: int = 15000) -> None:
        self._headless = headless
        self._timeout_ms = timeout_ms

    async def verify_l2(self, html: str) -> SandboxReport:
        """L2:set_content 后 eval ready 断言;passed = 无 console error 且 ready。"""
        # 延迟导入:未安装 playwright 或只跑 L1 时,本模块可正常 import
        from playwright.async_api import async_playwright

        console_errors: list[str] = []

        def _on_console(msg: object) -> None:
            text = getattr(msg, "text", "")
            if getattr(msg, "type", "") == "error":
                console_errors.append(str(text))

        def _on_pageerror(exc: object) -> None:
            console_errors.append(str(exc))

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=self._headless)
            page = await browser.new_page()
            page.on("console", _on_console)
            page.on("pageerror", _on_pageerror)
            await page.set_content(html, wait_until="load")
            ready = bool(
                await page.evaluate("window.__H5_STATE__ && window.__H5_STATE__.ready === true")
            )
            await browser.close()

        passed = not console_errors and ready
        steps = [StepResult("ready", ready, f"ready={ready}")]
        logger.info(
            "沙箱 L2 %s(console 错误 %s 条)", "通过" if passed else "失败", len(console_errors)
        )
        return SandboxReport(passed=passed, console_errors=console_errors, steps=steps)

    async def run_playlist(self, html: str, playlist: Playlist) -> SandboxReport:
        """L3:按清单逐步执行;最后执行 final(步骤名 "final")。

        每步执行后若 expect 非空 → evaluate 真值记通过,失败记录实际值。
        单步异常 → StepResult 失败(记异常文本)。
        """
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
            await page.set_content(html, wait_until="load")
            for step in playlist.steps:
                results.append(await self._run_step(page, step))
            results.append(await self._run_final(page, playlist.final))
            await browser.close()

        passed = not console_errors and all(r.passed for r in results)
        logger.info(
            "沙箱 L3 %s(console 错误 %s 条,步骤 %s/%s 通过)",
            "通过" if passed else "失败",
            len(console_errors),
            sum(1 for r in results if r.passed),
            len(results),
        )
        return SandboxReport(passed=passed, console_errors=console_errors, steps=results)

    async def _run_step(self, page: object, step: PlaylistStep) -> StepResult:
        try:
            if step.op == "click":
                await page.click(step.selector, timeout=self._timeout_ms)  # type: ignore[attr-defined]
            elif step.op == "key":
                await page.keyboard.press(step.key)  # type: ignore[attr-defined]
            elif step.op == "wait":
                await page.wait_for_timeout(step.ms)  # type: ignore[attr-defined]
            elif step.op == "eval":
                await page.evaluate(step.js)  # type: ignore[attr-defined]
            if step.expect is not None:
                value = await page.evaluate(step.expect)  # type: ignore[attr-defined]
                if not bool(value):
                    return StepResult(step.name, False, f"expect 不成立,实际值={value!r}")
            return StepResult(step.name, True, f"op={step.op}")
        except Exception as exc:
            return StepResult(step.name, False, f"{exc.__class__.__name__}: {exc}")

    async def _run_final(self, page: object, final_js: str) -> StepResult:
        try:
            value = await page.evaluate(final_js)  # type: ignore[attr-defined]
            if not bool(value):
                return StepResult("final", False, f"通关断言不成立,实际值={value!r}")
            return StepResult("final", True, "通关断言通过")
        except Exception as exc:
            return StepResult("final", False, f"{exc.__class__.__name__}: {exc}")


__all__ = ["SandboxReport", "SandboxRunner", "StepResult"]
