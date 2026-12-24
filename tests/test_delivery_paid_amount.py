import asyncio

import pytest

import db_manager as dbm
import XianyuAutoAsync as xa
from db_manager import DBManager

SAMPLE, FULL = "样本内容", "全套内容"


@pytest.fixture
def live(monkeypatch, tmp_path):
    db = DBManager(str(tmp_path / "t.db"))
    db.save_cookie("acc", "unb=9", 1)
    db.save_item_info("acc", "100", {"title": "可转债历史日线", "desc": "说明"})
    db.save_item_basic_info("acc", "100", "可转债历史日线", "说明", "", "0.01", "")
    monkeypatch.setattr(xa, "db_manager", db)
    monkeypatch.setattr(dbm, "db_manager", db)
    for name, text, note in (("s", SAMPLE, "实付=0.01"), ("f", FULL, "实付=19.90")):
        card = db.create_card(name=name, card_type="text", text_content=text, user_id=1)
        db.create_delivery_rule(keyword="可转债历史日线", card_id=card, enabled=True, description=note, user_id=1)
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    x.cookie_id, x.user_id, x.myid, x.db = "acc", 1, "9", db

    async def detail(*args, **kwargs):
        return {}
    x.fetch_order_detail_info = detail
    return x


def deliver(live, amount, status="pending_ship"):
    live.db.insert_or_update_order(order_id="1", item_id="100", buyer_id="2", amount=amount, order_status=status, cookie_id="acc")
    return asyncio.run(live._auto_delivery("100", "可转债历史日线", "1", "2", include_meta=True))


@pytest.mark.parametrize("amount,expected", [("0.01", SAMPLE), ("19.9", FULL), ("¥19.90", FULL)])
def test_paid_amount_decides_what_is_sent(live, amount, expected):
    result = deliver(live, amount)
    assert result["success"] and expected in result["content"]


@pytest.mark.parametrize("amount", ["0.02", "9.9", "19.89", None])
def test_any_other_amount_goes_to_a_person(live, amount):
    result = deliver(live, amount)
    assert not result["success"] and result["match_mode"] == "blocked_paid_amount"


@pytest.mark.parametrize("status", ["refunding", "cancelled"])
def test_refunded_order_is_never_sent(live, status):
    assert not deliver(live, "0.01", status)["success"]


def test_rules_without_amount_work_as_before(live):
    rules = [{"id": 1, "description": None}]
    assert live._pick_rules_by_paid_amount(rules, "1") == (rules, None)


@pytest.mark.parametrize("amount,ok", [("29.90", True), ("0.01", False)])
def test_order_with_spec_is_checked_too(live, amount, ok):
    db = live.db
    db.update_item_multi_spec_status("acc", "100", True)
    card = db.create_card(name="h", card_type="text", text_content="历史内容", user_id=1,
                          is_multi_spec=True, spec_name="版本", spec_value="历史数据")
    db.create_delivery_rule(keyword="可转债历史日线", card_id=card, enabled=True, description="实付=29.90", user_id=1)

    async def detail(*args, **kwargs):
        return {"spec_name": "版本", "spec_value": "历史数据"}
    live.fetch_order_detail_info = detail
    result = deliver(live, amount)
    assert bool(result["success"]) is ok
    if ok:
        assert "历史内容" in result["content"]
    else:
        assert result["match_mode"] == "blocked_paid_amount"


def test_masking_never_touches_what_the_buyer_receives(live):
    text = "链接 https://pan.example.com/s/ab2345cdef67 提取码：ab23 兑换码 ABCD-2345-WXYZ"
    live.db.conn.execute("UPDATE cards SET text_content = ? WHERE name = 's'", (text,))
    assert text in deliver(live, "0.01")["content"]
