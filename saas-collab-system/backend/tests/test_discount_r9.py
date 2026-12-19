import uuid
from unittest.mock import patch
from datetime import timedelta
import pytest
from django.utils import timezone
from tests.test_discounts import shop, authorize, activity, item
from apps.discounts.provider import DiscountAdapter
from apps.discounts.models import Attempt, Batch

@pytest.mark.parametrize("mode",["same_page","overlap","conflict","version","sibling"])
def test_sync_records(shop,mode):
    from types import SimpleNamespace
    from apps.integrations.models import SyncRun,SyncRawEnvelope
    user,store,_=shop
    auth=authorize(user,store)
    now=timezone.now()
    auth.authorized_at=now-timedelta(hours=2)
    run=SimpleNamespace(pk=42,started_at=now-timedelta(hours=1))
    row=dict(platform_product_id="10",platform_variant_id="01",platform_sku="ABC-01",platform_updated_at=123)
    records=[row]
    if mode=="sibling":
        records.append(dict(row,platform_variant_id="02",platform_sku=""))
    if mode=="same_page":
        records.append(row)
    if mode=="changed":
        records.append(dict(row,platform_variant_id="02",platform_updated_at=456))
    if mode=="empty":
        row["platform_sku"]=""
    if mode=="zero":
        row["platform_variant_id"]="0"
    if mode=="wrong":
        records=None
    if mode=="new_auth":
        auth.authorized_at=now
    with patch("apps.discounts.provider.authorization",return_value=auth), patch.object(SyncRun.objects,"filter") as runs, patch.object(SyncRawEnvelope.objects,"filter") as pages, patch("apps.integrations.raw_services.load_raw_payload",return_value={"records":records}) as load:
        runs.return_value.order_by.return_value.first.return_value=run if mode!="expired" else None
        pages.return_value.order_by.return_value.values_list.return_value=[3,4]
        load.side_effect=[{"records":records},{"records":[dict(row,platform_sku="ABC-02" if mode=="conflict" else "ABC-01",platform_updated_at=124 if mode=="version" else 123)]}]
        ad=DiscountAdapter(store,"shopee")
        cutoff=now-timedelta(hours=24)
        _,labels,_=ad._sp_product_index(cutoff)
        assert runs.call_args.kwargs["sync_job__store_authorization"]==auth
        assert runs.call_args.kwargs["started_at__gte"]==cutoff
        if mode in ("overlap","sibling"):
            assert labels=={"10":{"01":"ABC-01"}}
            ad._sp_product_index(cutoff)
            assert load.call_count==2
        else:
            assert not labels


def test_tk_labels_are_scoped_and_prices_live(shop):
    from apps.discounts.tk_quick_read import detail
    _,store,_=shop
    ad=DiscountAdapter(store,"tiktok")
    ids=[dict(product_id="1",sku_id="2",seller_sku="ABC-01")]
    calls=[]
    def call(path):
        calls.append(path)
        return {"id":"1","skus":[dict(id="2",seller_sku="ABC-01")]}
    def read(eid,targets):
        items=[dict(ids[0],original_price="100",price=eid)]
        ad.enrich(items)
        return {},items
    with patch.object(ad,"call",side_effect=call),patch.object(ad,"detail_for_targets",side_effect=read):
        detail(ad,"10",ids)
        assert detail(ad,"20",ids)[1][0]["price"]=="20"
        assert len(calls)==1 and ad.enrichment_cache is None
        assert "price" not in ad._tk_labels[("1","2")]
        ad._tk_until=0
        detail(ad,"30",ids)
        detail(ad,"40",list(ids))
        assert len(calls)==3
