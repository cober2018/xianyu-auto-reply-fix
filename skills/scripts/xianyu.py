#!/usr/bin/env python3
"""xianyu — 闲鱼日常操作的统一命令，给 Agent 用。

看（随时可用）
  xianyu status                       服务、账号、连接是否正常
  xianyu items [--history]            闲鱼上正在售的商品；--history 看本地存过的所有旧商品
  xianyu orders [--pending]           订单；--pending 只看待发货
  xianyu chats                        会话列表
  xianyu messages <会话ID>             一个会话的聊天记录
  xianyu cards / rules                发货内容 / 发货规则
  xianyu logs                         最近的发货记录和上架记录

做（先不带 --yes 看计划，用户同意后再加 --yes 执行）
  xianyu publish --title T --desc-file F --price P --image A.png [--image B.png]
  xianyu price <商品ID> <新价格>
  xianyu send <会话ID> <买家ID> <内容>
  xianyu deliver <订单ID>
  xianyu card-add <名称> <内容文件>
  xianyu rule-add <关键词> <发货内容ID> [--paid 金额]   新规则默认停用；--paid 只在实付正好等于它时发货
  xianyu rule-on <规则ID> / rule-off <规则ID>
  xianyu login                        打开扫码窗口，返回二维码图片；再用 status 看结果

多个账号时加 --account <账号ID>。输出都是 JSON。
退出码：0 成功；1 失败；2 服务连不上；3 后台拒绝访问；4 只是计划，还没执行。
"""
import argparse, base64, json, mimetypes, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xianyu_api as api

ROOT = Path(__file__).resolve().parents[2]
PUBLISH_GAP = 300  # 两次上架至少隔 5 分钟，和 listing-pipeline/pacing.py 一致


def out(data, code=0):
    print(json.dumps(data, ensure_ascii=False, indent=2))
    sys.exit(code)


def call(a, method, path, body=None):
    status, data = api.request(a, method, path, body)
    if status == 401:
        out({"ok": False, "error": "后台拒绝访问：xianyu 命令要在闲鱼软件所在的这台机器上运行"}, 3)
    if status >= 400 or (isinstance(data, dict) and data.get("success") is False):
        msg = data.get("detail") or data.get("message") if isinstance(data, dict) else data
        out({"ok": False, "error": msg or f"HTTP {status}"}, 1)
    return data


def pick(rows, *keys):
    return [{k: r.get(k) for k in keys if r.get(k) not in (None, "")} for r in rows]


def account(a):
    if a.account:
        return a.account
    ids = call(a, "GET", "/cookies")
    if len(ids) != 1:
        out({"ok": False, "error": "请用 --account 指定账号", "accounts": ids}, 1)
    return ids[0]


def confirm(a, plan):
    if not a.yes:
        out({"ok": None, "executed": False, "plan": plan, "next": "给用户看过并同意后，原命令加 --yes 再执行"}, 4)


