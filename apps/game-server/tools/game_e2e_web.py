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
        ctx = browser.new_context(
            ignore_https_errors=True, viewport={"width": 1280, "height": 900}
        )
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
        on_login_page = login_inputs.count() >= 2 and page.get_by_role(
            "button", name="Sign in"
        ).count() > 0
        if on_login_page:
            print("3. 用新账号登录")
            login_inputs.nth(0).fill(USER)
            login_inputs.nth(1).fill(PASS)
            page.get_by_role("button", name="Sign in").first.click()
            time.sleep(4)
            print("   登录后 URL:", page.url)
            shot(page, "05-after-login")

        # ── 主界面:找智能体入口 ──
        print("4. 主界面导航")
        page.wait_for_load_state("networkidle")
        time.sleep(1.5)
        body_text = page.inner_text("body")
        print("   导航词命中:", [w for w in ["智能体", "AI 助手", "agent", "Agent"] if w in body_text])
        shot(page, "06-main")

        # 尝试直接访问 /agent(路由直达比点导航稳)
        print("5. 直达 /agent")
        page.goto(f"{BASE}/agent", wait_until="networkidle")
        time.sleep(3)
        print("   /agent URL:", page.url)
        body_text = page.inner_text("body")
        print("   tab 命中:", [w for w in ["文档库", "知识对话", "Agent 任务", "H5 小游戏"] if w in body_text])
        shot(page, "07-agent")

        # ── 切 H5 小游戏 tab(中英文都试,headless 默认 en)──
        print("6. 切 H5 Games tab")
        tab = page.get_by_role("button", name="H5 Games")
        if tab.count() == 0:
            tab = page.get_by_text("H5 Games")
        if tab.count() == 0:
            tab = page.get_by_text("H5 小游戏")
        tab.first.click()
        time.sleep(2)
        shot(page, "08-games-tab")

        # ── 输入需求生成 ──
        print("7. 输入一句话需求并生成")
        # 多个 tab 常驻挂载,页面有多个 textarea:必须用 games 自己的 placeholder 定位
        composer = page.get_by_placeholder("Describe the game you want").first
        if composer.count() == 0:
            composer = page.get_by_placeholder("描述你想做的小游戏").first
        composer.fill("做个答题闯关,中秋主题")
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
        # 元素消失时不再断言 value,直接看页面整体状态
        body = page.inner_text("body")
        print("   Enter 后页面片段:", " | ".join(body.splitlines()[:8]))
        print("   已提交,等待生成…")
        shot(page, "09-submitted")

        # ── 等生成完成:完成态 UI 自动切到 iframe 试玩 ──
        page.wait_for_selector("iframe", timeout=30000)
        print("8. 生成完成,自动切换到试玩视图 ✓")
        time.sleep(1)
        shot(page, "10-playing")

        # ── 在 iframe 里实际玩游戏:答完 3 题 → 结算页 ──
        print("9. 在 iframe 中实际游玩(逐题点击正确答案)")
        fl = page.frame_locator("iframe")
        for answer in ["月饼", "圆形", "嫦娥奔月"]:
            fl.get_by_role("button", name=answer).first.click()
            time.sleep(0.7)
        fl.get_by_role("button", name="再来一次").wait_for(timeout=8000)
        print("   三题答完,结算页出现 ✓")
        shot(page, "11-quiz-result")

        browser.close()
        print("✅ 全流程通过")
        return 0


if __name__ == "__main__":
    raise SystemExit(run())
