"""Game 生成编排(worker 侧):LLM 写代码 → 注入外壳 → 分层验证 → 修复 → 落盘。

首轮生成(kind=game):
    一句话需求 ──LLM──▶ (代码 + 清单) ──注入外壳──▶ HTML ──L0/L1(+L2/L3)──▶ 产物
多轮修改(kind=game_edit,见 docs/技术方案/06):
    当前代码 + 当前清单 + 新指令 ──LLM──▶ 新代码 ──注入──▶ 新 HTML ──验证──▶ 覆盖产物
    失败安全:修改轮失败不推进 current_run_id,旧产物保留。

全程经 RunEngine.emit 落库 + 广播:生成/修改过程可回放。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from agent_core.llm import LlmClient
from agent_core.run_engine import RunEngine, RunRecord
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from game_server.db.session_store import SqlAlchemyGameSessionStore
from game_server.mechanisms import (
    CodeEditor,
    CodeGenerator,
    CodeRepairer,
    Playlist,
    SandboxReport,
    SandboxRunner,
    baseline,
    inject_shell,
    verify_l0,
    verify_l1,
)
from game_server.mechanisms.kinds import (
    EVT_CODE_GENERATED,
    EVT_FALLBACK_BASELINE,
    EVT_FIX_APPLIED,
    EVT_PLAYLIST_GENERATED,
    EVT_SANDBOX_LAUNCHED,
    EVT_VERIFY_FAILED,
    EVT_VERIFY_L1_PASSED,
    EVT_VERIFY_L2_PASSED,
    EVT_VERIFY_L3_PASSED,
)
from game_server.settings import Settings

logger = logging.getLogger("game_server.generation")


class GenerationFailedError(RuntimeError):
    """生成/修改闭环失败(修复循环耗尽且基线回退也失败)。"""


def artifact_root(settings: Settings) -> Path:
    """产物落盘根目录:相对路径固定解析到 apps/game-server/(不随 CWD 漂移)。"""
    root = Path(settings.game_artifact_dir)
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[4] / root
    return root


def session_play_url(session_id: int) -> str:
    """作品试玩路径(HTTP 层挂载,按 session 取最新产物)。"""
    return f"/api/game/sessions/{session_id}/play"


def _format_sandbox_errors(report: SandboxReport) -> str:
    """把沙箱报告拼成喂回修复 LLM 的错误文本(console 错误 + 失败步骤 + 实值)。"""
    lines: list[str] = []
    if report.console_errors:
        lines.append("console 错误:" + " | ".join(report.console_errors))
    for step in report.steps:
        if not step.passed:
            lines.append(f"步骤 {step.name!r} 失败: {step.detail}")
    return "\n".join(lines)


class GameGenerationService:
    """生成/修改编排器(worker 进程持有,逐 run 调用;kind 区分首轮与修改轮)。"""

    def __init__(
        self,
        *,
        llm: LlmClient,
        run_engine: RunEngine,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._llm = llm
        self._run_engine = run_engine
        self._settings = settings
        self._codegen = CodeGenerator(llm, max_attempts=settings.game_max_gen_attempts)
        self._repairer = CodeRepairer(llm, max_attempts=settings.game_max_gen_attempts)
        self._editor = CodeEditor(llm, max_attempts=settings.game_max_gen_attempts)
        self._store = SqlAlchemyGameSessionStore(session_factory)

    # ── 首轮生成 ────────────────────────────────────────────────────
    async def generate(self, run: RunRecord) -> str:
        """首轮:一句话需求 → 可玩产物;成功后推进会话状态(代码即状态)。"""
        code, playlist = await self._codegen.generate(run.task)
        await self._pipeline(run, code, playlist, allow_baseline=True)

        session_id = await self._store.get_session_id_of_run(run.run_id)
        if session_id is None:
            raise GenerationFailedError(f"run 未归属任何作品会话: {run.run_id}")
        title = playlist.title or run.task[:50]
        await self._store.update_after_run(
            session_id,
            latest_spec=self._spec_flat(playlist),
            current_run_id=run.run_id,
            title=title,
        )
        await self._store.append_message(
            session_id,
            role="assistant",
            content=f"已生成可玩小游戏「{title}」。你可以继续提修改要求,例如:换主题、加关卡。",
            run_id=run.run_id,
        )
        return session_play_url(session_id)

    # ── 多轮修改 ────────────────────────────────────────────────────
    async def edit(self, run: RunRecord) -> str:
        """修改轮:当前代码 + 当前清单 + 新指令 → 覆盖产物(失败保留旧产物)。"""
        session_id = await self._store.get_session_id_of_run(run.run_id)
        if session_id is None:
            raise GenerationFailedError(f"run 未归属任何作品会话: {run.run_id}")
        session = await self._store.get_session(session_id)
        if session is None or not session.latest_spec:
            raise GenerationFailedError(f"会话 {session_id} 缺少可演化清单(首轮未完成?)")

        playlist = Playlist.model_validate(session.latest_spec)
        if session.current_run_id is None:
            raise GenerationFailedError(f"会话 {session_id} 缺少当前产物(首轮未完成?)")
        # 编辑输入必须读 LLM 原始代码(source.html),而非注入外壳后的 index.html——
        # 否则 LLM 会把 h5-observer 外壳 + h5-config 清单一并输出,再经 inject_shell
        # 二次注入 → 双重外壳/双清单,多轮迭代后产物必然损坏(debug/11 教训)。
        source = artifact_root(self._settings) / session.current_run_id / "source.html"
        if not source.is_file():
            raise GenerationFailedError(f"会话 {session_id} 产物缺少源文件 source.html")
        code = source.read_text(encoding="utf-8")

        code, playlist = await self._editor.edit(code, playlist, run.task)
        await self._pipeline(run, code, playlist, allow_baseline=False)

        await self._store.update_after_run(
            session_id,
            latest_spec=self._spec_flat(playlist),
            current_run_id=run.run_id,
            title=playlist.title or session.title,
        )
        await self._store.append_message(
            session_id,
            role="assistant",
            content="已按你的要求完成修改。",
            run_id=run.run_id,
        )
        return session_play_url(session_id)

    # ── 公共流水线:事件 → 注入/修复 → 沙箱 → 落盘 ─────────────────────
    async def _pipeline(
        self, run: RunRecord, code: str, playlist: Playlist, *, allow_baseline: bool
    ) -> str:
        run_id = run.run_id
        await self._run_engine.emit(run_id, EVT_CODE_GENERATED, {"lines": code.count(chr(10)) + 1})

        html = inject_shell(code, playlist)
        l0 = verify_l0(code, playlist)
        l1 = verify_l1(html, playlist)
        rounds = 0

        # 修复循环(L0/L1):限次 → 首轮回退兜底;修改轮(kind=game_edit)不回退,直接失败保留旧产物
        html, code, playlist, l0, l1, rounds = await self._repair_loop(
            run, code, playlist, html, l0, l1, rounds, allow_baseline=allow_baseline
        )

        levels = self._settings.verify_levels()
        html = await self._sandbox_with_repair(
            run, code, playlist, html, rounds, levels, allow_baseline=allow_baseline
        )

        await self._run_engine.emit(
            run_id,
            EVT_PLAYLIST_GENERATED,
            {"win": playlist.win, "stepCount": len(playlist.steps)},
        )
        # 双落盘:index.html(注入外壳后,供 play 路由试玩)+ source.html(LLM 原始代码,供编辑轮回读)
        artifact_dir = artifact_root(self._settings) / run_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "index.html").write_text(html, encoding="utf-8")
        (artifact_dir / "source.html").write_text(code, encoding="utf-8")
        return html

    async def _repair_loop(
        self,
        run: RunRecord,
        code: str,
        playlist: Playlist,
        html: str,
        l0: Any,
        l1: Any,
        rounds: int,
        *,
        allow_baseline: bool,
    ) -> tuple[str, str, Playlist, Any, Any, int]:
        """L0/L1 失败 → 修复循环(限次)→ 回退兜底小游戏。返回 (html, code, playlist, l0, l1, rounds)。"""
        run_id = run.run_id
        max_rounds = self._settings.game_max_fix_rounds
        errors = [*l0.errors, *l1.errors]

        while (not l0.passed or not l1.passed) and rounds < max_rounds:
            rounds += 1
            await self._run_engine.emit(
                run_id, EVT_VERIFY_FAILED, {"level": "l0/l1", "errors": errors}
            )
            code, playlist = await self._repairer.repair(code, playlist, "; ".join(errors))
            html = inject_shell(code, playlist)
            l0 = verify_l0(code, playlist)
            l1 = verify_l1(html, playlist)
            errors = [*l0.errors, *l1.errors]
            await self._run_engine.emit(run_id, EVT_FIX_APPLIED, {"round": rounds})

        if not l0.passed or not l1.passed:
            if not allow_baseline:
                # 修改轮失败:不回退 baseline,直接抛错 → processor 捕获 → run_engine.fail
                # → 旧产物与旧 current_run_id 保留(docs/06 契约「失败保留旧产物」)。
                raise GenerationFailedError(
                    f"修改失败(修复循环 {rounds} 次仍无法通过 L0/L1): {errors}"
                )
            logger.warning("run=%s 修复循环 %s 次仍失败,回退兜底小游戏", run_id, rounds)
            await self._run_engine.emit(run_id, EVT_FALLBACK_BASELINE, {"errors": errors})
            code, playlist = baseline()
            html = inject_shell(code, playlist)
            l0 = verify_l0(code, playlist)
            l1 = verify_l1(html, playlist)
            if not l0.passed or not l1.passed:
                raise GenerationFailedError(f"兜底回退后 L0/L1 仍失败: {[*l0.errors, *l1.errors]}")

        await self._run_engine.emit(run_id, EVT_VERIFY_L1_PASSED, {})
        return html, code, playlist, l0, l1, rounds

    async def _sandbox_with_repair(
        self,
        run: RunRecord,
        code: str,
        playlist: Playlist,
        html: str,
        rounds: int,
        levels: list[str],
        *,
        allow_baseline: bool,
    ) -> str:
        """L2/L3 沙箱校验(未开启时跳过);失败进修复循环(共享 rounds 上限)。返回最终 html。"""
        if "l2" not in levels and "l3" not in levels:
            return html

        max_rounds = self._settings.game_max_fix_rounds
        run_id = run.run_id
        await self._run_engine.emit(run_id, EVT_SANDBOX_LAUNCHED, {})
        runner = SandboxRunner(
            headless=self._settings.game_sandbox_headless,
            timeout_ms=self._settings.game_sandbox_timeout_ms,
        )

        try:
            l2_report = await runner.verify_l2(html)
        except Exception as exc:
            # playwright 不可用:按 settings.verify_levels 决定(levels 未开启则不跑)
            logger.warning("沙箱 L2 执行异常(忽略): %s", exc)
            return html

        if "l2" in levels:
            if not l2_report.passed and rounds < max_rounds:
                rounds += 1
                await self._run_engine.emit(
                    run_id,
                    EVT_VERIFY_FAILED,
                    {"level": "l2", "consoleErrors": l2_report.console_errors},
                )
                code, playlist = await self._repairer.repair(
                    code, playlist, _format_sandbox_errors(l2_report)
                )
                html = inject_shell(code, playlist)
                await self._run_engine.emit(run_id, EVT_FIX_APPLIED, {"round": rounds})
                l2_report = await runner.verify_l2(html)
            if l2_report.passed:
                await self._run_engine.emit(run_id, EVT_VERIFY_L2_PASSED, {})

        if "l3" in levels:
            l3_report = await runner.run_playlist(html, playlist)
            if not l3_report.passed and rounds < max_rounds:
                rounds += 1
                await self._run_engine.emit(
                    run_id,
                    EVT_VERIFY_FAILED,
                    {
                        "level": "l3",
                        "consoleErrors": l3_report.console_errors,
                        "steps": l3_report.steps,
                    },
                )
                code, playlist = await self._repairer.repair(
                    code, playlist, _format_sandbox_errors(l3_report)
                )
                html = inject_shell(code, playlist)
                await self._run_engine.emit(run_id, EVT_FIX_APPLIED, {"round": rounds})
                l3_report = await runner.run_playlist(html, playlist)
            if l3_report.passed:
                await self._run_engine.emit(run_id, EVT_VERIFY_L3_PASSED, {})

        # 沙箱失败且轮数耗尽 → 回退兜底(基线必过 L1,不重验沙箱)
        if "l2" in levels and not l2_report.passed:
            if not allow_baseline:
                # 修改轮失败:不回退 baseline,直接抛错保留旧产物(docs/06 契约)
                raise GenerationFailedError(
                    f"修改失败(沙箱 L2 校验未通过): {_format_sandbox_errors(l2_report)}"
                )
            await self._run_engine.emit(
                run_id,
                EVT_FALLBACK_BASELINE,
                {"errors": _format_sandbox_errors(l2_report)},
            )
            code, playlist = baseline()
            html = inject_shell(code, playlist)

        return html

    # ── 清单 ↔ 存储形态 ─────────────────────────────────────────────
    @staticmethod
    def _spec_flat(playlist: Playlist) -> dict[str, Any]:
        """存储形态:清单 JSON(与产物 h5-config 块同构)。"""
        return playlist.model_dump(mode="json")


__all__ = [
    "GameGenerationService",
    "GenerationFailedError",
    "artifact_root",
    "session_play_url",
]
