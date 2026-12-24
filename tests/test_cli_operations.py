"""xianyu 命令：改动必须写明谁做的、先试填、留记录，订单消息不重发。"""
import io
import json
import sys
from pathlib import Path

import pytest

from db_manager import DBManager

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "scripts"))
import xianyu  # noqa: E402

ORDER = {"order_id": "5000", "cookie_id": "acc", "item_id": "100", "buyer_id": "77", "sid": "88", "order_status": "pending_ship",
         "amount": "39.90", "buyer_nick": "某人"}


@pytest.fixture
def cli(monkeypatch, tmp_path, capsys):
    db = DBManager(str(tmp_path / "t.db"))
    sent, answers = [], {}

    def request(args, method, path, body=None):
        if path == "/op-logs":
            return 200, {"id": db.add_op_log(source="命令行", **body)}
        if path.startswith("/op-logs?"):
            from urllib.parse import parse_qsl
            q = dict(parse_qsl(path.split("?")[1]))
            return 200, {"list": db.list_op_logs(**{**q, "limit": int(q.get("limit", 100))})}
        if path == "/cookies":
            return 200, ["acc"]
        if path == "/api/orders":
            return 200, {"data": [ORDER]}
        sent.append((path, body))
        answer = answers.get(path, (200, {"success": True}))
        if answer == "断开":
            raise SystemExit(2)
        return answer

    monkeypatch.setattr(xianyu.api, "request", request)
    monkeypatch.setattr(xianyu, "CONFIG", tmp_path / "conf")

    locks, take = [], xianyu.lock
    monkeypatch.setattr(xianyu, "lock", lambda name: locks.append(take(name)) or locks[-1])

    def run(*argv, text="这是一段要发的文字"):
        xianyu.OP.clear()
        monkeypatch.setattr(sys, "argv", ["xianyu", *argv])
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        with pytest.raises(SystemExit) as stop:
            xianyu.main()
        for held in locks:
            held.close()
        locks.clear()
        return stop.value.code, json.loads(capsys.readouterr().out)
    run.db, run.sent, run.answers = db, sent, answers
    return run


WHO = ("--account", "acc", "--by", "测试")
SEND = ("send-order", "5000", "--purpose", "数据包", *WHO)


def results(cli):
    return [(r["action"], r["result"]) for r in cli.db.list_op_logs()]


@pytest.mark.parametrize("who", [(), ("--account", "acc"), ("--by", "测试"), ("--account", "acc", "--by", " ")])
def test_changes_need_account_and_operator(cli, who):
    assert cli("price", "100", "9.9", *who, "--yes")[0] == 1
    assert cli.sent == [] and results(cli) == []


def test_without_yes_nothing_changes_but_it_is_recorded(cli):
    code, data = cli("price", "100", "9.9", *WHO)
    assert code == 4 and cli.sent == [] and results(cli) == [("改价", "只试填")]


def test_success_and_failure_are_recorded_with_reason(cli):
    assert cli(*SEND, "--yes")[0] == 0
    cli.answers["/items/acc/100/price"] = (400, {"detail": "商品不在售"})
    assert cli("price", "100", "9.9", *WHO, "--yes")[0] == 1
    assert results(cli) == [("改价", "失败"), ("发订单消息:数据包", "成功")]
    assert cli.db.list_op_logs()[0]["reason"] == "商品不在售"


def test_record_never_holds_text_or_buyer(cli):
    cli(*SEND, "--private", "--yes", text="zsdk_" + "a" * 43)
    row = json.dumps(cli.db.list_op_logs(), ensure_ascii=False)
    assert cli.sent[0][1]["private"] is True and cli.sent[0][1]["to_user_id"] == "77"
    assert "zsdk_" not in row and "某人" not in row and '"77"' not in row and "买家-" in row


def test_same_purpose_is_sent_once(cli):
    assert cli(*SEND, "--yes")[0] == 0
    assert cli(*SEND, "--yes")[0] == 6
    assert cli("send-order", "5000", "--purpose", "接口", *WHO, "--yes")[0] == 0
    assert len(cli.sent) == 2


def test_failed_message_can_be_sent_again(cli):
    cli.answers["/api/chat/send"] = (400, {"detail": "没连上"})
    assert cli(*SEND, "--yes")[0] == 1
    cli.answers.clear()
    assert cli(*SEND, "--yes")[0] == 0


