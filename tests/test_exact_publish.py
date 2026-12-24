"""上架：图片走 Chrome、类目固定、文案不改、提交前核对。"""
import asyncio
import base64
import copy
import io
import json

import aiohttp
import pytest
from PIL import Image

from utils import real_chrome
from utils.item_publisher import ItemPublisher

SPECS = {"enabled": True, "properties": [{"name": "版本", "type": "custom", "values": [{"value": "样本"}, {"value": "全套"}]}],
         "items": [{"values": ["样本"], "price": 0.01, "quantity": 999}, {"values": ["全套"], "price": 39.9, "quantity": 5}]}


POI = {"poi": "示例地点", "poiId": "P1", "latitude": "30.1", "longitude": "120.2", "city": "示例", "prov": "示例", "area": "示例区", "divisionId": 1}


CATEGORIES = [{"catName": "别的", "channelCatName": "别的", "channelCat1Name": "书", "channelCatId": "1", "isClicked": "1"},
              {"catName": "笔记-电子资料", "channelCatName": "电子资料", "channelCat1Name": "笔记", "channelCatId": "2"},
              {"catName": "音像和电子资料-电子资料", "channelCatName": "电子资料", "channelCat1Name": "音像和电子资料", "channelCatId": "3"}]


def png():
    out = io.BytesIO()
    Image.new("RGB", (40, 40)).save(out, "PNG")
    return {"base64": base64.b64encode(out.getvalue()).decode(), "filename": "a.png"}


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.setattr(real_chrome, "_ROOT", str(tmp_path))
    (tmp_path / "browser_data" / "login_a1").mkdir(parents=True)
    calls = []

    async def upload(account, unb, content, filename):
        calls.append(("upload", account))
        return json.dumps({"object": {"url": "https://img.example/a.jpg", "pix": "40x40"}})

    async def post(self, api_name, payload, **kwargs):
        calls.append((api_name, payload))
        if "recommend" in api_name:  # 推荐的是别的类目，要用的排在后面，还有一个同名的旧类目
            return {"ret": ["SUCCESS::ok"], "data": {"categoryPredictResult": {}, "cardList": [
                {"cardData": {"propertyName": "分类", "valuesList": copy.deepcopy(CATEGORIES)}}]}}
        if "poi" in api_name:
            return {"ret": ["SUCCESS::ok"], "data": {"selectedPoi": POI}}
        return {"ret": ["SUCCESS::ok"], "data": {"supportSkuOrInventory": True, "itemId": "1"}}

    monkeypatch.setattr(real_chrome, "upload_image", upload)
    monkeypatch.setattr(ItemPublisher, "_post_mtop", post)

    def go(**kwargs):
        args = dict(title="直通标题", description="直通标题\n第二行", images=[png(), png()], current_price=None,
                    original_price=None, delivery_choice="无需邮寄", post_price=None, can_self_pickup=False,
                    sku_config=SPECS, fixed_category="电子资料", exact=True)

        async def main():
            async with ItemPublisher("unb=1; _m_h5_tk=t_1", "a1") as p:
                return await p.publish_item(**{**args, **kwargs})
        asyncio.run(main())
        return calls
    go.calls = calls
    return go


def submitted(calls):
    return [p for name, p in calls if name.endswith("idleitem.publish")]


def test_everything_given_is_submitted_unchanged(run):
    calls = run()
    [sent] = submitted(calls)
    assert [c for c in calls if c[0] == "upload"] == [("upload", "a1")] * 2
    whole = "直通标题\n第二行"
    assert sent["itemTextDTO"] == {"title": whole, "desc": whole, "titleDescSeparate": False}
    assert [i["major"] for i in sent["imageInfoDOList"]] == [True, False] and "itemId" not in sent
    assert sent["itemAddrDTO"] == {"poiName": "示例地点", "poiId": "P1", "gps": "30.1,120.2", "city": "示例市", "prov": "示例省",
                                   "area": "示例区", "divisionId": 1}
    assert sent["quantity"] == "1" and sent["itemLabelExtList"][0]["tbCatId"] is None
    assert sent["itemProperties"][0]["propertyValues"] == [{"propertyValue": "样本"}, {"propertyValue": "全套"}, {}]
    assert [(p["enable"], p["serviceCode"]) for p in sent["userRightsProtocols"]] == [
        (False, "FAST_DELIVERY_48_HOUR"), (False, "FAST_DELIVERY_24_HOUR"), (False, "NONCONFORMITY_FREE_REFUND")]
    assert sent["itemCatDTO"]["channelCatId"] == "3" and sent["itemLabelExtList"][0]["channelCateId"] == "3"
    assert sent["itemCatDTO"]["catName"] == "电子资料" and sent["itemLabelExtList"][0]["text"] == "电子资料"
    assert [(s["priceInCent"], s["quantity"]) for s in sent["itemSkuList"]] == [("1", 999), ("3990", 5)]


