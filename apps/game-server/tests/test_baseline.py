"""兜底小游戏的离线单测(baseline 代码自包含 + 清单合法 + 注入后 L0/L1 通过)。"""

from __future__ import annotations

from game_server.mechanisms.baseline import baseline
from game_server.mechanisms.shell import inject_shell
from game_server.mechanisms.verify import verify_l0, verify_l1


def test_baseline_code_self_contained() -> None:
    code, _ = baseline()
    assert "<html" in code.lower()
    assert "</html>" in code.lower()
    # 无外部资源引用(单文件自包含)
    assert "src=" not in code
    assert "href=" not in code


def test_baseline_playlist_valid() -> None:
    _, playlist = baseline()
    assert playlist.title == "点击得分"
    assert len(playlist.steps) == 6  # 1 wait 就绪 + 5 次点击
    assert playlist.final == "window.__H5_STATE__.finished === true"


def test_baseline_injected_passes_l0_l1() -> None:
    code, playlist = baseline()
    html = inject_shell(code, playlist)
    assert verify_l0(code, playlist).passed
    assert verify_l1(html, playlist).passed
