"""Marketplace review contracts. Reply requests never retry on transport errors."""
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Lock

from django.db import connections
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.commerce.models import SalesOrderItem
from apps.integrations.models import MarketplaceStoreAuthorization, marketplace_authorization_api_type
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.production_settings import get_runtime_platform_config
from apps.integrations.readonly_clients import (
    LazadaReadonlyClient, ShopeeReadonlyClient, _lazada_api_host, _lazada_sign, _query_url,
)


class ReviewUnavailable(Exception):
    pass


def client_for(store):
    platform = store.platform.platform_type
    if platform not in ("shopee", "lazada"):
        raise ReviewUnavailable("TikTok Shop 卖家评论接口尚未核实")
    bindings = MarketplaceStoreAuthorization.objects.select_related("integration_config").filter(
        tenant_id=store.tenant_id, store=store, platform=platform, status="active",
        integration_config__tenant_id=store.tenant_id, integration_config__platform=platform,
    )
    active = [a for a in bindings if marketplace_authorization_api_type(a.integration_config) == "marketplace"]
    if len(active) != 1:
        raise ReviewUnavailable("请检查店铺授权")
    auth = active[0]
    cls = ShopeeReadonlyClient if platform == "shopee" else LazadaReadonlyClient
    return cls(auth.integration_config, auth, http_client=PlatformHttpClient(max_retries=0))


def order_sku(store, order_id, item_id):
    if not order_id:
        return ""
    matches = list(SalesOrderItem.objects.filter(
        sales_order__tenant_id=store.tenant_id, sales_order__platform_id=store.platform_id,
        sales_order__store_id=store.pk, sales_order__external_order_id=str(order_id),
        platform_product_id=str(item_id),
    ).exclude(seller_sku="").order_by().values_list("seller_sku", flat=True).distinct()[:2])
    return matches[0] if len(matches) == 1 else ""


def shopee_rows(client):
    cursor = ""
    seen = set()
    while cursor not in seen:
        seen.add(cursor)
        data = client._request("/api/v2/product/get_comment", {"cursor": cursor, "page_size": 50})["response"]
        for row in data["item_comment_list"]:
            reply = (row.get("comment_reply") or {}).get("reply", "")
            yield str(row["comment_id"]), dict(
                product=str(row["item_id"]), sku=row.get("model_sku") or order_sku(
                    client.authorization.store, row.get("order_sn"), row["item_id"]),
                stars=int(row["rating_star"]), text=row.get("comment") or "",
                images=(row.get("media") or {}).get("image_url_list") or row.get("image_url_list") or [], posted=datetime.fromtimestamp(row["create_time"], UTC),
                replied=True if reply else None if row.get("hidden") or row.get("editable") is False else False, response=reply,
            )
        if data["more"] is False:
            return
        cursor = data["next_cursor"]
    raise ReviewUnavailable("平台分页游标重复")


