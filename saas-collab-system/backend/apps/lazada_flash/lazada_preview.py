import json
from hashlib import sha256
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.common.responses import error_response, success_response
from apps.integrations.readonly_clients import LazadaReadonlyClient
from .lazada_views import FlashReadRejected, authorization, flash_read, lazada_store, rule_for
from .common import FlashView


def catalog(client, wanted):
    seen, found = set(), {}
    total = None
    limit = 20
    while total is None or len(seen) < total:
        try:
            response = flash_read(client, "/rest/products/get", {
                "filter": "live" if wanted is None else "all", "limit": limit, "offset": len(seen),
            })
        except OSError as exc:
            if limit != 20 or str(exc) != "platform response exceeded the approved size limit":
                raise
            limit = 10
            continue
        if str(response.get("code", "0")) != "0" or str(response.get("success", True)).lower() != "true":
            raise ValueError
        data = response["data"]
        if total is None:
            total = int(data["total_products"])
        if wanted is None and total == 0 and not data["products"]:
            break
        if total != int(data["total_products"]) or not data["products"]:
            raise ValueError
        for product in data["products"]:
            item = str(product["item_id"])
            if item in seen or len(seen) >= total:
                raise ValueError
            seen.add(item)
            for sku in product["skus"]:
                key = item, str(sku["SkuId"])
                if wanted is None or key in wanted:
                    if not all(value.isdecimal() for value in key):
                        raise ValueError
                    if key in found:
                        raise ValueError
                    found[key] = product["status"], sku
        if wanted is not None and len(found) == len(wanted):
            break
    return found


def exclusion(state, sku, rule, now, row):
    if state.lower() != "active" or sku["Status"].lower() != "active":
        return "商品或规格未上架"
    if row["available"] < rule.stock:
        return "库存不足"
    try:
        price = Decimal(str(sku.get("special_price")))
        if not price.is_finite() or price <= 0:
            return "促销价无效"
        for field in ("special_from_time", "special_to_time"):
            if sku.get(field):
                bound = datetime.fromisoformat(str(sku[field]))
                if bound.tzinfo is None:
                    bound = bound.replace(tzinfo=now.tzinfo)
                if field == "special_from_time" and now < bound:
                    return "促销未开始"
                if field == "special_to_time" and now >= bound:
                    return "促销已结束"
        amount = (price * (100 - rule.discount_percent) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not 0 < amount < price:
            return "折后价无效"
    except (ValueError, InvalidOperation):
        return "促销数据无效"
    row.update(promotion=str(price), price=str(amount), quantity=rule.stock)
    return ""


def preview(client, key, rule, now, *, require_finished=False, allow_catalog=False):
    if key == "catalog":
        if not allow_catalog:
            raise ValueError
        found = catalog(client, None)
        return dict(_prices(set(found), found, rule, now), source="catalog")
    response = flash_read(client, "/rest/promotion/storeflashsale/get", {"id": key})
    if str(response["success"]).lower() != "true" or str(response["data"]["id"]) != key:
        raise ValueError
    if require_finished and response["data"].get("status") != "FINISH":
        raise ValueError("source activity is not finished")
    source = response["data"].get("sku_model_list")
    if not source:
        if allow_catalog and response["data"].get("status") == "FINISH" and source in (None, []):
            return preview(client, "catalog", rule, now, allow_catalog=True)
        raise ValueError
    wanted = {(str(s["item_id"]), str(s["sku_id"])) for s in source}
    if not wanted or len(wanted) != len(source) or any(not i.isdigit() or not s.isdigit() for i, s in wanted):
        raise ValueError
    return _prices(wanted, catalog(client, wanted), rule, now)


def _prices(wanted, found, rule, now):
    rows = []
    for pair in sorted(wanted):
        row = {"item_id": pair[0], "sku_id": pair[1], "reason": "未找到对应规格"}
        if pair in found:
            state, sku = found[pair]
            row.update(seller_sku=sku["SellerSku"], available=int(sku["Available"]))
            row["reason"] = exclusion(state, sku, rule, now, row)
        rows.append(row)
    return {"rows": rows, "eligible": sum(not r["reason"] for r in rows),
            "discount": rule.discount_percent, "stock": rule.stock, "version": rule.version}


def snapshot(result):
    return sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()


class LazadaSkuPreview(FlashView):
    def get(self, request, store_id):
        store = lazada_store(request.user, store_id)
        allow_catalog = request.query_params.get("allow_catalog") == "1"
        pattern = r"^(?:[0-9]{1,24}|catalog)$" if allow_catalog else r"^[0-9]{1,24}$"
        key = serializers.RegexField(pattern).run_validation(request.query_params.get("activity_id"))
        auth = authorization(request, store)
        if str(auth.region).lower() != "ph":
            return error_response("UNSUPPORTED_REGION", "当前仅支持菲律宾站价格预览。", status=400)
        try:
            client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
            result = preview(client, key, rule_for(store), timezone.now().astimezone(ZoneInfo(store.timezone)),
                             allow_catalog=allow_catalog)
        except FlashReadRejected:
            raise
        except (ValidationError, KeyError, ValueError, TypeError, AttributeError, OSError):
            return error_response("LAZADA_SKU_FAILED", "活动或商品数据不完整，未生成预览。", status=502)
        return success_response(dict(result, snapshot=snapshot(result)))
