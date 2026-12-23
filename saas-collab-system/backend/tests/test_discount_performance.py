import uuid
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.discounts.models import Attempt, Batch
from apps.discounts.provider import DiscountAdapter
from apps.discounts.services import execute_price_group
from tests.test_discounts import shop


def test_live_variants_use_model_identity_and_preserve_leading_zero(shop):
    adapter = DiscountAdapter(shop[1], "shopee")
    page = {"discount_id": 1, "more": False, "item_list": [{"item_id": 2,
            "model_list": [{"model_id": 3, "model_original_price": 100, "model_promotion_price": 50}]}]}
    models = {"model": [{"model_id": 3, "model_sku": "A-01-80"}]}
    with patch.object(adapter, "call", side_effect=[page, models]) as calls:
        _, items = adapter.detail_for_rules("1", [{"spu": "A", "spec1": "01", "spec2": "80"}])
    assert [c.args[0].split("/")[-1] for c in calls.call_args_list] == ["get_discount", "get_model_list"]
    assert [(i["seller_sku"], i["original_price"], i["price"]) for i in items] == [("A-01-80", "100", "50")]
    for invalid in [dict(models, item_id=99), {"model": []}, {"model": models["model"] * 2}]:
        with patch.object(adapter, "call", side_effect=[page, invalid]), pytest.raises(ValidationError):
            adapter.detail_for_rules("1", [{"spu": "A"}])


def test_missing_price_and_single_item_still_fetch_base(shop):
    adapter = DiscountAdapter(shop[1], "shopee")
    page = {"more": False, "item_list": [{"item_id": 2, "model_list": [{"model_id": 7}]}, {"item_id": 3}]}
    base = {"item_list": [{"item_id": 2}, {"item_id": 3, "item_sku": "A-B", "price_info": [{"original_price": 30}]}]}
    models = {"model": [{"model_id": 7, "model_sku": "A-C", "price_info": [{"original_price": 40}]}]}
    with patch.object(adapter, "call", side_effect=[page, base, models]) as calls:
        _, items = adapter.detail_for_rules("1", [{"spu": "A"}])
    assert calls.call_args_list[1].kwargs["query"]["item_id_list"] == "2,3"
    assert [i["original_price"] for i in items] == ["40", "30"]


@pytest.mark.parametrize("changed", [False, True])
def test_adjacent_readback_window_keeps_last_chunk_after_empty_chunk(shop, changed):
    user, store, _ = shop
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="quick",
                                 status="running", request_id=uuid.uuid4())
    rows = []
    for n in range(60):
        target = dict(source_scope="quick", external_id="1", auth_id=1, activity_before={"status": "ongoing"},
                      product_id=str(n // 20), sku_id=str(n), seller_sku=f"A-{n}", before={"price": "20", "original_price": "50"},
                      after={"price": "15"})
        rows.append(Attempt(batch=batch, store=store, target=target))
    Attempt.objects.bulk_create(rows)
    rows = list(batch.attempts.order_by("pk"))
    adapter = DiscountAdapter(store, "shopee")
    sent, reads = set(), []

    def fetch(activity, targets):
        reads.append({t["product_id"] for t in targets})
        return {"status": "ongoing", "kind": "FIXED_PRICE"}, [
            {**t, "original_price": "50", "price": "15" if t["sku_id"] in sent else
             "18" if changed and sent and t["product_id"] == "1" else "20"} for t in targets]

    def fake_write(targets):
        assert len(targets) == 20
        for t in targets:
            assert t["sku_id"] not in sent
            sent.add(t["sku_id"])
        return set()

    with patch.object(adapter, "detail_for_targets", fetch), patch.object(adapter, "write_prices", fake_write):
        execute_price_group(adapter, rows)
    assert reads == [{"0", "1", "2"}, {"0", "1"}, {"2"} if changed else {"1", "2"}, {"2"}]
    assert len(sent) == (40 if changed else 60)
    assert batch.attempts.filter(status="succeeded").count() == len(sent)
    assert batch.attempts.filter(status="changed").count() == 60 - len(sent)


def test_records_distinguish_pending_submission_from_unconfirmed_result(shop):
    user, store, client = shop
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="quick",
                                 status="running", request_id=uuid.uuid4())
    for finished in [None, timezone.now()]:
        Attempt.objects.create(batch=batch, store=store, status="uncertain", message="正在提交，结果须回查",
                               finished_at=finished, target={"op": "price"})
    url = "/api/internal/marketing/discounts/shopee/batches/"
    detail = url + str(batch.pk) + "/"
    entry = client.get(url).data["data"]["rows"][0]
    assert entry["result_counts"] == {"submitting": 1, "uncertain": 1}
    assert entry["counts"] == {"uncertain": 2}
    data = client.get(detail, {"summary": 1}).data["data"]
    assert data["result_counts"] == entry["result_counts"]
    assert client.get(detail, {"progress": 1}).data["data"]["result_counts"] == entry["result_counts"]
    # The deployed API exposes the issue list via its filtered detail endpoint.
    issues = client.get(detail, {"result": "uncertain"}).data["data"]["rows"]
    assert [row["result"] for row in issues] == ["uncertain"]
    assert data["rows"][0]["result"] == "submitting"
    assert data["rows"][0]["status"] == "uncertain"
    assert len(client.get(detail, {"result": "uncertain"}).data["data"]["rows"]) == 1
    Batch.objects.filter(pk=batch.pk).update(status="uncertain")
    assert client.get(detail, {"summary": 1}).data["data"]["result_counts"] == {"uncertain": 2}


