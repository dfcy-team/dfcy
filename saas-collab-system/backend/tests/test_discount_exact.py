from types import SimpleNamespace

import pytest

from apps.discounts.domain import matches, observe, quick_targets, unmatched


@pytest.mark.parametrize("platform", ["shopee", "tiktok", "lazada"])
def test_exact_rules_and_distinct_ids(platform):
    activity = dict(id=1, store_id=1, external_id="3", name="Test", status="ongoing", kind="FIXED_PRICE")
    rule = dict(store_id=1, activity_ids=[1], spu="AA", spec2="70-70", price="9", _row=2)
    items = [dict(activity_id=1, product_id="1", sku_id=str(i), seller_sku="AA-Coffee-70-70",
                  spec1=color, original_price="30", price="12") for i, color in enumerate(["012 Beige", "012 Coffee"], 1)]

    def run(*rules):
        return quick_targets(list(rules), {1: activity}, items, {1: SimpleNamespace(currency="PHP")}, platform)

    for size in ("70x70", "70×70", "70*70"):
        assert not matches(dict(rule, spec2=size), items[0], platform)
    assert not matches(dict(rule, spec2="01"), {"seller_sku": "AA-1"}, platform)
    assert not matches(dict(rule, spu="aa"), items[0], platform)
    rows = run(rule, dict(rule, spec2="P"))
    assert [r["status"] for r in rows] == ["ready", "ready", "skipped"]
    assert all(r.get("warning") for r in rows[:2])
    assert all(r["status"] == "blocked" for r in run(rule, dict(rule, spec1="Coffee")))
    assert "第2、4行" in run(rule, dict(rule, price="8", _row=4))[0]["message"]
    evidence = {"catalogue": True}
    assert "查无商品" in unmatched(evidence, rule)
    observe(evidence, [rule], {"seller_sku": "AA-1"}, platform)
    assert "规格不符" in unmatched(evidence, rule)
    observe(evidence, [rule], items[0], platform)
    assert "未参加" in unmatched(evidence, rule)
    observe(evidence, [rule], {}, platform)
    assert "不完整" in unmatched(evidence, rule)
