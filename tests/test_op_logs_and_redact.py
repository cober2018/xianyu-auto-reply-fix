import sqlite3

import pytest
from loguru import logger

from db_manager import DBManager
from utils.redact import hide_all, hide_credentials

KEY = "zsdk_" + "aB3-_" * 8 + "xYz"
CODE = "ABCD-2345-WXYZ"


@pytest.fixture
def db(tmp_path):
    return DBManager(str(tmp_path / "t.db"))


@pytest.mark.parametrize("secret", [KEY, KEY[:20], KEY.replace("zsdk_", "zsmcp_"), CODE, CODE.lower(), "ABCD2345WXYZ"])
def test_credentials_are_hidden_next_to_chinese(secret):
    for text in (f"我的码{secret}不能用", f"key：{secret}。", secret):
        assert secret not in hide_credentials(text)


@pytest.mark.parametrize("text", ["订单 5000000000000000001", "电话 234567892345", "Subscription", "2026-12-24 样本", "zsdk_ 开头", "https://pan.example.com/s/ab2345cdef67"])
def test_ordinary_text_is_kept(text):
    assert hide_credentials(text) == text


def test_links_and_passcodes_are_hidden_in_op_logs():
    text = hide_all("https://pan.example.com/s/abc123?pwd=q1w2 提取码：q1w2")
    assert "abc123" not in text and "q1w2" not in text


def test_chat_and_log_never_keep_the_key(db):
    seen = []
    sink = logger.add(lambda m: seen.append(str(m)), level="DEBUG")
    try:
        logger.info(f"收到 {KEY}")
        row = db.save_chat_message("acc", "c", "b", "买家", f"这个用不了 {KEY}", extra_json=f'{{"t": "{CODE}"}}')
    finally:
        logger.remove(sink)
    content, extra = db.conn.execute("SELECT content, extra_json FROM chat_messages WHERE id = ?", (row,)).fetchone()
    assert KEY not in content and CODE not in extra
    assert seen and KEY not in "".join(seen)


def test_op_logs_are_append_only(db):
    row = db.add_op_log("测试", "命令行", "改价", "成功", item_id="1")
    for sql in ("UPDATE op_logs SET result = '失败'", "DELETE FROM op_logs"):
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute(sql)
        db.conn.rollback()
    assert [r["id"] for r in db.list_op_logs()] == [row]


def test_start_and_result_become_one_row(db):
    start = db.add_op_log("测试", "命令行", "上架", "开始", account_id="acc", after=f"正文 420 字 {KEY}")
    assert db.list_op_logs()[0]["result"] == "进行中"
    db.add_op_log("测试", "命令行", "上架", "成功", start_id=start, item_id="1")
    [row] = db.list_op_logs(item_id="1")
    assert row["result"] == "成功" and row["account_id"] == "acc" and KEY not in row["after"]


def test_unfinished_operation_needs_checking(db):
    db.add_op_log("测试", "命令行", "上架", "开始", item_id="1", time="2026-01-01 08:00:00")
    assert db.list_op_logs(item_id="1")[0]["result"] == "中断，待核对"
    assert db.list_op_logs(until="2025-12-31") == []
    assert len(db.list_op_logs(since="2026-01-01", until="2026-01-01")) == 1


@pytest.mark.parametrize("operator, result", [("", "成功"), ("测试", "差不多")])
def test_bad_records_are_refused(db, operator, result):
    with pytest.raises(ValueError):
        db.add_op_log(operator, "命令行", "改价", result)
