"""L0/L1 结构门禁的离线单测(verify_l0 / verify_l1)。"""

from __future__ import annotations

from game_server.mechanisms.baseline import baseline
from game_server.mechanisms.playlist import Playlist, parse_playlist
from game_server.mechanisms.shell import inject_shell
from game_server.mechanisms.verify import verify_l0, verify_l1


def _playlist() -> Playlist:
    return parse_playlist(
        {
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
    )


def _code() -> str:
    code, _ = baseline()
    return code


# ── L0 ──────────────────────────────────────────────────────────


def test_l0_passes_valid() -> None:
    result = verify_l0(_code(), _playlist())
    assert result.passed, result.errors


def test_l0_rejects_empty_code() -> None:
    result = verify_l0("", _playlist())
    assert not result.passed
    assert any("空" in e for e in result.errors)


def test_l0_rejects_missing_close() -> None:
    result = verify_l0("<html><body></body>", _playlist())
    assert not result.passed
    assert any("</html>" in e for e in result.errors)


# ── L1 ──────────────────────────────────────────────────────────


def test_l1_passes_valid() -> None:
    html = inject_shell(_code(), _playlist())
    result = verify_l1(html, _playlist())
    assert result.passed, result.errors


def test_l1_rejects_external_resource() -> None:
    html = inject_shell(_code(), _playlist()) + '<script src="https://evil.example/x.js"></script>'
    result = verify_l1(html, _playlist())
    assert not result.passed
    assert any("外部资源" in e for e in result.errors)


def test_l1_rejects_missing_anchor() -> None:
    html = inject_shell(_code(), _playlist())
    html = html.replace("window.__H5_STATE__ =", "window.__OTHER__ =")
    result = verify_l1(html, _playlist())
    assert not result.passed
    assert any("锚点" in e for e in result.errors)


def test_l1_rejects_tampered_config() -> None:
    html = inject_shell(_code(), _playlist())
    other = parse_playlist(
        {
            "title": "别的标题",
            "win": "别的通关",
            "steps": [{"name": "就绪", "op": "wait", "ms": 500}],
            "final": "window.__H5_STATE__.finished === true",
        }
    )
    result = verify_l1(html, other)
    assert not result.passed
    assert any("不一致" in e for e in result.errors)
