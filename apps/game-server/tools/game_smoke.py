"""game-server P0 冒烟:不依赖中间件(PG/Pulsar),验证 LLM→规格→填充→L1 核心链路。

流程:自起 llm-stub(临时端口)→ 对内置需求集逐条:
  SpecGenerator.generate → TemplateFiller.fill → verify_l1 → 产物落 /tmp/game-smoke/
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
from game_server.mechanisms import TemplateFiller, build_registry
from game_server.mechanisms.specgen import SpecGenerator
from game_server.mechanisms.verify import verify_l1

STUB_PORT = 11500
OUT_DIR = Path("/tmp/game-smoke")

# (需求, 期望机制族, 期望标题关键词)
CASES: list[tuple[str, str, str]] = [
    ("做个答题闯关", "quiz", "趣味答题"),
    ("做个答题闯关,中秋主题", "quiz", "中秋"),
    ("做个答题抽奖的活动", "quiz", "抽奖"),
    ("帮我做一个知识测验小游戏", "quiz", "趣味答题"),
]


async def run_cases(llm: LlmClient) -> bool:
    registry = build_registry()
    generator = SpecGenerator(llm, registry)
    filler = TemplateFiller()
    all_passed = True
    for requirement, expected_mechanism, title_keyword in CASES:
        spec = await generator.generate(requirement)
        mechanism_ok = spec.mechanism == expected_mechanism
        title_ok = title_keyword in str(spec.config.get("title", ""))
        mechanism = registry.get(spec.mechanism)
        if mechanism is None:
            print(f"✗ {requirement!r}:机制族未注册")
            all_passed = False
            continue
        html = filler.fill(mechanism, spec)
        l1 = verify_l1(html, spec)
        ok = mechanism_ok and title_ok and l1.passed
        if ok:
            (OUT_DIR / f"{expected_mechanism}-{title_keyword}.html").write_text(
                html, encoding="utf-8"
            )
        print(
            f"{'✓' if ok else '✗'} {requirement!r} → mechanism={spec.mechanism}"
            f" title={spec.config.get('title')!r} L1={'通过' if l1.passed else l1.errors}"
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
