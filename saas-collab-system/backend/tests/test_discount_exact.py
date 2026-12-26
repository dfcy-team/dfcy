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


@pytest.mark.parametrize("platform", ["shopee", "tiktok", "lazada"])
def test_segment_priority(platform):
    activity = dict(id=1, store_id=1, external_id="3", name="Test", status="ongoing", kind="FIXED_PRICE")
    base = dict(store_id=1, activity_ids=[1], spu="AA", spec2="60-4pcs", price="719")
    group = dict(base, spec1="wood", price="499")
    exact = dict(base, spec1="wood-grey", price="399")
    items = [dict(activity_id=1, product_id="1", sku_id=str(i), seller_sku="AA-"+color+"-60-4pcs",
                  spec1=color, original_price="900", price="719") for i,color in enumerate(["wood-grey","wood-dark","wooden","wood"],1)]
    def run(*rules):
        return quick_targets(list(rules), {1:activity}, items, {1:SimpleNamespace(currency="PHP")}, platform)
    result = run(base, group, exact)
    assert [t["rows"] for t in result] == [[3],[2],[1],[2]]
    assert [t["after"]["price"] for t in result] == ["399","499","719","499"]
    assert run(group,dict(group,price="480"))[0]["status"] == "conflict"
    for sku in ("AA-wood--60-4pcs", "AA-wood-x-y-60-4pcs", "AA-wood-x-60*4pcs", "AA-Wood-x-60-4pcs"):
        assert not matches(group, {"seller_sku":sku}, platform)
    evidence = {}
    observe(evidence,[dict(group,_row=2,spec1="wrong")],items[0],platform)
    assert "AA-wood-grey-60-4pcs" in unmatched(evidence,dict(group,_row=2))


@pytest.mark.parametrize("platform", ["shopee", "tiktok", "lazada"])
def test_wood_batch_coverage(platform):
    activity = dict(id=1, store_id=1, external_id="3", name="Test", status="ongoing", kind="FIXED_PRICE")
    rules = [dict(store_id=1, activity_ids=[1], spu="HYYL514", spec1=group, spec2=size, price=str(price))
             for group, prices in [("", [259,475,719]), ("wood",[179,339,499])]
             for size, price in zip(["5pcs","10pcs","60-4pcs"], prices)]
    items = [dict(activity_id=1, product_id=str(i+1), sku_id=str(i*3+j+1), seller_sku=f"HYYL514-wood-{color}-{size}",
                  spec1=color, original_price="900", price="719")
             for i,color in enumerate(["white","light","grey","dark"]*2+["grey"])
             for j,size in enumerate(["5pcs","10pcs","60-4pcs"])]
    result = quick_targets(rules, {1:activity}, items, {1:SimpleNamespace(currency="PHP")}, platform)
    assert len(result) == 27
    assert all(t["status"]=="ready" and t["rows"]==[4+i%3] and t["after"]["price"]==["179","339","499"][i%3]
               for i,t in enumerate(result))