def rule_set(a, enabled):
    rule = next((r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id), None)
    if not rule:
        out({"ok": False, "error": "没有这条规则"}, 1)
    confirm(a, {"规则": rule["keyword"], "改为": "启用" if enabled else "停用"})
    # 接口没传的字段会被改回默认值（启用、数量 1），所以整条带上
    body = {k: rule.get(k) for k in ("keyword", "card_id", "delivery_count", "description")}
    call(a, "PUT", f"/delivery-rules/{a.id}", {**body, "enabled": enabled})
    now = next(r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id)
    out({"ok": bool(now["enabled"]) == enabled, "rule": pick([now], "id", "keyword", "enabled")[0]})


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--account")
    common.add_argument("--yes", action="store_true")
    common.add_argument("--limit", type=int, default=30)
    common.set_defaults(base_url=None, timeout=120)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="命令")
    c = {n: sub.add_parser(n, parents=[common]) for n in (
        "status items orders chats messages cards rules logs publish price send deliver "
        "card-add rule-add rule-on rule-off login").split()}
    c["items"].add_argument("--history", action="store_true")
    c["orders"].add_argument("--pending", action="store_true")
    c["messages"].add_argument("chat")
    for f in ("--title", "--desc-file", "--price"):
        c["publish"].add_argument(f, required=True)
    c["publish"].add_argument("--image", action="append", required=True)
    c["publish"].add_argument("--category")
    c["price"].add_argument("item"); c["price"].add_argument("price", type=float)
    c["send"].add_argument("chat"); c["send"].add_argument("buyer"); c["send"].add_argument("text")
    c["deliver"].add_argument("order")
    c["card-add"].add_argument("name"); c["card-add"].add_argument("file")
    c["rule-add"].add_argument("keyword"); c["rule-add"].add_argument("card", type=int)
    c["rule-add"].add_argument("--paid", type=float)
    c["rule-on"].add_argument("id", type=int); c["rule-off"].add_argument("id", type=int)
    a = p.parse_args()

    if a.cmd == "status":
        call(a, "GET", "/health")
        rows = []
        for cid in [a.account] if a.account else call(a, "GET", "/cookies"):
            r = call(a, "GET", f"/cookies/{cid}/runtime-status")
            r = r.get("runtime_status") or r.get("data") or r
            rows.append({"account": cid, **{k: v for k, v in r.items() if k in (
                "running", "connection_state", "session_ready", "message_stream_status", "token_refresh_status",
                "session_keepalive_status", "session_keepalive_at_display", "last_message_received_at_display",
                "chat_verification_required", "token_recovery_hold_until")}})
        out({"ok": True, "accounts": rows})

    if a.cmd == "items":
        cid = account(a)
        if not a.history:
            items = call(a, "POST", "/items/get-all-from-account", {"cookie_id": cid, "sync_details": False})["items"]
            out({"ok": True, "on_sale": len(items), "items": items})
        out({"ok": True, "note": "本地历史记录，不代表还在售", "items": pick(call(a, "GET", f"/items/cookie/{cid}")["items"],
                                       "item_id", "item_title", "item_price", "updated_at")})

    if a.cmd == "orders":
        rows = [o for o in call(a, "GET", "/api/orders")["data"]
                if (not a.account or o["cookie_id"] == a.account)
                and (not a.pending or o.get("order_status") == "pending_ship")]
        out({"ok": True, "total": len(rows), "orders": pick(rows[:a.limit], "order_id", "cookie_id", "item_id",
             "order_status", "amount", "created_at", "fulfillment", "pending_confirm_error")})

    if a.cmd == "chats":
        q = urlencode({"cookie_id": account(a), "limit": a.limit, "enrich": "false"})
        out({"ok": True, "result": call(a, "GET", f"/api/chat/sessions?{q}")})

    if a.cmd == "messages":
        q = urlencode({"cookie_id": account(a), "chat_id": a.chat, "limit": a.limit})
        out({"ok": True, "result": call(a, "GET", f"/api/chat/messages?{q}")})

    if a.cmd == "cards":
        out({"ok": True, "cards": pick(call(a, "GET", "/cards"), "id", "name", "type", "enabled", "text_content")})

    if a.cmd == "rules":
        out({"ok": True, "rules": pick(call(a, "GET", "/delivery-rules"),
                                       "id", "keyword", "card_id", "card_name", "description", "enabled", "delivery_times")})

    if a.cmd == "logs":
        out({"ok": True, "deliveries": call(a, "GET", f"/delivery-logs/recent?limit={a.limit}"),
             "publishes": pick(call(a, "GET", f"/publish-logs?page_size={a.limit}").get("list") or [],
                               "id", "account_id", "title", "price", "status", "item_id", "error_message", "created_at")})

    if a.cmd == "publish":
        cid, price = account(a), float(a.price)
        desc = Path(a.desc_file).read_text(encoding="utf-8").strip()
        images = [Path(i) for i in a.image]
        missing = [str(i) for i in images if not i.is_file()]
        if missing or price <= 0:
            out({"ok": False, "error": "图片不存在或价格不对", "images": missing}, 1)
        confirm(a, {"账号": cid, "标题": a.title, "价格": price, "描述": desc, "图片": [str(i) for i in images]})
        stamp = Path.home() / ".config" / "xianyu-skill" / "last_publish"
        wait = PUBLISH_GAP - (time.time() - stamp.stat().st_mtime) if stamp.exists() else 0
        if wait > 0:
            out({"ok": False, "error": f"离上次上架太近，{int(wait) + 1} 秒后再试"}, 1)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        out({"ok": True, "result": call(a, "POST", "/product-publish", {
            "account_id": cid, "title": a.title, "description": desc, "price": price, "category": a.category,
            "images": [{"filename": i.name, "content_type": mimetypes.guess_type(i.name)[0] or "image/png",
                        "base64": base64.b64encode(i.read_bytes()).decode()} for i in images]})})

    if a.cmd == "price":
        cid = account(a)
        confirm(a, {"账号": cid, "商品": a.item, "新价格": a.price})
        out({"ok": True, "result": call(a, "POST", f"/items/{cid}/{a.item}/price", {"price": a.price})})

    if a.cmd == "send":
        cid = account(a)
        confirm(a, {"账号": cid, "会话": a.chat, "买家": a.buyer, "内容": a.text})
        out({"ok": True, "result": call(a, "POST", "/api/chat/send", {
            "cookie_id": cid, "chat_id": a.chat, "to_user_id": a.buyer, "message": a.text})})

    if a.cmd == "deliver":
        confirm(a, {"给这个订单发货": a.order})
        out({"ok": True, "result": call(a, "POST", f"/api/orders/{a.order}/deliver")})

    if a.cmd == "card-add":
        text = Path(a.file).read_text(encoding="utf-8").strip()
        confirm(a, {"发货内容名称": a.name, "内容": text})
        out({"ok": True, "result": call(a, "POST", "/cards", {"name": a.name, "type": "text", "text_content": text})})

    if a.cmd == "rule-add":
        note = f"实付={a.paid:.2f}" if a.paid else None
        confirm(a, {"关键词": a.keyword, "发货内容ID": a.card, "条件": note or "不看金额", "状态": "停用，核对后用 rule-on 启用"})
        out({"ok": True, "result": call(a, "POST", "/delivery-rules", {
            "keyword": a.keyword, "card_id": a.card, "enabled": False, "description": note})})

    if a.cmd in ("rule-on", "rule-off"):
        rule_set(a, a.cmd == "rule-on")

    if a.cmd == "login":
        cid = account(a)
        confirm(a, {"账号": cid, "动作": "打开扫码窗口，登录成功后自动重启软件"})
        shot = ROOT / "browser_data" / f"login_{cid}.png"
        shot.unlink(missing_ok=True)
        log = open(ROOT / "browser_data" / f"login_{cid}.log", "w")
        subprocess.Popen(["/bin/sh", "-c", '"$0" tools/real_browser_login.py "$1" && launchctl kickstart -k "gui/$(id -u)/com.cober.xianyu-autoreply"',
                          sys.executable, cid], cwd=ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            time.sleep(1)
            if shot.exists():
                time.sleep(3)
                out({"ok": True, "qr_image": str(shot), "next": "把二维码图片发给用户扫，约 9 分钟内有效；扫完等 1 分钟再跑 xianyu status"})
        out({"ok": False, "error": "没拿到二维码。如果账号本来就在线，不用扫；否则看日志", "log": log.name}, 1)


if __name__ == "__main__":
    main()
