"""沙箱 L2/L3 的真实浏览器单测(需要 playwright 已装、chromium 已装)。"""

from __future__ import annotations

import pytest
from game_server.mechanisms.baseline import baseline
from game_server.mechanisms.sandbox import SandboxRunner
from game_server.mechanisms.shell import inject_shell

pytestmark = pytest.mark.asyncio


async def test_baseline_sandbox_l2_l3() -> None:
    code, playlist = baseline()
    html = inject_shell(code, playlist)
    runner = SandboxRunner(headless=True, timeout_ms=15000)
    l2 = await runner.verify_l2(html)
    assert l2.passed, l2.console_errors
    l3 = await runner.run_playlist(html, playlist)
    assert l3.passed, [s.detail for s in l3.steps if not s.passed]