@pytest.mark.parametrize("answer", ["断开", (500, {"detail": "超时"})])
def test_uncertain_message_needs_a_reason_to_resend(cli, answer):
    cli.answers["/api/chat/send"] = answer
    assert cli(*SEND, "--yes")[0] == 5
    cli.answers.clear()
    assert cli(*SEND, "--yes")[0] == 6 and len(cli.sent) == 1
    assert cli(*SEND, "--yes", "--resend", "看过聊天，没收到")[0] == 0
    assert "没收到" in cli.db.list_op_logs()[0]["after"]


def test_two_page_changes_need_fifteen_minutes_but_messages_do_not(cli):
    assert cli("price", "100", "9.9", *WHO, "--yes")[0] == 0
    code, data = cli("price", "200", "9.9", *WHO, "--yes")
    assert code == 1 and "15 分钟" in data["error"]
    assert cli(*SEND, "--yes")[0] == 0
    assert [p for p, _ in cli.sent] == ["/items/acc/100/price", "/api/chat/send"]


def test_unfinished_change_is_pointed_out(cli):
    cli.db.add_op_log("测试", "命令行", "改价", "开始", item_id="100", account_id="acc", time="2026-01-01 08:00:00")
    code, data = cli("price", "100", "9.9", *WHO)
    assert code == 4 and "中断，待核对" in data["plan"]["提醒"][0]


def test_buyer_code_is_stable_and_anonymous(cli):
    first, second = cli("buyer", "5000")[1], cli("buyer", "5000")[1]
    assert first == second and first["buyer"].startswith("买家-") and "某人" not in str(first)


def test_history_filters(cli):
    cli("price", "100", "9.9", *WHO)
    assert cli("history", "--item", "100")[1]["total"] == 1
    assert cli("history", "--item", "999")[1]["total"] == 0


@pytest.fixture
def listing(tmp_path):
    (tmp_path / "t.txt").write_text("示例标题\n第二行", encoding="utf-8")
    (tmp_path / "1.png").write_bytes(b"x")
    path = tmp_path / "item.json"
    path.write_text(json.dumps({"text": "t.txt", "images": ["1.png"], "specs": [["样本", "0.01", 999], ["全套", "39.9", 5]]}))
    return str(path)


def test_publish_first_shows_what_would_be_submitted(cli, listing):
    cli.answers["/product-publish"] = (200, {"success": True, "dry_run": True, "payload": {"x": 1}})
    code, data = cli("publish", "--file", listing, *WHO)
    assert code == 4 and data["plan"]["将要提交"] == {"x": 1}
    [(_, body)] = cli.sent
    assert body["dry_run"] and body["exact"] and body["title"] == "示例标题" and body["description"] == "示例标题\n第二行"
    assert [i["price"] for i in body["sku_config"]["items"]] == ["0.01", "39.9"]


def test_publish_records_the_new_item(cli, listing):
    cli.answers["/product-publish"] = (200, {"success": True, "published_item_id": "300"})
    assert cli("publish", "--file", listing, *WHO, "--yes")[0] == 0
    [row] = cli.db.list_op_logs(item_id="300")
    assert row["result"] == "成功" and "样本 0.01/999" in row["after"] and "第二行" not in row["after"]


def test_publish_without_item_id_is_uncertain(cli, listing):
    assert cli("publish", "--file", listing, *WHO, "--yes")[0] == 5


def test_edit_targets_the_given_item(cli, listing):
    assert cli("edit", "100", "--file", listing, *WHO, "--yes")[0] == 0
    assert cli.sent[0][1]["item_id"] == "100" and results(cli) == [("改商品", "成功")]


def test_rule_bind_keeps_everything_else(cli):
    row = {"id": 7, "keyword": "示例", "card_id": 1, "delivery_count": 1, "description": "实付=0.01", "enabled": False}
    cli.answers["/delivery-rules"] = (200, [row])
    cli.answers["/items/get-all-from-account"] = (200, {"items": [{"id": "100", "title": "示例"}]})
    cli("rule-bind", "7", "100", *WHO, "--yes")
    path, body = next(x for x in cli.sent if x[0] == "/delivery-rules/7")
    assert body == {**{k: v for k, v in row.items() if k != "id"}, "account_id": "acc", "item_id": "100"}
    assert cli("rule-bind", "7", "999", *WHO, "--yes")[0] == 1
