"""发货规则绑定账号和商品编号：标题一样也不会串。"""
import pytest

from db_manager import DBManager

TITLE = "可转债历史日线"


@pytest.fixture
def db(tmp_path):
    return DBManager(str(tmp_path / "t.db"))


def rule(db, spec=None, **kwargs):
    extra = {"is_multi_spec": True, "spec_name": "版本", "spec_value": spec} if spec else {}
    card = db.create_card(name=f"c{kwargs}", card_type="text", text_content="x", user_id=1, **extra)
    return db.create_delivery_rule(keyword=TITLE, card_id=card, user_id=1, **{"enabled": True, **kwargs})


def plain(db, account, item):
    return [r["id"] for r in db.get_delivery_rules_by_keyword(TITLE, 1, True, account_id=account, item_id=item)]


def spec(db, value, account, item):
    return [r["id"] for r in db.get_delivery_rules_by_keyword_and_spec(
        TITLE, "版本", value, user_id=1, expected_mode="one_spec", account_id=account, item_id=item)]


def test_same_title_in_two_accounts_never_crosses(db):
    a, b = rule(db, "样本", account_id="a", item_id="1"), rule(db, "样本", account_id="b", item_id="2")
    assert spec(db, "样本", "a", "1") == [a] and spec(db, "样本", "b", "2") == [b]
    assert spec(db, "全套", "a", "1") == [] and spec(db, "样本", "a", "2") == []


def test_bound_item_ignores_title_rules_even_when_its_rule_is_off(db):
    old = rule(db)
    rule(db, "样本", account_id="a", item_id="1", enabled=False)
    assert plain(db, "a", "1") == [] and spec(db, "样本", "a", "1") == []
    assert plain(db, "a", "9") == [old] and plain(db, None, None) == [old]


def test_rule_needs_both_account_and_item(db):
    with pytest.raises(ValueError):
        rule(db, item_id="1")


def test_binding_is_listed_and_survives_edits(db):
    bound = rule(db, account_id="a", item_id="1")
    db.update_delivery_rule(bound, enabled=False, user_id=1)
    [row] = db.get_all_delivery_rules(1)
    assert (row["account_id"], row["item_id"], row["enabled"]) == ("a", "1", False)


def test_existing_rule_can_be_bound(db):
    old = rule(db, "样本")
    db.update_delivery_rule(old, user_id=1, account_id="a", item_id="1")
    assert spec(db, "样本", "a", "1") == [old] and spec(db, "样本", "b", "2") == []
    with pytest.raises(ValueError):
        db.update_delivery_rule(old, user_id=1, item_id="2")


def test_existing_database_is_upgraded_on_start(tmp_path):
    path = str(tmp_path / "old.db")
    old = DBManager(path)
    kept = rule(old)
    old.conn.execute("ALTER TABLE delivery_rules DROP COLUMN account_id")
    old.conn.execute("ALTER TABLE delivery_rules DROP COLUMN item_id")
    old.conn.commit()
    old.conn.close()
    assert plain(DBManager(path), "a", "1") == [kept]
