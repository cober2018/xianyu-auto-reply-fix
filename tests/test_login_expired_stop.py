import asyncio
import inspect
import time

import pytest

import reply_server
import XianyuAutoAsync as xa
from db_manager import DBManager

COOKIE = "unb=1; cookie2=c; _m_h5_tk=t"


@pytest.fixture
def live(monkeypatch, tmp_path):
    db = DBManager(str(tmp_path / "t.db"))
    db.save_cookie("exp-acc", COOKIE, 1)
    monkeypatch.setattr(xa, "db_manager", db)
    monkeypatch.setattr(reply_server, "db_manager", db)
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id, x._last_token_recovery_plan, x.sent = "exp-acc", None, []

    async def notify(message, kind):
        x.sent.append((message, kind))
    x.send_token_refresh_notification = notify
    yield x
    xa.XianyuLive._verified_chat_handoffs.pop("exp-acc", None)
    xa.XianyuLive._chat_auth_generations.pop("exp-acc", None)


def fail(live, *reasons):
    for reason in reasons:
        asyncio.run(live._record_token_probe_failure(reason))


def test_expired_login_is_confirmed_once_then_stops_and_asks_for_scan(live):
    fail(live, "login_expired")
    assert live._last_token_recovery_plan["wait_seconds"] == 600 and not live.sent
    fail(live, "login_expired")
    assert live._token_recovery_hold_active(now=time.time() + 365 * 86400)
    assert live.sent == [("登录已过期，已停止自动重试。请扫码重新登录", "login_expired")]
    assert not live._is_normal_token_expiry(live.sent[0][0])  # 否则通知会被当成正常过期跳过
    status = reply_server._apply_token_recovery_hold_status({}, "exp-acc")
    assert "请扫码" in status["health_summary"]


def test_other_failures_do_not_count_as_confirmation(live):
    fail(live, "token_refresh_exception", "login_expired")
    assert not live._token_recovery_hold_active()


def test_new_login_resumes_but_platform_punish_stays(live):
    fail(live, "login_expired", "login_expired")
    assert xa.XianyuLive.authorize_chat_handoff("exp-acc", COOKIE)
    assert not live._token_recovery_hold_active()
    fail(live, "platform_punish")
    assert xa.XianyuLive.authorize_chat_handoff("exp-acc", COOKIE)
    assert live._token_recovery_hold_active()


def test_validity_check_never_uploads():
    assert "ImageUploader" not in inspect.getsource(xa.XianyuLive._verify_cookie_validity)
