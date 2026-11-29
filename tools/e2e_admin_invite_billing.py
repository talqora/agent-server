"""Playwright 全流程实测:邀请码注册 + 管理后台(邀请码/token)+ token 计费限额。

覆盖需求:
1. 注册必须邀请码(无码/错码 400);
2. 管理后台登录(admin 账号)、一键生成邀请码、邀请码列表;
3. 用 UI 生成的邀请码注册 → 邀请码被标记废弃(used);
4. token 管理页:列出全部用户与用量、可设置每日限额;
5. 计费:AI 调用前查额度/调用后上报(biz 聚合);超限后 AI 调用被拒且不再计费。

前置:talqora web(https://localhost:5173)+ biz(:3007)+ rag-http(:3101)+ LLM 可用。
用法(agent-server 仓库根):``uv run python tools/e2e_admin_invite_billing.py``
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, sync_playwright

BASE = "https://localhost:5173"
BIZ = "http://localhost:3007"
RAG = "http://localhost:3101"
SHOT_DIR = Path("/tmp/admin-e2e-shots")
SHOT_DIR.mkdir(exist_ok=True)

ADMIN_USER = "admin"
ADMIN_PASS = "dev-admin-password"

USER = f"inv{int(time.time()) % 1000000}"
EMAIL = f"{USER}@test.local"
PASS = "InvPass123"

RESULTS: list[str] = []


def ok(name: str, cond: bool, extra: str = "") -> None:
    RESULTS.append(("PASS " if cond else "FAIL ") + name + (f"  ({extra})" if extra else ""))
    print(RESULTS[-1])


def wait_body(page: Page, patterns: list[str], timeout_s: float = 10.0) -> bool:
    """轮询等 body 文本出现任一 pattern(headless 默认英文 UI,断言中英双备)。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        body = page.evaluate("() => document.body.innerText")
        if any(p in body for p in patterns):
            return True
        time.sleep(0.4)
    return False


def shot(page: Page, name: str) -> None:
    path = SHOT_DIR / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    print(f"  [shot] {path.name}")


