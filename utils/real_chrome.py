"""把闲鱼网页接口交给账号自己那个一直开着的真实 Chrome 发送。

软件自己发的请求，连接方式和请求头都和 Chrome 不同；由真实页面发出，就和本人在网页上操作是同一个浏览器。
Chrome 由 tools/real_browser_login.py 打开，这里只连接，不关闭它。

同一个账号的所有访问在这里排队：一次一个，中间留间隔；闲鱼要求验证时全部停下，等用户处理。
"""
import asyncio
import base64
import json
import os
import random
import re
import threading
import time
from http.cookies import SimpleCookie
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import aiohttp
from multidict import CIMultiDict

HOME = "https://www.goofish.com"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CALL = """async ([api, v, data, extra]) => {
  try { return await window.lib.mtop.request({api, v, data, type: 'POST', dataType: 'json', timeout: 20000, ...extra}); }
  catch (e) { return {ret: (e && e.ret) || ['FAIL_BROWSER::' + ((e && e.message) || e)], data: (e && e.data) || {}}; }
}"""
_UPLOAD = """async ([b64, name]) => {
  const body = new FormData();
  body.append('file', new Blob([Uint8Array.from(atob(b64), c => c.charCodeAt(0))], {type: 'image/jpeg'}), name);
  const r = await fetch('https://stream-upload.goofish.com/api/upload.api?floderId=0&appkey=fleamarket&_input_charset=utf-8',
    {method: 'POST', body, credentials: 'include', headers: {'X-Requested-With': 'XMLHttpRequest'}});
  return await r.text();
}"""


REQUEST_GAP = (1.5, 3.5)  # 两次接口请求之间的秒数
PAGE_GAP = (25, 40)  # 两次打开网页之间的秒数
VERIFY_PAUSE_SECONDS = 1800
_VERIFY = re.compile(r"RGV587|FAIL_SYS_USER_VALIDATE|punish|被挤爆", re.I)
_lock = threading.Lock()  # 软件里有不止一个事件循环，所以不用 asyncio.Lock
_next_turn: Dict[tuple, float] = {}
_paused_until: Dict[str, float] = {}


def _check_paused(account: str) -> None:
    if time.time() < _paused_until.get(account, 0):
        raise aiohttp.ClientConnectionError("闲鱼要求验证，已暂停访问，请先在固定的 Chrome 里处理")


async def wait_turn(account: str, gap=REQUEST_GAP) -> None:
    """排队等轮到自己。接口请求和打开网页各排各的队。"""
    _check_paused(account)
    with _lock:
        now = time.monotonic()
        turn = max(now, _next_turn.get((account, gap), 0))
        _next_turn[(account, gap)] = turn + random.uniform(*gap)
    await asyncio.sleep(turn - now)
    _check_paused(account)


def resume(account: str) -> None:
    _paused_until.pop(account, None)


def profile_dir(account: str) -> str:
    return os.path.join(_ROOT, "browser_data", f"login_{account}")


def has_profile(account: str) -> bool:
    return bool(account) and os.path.isdir(profile_dir(account))


def debug_url(account: str) -> str:
    """本机调试地址。debug_port 是固定端口；DevToolsActivePort 是旧版随机端口留下的。"""
    for name in ("debug_port", "DevToolsActivePort"):
        path = os.path.join(profile_dir(account), name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f"http://127.0.0.1:{f.readline().strip()}"
    raise aiohttp.ClientConnectionError("固定的 Chrome 没有打开，请运行 tools/real_browser_login.py")


def post(account: str, session, url: str, *, cookies: Dict[str, str], **kwargs):
    """有固定的真实 Chrome 时由它发请求，否则照旧由软件自己发。"""
    if has_profile(account):
        return ChromePost(account, url, kwargs["params"], kwargs["data"], cookies)
    return session.post(url, **kwargs)


async def _reopen(context):
    """闲鱼页面被人关掉了，另开一个，不动别的页面。先禁掉通知和定位，免得弹窗。"""
    page = await context.new_page()
    cdp = await context.new_cdp_session(page)
    for name in ("notifications", "geolocation"):
        await cdp.send("Browser.setPermission", {"permission": {"name": name}, "setting": "denied", "origin": HOME})
    await page.goto(f"{HOME}/im", wait_until="domcontentloaded")
    await page.wait_for_timeout(5000)
    return page


async def _in_page(account: str, unb: Optional[str], script: str, args: list, timeout: float):
    """排队，然后在该账号已打开的闲鱼页面里执行脚本。返回结果和执行后的 Cookie。"""
    from playwright.async_api import Error, async_playwright

    await wait_turn(account)
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(debug_url(account), timeout=10000)
            context = browser.contexts[0]
            page = next((p for p in context.pages if p.url.startswith(HOME)), None)
            if page is None:
                page = await _reopen(context)
            before = {c["name"]: c["value"] for c in await context.cookies(HOME)}
            if before.get("unb") != unb:
                raise aiohttp.ClientConnectionError("固定的 Chrome 里登录的不是这个账号")
            result = await asyncio.wait_for(page.evaluate(script, args), timeout)
            after = await context.cookies(HOME)
            await browser.close()  # 只断开连接
            return result, after
    except Error as e:
        raise aiohttp.ClientConnectionError(f"固定的 Chrome 连不上: {type(e).__name__}") from e


async def upload_image(account: str, unb: Optional[str], content: bytes, filename: str) -> str:
    """由真实 Chrome 上传商品图片，和在发布页里选图片走同一个地址。返回原始响应文字。"""
    text, _ = await _in_page(account, unb, _UPLOAD, [base64.b64encode(content).decode(), filename], 60)
    if _VERIFY.search(text):
        _paused_until[account] = time.time() + VERIFY_PAUSE_SECONDS
        raise aiohttp.ClientConnectionError("闲鱼要求验证，图片没有上传，请先在固定的 Chrome 里处理")
    return text


class ChromePost:
    """用法同 aiohttp 的 session.post(...)：async with 得到带 status / headers / json() / text() 的响应。"""

    def __init__(self, account: str, url: str, params: Dict[str, Any], data: Dict[str, str], cookies: Dict[str, str]):
        _, _, self.api, self.version = urlsplit(url).path.rstrip("/").split("/")
        self.account, self._login = account, cookies
        self.data = json.loads(data["data"])
        self.extra = {k: params[k] for k in ("sessionOption", "accountSite", "valueType", "spm_cnt") if k in params}
        self.status, self.headers, self.cookies = 200, CIMultiDict(), SimpleCookie()
        self._result: Optional[Dict[str, Any]] = None

    async def __aenter__(self):
        self._result, after = await _in_page(
            self.account, self._login.get("unb"), _CALL, [self.api, self.version, self.data, self.extra], 25)
        for c in after:
            if self._login.get(c["name"]) != c["value"]:
                self.headers.add("Set-Cookie", f"{c['name']}={c['value']}; Domain={c['domain']}; Path={c['path']}")
                self.cookies[c["name"]] = c["value"]
        if _VERIFY.search(json.dumps((self._result or {}).get("ret") or "", ensure_ascii=False)):
            _paused_until[self.account] = time.time() + VERIFY_PAUSE_SECONDS
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._result

    async def text(self):
        return json.dumps(self._result, ensure_ascii=False)
