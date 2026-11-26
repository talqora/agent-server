"""骨架填充:把已校验规格注入机制族骨架,拼装单文件 HTML 产物。

设计(技术分析文档 §4.4):
- LLM 只产出 JSON 规格,**不写游戏循环/渲染/状态机**——跨文件一致性问题被
  "稳定骨架"消灭在源头;
- 产物形态 = 单文件 HTML(内联 JS/CSS):沙箱运行与静态托管都简单;
- 注入安全:config JSON 转义 `<` `>` `&` 与 `</`,避免题目文本破坏 HTML/script 结构。
"""

from __future__ import annotations

import html
import json

from game_server.mechanisms.registry import MechanismDef
from game_server.mechanisms.spec import GameSpec

# skeleton.html 中的注入占位符
PLACEHOLDER_TITLE = "__H5_TITLE__"
PLACEHOLDER_CONFIG = "__H5_CONFIG__"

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


def decode_config_block(raw: str) -> dict[str, object]:
    """从填充后的 HTML 提取 config 块并解析(填充/校验两侧共用的逆操作)。"""
    marker = _CONFIG_ANCHOR
    start = raw.find(marker)
    if start == -1:
        raise ValueError("产物缺少 h5-config 注入锚点")
    content_start = start + len(marker)
    end = raw.find("</script>", content_start)
    if end == -1:
        raise ValueError("h5-config 注入块未闭合")
    parsed = json.loads(raw[content_start:end])
    if not isinstance(parsed, dict):
        raise ValueError("h5-config 块内容不是 JSON 对象")
    return parsed


class TemplateFiller:
    """骨架填充器:规格 → 单文件 HTML。"""

    def fill(self, mechanism: MechanismDef, spec: GameSpec) -> str:
        skeleton = (mechanism.template_dir / "skeleton.html").read_text(encoding="utf-8")
        config_json = _escape_for_html_script(spec.config_json())
        title_raw = spec.config.get("title") or spec.mechanism
        # title 进 <title>:HTML 转义防标签闭合注入(如 "</script>")
        html_out = skeleton.replace(PLACEHOLDER_CONFIG, config_json).replace(
            PLACEHOLDER_TITLE, html.escape(str(title_raw))
        )
        _validate_filled(html_out, spec)
        return html_out


def _validate_filled(html: str, spec: GameSpec) -> None:
    """填充后自检:占位符全部替换 + config 可回读且与规格一致(防填充丢失/篡改)。"""
    if PLACEHOLDER_CONFIG in html or PLACEHOLDER_TITLE in html:
        raise ValueError("填充失败:骨架存在未替换的占位符")
    decoded = decode_config_block(html)
    if decoded.get("mechanism") != spec.mechanism:
        raise ValueError("填充失败:config 块机制族与规格不一致")
