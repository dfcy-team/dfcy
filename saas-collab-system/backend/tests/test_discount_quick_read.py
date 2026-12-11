import uuid
from unittest.mock import patch

from django.test import override_settings

from tests.test_discounts import shop, authorize, item
from apps.discounts.models import Activity, Attempt, Batch, Item
from apps.discounts.provider import DiscountAdapter
from apps.discounts.quick_read import refresh_headers
from apps.discounts.services import run_batch
from apps.discounts.services import preview, submit
from apps.discounts.sync_state import store_sync_states


def test_scoped_rule_matches_seller_sku_not_product_link_spu(shop):
    _, store, _ = shop
    adapter = DiscountAdapter(store, "shopee")
    raw = {"discount_id": 4, "status": "ONGOING", "more": False, "item_list": [
        {"item_id": 1, "item_sku": "DIFFERENT-LINK", "model_list": [
            {"model_id": 11, "model_sku": "HY271-I", "model_name": "I", "model_original_price": 1200, "model_promotion_price": 500},
            {"model_id": 12, "model_sku": "OTHER-J", "model_name": "J", "model_original_price": 1200, "model_promotion_price": 500}]}]}
    with patch.object(adapter, "call", return_value=raw) as call:
        _, items = adapter.detail_for_rules("4", [{"spu": "HY271", "spec2": "I"}])
    assert [i["seller_sku"] for i in items] == ["HY271-I"]
    assert call.call_count == 1
    assert adapter.read_rules is None


def test_header_only_sync_keeps_existing_items_and_full_freshness_stale(shop):
    user, store, _ = shop
    authorize(user, store)
    old = Activity.objects.create(tenant=user.tenant, store=store, platform="shopee", external_id="4", name="old",
                                 status="ongoing", revision="keep", generation=uuid.uuid4())
    Item.objects.create(activity=old, **item("1"))
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="sync", request_id=uuid.uuid4())
    Attempt.objects.create(batch=batch, store=store, target={"op": "sync", "scope": "quick"})
    with patch.object(DiscountAdapter, "call", return_value={"discount_list": [{"discount_id": 4, "discount_name": "new", "status": "ONGOING"}], "more": False}) as call:
        run_batch(batch.pk)
    batch.refresh_from_db(); old.refresh_from_db()
    assert batch.status == "succeeded" and old.items.count() == 1 and old.revision == "keep"
    assert call.call_count == 1 and call.call_args.kwargs["query"]["discount_status"] == "ongoing"
    state = store_sync_states(user.tenant, "shopee", [store.pk])[store.pk]
    assert state["stale"] and state["last_success_at"] is None


def test_sync_polling_projects_progress_without_checkpoint_payload(shop):
    user, store, client = shop
    authorize(user, store)
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="sync", request_id=uuid.uuid4())
    Attempt.objects.create(batch=batch, store=store, target={"op": "sync", "activities": 2,
                          "checkpoint": {"items": [{"seller_sku": "PRIVATE_CHECKPOINT"}] * 100}})
    response = client.get(f"/api/internal/marketing/discounts/shopee/batches/{batch.pk}/")
    assert response.status_code == 200
    target = response.data["data"]["rows"][0]["target"]
    assert target["activities"] == 2 and "checkpoint" not in target


@override_settings(DISCOUNTS_LIVE_ENABLED=True)
def test_live_preview_and_scoped_execution_preserve_unrelated_cache(shop):
    user, store, _ = shop
    authorize(user, store)
    activity = Activity.objects.create(tenant=user.tenant, store=store, platform="shopee", external_id="4", name="test",
                                      status="ongoing", revision="keep", generation=uuid.uuid4())
    Item.objects.create(activity=activity, **item("99"))
    before = {**item("11"), "product_id": "1", "sku_id": "11", "seller_sku": "HY271-I", "spu": "DIFFERENT-LINK",
              "spec1": "", "spec2": "I", "original_price": "1200", "price": "500"}
    metadata = {"name": "test", "kind": "FIXED_PRICE", "status": "ongoing", "start": None, "end": None, "product_level": "VARIATION"}
    request = {"source": "quick", "configs": [{"store_id": store.pk, "activity_ids": [activity.pk], "spu": "HY271", "spec2": "I", "price": "600"}]}
    with patch.object(DiscountAdapter, "detail_for_rules", return_value=(metadata, [before])):
        result = preview(user, "shopee", request)
    assert result.targets[0]["source_scope"] == "quick" and result.targets[0]["status"] == "ready"
    with patch.object(DiscountAdapter, "detail_for_rules") as source_read, patch('apps.discounts.services.queue'):
        batch = submit(user, "shopee", result.pk, uuid.uuid4())
    source_read.assert_not_called()
    with patch.object(DiscountAdapter, "detail_for_targets", side_effect=[(metadata, [before]), (metadata, [{**before, "price": "600"}])]), \
            patch.object(DiscountAdapter, "write_prices", return_value=set()) as write:
        run_batch(batch.pk)
    assert batch.attempts.get().status == "succeeded"
    assert write.call_count == 1
    assert activity.items.count() == 1 and activity.items.get().seller_sku == item("99")["seller_sku"]
