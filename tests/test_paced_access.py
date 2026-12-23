"""同一账号访问闲鱼要排队，遇到验证要停手。"""
import asyncio
import pathlib
import re

import aiohttp
import pytest

import reply_server
import XianyuAutoAsync as xa
from utils import real_chrome
from utils.order_detail_fetcher import OrderDetailFetcher


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(real_chrome, "_ROOT", str(tmp_path))
    (tmp_path / "browser_data" / "login_a1").mkdir(parents=True)
    monkeypatch.setattr(real_chrome, "_next_turn", {})
    monkeypatch.setattr(real_chrome, "_paused_until", {})


def test_simultaneous_requests_leave_one_at_a_time():
    times = []

    async def one():
        await real_chrome.wait_turn("a1", (0.05, 0.06))
        times.append(asyncio.get_running_loop().time())

    async def main():
        await asyncio.gather(*(one() for _ in range(5)))
    asyncio.run(main())
    assert all(b - a >= 0.045 for a, b in zip(times, times[1:]))


def test_real_gaps_match_the_agreed_rules():
    assert real_chrome.REQUEST_GAP[0] >= 1.5 and real_chrome.PAGE_GAP[0] >= 25


def test_everything_stops_when_xianyu_asks_for_verification():
    real_chrome._paused_until["a1"] = 9e12
    with pytest.raises(aiohttp.ClientConnectionError, match="验证"):
        asyncio.run(real_chrome.wait_turn("a1"))
    asyncio.run(real_chrome.wait_turn("other"))
    real_chrome.resume("a1")
    asyncio.run(real_chrome.wait_turn("a1"))
    assert real_chrome._VERIFY.search("RGV587_ERROR::SM::哎哟喂,被挤爆啦")
    assert not real_chrome._VERIFY.search("SUCCESS::调用成功")


def test_no_request_to_xianyu_bypasses_the_queue():
    root = pathlib.Path(__file__).parent.parent
    for name in ("XianyuAutoAsync.py", "item_polish_module.py", "secure_confirm_decrypted.py", "secure_freeshipping_decrypted.py",
                 "utils/item_publisher.py", "utils/order_history_sync.py", "utils/rate_service.py", "utils/red_flower_service.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert not re.search(r"session\.post\(\s*['\"]https://h5api|session\.post\(\s*(ORDER_LIST|RATE_API|MERCHANT|RED_FLOWER)", text), name


def test_item_detail_does_not_open_another_browser():
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id = "a1"

    async def info(item_id):
        return {"data": {"itemDO": {"desc": " 正文 "}}}
    x.get_item_info = info
    assert asyncio.run(x._fetch_item_detail_from_browser("1")) == "正文"


def test_order_detail_closes_only_its_own_tab():
    closed = []

    class Thing:
        def __init__(self, name): self.name = name
        async def close(self): closed.append(self.name)
    f = OrderDetailFetcher("unb=1", cookie_id_for_log="a1")
    assert f._shared
    f.page, f.context, f.browser = Thing("page"), Thing("context"), Thing("connection")
    asyncio.run(f.close())
    assert closed == ["page", "connection"]


def test_chat_list_returns_at_once_and_fills_in_background(monkeypatch):
    asked = []

    async def fake(cookie_id, session):
        asked.append(session["chat_id"])
    monkeypatch.setattr(reply_server, "_enrich_single_chat_session", fake)
    monkeypatch.setattr(reply_server, "_chat_session_enrichment_cache", {})
    monkeypatch.setattr(reply_server, "_chat_enrich_tasks", {})
    sessions = [{"chat_id": str(i)} for i in range(30)]

    async def main(limit):
        out = reply_server._enrich_chat_sessions("a1", sessions, limit=limit)
        assert len(out) == 30 and asked == []
        await asyncio.sleep(0.01)
    asyncio.run(main(0))
    assert asked == []
    asyncio.run(main(10))
    assert len(asked) == 10
