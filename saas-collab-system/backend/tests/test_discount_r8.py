import uuid
from unittest.mock import patch
from datetime import timedelta
import pytest
from django.utils import timezone
from tests.test_discounts import shop, authorize, activity, item
from apps.discounts.provider import DiscountAdapter
from apps.discounts.models import Attempt, Batch

@pytest.mark.parametrize("mode",["absent","no_hit","ok","changed","blank","new_model","stale","auth","incomplete","target","mismatch","partial","missing","no_match"])
def test_guarded_filter(shop,mode):
    user,store,_=shop
    auth=authorize(user,store)
    now=timezone.now()
    ad=DiscountAdapter(store,"shopee")
    labels={str(i):{"2":"YES-2" if i==1 else "NO-2"} for i in range(1,7)}
    stamps={k:int(now.timestamp())-10000 for k in labels}
    if mode in ("absent","no_hit"):
        del labels["1"]
    if mode=="blank":
        labels["2"]["2"]=""
    if mode=="changed":
        stamps["2"]-=1
    if mode in ("auth","incomplete","stale"):
        labels={}
    ad._sp_product_index=lambda cutoff:(now-timedelta(hours=1),labels,stamps)
    hits=[]
    def call(path,query):
        if path.endswith("get_discount"):
            return {"discount_id":100,"status":"ONGOING","more":False,"item_list":[{"item_id":i,"model_list":[{"model_id":3 if mode=="new_model" and i==2 else 2,"model_original_price":100,"model_promotion_price":15}]} for i in range(1,7)]}
        if path.endswith("get_item_base_info"):
            return {"item_list":[{"item_id":int(k),"item_status":"NORMAL","has_model":True,"update_time":int(now.timestamp())-10000} for k in query["item_id_list"].split(",") if k!="2" or mode!="missing"]}
        pid=str(query["item_id"]);hits.append(pid)
        return {"model":[{"model_id":3 if mode=="new_model" and pid=="2" else 2,"model_sku":"YES-2" if (pid=="1" and mode!="mismatch") or (pid=="2" and mode in ["changed","new_model","blank","missing"]) else "NO-2"}]}
    with patch.object(ad,"call",side_effect=call):
        if mode=="target":
            ad.detail_for_targets("100",[{"product_id":str(i),"sku_id":"2"} for i in range(1,7)])
        else:
            _,rows=ad.detail_for_rules("100",[{"spu":"ZZ" if mode in ("no_match","no_hit") else "YES"}]+([{"spu":"OTHER"}] if mode=="partial" else []))
            assert len(rows)==(0 if mode in ["no_match","no_hit","mismatch"] else 2 if mode in ["changed","blank","new_model","missing"] else 1)
    assert len(hits)==(1 if mode in ("ok","absent") else 2 if mode in ["changed","blank","new_model","missing"] else 6)


def test_catalogue_index():
    from apps.discounts.tk_quick_read import catalogue
    from types import SimpleNamespace
    data={"products":[{"id":"10","skus":[{"id":str(n),"seller_sku":s} for n,s in enumerate(
        ["AAA-01-X","AAA-1-X","AAA-01-Y","AAB-01-Y"],1)]}]}
    result=catalogue(SimpleNamespace(call=lambda *args,**kw:data),
        [{"spu":"AAA-01","spec2":"X"},{"spu":"AAA","spec1":"01","spec2":"Y"}],{},lambda:None)
    assert [i["sku_id"] for i in result]==["1","3"]


@pytest.mark.parametrize("mode",["valid","duplicate","changed","empty","zero","wrong","new_auth","expired"])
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
    if mode=="duplicate":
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
        pages.return_value.order_by.return_value.values_list.return_value=[3]
        ad=DiscountAdapter(store,"shopee")
        cutoff=now-timedelta(hours=24)
        _,labels,_=ad._sp_product_index(cutoff)
        assert runs.call_args.kwargs["sync_job__store_authorization"]==auth
        assert runs.call_args.kwargs["started_at__gte"]==cutoff
        if mode=="valid":
            assert labels=={"10":{"01":"ABC-01"}}
            ad._sp_product_index(cutoff)
            assert load.call_count==1
        else:
            assert not labels
