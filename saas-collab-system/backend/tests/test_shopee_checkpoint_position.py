import pytest

from apps.discounts.provider import DiscountAdapter


@pytest.mark.parametrize("count,expected", [(9, [9]), (10, [10]), (11, [10, 11])])
@pytest.mark.parametrize("tier", [0, None, "1"])
def test_checkpoint_counts_complete_products(count, expected, tier):
    adapter = DiscountAdapter(None, "shopee")
    adapter.sync_checkpoint = object()
    items = [dict(product_id=str(i), sku_id=sku, original_price="3", spu="", seller_sku="")
             for i in range(count) for sku in ("1", "2")]
    saved = []
    adapter.save_checkpoint = lambda: saved.append(sum(bool(i.get("_catalogue_verified")) for i in items) // 2)
    interrupted = count == 11

    def call(path, *, query):
        nonlocal interrupted
        if "item_id_list" in query:
            return {"item_list": [{"item_id": pid, "item_sku": pid} for pid in query["item_id_list"].split(",")]}
        if interrupted and query["item_id"] == "10":
            interrupted = False
            raise TimeoutError
        return {"model": [{"model_id": sku, "tier_index": [tier]} for sku in ("1", "2")],
                "tier_variation": [{"option_list": ["blue", "red"]}]}

    adapter.call = call
    if interrupted:
        with pytest.raises(TimeoutError):
            adapter.enrich(items)
        assert saved == [10]
        assert not items[-1].get("_catalogue_verified")
    adapter.enrich(items)
    assert saved == expected
    if tier == 0:
        assert all(i["spec1"] == "blue" for i in items)