def test_mismatch_is_never_submitted(run, monkeypatch):
    build = ItemPublisher._build_publish_payload

    def changed(self, **kwargs):
        payload = build(self, **kwargs)
        payload["itemSkuList"][1]["priceInCent"] = "399"
        return payload
    monkeypatch.setattr(ItemPublisher, "_build_publish_payload", changed)
    with pytest.raises(ValueError, match="价格"):
        run()
    assert submitted(run.calls) == []


def test_retired_category_is_never_submitted(run, monkeypatch):
    monkeypatch.setitem(CATEGORIES[2], "channelCatName", "已改名")
    with pytest.raises(ValueError, match="当前返回的类目里没有"):
        run()
    assert submitted(run.calls) == []


def test_no_location_is_never_submitted(run, monkeypatch):
    monkeypatch.setitem(POI, "poiId", "")
    with pytest.raises(ValueError, match="所在地"):
        run()
    assert submitted(run.calls) == []


def test_old_way_still_replaces_words_and_needs_a_category(run):
    with pytest.raises(ValueError, match="类目不完整"):
        run(exact=False, fixed_category=None)
    calls = run(exact=False)
    assert submitted(calls)[0]["itemTextDTO"]["title"] == "系统进阶标题"


def test_unknown_fixed_category_is_refused(run):
    with pytest.raises(ValueError, match="固定类目"):
        run(fixed_category="不存在")


def test_upload_stops_on_verification(monkeypatch):
    async def in_page(*args):
        return "<html>punish</html>", []
    monkeypatch.setattr(real_chrome, "_in_page", in_page)
    monkeypatch.setattr(real_chrome, "_paused_until", {})
    with pytest.raises(aiohttp.ClientConnectionError, match="验证"):
        asyncio.run(real_chrome.upload_image("a1", "1", b"x", "a.jpg"))
    with pytest.raises(aiohttp.ClientConnectionError):
        real_chrome._check_paused("a1")


def test_editing_sends_the_same_content_with_the_item_id(run):
    calls = run(item_id="100")
    assert submitted(calls) == []
    [sent] = [p for name, p in calls if name.endswith("idleitem.edit")]
    assert sent["itemId"] == "100" and len(sent["itemSkuList"]) == 2


def test_first_line_must_be_the_title(run):
    with pytest.raises(ValueError, match="第一行"):
        run(title="别的标题")
    assert submitted(run.calls) == []


def test_dry_run_stops_right_before_submitting(run):
    calls = run(dry_run=True)
    assert [c[0] for c in calls].count("upload") == 2
    assert not [name for name, _ in calls if "idleitem.publish" in name or "idleitem.edit" in name]


def test_after_publish_only_the_list_is_read(monkeypatch):
    import reply_server
    import XianyuAutoAsync
    asked = []

    class Live:
        def __init__(self, *args, **kwargs):
            pass

        async def get_item_list_info(self, sync_item_details, **kwargs):
            asked.append(sync_item_details)
            return {"success": True}

        async def get_all_items(self, sync_item_details, **kwargs):
            asked.append(sync_item_details)
            return {"success": True}

        async def close_session(self):
            pass

    monkeypatch.setattr(XianyuAutoAsync, "XianyuLive", Live)
    monkeypatch.setattr(reply_server.db_manager, "get_item_info", lambda *args: None)
    asyncio.run(reply_server._sync_items_after_publish("a1", "unb=1", "9"))
    assert asked == [False, False]


def test_product_details_are_read_one_by_one_with_a_gap(monkeypatch):
    import XianyuAutoAsync as xa
    x = xa.XianyuLive.__new__(xa.XianyuLive)
    steps = []

    async def fetch(item_id, force_refresh=False):
        steps.append(item_id)
        return "详情"

    async def save(item_id, text):
        return True

    async def sleep(seconds):
        steps.append(seconds)

    x.fetch_item_detail_from_api, x.save_item_detail_only = fetch, save
    monkeypatch.setattr(xa.asyncio, "sleep", sleep)
    items = [{"item_id": i, "item_title": i} for i in "甲乙"]
    assert asyncio.run(x._fetch_item_details(items)) == 2
    assert steps == ["甲", 8, "乙", 8]
