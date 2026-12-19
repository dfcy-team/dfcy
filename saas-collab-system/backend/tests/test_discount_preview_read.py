import uuid
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.discounts.models import Attempt, Batch, Preview, StoreLease
from apps.discounts.preview_read import enqueue, preview_id
from apps.discounts.provider import DiscountAdapter, PlatformFailure
from apps.discounts.services import run_batch
from apps.discounts.sync_checkpoint import SyncSliceExpired
from tests.test_discounts import shop, authorize, activity, item, request_for


def prepared(shop):
    user, store, _ = shop
    authorize(user, store)
    selected = activity(store)
    request = request_for(store, selected)
    with patch("apps.discounts.services.queue"):
        batch = enqueue(user, "shopee", request, uuid.uuid4())
    return batch, selected, request


@pytest.mark.parametrize("platform", ["shopee", "tiktok", "lazada"])
@pytest.mark.parametrize("live", [True, False])
def test_retired_quick_preview_never_starts_a_read(shop, platform, live):
    user, store, client = shop
    store.platform.platform_type = platform
    store.platform.save(update_fields=["platform_type"])
    payload = {**request_for(store, activity(store)), "request_id": str(uuid.uuid4())}
    with override_settings(DISCOUNTS_LIVE_ENABLED=live), patch("apps.discounts.services.queue") as queue, \
            patch.object(DiscountAdapter, "call") as network:
        response = client.post(f"/api/internal/marketing/discounts/{platform}/preview/", payload, format="json")
    assert response.data["success"] is False
    assert response.data["code"] == "DISCOUNT_QUICK_PREVIEW_RETIRED"
    assert "复制" in response.data["message"] and "刷新" in response.data["message"]
    assert response.data["data"] is None
    network.assert_not_called()
    queue.assert_not_called()
    assert not Batch.objects.exists() and not Preview.objects.exists()


def test_old_quick_preview_cannot_bypass_confirmed_sheet(shop):
    batch, selected, _ = prepared(shop)
    metadata = {"external_id": selected.external_id, "name": "Synthetic", "kind": "FIXED_PRICE",
                "status": "ongoing", "start": selected.start, "end": selected.end, "product_level": "VARIATION"}
    with patch.object(DiscountAdapter, "detail_for_rules", return_value=(metadata, [item()])):
        run_batch(batch.pk)
    with patch("apps.discounts.views.submit", side_effect=AssertionError("unexpected submit")) as submit:
        response = shop[2].post("/api/internal/marketing/discounts/shopee/submit/",
            {"preview_id": str(preview_id(batch.pk)), "request_id": str(uuid.uuid4())}, format="json")
    submit.assert_not_called()
    assert response.data["code"] == "DISCOUNT_QUICK_PREVIEW_RETIRED"
    assert Batch.objects.count() == 1


def test_preview_progress_pages_ids_before_reading_large_checkpoints(shop):
    batch, _, _ = prepared(shop)
    first = batch.attempts.get()
    Attempt.objects.filter(pk=first.pk).update(target={**first.target, "checkpoint": {"large": "x" * 300000}})
    extra = Attempt.objects.create(batch=batch, store=shop[1], target={"op": "preview_read", "checkpoint": {"large": "y" * 300000}})
    with CaptureQueriesContext(connection) as queries:
        response = shop[2].get(f"/api/internal/marketing/discounts/shopee/batches/{batch.pk}/?page_size=1")
    data = response.data["data"]
    assert response.status_code == 200 and [r["id"] for r in data["rows"]] == [first.pk] and data["more"]
    assert "checkpoint" not in data["rows"][0]["target"]
    projection = [q["sql"] for q in queries if 'AS "public_target"' in q["sql"]]
    assert projection and all("ORDER BY" not in q.upper() for q in projection)
    response = shop[2].get(f"/api/internal/marketing/discounts/shopee/batches/{batch.pk}/?page_size=1&page=2")
    assert [r["id"] for r in response.data["data"]["rows"]] == [extra.pk]
    assert not response.data["data"]["more"]


def test_finished_read_creates_a_preview_without_changing_cached_prices(shop):
    batch, selected, _ = prepared(shop)
    metadata = {"external_id": selected.external_id, "name": "Synthetic", "kind": "FIXED_PRICE", "status": "ongoing",
                "start": selected.start, "end": selected.end, "product_level": "VARIATION"}
    with patch.object(DiscountAdapter, "detail_for_rules", return_value=(metadata, [item()])), \
            patch.object(DiscountAdapter, "write_prices") as write:
        run_batch(batch.pk)
    batch.refresh_from_db()
    result = Preview.objects.get(pk=preview_id(batch.pk))
    assert batch.status == "succeeded"
    assert result.targets[0]["status"] == "ready" and Decimal(result.targets[0]["after"]["price"]) == Decimal("10")
    assert result.request["_live_source"] is True
    assert str(selected.items.get().price) == "20.000000"
    assert batch.attempts.get().target.get("checkpoint") is None
    write.assert_not_called()
    response = shop[2].get(f"/api/internal/marketing/discounts/shopee/batches/{batch.pk}/")
    assert response.data["data"]["preview"]["id"] == str(result.pk)
    assert "preview_targets" not in response.data["data"]["rows"][0]["target"]


