import asyncio

import aiohttp
import pytest

import XianyuAutoAsync as xa
from utils import real_chrome, xianyu_utils

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
API = "https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.loginuser.get/1.0/"


@pytest.fixture(autouse=True)
def mac_chrome(monkeypatch, tmp_path):
    monkeypatch.setitem(xianyu_utils._LOCAL_BROWSER_CACHE, "result", {"version": "159.0.8154.113", "family": "chrome"})
    monkeypatch.setattr(xianyu_utils.sys, "platform", "darwin")
    monkeypatch.setattr(real_chrome, "_ROOT", str(tmp_path))


def live(account="a1"):
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id, x.cookies_str, x.session = account, "unb=1; _m_h5_tk=t_1", type("S", (), {"post": lambda s, u, **k: "aiohttp"})()
    return x


def test_every_channel_reports_the_same_real_chrome():
    """期望值抄自 2026-12-23 真实 Chrome 159 打开闲鱼消息页时发出的内容。"""
    headers = live()._default_headers()
    assert headers["user-agent"] == UA == live()._build_websocket_headers()["User-Agent"]
    assert headers["sec-ch-ua"] == '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"'
    assert headers["sec-ch-ua-platform"] == '"macOS"'
    assert live()._im_user_agent() == UA + " DingTalk(2.2.0) OS(Mac OS/10.15.7) Browser(Chrome/159.0.0.0) DingWeb/2.2.0 IMPaaS DingWeb/2.2.0"
    assert "Windows" not in str(headers) + str(live()._build_websocket_headers())


def test_account_with_real_chrome_never_sends_by_itself(tmp_path):
    args = {"params": {"sessionOption": "AutoLoginOnly", "t": "1", "sign": "x"}, "data": {"data": "{}"}}
    assert live()._mtop_post(API, **args) == "aiohttp"
    (tmp_path / "browser_data" / "login_a1").mkdir(parents=True)
    post = live()._mtop_post(API, **args)
    assert (post.api, post.version, post.extra) == (
        "mtop.taobao.idlemessage.pc.loginuser.get", "1.0", {"sessionOption": "AutoLoginOnly"})

    async def send():
        async with post:
            pass
    with pytest.raises(aiohttp.ClientConnectionError):  # Chrome 没开：报错，不偷偷改用另一种身份
        asyncio.run(send())


def test_fixed_port_wins_over_old_random_port(tmp_path):
    d = tmp_path / "browser_data" / "login_a1"
    d.mkdir(parents=True)
    (d / "DevToolsActivePort").write_text("1111\n/devtools")
    assert real_chrome.debug_url("a1").endswith(":1111")
    (d / "debug_port").write_text("2222")
    assert real_chrome.debug_url("a1").endswith(":2222")
