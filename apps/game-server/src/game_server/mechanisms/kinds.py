"""game 服务的事件类型与任务 kind 常量(事件溯源协议)。

事件类型对齐技术方案(R0 架构转向)事件流:
run_started → code_generated → (sandbox_launched) → verify_l1_passed
→ (verify_l2_passed / verify_l3_passed) → (fix_applied / fallback_baseline)* → run_completed

run_started / run_completed / run_failed 由 agent-core RunEngine 发出;
其余为 game 业务事件,由生成编排逐步骤 emit(落库 + 广播)。
"""

from __future__ import annotations

# 队列 job.kind(agent-core RunJob.kind 是自由字符串;本服务只认这两个值)
RUN_JOB_KIND_GAME = "game"  # 首轮生成
RUN_JOB_KIND_GAME_EDIT = "game_edit"  # 多轮修改

# 代码生成完成(单文件 HTML 产出)
EVT_CODE_GENERATED = "code_generated"
# 试玩清单生成完成
EVT_PLAYLIST_GENERATED = "playlist_generated"
# 浏览器沙箱启动
EVT_SANDBOX_LAUNCHED = "sandbox_launched"
# 分层验证结果(每层一条)
EVT_VERIFY_L1_PASSED = "verify_l1_passed"
EVT_VERIFY_L2_PASSED = "verify_l2_passed"
EVT_VERIFY_L3_PASSED = "verify_l3_passed"
EVT_VERIFY_FAILED = "verify_failed"
# 修复循环:错误定位 → 喂回生成层
EVT_FIX_APPLIED = "fix_applied"
# 修复循环失控:回退兜底小游戏
EVT_FALLBACK_BASELINE = "fallback_baseline"
