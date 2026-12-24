"""用一直开着的真实 Chrome 登录闲鱼官方网页，并把登录状态交给本软件。

用法（在项目目录，macOS）: python tools/real_browser_login.py <账号ID>
- 扫码由本人完成；遇到滑块或身份验证也由本人在窗口里处理，本工具不自动过验证。
- 登录后不要关这个 Chrome 窗口：关键登录 Cookie 只在它开着时有效，软件每次续期都会连上它。
- 调试端口只监听本机；只打印结果，不打印 Cookie 内容。
"""
import asyncio, os, socket, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)
from playwright.async_api import async_playwright
from utils import real_chrome

HOME = "https://www.goofish.com"
acc = sys.argv[1]
profile = os.path.join(ROOT, "browser_data", f"login_{acc}")
shot = os.path.join(ROOT, "browser_data", f"login_{acc}.png")


async def connect(pw):
    try:
        return await pw.chromium.connect_over_cdp(real_chrome.debug_url(acc))
    except Exception:
        return None


async def logged_in(page):
    """重新打开首页，以平台接口的返回为准，不只看 Cookie 在不在。"""
    try:
        async with page.expect_response(lambda r: "mtop.idle.web.user.page.nav" in r.url and r.request.method != "OPTIONS", timeout=20000) as info:
            await page.goto(HOME, wait_until="domcontentloaded", timeout=30000)
        return str((await (await info.value).json()).get("ret")).startswith("['SUCCESS")
    except Exception as e:
        print("没拿到登录检查结果:", type(e).__name__, flush=True)
        return False


async def unb(ctx):
    return next((c["value"] for c in await ctx.cookies(HOME) if c["name"] == "unb"), None)


async def main():
    async with async_playwright() as pw:
        browser = await connect(pw)
        if not browser:
            # 端口先选好再传：用 0 让 Chrome 自选的话，它会自报 navigator.webdriver=true
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            os.makedirs(profile, exist_ok=True)
            with open(os.path.join(profile, "debug_port"), "w") as f:
                f.write(str(port))
            subprocess.run(["open", "-na", "Google Chrome", "--args", f"--user-data-dir={profile}",
                            f"--remote-debugging-port={port}", "--no-first-run", "--no-default-browser-check", HOME], check=True)
            for _ in range(20):
                await asyncio.sleep(1)
                browser = await connect(pw)
                if browser:
                    break
        if not browser:
            print("Chrome 没打开")
            return 1
        ctx = browser.contexts[0]
        page = next((p for p in ctx.pages if p.url.startswith(HOME)), None) or await ctx.new_page()
        ok = await logged_in(page)
        if not ok:
            await ctx.clear_cookies(name="unb")
            await page.goto("https://www.goofish.com/im", wait_until="domcontentloaded", timeout=30000)
            deadline = time.time() + 540
            while time.time() < deadline and not await unb(ctx):
                await page.screenshot(path=shot)
                await page.wait_for_timeout(1500)
            await page.wait_for_timeout(3000)
            ok = await logged_in(page)
        if not ok or await unb(ctx) != acc:
            print("没有登录" if not ok else "登录的不是指定账号，不保存")
            return 1
        cookies = await ctx.cookies(HOME)
        await browser.close()  # 只断开连接，Chrome 继续开着
    from db_manager import db_manager
    ok = db_manager.save_cookie(acc, "; ".join(f"{c['name']}={c['value']}" for c in cookies))
    # 旧登录过期留下的暂停标记已无意义；平台风控造成的暂停不动，等它自己到期
    if ok and db_manager.get_token_recovery_budget(acc).get("hold_reason") != "platform_punish":
        db_manager.clear_token_recovery_budget(acc)
    print("已登录并交给软件:", ok, "（重启软件后生效，不要关这个 Chrome 窗口）")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
