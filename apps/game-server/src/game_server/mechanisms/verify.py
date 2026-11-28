"""L0/L1 结构门禁(确定性,无浏览器,无 LLM)。

- L0:代码含 <html>/<!DOCTYPE 且含 </html>;清单由 parse 保证(steps 数>0 复验);
- L1:注入后产物 —— h5-config 可回读且 == 清单、__H5_STATE__ 赋值锚点、
  单文件自包含(无外部 src/href,允许 data:/#/javascript:void)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from game_server.mechanisms.playlist import Playlist
from game_server.mechanisms.shell import decode_playlist_block

# 沙箱状态锚点:L2 等待游戏就绪、L3 读状态断言都靠它
_STATE_ANCHOR_RE = re.compile(r"window\.__H5_STATE__\s*=")
# 外部资源引用:src/href 指向非内联目标(允许 data: 与页面内锚点)
_EXTERNAL_REF_RE = re.compile(
    r"(?:src|href)\s*=\s*[\"'](?!data:|#|javascript:void)[^\"']*[\"']", re.IGNORECASE
)


@dataclass(frozen=True)
class L1Result:
    """L0/L1 结构校验结果。"""

    passed: bool
    errors: list[str] = field(default_factory=list)


def verify_l0(code: str, playlist: Playlist) -> L1Result:
    """L0 结构门禁:代码非空 + 含 <html>/<!DOCTYPE 与 </html>;steps 数>0。"""
    errors: list[str] = []
    lowered = code.lower()
    if not code.strip():
        errors.append("代码为空")
    else:
        if "<html" not in lowered and "<!doctype" not in lowered:
            errors.append("代码缺少 <html> 或 <!DOCTYPE 声明")
        if "</html>" not in lowered:
            errors.append("代码缺少 </html> 闭合标签")
    if len(playlist.steps) == 0:
        errors.append("试玩清单至少需要 1 步")
    return L1Result(passed=not errors, errors=errors)


def verify_l1(html: str, playlist: Playlist) -> L1Result:
    """L1 外壳门禁:注入后产物确定性校验。"""
    errors: list[str] = []

    # 1. h5-config 块:可回读且 == 清单
    try:
        decoded = decode_playlist_block(html)
    except ValueError as exc:
        errors.append(f"config 块非法: {exc}")
    else:
        if decoded != playlist.model_dump(mode="json"):
            errors.append("config 块内容与清单不一致")

    # 2. 沙箱状态锚点
    if not _STATE_ANCHOR_RE.search(html):
        errors.append("缺少沙箱状态锚点 window.__H5_STATE__")

    # 3. 单文件自包含
    external = _EXTERNAL_REF_RE.findall(html)
    if external:
        errors.append(f"存在外部资源引用(应单文件自包含): {external[:3]}")

    return L1Result(passed=not errors, errors=errors)


__all__ = ["L1Result", "verify_l0", "verify_l1"]
