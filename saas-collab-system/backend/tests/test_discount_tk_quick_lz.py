import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import ValidationError
from django.test import override_settings

from tests.test_discounts import shop, item
from apps.discounts.models import Activity, Attempt, Batch, Item
from apps.discounts.provider import DiscountAdapter, TK_BASE
from apps.discounts.tk_quick_read import catalogue, detail, refresh_headers
from apps.discounts.preview_read import read, finish
from apps.discounts.sync_state import store_sync_states


def product(pid, *skus):
    return {"id": str(pid), "skus": [{"id": str(sid), "seller_sku": sku} for sid, sku in skus]}


def test_catalogue_streams_pages_and_resumes_without_duplicate_or_unbounded_payload():
    state = {}
    first = {"products": [product(1, (11, "OTHER-A"))], "next_page_token": "next", "total_count": 2}
    second = {"products": [product(2, (21, "HYYL312-C-120"))], "total_count": 2}
    adapter = SimpleNamespace(call=Mock(side_effect=[first, second]))
    class SliceEnded(Exception):
        pass
    with pytest.raises(SliceEnded):
        catalogue(adapter, [{"spu": "HYYL312", "spec2": "120"}], state, Mock(side_effect=SliceEnded))
    assert state["tk_catalogue"]["cursor"] == "next"
    assert state["tk_catalogue"]["targets"] == []
    rows = catalogue(adapter, [{"spu": "HYYL312", "spec2": "120"}], state, Mock())
    assert rows == [{"product_id": "2", "sku_id": "21", "seller_sku": "HYYL312-C-120"}]
    assert adapter.call.call_args.kwargs["query"]["page_token"] == "next"
    assert adapter.call.call_args.kwargs["body"] == {"status": "ALL"}
    assert catalogue(adapter, [], state, Mock()) == rows
    assert adapter.call.call_count == 2


@pytest.mark.parametrize("data", [
    {"products": [], "next_page_token": "x"},
    {"products": [product(1, (11, "ABC"))], "total_count": 2},
    {"products": [{"id": "1", "skus": [{"id": "11"}]}]},
    {"products": [product(1, (11, "ABC")), product(1, (12, "ABC"))]},
    {"products": [product(1, (11, "ABC"), (11, "ABC"))]},
])
def test_incomplete_catalogue_never_becomes_complete(data):
    state = {}
    with pytest.raises(ValidationError):
        catalogue(SimpleNamespace(call=Mock(return_value=data)), [{"spu": "ABC"}], state, Mock())
    assert not state["tk_catalogue"]["complete"]


def activity_data(skus):
    return {"id": "100", "title": "test", "status": "ONGOING", "activity_type": "FIXED_PRICE",
            "product_level": "VARIATION", "products": [{"id": "10", "skus": skus},
            {"id": "20", "skus": [{"id": "999", "activity_price_amount": "1"}]}]}


def test_targeted_detail_does_not_enrich_unrelated_stale_skus():
    adapter = DiscountAdapter(None, "tiktok")
    data = activity_data([{"id": "101", "activity_price_amount": "329"}])
    current = {"id": "10", "skus": [{"id": "101", "seller_sku": "HYYL312-C-120", "price": {"sale_price": "600"}}]}
    with patch.object(adapter, "call", side_effect=[data, current]) as calls:
        _, rows = detail(adapter, "100", [{"product_id": "10", "sku_id": "101", "seller_sku": "HYYL312-C-120"}])
    assert len(rows) == 1 and rows[0]["original_price"] == "600"
    assert [x.args[0] for x in calls.call_args_list] == [TK_BASE + "/100", "/product/202309/products/10"]
    assert adapter.read_targets is None and not adapter.strict_current_targets


@pytest.mark.parametrize("change", ["missing_sku", "wrong_product", "seller_sku_reused"])
def test_target_identity_changes_fail_closed(change):
    adapter = DiscountAdapter(None, "tiktok")
    current = {"id": "10", "skus": [{"id": "101", "seller_sku": "HYYL312-C-120", "price": {"sale_price": "600"}}]}
    if change == "missing_sku":
        current["skus"][0]["id"] = "102"
    elif change == "wrong_product":
        current["id"] = "20"
    else:
        current["skus"][0]["seller_sku"] = "HYYL067-C-120"
    with patch.object(adapter, "call", side_effect=[activity_data([{"id": "101", "activity_price_amount": "329"}]), current]):
        with pytest.raises(ValidationError):
            detail(adapter, "100", [{"product_id": "10", "sku_id": "101", "seller_sku": "HYYL312-C-120"}])
    assert adapter.read_targets is None and not adapter.strict_current_targets


