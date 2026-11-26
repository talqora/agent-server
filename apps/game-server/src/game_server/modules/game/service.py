"""Game 生成编排(worker 侧):需求理解 → 规格 → 骨架填充 → 分层验证 → 产物落盘。

完整闭环(技术分析文档 §3 架构 + §4.7 事件流):
    一句话需求 ──LLM──▶ 机制族路由 + 规格(JSON schema 硬校验)
    ──确定性填充──▶ 单文件 HTML(稳定骨架,LLM 不写游戏代码)
    ──L1 静态校验──▶ 失败则修复循环(喂回 LLM,限 N 次)──▶ 超限回退模板基线
    ──L2/L3 沙箱(可选,P1)──▶ 产物落盘 + 分享路径
全程经 RunEngine.emit 落库 + 广播:生成过程可回放(差异化亮点)。
"""

from __future__ import annotations

import logging
from pathlib import Path

from agent_core.llm import LlmClient
from agent_core.run_engine import RunEngine, RunRecord

from game_server.mechanisms import (
    GameSpec,
    MechanismRegistry,
    TemplateFiller,
    baseline_spec,
    build_registry,
)
from game_server.mechanisms.kinds import (
    EVT_CODE_GENERATED,
    EVT_FALLBACK_BASELINE,
    EVT_FIX_APPLIED,
    EVT_MECHANISM_ROUTED,
    EVT_SANDBOX_LAUNCHED,
    EVT_SPEC_GENERATED,
    EVT_VERIFY_FAILED,
    EVT_VERIFY_L1_PASSED,
    EVT_VERIFY_L2_PASSED,
    EVT_VERIFY_L3_PASSED,
)
from game_server.mechanisms.sandbox import (
    SandboxRunner,
    load_l2_asserts,
    make_quiz_l3_steps,
)
from game_server.mechanisms.specgen import SpecGenerator
from game_server.mechanisms.verify import verify_l1
from game_server.settings import Settings

logger = logging.getLogger("game_server.generation")


class GenerationFailedError(RuntimeError):
    """生成闭环失败(修复循环耗尽且基线回退也失败)。"""


def artifact_root(settings: Settings) -> Path:
    """产物落盘根目录:相对路径固定解析到 apps/game-server/(不随 CWD 漂移)。

    P2 迁移对象存储后,这里换成存储客户端;目录内以 run_id 为子目录存放单文件产物。
    """
    root = Path(settings.game_artifact_dir)
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[4] / root
    return root


def play_url(run_id: str) -> str:
    """产物的分享/试玩相对路径(HTTP 层挂载)。"""
    return f"/api/game/games/{run_id}/play"


class GameGenerationService:
    """单次生成的编排器(worker 进程持有,逐 run 调用)。"""

    def __init__(
        self,
        *,
        llm: LlmClient,
        run_engine: RunEngine,
        settings: Settings,
        registry: MechanismRegistry | None = None,
    ) -> None:
        self._llm = llm
        self._run_engine = run_engine
        self._settings = settings
        self._registry = registry or build_registry()
        self._specgen = SpecGenerator(llm, self._registry)
        self._filler = TemplateFiller()

    async def generate(self, run: RunRecord) -> str:
        """执行生成闭环,返回产物 playUrl。异常会向上抛(processor 统一 fail)。"""
        run_id = run.run_id
        spec = await self._specgen.generate(run.task)

        await self._run_engine.emit(
            run_id,
            EVT_MECHANISM_ROUTED,
            {"mechanism": spec.mechanism},
        )
        await self._run_engine.emit(run_id, EVT_SPEC_GENERATED, {"spec": spec.config_json()})

        html, spec = await self._fill_with_fix_loop(run, spec)

        levels = self._settings.verify_levels()
        await self._verify_sandbox(run_id, spec, html, levels)

        artifact_dir = artifact_root(self._settings) / run_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "index.html").write_text(html, encoding="utf-8")

        await self._run_engine.emit(
            run_id,
            EVT_CODE_GENERATED,
            {"playUrl": play_url(run_id), "lines": html.count(chr(10)) + 1},
        )
        return play_url(run_id)

    async def _fill_with_fix_loop(self, run: RunRecord, spec: GameSpec) -> tuple[str, GameSpec]:
        """骨架填充 + L1 静态校验 + 修复循环(限次 → 回退模板基线)。"""
        run_id = run.run_id
        html = self._fill(spec)
        result = verify_l1(html, spec)

        rounds = 0
        while not result.passed and rounds < self._settings.game_max_fix_rounds:
            rounds += 1
            await self._run_engine.emit(
                run_id, EVT_VERIFY_FAILED, {"level": "l1", "errors": result.errors}
            )
            # 错误定位 → 喂回生成层(重新出规格,再填再验)
            spec = await self._specgen.generate(run.task, feedback="; ".join(result.errors))
            html = self._fill(spec)
            await self._run_engine.emit(run_id, EVT_FIX_APPLIED, {"round": rounds})
            result = verify_l1(html, spec)

        if not result.passed:
            # 修复循环失控:回退模板基线重新填(基线必过 L1,兜底保证有产物)
            logger.warning("run=%s 修复循环 %s 次仍失败,回退模板基线", run_id, rounds)
            await self._run_engine.emit(run_id, EVT_FALLBACK_BASELINE, {"errors": result.errors})
            spec = baseline_spec(spec.mechanism)
            html = self._fill(spec)
            result = verify_l1(html, spec)
            if not result.passed:
                raise GenerationFailedError(f"基线回退后 L1 仍失败: {result.errors}")

        await self._run_engine.emit(run_id, EVT_VERIFY_L1_PASSED, {})
        return html, spec

    def _fill(self, spec: GameSpec) -> str:
        mechanism = self._registry.get(spec.mechanism)
        if mechanism is None:
            raise GenerationFailedError(f"规格机制族未注册: {spec.mechanism!r}")
        return self._filler.fill(mechanism, spec)

    async def _verify_sandbox(
        self, run_id: str, spec: GameSpec, html: str, levels: list[str]
    ) -> None:
        """L2/L3 沙箱校验(P1 启用;未开启时跳过)。"""
        if "l2" not in levels and "l3" not in levels:
            return
        await self._run_engine.emit(run_id, EVT_SANDBOX_LAUNCHED, {})
        mechanism = self._registry.get(spec.mechanism)
        if mechanism is None:
            raise GenerationFailedError(f"规格机制族未注册: {spec.mechanism!r}")

        runner = SandboxRunner(
            headless=self._settings.game_sandbox_headless,
            timeout_ms=self._settings.game_sandbox_timeout_ms,
        )
        steps = load_l2_asserts(mechanism)
        if "l3" in levels:
            steps.extend(make_quiz_l3_steps(spec))
        report = await runner.verify(html, steps)
        if not report.passed:
            await self._run_engine.emit(
                run_id,
                EVT_VERIFY_FAILED,
                {"level": "l2/l3", "consoleErrors": report.console_errors, "steps": report.steps},
            )
            raise GenerationFailedError(f"沙箱校验失败: {report}")
        if "l2" in levels:
            await self._run_engine.emit(run_id, EVT_VERIFY_L2_PASSED, {})
        if "l3" in levels:
            await self._run_engine.emit(run_id, EVT_VERIFY_L3_PASSED, {})


__all__ = [
    "GameGenerationService",
    "GenerationFailedError",
    "artifact_root",
    "play_url",
]
