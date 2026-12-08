"""Allowlisted marketplace discount APIs; no HTTP/business write retries."""
import json
import hashlib
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.integrations.capability import require_live_mode
from apps.integrations.credential_access import CredentialAccessError, retrieve_marketplace_credentials, require_token_validity
from apps.integrations.developer_transport import gateway_transport
from apps.integrations.live_providers import _hmac_sha256, _lazada_sign, _tiktok_sign
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.production_settings import get_runtime_platform_config
from .domain import digest
from .models import AppPacer

MAX_ITEMS = 10000
MAX_PAGES = 1000
TK_BASE = "/promotion/202309/activities"
SP_READS = {"get_discount_list", "get_discount"}
SP_WRITES = {"add_discount", "update_discount", "add_discount_item", "update_discount_item",
             "delete_discount_item", "end_discount", "delete_discount"}
HOSTS = {
    "shopee": {"https://partner.shopeemobile.com", "https://openplatform.shopee.cn"},
    "tiktok": {"https://open-api.tiktokglobalshop.com"},
}
LZ_HOSTS = {"PH": "https://api.lazada.com.ph/rest", "MY": "https://api.lazada.com.my/rest",
            "TH": "https://api.lazada.co.th/rest", "SG": "https://api.lazada.sg/rest",
            "VN": "https://api.lazada.vn/rest", "ID": "https://api.lazada.co.id/rest"}


