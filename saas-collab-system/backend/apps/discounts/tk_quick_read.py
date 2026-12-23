"""Bounded TikTok quick directory and current Seller SKU identity reads."""
import time
import uuid

from django.db import transaction
from rest_framework.exceptions import ValidationError

from .domain import matches, text, observe
from .models import Activity
from .provider import MAX_ITEMS, TK_BASE, normalized_activity


def refresh_headers(store, adapter):
    seen, headers, cursor = set(), {}, ""
    fields = ("name", "kind", "status", "start", "end", "product_level")
    for _ in range(100):
        data = adapter.call(TK_BASE + "/search", "POST", body={"page_size": 100, **({"page_token": cursor} if cursor else {})})
        rows = data.get("activities")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValidationError("活动目录响应不完整。")
        for row in rows:
            metadata = normalized_activity(row, "tiktok")
            key = metadata["external_id"]
            if not key.isdigit() or key in seen or len(seen) >= MAX_ITEMS:
                raise ValidationError("活动目录重复或超过安全上限。")
            seen.add(key)
            if metadata["status"] != "ongoing" or metadata["kind"] != "FIXED_PRICE":
                continue
            if len(headers) >= 200:
                raise ValidationError("进行中活动超过200项，请缩小范围。")
            headers[key] = {k: metadata[k] for k in fields}
        next_cursor = str(data.get("next_page_token") or "")
        if not next_cursor:
            if type(data.get("total_count")) is int and data["total_count"] != len(seen):
                raise ValidationError("活动目录总数与分页不一致。")
            # Never hold a DB lock across platform requests or publish a partial directory.
            with transaction.atomic():
                existing = {obj.external_id: obj for obj in Activity.objects.select_for_update().filter(
                    tenant_id=store.tenant_id, store=store, platform="tiktok", external_id__in=list(headers))}
                new, changed = [], []
                for key, values in headers.items():
                    obj = existing.get(key)
                    if obj is None:
                        new.append(Activity(tenant_id=store.tenant_id, store=store, platform="tiktok", external_id=key,
                                            items_available=False, revision="", generation=uuid.uuid4(), **values))
                    elif any(getattr(obj, k) != value for k, value in values.items()):
                        for k, value in values.items():
                            setattr(obj, k, value)
                        changed.append(obj)
                Activity.objects.bulk_create(new, batch_size=50)
                Activity.objects.bulk_update(changed, fields, batch_size=50)
            return set(headers)
        if not rows or next_cursor == cursor:
            raise ValidationError("活动目录分页游标无效。")
        cursor = next_cursor
    raise ValidationError("活动目录超过分页安全上限。")


def catalogue(adapter, rules, state, save):
    """Stream the product index; retain only rule-matched identity pairs."""
    by_prefix = {}
    for rule in rules:
        by_prefix.setdefault(text(rule.get("spu")).partition("-")[0], []).append(rule)
    index = state.setdefault("tk_catalogue", {"cursor": "", "seen": [], "targets": [], "pages": 0, "complete": False})
    evidence = state.setdefault("evidence", {"gap": bool(index["pages"])})
    while not index["complete"]:
        if index["pages"] >= 100:
            raise ValidationError("商品索引超过10000项安全上限。")
        query = {"page_size": 100, **({"page_token": index["cursor"]} if index["cursor"] else {})}
        data = adapter.call("/product/202309/products/search", "POST", query=query, body={"status": "ALL"})
        products = data.get("products")
        if not isinstance(products, list) or len(products) > 100:
            raise ValidationError("商品索引响应不完整。")
        seen = set(index["seen"])
        targets = list(index["targets"])
        for product in products:
            pid = str(product.get("id") or "")
            skus = product.get("skus")
            if not pid.isdigit() or pid in seen or not isinstance(skus, list):
                raise ValidationError("商品索引身份或分页不完整。")
            seen.add(pid)
            if len(seen) > MAX_ITEMS:
                raise ValidationError("商品索引超过10000项安全上限。")
            if not skus:
                evidence["gap"] = True
            sku_ids = set()
            for sku in skus:
                sid = str(sku.get("id") or "")
                if not sid.isdigit() or sid in sku_ids or not isinstance(sku.get("seller_sku"), str):
                    raise ValidationError("商品索引缺少唯一SKU及Seller SKU字段。")
                sku_ids.add(sid)
                prefix = text(sku["seller_sku"]).partition("-")[0]
                observe(evidence, by_prefix.get(prefix, ()), sku, "tiktok")
                if any(matches(rule, sku, "tiktok") for rule in by_prefix.get(prefix, ())):
                    targets.append({"product_id": pid, "sku_id": sid, "seller_sku": sku["seller_sku"]})
                    if len(targets) > 2000:
                        raise ValidationError("匹配商品索引超过2000项，请缩小范围。")
        cursor = str(data.get("next_page_token") or "")
        if cursor and (not products or cursor == index["cursor"]):
            raise ValidationError("商品索引分页游标无效。")
        if not cursor and type(data.get("total_count")) is int and data["total_count"] != len(seen):
            raise ValidationError("商品索引总数与分页不一致。")
        index.update(cursor=cursor, seen=sorted(seen), targets=targets, pages=index["pages"] + 1, complete=not cursor)
        save()
    evidence["catalogue"] = True
    return index["targets"]


def detail(adapter, external_id, identities):
    expected = {(x["product_id"], x["sku_id"]): x["seller_sku"].strip() for x in identities}
    # One quick-read pass may select several activities containing the same SKU.
    # Keep only labels, scoped to the exact live catalogue and adapter.
    previous = getattr(adapter, "enrichment_cache", None)
    now = time.monotonic()
    if getattr(adapter, "_tk_pass", None) is not identities or now >= adapter._tk_until:
        adapter._tk_pass = identities
        adapter._tk_until = now + 30
        adapter._tk_labels = {}
    adapter.enrichment_cache = adapter._tk_labels
    adapter.strict_current_targets = True
    try:
        metadata, items = adapter.detail_for_targets(external_id, identities)
        for item in items:
            if item["seller_sku"].strip() != expected[(item["product_id"], item["sku_id"])]:
                raise ValidationError("商品索引与当前Seller SKU身份已变化，请重新预览。")
        return metadata, items
    finally:
        adapter.strict_current_targets = False
        adapter.enrichment_cache = previous