def test_preview_budget_resume_preserves_completed_sku_enrichment(shop):
    batch, selected, _ = prepared(shop)
    calls, pause = [], [False]

    def call(adapter, path, method="GET", **kwargs):
        if adapter.save_checkpoint:
            adapter.save_checkpoint()
        query = kwargs["query"]
        if path.endswith("get_discount"):
            calls.append(("discount", query["page_no"]))
            return {"discount_id": int(selected.external_id), "status": "ONGOING", "more": False,
                "item_list": [{"item_id": n, "model_list": [{"model_id": n * 11, "model_original_price": 100,
                    "model_promotion_price": 50}]} for n in [1, 2]]}
        if path.endswith("get_item_base_info"):
            ids = query["item_id_list"].split(",")
            return {"item_list": [{"item_id": int(n), "item_sku": "CATALOGUE-LINK", "has_model": True} for n in ids]}
        n = int(query["item_id"])
        calls.append(("model", n))
        if n == 2 and not pause[0]:
            pause[0] = True
            raise SyncSliceExpired("slice")
        return {"model": [{"model_id": n * 11, "model_sku": f"ABC-black-{n}"}], "tier_variation": []}

    with patch.object(DiscountAdapter, "call", call), patch.object(DiscountAdapter, "write_prices") as write:
        run_batch(batch.pk)
        batch.refresh_from_db()
        assert batch.status == "queued" and not Preview.objects.exists()
        assert batch.attempts.get().target["checkpoint"]["detail"]["complete"]
        assert StoreLease.objects.get(store=shop[1]).batch_id is None
        run_batch(batch.pk)
    batch.refresh_from_db()
    assert batch.status == "succeeded"
    assert calls.count(("discount", 1)) == 1 and calls.count(("model", 1)) == 1
    assert len(Preview.objects.get(pk=preview_id(batch.pk)).targets) == 2
    write.assert_not_called()


def test_normal_read_failure_is_terminal_and_creates_no_preview(shop):
    batch, _, _ = prepared(shop)
    with patch.object(DiscountAdapter, "detail_for_rules", side_effect=PlatformFailure("rejected")):
        run_batch(batch.pk)
    batch.refresh_from_db()
    assert batch.status == "failed" and not Preview.objects.exists()


def test_expired_slice_does_not_spend_the_next_attempts_budget(shop):
    batch, _, _ = prepared(shop)
    extra = Attempt.objects.create(batch=batch, store=shop[1], target={"op": "preview_read", "configs": [], "selected": {}})
    with patch.object(DiscountAdapter, "detail_for_rules", side_effect=SyncSliceExpired("slice")):
        run_batch(batch.pk)
    extra.refresh_from_db()
    assert extra.status == "queued" and "checkpoint" not in extra.target and "sync_slices" not in extra.target


def test_preview_request_id_is_idempotent_and_rejects_changed_prices(shop):
    batch, _, request = prepared(shop)
    with patch("apps.discounts.services.queue"):
        duplicate = enqueue(shop[0], "shopee", request, batch.request_id)
        assert duplicate.pk == batch.pk
        request["configs"][0]["price"] = "11"
        with pytest.raises(Exception, match="请求编号"):
            enqueue(shop[0], "shopee", request, batch.request_id)


@pytest.mark.parametrize("mode", ["rules", "targets"])
def test_known_seller_sku_and_price_do_not_fetch_optional_labels(shop, mode):
    adapter = DiscountAdapter(shop[1], "shopee")
    response = {"discount_id": 100, "status": "ONGOING", "more": False, "item_list": [
        {"item_id": 1, "model_list": [{"model_id": 11, "model_sku": "HY271-I",
            "model_original_price": 1000, "model_promotion_price": 500}]}]}
    with patch.object(adapter, "call", return_value=response) as call:
        if mode == "rules":
            _, rows = adapter.detail_for_rules("100", [{"spu": "HY271", "spec1": "", "spec2": "I"}])
        else:
            _, rows = adapter.detail_for_targets("100", [{"product_id": "1", "sku_id": "11"}])
    assert [r["seller_sku"] for r in rows] == ["HY271-I"]
    assert call.call_count == 1
