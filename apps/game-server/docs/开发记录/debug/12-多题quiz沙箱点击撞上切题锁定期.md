# 12 — 多题 quiz 沙箱点击撞上 300ms 切题锁定期

## 现象

P2 组合验证(真实 DeepSeek 生成「做一个答题抽奖活动」→ quiz 5 题 + wheel)时,
沙箱 L3 从 `q2_score_is_2` 开始全挂:`q2`~`q5` 得分断言失败、`finished` 失败、
`spin_1`/`started_wheel` 全失败——wheel 从未启动。而**单题 quiz baseline 与
click/wheel 单构件沙箱全部通过**,静态门禁(rff/mypy/pytest)也全绿。

## 定位

quiz.js 的既有交互契约:答完一题 `locked = true`,**300ms 后**才 `locked = false`
并渲染下一题。SandboxRunner 的断言步骤是「click → eval(score)→ click → …」**连续
同步执行**(步与步之间只有几毫秒):

1. `q1_click_correct` 点击后,`q1_score_is_1` eval 立即读 score(同步 +1,通过);
2. 紧接着 `q2_click_correct` 在 **300ms 锁定期内**执行——`answer()` 里 `locked`
   为 true 直接 return,点击被静默忽略,score 不再增长;
3. 之后每一步都建立在前一步的失败上,连锁失败。

**为什么 P1 没暴露**:P1 的沙箱实测只用了 `baseline_desc()`(**1 道题**),没有 q2;
game-smoke 只跑 L1;前端 e2e 的游玩点击之间有 `time.sleep(0.5)`,天然跨过了锁定期。
「多题 quiz 的浏览器沙箱 L3」这条路径**从未被真实执行过**——静态门禁绿 ≠ 可玩
(与 debug/09 同源)。

## 修复

给断言步骤引入「步骤前等待」,让沙箱节奏对齐真实玩家节奏:

1. `dsl.py` 的 `AssertStep` 增加 `wait_before_ms: int = 0`;
2. `sandbox.py` 的 `_run_step`:步骤执行前 `page.wait_for_timeout(step.wait_before_ms)`;
3. `make_quiz_l3_steps`:第 2 题起的 `click` 步骤 `wait_before_ms=350`(覆盖 300ms
   切题 + 余量);同时 `score` 断言从顶层镜像改为**组件级**
   `components["<id>"].score`(与 finished 断言一致,组合场景下顶层镜像属于入口构件,
   组件级才是每构件自己的状态)。

修复后组合沙箱 PASSED:quiz 5 题逐题得分 → wheel 惰性启动 → 抽奖 → 通关全链路可玩。

## 教训

- **断言序列必须模拟真实玩家的节奏,不能"连续同步点击"**:带过渡动画/锁定期的
  构件,断言步骤之间要么等、要么重试;`wait_before_ms` 是断言器声明的"该构件的
  交互节奏",与选择器一样属于构件契约的一部分。
- **"每种场景都测过"不能靠推断**:P1 的沙箱只测了 1 题 baseline,就默认"多题也
  能过";新增组合/多参数场景时,必须用真实 LLM 产出(或参数化矩阵)复跑沙箱,
  而不是只看单测与冒烟。
