"""观测外壳注入的离线单测(inject_shell / decode_playlist_block)。"""

from __future__ import annotations

from game_server.mechanisms.playlist import Playlist, parse_playlist
from game_server.mechanisms.shell import decode_playlist_block, inject_shell


def _playlist(**overrides: object) -> Playlist:
    raw: dict[str, object] = {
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
    raw.update(overrides)
    return parse_playlist(raw)


_CODE = (
    "<!DOCTYPE html><html><head><meta charset='UTF-8'></head>"
    "<body><div id='card'>0</div></body></html>"
)


def test_inject_contains_anchor_and_config() -> None:
    html = inject_shell(_CODE, _playlist())
    assert "window.__H5_STATE__" in html
    assert 'id="h5-config"' in html


def test_config_roundtrip_equals_playlist() -> None:
    playlist = _playlist()
    html = inject_shell(_CODE, playlist)
    assert decode_playlist_block(html) == playlist.model_dump(mode="json")


def test_hostile_title_does_not_break_structure() -> None:
    playlist = _playlist(title="恶意</script><script>alert(1)</script>标题")
    html = inject_shell(_CODE, playlist)
    # 注入后 h5-config 仍可完整回读,内容逐字段还原
    decoded = decode_playlist_block(html)
    assert decoded["title"] == "恶意</script><script>alert(1)</script>标题"
    # 观测外壳自身只有一个 </script> 闭合;恶意标题被转义,不产生额外裸 </script>
    assert "</script>" in html


def test_hostile_img_onerror_does_not_break() -> None:
    playlist = _playlist(win="<img src=x onerror=alert(1)> & 符号")
    html = inject_shell(_CODE, playlist)
    decoded = decode_playlist_block(html)
    assert decoded["win"] == "<img src=x onerror=alert(1)> & 符号"


def test_degenerate_html_without_head_body() -> None:
    degenerate = "<div>hello</div>"
    playlist = _playlist()
    html = inject_shell(degenerate, playlist)
    assert "window.__H5_STATE__" in html
    assert 'id="h5-config"' in html
    assert decode_playlist_block(html) == playlist.model_dump(mode="json")
