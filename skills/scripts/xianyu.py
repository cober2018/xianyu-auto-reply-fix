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
  xianyu history [--account A] [--item 商品] [--order 订单] [--since 日期] [--until 日期]   操作记录
  xianyu buyer <订单ID>                买家固定短码和报单信息，不含昵称和真实编号

做（先不带 --yes 看计划，用户同意后再加 --yes 执行；都要写 --account 和 --by 谁在操作，都会留操作记录）
  xianyu publish --file 商品.json       上架。不带 --yes 会真的走到提交前一步：传图、拼内容、核对，只是不提交
  xianyu edit <商品ID> --file 商品.json  改在售商品：图文、规格、价格、库存整套换成文件里的
  xianyu price <商品ID> <新价格>
  xianyu send <会话ID> <买家ID> <内容>
  xianyu send-order <订单ID> --purpose 用途 [--private] [--resend 原因]
                                      把标准输入的文字发进这笔订单的聊天；同一用途只发一次。发 Key 必须 --private
  xianyu deliver <订单ID>
  xianyu card-add <名称> <内容文件>
  xianyu rule-add <关键词> <发货内容ID> [--paid 金额] [--item 商品]
                                      新规则默认停用；--paid 只在实付正好等于它时发货；--item 只管这一件商品
  xianyu rule-on <规则ID> / rule-off <规则ID>
  xianyu rule-bind <规则ID> <商品ID>    让规则只管这一件商品，不再按标题匹配
  xianyu login                        打开扫码窗口，返回二维码图片；再用 status 看结果

