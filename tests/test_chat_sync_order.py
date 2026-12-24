"""连上聊天后要按网页的顺序开始同步，否则服务器不推买家消息。"""
import asyncio
import json
import time
from collections import defaultdict

import pytest

import XianyuAutoAsync as xa

STATE = {"topic": "sync", "pts": 123000, "highPts": 0, "seq": 0}


class Server:
    def __init__(self, state=STATE):
        self.got, self.queue, self.state = [], [], state

    async def send(self, raw):
        frame = json.loads(raw)
        lwp = frame.get("lwp")
        if not lwp:
            return
        self.got.append((lwp, frame.get("body")))
        reply = {"headers": {"mid": frame["headers"]["mid"]}, "code": 200}
        if lwp == "/reg":
            self.queue += [reply, {"lwp": "/s/vulcan", "headers": {"mid": "x"}, "body": {}}]
        elif lwp.endswith("getState"):
            self.queue.append({**reply, "body": self.state} if self.state else reply)

    async def recv(self):
        return json.dumps(self.queue.pop(0))


def connect(server):
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id, x.device_id, x.ws, x.current_token = "acc", "d", server, "t"
    x._pending_chat_frames, x._ready_websockets, x.chat_ready = {}, set(), False
    x.last_token_refresh_time, x.token_refresh_interval, x._initial_token_settle_until = time.time(), 9999, 0
    x._chat_auth_blocked = lambda: False
    x._im_user_agent = lambda: "ua"
    x.last_init_failure_type = x.last_init_failure_reason = x.last_token_refresh_status = None
    asyncio.run(x._initialize_chat(server))
    return x


def test_sync_starts_from_the_position_the_server_gives():
    server = Server()
    assert connect(server).chat_ready
    assert [name for name, _ in server.got] == ["/reg", "/r/SyncStatus/getState", "/r/SyncStatus/ackDiff"]
    assert server.got[-1][1] == [STATE]


def test_missing_position_is_not_treated_as_ready():
    with pytest.raises(xa.InitAuthError):
        connect(Server(state=None))


def test_every_message_in_a_package_is_handled():
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    package = {"headers": {"mid": "1"}, "body": {"syncPushPackage": {"data": [{"data": "甲"}, {"data": "乙"}], "maxPts": 9}}}
    parts = x._split_sync_package(package)
    assert [p["body"]["syncPushPackage"]["data"] for p in parts] == [[{"data": "甲"}], [{"data": "乙"}]]
    assert all(p["headers"] == package["headers"] for p in parts)
    assert x._split_sync_package({"code": 200, "headers": {}}) == [{"code": 200, "headers": {}}]


@pytest.mark.parametrize("minutes, old", [(0, False), (9, False), (11, True), (60 * 24 * 30, True)])
def test_old_messages_are_only_recorded(minutes, old):
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    assert x._is_old_message(int((time.time() - minutes * 60) * 1000)) is old
    assert x._is_old_message(0) is False
