import asyncio
from types import SimpleNamespace

import pytest

import chat_event_hub
import reply_server
import XianyuAutoAsync as X


@pytest.mark.parametrize("private", [True, False])
def test_private_text_is_sent_but_never_stored(monkeypatch, private):
    secret, sent, kept = "假的凭证文字", [], []

    async def send_msg(ws, chat, to, text):
        # 发送途中回推就到了：保密消息必须已经打过标记
        if private:
            assert chat_event_hub.self_send_dedup.consume("acc", chat, "me", text)
        sent.append(text)

    live = SimpleNamespace(connection_state=X.ConnectionState.CONNECTED, ws=object(), myid="me", send_msg=send_msg)
    monkeypatch.setattr(X.XianyuLive, "get_instance", classmethod(lambda cls, cid: live))
    monkeypatch.setattr(reply_server, "_ensure_cookie_access", lambda cid, user: cid)
    monkeypatch.setattr(reply_server, "_get_blacklist_block_by_cookie", lambda *a: None)

    async def run(cid, make, timeout):
        return await make()

    monkeypatch.setattr(reply_server, "_run_live_instance_on_manager_loop", run)
    monkeypatch.setattr(reply_server, "db_manager", SimpleNamespace(
        get_recent_order_by_sid=lambda *a, **k: None, get_cookie_details=lambda cid: {},
        save_chat_message=lambda **k: kept.append(k["content"])))
    monkeypatch.setattr(chat_event_hub, "publish_chat_message", lambda cid, m: kept.append(m["content"]))

    req = reply_server.ChatSendRequest(cookie_id="acc", chat_id="c", to_user_id="b", message=secret, private=private)
    assert asyncio.run(reply_server.chat_send_message(req, {"user_id": 1}))["success"]
    assert sent == [secret]
    assert len(kept) == 2 and (secret in kept) is not private