商品.json：{"text": "正文.txt（第一行是标题）", "images": ["1.png"], "specs": [["规格名", "价格", 库存]], "category": "电子资料"}
只有一个价格时 specs 换成 "price" 和 "stock"。文件路径相对 商品.json。
输出都是 JSON。
退出码：0 成功；1 失败；2 服务连不上；3 后台拒绝访问；4 只是计划，还没执行；5 不确定做没做成，先核对，不要重做；6 以前做过，这次没做。
"""
import argparse, base64, fcntl, hashlib, hmac, json, mimetypes, os, secrets, subprocess, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xianyu_api as api

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path.home() / ".config" / "xianyu-skill"
PAGE_GAP = 15  # 同一个账号两次上架或改商品至少隔几分钟
PAGE_ACTIONS = ("上架", "改商品", "改价")
UNFINISHED = ("进行中", "中断，待核对", "不确定")
OP = {}  # 正在进行的改动，结束时补上「结果」


def finish(result, reason=None, **fields):
    if OP:
        body = {**OP, **fields, "result": result, "reason": reason}
        OP.clear()
        try:
            saved = api.request(ARGS, "POST", "/op-logs", body)[0] < 400
        except SystemExit:
            saved = False
        if not saved:
            print("操作记录没有写进去，请把这次结果告诉用户", file=sys.stderr)


def out(data, code=0):
    if OP:
        finish({0: "成功", 5: "不确定"}.get(code, "失败"), data.get("error"))
    print(json.dumps(data, ensure_ascii=False, indent=2))
    sys.exit(code)


def call(a, method, path, body=None):
    try:
        status, data = api.request(a, method, path, body)
    except SystemExit:  # 发出去以后断了，不知道做没做成
        if OP:
            out({"ok": None, "error": "请求中断，不确定做没做成，先核对，不要重做"}, 5)
        raise
    if status >= 500 and OP and not path.startswith("/op-logs"):
        out({"ok": None, "error": f"软件返回 {status}，不确定做没做成，先核对，不要重做"}, 5)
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


def history(a, **query):
    return call(a, "GET", "/op-logs?" + urlencode({k: v for k, v in query.items() if v}))["list"]


def lock(name):
    """同一件事同一时间只能有一个命令在做，进程结束自动放开。"""
    CONFIG.mkdir(parents=True, exist_ok=True)
    handle = open(CONFIG / f"{name}.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        out({"ok": False, "error": "另一个命令正在做同样的事，等它结束"}, 1)
    return handle


def confirm(a, action, plan, item_id=None, order_id=None, before=None, after=None):
    """改动命令的入口：核对必填项，记录；没有 --yes 就到此为止。"""
    if not a.account or not (a.by or "").strip():
        out({"ok": False, "error": "会改东西的命令必须写 --account 账号 和 --by 谁在操作"}, 1)
    if item_id:
        left = [r for r in history(a, item_id=item_id, limit=5) if r["result"] in UNFINISHED]
        if left:
            plan["提醒"] = [f"{r['time']} {r['action']}：{r['result']}，先核对上次做没做成" for r in left]
    body = {"operator": a.by, "action": action, "account_id": a.account, "item_id": item_id, "order_id": order_id,
            "before": before, "after": after}
    if not a.yes:
        call(a, "POST", "/op-logs", {**body, "result": "只试填"})
        out({"ok": None, "executed": False, "plan": plan, "next": "给用户看过并同意后，原命令加 --yes 再执行"}, 4)
    if action in PAGE_ACTIONS:
        a.page_lock = lock("page")
        since = (datetime.now() - timedelta(minutes=PAGE_GAP)).strftime("%Y-%m-%d %H:%M:%S")
        near = [r for r in history(a, account_id=a.account, since=since)
                if r["action"].startswith(PAGE_ACTIONS) and r["result"] != "只试填"]
        if near:
            out({"ok": False, "error": f"这个账号 {near[0]['time']} 刚{near[0]['action']}过，至少隔 {PAGE_GAP} 分钟"}, 1)
    OP.update(body, start_id=call(a, "POST", "/op-logs", {**body, "result": "开始"})["id"])


def order(a, order_id):
    row = next((o for o in call(a, "GET", "/api/orders")["data"] if o["order_id"] == order_id), None)
    if not row or (a.account and row["cookie_id"] != a.account):
        out({"ok": False, "error": "这个账号没有这笔订单"}, 1)
    return row


def plain(value):
    return str(value or "").split("@")[0]


def buyer_code(buyer_id):
    """同一个买家每次一样的短码；盐只存在本机。"""
    path = CONFIG / "buyer_salt"
    if not path.exists():
        CONFIG.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    return "买家-" + hmac.new(path.read_bytes(), plain(buyer_id).encode(), hashlib.sha256).hexdigest()[:8]


def send_order(a):
    text = sys.stdin.read().strip()
    if not 5 <= len(text) <= 2000:
        out({"ok": False, "error": f"文字长度 {len(text)} 不对"}, 1)
    row, action = order(a, a.order), f"发订单消息:{a.purpose}"
    if row["order_status"] not in ("pending_ship", "partial_success", "shipped", "completed"):
        out({"ok": False, "error": f"订单状态是 {row['order_status']}，不发"}, 1)
    chat, buyer = plain(row["sid"]), plain(row["buyer_id"])
    if not chat and buyer:  # 订单没存会话编号：找买家和商品都对上的会话，必须刚好一个
        q = urlencode({"cookie_id": row["cookie_id"], "limit": 200, "enrich": "false"})
        found = {plain(c["chat_id"]) for c in call(a, "GET", f"/api/chat/sessions?{q}")["sessions"]
                 if plain(c.get("buyer_id")) == buyer and str(c.get("item_id")) == str(row["item_id"])}
        chat = found.pop() if len(found) == 1 else ""
    if not chat.isdigit() or not buyer.isdigit():
        out({"ok": False, "error": "没有对上唯一的会话"}, 1)
    a.order_lock = lock(f"order_{a.order}")
    last = next((r["result"] for r in history(a, order_id=a.order) if r["action"] == action and r["result"] != "只试填"), None)
    if last in ("成功", "补录"):
        out({"ok": False, "error": "这笔订单这个用途已经发过，没有再发"}, 6)
    if last in UNFINISHED and not a.resend:
        out({"ok": False, "error": f"上次结果是「{last}」。先看聊天，确实没收到再加 --resend 原因"}, 6)
    note = f"{len(text)} 字" + ("，保密" if a.private else "") + (f"，补发原因：{a.resend}" if a.resend else "")
    confirm(a, action, {"订单": a.order, "买家": buyer_code(buyer), "商品": row["item_id"], "内容": note},
            item_id=row["item_id"], order_id=a.order, after=f"{buyer_code(buyer)}，{note}")
    call(a, "POST", "/api/chat/send", {"cookie_id": row["cookie_id"], "chat_id": chat, "to_user_id": buyer,
                                       "message": text, "private": a.private})
    out({"ok": True, "sent": note})


def load_listing(path):
    """读 商品.json，返回 (接口参数, 给人看的摘要)。"""
    path = Path(path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    text = (path.parent / spec["text"]).read_text(encoding="utf-8").strip()
    images = [(path.parent / i) for i in spec["images"]]
    missing = [str(i) for i in images if not i.is_file()]
    if missing or not images:
        out({"ok": False, "error": "图片不存在", "images": missing}, 1)
    body = {"title": text.split("\n")[0].strip(), "description": text, "delivery_method": "无需邮寄", "exact": True,
            "fixed_category": spec.get("category", "电子资料"),
            "images": [{"filename": i.name, "content_type": mimetypes.guess_type(i.name)[0] or "image/png",
                        "base64": base64.b64encode(i.read_bytes()).decode()} for i in images]}
    if spec.get("specs"):
        body["sku_config"] = {
            "enabled": True,
            "properties": [{"name": "版本", "type": "custom", "support_image": True,
                            "values": [{"value": name} for name, _, _ in spec["specs"]]}],
            "items": [{"values": [name], "price": price, "quantity": stock} for name, price, stock in spec["specs"]]}
        prices = "；".join(f"{name} {price}/{stock}" for name, price, stock in spec["specs"])
    else:
        body.update(price=float(spec["price"]), quantity=int(spec.get("stock", 999)))
        prices = f"价格 {spec['price']}/{body['quantity']}"
    mark = hashlib.sha256(text.encode()).hexdigest()[:8]
    return body, f"{body['title']}；{prices}；图 {len(images)} 张；正文 {len(text)} 字（{mark}）"


def publish(a, item_id=None):
    body, summary = load_listing(a.file)
    body.update(account_id=a.account, item_id=item_id)
    action, plan = "改商品" if item_id else "上架", {"账号": a.account, "内容": summary, "正文": body["description"]}
    if item_id:
        plan["商品"] = item_id
    if not a.yes and a.account and (a.by or "").strip():
        plan["将要提交"] = call(a, "POST", "/product-publish", {**body, "dry_run": True})["payload"]
    confirm(a, action, plan, item_id=item_id, after=summary)
    result = call(a, "POST", "/product-publish", body)
    done = item_id or result.get("published_item_id")
    if not done:
        out({"ok": None, "error": "提交成功但没拿到商品编号，先看在售列表，不要重发"}, 5)
    OP["item_id"] = done
    out({"ok": True, "item_id": done, "next": "过约 5 分钟再打开商品页核对"})


def rule_set(a, enabled):
    rule = next((r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id), None)
    if not rule:
        out({"ok": False, "error": "没有这条规则"}, 1)
    state = {True: "启用", False: "停用"}
    confirm(a, "开关发货规则", {"规则": rule["keyword"], "改为": state[enabled]}, item_id=rule.get("item_id"),
            before=f"规则 {a.id} {state[bool(rule['enabled'])]}", after=f"规则 {a.id} {state[enabled]}")
    # 接口没传的字段会被改回默认值（启用、数量 1），所以整条带上
    body = {k: rule.get(k) for k in ("keyword", "card_id", "delivery_count", "description")}
    call(a, "PUT", f"/delivery-rules/{a.id}", {**body, "enabled": enabled})
    now = next(r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id)
    done = bool(now["enabled"]) == enabled
    out({"ok": done, "rule": pick([now], "id", "keyword", "enabled")[0], **({} if done else {"error": "规则状态没有变"})}, not done)


def rule_bind(a):
    rule = next((r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id), None)
    items = call(a, "POST", "/items/get-all-from-account", {"cookie_id": a.account, "sync_details": False})["items"] if a.account else []
    item = next((i for i in items if str(i["id"]) == a.item), None)
    if not rule or not item:
        out({"ok": False, "error": "没有这条规则，或这件商品不在这个账号的在售列表里"}, 1)
    confirm(a, "规则绑定商品", {"规则": rule["keyword"], "商品": f"{a.item} {item['title']}"}, item_id=a.item,
            before=f"规则 {a.id} 绑定 {rule.get('item_id') or '无，按标题匹配'}", after=f"规则 {a.id} 绑定 {a.item}")
    body = {k: rule.get(k) for k in ("keyword", "card_id", "delivery_count", "description", "enabled")}
    call(a, "PUT", f"/delivery-rules/{a.id}", {**body, "account_id": a.account, "item_id": a.item})
    now = next(r for r in call(a, "GET", "/delivery-rules") if r["id"] == a.id)
    done = (now.get("account_id"), now.get("item_id"), now["enabled"]) == (a.account, a.item, rule["enabled"])
    out({"ok": done, "rule": pick([now], "id", "keyword", "item_id", "enabled")[0], **({} if done else {"error": "没有绑上"})}, not done)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--account")
    common.add_argument("--yes", action="store_true")
    common.add_argument("--by", help="谁在操作，写进操作记录")
    common.add_argument("--limit", type=int, default=30)
    common.set_defaults(base_url=None, timeout=120)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="命令")
    c = {n: sub.add_parser(n, parents=[common]) for n in (
        "status items orders chats messages cards rules logs publish price send deliver "
        "card-add rule-add rule-on rule-off login history buyer send-order edit rule-bind").split()}
    c["items"].add_argument("--history", action="store_true")
    c["orders"].add_argument("--pending", action="store_true")
    c["messages"].add_argument("chat")
    c["edit"].add_argument("item")
    for n in ("publish", "edit"):
        c[n].add_argument("--file", required=True)
    c["price"].add_argument("item"); c["price"].add_argument("price", type=float)
    c["send"].add_argument("chat"); c["send"].add_argument("buyer"); c["send"].add_argument("text")
    c["deliver"].add_argument("order")
    c["card-add"].add_argument("name"); c["card-add"].add_argument("file")
    c["rule-add"].add_argument("keyword"); c["rule-add"].add_argument("card", type=int)
    c["rule-add"].add_argument("--paid", type=float); c["rule-add"].add_argument("--item")
    for f in ("--item", "--order", "--since", "--until"):
        c["history"].add_argument(f)
    c["buyer"].add_argument("order"); c["send-order"].add_argument("order")
    c["send-order"].add_argument("--purpose", required=True); c["send-order"].add_argument("--resend")
    c["send-order"].add_argument("--private", action="store_true")
    c["rule-bind"].add_argument("id", type=int); c["rule-bind"].add_argument("item")
    c["rule-on"].add_argument("id", type=int); c["rule-off"].add_argument("id", type=int)
    a = p.parse_args()
    global ARGS
    ARGS = a

    if a.cmd == "history":
        rows = history(a, account_id=a.account, item_id=a.item, order_id=a.order, since=a.since, until=a.until, limit=a.limit)
        out({"ok": True, "total": len(rows), "history": [{k: v for k, v in r.items() if v} for r in rows]})

    if a.cmd == "buyer":
        row = order(a, a.order)
        paid = row.get("platform_paid_at")
        out({"ok": True, "buyer": buyer_code(row["buyer_id"]), **pick([row], "item_id", "spec_value", "amount", "order_status")[0],
             "paid_at": str(datetime.fromisoformat(paid) + timedelta(hours=8)) if paid else None})

    if a.cmd == "send-order":
        send_order(a)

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
                                       "id", "keyword", "account_id", "item_id", "card_id", "card_name", "description", "enabled", "delivery_times")})

    if a.cmd == "logs":
        out({"ok": True, "deliveries": call(a, "GET", f"/delivery-logs/recent?limit={a.limit}"),
             "publishes": pick(call(a, "GET", f"/publish-logs?page_size={a.limit}").get("list") or [],
                               "id", "account_id", "title", "price", "status", "item_id", "error_message", "created_at")})

    if a.cmd in ("publish", "edit"):
        publish(a, getattr(a, "item", None))

    if a.cmd == "price":
        cid = account(a)
        confirm(a, "改价", {"账号": cid, "商品": a.item, "新价格": a.price}, item_id=a.item, after=f"价格 {a.price}")
        out({"ok": True, "result": call(a, "POST", f"/items/{cid}/{a.item}/price", {"price": a.price})})

    if a.cmd == "send":
        cid = account(a)
        confirm(a, "发聊天", {"账号": cid, "会话": a.chat, "买家": a.buyer, "内容": a.text},
                after=f"{buyer_code(a.buyer)}，{len(a.text)} 字")
        out({"ok": True, "result": call(a, "POST", "/api/chat/send", {
            "cookie_id": cid, "chat_id": a.chat, "to_user_id": a.buyer, "message": a.text})})

    if a.cmd == "deliver":
        row = order(a, a.order)
        confirm(a, "发货", {"给这个订单发货": a.order}, item_id=row["item_id"], order_id=a.order)
        out({"ok": True, "result": call(a, "POST", f"/api/orders/{a.order}/deliver")})

    if a.cmd == "card-add":
        text = Path(a.file).read_text(encoding="utf-8").strip()
        confirm(a, "加发货内容", {"发货内容名称": a.name, "内容": text}, after=f"{a.name}，{len(text)} 字")
        out({"ok": True, "result": call(a, "POST", "/cards", {"name": a.name, "type": "text", "text_content": text})})

    if a.cmd == "rule-add":
        note = f"实付={a.paid:.2f}" if a.paid else None
        confirm(a, "加发货规则", {"关键词": a.keyword, "发货内容ID": a.card, "条件": note or "不看金额",
                                "范围": f"只管商品 {a.item}" if a.item else "按标题匹配", "状态": "停用，核对后用 rule-on 启用"},
                item_id=a.item, after=f"{a.keyword} → 发货内容 {a.card}，{note or '不看金额'}，停用")
        out({"ok": True, "result": call(a, "POST", "/delivery-rules", {
            "keyword": a.keyword, "card_id": a.card, "enabled": False, "description": note,
            **({"account_id": a.account, "item_id": a.item} if a.item else {})})})

    if a.cmd in ("rule-on", "rule-off"):
        rule_set(a, a.cmd == "rule-on")

    if a.cmd == "rule-bind":
        rule_bind(a)

    if a.cmd == "login":
        cid = account(a)
        confirm(a, "扫码登录", {"账号": cid, "动作": "打开扫码窗口，登录成功后自动重启软件"})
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
