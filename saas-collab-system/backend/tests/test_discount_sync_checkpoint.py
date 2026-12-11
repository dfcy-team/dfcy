import uuid
from unittest.mock import patch

import pytest

from tests.test_discounts import shop, authorize
from apps.discounts.models import Activity, Attempt, Batch
from apps.discounts.provider import DiscountAdapter, PlatformFailure
from apps.discounts.services import run_batch
from apps.discounts.sync_checkpoint import SyncCheckpoint, SyncSliceExpired


def product(n):
    return {"item_id": n, "item_sku": f"SKU{n}", "item_original_price": 100, "item_promotion_price": 50}


def batch_for(user, store):
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="sync", request_id=uuid.uuid4())
    return batch, Attempt.objects.create(batch=batch, store=store, target={"op": "sync"})


def test_resume_detail_does_not_repeat_completed_pages_or_mark_partial_success(shop):
    user, store, _ = shop
    authorize(user, store)
    batch, attempt = batch_for(user, store)
    Activity.objects.create(tenant=user.tenant, store=store, platform="shopee", external_id="old", name="old",
                            status="expired", revision="old", generation=uuid.uuid4())
    calls = []
    paused = False

    def call(adapter, path, method="GET", **kwargs):
        nonlocal paused
        query = kwargs["query"]
        calls.append((path.rsplit("/", 1)[-1], query["page_no"]))
        if path.endswith("get_discount_list"):
            return {"discount_list": [{"discount_id": 9}], "more": False}
        page = query["page_no"]
        if page == 2 and not paused:
            paused = True
            raise SyncSliceExpired("slice")
        return {"discount_id": 9, "discount_name": "test", "status": "ONGOING", "more": page == 1,
                "item_list": [product(n) for n in (range(100) if page == 1 else [101])]}

    with patch.object(DiscountAdapter, "call", call):
        run_batch(batch.pk)
        batch.refresh_from_db(); attempt.refresh_from_db()
        assert batch.status == "queued" and batch.finished_at is None
        assert attempt.status == "queued" and attempt.finished_at is None
        assert Activity.objects.filter(external_id="old").exists()
        assert not Activity.objects.filter(external_id="9").exists()
        assert attempt.target["checkpoint"]["detail"]["page"] == 2
        run_batch(batch.pk)
    batch.refresh_from_db(); attempt.refresh_from_db()
    assert batch.status == "succeeded" and attempt.status == "succeeded"
    assert attempt.target["activities"] == 1 and attempt.target["items"] == 101
    assert Activity.objects.get(external_id="9").items.count() == 101
    assert not Activity.objects.filter(external_id="old").exists()
    assert calls == [("get_discount_list", 1), ("get_discount", 1), ("get_discount", 2), ("get_discount", 2)]


def test_list_checkpoint_advances_only_after_activity_is_committed(shop):
    user, store, _ = shop
    _, attempt = batch_for(user, store)
    cp = SyncCheckpoint(attempt)
    adapter = DiscountAdapter(store, "shopee")
    with patch.object(adapter, "call", return_value={"discount_list": [{"discount_id": 1}, {"discount_id": 2}], "more": False}), \
            patch.object(adapter, "detail", side_effect=lambda key: ({"external_id": key}, [])):
        reader = cp.activities(adapter)
        assert next(reader)[0]["external_id"] == "1"
        assert cp.state["index"] == 0
        assert next(reader)[0]["external_id"] == "2"
        assert cp.state["index"] == 1
        assert list(reader) == []
    assert cp.state["seen"] == ["1", "2"]


def test_non_budget_failure_is_not_automatically_continued(shop):
    user, store, _ = shop
    authorize(user, store)
    batch, _ = batch_for(user, store)
    with patch.object(DiscountAdapter, "call", side_effect=PlatformFailure("platform rejected")):
        run_batch(batch.pk)
    batch.refresh_from_db()
    assert batch.status == "failed"


def test_empty_verified_variation_does_not_repeat_catalogue_reads(shop):
    _, store, _ = shop
    adapter = DiscountAdapter(store, "shopee")
    items = [{"product_id": "1", "sku_id": "2", "spu": "", "spec1": "", "original_price": "100", "_catalogue_verified": True}]
    with patch.object(adapter, "call") as call:
        adapter._enrich(items)
    call.assert_not_called()


def test_checkpoint_size_is_bounded(shop):
    user, store, _ = shop
    _, attempt = batch_for(user, store)
    cp = SyncCheckpoint(attempt)
    cp.state["detail"] = {"items": [{}] * 10001}
    with pytest.raises(Exception, match="安全上限"):
        cp.save()
