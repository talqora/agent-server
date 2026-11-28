"""Playwright 走通 our-chat → 智能体 → H5 小游戏 完整试用流程。

前置:talqora web(https://localhost:5173)+ biz(:3007)+ game 双角色 + llm-stub 已启动。
用法(仓库根):``uv run python apps/game-server/tools/game_e2e_web.py``(或 make game-e2e)

步骤:注册/登录 → 进入主界面 → 找智能体入口 → 切 H5 小游戏 tab
→ 输入一句话生成 → 等事件时间线 → 断言 iframe 试玩出现 → 截图留档。
"""

from __future__ import annotations

import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

BASE = "https://localhost:5173"
SHOT_DIR = Path("/tmp/game-e2e-shots")
SHOT_DIR.mkdir(exist_ok=True)

USER = f"e2e{int(time.time()) % 100000}"
PASS = "E2ePass123"  # 前端校验:必须含 a-z/A-Z/0-9,长度 ≥6


def shot(page: Page, name: str) -> None:
    page.screenshot(path=str(SHOT_DIR / f"{name}.png"), full_page=True)
    print(f"  [shot] {name}.png")


def fill_and_click(page: Page, placeholder: str, value: str) -> None:
    loc = page.get_by_placeholder(placeholder).first
    loc.fill(value)


