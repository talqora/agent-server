"""观测外壳注入:给 LLM 产出的游戏代码注入「观测面」,不注入任何玩法。

观测面(契约,主代理裁定):
- ``window.__H5_STATE__``:``{ready, finished, screen, score}``,LLM 在通关/结束时
  调 ``window.H5.finish(score)``、得分变化调 ``window.H5.setScore(n)``;
- ``<script id="h5-config" type="application/json">``:注入试玩清单,随产物存档,
  多轮修改时回读(``decode_playlist_block``)。

注入安全(debug/02 教训):清单 JSON 注入前用 ``_escape_for_html_script`` 把
``<`` ``>`` ``&`` ``/`` 转 ``\\uXXXX``,防 ``</`` 提前闭合 script 标签。
"""

from __future__ import annotations

import json
import re
from typing import Any

from game_server.mechanisms.playlist import Playlist

# 观测外壳 JS(约 30 行,IIFE;非玩法代码)
OBSERVER_SHELL = """<script id="h5-observer">
(function () {
  'use strict';
  window.__H5_STATE__ = { ready: false, screen: 'playing', finished: false, score: null };
  window.H5 = {
    finish: function (score) {
      var s = window.__H5_STATE__;
      s.finished = true; s.screen = 'finished';
      if (score != null) s.score = score;
    },
    setScore: function (n) { window.__H5_STATE__.score = n; }
  };
  window.addEventListener('DOMContentLoaded', function () { window.__H5_STATE__.ready = true; });
})();
</script>"""

_CONFIG_ANCHOR = '<script id="h5-config" type="application/json">'


def _escape_for_html_script(payload: str) -> str:
    """JSON 字符串安全注入 <script type="application/json">:转义所有可能终止结构的内容。

    ``</`` 会提前闭合 script 标签;``<`` ``>`` 会形成假标签;``&`` 会被 HTML 实体化。
    统一转成 JSON 的 \\uXXXX 转义(JS 的 JSON.parse 会还原原文)。
    """
    return (
        payload.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("/", "\\u002f")
    )


def inject_shell(code: str, playlist: Playlist) -> str:
    """把观测外壳 + 清单注入到游戏代码,返回完整单文件 HTML。

    注入顺序:
    1. 观测外壳 → <head> 之后(无 head 则 <!DOCTYPE html>/<html...> 之后;都无则最前);
    2. h5-config 清单块 → <body> 之后(无 body 则 HTML 末尾)。
    """
    config_json = _escape_for_html_script(
        json.dumps(playlist.model_dump(mode="json"), ensure_ascii=False)
    )
    config_block = f"{_CONFIG_ANCHOR}{config_json}</script>"

    html = _inject_shell_script(code)
    html = _inject_config(html, config_block)

    _validate_injected(html, playlist)
    return html


def _inject_shell_script(code: str) -> str:
    """把观测外壳 script 注入到 <head> 之后(退化时降级)。"""
    lowered = code.lower()
    head_match = re.search(r"</head\s*>", lowered)
    if head_match:
        pos = head_match.end()
        return code[:pos] + OBSERVER_SHELL + code[pos:]

    doctype_match = re.search(r"<!doctype[^>]*>", lowered)
    html_match = re.search(r"<html[^>]*>", lowered)
    if doctype_match:
        pos = doctype_match.end()
        return code[:pos] + OBSERVER_SHELL + code[pos:]
    if html_match:
        pos = html_match.end()
        return code[:pos] + OBSERVER_SHELL + code[pos:]

    return OBSERVER_SHELL + code


def _inject_config(code: str, config_block: str) -> str:
    """把 h5-config 清单块注入到 <body> 之后(无 body 则 HTML 末尾)。"""
    lowered = code.lower()
    body_match = re.search(r"<body[^>]*>", lowered)
    if body_match:
        pos = body_match.end()
        return code[:pos] + config_block + code[pos:]
    return code + config_block


def _validate_injected(html: str, playlist: Playlist) -> None:
    """注入后自检:锚点存在 + h5-config 可回读且 == 清单 + 无提前闭合。"""
    if "window.__H5_STATE__" not in html:
        raise ValueError("注入失败:缺少观测状态锚点 window.__H5_STATE__")
    if _CONFIG_ANCHOR not in html:
        raise ValueError("注入失败:缺少 h5-config 注入锚点")
    decoded = decode_playlist_block(html)
    if decoded != playlist.model_dump(mode="json"):
        raise ValueError("注入失败:h5-config 回读内容与清单不一致")


def decode_playlist_block(html: str) -> dict[str, Any]:
    """从注入后的 HTML 回读 h5-config 清单块并 json.loads(verify 与修改轮共用)。"""
    start = html.find(_CONFIG_ANCHOR)
    if start == -1:
        raise ValueError("产物缺少 h5-config 注入锚点")
    content_start = start + len(_CONFIG_ANCHOR)
    end = html.find("</script>", content_start)
    if end == -1:
        raise ValueError("h5-config 注入块未闭合")
    parsed = json.loads(html[content_start:end])
    if not isinstance(parsed, dict):
        raise ValueError("h5-config 块内容不是 JSON 对象")
    return parsed


__all__ = [
    "OBSERVER_SHELL",
    "decode_playlist_block",
    "inject_shell",
]
