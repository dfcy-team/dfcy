"""Marketplace review contracts. Reply requests never retry on transport errors."""
import hashlib
import hmac
import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from datetime import UTC, datetime, timedelta
from itertools import islice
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


def image(url):
    from urllib.parse import urlparse
    if not isinstance(url, str):
        return ""
    try:
        parsed = urlparse(url)
        if (parsed.scheme == "https" and not parsed.username and parsed.port in (443, None)
                and (parsed.hostname or "").endswith((".susercontent.com", ".slatic.net", ".shopee.ph",
                                                      ".shopee.com", ".lazada.com", ".alicdn.com"))):
            return url
    except ValueError:
        pass
    return ""


def video_urls(items):
    if not isinstance(items, list):
        return []
    return list(dict.fromkeys(url for item in items if (
        url := image(item.get("video_url") if isinstance(item, dict) else item))))


def shopee_rows(client):
    cursor = ""
    seen = set()
    while cursor not in seen:
        seen.add(cursor)
        data = client._request("/api/v2/product/get_comment", {"cursor": cursor, "page_size": 50})["response"]
        for row in data["item_comment_list"]:
            reply = (row.get("comment_reply") or {}).get("reply", "")
            yield str(row["comment_id"]), dict(
                order_ref=str(row.get("order_sn") or "") or None,
                product=str(row["item_id"]), sku=row.get("model_sku") or order_sku(
                    client.authorization.store, row.get("order_sn"), row["item_id"]),
                stars=int(row["rating_star"]), text=row.get("comment") or "",
                videos=video_urls((row.get("media") or {}).get("video_url_list") or row.get("video_url_list")),
                images=(row.get("media") or {}).get("image_url_list") or row.get("image_url_list") or [], posted=datetime.fromtimestamp(row["create_time"], UTC),
                reply_restricted=bool(row.get("hidden") or row.get("editable") is False) if not reply else False,
                replied=True if reply else None if row.get("hidden") or row.get("editable") is False else False, response=reply,
            )
        if data["more"] is False:
            return
        cursor = data["next_cursor"]
    raise ReviewUnavailable("平台分页游标重复")


class _LazadaReviewReads:
    """One sync only. Leave the original client and all reply calls untouched."""

    def __init__(self, client):
        self._custody = client.custody
        self._http = client.http
        self._values = {}
        self._lock = Lock()
        self._gate = Lock()
        self._admission = Lock()
        self._next_start = 0
        self._spacing = 0.25

    def _resolve(self, kind, key, loader):
        with self._lock:
            entry = self._values.get(kind)
            if entry is None or entry[0] != key or time.monotonic() >= entry[1]:
                value = loader(key)
                entry = self._values[kind] = (key, time.monotonic() + 30, value)
            return entry[2]

    def retrieve_secret(self, key):
        return self._resolve("secret", key, self._custody.retrieve_secret)

    def retrieve_access_token(self, key):
        return self._resolve("access", key, self._custody.retrieve_access_token)

    def defer(self, delay):
        with self._gate:
            self._spacing = min(1.0, self._spacing * 1.5)
            self._next_start = max(self._next_start, time.monotonic() + delay)

    def request(self, *args, **kwargs):
        # Serialize starts without blocking an in-flight request from extending the cooldown.
        with self._admission:
            while True:
                with self._gate:
                    deadline = self._next_start
                pause = deadline - time.monotonic()
                if pause > 0:
                    time.sleep(pause)
                with self._gate:
                    if self._next_start > deadline:
                        continue
                    self._next_start = time.monotonic() + self._spacing
                    break
        return self._http.request(*args, **kwargs)


def lazada_rows(client, store, since, window=None, metrics=None):
    client = copy(client)
    reads = _LazadaReviewReads(client)
    client.custody = client.http = reads
    try:
        yield from _lazada_rows(client, store, since, window, metrics if metrics is not None else {})
    finally:
        reads._values.clear()


