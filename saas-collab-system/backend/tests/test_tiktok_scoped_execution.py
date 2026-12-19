import copy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from datetime import timedelta
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from apps.discounts import provider, services
from apps.discounts.domain import digest
from apps.discounts.models import Preview
from tests.test_discounts import shop


def adapter():
    obj = provider.DiscountAdapter(None, "tiktok")
    calls = []
    def call(path, *args, **kwargs):
        calls.append(path)
        if path == provider.TK_BASE + "/100":
            return {"id": "100", "status": "ONGOING", "activity_type": "FIXED_PRICE", "product_level": "VARIATION",
                    "products": [{"id": "1", "skus": [{"id": "11", "activity_price": {"amount": "329"}},
                                                       {"id": "12", "activity_price": {"amount": "439"}}]},
                                 {"id": "2", "skus": [{"id": "22", "activity_price": {"amount": "99"}}]}]}
        assert path == "/product/202309/products/1", "unselected product must not be hydrated"
        return {"id": "1", "skus": [{"id": "11", "seller_sku": "FAKE-Pink-120",
                "price": {"sale_price": "600"}, "sales_attributes": [{"value_name": "Pink"}, {"value_name": "120"}]}]}
    obj.call = call
    return obj, calls


def test_exact_targets_exclude_unselected_stale_skus_and_products():
    obj, calls = adapter()
    _, items = obj.detail_for_targets("100", [{"product_id": "1", "sku_id": "11"}])
    assert [(i["product_id"], i["sku_id"], i["original_price"]) for i in items] == [("1", "11", "600")]
    assert calls == [provider.TK_BASE + "/100", "/product/202309/products/1"]
    assert obj.read_targets is None and obj.read_products is None


def test_missing_current_target_is_returned_as_missing_for_changed_status():
    obj, _ = adapter()
    _, items = obj.detail_for_targets("100", [{"product_id": "1", "sku_id": "12"}])
    assert items == []
    assert obj.read_targets is None and obj.read_products is None


def test_full_sync_keeps_rejecting_incomplete_current_sku_shape():
    obj, _ = adapter()
    with pytest.raises(ValidationError):
        obj.detail("100")


def execute_case(change=None, race=False):
    before = {"product_id": "1", "sku_id": "11", "seller_sku": "FAKE-Pink-120", "original_price": "600", "price": "329"}
    meta = {"status": "ongoing", "name": "Synthetic", "kind": "FIXED_PRICE", "product_level": "VARIATION"}
    target = {"external_id": "100", "product_id": "1", "sku_id": "11", "seller_sku": before["seller_sku"],
              "kind": "FIXED_PRICE", "product_level": "VARIATION", "source_scope": "quick", "before": before,
              "after": {**before, "price": "330"}, "activity_before": meta, "revision": "synthetic"}
    attempt = SimpleNamespace(pk=1, target=target)
    class Adapter:
        platform = "tiktok"
        def __init__(self): self.reads = 0; self.writes = 0; self.price = "329"
        def detail(self, *args): raise AssertionError("full activity read forbidden")
        def detail_for_targets(self, external, targets):
            self.reads += 1
            row = {**before, "price": self.price}
            if change: row.update(change)
            if race and self.reads >= 2: row["price"] = "331"
            return meta, [row]
        def write_prices(self, targets): self.writes += 1; self.price = "330"; return set()
    obj = Adapter(); manager = Mock()
    with patch.object(services.Attempt.objects, "filter", manager), patch.object(services, "save_activity", side_effect=AssertionError("partial cache overwrite forbidden")):
        services.execute_price_group(obj, [attempt])
    return obj, manager


def test_scoped_execution_uses_bounded_reads_and_never_replaces_cache():
    obj, manager = execute_case()
    assert obj.writes == 1 and obj.reads == 3
    manager.assert_called_with(status="uncertain")
    bulk = manager.return_value.bulk_update
    bulk.assert_called_once()
    (saved,), fields = bulk.call_args.args
    assert {"status", "target"} <= set(fields)
    assert saved.pk == 1 and saved.status == "succeeded"
    assert saved.target["readback_price"] == "330"


@pytest.mark.parametrize("change", [{"seller_sku": "OTHER-120"}, {"original_price": "700"}])
def test_identity_or_original_price_change_blocks_write(change):
    obj, manager = execute_case(change=change)
    assert obj.writes == 0
    assert any(c.kwargs.get("status") == "changed" for c in manager.return_value.update.call_args_list)


def test_external_change_between_initial_read_and_chunk_blocks_write():
    obj, manager = execute_case(race=True)
    assert obj.writes == 0 and obj.reads == 2
    assert any(c.kwargs.get("status") == "changed" for c in manager.return_value.update.call_args_list)


def test_server_live_preview_submit_does_not_read_network_under_row_lock(shop):
    user, store, _ = shop
    targets = [{"store_id": store.pk, "status": "ready", "op": "price", "source_scope": "quick",
                "product_id": "1", "sku_id": "11", "before": {"price": "329"}, "after": {"price": "330"}}]
    preview = Preview.objects.create(tenant=user.tenant, user=user, platform="tiktok", source="quick",
        request={"_live_source": True}, targets=targets,
        fingerprint=digest({"targets": targets, "revisions": []}), expires_at=timezone.now() + timedelta(minutes=10))
    with patch.object(services, "require_stores", return_value=[store]), patch.object(services, "authorization"), \
         patch.object(services, "source", side_effect=AssertionError("network source under lock forbidden")) as source, \
         patch.object(services, "queue"):
        batch = services.submit(user, "tiktok", preview.pk, __import__('uuid').uuid4())
    assert batch.preview_id == preview.pk and batch.attempts.count() == 1
    source.assert_not_called()