class PlatformFailure(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class CatalogueShapeMismatch(ValidationError):
    """Historical item-level data cannot be mapped onto today's SKU structure."""


def authorization(store, platform):
    rows = list(MarketplaceStoreAuthorization.objects.filter(
        tenant_id=store.tenant_id, store=store, platform=platform, status="active",
    ).select_related("integration_config")[:10])
    rows = [a for a in rows if (a.integration_config.platform_config or {}).get("api_type", "marketplace") == "marketplace"]
    if store.status != "active" or len(rows) != 1:
        raise ValidationError("未找到唯一有效的商城店铺授权，请从店铺API接入完成授权。")
    try:
        require_token_validity(rows[0], minimum_validity_seconds=60)
    except CredentialAccessError as exc:
        raise ValidationError(str(exc)) from None
    return rows[0]


def capability(store, platform, auths):
    rows = [a for a in auths if a.store_id == store.pk and a.platform == platform
            and (a.integration_config.platform_config or {}).get("api_type", "marketplace") == "marketplace"
            and a.status == "active"]
    if len(rows) != 1:
        return {"state": "unauthorized", "label": "未授权", "read": False, "write": False}
    auth = rows[0]
    try:
        require_token_validity(auth, minimum_validity_seconds=60)
    except Exception:
        return {"state": "expired", "label": "授权待恢复", "read": False, "write": False}
    scopes = set(auth.scopes or [])
    read = platform != "tiktok" or "seller.promotion.info" in scopes
    write = read and (platform != "tiktok" or "seller.promotion.write" in scopes)
    return {"state": "authorized" if read else "scope_missing", "label": "已授权，尚未验证" if read else "缺少促销读取权限",
            "read": read, "write": write, "validated": False}


def numeric(value):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise InvalidOperation
        return str(number)
    except InvalidOperation:
        raise ValidationError("平台返回无效金额；未保存不完整活动。") from None


def normalize_status(value):
    return {"NOT_START": "upcoming", "ONGOING": "ongoing", "EXPIRED": "expired",
            "DEACTIVATED": "deactivated", "DRAFT": "draft"}.get(str(value), str(value).lower())


def normalized_activity(raw, platform):
    return {"external_id": str(raw.get("discount_id") if platform == "shopee" else raw.get("id") or raw.get("activity_id") or ""),
            "name": str(raw.get("discount_name") or raw.get("title") or ""),
            "kind": "FIXED_PRICE" if platform == "shopee" else raw.get("activity_type", ""),
            "product_level": raw.get("product_level", "VARIATION"),
            "status": normalize_status(raw.get("status")),
            "start": raw.get("start_time", raw.get("begin_time")), "end": raw.get("end_time")}


def normalized_items(raw_items, platform):
    result = []
    for product in raw_items:
        pid = str(product.get("item_id") if platform == "shopee" else product.get("id") or product.get("item_id") or "")
        models = product.get("model_list") if platform == "shopee" else product.get("skus")
        has_variants = bool(models)
        models = models or [product]
        for sku in models:
            spec = sku.get("sales_attributes") or []
            values = [str(v.get("value_name") or v.get("value") or "") for v in spec if isinstance(v, dict)]
            if not values and sku.get("model_name"):
                values = [x.strip() for x in str(sku["model_name"]).split(",", 1)]
            current = sku.get("model_promotion_price", sku.get("item_promotion_price", product.get("item_promotion_price")))
            original = sku.get("model_original_price", sku.get("original_price", product.get("item_original_price")))
            if platform == "tiktok":
                current = (sku.get("activity_price") or {}).get("amount", sku.get("activity_price_amount"))
                original = (sku.get("original_price") or {}).get("amount") if isinstance(sku.get("original_price"), dict) else sku.get("original_price")
            result.append({"product_id": pid, "sku_id": str(sku.get("model_id", 0) if platform == "shopee" else sku.get("id") or "0"),
                           "seller_sku": str(sku.get("model_sku") or sku.get("seller_sku") or (product.get("item_sku") if not has_variants else "") or ""),
                           "spu": str(product.get("item_sku") or product.get("seller_sku") or ""),
                           "spec1": values[0] if values else "", "spec2": values[1] if len(values) > 1 else "",
                           "original_price": numeric(original), "price": numeric(current), "discount": numeric(sku.get("discount", product.get("discount"))),
                           "purchase_limit": sku.get("quantity_per_user", product.get("purchase_limit")), "start": "", "end": ""})
            if len(result) > MAX_ITEMS:
                raise ValidationError("单活动超过10000个SKU，请拆分活动；未返回部分数据。")
    return result


class DiscountAdapter:
    def __init__(self, store, platform):
        self.store, self.platform = store, platform
        self.guard = None
        self.read_observer = None
        self.enrichment_cache = None

    def _pace(self, app_id):
        # Reuse the flash app-wide key, so discount requests cannot bypass its shared Shopee budget.
        key = digest(f"{self.platform}:pace:{app_id}") if self.platform != "shopee" else hashlib.sha256(f"shopee:pace:{app_id}".encode()).hexdigest()
        from apps.flash_sales.models import AppPacer as FlashPacer
        Model = FlashPacer if self.platform == "shopee" else AppPacer
        field = "next_request_at" if self.platform == "shopee" else "next_at"
        now = timezone.now()
        interval = 4
        if self.platform == "shopee":
            cooldown_key = hashlib.sha256(f"shopee:cooldown:{app_id}:app".encode()).hexdigest()
            cooldown = FlashPacer.objects.filter(pk=cooldown_key).first()
            if cooldown and cooldown.next_request_at > now:
                raise PlatformFailure("应用处于共享限流冷却期，未调用平台；请稍后手动重试。")
            if cooldown and cooldown.next_request_at > now - timedelta(seconds=120):
                interval = 8
        Model.objects.get_or_create(pk=key, defaults={field: now})
        with transaction.atomic():
            row = Model.objects.select_for_update().get(pk=key)
            scheduled = max(now, getattr(row, field))
            if (scheduled - now).total_seconds() > 30:
                raise PlatformFailure("应用请求繁忙，请稍后手动重试。")
            setattr(row, field, scheduled + timedelta(seconds=interval))
            row.save(update_fields=[field])
        time.sleep(max(0, (scheduled - timezone.now()).total_seconds()))

    def call(self, path, method="GET", *, query=None, body=None, write=False):
        if self.guard:
            self.guard()
        if not self.allowed(path, method, write):
            raise ValidationError("折扣接口不在允许范围。")
        auth = authorization(self.store, self.platform)
        if not getattr(settings, "DISCOUNTS_LIVE_ENABLED", False):
            raise ValidationError("折扣真实接口尚未启用；未调用平台。")
        require_live_mode("discount operations")
        config = auth.integration_config
        if not config.network_enabled or config.status not in {"verified", "active"}:
            raise ValidationError("店铺连接未启用。")
        if not config.sync_read_enabled:
            raise ValidationError("店铺读取能力未批准。")
        runtime = get_runtime_platform_config(self.platform)
        approved = getattr(settings, "DISCOUNTS_APPROVED_PLATFORMS", ())
        if self.platform not in approved or (write and not getattr(settings, "DISCOUNTS_WRITE_ENABLED", False)):
            raise ValidationError("该平台折扣接口合同或写入能力未批准。")
        if self.platform == "tiktok" and ("seller.promotion.write" if write else "seller.promotion.info") not in auth.scopes:
            raise ValidationError("商城授权缺少所需促销权限。")
        if self.store.business_model in {"full_managed", "semi_managed"}:
            raise ValidationError("托管店铺不在本期改价范围。")
        host = (LZ_HOSTS.get(auth.region) if self.platform == "lazada" else str(runtime.get("api_host") or "").rstrip("/"))
        if not host or (self.platform != "lazada" and host not in HOSTS[self.platform]):
            raise ValidationError("平台API主机不匹配。")
        app_id = str((config.platform_config or {}).get("partner_id" if self.platform == "shopee" else "app_key") or runtime.get("app_id") or "")
        if not app_id:
            raise ValidationError("应用标识尚未配置。")
        self._pace(app_id)
        secret, token = retrieve_marketplace_credentials(config, auth, minimum_validity_seconds=30)
        params = dict(query or {})
        if set(params) & {"access_token", "sign", "app_key", "partner_id", "timestamp", "shop_id", "shop_cipher"}:
            raise ValidationError("业务字段不能覆盖鉴权参数。")
        headers = {}
        raw = None
        if self.platform == "shopee":
            stamp = int(time.time())
            params.update(partner_id=app_id, timestamp=stamp, shop_id=auth.platform_store_id, access_token=token)
            params["sign"] = _hmac_sha256(secret, f"{app_id}{path}{stamp}{token}{auth.platform_store_id}")
        elif self.platform == "tiktok":
            if not auth.shop_cipher:
                raise ValidationError("缺少店铺shop_cipher。")
            params.update(app_key=app_id, timestamp=int(time.time()), shop_cipher=auth.shop_cipher)
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")) if body is not None else ""
            params["sign"] = _tiktok_sign(path, params, secret, encoded)
            raw = encoded.encode() if body is not None else None
            headers = {"x-tts-access-token": token, "Content-Type": "application/json"}
        else:
            if body is not None:
                params["payload"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            params.update(app_key=app_id, timestamp=str(int(time.time() * 1000)), access_token=token, sign_method="sha256")
            params["sign"] = _lazada_sign(path, params, secret)
        if self.guard:
            self.guard()
        try:
            kwargs = {"headers": headers, "retry": False, "connect_timeout": 3, "read_timeout": 20}
            if self.platform == "lazada" and method == "POST":
                response = PlatformHttpClient(transport=gateway_transport, max_retries=0).request(method, host + path, form_body=params, **kwargs)
            else:
                if self.platform == "tiktok":
                    kwargs["raw_body"] = raw
                else:
                    kwargs["json_body"] = body
                response = PlatformHttpClient(transport=gateway_transport, max_retries=0).request(method, host + path + "?" + urlencode(params), **kwargs)
            payload = response.json()
        except Exception:
            if not write and self.read_observer:
                self.read_observer(False, "平台读取失败，请稍后重试。")
            raise PlatformFailure("平台提交结果待核对，请勿直接重复提交。" if write else "平台读取失败，请稍后手动重试。", uncertain=write) from None
        if not isinstance(payload, dict):
            raise PlatformFailure("平台响应格式无效。", uncertain=write)
        code = payload.get("error") if self.platform == "shopee" else payload.get("code")
        if code not in (None, "", 0, "0"):
            if not write and self.read_observer:
                self.read_observer(False, "平台拒绝读取，请核对授权和接口权限。")
            # Do not persist arbitrary provider messages (may contain credentials or raw requests).
            raise PlatformFailure("平台拒绝本次操作，请核对授权、活动状态、价格和限额。")
        data = payload.get("response" if self.platform == "shopee" else "data")
        if not isinstance(data, dict):
            raise PlatformFailure("平台响应缺少业务结果。", uncertain=write)
        if not write and self.read_observer:
            self.read_observer(True, "已通过实际读取接口验证；不代表写入验证。")
        return data

    def allowed(self, path, method, write):
        if self.platform == "shopee":
            names = SP_WRITES if write else SP_READS | {"get_item_base_info", "get_model_list"}
            return method == ("POST" if write else "GET") and any(path == "/api/v2/discount/" + n for n in names) or (
                not write and method == "GET" and path in {"/api/v2/product/get_item_base_info", "/api/v2/product/get_model_list"})
        if self.platform == "lazada":
            return (write and method == "POST" and path == "/product/price_quantity/update") or (
                not write and method == "GET" and path in {"/products/get", "/product/item/get"})
        if not write and method == "GET" and path.startswith("/product/202309/products/"):
            return path.removeprefix("/product/202309/products/").isdigit()
        if path == TK_BASE + "/search":
            return not write and method == "POST"
        if not path.startswith(TK_BASE + "/"):
            return write and path == TK_BASE and method == "POST"
        suffix = path.removeprefix(TK_BASE + "/")
        parts = suffix.split("/")
        if not parts[0].isdigit():
            return write and path == TK_BASE and method == "POST"
        return ((not write and method == "GET" and len(parts) == 1)
                or (write and method == "PUT" and len(parts) == 1)
                or (write and method in {"PUT", "DELETE"} and parts[1:] == ["products"])
                or (write and method == "POST" and parts[1:] == ["deactivate"]))

    def write_prices(self, targets):
        """One bounded request per activity chunk, not one full activity read per SKU."""
        if not 1 <= len(targets) <= 20 or len({t.get("external_id") for t in targets}) != 1:
            raise ValidationError("改价批次范围无效。")
        first = targets[0]
        if self.platform == "lazada":
            rows = []
            for t in targets:
                after = t["after"]
                row = {"ItemId": t["product_id"], "SkuId": t["sku_id"], "SellerSku": t["seller_sku"], "SalePrice": after["price"]}
                for field, key in (("SaleStartDate", "start"), ("SaleEndDate", "end")):
                    if t["before"].get(key) and not after.get(key):
                        raise ValidationError("LZ不支持清空已有日期。")
                    if after.get(key):
                        row[field] = after[key]
                rows.append(row)
            self.call("/product/price_quantity/update", "POST", body={"Request": {"Product": {"Skus": {"Sku": rows}}}}, write=True)
            return set()
        products = {}
        for t in targets:
            if self.platform == "shopee":
                row = products.setdefault(t["product_id"], {"item_id": int(t["product_id"])})
                if t["after"].get("purchase_limit") is not None:
                    previous = row.get("purchase_limit")
                    if previous is not None and previous != t["after"]["purchase_limit"]:
                        raise ValidationError("Shopee同商品规格的商品级限购必须一致。")
                    row["purchase_limit"] = t["after"]["purchase_limit"]
                if t["sku_id"] == "0":
                    row["item_promotion_price"] = float(t["after"]["price"])
                else:
                    row.setdefault("model_list", []).append({"model_id": int(t["sku_id"]), "model_promotion_price": float(t["after"]["price"])})
            else:
                field = "discount" if first.get("kind") == "DIRECT_DISCOUNT" else "activity_price_amount"
                value = t["after"].get("discount") if field == "discount" else t["after"]["price"]
                sku = {field: value}
                if t["after"].get("purchase_limit") is not None:
                    sku["quantity_per_user"] = t["after"]["purchase_limit"]
                row = products.setdefault(t["product_id"], {"id": t["product_id"]})
                if first.get("product_level") == "VARIATION":
                    row.setdefault("skus", []).append({"id": t["sku_id"], **sku})
                else:
                    row.update(sku)
        if self.platform == "shopee":
            data = self.call("/api/v2/discount/update_discount_item", "POST", body={"discount_id": int(first["external_id"]), "item_list": list(products.values())}, write=True)
            errors = data.get("error_list", [])
            if not isinstance(errors, list):
                raise PlatformFailure("平台逐项结果格式无效。", uncertain=True)
            return {(str(e.get("item_id")), str(e.get("model_id"))) for e in errors}
        self.call(TK_BASE + "/" + first["external_id"] + "/products", "PUT", body={"products": list(products.values())}, write=True)
        return set()

    def activities(self):
        seen = set()
        cursor = ""
        for page in range(1, MAX_PAGES + 1):
            if self.platform == "shopee":
                data = self.call("/api/v2/discount/get_discount_list", query={"discount_status": "all", "page_no": page, "page_size": 100})
                rows, more = data.get("discount_list"), data.get("more")
            elif self.platform == "tiktok":
                data = self.call(TK_BASE + "/search", "POST", query={"page_size": 100, **({"page_token": cursor} if cursor else {})}, body={})
                rows = data.get("activities")
                next_cursor = str(data.get("next_page_token") or "")
                more = bool(next_cursor)
                if more and next_cursor == cursor:
                    raise ValidationError("平台分页游标重复；同步不完整。")
                cursor = next_cursor
            else:
                data = self.call("/products/get", query={"filter": "all", "limit": 100, "offset": (page - 1) * 100})
                rows = data.get("products")
                if "total_products" in data:
                    try:
                        total = int(data["total_products"])
                    except (ValueError, TypeError):
                        raise ValidationError("商品总数无效；同步不完整。") from None
                    if total < (page - 1) * 100 + len(rows or []):
                        raise ValidationError("商品总数与分页不一致。")
                more = page * 100 < int(data.get("total_products", -1)) if "total_products" in data else len(rows or []) == 100
            if not isinstance(rows, list) or type(more) is not bool or (more and not rows):
                raise ValidationError("平台列表分页不完整。")
            for row in rows:
                key = str(row.get("item_id")) if self.platform == "lazada" else normalized_activity(row, self.platform)["external_id"]
                if not key or key == "None" or key in seen:
                    raise ValidationError("平台返回重复或无效活动；同步不完整。")
                seen.add(key)
                if self.platform == "tiktok" and row.get("activity_type") not in (None, "FIXED_PRICE", "DIRECT_DISCOUNT"):
                    continue
                if self.platform == "lazada":
                    detail = self.lazada_detail(row)
                    if detail[1]:
                        yield detail
                else:
                    detail = self.detail(key)
                    if self.platform != "tiktok" or detail[0]["kind"] in {"FIXED_PRICE", "DIRECT_DISCOUNT"}:
                        yield detail
            if not more:
                if self.platform == "tiktok" and type(data.get("total_count")) is int and data["total_count"] > len(seen):
                    raise ValidationError("活动总数与分页不一致；未标记同步完成。")
                return
        raise ValidationError("分页超过安全上限；未标记为同步完成。")

    def lazada_detail(self, raw):
        items = []
        for sku in raw.get("skus", []):
            if sku.get("special_price") in (None, ""):
                continue
            attrs = sku.get("saleProp") or {}
            specs = list(attrs.values()) if isinstance(attrs, dict) else []
            items.append({"product_id": str(raw["item_id"]), "sku_id": str(sku["SkuId"]),
                          "seller_sku": str(sku.get("SellerSku") or ""), "spu": str((raw.get("attributes") or {}).get("name") or raw["item_id"]),
                          "spec1": str(specs[0]) if specs else "", "spec2": str(specs[1]) if len(specs) > 1 else "",
                          "original_price": numeric(sku.get("price")), "price": numeric(sku.get("special_price")),
                          "discount": None, "purchase_limit": None,
                          "start": str(sku.get("special_from_date") or ""), "end": str(sku.get("special_to_date") or "")})
        name = str((raw.get("attributes") or {}).get("name") or raw["item_id"])
        return {"external_id": str(raw["item_id"]), "name": name[:200], "status": "configured", "kind": "FIXED_PRICE", "product_level": "VARIATION", "start": None, "end": None}, items

    def detail(self, external_id):
        if not str(external_id).isdigit():
            raise ValidationError("平台活动标识无效。")
        if self.platform == "lazada":
            return self.lazada_detail(self.call("/product/item/get", query={"item_id": external_id}))
        if self.platform == "tiktok":
            data = self.call(TK_BASE + "/" + external_id)
            if str(data.get("id", data.get("activity_id", external_id))) != external_id:
                raise ValidationError("平台返回了其他活动的数据。")
            raw = data.get("products")
            if not isinstance(raw, list):
                if data.get("status") == "EXPIRED" and type(data.get("end_time")) is int and data["end_time"] < int(time.time()) - 180 * 86400:
                    return {**normalized_activity({**data, "id": external_id}, self.platform), "items_available": False}, []
                raise ValidationError("活动商品不可读取；可能超出平台历史保留范围。")
            # Never silently accept a truncated activity product collection.
            if data.get("next_page_token") or int(data.get("total_count", len(raw))) > len(raw):
                raise ValidationError("活动商品响应不完整；未保存部分商品。")
            items = normalized_items(raw, self.platform)
            if data.get("product_level") == "PRODUCT":
                items = normalized_items([{**p, "skus": [], "id": p["id"]} for p in raw], self.platform)
                for item in items:
                    item["sku_id"] = "0"
            self.enrich(items)
            return normalized_activity({**data, "id": external_id}, self.platform), items
        all_items, seen = [], set()
        first = None
        for page in range(1, MAX_PAGES + 1):
            data = self.call("/api/v2/discount/get_discount", query={"discount_id": external_id, "page_no": page, "page_size": 100})
            if str(data.get("discount_id", external_id)) != external_id:
                raise ValidationError("平台返回了其他活动的数据。")
            first = first or data
            raw = data.get("item_list")
            if not isinstance(raw, list):
                # Shopee can return only metadata for ended historical activities.
                # A missing collection is unavailable, never an empty collection.
                if (page == 1 and "item_list" not in data and data.get("more") is False
                        and normalize_status(data.get("status")) == "expired"
                        and type(data.get("end_time")) is int and 0 < data["end_time"] < int(time.time())):
                    return {**normalized_activity({**data, "discount_id": external_id}, self.platform), "items_available": False}, []
                raise ValidationError("活动商品响应不完整。")
            for item in normalized_items(raw, self.platform):
                key = (item["product_id"], item["sku_id"])
                if key in seen:
                    raise ValidationError("活动商品跨页重复；未保存部分商品。")
                seen.add(key)
                all_items.append(item)
            if len(all_items) > MAX_ITEMS:
                raise ValidationError("单活动SKU超过安全上限。")
            more = data.get("more")
            if more is False or (more is None and len(raw) < 100):
                metadata = normalized_activity({**first, "discount_id": external_id}, self.platform)
                try:
                    self.enrich(all_items)
                except CatalogueShapeMismatch:
                    if metadata["status"] != "expired" or type(metadata["end"]) is not int or not 0 < metadata["end"] < int(time.time()):
                        raise
                    return {**metadata, "items_available": False}, []
                return metadata, all_items
            if more is not True or not raw:
                raise ValidationError("活动商品分页不完整。")
        raise ValidationError("活动商品分页超过安全上限。")

    def enrich(self, items):
        # Sync-only cache: exact store/SKU catalogue fields, never promotion prices.
        cache = self.enrichment_cache
        if cache is None:
            return self._enrich(items)
        fields = ("spu", "seller_sku", "spec1", "spec2")
        for item in items:
            cached = cache.get((item["product_id"], item["sku_id"]))
            if cached:
                for field in fields:
                    if not item.get(field):
                        item[field] = cached[field]
        # The normal reader still refreshes any missing price; no price enters the cache.
        self._enrich(items)
        for item in items:
            key = (item["product_id"], item["sku_id"])
            cache.pop(key, None)
            cache[key] = {field: item.get(field) for field in fields}
            if len(cache) > 2000:
                del cache[next(iter(cache))]

    def _enrich(self, items):
        """Hydrate only selected activity products; never enumerate a whole shop catalogue."""
        ids = list(dict.fromkeys(i["product_id"] for i in items if not i.get("spu") or i.get("original_price") is None or (i["sku_id"] != "0" and not i.get("spec1"))))
        if self.platform == "shopee":
            for offset in range(0, len(ids), 50):
                requested = ids[offset:offset + 50]
                data = self.call("/api/v2/product/get_item_base_info", query={"item_id_list": ",".join(requested)})
                products = data.get("item_list")
                if not isinstance(products, list) or {str(p.get("item_id")) for p in products} != set(requested):
                    raise ValidationError("活动商品基础信息不完整；未保存部分来源。")
                for product in products:
                    pid = str(product["item_id"])
                    selected = [i for i in items if i["product_id"] == pid]
                    models, tiers = {}, []
                    if any(i["sku_id"] != "0" for i in selected):
                        model_data = self.call("/api/v2/product/get_model_list", query={"item_id": pid})
                        if not isinstance(model_data.get("model"), list):
                            raise ValidationError("商品规格基础信息不完整。")
                        models = {str(m["model_id"]): m for m in model_data["model"]}
                        tiers = model_data.get("tier_variation") or []
                    for item in selected:
                        model = models.get(item["sku_id"], {})
                        if item["sku_id"] != "0" and not model:
                            raise ValidationError("指定规格不属于该店铺商品。")
                        if item["sku_id"] == "0" and product.get("has_model"):
                            raise CatalogueShapeMismatch("多规格商品必须指定平台规格ID。")
                        item["spu"] = str(product.get("item_sku") or item["spu"])
                        item["seller_sku"] = str(model.get("model_sku") or item["seller_sku"] or (product.get("item_sku") if item["sku_id"] == "0" else "") or "")
                        prices = model.get("price_info") or product.get("price_info") or []
                        if item["original_price"] is None and prices:
                            item["original_price"] = numeric(prices[0].get("original_price"))
                        tier_index = model.get("tier_index") or []
                        for n in range(min(2, len(tier_index), len(tiers))):
                            options = tiers[n].get("option_list") or []
                            index = tier_index[n]
                            if type(index) is int and 0 <= index < len(options):
                                option = options[index]
                                item[f"spec{n+1}"] = str(option.get("option") or "") if isinstance(option, dict) else str(option)
        elif self.platform == "tiktok":
            for pid in ids:
                product = self.call("/product/202309/products/" + pid)
                models = {str(m.get("id")): m for m in product.get("skus", [])}
                for item in (i for i in items if i["product_id"] == pid):
                    if item["sku_id"] == "0":
                        skus = list(models.values())
                        item["seller_sku"] = str(product.get("seller_sku") or (skus[0].get("seller_sku") if skus else "") or "")
                        prices = [Decimal(numeric((m.get("price") or {}).get("amount"))) for m in skus if (m.get("price") or {}).get("amount") is not None]
                        if item["original_price"] is None and prices:
                            item["original_price"] = str(min(prices))
                        continue
                    model = models.get(item["sku_id"])
                    if model is None:
                        raise ValidationError("活动SKU未在店铺商品中找到。")
                    item["seller_sku"] = str(model.get("seller_sku") or item["seller_sku"])
                    attrs = model.get("sales_attributes") or []
                    for n, attribute in enumerate(attrs[:2]):
                        item[f"spec{n+1}"] = str(attribute.get("value_name") or attribute.get("value") or "")
                    if item["original_price"] is None:
                        item["original_price"] = numeric((model.get("price") or {}).get("amount"))

    def write(self, target):
        external = target.get("external_id", "")
        op, after = target["op"], target.get("after", {})
        if self.platform == "lazada":
            if op != "price" or (not after.get("start") and target["before"].get("start")) or (not after.get("end") and target["before"].get("end")):
                raise ValidationError("LZ不支持清空已有日期或活动级操作。")
            sku = {"ItemId": target["product_id"], "SkuId": target["sku_id"], "SellerSku": target["seller_sku"], "SalePrice": after["price"]}
            for field, key in (("SaleStartDate", "start"), ("SaleEndDate", "end")):
                if after.get(key):
                    sku[field] = after[key]
            return self.call("/product/price_quantity/update", "POST", body={"Request": {"Product": {"Skus": {"Sku": [sku]}}}}, write=True)
        if self.platform == "shopee":
            path = "/api/v2/discount/"
            if op in {"price", "add"}:
                item = {"item_id": int(target["product_id"])}
                if str(target["sku_id"]) != "0":
                    item["model_list"] = [{"model_id": int(target["sku_id"]), "model_promotion_price": float(after["price"])}]
                else:
                    item["item_promotion_price"] = float(after["price"])
                if after.get("purchase_limit") is not None:
                    item["purchase_limit"] = after["purchase_limit"]
                data = self.call(path + ("add_discount_item" if op == "add" else "update_discount_item"), "POST", body={"discount_id": int(external), "item_list": [item]}, write=True)
                if data.get("error_list"):
                    raise PlatformFailure("平台拒绝该商品或规格修改。")
                return data
            if op == "remove":
                return self.call(path + "delete_discount_item", "POST", body={"discount_id": int(external), "item_id": int(target["product_id"]), "model_id": int(target["sku_id"])}, write=True)
            if op == "create":
                return self.call(path + "add_discount", "POST", body={"discount_name": after["name"], "start_time": after["start"], "end_time": after["end"]}, write=True)
            if op == "metadata":
                return self.call(path + "update_discount", "POST", body={"discount_id": int(external), **{"discount_name" if k == "name" else k + "_time": v for k, v in after.items() if k in {"name", "start", "end"}}}, write=True)
            return self.call(path + ("end_discount" if op == "end" else "delete_discount"), "POST", body={"discount_id": int(external)}, write=True)
        base = TK_BASE + "/" + external
        if op in {"price", "add"}:
            field = "discount" if target.get("kind") == "DIRECT_DISCOUNT" else "activity_price_amount"
            value = after.get("discount") if field == "discount" else after["price"]
            sku = {"id": target["sku_id"], field: value}
            if after.get("purchase_limit") is not None:
                sku["quantity_per_user"] = after["purchase_limit"]
            product = {"id": target["product_id"], "skus": [sku]} if target.get("product_level") == "VARIATION" else {"id": target["product_id"], **{k: v for k, v in sku.items() if k != "id"}}
            return self.call(base + "/products", "PUT", body={"products": [product]}, write=True)
        if op == "remove":
            body = {"sku_ids": [target["sku_id"]]} if target.get("product_level") == "VARIATION" else {"product_ids": [target["product_id"]]}
            return self.call(base + "/products", "DELETE", body=body, write=True)
        if op == "create":
            return self.call(TK_BASE, "POST", body={"title": after["name"], "begin_time": after["start"], "end_time": after["end"], "activity_type": "FIXED_PRICE", "product_level": "VARIATION"}, write=True)
        if op == "metadata":
            return self.call(base, "PUT", body={"title" if k == "name" else "begin_time" if k == "start" else "end_time": v for k, v in after.items() if k in {"name", "start", "end"}}, write=True)
        return self.call(base + "/deactivate", "POST", body={}, write=True)