def test_slice_boundary_persists_partial_model_progress_without_per_call_saves(shop):
    from apps.discounts.direct import enqueue
    from apps.discounts.services import run_batch
    from apps.discounts.sync_checkpoint import SyncSliceExpired
    from tests.test_discounts import activity, authorize, request_for

    user, store, _ = shop
    authorize(user, store)
    act = activity(store)
    fetched = []

    def fake_read(adapter, path, *, query):
        if path.endswith("get_discount"):
            assert not fetched
            return {"more": False, "status": "ONGOING", "discount_id": 100, "item_list": [
                {"item_id": i, "model_list": [{"model_id": i, "model_original_price": 100,
                                                "model_promotion_price": 20}]} for i in range(1, 17)]}
        assert path.endswith("get_model_list")
        i = int(query["item_id"])
        fetched.append(i)
        if i == 14 and fetched.count(i) == 1:
            raise SyncSliceExpired("slice")
        return {"model": [{"model_id": i, "model_sku": f"ABC-01-{i}"}]}

    with patch("apps.discounts.services.queue"), patch.object(DiscountAdapter, "call", fake_read), \
            patch.object(DiscountAdapter, "write_prices") as write:
        batch = enqueue(user, "shopee", request_for(store, act), uuid.uuid4(), [1])
        run_batch(batch.pk)
        batch.refresh_from_db()
        assert batch.status == "queued"
        partial = batch.attempts.get().target["checkpoint"]["detail"]["items"]
        assert len([x for x in partial if x["seller_sku"]]) == 13
        run_batch(batch.pk)
        batch.refresh_from_db()
        assert batch.source == "quick" and batch.attempts.count() == 16
        assert fetched == list(range(1, 15)) + [14, 15, 16]
        write.assert_not_called()


def test_target_read_skips_unrelated_expansion_but_checks_cross_page_duplicates(shop):
    from apps.discounts import provider
    adapter = DiscountAdapter(shop[1], "shopee")
    other = {"item_id": 4, "model_list": [{"model_id": 8, "model_original_price": 8}]}
    wanted = {"item_id": 3, "model_list": [{"model_id": 7, "model_sku": "AB-CD-01",
              "model_original_price": 100, "model_promotion_price": 50}]}
    targets = [{"product_id": "3", "sku_id": "7"}]
    pages = [{"more": True, "item_list": [other]}, {"more": False, "item_list": [wanted]}]
    with patch.object(adapter, "call", side_effect=pages), patch.object(
            provider, "normalized_items", wraps=provider.normalized_items) as normalize:
        _, items = adapter.detail_for_targets("1", targets)
        assert [i["seller_sku"] for i in items] == ["AB-CD-01"]
        assert all(other not in c.args[0] for c in normalize.call_args_list)
    pages[1]["item_list"].append(other)
    with patch.object(adapter, "call", side_effect=pages), pytest.raises(ValidationError, match="重复"):
        adapter.detail_for_targets("1", targets)


def test_rule_index_preserves_hyphenated_spu_and_case(shop):
    adapter = DiscountAdapter(shop[1], "shopee")
    page = {"more": False, "item_list": [{"item_id": 3, "model_list": [
        {"model_id": i, "model_sku": sku, "model_original_price": 100}
        for i, sku in enumerate(["AB-CD-01-80", "AB-CD-1-80", "OTHER-01-80"], 1)]}]}
    with patch.object(adapter, "call", return_value=page):
        _, wrong_case = adapter.detail_for_rules("1", [{"spu": " ab-cd ", "spec1": "01", "spec2": "80"}])
        assert not wrong_case
        _, items = adapter.detail_for_rules("1", [{"spu": " AB-CD ", "spec1": "01", "spec2": "80"}])
    assert [i["seller_sku"] for i in items] == ["AB-CD-01-80"]


def test_shopee_reads_only_rules_selected_for_each_activity(shop):
    from apps.discounts.preview_read import read
    user, store, _ = shop
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="quick_check",
                                 status="running", request_id=uuid.uuid4())
    attempt = Attempt.objects.create(batch=batch, store=store, target={
        "op": "quick_check", "selected": {str(k): {"id": k, "external_id": str(k), "store_id": store.pk}
                                          for k in (1, 2)},
        "configs": [{"_row": k * 3, "spu": f"ABC{k}", "store_id": store.pk, "activity_ids": [k],
                     "price": "10"} for k in (1, 2)]})
    adapter = DiscountAdapter(store, "shopee")

    def fake_read(path, *, query):
        assert path.endswith("get_discount")
        return {"more": False, "status": "ONGOING", "discount_id": query["discount_id"],
                "item_list": [{"item_id": i, "model_list": [{"model_id": i, "model_sku": f"ABC{i}-01",
                     "model_original_price": 100 if str(i) == query["discount_id"] else None,
                     "model_promotion_price": 20}]} for i in (1, 2)]}

    with patch.object(adapter, "call", side_effect=fake_read) as calls:
        read(adapter, attempt)
    assert calls.call_count == 2
    assert [(t["activity_id"], t["seller_sku"], t["rows"]) for t in attempt.target["preview_targets"]] == [
        (1, "ABC1-01", [3]), (2, "ABC2-01", [6])]