def run() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda exc: print("   [pageerror]", str(exc)[:300]))
        page.on(
            "console",
            lambda msg: print("   [console-err]", msg.text[:200]) if msg.type == "error" else None,
        )

        print("1. 打开首页")
        page.goto(BASE, wait_until="networkidle")
        time.sleep(1.5)
        print("   URL:", page.url)
        shot(page, "01-home")

        # ── 注册 ──
        print("2. 注册新账号", USER)
        page.get_by_text("No account? Create one").first.click()
        time.sleep(1)
        shot(page, "02-register")
        # 注册表单(无 placeholder,按 input 顺序):Username / Email / Password / Confirm
        inputs = page.locator("form input:visible")
        if inputs.count() < 4:
            inputs = page.locator("input:visible")
        inputs.nth(0).fill(USER)
        inputs.nth(1).fill(f"{USER}@test.local")
        inputs.nth(2).fill(PASS)
        inputs.nth(3).fill(PASS)
        # Terms 勾选框(必选)
        try:
            page.get_by_text("I have read and agree").first.click()
            time.sleep(0.3)
        except Exception:
            pass
        shot(page, "03-register-filled")
        page.get_by_role("button", name="Create account").first.click()
        print("   已点击 Create account")
        time.sleep(4)
        print("   注册后 URL:", page.url)
        shot(page, "04-after-register")

        # ── 若注册后还在登录页,直接用刚注册的账号登录 ──
        login_inputs = page.locator("input:visible")
        on_login_page = (
            login_inputs.count() >= 2 and page.get_by_role("button", name="Sign in").count() > 0
        )
        if on_login_page:
            print("3. 用新账号登录")
            login_inputs.nth(0).fill(USER)
            login_inputs.nth(1).fill(PASS)
            page.get_by_role("button", name="Sign in").first.click()
            time.sleep(4)
            print("   登录后 URL:", page.url)
            shot(page, "05-after-login")

        # ── 主界面:找小游戏入口 ──
        print("4. 主界面导航")
        page.wait_for_load_state("networkidle")
        time.sleep(1.5)
        body_text = page.inner_text("body")
        print("   导航词命中:", [w for w in ["小游戏", "Mini Games"] if w in body_text])
        shot(page, "06-main")

        # 直达 /game(game 已拆分为独立页面,与 /agent 的 rag 智能体解耦)
        print("5. 直达 /game")
        page.goto(f"{BASE}/game", wait_until="networkidle")
        time.sleep(3)
        print("   /game URL:", page.url)
        body_text = page.inner_text("body")
        print(
            "   页面命中:",
            [w for w in ["My Games", "我的作品", "Describe the game"] if w in body_text],
        )
        # 默认会话:新用户首次进入应自动创建并选中一个会话(列表出现"新游戏"/"New Game")
        print("5b. 默认会话检查")
        default_hit = "New Game" in body_text or "新游戏" in body_text
        print("   默认会话存在:", default_hit)
        shot(page, "07-game")

        # ── 唯一输入框(右侧对话面板)发起首轮生成 ──
        print("6. 右侧对话面板输入需求(唯一输入框)并生成")
        composer = page.get_by_placeholder(
            "Tell the AI what to build / change… (Enter to send, Shift+Enter for newline)"
        ).first
        if composer.count() == 0:
            composer = page.get_by_placeholder(
                "告诉 AI 想做什么/怎么改…(Enter 发送,Shift+Enter 换行)"
            ).first
        # 断言页面只有一个输入框
        tas = page.locator("textarea:visible")
        print("   可见输入框数量:", tas.count(), "(应为 1)")
        assert tas.count() == 1, "页面应只有一个输入框(右侧对话面板)"
        prompt_text = "做一个关于春节习俗的答题闯关小游戏"
        composer.fill(prompt_text)
        time.sleep(1)
        try:
            print("   textarea value:", repr(composer.input_value()))
        except Exception as e:
            print("   input_value 失败:", str(e)[:100])
            shot(page, "09x-mid")
            tas = page.locator("textarea")
            print("   textarea 总数:", tas.count())
            for i in range(min(tas.count(), 6)):
                t = tas.nth(i)
                try:
                    print(f"   textarea[{i}] visible={t.is_visible()}")
                except Exception:
                    print(f"   textarea[{i}] detached")
            raise
        shot(page, "09a-filled")
        composer.press("Enter")
        time.sleep(3)
        shot(page, "09b-after-enter")

        # ── 修复验证 1:发送后对话区立即显示用户消息(不等生成完成)──
        body = page.inner_text("body")
        prompt_hit = prompt_text in body
        print(f"   ① 对话区立即显示用户消息: {prompt_hit}")
        assert prompt_hit, "发送后对话区应立即显示刚发送的用户消息(历史 bug:等到完成才出现)"

        # ── 修复验证 2:生成期间 busy 保持(thinking 气泡 + 输入入口禁用)──
        # 本地 7b 生成数十秒,thinking 应持续可见;若 LLM 意外秒回则软跳过
        thinking_hit = "Generating…" in body or "生成中" in body
        print(f"   ② 生成中 thinking 气泡可见: {thinking_hit}")
        send_btn = page.get_by_role("button", name="Send").first
        print("   ② 生成中 Send 按钮禁用:", send_btn.is_disabled())
        assert send_btn.is_disabled(), "生成期间发送按钮应禁用(历史 bug:busy 秒复位可连发)"
        new_btn = page.get_by_role("button", name="New Game").first
        print("   ② 生成中 New Game 按钮禁用:", new_btn.is_disabled())
        assert new_btn.is_disabled(), "生成期间新建会话按钮应禁用"

        # ── 修复验证 3:生成中切会话(点当前会话项)→ 续播事件流不丢状态 ──
        print("   ③ 生成中点击会话项(重挂续播)")
        # 列表项标题由服务端硬编码中文"新游戏"(不受界面语言影响);按钮才是 i18n "New Game"
        items = page.get_by_text("新游戏")
        print(f"   '新游戏' 会话列表项数量: {items.count()}")
        if items.count() >= 1:
            items.first.click()
            time.sleep(2)
            resumed_after_switch = (
                "Generating…" in page.inner_text("body") or "Generation started" in page.inner_text("body")
            )
            print(f"   ③ 切会话后 thinking/时间线恢复: {resumed_after_switch}")
            shot(page, "09c-after-reselect")
        else:
            print("   ③ 未找到会话列表项,跳过(结构变化?)")

        # ── 修复验证 4:生成中刷新页面 → 历史消息保留 + 续播/完成态恢复 ──
        print("   ④ 生成中刷新页面(状态恢复)")
        page.reload(wait_until="networkidle")
        time.sleep(4)
        body = page.inner_text("body")
        assert prompt_text in body, "刷新后对话区应保留刚发送的用户消息(服务端已落库)"
        resumed_after_reload = (
            "Generating…" in body or "Generation started" in body
        )
        print(f"   ④ 刷新后用户消息保留: True / 续播状态: {resumed_after_reload}")
        shot(page, "09d-after-reload-midrun")

        # ── 等生成完成:完成态 UI 自动切到 iframe 试玩。
        # 真实 LLM 生成较慢(本地 7b 数十秒),超时放宽到 3 分钟。
        page.wait_for_selector("iframe", timeout=180000)
        print("8. 生成完成,自动切换到试玩视图 ✓")
        time.sleep(1)
        shot(page, "10-playing")

        # ── 通用产物观测断言:观测外壳 + h5-config 清单注入(核心回归:无双注入) ──
        # 不断言具体 DOM/玩法(LLM 生成的 DOM 不可预测,可玩性由后端沙箱按清单保证)。
        print("10. 首轮产物观测断言(双注入数量 / __H5_STATE__ / h5-config)")
        play_frame = next((f for f in page.frames if f != page.main_frame), None)
        assert play_frame is not None, "未找到 iframe frame"

        def snapshot_game() -> dict:
            """对 iframe 产物做一次观测快照(与 LLM 输出无关的机制性指标)。"""
            return play_frame.evaluate(
                """() => ({
                    observer: document.querySelectorAll('#h5-observer').length,
                    config: document.querySelectorAll('#h5-config').length,
                    title: document.title,
                    bodyLen: (document.body && document.body.innerText || '').length,
                    htmlLen: document.documentElement.outerHTML.length,
                })"""
            )

        def assert_no_double_injection(label: str) -> dict:
            snap = snapshot_game()
            # Bug 1 回归核心:注入外壳与清单各只应出现一次(编辑轮若把注入结构
            # 一并输出再二次注入,这里会变成 2)。
            assert snap["observer"] == 1, f"{label}: #h5-observer 应为 1,实际 {snap['observer']}"
            assert snap["config"] == 1, f"{label}: #h5-config 应为 1,实际 {snap['config']}"
            ready = play_frame.evaluate("window.__H5_STATE__ && window.__H5_STATE__.ready === true")
            assert ready is True, f"{label}: __H5_STATE__.ready 应为 true,实际 {ready!r}"
            return snap

        first_snap = assert_no_double_injection("首轮")
        print(
            f"   首轮观测 ✓(observer=1, config=1, title={first_snap['title']!r}, "
            f"bodyLen={first_snap['bodyLen']})"
        )

        # ── 多轮交互:同输入框发通用修改指令(不依赖具体玩法)→ 等完成 → 断言无双注入 ──
        def get_composer():
            c = page.get_by_placeholder(
                "Tell the AI what to build / change… (Enter to send, Shift+Enter for newline)"
            ).first
            if c.count() == 0:
                c = page.get_by_placeholder(
                    "告诉 AI 想做什么/怎么改…(Enter 发送,Shift+Enter 换行)"
                ).first
            return c

        def _frame_src() -> str:
            try:
                return play_frame.evaluate("location.href") or ""
            except Exception:
                return ""

        def wait_iframe_refreshed(prev_src: str, timeout_ms: int = 30000) -> None:
            """等待 iframe 真正重新加载新产物(前端 setRefreshAt 改 ?t= 触发刷新)。

            修改完成后前端延迟 600ms 才刷新 iframe,且新产物网络加载需要时间;
            固定 sleep 可能读到旧产物,故轮询:iframe src 变化 + 新文档 readyState 就绪。
            """
            deadline = time.time() + timeout_ms / 1000
            refreshed = False
            while time.time() < deadline:
                src = _frame_src()
                if src != prev_src:
                    try:
                        ready_state = play_frame.evaluate("document.readyState")
                        if ready_state == "complete":
                            refreshed = True
                            break
                    except Exception:
                        pass  # 加载中 evaluate 可能短暂失败,继续轮询
                time.sleep(0.5)
            if not refreshed:
                # 兜底:src 未变(前端未刷新?)则强制刷新一次
                print("   [warn] iframe 未在预期时间内刷新,强制 reload")
                play_frame.evaluate("location.reload()")
                time.sleep(3)

        def send_edit(instruction: str, label: str) -> None:
            print(f"   多轮修改[{label}]: {instruction}")
            prev_src = _frame_src()
            composer = get_composer()
            composer.fill(instruction)
            composer.press("Enter")
            # 等 assistant 修改完成消息出现(消息由服务端落库,前端完成后 600ms 刷新 iframe)
            page.wait_for_selector("text=已按你的要求完成修改", timeout=240000)
            print(f"   修改完成[{label}],assistant 回复出现 ✓")
            wait_iframe_refreshed(prev_src)

        # 第一轮修改:改标题(标题是确定性可观测的产物属性)
        print("11. 多轮修改第一轮:把游戏标题改成幸运小游戏")
        send_edit("把游戏标题改成幸运小游戏", "round-1")
        shot(page, "11-after-edit-1")
        snap1 = assert_no_double_injection("修改轮1")
        changed1 = (
            snap1["title"] != first_snap["title"]
            or snap1["bodyLen"] != first_snap["bodyLen"]
            or snap1["htmlLen"] != first_snap["htmlLen"]
        )
        assert changed1, "修改轮1:iframe 内容应与修改前有变化(title/body/html 任一不同)"
        print(
            f"   修改轮1 观测 ✓(observer=1, config=1, title={snap1['title']!r}, "
            f"bodyLen={snap1['bodyLen']}, 内容变化={changed1})"
        )

        # 第二轮修改:换主题色(持续迭代——用户"持续修改迭代"的验收)
        print("12. 多轮修改第二轮:把主题色换成紫色")
        send_edit("把主题色换成紫色", "round-2")
        shot(page, "12-after-edit-2")
        snap2 = assert_no_double_injection("修改轮2")
        changed2 = (
            snap2["title"] != snap1["title"]
            or snap2["bodyLen"] != snap1["bodyLen"]
            or snap2["htmlLen"] != snap1["htmlLen"]
        )
        assert changed2, "修改轮2:iframe 内容应与上一轮有变化(title/body/html 任一不同)"
        print(
            f"   修改轮2 观测 ✓(observer=1, config=1, title={snap2['title']!r}, "
            f"bodyLen={snap2['bodyLen']}, 内容变化={changed2})"
        )

        # ── 拖拽缩放:左栏 resizer 拖动后宽度变化 ──
        print("12. 拖拽缩放检查(左栏 resizer)")
        resizers = page.get_by_role("separator")
        print("   resizer 数量:", resizers.count())
        if resizers.count() >= 2:
            first_resizer = resizers.nth(0)
            before = first_resizer.bounding_box()
            if before:
                page.mouse.move(before["x"] + 2, before["y"] + 200)
                page.mouse.down()
                page.mouse.move(before["x"] + 80, before["y"] + 200, steps=8)
                page.mouse.up()
                time.sleep(0.5)
                after = first_resizer.bounding_box()
                delta = (after["x"] - before["x"]) if after else 0
                print(
                    f"   resizer 位移: {delta:.0f}px({'✓ 拖拽生效' if abs(delta) > 20 else '✗ 未生效'})"
                )
                shot(page, "13-after-resize")
            else:
                print("   resizer 不可见")
        else:
            print("   未找到拖拽手柄(role=separator)")

        # ── 对话历史记录:刷新页面后历史消息应完整显示 ──
        print("13. 对话历史记录检查(刷新页面)")
        page.reload(wait_until="networkidle")
        time.sleep(4)
        body_after_reload = page.inner_text("body")
        hist1 = "已生成可玩小游戏" in body_after_reload
        hist2 = "已按你的要求完成修改" in body_after_reload
        print(f"   历史消息(生成回复: {hist1} / 修改回复: {hist2})")
        shot(page, "14-history-after-reload")

        # ── 底部终端面板:存在 + 可展开 + 拖拽调高 ──
        print("14. 底部终端面板检查与拖拽")
        term = page.get_by_text("Terminal")
        if term.count() == 0:
            term = page.get_by_text("终端")
        print("   终端面板存在:", term.count() > 0)
        if term.count() > 0:
            term.first.click()
            time.sleep(0.5)
            shot(page, "15-terminal")
            print("   终端面板可展开 ✓")
            # 横向拖拽手柄(aria-orientation=horizontal)向上拖 → 高度增加
            hresizer = page.get_by_role("separator").filter(
                has=page.locator("[aria-orientation=horizontal]")
            )
            if hresizer.count() == 0:
                hresizer = page.locator("[aria-orientation=horizontal]")
            if hresizer.count() > 0:
                box = hresizer.first.bounding_box()
                if box:
                    page.mouse.move(box["x"] + 200, box["y"] + 2)
                    page.mouse.down()
                    page.mouse.move(box["x"] + 200, box["y"] - 120, steps=8)
                    page.mouse.up()
                    time.sleep(0.5)
                    box2 = hresizer.first.bounding_box()
                    delta = box["y"] - (box2["y"] if box2 else 0)
                    print(
                        f"   终端高度变化: {delta:.0f}px({'✓ 拖拽生效' if delta > 40 else '✗ 未生效'})"
                    )
                    shot(page, "16-terminal-resized")
                else:
                    print("   终端拖拽手柄不可见")
            else:
                print("   未找到终端拖拽手柄")
        tas = page.locator("textarea:visible")
        print("   可见输入框数量:", tas.count(), "(应只有右侧对话面板 1 个)")

        browser.close()
        print("✅ 全流程通过")
        return 0


if __name__ == "__main__":
    raise SystemExit(run())
