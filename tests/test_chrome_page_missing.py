"""闲鱼页面被关掉时自动重开；读不到不能当成没有。"""
import asyncio

import playwright.async_api as pw

import XianyuAutoAsync as xa
from utils import order_history_sync, real_chrome


class Page:
    def __init__(self, url):
        self.url, self.visited = url, []

    async def goto(self, url, **kwargs):
        self.url = url
        self.visited.append(url)

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script, args):
        return "结果"


class Context:
    def __init__(self, pages):
        self.pages, self.denied = pages, []

    async def cookies(self, url):
        return [{"name": "unb", "value": "1"}]

    async def new_page(self):
        self.pages.append(Page("about:blank"))
        return self.pages[-1]

    async def new_cdp_session(self, page):
        return self

    async def send(self, method, params):
        self.denied.append(params["permission"]["name"])


def read(monkeypatch, *urls):
    context = Context([Page(u) for u in urls])

    class Playwright:
        async def __aenter__(self):
            self.chromium, self.contexts = self, [context]
            return self

        async def __aexit__(self, *exc):
            return False

        async def connect_over_cdp(self, url, timeout):
            return self

        async def close(self):
            pass

    async def no_wait(account):
        pass

    monkeypatch.setattr(pw, "async_playwright", Playwright)
    monkeypatch.setattr(real_chrome, "wait_turn", no_wait)
    monkeypatch.setattr(real_chrome, "debug_url", lambda account: "")
    assert asyncio.run(real_chrome._in_page("a1", "1", "", [], 5))[0] == "结果"
    return context


def test_missing_page_is_reopened_without_touching_others(monkeypatch):
    other = "https://seller.goofish.com/"
    context = read(monkeypatch, other)
    assert [p.url for p in context.pages] == [other, real_chrome.HOME + "/im"] and context.pages[0].visited == []
    assert context.denied == ["notifications", "geolocation"]


def test_open_page_is_reused(monkeypatch):
    assert len(read(monkeypatch, real_chrome.HOME + "/im").pages) == 1


def live():
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id, x.cookies_str = "a1", ""
    return x


def test_unread_list_is_an_error_not_zero_items():
    x = live()

    async def page(*args, **kwargs):
        return {"error": "连不上"}
    x.get_item_list_info = page
    result = asyncio.run(x.get_all_items())
    assert result["success"] is False and result["error"] == "连不上" and "total_count" not in result


def test_failed_order_patrol_alerts(monkeypatch):
    sent = []

    class Fetcher:
        def __init__(self, *args, **kwargs):
            pass

        async def fetch_recent_orders(self, max_orders):
            raise RuntimeError("连不上")

        async def close(self):
            pass

    async def alert(key, message, **kwargs):
        sent.append((key, message))
    x = live()
    x._send_ops_alert = alert
    monkeypatch.setattr(order_history_sync, "OrderHistoryPageFetcher", Fetcher)
    assert asyncio.run(x._recover_recent_missing_orders()) == 0
    assert [k for k, _ in sent] == ["order_patrol_failed"] and "连不上" in sent[0][1]