def test_tk_directory_preserves_cache_and_full_freshness(shop):
    user, store, _ = shop
    old = Activity.objects.create(tenant=user.tenant, store=store, platform="tiktok", external_id="100", name="old",
        status="ongoing", revision="keep", generation=uuid.uuid4())
    Item.objects.create(activity=old, **item())
    adapter = DiscountAdapter(store, "tiktok")
    with patch.object(adapter, "call", return_value={"activities": [activity_data([])], "total_count": 1}) as call:
        headers = refresh_headers(store, adapter)
    old.refresh_from_db()
    assert headers == {"100"} and old.items.count() == 1 and old.revision == "keep"
    assert call.call_count == 1
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="tiktok", source="sync", request_id=uuid.uuid4())
    Attempt.objects.create(batch=batch, store=store, status="succeeded", target={"op": "sync", "scope": "quick"})
    state = store_sync_states(user.tenant, "tiktok", [store.pk])[store.pk]
    assert state["stale"] and state["last_success_at"] is None


def test_tk_async_read_expands_32_distinct_platform_skus_to_noop(shop):
    user, store, _ = shop
    old = Activity.objects.create(tenant=user.tenant, store=store, platform="tiktok", external_id="100", name="test",
        status="ongoing", revision="keep", generation=uuid.uuid4())
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="tiktok", source="preview_read", request_id=uuid.uuid4())
    sizes = [("120", 8, "329"), ("150", 8, "399"), ("180", 9, "439"), ("200", 7, "509")]
    configs = [{"store_id": store.pk, "activity_ids": [old.pk], "spu": "HYYL312", "spec1": "", "spec2": size, "price": price, "_row": i + 1} for i, (size, _, price) in enumerate(sizes)]
    selected = {str(old.pk): {"id": old.pk, "store_id": store.pk, "external_id": "100", "name": "test", "kind": "FIXED_PRICE", "status": "ongoing", "product_level": "VARIATION"}}
    attempt = Attempt.objects.create(batch=batch, store=store, target={"op": "preview_read", "configs": configs, "selected": selected})
    index_skus, promotion_skus, current_skus = [], [], []
    for size, count, price in sizes:
        for color in range(count):
            sid = str(1000 + len(index_skus));sku = f"HYYL312-C{color if size != '180' or color != 8 else 7}-{size}"
            index_skus.append({"id": sid, "seller_sku": sku})
            promotion_skus.append({"id": sid, "activity_price_amount": price})
            current_skus.append({"id": sid, "seller_sku": sku, "price": {"sale_price": "1200"}})
    adapter = DiscountAdapter(store, "tiktok")
    with patch.object(adapter, "call", side_effect=[{"products": [{"id": "10", "skus": index_skus}, product(20, (999, "HYYL067-C-120"))], "total_count": 2}, activity_data(promotion_skus), {"id": "10", "skus": current_skus}]) as calls:
        assert read(adapter, attempt)[0] == "succeeded"
    attempt.refresh_from_db();targets = attempt.target["preview_targets"]
    assert len(targets) == 32 and len({(x["product_id"], x["sku_id"]) for x in targets}) == 32
    assert all(x["status"] == "noop" and x["source_scope"] == "quick" for x in targets)
    assert [sum(x["rows"] == [i] for x in targets) for i in range(1, 5)] == [8, 8, 9, 7]
    assert calls.call_count == 3
    assert len(finish(batch).targets) == 32


def test_lz_pages_are_small_and_offset_matches_page_size():
    adapter = DiscountAdapter(None, "lazada")
    rows = [{"item_id": str(i), "skus": []} for i in range(20)]
    with patch.object(adapter, "call", side_effect=[{"products": rows, "total_products": 21}, {"products": [{"item_id": "20", "skus": []}], "total_products": 21}]) as calls:
        assert list(adapter.activities()) == []
    assert [c.kwargs["query"] for c in calls.call_args_list] == [
        {"filter": "all", "limit": 20, "offset": 0}, {"filter": "all", "limit": 20, "offset": 20}]


@override_settings(DISCOUNTS_LIVE_ENABLED=True)
def test_tk_ui_preview_is_async_and_request_identity_is_enforced(shop):
    user, store, client = shop
    store.platform.platform_type = "tiktok"
    store.platform.save(update_fields=["platform_type"])
    activity = Activity.objects.create(tenant=user.tenant, store=store, platform="tiktok", external_id="100", name="test",
        status="ongoing", revision="keep", generation=uuid.uuid4())
    request = {"request_id": str(uuid.uuid4()), "source": "quick", "configs": [{"store_id": store.pk,
        "activity_ids": [activity.pk], "spu": "HYYL312", "spec1": "", "spec2": "120", "price": "329"}]}
    with patch("apps.discounts.services.queue"):
        first = client.post("/api/internal/marketing/discounts/tiktok/preview/", request, format="json")
        same = client.post("/api/internal/marketing/discounts/tiktok/preview/", request, format="json")
        assert first.status_code == same.status_code == 202
        assert first.data["data"]["read_batch_id"] == same.data["data"]["read_batch_id"]
        request["configs"][0]["price"] = "330"
        changed = client.post("/api/internal/marketing/discounts/tiktok/preview/", request, format="json")
    assert changed.status_code == 400
    assert Batch.objects.exclude(source="preview_read").count() == 0