def main() -> int:
    # ══ API 预置:注册校验(无码/错码)══
    admin = httpx.Client(base_url=BIZ, timeout=20)
    print("== 阶段 1:注册邀请码校验(API)==")
    r = admin.post(
        "/api/register",
        json={
            "username": f"nocode{int(time.time()) % 100000}",
            "email": f"nocode{int(time.time()) % 100000}@test.local",
            "password": PASS,
            "inviteCode": "",
        },
    )
    ok("无邀请码注册被拒(400)", r.status_code == 400, r.json().get("message", ""))

    r = admin.post(
        "/api/register",
        json={
            "username": f"badcode{int(time.time()) % 100000}",
            "email": f"badcode{int(time.time()) % 100000}@test.local",
            "password": PASS,
            "inviteCode": "XXXX-XXXX-XXXX-XXXX-XXXX",
        },
    )
    ok("无效邀请码被拒(400)", r.status_code == 400 and "邀请码无效" in r.json().get("message", ""))

    # ══ 管理员 API 登录(供后续断言用)══
    r = admin.post("/api/admin/login", json={"username": ADMIN_USER, "password": ADMIN_PASS})
    ok("管理员 API 登录", r.status_code == 200 and r.json().get("data", {}).get("isAdmin") is True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(ignore_https_errors=True, viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(20000)
        page.on("pageerror", lambda exc: print("   [pageerror]", str(exc)[:200]))

        # ══ 阶段 2:管理后台 UI 登录 ══
        print("== 阶段 2:管理后台登录(UI)==")
        page.goto(BASE + "/admin", wait_until="networkidle")
        time.sleep(1.5)
        shot(page, "01-admin-login")
        inputs = page.locator("input:visible")
        inputs.nth(0).fill(ADMIN_USER)
        inputs.nth(1).fill(ADMIN_PASS)
        page.locator('button[type="submit"]').first.click()
        # 等管理后台侧边栏出现(headless 默认英文 UI,断言中英双备)
        entered = wait_body(page, ["Admin Console", "管理后台"], 15)
        body = page.evaluate("() => document.body.innerText")
        ok(
            "管理员 UI 登录进入后台",
            entered and (("Invite codes" in body) or ("邀请码管理" in body)),
        )
        shot(page, "02-admin-console")

        # ══ 阶段 3:一键生成邀请码(UI)══
        print("== 阶段 3:一键生成邀请码(UI)==")
        page.get_by_role("button", name=re.compile("一键生成邀请码|Generate invite")).first.click()
        # 等新行渲染(带「New invite code|最新生成的邀请码」标记的那一行)
        appeared = wait_body(page, ["New invite code", "最新生成的邀请码"], 15)
        cell = (
            page.locator("tr", has_text=re.compile("New invite code|最新生成的邀请码"))
            .first.locator("td")
            .first.inner_text()
            if appeared
            else ""
        )
        m = re.search(r"[A-Z2-7]{4}(?:-[A-Z2-7]{4})+", cell)
        invite = m.group(0) if m else ""
        ok("一键生成出一个邀请码", bool(invite), invite)
        print("   邀请码:", invite)
        shot(page, "03-invite-generated")

        # ══ 阶段 4:邀请码注册(UI)══
        print("== 阶段 4:用邀请码注册新用户(UI)==")
        page.goto(BASE + "/auth", wait_until="networkidle")
        time.sleep(1.2)
        page.get_by_text(re.compile("注册一个|Create one")).first.click()
        time.sleep(0.8)
        ins = page.locator("input:not([type=checkbox])")
        ok("注册表单含 5 个输入(含邀请码)", ins.count() >= 5)
        ins.nth(0).fill(USER)
        ins.nth(1).fill(EMAIL)
        ins.nth(2).fill(invite)
        ins.nth(3).fill(PASS)
        ins.nth(4).fill(PASS)
        page.get_by_text(re.compile("我已阅读并同意|I have read and agree")).first.click()
        shot(page, "04-register-filled")
        page.locator('button[type="submit"]').first.click()
        # 成功 toast:Account created, redirecting to sign in / 账号已创建,即将跳转登录
        registered = wait_body(page, ["Account created", "账号已创建"], 10)
        time.sleep(2)
        ok(
            "邀请码注册成功(成功提示 + 回到登录态)",
            registered and page.locator("input:visible").count() >= 2,
        )
        shot(page, "05-after-register")

        # ══ 阶段 5:邀请码被标记废弃(API)══
        print("== 阶段 5:邀请码标记废弃 ==")
        r = admin.get("/api/admin/invite-codes", params={"status": "used", "limit": 200})
        items = r.json().get("data", {}).get("items", [])
        used_row = next((i for i in items if i["code"] == invite), None)
        ok("注册后邀请码 status=used", used_row is not None and used_row["status"] == "used")
        r = admin.get("/api/admin/users")
        users = r.json().get("data", {}).get("items", [])
        me = next((u for u in users if u["username"] == USER), None)
        ok("新用户出现在用户列表", me is not None)
        uid = me["id"] if me else 0

        # ══ 阶段 6:token 管理页(UI)══
        print("== 阶段 6:token 管理页(UI)==")
        page.goto(BASE + "/admin/tokens", wait_until="networkidle")
        time.sleep(2.5)
        body = page.evaluate("() => document.body.innerText")
        has_table = ("Token usage" in body or "Token 管理" in body) and "Username" in body
        # 用户搜索框定位新用户(压测库有上万个用户,靠搜索而不是翻页)
        search = page.get_by_placeholder(re.compile("Search user|搜索用户")).first
        search.fill(USER)
        time.sleep(1)
        body = page.evaluate("() => document.body.innerText")
        ok("token 页可见管理表格且搜索到新用户", has_table and USER in body)
        shot(page, "06-token-page")

        # ══ 阶段 7:设置每日限额(UI,编辑新用户行)══
        print("== 阶段 7:设置每日限额(UI)==")
        row = page.locator("tr", has_text=USER).first
        row.get_by_role("button", name=re.compile("编辑|Edit")).first.click()
        time.sleep(0.6)
        num_input = row.locator(".ant-input-number-input").first
        num_input.fill("")
        num_input.fill("0.05")
        row.get_by_role("button", name=re.compile("保存|Save")).first.click()
        time.sleep(2)
        body = page.evaluate("() => document.body.innerText")
        ok("限额已保存并显示 $0.05", "$0.05" in body)
        shot(page, "07-quota-set")

        # ══ 阶段 8:计费上报(AI 调用 → biz 聚合)══
        print("== 阶段 8:计费上报 ==")
        user = httpx.Client(base_url=BIZ, timeout=20)
        r = user.post("/api/login", json={"username": USER, "password": PASS})
        ok("新用户 API 登录", r.status_code == 200)
        # /oauth/agent-token 挂在 AuthenticateToken 后:cookie 会话需双提交 CSRF 头(浏览器端由拦截器自动带)
        csrf = user.cookies.get("csrfToken", "")
        r = user.post("/oauth/agent-token", headers={"X-CSRF-Token": csrf})
        agent_token = r.json().get("access_token", "")
        ok("铸造 agent-token", bool(agent_token), r.text[:120])

        def users_now() -> dict:
            rr = admin.get("/api/admin/users")
            return next(
                (u for u in rr.json().get("data", {}).get("items", []) if u["username"] == USER), {}
            )

        # 先建会话(unified /api/chat 要求 sessionId 指向本人已存在的会话)
        r = httpx.post(
            RAG + "/api/conversations",
            json={"title": "e2e-billing"},
            headers={"Authorization": f"Bearer {agent_token}"},
            timeout=30,
        )
        conv_id = (r.json() or {}).get("id") or (r.json() or {}).get("conversationId")
        ok("创建 agent 会话", r.status_code == 201 and bool(conv_id), f"conv={conv_id}")

        before_cost = float(users_now().get("todayCost", 0) or 0)
        with httpx.stream(
            "POST",
            RAG + "/api/chat",
            json={"query": "你好,请简单介绍下你自己", "sessionId": conv_id},
            headers={"Authorization": f"Bearer {agent_token}"},
            timeout=90,
        ) as resp:
            status = resp.status_code
            lines = resp.iter_lines()  # 流只能取一次迭代器,重复调用会 StreamConsumed
            for _ in range(3):
                try:
                    next(lines)
                except StopIteration:
                    break
        ok("AI 对话发起(200 SSE)", status == 200)
        time.sleep(8)  # 等 fast path 完成 + 上报
        after_cost = float(users_now().get("todayCost", 0) or 0)
        ok(
            "AI 调用后 usage 已上报(biz 聚合)",
            after_cost > before_cost,
            f"{before_cost} → {after_cost}",
        )

        # ══ 阶段 9:额度拦截(超限后 AI 拒绝且不再计费)══
        print("== 阶段 9:额度拦截 ==")
        # 变更类请求 cookie 会话需双提交 CSRF 头(浏览器端由拦截器自动带)
        # 限额列 NUMERIC(18,6):最小有效正数是 0.000001(小于它会被四舍五入成 0 = 不限)
        admin_csrf = admin.cookies.get("csrfToken", "")
        r = admin.put(
            f"/api/admin/users/{uid}/quota",
            json={"dailyCostLimit": 0.000001},
            headers={"X-CSRF-Token": admin_csrf},
        )
        ok("限额收紧为极小值", r.status_code == 200, r.text[:120])
        cost_before_block = float(users_now().get("todayCost", 0) or 0)
        full = ""
        try:
            with httpx.stream(
                "POST",
                RAG + "/api/chat",
                json={"query": "再聊两句?", "sessionId": conv_id},
                headers={"Authorization": f"Bearer {agent_token}"},
                timeout=90,
            ) as resp:
                full = "".join(resp.iter_text())
        except httpx.ReadTimeout:
            pass
        ok(
            "超限后 AI 调用被拒(额度错误可见)",
            "今日 AI 用量已达每日限额" in full,
            full[:120].replace("\n", " "),
        )
        time.sleep(1.5)
        cost_after_block = float(users_now().get("todayCost", 0) or 0)
        ok("被拒调用不再计费", abs(cost_after_block - cost_before_block) < 1e-9)

        # ══ 阶段 10:恢复限额(UI:设为不限)══
        print("== 阶段 10:恢复限额(UI)==")
        page.goto(BASE + "/admin/tokens", wait_until="networkidle")
        time.sleep(2.5)
        search = page.get_by_placeholder(re.compile("Search user|搜索用户")).first
        search.fill(USER)
        time.sleep(1)
        row = page.locator("tr", has_text=USER).first
        row.get_by_role("button", name=re.compile("设为不限|Set unlimited")).first.click()
        time.sleep(2)
        body = page.evaluate("() => document.body.innerText")
        ok("限额已恢复不限", "不限" in body or "Unlimited" in body)
        shot(page, "08-quota-restored")

        browser.close()

    print("=" * 40)
    passed = sum(1 for x in RESULTS if x.startswith("PASS"))
    print(f"结果: {passed}/{len(RESULTS)} 通过")
    for x in RESULTS:
        print("  " + x)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
