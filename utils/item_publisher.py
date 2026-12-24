import base64
import copy
import io
import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from PIL import Image
from loguru import logger

from utils import real_chrome
from utils.xianyu_utils import generate_sign, trans_cookies, get_consistent_browser_identity
from utils.product_sku import build_sku_payload_fields, normalize_sku_config


DEFAULT_PUBLISH_QUANTITY = 999
PUBLISH_QUANTITY_MAX = 9999
PREFERRED_CATEGORY_IDS = ("50023914",)
# 可以指定的固定类目，编号取自网页发布页
# 名称 -> 闲鱼类目的第一级。编号不写死：闲鱼会废弃旧编号，每次都从它当前返回的类目里找
FIXED_CATEGORIES = {"电子资料": "音像和电子资料"}
PUBLISH_SENSITIVE_REPLACEMENTS = (("直通", "系统进阶"),)


def sanitize_publish_text(text: str) -> str:
    result = str(text or "")
    for source, target in PUBLISH_SENSITIVE_REPLACEMENTS:
        result = result.replace(source, target)
    return result


def normalize_publish_quantity(value: Any = None, default: int = DEFAULT_PUBLISH_QUANTITY) -> int:
    if value is None or (isinstance(value, str) and not str(value).strip()):
        quantity = int(default)
    else:
        try:
            if isinstance(value, bool):
                raise ValueError
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            quantity = int(value) if isinstance(value, int) else int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("库存必须是正整数") from None
    if isinstance(quantity, bool) or quantity <= 0 or quantity > PUBLISH_QUANTITY_MAX:
        raise ValueError(f"库存必须是 1 到 {PUBLISH_QUANTITY_MAX} 的整数")
    return quantity


