"""game-server R0 冒烟:不依赖中间件(PG/Pulsar),验证 LLM 写代码 → 注入 → L0/L1 → 沙箱 L2/L3 闭环。

流程:自起 llm-stub(临时端口)→ 对内置需求集逐条:
  CodeGenerator.generate → inject_shell → verify_l0/l1 → SandboxRunner.verify_l2 + run_playlist
全部通过才退出 0;任一失败打印原因并退出 1。

用法(仓库根):``uv run python apps/game-server/tools/game_smoke.py``(或 make game-smoke)
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from agent_core.llm import LlmClient
from game_server.mechanisms import CodeGenerator, SandboxRunner, inject_shell, verify_l0, verify_l1

STUB_PORT = 11500
OUT_DIR = Path("/tmp/game-smoke")

# 内置需求集(4 条;stub 对全部需求返回同一确定性代码+清单)
CASES: list[str] = [
    "做个贪吃蛇",
    "做个答题闯关",
    "帮我做一个点击挑战",
    "做一个打地鼠小游戏",
]


async def run_cases(llm: LlmClient) -> bool:
    generator = CodeGenerator(llm)
    runner = SandboxRunner(headless=True, timeout_ms=15000)
    all_passed = True
    for i, requirement in enumerate(CASES):
        code, playlist = await generator.generate(requirement)
        html = inject_shell(code, playlist)
        l0 = verify_l0(code, playlist)
        l1 = verify_l1(html, playlist)
        l2 = await runner.verify_l2(html)
        l3 = await runner.run_playlist(html, playlist)
        ok = l0.passed and l1.passed and l2.passed and l3.passed
        if ok:
            (OUT_DIR / f"case-{i}.html").write_text(html, encoding="utf-8")
        print(
            f"{'✓' if ok else '✗'} {requirement!r} → title={playlist.title!r} "
            f"L0={'过' if l0.passed else l0.errors} "
            f"L1={'过' if l1.passed else l1.errors} "
            f"L2={'过' if l2.passed else l2.console_errors} "
            f"L3={'过' if l3.passed else [s.detail for s in l3.steps if not s.passed]}"
        )
        all_passed = all_passed and ok
    return all_passed


def wait_stub_ready(timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{STUB_PORT}/healthz", timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"llm-stub 未在 {timeout_s}s 内就绪")


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # llm-stub 是仓库全局工具(rag/game 共用),仍在仓库根 tools/
    stub = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[3] / "tools" / "llm_stub.py"),
            "--port",
            str(STUB_PORT),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_stub_ready()
        llm = LlmClient(
            base_url=f"http://127.0.0.1:{STUB_PORT}/v1",
            api_key="stub",
            chat_model="stub-model",
            embed_model="stub-embed",
        )
        ok = asyncio.run(run_cases(llm))
        print(f"\n冒烟结果:{'全部通过 ✓' if ok else '存在失败 ✗'}(产物目录 {OUT_DIR})")
        return 0 if ok else 1
    finally:
        stub.terminate()
        stub.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