def lazada_rows(client, store, since):
    end = timezone.now()
    start = max(since - timedelta(minutes=5), end - timedelta(days=7)) if since else end - timedelta(days=7)
    products = SalesOrderItem.objects.filter(sales_order__store=store, sales_order__tenant=store.tenant)
    items = list(products.exclude(platform_product_id="").order_by().values_list("platform_product_id", flat=True).distinct())

    retries_left = 5
    retry_lock = Lock()

    def read_page(path, query):
        nonlocal retries_left
        for delay in (2, 4, 0):
            try:
                return client._request(path, query)
            except ValidationError as error:
                if getattr(error, "controlled_code", None) != "ApiCallLimit":
                    raise
                with retry_lock:
                    if not delay or not retries_left:
                        raise ReviewUnavailable("Lazada 评论接口限流，请稍后同步") from None
                    retries_left -= 1
                time.sleep(delay)

    def history(item):
        try:
            return list(history_pages(item))
        finally:
            connections.close_all()

    def history_pages(item):
        for page in range(1, 51):
            query = dict(item_id=item, current=page, start_time=int(start.timestamp()*1000), end_time=int(end.timestamp()*1000))
            result = read_page("/rest/review/seller/history/list", query)
            data = result["data"]
            if "id_list" not in data:
                if (result.get("success") is True and page == 1 and data.get("current") == page
                        and data.get("page_size", 0) > 0 and data.get("total", 0) == 0):
                    break
                raise ReviewUnavailable("平台评论分页数据不完整")
            yield data["id_list"]
            if page * data["page_size"] >= data["total"]:
                break
        else:
            raise ReviewUnavailable("评论超过平台分页上限")

    # Keep details, SKU lookups and writes on the task thread.
    def batches():
        workers = 4
        pending = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(items), workers):
                for pages in pool.map(history, items[i:i + workers]):
                    for ids in pages:
                        pending.extend(ids)
                        while len(pending) >= 10:
                            yield pending[:10]
                            del pending[:10]
        if pending:
            yield pending

    for ids in batches():
        result = read_page("/rest/review/seller/list/v2", {"id_list": json.dumps(ids)})
        rows = result["data"]["review_list"]
        if {str(row["id"]) for row in rows} != set(map(str, ids)):
            raise ReviewUnavailable("平台评论详情不完整")
        for row in rows:
            if row["review_type"] != "PRODUCT_REVIEW":
                continue
            reply = row.get("seller_reply") or ""
            yield str(row["id"]), dict(
                product=str(row["product_id"]), stars=int(row["ratings"]["product_rating"]),
                sku=order_sku(store, row.get("order_id"), row["product_id"]),
                text=row.get("review_content") or "", images=row.get("review_images") or [],
                posted=datetime.fromtimestamp(row["submit_time"]/1000, UTC),
                replied=True if reply else False if row["can_reply"] is True else None, response=reply,
            )



def post_reply(client, review, content):
    auth, config = client.authorization, client.config
    client.preflight()
    if (auth.store_id != review.store_id or auth.platform != review.platform or
            auth.platform_store_id != review.shop or auth.status != "active" or
            (auth.expires_at and auth.expires_at <= timezone.now())):
        raise ReviewUnavailable("店铺授权已变化，请重新同步")
    runtime = get_runtime_platform_config(auth.platform)
    access = client.custody.retrieve_access_token(auth.token_id)
    timestamp = int(timezone.now().timestamp())
    options = dict(retry=False, connect_timeout=config.connect_timeout_seconds, read_timeout=config.read_timeout_seconds)
    if auth.platform == "shopee":
        path = "/api/v2/product/reply_comment"
        partner = client.platform_config["partner_id"]
        key = client.custody.retrieve_secret(config.credential_id or client.platform_config["app_secret_reference"])
        base = f"{partner}{path}{timestamp}{access}{review.shop}"
        params = dict(partner_id=partner, timestamp=timestamp, access_token=access, shop_id=review.shop,
                      sign=hmac.new(key.encode(), base.encode(), hashlib.sha256).hexdigest())
        url = _query_url(runtime["api_host"].rstrip("/"), path, params)
        body = {"comment_list": [{"comment_id": int(review.external_id), "comment": content}]}
        result = client.http.request("POST", url, json_body=body, **options).json()
        if result.get("error"):
            return "rejected"
        row, = result["response"]["result_list"]
        if str(row["comment_id"]) != review.external_id or "fail_error" not in row:
            return "unknown"
        return "rejected" if row["fail_error"] else "sent"
    if auth.platform != "lazada":
        raise ReviewUnavailable("平台不支持回复")
    path = "/rest/review/seller/reply/add"
    host = _lazada_api_host(auth.region, runtime["api_host"])
    key = client.custody.retrieve_secret(auth.credential_id or config.credential_id)
    params = dict(app_key=client.platform_config.get("app_key") or runtime["app_id"], access_token=access,
                  timestamp=timestamp*1000, sign_method="sha256", id=review.external_id, content=content)
    params["sign"] = _lazada_sign(path, params, key)
    result = client.http.request("GET", _query_url(host, path, params), **options).json()
    if result.get("success") is False or result.get("error_code") or result.get("code") not in (None, 0, "0"):
        return "rejected"
    return "sent" if result.get("data") is True else "unknown"
