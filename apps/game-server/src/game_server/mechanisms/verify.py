"""L1 静态校验:零成本、秒级的确定性断言(不依赖浏览器/LLM)。

检查项:
1. config 注入块存在且 JSON 可解析,机制族与参数和规格一致(契约一致性);
2. 骨架关键锚点存在:沙箱状态契约 `window.__H5_STATE__`(L2/L3 读取入口);
3. 单文件自包含:无外部资源引用(无外网权限的沙箱/静态托管都依赖这一点)。

L1-L3 全部是确定性断言——这是"可验证"的基础(技术分析文档 §4.6)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from game_server.mechanisms.fill import decode_config_block
from game_server.mechanisms.spec import GameSpec

# 沙箱状态锚点:L2 等待游戏就绪、L3 读状态断言都靠它
_STATE_ANCHOR_RE = re.compile(r"window\.__H5_STATE__\s*=")
# 外部资源引用:src/href 指向非内联目标(允许 data: 与页面内锚点)
_EXTERNAL_REF_RE = re.compile(
    r"(?:src|href)\s*=\s*[\"'](?!data:|#|javascript:void)[^\"']*[\"']", re.IGNORECASE
)


@dataclass(frozen=True)
class L1Result:
    """L1 静态校验结果。"""

    passed: bool
    errors: list[str] = field(default_factory=list)


def verify_l1(html: str, spec: GameSpec) -> L1Result:
    """对填充产物做静态校验(确定性,不 import playwright)。"""
    errors: list[str] = []

    # 1. config 块:存在 + 可解析 + 与规格一致
    try:
        decoded = decode_config_block(html)
    except ValueError as exc:
        errors.append(f"config 块非法: {exc}")
    else:
        # 扁平结构:{"mechanism": ..., **config} —— 与规格整体比对(骨架不得丢字段/改值)
        expected = {"mechanism": spec.mechanism, **spec.config}
        if decoded != expected:
            errors.append("config 块内容与规格不一致")

    # 2. 沙箱状态锚点(L2/L3 的读取契约)
    if not _STATE_ANCHOR_RE.search(html):
        errors.append("缺少沙箱状态锚点 window.__H5_STATE__")

    # 3. 单文件自包含(无外网权限沙箱的前置)
    external = _EXTERNAL_REF_RE.findall(html)
    if external:
        errors.append(f"存在外部资源引用(应单文件自包含): {external[:3]}")

    return L1Result(passed=not errors, errors=errors)
