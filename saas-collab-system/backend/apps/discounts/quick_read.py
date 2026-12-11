"""Shopee quick pricing reads complete selected activities without shop-history sync."""
import uuid

from rest_framework.exceptions import ValidationError

from .domain import quick_targets
from .models import Activity
from .provider import DiscountAdapter, MAX_PAGES, normalized_activity


def refresh_headers(store, adapter):
    if adapter.platform == "tiktok":
        from .tk_quick_read import refresh_headers as tiktok_headers
        return tiktok_headers(store, adapter)
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        data = adapter.call("/api/v2/discount/get_discount_list", query={"discount_status": "ongoing", "page_no": page, "page_size": 100})
        rows, more = data.get("discount_list"), data.get("more")
        if not isinstance(rows, list) or len(rows) > 100 or type(more) is not bool or (more and not rows):
            raise ValidationError("进行中活动列表分页不完整。")
        for row in rows:
            metadata = normalized_activity(row, "shopee")
            if not metadata["status"]:
                metadata["status"] = "ongoing"
            key = metadata["external_id"]
            if not key or key == "None" or key in seen or len(seen) >= 200:
                raise ValidationError("进行中活动重复或超过200项，请缩小范围。")
            seen.add(key)
            # Metadata-only reads must not replace/delete item caches or freshness.
            Activity.objects.get_or_create(tenant_id=store.tenant_id, store=store, platform="shopee", external_id=key,
                defaults={**{k: metadata[k] for k in ("name", "kind", "status", "start", "end", "product_level")},
                          "items_available": False, "revision": "", "generation": uuid.uuid4()})
            Activity.objects.filter(tenant_id=store.tenant_id, store=store, platform="shopee", external_id=key).update(
                **{k: metadata[k] for k in ("name", "kind", "status", "start", "end", "product_level")})
        if not more:
            return seen
    raise ValidationError("进行中活动列表超过分页上限。")


def live_targets(configs, activities, stores):
    items = []
    for store in stores:
        adapter = DiscountAdapter(store, "shopee")
        selected = {key: row for key, row in activities.items() if row["store_id"] == store.pk}
        rules = [rule for rule in configs if rule["store_id"] == store.pk]
        for key, activity in selected.items():
            metadata, rows = adapter.detail_for_rules(activity["external_id"], rules)
            activity.update({k: metadata.get(k) for k in ("name", "kind", "status", "start", "end", "product_level")})
            items.extend({**row, "activity_id": key} for row in rows)
            if len(items) > 20000:
                raise ValidationError("来源候选超过20000个SKU，请缩小范围。")
    return [{**target, "source_scope": "quick"} for target in quick_targets(configs, activities, items, {s.pk: s for s in stores}, "shopee")]
