"""把闲鱼网页接口交给账号自己那个一直开着的真实 Chrome 发送。

软件自己发的请求，连接方式和请求头都和 Chrome 不同；由真实页面发出，就和本人在网页上操作是同一个浏览器。
Chrome 由 tools/real_browser_login.py 打开，这里只连接，不关闭它。
"""
import asyncio
import json
import os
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


class ChromePost:
    """用法同 aiohttp 的 session.post(...)：async with 得到带 status / headers / json() / text() 的响应。"""

    def __init__(self, account: str, url: str, params: Dict[str, Any], data: Dict[str, str], cookies: Dict[str, str]):
        _, _, self.api, self.version = urlsplit(url).path.rstrip("/").split("/")
        self.account, self.cookies = account, cookies
        self.data = json.loads(data["data"])
        self.extra = {k: params[k] for k in ("sessionOption", "accountSite", "valueType", "spm_cnt") if k in params}
        self.status, self.headers = 200, CIMultiDict()
        self._result: Optional[Dict[str, Any]] = None

    async def __aenter__(self):
        from playwright.async_api import Error, async_playwright

        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.connect_over_cdp(debug_url(self.account), timeout=10000)
                context = browser.contexts[0]
                page = next((p for p in context.pages if p.url.startswith(HOME)), None)
                if page is None:
                    raise aiohttp.ClientConnectionError("固定的 Chrome 里没有打开闲鱼页面")
                before = {c["name"]: c["value"] for c in await context.cookies(HOME)}
                if before.get("unb") != self.cookies.get("unb"):
                    raise aiohttp.ClientConnectionError("固定的 Chrome 里登录的不是这个账号")
                self._result = await asyncio.wait_for(
                    page.evaluate(_CALL, [self.api, self.version, self.data, self.extra]), 25)
                for c in await context.cookies(HOME):
                    if self.cookies.get(c["name"]) != c["value"]:
                        self.headers.add("Set-Cookie", f"{c['name']}={c['value']}; Domain={c['domain']}; Path={c['path']}")
                await browser.close()  # 只断开连接
        except Error as e:
            raise aiohttp.ClientConnectionError(f"固定的 Chrome 连不上: {type(e).__name__}") from e
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._result

    async def text(self):
        return json.dumps(self._result, ensure_ascii=False)