class ItemPublisher:
    """闲鱼商品发布服务。"""

    APP_KEY = "34839810"
    BASE_REFERER = "https://www.goofish.com/"
    BASE_ORIGIN = "https://www.goofish.com"
    # 发布请求的浏览器身份:平台/版本跟随本机真实浏览器,与登录态浏览器指纹一致
    _BROWSER_IDENTITY = get_consistent_browser_identity()
    USER_AGENT = _BROWSER_IDENTITY['user_agent']
    SEC_CH_UA = _BROWSER_IDENTITY['sec_ch_ua']
    SEC_CH_UA_PLATFORM = _BROWSER_IDENTITY['sec_ch_ua_platform']
    ALLOWED_DELIVERY_CHOICES = {"包邮", "按距离计费", "一口价", "无需邮寄"}
    CATEGORY_PATH_ERROR_CODE = "FAIL_BIZ_CHANNEL_CAT_ID_PATH_QUERY_ERROR"

    def __init__(self, cookies_str: str, cookie_id: str = "", proxy_config: Optional[Dict[str, Any]] = None):
        cleaned_cookies = str(cookies_str or "").strip()
        if not cleaned_cookies:
            raise ValueError("Cookie 为空，无法发布商品")

        self.cookie_id = str(cookie_id or "unknown").strip() or "unknown"
        self.cookies = trans_cookies(cleaned_cookies)
        self.cookies_str = self._serialize_cookies(self.cookies)
        self.proxy_config = self._normalize_proxy_config(proxy_config)
        self._http_proxy_url: Optional[str] = None
        self._http_proxy_auth: Optional[aiohttp.BasicAuth] = None
        self.session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self):
        await self.create_session()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close_session()

    async def create_session(self):
        if self.session:
            return

        connector: Optional[aiohttp.BaseConnector] = None
        proxy_url = self._get_proxy_url()
        proxy_type = self.proxy_config.get("proxy_type", "none")
        if proxy_url:
            proxy_host = self.proxy_config.get("proxy_host", "")
            proxy_port = self.proxy_config.get("proxy_port", 0)
            logger.info(f"【{self.cookie_id}】商品发布使用账号代理: {proxy_type}://{proxy_host}:{proxy_port}")

            if proxy_type == "socks5":
                try:
                    from aiohttp_socks import ProxyConnector, ProxyType
                except ImportError as exc:
                    raise RuntimeError("SOCKS5 代理需要安装 aiohttp-socks，请先执行 pip install aiohttp-socks") from exc

                connector = ProxyConnector(
                    proxy_type=ProxyType.SOCKS5,
                    host=proxy_host,
                    port=proxy_port,
                    username=self.proxy_config.get("proxy_user") or None,
                    password=self.proxy_config.get("proxy_pass") or None,
                    rdns=True,
                )
            elif proxy_type in {"http", "https"}:
                self._http_proxy_url = proxy_url
                proxy_user = self.proxy_config.get("proxy_user") or ""
                if proxy_user:
                    self._http_proxy_auth = aiohttp.BasicAuth(
                        proxy_user,
                        self.proxy_config.get("proxy_pass") or "",
                        encoding="utf-8",
                    )
        elif proxy_type != "none":
            raise RuntimeError(f"账号代理配置不完整，商品发布不会直连: type={proxy_type}")

        session_kwargs: Dict[str, Any] = {}
        if connector is not None:
            session_kwargs["connector"] = connector

        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=40),
            headers={
                "User-Agent": self.USER_AGENT,
                "Accept-Language": "en,zh-CN;q=0.9,zh;q=0.8,zh-TW;q=0.7,ja;q=0.6",
            },
            **session_kwargs,
        )

    async def close_session(self):
        if self.session:
            await self.session.close()
            self.session = None
        self._http_proxy_url = None
        self._http_proxy_auth = None

    @staticmethod
    def _normalize_proxy_config(proxy_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(proxy_config, dict):
            proxy_config = {}

        proxy_type = str(proxy_config.get("proxy_type") or "none").strip().lower()
        if proxy_type in {"", "none"}:
            proxy_type = "none"
        elif proxy_type not in {"http", "https", "socks5"}:
            raise ValueError(f"不支持的代理类型: {proxy_type}")

        try:
            proxy_port = int(proxy_config.get("proxy_port") or 0)
        except (TypeError, ValueError):
            proxy_port = 0

        return {
            "proxy_type": proxy_type,
            "proxy_host": str(proxy_config.get("proxy_host") or "").strip(),
            "proxy_port": proxy_port if proxy_port > 0 else 0,
            "proxy_user": str(proxy_config.get("proxy_user") or "").strip(),
            "proxy_pass": str(proxy_config.get("proxy_pass") or ""),
        }

    def _get_proxy_url(self) -> Optional[str]:
        proxy_type = self.proxy_config.get("proxy_type", "none")
        if proxy_type == "none":
            return None

        proxy_host = self.proxy_config.get("proxy_host", "")
        proxy_port = self.proxy_config.get("proxy_port", 0)
        if not proxy_host or not proxy_port:
            return None

        host_for_url = proxy_host
        if ":" in host_for_url and not host_for_url.startswith("["):
            host_for_url = f"[{host_for_url}]"

        return f"{proxy_type}://{host_for_url}:{proxy_port}"

    @staticmethod
    def is_success_response(payload: Dict[str, Any]) -> bool:
        ret_values = payload.get("ret") if isinstance(payload, dict) else None
        if not isinstance(ret_values, list):
            return False
        return any(str(item).startswith("SUCCESS::") for item in ret_values)

    @staticmethod
    def extract_error_message(payload: Dict[str, Any]) -> str:
        if not isinstance(payload, dict):
            return "响应格式异常"

        ret_values = payload.get("ret")
        if isinstance(ret_values, list) and ret_values:
            return str(ret_values[0])

        error_fields = (
            payload.get("message"),
            payload.get("errorMsg"),
            payload.get("msg"),
        )
        for value in error_fields:
            if value:
                return str(value)

        return "请求失败"

    @classmethod
    def is_category_path_error(cls, payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict):
            return False
        ret_values = payload.get("ret") or []
        if not isinstance(ret_values, list):
            ret_values = [ret_values]
        return any(cls.CATEGORY_PATH_ERROR_CODE in str(item) for item in ret_values)

    @classmethod
    def build_category_path_error_message(cls, payload: Dict[str, Any]) -> str:
        raw_message = cls.extract_error_message(payload)
        return (
            "闲鱼渠道类目路径查询失败，通常是自动识别出的商品类目无效或不完整导致。"
            "请尝试修改商品标题、补充更明确的类目提示、更换首图后重试。"
            f"原始错误: {raw_message}"
        )

    @staticmethod
    def _first_present_value(data: Dict[str, Any], *keys: str) -> Any:
        for key in keys:
            value = data.get(key) if isinstance(data, dict) else None
            if value not in (None, ""):
                return value
        return ""

    @classmethod
    def _normalize_category_result(cls, category_result: Dict[str, Any]) -> Dict[str, str]:
        return {
            "catId": str(cls._first_present_value(category_result, "catId", "cat_id") or "").strip(),
            "catName": str(cls._first_present_value(category_result, "catName", "cat_name") or "").strip(),
            "channelCatId": str(cls._first_present_value(category_result, "channelCatId", "channel_cat_id") or "").strip(),
            "tbCatId": str(cls._first_present_value(category_result, "tbCatId", "tb_cat_id") or "").strip(),
        }

    @classmethod
    def _category_candidates_from_card_list(cls, channel_res: Dict[str, Any]) -> List[Dict[str, Any]]:
        """把拆在多张类目卡片里的字段按类目名拼回去。不同类目名之间不串 tbCatId。"""
        data = channel_res.get("data") if isinstance(channel_res, dict) else None
        cards = data.get("cardList") if isinstance(data, dict) else None
        if not isinstance(cards, list):
            return []

        buckets: Dict[str, Dict[str, Any]] = {}
        for card in cards:
            if not isinstance(card, dict):
                continue
            card_data = card.get("cardData") if isinstance(card.get("cardData"), dict) else card
            property_name = str(card_data.get("propertyName") or card.get("propertyName") or "")
            if not any(keyword in property_name for keyword in ("分类", "类目", "品类")):
                continue
            values = card_data.get("valuesList") or card_data.get("valueList") or []
            if isinstance(values, dict):
                values = [values]
            if not isinstance(values, list) or not values:
                if any(card_data.get(key) for key in ("catId", "catName", "channelCatId", "cat_id")):
                    values = [card_data]
                else:
                    continue
            for value in values:
                if not isinstance(value, dict):
                    continue
                name = str(
                    cls._first_present_value(
                        value, "catName", "cat_name", "channelCatName", "channel_cat_name"
                    )
                    or ""
                ).strip()
                if not name:
                    continue
                bucket = buckets.setdefault(
                    name,
                    {
                        "catId": "",
                        "catName": name,
                        "channelCatId": "",
                        "tbCatId": "",
                        "score": 0.0,
                        "clicked": False,
                    },
                )
                cat_id = str(cls._first_present_value(value, "catId", "cat_id") or "").strip()
                channel_cat_id = str(
                    cls._first_present_value(value, "channelCatId", "channel_cat_id") or ""
                ).strip()
                transport = value.get("transportData")
                if isinstance(transport, str):
                    try:
                        transport = json.loads(transport)
                    except json.JSONDecodeError:
                        transport = {}
                if not isinstance(transport, dict):
                    transport = {}
                tb_cat_id = str(
                    cls._first_present_value(value, "tbCatId", "tb_cat_id")
                    or cls._first_present_value(transport, "tbCatId", "tb_cat_id")
                    or ""
                ).strip()
                if cat_id and not bucket["catId"]:
                    bucket["catId"] = cat_id
                if channel_cat_id and not bucket["channelCatId"]:
                    bucket["channelCatId"] = channel_cat_id
                if tb_cat_id and not bucket["tbCatId"] and (not cat_id or not bucket["catId"] or cat_id == bucket["catId"]):
                    bucket["tbCatId"] = tb_cat_id
                raw_score = cls._first_present_value(value, "score", "predictScore", "confidence")
                if raw_score in ("", None):
                    raw_score = cls._first_present_value(card_data, "score", "predictScore")
                try:
                    score = float(raw_score) if raw_score not in ("", None) else 0.0
                except (TypeError, ValueError):
                    score = 0.0
                if score > bucket["score"]:
                    bucket["score"] = score
                if value.get("isClicked") in (True, "true", "1", 1) or value.get("isUserClick") in (True, "true", "1", 1):
                    bucket["clicked"] = True

        def rank(item: Dict[str, Any]):
            preferred = item["catId"] in PREFERRED_CATEGORY_IDS or (
                not item["catId"] and item["channelCatId"] in PREFERRED_CATEGORY_IDS
            )
            completeness = sum(1 for key in ("catId", "catName", "channelCatId", "tbCatId") if item.get(key))
            return (
                1 if preferred else 0,
                completeness,
                item["score"],
                1 if item["clicked"] else 0,
                item["catName"],
            )

        ordered = sorted(buckets.values(), key=rank, reverse=True)
        return [
            {key: item[key] for key in ("catId", "catName", "channelCatId", "tbCatId")}
            for item in ordered
        ]

    @classmethod
    def _extract_category_from_card_list(cls, channel_res: Dict[str, Any]) -> Dict[str, str]:
        candidates = cls._category_candidates_from_card_list(channel_res)
        if not candidates:
            return {}
        best = candidates[0]
        return {
            "catId": str(best.get("catId") or ""),
            "catName": str(best.get("catName") or ""),
            "channelCatId": str(best.get("channelCatId") or ""),
            "tbCatId": str(best.get("tbCatId") or ""),
        }

    @classmethod
    def _validate_category_recommendation(cls, channel_res: Dict[str, Any]) -> Dict[str, str]:
        data = channel_res.get("data") if isinstance(channel_res, dict) else None
        category_result = cls._normalize_category_result(
            data.get("categoryPredictResult", {}) if isinstance(data, dict) else {}
        )
        required_fields = ("catId", "catName", "channelCatId")
        if any(not category_result.get(field) for field in ("catId", "catName", "channelCatId", "tbCatId")):
            chosen: Dict[str, Any] = {}
            for candidate in cls._category_candidates_from_card_list(channel_res):
                if (
                    category_result.get("catName")
                    and candidate.get("catName")
                    and category_result["catName"] != candidate["catName"]
                ):
                    continue
                if (
                    category_result.get("catId")
                    and candidate.get("catId")
                    and category_result["catId"] != candidate["catId"]
                ):
                    continue
                chosen = candidate
                break
            for field in ("catId", "catName", "channelCatId", "tbCatId"):
                if not category_result.get(field) and chosen.get(field):
                    category_result[field] = str(chosen[field])
        missing_fields = [field for field in required_fields if not category_result.get(field)]
        if missing_fields:
            raise ValueError(
                "自动识别类目不完整，缺少字段: "
                f"{', '.join(missing_fields)}。请调整商品标题、首图或填写类目提示后重试。"
            )
        if not category_result.get("tbCatId"):
            logger.info("类目推荐未返回 tbCatId，按渠道类目继续发布")
        return category_result

    @classmethod
    def _build_category_debug(cls, channel_res: Dict[str, Any], category_hint: Optional[str] = None) -> Dict[str, Any]:
        data = channel_res.get("data") if isinstance(channel_res, dict) else None
        data = data if isinstance(data, dict) else {}
        return {
            "category_hint": str(category_hint or "").strip(),
            "categoryPredictResult": data.get("categoryPredictResult") or {},
            "cardList": data.get("cardList") or [],
        }

    @staticmethod
    def _build_recommend_text(title: str, description: str, category_hint: Optional[str] = None) -> Tuple[str, str]:
        clean_title = str(title or "").strip()
        clean_description = str(description or clean_title or "").strip()
        clean_hint = str(category_hint or "").strip()
        if not clean_hint:
            return clean_title, clean_description or clean_title

        recommend_title = clean_title
        if clean_hint not in clean_title:
            recommend_title = f"{clean_hint} {clean_title}".strip()

        hint_line = f"类目提示：{clean_hint}"
        recommend_description = f"{hint_line}\n{clean_description}" if clean_description else hint_line
        return recommend_title[:120], recommend_description[:5000]

    @classmethod
    def extract_published_item_id(cls, payload: Dict[str, Any]) -> Optional[str]:
        data = payload.get("data") if isinstance(payload, dict) else None
        return cls._search_item_id(data)

    @classmethod
    def _search_item_id(cls, node: Any) -> Optional[str]:
        if isinstance(node, dict):
            for key in ("itemId", "item_id", "idleItemId", "idleId"):
                value = node.get(key)
                normalized = cls._normalize_candidate_id(value)
                if normalized:
                    return normalized

            for value in node.values():
                found = cls._search_item_id(value)
                if found:
                    return found

        if isinstance(node, list):
            for item in node:
                found = cls._search_item_id(item)
                if found:
                    return found

        return None

    @staticmethod
    def _normalize_candidate_id(value: Any) -> Optional[str]:
        text = str(value or "").strip()
        if text and text.isdigit() and len(text) >= 6:
            return text
        return None

    async def publish_item(
        self,
        *,
        title: str,
        description: str,
        images: List[Dict[str, Any]],
        current_price: Optional[float],
        original_price: Optional[float],
        delivery_choice: str,
        post_price: Optional[float],
        can_self_pickup: bool,
        category_hint: Optional[str] = None,
        sku_config: Optional[Dict[str, Any]] = None,
        quantity: int = DEFAULT_PUBLISH_QUANTITY,
        fixed_category: Optional[str] = None,
        exact: bool = False,
        item_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """exact：和网页发布页提交的内容一致，文案一字不改，提交前逐项核对，和给定的不一致就不发。
        item_id：改这件在售商品，图文、规格、价格、库存整套换成给定的。
        dry_run：图片照传、内容照拼、照核对，只是不提交，返回将要提交的内容。
        """
        if item_id and not exact:
            raise ValueError("改商品只支持精确模式")
        if fixed_category and fixed_category not in FIXED_CATEGORIES:
            raise ValueError(f"没有这个固定类目: {fixed_category}")
        if delivery_choice not in self.ALLOWED_DELIVERY_CHOICES:
            raise ValueError("不支持的运费方式")

        if delivery_choice == "一口价" and (post_price is None or post_price < 0):
            raise ValueError("运费方式为一口价时，邮费必须大于等于 0")

        normalized_sku_config = normalize_sku_config(sku_config)
        sku_capability = None
        if normalized_sku_config:
            sku_capability = await self.get_publish_capabilities()
            if not self.is_success_response(sku_capability):
                raise RuntimeError(f"获取账号多规格发布能力失败: {self.extract_error_message(sku_capability)}")
            capability_data = sku_capability.get("data") if isinstance(sku_capability, dict) else None
            if not isinstance(capability_data, dict) or capability_data.get("supportSkuOrInventory") is not True:
                raise ValueError("当前闲鱼账号暂未开放网页端多规格或库存发布能力")

        uploaded_images = []
        for image in images:
            uploaded_images.append(await self.prepare_image_for_publish(image))

        uploaded_sku_config = await self.prepare_sku_config_for_publish(normalized_sku_config)

        raw_title = str(title or "").strip()
        raw_desc = str(description or title or "").strip()
        if exact:
            # 网页只有一个文字框：第一行就是标题，整段同时当标题和正文提交
            if raw_desc.split("\n")[0].strip() != raw_title:
                raise ValueError("正文第一行要和标题一样")
            publish_title = publish_desc = raw_desc
        else:
            publish_title = sanitize_publish_text(raw_title)
            publish_desc = sanitize_publish_text(raw_desc)
        if publish_title != raw_title or publish_desc != raw_desc:
            logger.info(f"【{self.cookie_id}】发布文案已替换敏感词")
        publish_quantity = normalize_publish_quantity(quantity)
        if not publish_title:
            raise ValueError("商品标题不能为空")
        if not publish_desc:
            raise ValueError("商品描述不能为空")

        channel_res = await self.get_public_channel(publish_title, publish_desc, uploaded_images, category_hint=category_hint)
        if not self.is_success_response(channel_res):
            raise RuntimeError(f"获取发布类目失败: {self.extract_error_message(channel_res)}")

        if fixed_category:
            category_result = self._use_fixed_category(channel_res, fixed_category)
        else:
            category_result = self._validate_category_recommendation(channel_res)
        category_debug = self._build_category_debug(channel_res, category_hint=category_hint)

        location = await self.get_default_location()

        publish_data = self._build_publish_payload(
            title=publish_title,
            description=publish_desc,
            uploaded_images=uploaded_images,
            channel_res=channel_res,
            location=location,
            current_price=current_price,
            original_price=original_price,
            delivery_choice=delivery_choice,
            post_price=post_price,
            can_self_pickup=can_self_pickup,
            category_result=category_result,
            sku_config=uploaded_sku_config,
            quantity=publish_quantity,
        )

        if exact:
            for index, image in enumerate(publish_data["imageInfoDOList"]):
                image["major"] = index == 0
            self._match_web_payload(publish_data, location, editing=bool(item_id))
            if item_id:
                publish_data["itemId"] = str(item_id)
            self._check_before_submit(publish_data, raw_desc, raw_desc, len(images), current_price,
                                      normalized_sku_config, delivery_choice, fixed_category)

        if dry_run:
            return {"dry_run": True, "payload": {**publish_data, "itemAddrDTO": "账号默认地址"}}

        publish_res = await self._post_mtop(
            api_name="mtop.idle.pc.idleitem.edit" if item_id else "mtop.idle.pc.idleitem.publish",
            version="1.0",
            payload=publish_data,
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.home.sidebar.1.46413da6EPl7v5",
        )

        publish_res["_uploaded_images"] = uploaded_images
        publish_res["_category_debug"] = category_debug
        publish_res["_multi_sku"] = bool(uploaded_sku_config)
        if sku_capability is not None:
            publish_res["_sku_capability"] = {
                "supportSkuOrInventory": bool(
                    isinstance(sku_capability.get("data"), dict)
                    and sku_capability["data"].get("supportSkuOrInventory") is True
                )
            }
        return publish_res

    @staticmethod
    def _web_address(location: Dict[str, Any]) -> Dict[str, Any]:
        """网页提交的所在地：纬度在前，省市带「省」「市」。"""
        def full(name, suffix):
            name = str(name or "")
            return name if not name or name.endswith(("省", "市", "区", "州", "盟")) else name + suffix

        prov = str(location.get("prov") or "")
        return {
            "area": location.get("area", ""),
            "city": full(location.get("city"), "市"),
            "divisionId": location.get("divisionId", 0),
            "gps": f"{location.get('latitude')},{location.get('longitude')}",
            "poiId": location.get("poiId", ""),
            "poiName": location.get("poi", ""),
            "prov": full(prov, "市" if prov in ("北京", "上海", "天津", "重庆") else "省"),
        }

    @classmethod
    def _match_web_payload(cls, payload, location, editing):
        """其余字段也按网页真实提交的样子写。"""
        payload["itemAddrDTO"] = cls._web_address(location)
        payload["userRightsProtocols"] = [] if editing else [
            {"enable": False, "serviceCode": code}
            for code in ("FAST_DELIVERY_48_HOUR", "FAST_DELIVERY_24_HOUR", "NONCONFORMITY_FREE_REFUND")]
        for label in payload["itemLabelExtList"]:
            label["tbCatId"] = label.get("tbCatId") or None
        if payload.get("itemSkuList"):
            payload["quantity"] = "1"  # 库存写在每个规格里
            for prop in payload["itemProperties"]:
                prop["propertyValues"] = [{k: v for k, v in value.items() if v is not None}
                                          for value in prop["propertyValues"]] + [{}]

    @staticmethod
    def _use_fixed_category(channel_res: Dict[str, Any], name: str) -> Dict[str, str]:
        """不管闲鱼推荐了什么，都选定这个类目；其他卡片不动。闲鱼当前没有这个类目就停下。"""
        data = channel_res.setdefault("data", {})
        cards = data.get("cardList") or []
        found = next((value for card in cards if (card.get("cardData") or {}).get("propertyName") == "分类"
                      for value in card["cardData"].get("valuesList") or []
                      if value.get("channelCatName") == name and value.get("channelCat1Name") == FIXED_CATEGORIES[name]
                      and value.get("channelCatId")), None)
        if not found:
            raise ValueError(f"闲鱼当前返回的类目里没有「{FIXED_CATEGORIES[name]}-{name}」，没有发布")
        fixed = {"catId": str(found.get("catId") or "50023914"), "catName": name, "channelCatId": str(found["channelCatId"])}
        others = [c for c in cards if (c.get("cardData") or {}).get("propertyName") != "分类"]
        data["cardList"] = [{"cardData": {"propertyId": "-10000", "propertyName": "分类",
                                          "valuesList": [{**fixed, "isClicked": "1"}]}}, *others]
        return fixed

    @staticmethod
    def _check_before_submit(payload, title, description, image_count, price, sku_config, delivery_choice, category):
        def skus(rows):
            return [(tuple(r["values"]), str(round(float(r["price"]) * 100)), int(r["quantity"])) for r in rows]

        text = payload["itemTextDTO"]
        wrong = [name for name, same in (
            ("标题", text["title"] == title),
            ("正文", text["desc"] == description),
            ("图片", len(payload["imageInfoDOList"]) == image_count and all(i["url"] for i in payload["imageInfoDOList"])),
            ("类目", not category or payload["itemCatDTO"]["catName"] == category),
            ("所在地", bool(payload["itemAddrDTO"]["poiId"] and payload["itemAddrDTO"]["poiName"])),
            ("运费", delivery_choice != "无需邮寄" or payload["itemPostFeeDTO"].get("templateId") == "0"),
            ("规格、价格和库存", [(tuple(p["valueText"] for p in r["propertyList"]), r["priceInCent"], r["quantity"])
                          for r in payload["itemSkuList"]] == skus(sku_config["items"]) if sku_config
             else payload["itemPriceDTO"].get("priceInCent") == str(round(float(price or 0) * 100))),
        ) if not same]
        if wrong:
            raise ValueError(f"提交前核对不一致，没有发布: {'、'.join(wrong)}")

    async def get_publish_capabilities(self) -> Dict[str, Any]:
        """获取当前账号的网页端发布能力，官方页面据此决定是否展示规格库存。"""
        return await self._post_mtop(
            api_name="mtop.idle.pc.idleitem.preget",
            version="1.0",
            payload={},
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.home.sidebar.1.46413da6EPl7v5",
        )

    async def prepare_sku_config_for_publish(
        self,
        sku_config: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not sku_config:
            return None

        prepared_properties: List[Dict[str, Any]] = []
        for sku_property in sku_config.get("properties") or []:
            prepared_values: List[Dict[str, Any]] = []
            for sku_value in sku_property.get("values") or []:
                prepared_image = None
                if sku_value.get("image"):
                    prepared_image = await self.prepare_image_for_publish(sku_value["image"])
                prepared_values.append(
                    {
                        "value": sku_value.get("value"),
                        "image": prepared_image,
                    }
                )
            prepared_properties.append(
                {
                    "name": sku_property.get("name"),
                    "type": sku_property.get("type"),
                    "support_image": bool(sku_property.get("support_image")),
                    "values": prepared_values,
                }
            )

        return {
            "enabled": True,
            "properties": prepared_properties,
            "items": [dict(item) for item in sku_config.get("items") or []],
        }

    async def prepare_image_for_publish(self, image: Dict[str, Any]) -> Dict[str, Any]:
        """将前端/素材中的图片描述统一转换为发布接口可用的图片信息。"""
        if not isinstance(image, dict):
            raise ValueError("图片数据格式无效")

        image_url = str(image.get("url") or image.get("image_url") or image.get("src") or "").strip()
        if image_url:
            return {
                "url": image_url,
                "width": self._parse_dimension(image.get("width") or image.get("widthSize"), 800),
                "height": self._parse_dimension(image.get("height") or image.get("heightSize"), 800),
            }

        image_content = image.get("content") or image.get("data") or image.get("base64")
        if isinstance(image_content, str):
            image_content = self._decode_base64_image(image_content)
        if not isinstance(image_content, (bytes, bytearray)):
            raise ValueError("图片缺少可上传内容")

        return await self.upload_image(
            image_bytes=bytes(image_content),
            filename=image.get("filename") or image.get("name") or "item.jpg",
        )

    async def upload_image(self, *, image_bytes: bytes, filename: str) -> Dict[str, Any]:
        if not image_bytes:
            raise ValueError("图片内容为空")

        await self.create_session()

        normalized_bytes, width, height = self._normalize_image(image_bytes)
        safe_filename = self._normalize_filename(filename)

        if real_chrome.has_profile(self.cookie_id):
            response_text = await real_chrome.upload_image(
                self.cookie_id, self.cookies.get("unb"), normalized_bytes, safe_filename)
        else:
            form_data = aiohttp.FormData()
            form_data.add_field(
                "file",
                normalized_bytes,
                filename=safe_filename,
                content_type="image/jpeg",
            )

            headers = self._build_headers()
            headers.pop("content-type", None)
            headers["accept"] = "*/*"
            params = {
                "floderId": "0",
                "appkey": "xy_chat",
                "_input_charset": "utf-8",
            }

            async with self.session.post(
                "https://stream-upload.goofish.com/api/upload.api",
                params=params,
                data=form_data,
                headers=headers,
                **self._build_request_kwargs(),
            ) as response:
                self._update_cookies_from_response(response)
                response_text = await response.text()

        try:
            payload = json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"图片上传返回异常响应: {response_text[:200]}") from exc

        image_object = payload.get("object") or payload.get("data") or payload.get("result") or {}
        image_url = image_object.get("url") or payload.get("url")
        if not image_url:
            raise RuntimeError(f"图片上传失败: {self.extract_error_message(payload)}")

        pixel_text = image_object.get("pix") or ""
        if isinstance(pixel_text, str) and "x" in pixel_text:
            try:
                width, height = [int(part) for part in pixel_text.lower().split("x", 1)]
            except (TypeError, ValueError):
                pass

        return {
            "url": image_url,
            "width": width,
            "height": height,
        }

    async def get_public_channel(
        self,
        title: str,
        description: str,
        images_info: List[Dict[str, Any]],
        category_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        recommend_title, recommend_description = self._build_recommend_text(title, description, category_hint)
        payload = {
            "title": recommend_title,
            "lockCpv": False,
            "multiSKU": False,
            "publishScene": "mainPublish",
            "scene": "newPublishChoice",
            "description": recommend_description,
            "imageInfos": [
                {
                    "extraInfo": {
                        "isH": "false",
                        "isT": "false",
                        "raw": "false",
                    },
                    "isQrCode": False,
                    "url": image["url"],
                    "heightSize": image["height"],
                    "widthSize": image["width"],
                    "major": True,
                    "type": 0,
                    "status": "done",
                }
                for image in images_info
            ],
            "uniqueCode": self._build_unique_code(),
        }

        return await self._post_mtop(
            api_name="mtop.taobao.idle.kgraph.property.recommend",
            version="2.0",
            payload=payload,
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.item.sidebar.1.67321598K9Vgx8",
        )

    async def get_default_location(self) -> Dict[str, Any]:
        payload = {
            "longitude": 118.78248347393424,
            "latitude": 31.91629189813543,
        }
        result = await self._post_mtop(
            api_name="mtop.taobao.idle.local.poi.get",
            version="1.0",
            payload=payload,
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.item.sidebar.1.38262218ame5nr",
            extra_headers={
                "eagleeye-userdata": "spm-cnt=a21ybx",
            },
        )

        if not self.is_success_response(result):
            raise RuntimeError(f"获取默认地址失败: {self.extract_error_message(result)}")

        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        # 闲鱼现在只返回 selectedPoi（账号的默认地点）
        address_list = data.get("commonAddresses") or [a for a in [data.get("selectedPoi")] if a]
        if not address_list:
            raise RuntimeError("未获取到账号默认地址")
        return address_list[0]

    def _build_publish_payload(
        self,
        *,
        title: str,
        description: str,
        uploaded_images: List[Dict[str, Any]],
        channel_res: Dict[str, Any],
        location: Dict[str, Any],
        current_price: Optional[float],
        original_price: Optional[float],
        delivery_choice: str,
        post_price: Optional[float],
        can_self_pickup: bool,
        category_result: Optional[Dict[str, Any]] = None,
        sku_config: Optional[Dict[str, Any]] = None,
        quantity: int = DEFAULT_PUBLISH_QUANTITY,
    ) -> Dict[str, Any]:
        category_result = category_result or self._normalize_category_result(
            channel_res.get("data", {}).get("categoryPredictResult", {})
        )
        card_list = channel_res.get("data", {}).get("cardList", []) or []

        payload = {
            "freebies": False,
            "itemTypeStr": "b",
            "quantity": str(int(quantity)),
            "simpleItem": "true",
            "imageInfoDOList": [
                {
                    "extraInfo": {
                        "isH": "false",
                        "isT": "false",
                        "raw": "false",
                    },
                    "isQrCode": False,
                    "url": image["url"],
                    "heightSize": image["height"],
                    "widthSize": image["width"],
                    "major": True,
                    "type": 0,
                    "status": "done",
                }
                for image in uploaded_images
            ],
            "itemTextDTO": {
                "desc": description,
                "title": title,
                "titleDescSeparate": description != title,
            },
            "itemLabelExtList": self._build_item_label_list(card_list),
            "itemPriceDTO": {},
            "userRightsProtocols": [
                {
                    "enable": False,
                    "serviceCode": "SKILL_PLAY_NO_MIND",
                }
            ],
            "itemPostFeeDTO": {
                "canFreeShipping": False,
                "supportFreight": False,
                "onlyTakeSelf": False,
            },
            "itemAddrDTO": {
                "area": location.get("area", ""),
                "city": location.get("city", ""),
                "divisionId": location.get("divisionId", 0),
                "gps": f"{location.get('longitude')},{location.get('latitude')}",
                "poiId": location.get("poiId", ""),
                "poiName": location.get("poi", ""),
                "prov": location.get("prov", ""),
            },
            "defaultPrice": False,
            "itemCatDTO": {
                "catId": str(category_result.get("catId", "")),
                "catName": str(category_result.get("catName", "")),
                "channelCatId": str(category_result.get("channelCatId", "")),
                **(
                    {"tbCatId": str(category_result.get("tbCatId")).strip()}
                    if str(category_result.get("tbCatId") or "").strip()
                    else {}
                ),
            },
            "uniqueCode": self._build_unique_code(),
            "sourceId": "pcMainPublish",
            "bizcode": "pcMainPublish",
            "publishScene": "pcMainPublish",
        }

        self._apply_delivery_settings(
            payload=payload,
            delivery_choice=delivery_choice,
            post_price=post_price,
            can_self_pickup=can_self_pickup,
        )
        if sku_config:
            payload.update(build_sku_payload_fields(sku_config))
        else:
            self._apply_price_settings(
                payload=payload,
                current_price=current_price,
                original_price=original_price,
            )

        return payload

    @staticmethod
    def _first_positive_price(*values: Any) -> float:
        for value in values:
            if isinstance(value, bool) or value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                return number
        return 0.0

    @staticmethod
    def _stringify_existing_quantity(value: Any) -> str:
        if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
            return str(DEFAULT_PUBLISH_QUANTITY)
        try:
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            number = int(value) if isinstance(value, int) else int(str(value).strip())
        except (TypeError, ValueError):
            return str(DEFAULT_PUBLISH_QUANTITY)
        if number < 0 or number > PUBLISH_QUANTITY_MAX:
            return str(DEFAULT_PUBLISH_QUANTITY)
        return str(number)

    @staticmethod
    def _build_edit_image_list(images: List[Any]) -> List[Dict[str, Any]]:
        image_list = []
        for image in images:
            if isinstance(image, str):
                url = image.strip()
                width = 1000
                height = 1000
            elif isinstance(image, dict):
                url = str(image.get("url") or image.get("image_url") or "").strip()
                width = image.get("widthSize") or image.get("width") or 1000
                height = image.get("heightSize") or image.get("height") or 1000
            else:
                continue
            if not url:
                continue
            try:
                width = int(width)
            except (TypeError, ValueError):
                width = 1000
            try:
                height = int(height)
            except (TypeError, ValueError):
                height = 1000
            image_list.append(
                {
                    "extraInfo": {"isH": "false", "isT": "false", "raw": "false"},
                    "isQrCode": False,
                    "url": url,
                    "heightSize": height if height > 0 else 1000,
                    "widthSize": width if width > 0 else 1000,
                    "major": True,
                    "type": 0,
                    "status": "done",
                }
            )
        return image_list

    def _build_price_edit_payload(
        self,
        *,
        item_id: str,
        item_fields: Dict[str, Any],
        new_price: Any,
        original_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """用商品详情原字段组改价请求，只替换售价和划线价。"""
        fields = item_fields if isinstance(item_fields, dict) else {}
        title = str(fields.get("title") or "").strip()
        description_value = fields.get("description")
        description = str(title if description_value is None else description_value).strip()
        cat_dto = fields.get("itemCatDTO") if isinstance(fields.get("itemCatDTO"), dict) else {}
        cat_id = str(
            fields.get("catId")
            or fields.get("categoryId")
            or cat_dto.get("catId")
            or fields.get("channelCatId")
            or cat_dto.get("channelCatId")
            or ""
        ).strip()
        images = fields.get("images") or []
        missing = []
        if not str(item_id or "").strip():
            missing.append("itemId")
        if not title:
            missing.append("title")
        try:
            price_value = float(new_price)
        except (TypeError, ValueError):
            price_value = None
        if isinstance(new_price, bool) or price_value is None or price_value <= 0:
            missing.append("price")
        if not isinstance(images, list) or not images:
            missing.append("images")
        if not cat_id:
            missing.append("catId")
        if missing:
            raise ValueError("修改在售价格需要全量字段，缺少: " + ", ".join(missing))

        image_list = self._build_edit_image_list(images)
        if not image_list:
            raise ValueError("修改在售价格需要全量字段，缺少: images")

        new_cents = int(round(price_value * 100))
        if new_cents <= 0:
            raise ValueError("修改在售价格需要全量字段，缺少: price")
        original_value = self._first_positive_price(
            original_price,
            fields.get("originalPrice"),
            fields.get("price"),
            price_value,
        )
        original_cents = int(round(original_value * 100))
        if original_cents < new_cents:
            logger.info(f"【{self.cookie_id}】划线价低于售价，已抬到售价")
            original_cents = new_cents

        text_dto = fields.get("itemTextDTO") if isinstance(fields.get("itemTextDTO"), dict) else {}
        if "titleDescSeparate" in text_dto:
            title_desc_separate = bool(text_dto.get("titleDescSeparate"))
        elif "titleDescSeparate" in fields:
            title_desc_separate = bool(fields.get("titleDescSeparate"))
        else:
            title_desc_separate = description != title

        channel_cat_id = str(fields.get("channelCatId") or cat_dto.get("channelCatId") or cat_id).strip() or cat_id
        cat_name = str(fields.get("catName") or cat_dto.get("catName") or "").strip()
        tb_cat_id = str(fields.get("tbCatId") or cat_dto.get("tbCatId") or "").strip()
        item_cat = {
            "catId": cat_id,
            "channelCatId": channel_cat_id,
        }
        if cat_name:
            item_cat["catName"] = cat_name
        if tb_cat_id:
            item_cat["tbCatId"] = tb_cat_id

        price_src = fields.get("itemPriceDTO") if isinstance(fields.get("itemPriceDTO"), dict) else {}
        price_dto = copy.deepcopy(price_src)
        price_dto["priceInCent"] = str(new_cents)
        price_dto["origPriceInCent"] = str(original_cents)
        if price_dto.get("noBargain") in (None, ""):
            price_dto["noBargain"] = "false"

        labels = fields.get("itemLabelExtList")
        if not isinstance(labels, list):
            labels = []
        address = fields.get("itemAddrDTO")
        if not isinstance(address, dict):
            address = {}
        protocols = fields.get("userRightsProtocols")
        if not isinstance(protocols, list):
            protocols = [{"enable": False, "serviceCode": "SKILL_PLAY_NO_MIND"}]

        payload = {
            "itemId": str(item_id).strip(),
            "freebies": fields["freebies"] if "freebies" in fields and fields.get("freebies") is not None else False,
            "itemTypeStr": str(fields.get("itemTypeStr") or "b"),
            "quantity": self._stringify_existing_quantity(fields.get("quantity")),
            "simpleItem": fields["simpleItem"] if "simpleItem" in fields and fields.get("simpleItem") not in (None, "") else "true",
            "imageInfoDOList": image_list,
            "itemTextDTO": {
                "desc": description,
                "title": title,
                "titleDescSeparate": title_desc_separate,
            },
            "itemLabelExtList": copy.deepcopy(labels),
            "itemPriceDTO": price_dto,
            "userRightsProtocols": copy.deepcopy(protocols),
            "itemAddrDTO": copy.deepcopy(address),
            "defaultPrice": False,
            "itemCatDTO": item_cat,
            "uniqueCode": self._build_unique_code(),
            "sourceId": "pcItemEdit",
            "bizcode": "pcItemEdit",
            "publishScene": "pcItemEdit",
        }
        for key in ("itemSkuList", "itemProperties", "propertyImageList"):
            if isinstance(fields.get(key), list):
                payload[key] = copy.deepcopy(fields[key])

        post_fee = fields.get("itemPostFeeDTO")
        if isinstance(post_fee, dict) and post_fee:
            payload["itemPostFeeDTO"] = copy.deepcopy(post_fee)
            if post_fee.get("onlyTakeSelf") or fields.get("onlyTakeSelf"):
                payload["onlyTakeSelf"] = True
        else:
            payload["itemPostFeeDTO"] = {
                "canFreeShipping": False,
                "supportFreight": False,
                "onlyTakeSelf": False,
            }
            delivery_choice = str(fields.get("deliveryChoice") or "").strip()
            if delivery_choice in self.ALLOWED_DELIVERY_CHOICES:
                self._apply_delivery_settings(
                    payload=payload,
                    delivery_choice=delivery_choice,
                    post_price=fields.get("postPrice"),
                    can_self_pickup=bool(fields.get("canSelfPickup") or fields.get("onlyTakeSelf")),
                )
        return payload

    async def fetch_item_detail(self, item_id: str) -> Dict[str, Any]:
        """拉平台商品详情。本地 item_detail 不是这份结构，改价不能用它。"""
        cleaned_item_id = str(item_id or "").strip()
        if not cleaned_item_id:
            raise ValueError("获取商品详情缺少商品 ID")
        response = await self._post_mtop(
            api_name="mtop.taobao.idle.pc.detail",
            version="1.0",
            payload={"itemId": cleaned_item_id},
            spm_cnt="a21ybx.im.0.0",
            spm_pre="a21ybx.home.sidebar.1.46413da6EPl7v5",
        )
        if not self.is_success_response(response):
            raise RuntimeError(f"获取商品详情失败: {self.extract_error_message(response)}")
        data = response.get("data") if isinstance(response.get("data"), dict) else {}
        item = data.get("itemDO")
        return item if isinstance(item, dict) else {}

    async def edit_item_price(
        self,
        *,
        item_id: str,
        item_fields: Dict[str, Any],
        new_price: Any,
        original_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """改在售价格。缺标题、图片或类目时直接拒绝，不请求平台。"""
        payload = self._build_price_edit_payload(
            item_id=item_id,
            item_fields=item_fields,
            new_price=new_price,
            original_price=original_price,
        )
        return await self._post_mtop(
            api_name="mtop.idle.pc.idleitem.edit",
            version="1.0",
            payload=payload,
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.home.sidebar.1.46413da6EPl7v5",
        )

    async def edit_item_quantity(
        self,
        *,
        item_id: str,
        item_fields: Dict[str, Any],
        quantity: int = DEFAULT_PUBLISH_QUANTITY,
    ) -> Dict[str, Any]:
        """用全量字段改在售库存，保持原来的 item_id。缺图或缺类目时拒绝，不编造。"""
        fields = item_fields or {}
        quantity_value = normalize_publish_quantity(quantity)
        title = sanitize_publish_text(str(fields.get("title") or "").strip())
        description = sanitize_publish_text(str(fields.get("description") or title).strip())
        if title != str(fields.get("title") or "").strip() or description != str(fields.get("description") or title).strip():
            logger.info(f"【{self.cookie_id}】编辑文案已替换敏感词")

        missing = []
        if not str(item_id or "").strip():
            missing.append("itemId")
        if not title:
            missing.append("title")
        try:
            price_value = float(fields.get("price"))
        except (TypeError, ValueError):
            price_value = None
        if price_value is None or price_value < 0:
            missing.append("price")
        images = fields.get("images") or []
        if not isinstance(images, list) or not images:
            missing.append("images")
        category_id = str(
            fields.get("categoryId") or fields.get("category_id") or fields.get("channelCatId") or ""
        ).strip()
        if not category_id:
            missing.append("categoryId")
        if missing:
            raise ValueError("修改在售库存需要全量字段，缺少: " + ", ".join(missing))

        image_list = []
        for image in images:
            if isinstance(image, str):
                url = image.strip()
                width = 0
                height = 0
            elif isinstance(image, dict):
                url = str(image.get("url") or image.get("image_url") or image.get("src") or "").strip()
                width = image.get("widthSize") or image.get("width") or 0
                height = image.get("heightSize") or image.get("height") or 0
            else:
                url = ""
                width = 0
                height = 0
            if not url:
                continue
            image_list.append({
                "extraInfo": {"isH": "false", "isT": "false", "raw": "false"},
                "isQrCode": False,
                "url": url,
                "heightSize": height,
                "widthSize": width,
                "major": True,
                "type": 0,
                "status": "done",
            })
        if not image_list:
            raise ValueError("修改在售库存需要全量字段，缺少: images")

        item_cat = {
            "catId": str(fields.get("catId") or category_id),
            "channelCatId": str(fields.get("channelCatId") or category_id),
        }
        if fields.get("catName"):
            item_cat["catName"] = str(fields.get("catName"))
        if fields.get("tbCatId"):
            item_cat["tbCatId"] = str(fields.get("tbCatId"))

        payload = {
            "itemId": str(item_id).strip(),
            "quantity": str(quantity_value),
            "itemTextDTO": {
                "desc": description,
                "title": title,
                "titleDescSeparate": description != title,
            },
            "imageInfoDOList": image_list,
            "itemCatDTO": item_cat,
            "itemPriceDTO": {
                "priceInCent": str(int(round(float(price_value) * 100))),
            },
            "sourceId": "pcItemEdit",
            "bizcode": "pcItemEdit",
            "publishScene": "pcItemEdit",
        }
        return await self._post_mtop(
            api_name="mtop.idle.pc.idleitem.edit",
            version="1.0",
            payload=payload,
            spm_cnt="a21ybx.publish.0.0",
            spm_pre="a21ybx.home.sidebar.1.46413da6EPl7v5",
        )

    def _apply_delivery_settings(
        self,
        *,
        payload: Dict[str, Any],
        delivery_choice: str,
        post_price: Optional[float],
        can_self_pickup: bool,
    ):
        post_fee = payload["itemPostFeeDTO"]

        if delivery_choice == "包邮":
            post_fee["canFreeShipping"] = True
            post_fee["supportFreight"] = True
        elif delivery_choice == "按距离计费":
            post_fee["supportFreight"] = True
            post_fee["templateId"] = "-100"
        elif delivery_choice == "一口价":
            post_fee["supportFreight"] = True
            post_fee["postPriceInCent"] = str(int(round((post_price or 0) * 100)))
            post_fee["templateId"] = "0"
        elif delivery_choice == "无需邮寄":
            post_fee["templateId"] = "0"

        if can_self_pickup:
            post_fee["onlyTakeSelf"] = True
            payload["onlyTakeSelf"] = True

    @staticmethod
    def _apply_price_settings(
        *,
        payload: Dict[str, Any],
        current_price: Optional[float],
        original_price: Optional[float],
    ):
        price_dto = payload["itemPriceDTO"]
        has_price = False

        if current_price is not None and current_price > 0:
            price_dto["priceInCent"] = str(int(round(current_price * 100)))
            has_price = True

        if original_price is not None and original_price > 0:
            price_dto["origPriceInCent"] = str(int(round(original_price * 100)))
            has_price = True

        if not has_price:
            payload["defaultPrice"] = True

    @classmethod
    def _build_item_label_list(cls, card_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        labels: List[Dict[str, Any]] = []
        for card in card_list:
            card_data = card.get("cardData") or {}
            values_list = card_data.get("valuesList") or []
            selected_value = None

            for value in values_list:
                if value.get("isClicked"):
                    selected_value = value
                    break

            if selected_value is None:
                property_name = str(card_data.get("propertyName") or "")
                looks_like_category_card = any(keyword in property_name for keyword in ("类目", "分类", "品类"))
                if looks_like_category_card:
                    selected_value = next(
                        (
                            value for value in values_list
                            if cls._first_present_value(value, "channelCatId", "channel_cat_id")
                            and cls._first_present_value(value, "catName", "cat_name", "channelCatName", "channel_cat_name")
                        ),
                        None,
                    )

            if not selected_value:
                continue

            channel_cat_id = cls._first_present_value(selected_value, "channelCatId", "channel_cat_id")
            cat_name = cls._first_present_value(selected_value, "catName", "cat_name", "channelCatName", "channel_cat_name")
            tb_cat_id = cls._first_present_value(selected_value, "tbCatId", "tb_cat_id")
            if not channel_cat_id or not cat_name:
                continue

            labels.append(
                {
                    "channelCateName": cat_name,
                    "valueId": None,
                    "channelCateId": channel_cat_id,
                    "valueName": None,
                    "tbCatId": tb_cat_id,
                    "subPropertyId": None,
                    "labelType": "common",
                    "subValueId": None,
                    "labelId": None,
                    "propertyName": card_data.get("propertyName"),
                    "isUserClick": "1",
                    "isUserCancel": None,
                    "from": "newPublishChoice",
                    "propertyId": card_data.get("propertyId"),
                    "labelFrom": "newPublish",
                    "text": cat_name,
                    "properties": (
                        f"{card_data.get('propertyId')}##{card_data.get('propertyName')}:"
                        f"{channel_cat_id}##{cat_name}"
                    ),
                }
            )
        return labels

    async def _post_mtop(
        self,
        *,
        api_name: str,
        version: str,
        payload: Dict[str, Any],
        spm_cnt: str,
        spm_pre: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        await self.create_session()

        data_val = json.dumps(payload, separators=(",", ":"))
        params = {
            "jsv": "2.7.2",
            "appKey": self.APP_KEY,
            "t": str(int(time.time() * 1000)),
            "sign": "",
            "v": version,
            "type": "originaljson",
            "accountSite": "xianyu",
            "dataType": "json",
            "timeout": "20000",
            "api": api_name,
            "sessionOption": "AutoLoginOnly",
            "spm_cnt": spm_cnt,
            "spm_pre": spm_pre,
            "log_id": self._build_log_id(),
        }

        token = self._get_token()
        params["sign"] = generate_sign(params["t"], token, data_val)
        headers = self._build_headers(extra_headers=extra_headers)
        url = f"https://h5api.m.goofish.com/h5/{api_name}/{version}/"

        async with real_chrome.post(
            self.cookie_id, self.session,
            url,
            params=params,
            data={"data": data_val},
            cookies=self.cookies,
            headers=headers,
            **self._build_request_kwargs(),
        ) as response:
            self._update_cookies_from_response(response)
            response_text = await response.text()

        try:
            return json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{api_name} 返回非 JSON 响应: {response_text[:200]}") from exc

    def _build_request_kwargs(self) -> Dict[str, Any]:
        if not self._http_proxy_url:
            return {}

        request_kwargs: Dict[str, Any] = {"proxy": self._http_proxy_url}
        if self._http_proxy_auth:
            request_kwargs["proxy_auth"] = self._http_proxy_auth
        return request_kwargs

    def _build_headers(self, *, extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {
            "accept": "application/json",
            "cache-control": "no-cache",
            "content-type": "application/x-www-form-urlencoded",
            "origin": self.BASE_ORIGIN,
            "pragma": "no-cache",
            "priority": "u=1, i",
            "referer": self.BASE_REFERER,
            "sec-ch-ua": self.SEC_CH_UA,
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": self.SEC_CH_UA_PLATFORM,
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": self.USER_AGENT,
            "cookie": self.cookies_str,
        }
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _get_token(self) -> str:
        token_cookie = self.cookies.get("_m_h5_tk", "")
        token = str(token_cookie).split("_", 1)[0].strip()
        if not token:
            raise RuntimeError("Cookie 中缺少 _m_h5_tk，无法生成签名")
        return token

    def _update_cookies_from_response(self, response: aiohttp.ClientResponse) -> bool:
        updated = False
        for cookie_name, morsel in response.cookies.items():
            cookie_value = morsel.value
            if not cookie_value:
                continue
            if self.cookies.get(cookie_name) == cookie_value:
                continue
            self.cookies[cookie_name] = cookie_value
            updated = True

        if updated:
            self.cookies_str = self._serialize_cookies(self.cookies)
            logger.info(f"【{self.cookie_id}】发布服务已更新响应 Cookie")

        return updated

    @staticmethod
    def _serialize_cookies(cookies: Dict[str, str]) -> str:
        return "; ".join(f"{key}={value}" for key, value in cookies.items() if str(key).strip())

    @staticmethod
    def _decode_base64_image(value: str) -> bytes:
        text = str(value or "").strip()
        if not text:
            raise ValueError("图片内容为空")
        if "," in text and text.lower().startswith("data:"):
            text = text.split(",", 1)[1]
        try:
            return base64.b64decode(text, validate=False)
        except Exception as exc:
            raise ValueError("图片 Base64 内容无效") from exc

    @staticmethod
    def _parse_dimension(value: Any, default: int = 800) -> int:
        try:
            dimension = int(float(value))
            return dimension if dimension > 0 else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _normalize_filename(filename: str) -> str:
        stem = os.path.splitext(os.path.basename(str(filename or "item")))[0] or "item"
        safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem)
        return f"{safe_stem}.jpg"

    @staticmethod
    def _build_unique_code() -> str:
        return str(int(time.time() * 1000000))

    @staticmethod
    def _build_log_id() -> str:
        return f"publish{int(time.time() * 1000)}"

    @staticmethod
    def _normalize_image(image_bytes: bytes) -> Tuple[bytes, int, int]:
        max_dimension = 2048
        image = Image.open(io.BytesIO(image_bytes))

        if image.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", image.size, (255, 255, 255))
            if image.mode == "P":
                image = image.convert("RGBA")
            background.paste(image, mask=image.split()[-1] if image.mode in ("RGBA", "LA") else None)
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")

        width, height = image.size
        if width > max_dimension or height > max_dimension:
            ratio = min(max_dimension / width, max_dimension / height)
            width = max(1, int(width * ratio))
            height = max(1, int(height * ratio))
            image = image.resize((width, height), Image.Resampling.LANCZOS)

        output = io.BytesIO()
        image.save(output, format="JPEG", quality=88, optimize=True)
        return output.getvalue(), width, height
