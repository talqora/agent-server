"""试玩清单 schema 的离线单测(Playlist / PlaylistStep / parse_playlist)。"""

from __future__ import annotations

import pytest
from game_server.mechanisms.playlist import Playlist, parse_playlist


def _valid_raw() -> dict[str, object]:
    return {
        "title": "点击得分",
        "win": "点击 5 次通关",
        "steps": [
            {
                "name": "就绪",
                "op": "wait",
                "ms": 500,
                "expect": "window.__H5_STATE__.ready === true",
            },
            {
                "name": "点击",
                "op": "click",
                "selector": "body",
                "expect": "window.__H5_STATE__.score === 1",
            },
        ],
        "final": "window.__H5_STATE__.finished === true",
    }


def test_valid_playlist() -> None:
    playlist = parse_playlist(_valid_raw())
    assert isinstance(playlist, Playlist)
    assert playlist.title == "点击得分"
    assert len(playlist.steps) == 2
    assert playlist.final == "window.__H5_STATE__.finished === true"


def test_invalid_op_rejected() -> None:
    raw = _valid_raw()
    raw["steps"][0]["op"] = "drag"  # type: ignore[index]
    with pytest.raises(ValueError):
        parse_playlist(raw)


def test_click_requires_selector() -> None:
    raw = _valid_raw()
    raw["steps"][1] = {"name": "点击", "op": "click"}  # 缺 selector
    with pytest.raises(ValueError, match="selector"):
        parse_playlist(raw)


def test_wait_requires_ms() -> None:
    raw = _valid_raw()
    raw["steps"][0] = {"name": "等待", "op": "wait"}  # 缺 ms
    with pytest.raises(ValueError, match="ms"):
        parse_playlist(raw)


def test_steps_over_30_rejected() -> None:
    raw = _valid_raw()
    raw["steps"] = [{"name": f"步{i}", "op": "wait", "ms": 100} for i in range(31)]
    with pytest.raises(ValueError):
        parse_playlist(raw)


def test_missing_final_rejected() -> None:
    raw = _valid_raw()
    del raw["final"]
    with pytest.raises(ValueError, match="final"):
        parse_playlist(raw)


def test_parse_error_is_chinese() -> None:
    raw = _valid_raw()
    raw["steps"][1] = {"name": "点击", "op": "click"}  # 缺 selector,触发中文 model_validator 报错
    with pytest.raises(ValueError) as exc:
        parse_playlist(raw)
    assert any("\u4e00" <= ch <= "\u9fff" for ch in str(exc.value))
