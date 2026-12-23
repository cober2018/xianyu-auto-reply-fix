import asyncio

import pytest
from starlette.requests import Request

import reply_server


def allowed(client="127.0.0.1", host="127.0.0.1:8090", **headers):
    raw = {"host": host, "x-xianyu-cli": "1", **{k.replace("_", "-"): v for k, v in headers.items()}}
    scope = {"type": "http", "method": "GET", "path": "/", "query_string": b"", "scheme": "http",
             "server": ("127.0.0.1", 8090), "client": (client, 5000),
             "headers": [(k.encode(), v.encode()) for k, v in raw.items() if v is not None]}
    return reply_server.verify_token(asyncio.run(reply_server.security(Request(scope))))


@pytest.fixture(autouse=True)
def admin(monkeypatch):
    monkeypatch.setattr(reply_server.db_manager, "get_user_by_username",
                        lambda name: {"id": 1, "username": name, "is_admin": True})


def test_local_cli_needs_no_login():
    assert allowed()["is_admin"] is True
    assert allowed(authorization="Bearer 过期的".encode().decode("latin-1"))["user_id"] == 1


@pytest.mark.parametrize("case", [
    {"client": "192.168.1.8"}, {"client": "100.96.1.2"}, {"host": "evil.example:8090"},
    {"origin": "http://127.0.0.1:8090"}, {"sec_fetch_site": "cross-site"},
    {"x_forwarded_for": "1.2.3.4"}, {"x_xianyu_cli": None},
])
def test_everyone_else_still_needs_login(case):
    assert allowed(**case) is None
