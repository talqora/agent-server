"""兜底小游戏(非模板,失败保护)。

定位:修复循环超限时的失败保护兜底,必过全部门禁,保证总有可玩产物——
**不是玩法生成路径**。是框架唯一内置的游戏代码(约 50 行,自包含无外网)。
"""

from __future__ import annotations

from game_server.mechanisms.playlist import Playlist, PlaylistStep

BASELINE_CODE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>点击得分</title>
<style>
body { font-family: system-ui; display: flex; align-items: center; justify-content: center;
  height: 100vh; margin: 0; background: #f8fafc; }
#card { background: #fff; border-radius: 16px; padding: 48px; text-align: center;
  box-shadow: 0 8px 24px rgba(0,0,0,.1); }
#score { font-size: 64px; font-weight: 800; color: #4f46e5; }
#hint { color: #64748b; margin-top: 12px; }
</style>
</head>
<body>
<div id="card"><div id="score">0</div><div id="hint">点击任意位置得分,5 分通关</div></div>
<script>
var score = 0;
document.addEventListener('click', function () {
  score += 1;
  window.H5.setScore(score);
  document.getElementById('score').textContent = score;
  if (score >= 5) {
    window.H5.finish(score);
    document.getElementById('hint').textContent = '通关!';
  }
});
</script>
</body>
</html>
"""

BASELINE_PLAYLIST = Playlist(
    title="点击得分",
    win="点击 5 次通关",
    steps=[
        PlaylistStep(
            name="就绪",
            op="wait",
            ms=500,
            expect="window.__H5_STATE__.ready === true",
        ),
        *[
            PlaylistStep(
                name=f"点击第{i}次",
                op="click",
                selector="body",
                expect=f"window.__H5_STATE__.score === {i}",
            )
            for i in range(1, 6)
        ],
    ],
    final="window.__H5_STATE__.finished === true",
)


def baseline() -> tuple[str, Playlist]:
    """返回兜底小游戏代码 + 清单(失败保护,必过 L0/L1/L2/L3)。"""
    return BASELINE_CODE, BASELINE_PLAYLIST


__all__ = ["BASELINE_CODE", "BASELINE_PLAYLIST", "baseline"]
