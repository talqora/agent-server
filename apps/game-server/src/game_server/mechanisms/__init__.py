"""机制层(技术核心):试玩清单 / 代码生成 / 观测外壳 / 验证 / 沙箱 / 兜底。

给上层(生成编排 service)一个稳定入口:LLM 直接写游戏代码,框架提供
沙盒自测-修复闭环(不限制玩法,只保证产物可玩)。
"""

from __future__ import annotations

from game_server.mechanisms.baseline import BASELINE_CODE, BASELINE_PLAYLIST, baseline
from game_server.mechanisms.codegen import (
    CodeEditor,
    CodeGenerationError,
    CodeGenerator,
    CodeRepairer,
)
from game_server.mechanisms.playlist import Playlist, PlaylistStep, parse_playlist
from game_server.mechanisms.sandbox import SandboxReport, SandboxRunner, StepResult
from game_server.mechanisms.shell import OBSERVER_SHELL, decode_playlist_block, inject_shell
from game_server.mechanisms.verify import L1Result, verify_l0, verify_l1

__all__ = [
    "BASELINE_CODE",
    "BASELINE_PLAYLIST",
    "OBSERVER_SHELL",
    "CodeEditor",
    "CodeGenerationError",
    "CodeGenerator",
    "CodeRepairer",
    "L1Result",
    "Playlist",
    "PlaylistStep",
    "SandboxReport",
    "SandboxRunner",
    "StepResult",
    "baseline",
    "decode_playlist_block",
    "inject_shell",
    "parse_playlist",
    "verify_l0",
    "verify_l1",
]
