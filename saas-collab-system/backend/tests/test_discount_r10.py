from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.discounts.provider import DiscountAdapter
from tests.test_discounts import shop


def test_small_activity_skips_only_version_checked_links(shop):
    _, store, _ = shop
    adapter = DiscountAdapter(store, "shopee")
    adapter.read_rules = [{"spu": "A"}]
    adapter.rule_index = {"a": adapter.read_rules, "A": adapter.read_rules}
    rows = [dict(product_id=str(i), sku_id="1") for i in range(3)]
    labels = {"1": {"1": "B-X"}, "2": {"1": "C-X"}}
    adapter._sp_product_index = lambda cutoff: (timezone.now(), labels, {"1": 40, "2": 40})
    data = [{"item_id": i, "update_time": 40, "has_model": True, "item_status": "NORMAL"} for i in (1, 2)]
    with patch.object(adapter, "call", return_value={"item_list": data}):
        assert adapter._sp_unrelated("4", rows) == {"1", "2"}
        data[0]["update_time"] += 1
        assert adapter._sp_unrelated("4", rows) == {"2"}


def test_tk_missing_activity_label_requires_verified_live_pair(shop):
    from apps.discounts.tk_quick_read import detail
    _, store, _ = shop
    ad = DiscountAdapter(store, "tiktok")
    ids = [dict(product_id="1", sku_id="2", seller_sku="ABC-01")]
    def read(eid, targets):
        items = [dict(ids[0], seller_sku="", original_price="100", price=eid)]
        ad.enrich(items)
        return {}, items
    product = {"id": "1", "skus": [{"id": "2", "seller_sku": "ABC-01"}]}
    with patch.object(ad, "call", return_value=product) as call, patch.object(ad, "detail_for_targets", side_effect=read):
        detail(ad, "10", ids)
        assert detail(ad, "20", ids)[1][0]["price"] == "20"
        assert call.call_count == 1
        ad._tk_until = 0
        detail(ad, "30", ids)
        assert call.call_count == 2


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
def test_pacer_existing_row_single_locked_read(db, platform):
    from django.test.utils import CaptureQueriesContext
    from django.db import connection
    adapter = DiscountAdapter(None, platform)
    with patch("apps.discounts.provider.time.sleep") as sleep:
        adapter._pace("synthetic")
        with CaptureQueriesContext(connection) as queries:
            adapter._pace("synthetic")
        assert 3 < sleep.call_args.args[0] <= 4
        assert sum(q["sql"].startswith("SELECT") for q in queries) == (2 if platform == "shopee" else 1)

def test_sp_pass_labels_only_for_current_matches(shop):
    _, store, _ = shop
    ad = DiscountAdapter(store, "shopee")
    ad._sp_pass_labels = {}
    hits = []
    def read(path, query):
        if path.endswith("get_discount"):
            return {"status": "ONGOING", "more": False, "item_list": [{"item_id": 12,
                    "model_list": [{"model_id": 34, "model_original_price": 100,
                                    "model_promotion_price": int(query["discount_id"])}]}]}
        hits.append(path)
        return {"model": [{"model_id": 34, "model_sku": "ABC-01"}]}
    ad.call = read
    rules = [{"spu": "ABC"}]
    assert ad.detail_for_rules("10", rules)[1]
    assert ad.detail_for_rules("20", rules)[1]
    assert len(hits) == 1
    ad.detail_for_rules("30", [{"spu": "OTHER"}])
    assert len(hits) == 2
    ad.detail_for_targets("40", [{"product_id": "12", "sku_id": "34"}])
    assert len(hits) == 3