def _lazada_rows(client, store, since, window, metrics):
    end = timezone.now()
    start = max(since - timedelta(minutes=5), end - timedelta(days=7)) if since else end - timedelta(days=7)
    if window:
        start, end = window[0], min(window[1], end)
    products = SalesOrderItem.objects.filter(sales_order__store=store, sales_order__tenant=store.tenant)
    items = list(products.exclude(platform_product_id="").order_by().values_list("platform_product_id", flat=True).distinct())

    metrics.update(products=len(items), history_calls=0, detail_calls=0, limits=0,
                   requested_from=start.isoformat(), requested_until=end.isoformat())
    if since and since < start:
        metrics.update(gap_from=since.isoformat(), gap_until=start.isoformat())
    retries_left = 5
    retry_lock = Lock()

    def read_page(path, query):
        nonlocal retries_left
        for delay in (2, 4, 0):
            try:
                with retry_lock:
                    metrics["history_calls" if "item_id" in query else "detail_calls"] += 1
                return client._request(path, query)
            except ValidationError as error:
                if getattr(error, "controlled_code", None) != "ApiCallLimit":
                    raise
                with retry_lock:
                    metrics["limits"] += 1
                    if not delay or not retries_left:
                        raise ReviewUnavailable("Lazada 评论接口限流，请稍后同步") from None
                    retries_left -= 1
                client.http.defer(delay)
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
        seen = set()
        remaining = iter(items)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            active = deque(pool.submit(history, item) for item in islice(remaining, workers))
            while active:
                pages = active.popleft().result()
                for item in islice(remaining, 1):
                    active.append(pool.submit(history, item))
                for ids in pages:
                    for review_id in ids:
                        key = str(review_id)
                        if key in seen:
                            continue
                        seen.add(key)
                        pending.append(review_id)
                        if len(pending) == 10:
                            yield pending
                            pending = []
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
            can_reply = {"true": True, "false": False}.get(str(row.get("can_reply")).lower())
            yield str(row["id"]), dict(
                order_ref=str(row.get("order_id") or "") or None,
                product=str(row["product_id"]), stars=int(row["ratings"]["product_rating"]),
                sku=order_sku(store, row.get("order_id"), row["product_id"]),
                videos=video_urls(row.get("review_videos")),
                text=row.get("review_content") or "", images=row.get("review_images") or [],
                posted=datetime.fromtimestamp(int(row["submit_time"])/1000, UTC),
                reply_restricted=not can_reply if can_reply is not None and not reply else None,
                replied=True if reply else False if can_reply is True else None, response=reply,
            )



def verify_remote(client, review):
    """Read only. Missing, changed or ambiguous platform records stop confirmation."""
    if review.platform == "shopee":
        for key, row in shopee_rows(client):
            if key == review.external_id:
                if (row["replied"] is False and row["product"] == review.product
                        and row["stars"] == review.stars and row["text"] == review.text
                        and row["order_ref"] == review.order_ref
                        and int(row["posted"].timestamp()) == int(review.posted.timestamp())
                        and row["images"] == review.images and (row["videos"] or []) == (review.videos or [])):
                    return
                break
    elif review.platform == "lazada" and review.external_id.isdecimal():
        result = client._request("/rest/review/seller/list/v2", {"id_list": json.dumps([int(review.external_id)])})
        rows = result["data"]["review_list"]
        if len(rows) == 1:
            item = rows[0]
            if (str(item["id"]) == review.external_id and item["review_type"] == "PRODUCT_REVIEW"
                    and str(item.get("can_reply")).lower() == "true" and not item.get("seller_reply")
                    and str(item["product_id"]) == review.product and int(item["ratings"]["product_rating"]) == review.stars
                    and (item.get("review_content") or "") == review.text
                    and (str(item.get("order_id") or "") or None) == review.order_ref
                    and datetime.fromtimestamp(int(item["submit_time"])/1000, UTC) == review.posted
                    and (item.get("review_images") or []) == review.images
                    and video_urls(item.get("review_videos")) == (review.videos or [])):
                return
    raise ReviewUnavailable("平台评价已变化、不可回复或无法核实，请重新同步")


def post_reply(client, review, content, *, operator, automatic, proof=""):
    from .delivery import eligible_since, current_activation
    from .alerts import eligible
    from .rules import OUTBOUND_ALLOWED
    if (not OUTBOUND_ALLOWED or not eligible(review.store, operator.pk)
            or not current_activation(review.store, "auto" if automatic else "manual")):
        raise ReviewUnavailable("评论外发关闭")
    if automatic:
        if not eligible_since(review.store, "auto", review):
            raise ReviewUnavailable("历史评价禁止自动回复")
    else:
        from .service import verify_confirmation
        verify_confirmation(review, operator, content, client, proof)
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
