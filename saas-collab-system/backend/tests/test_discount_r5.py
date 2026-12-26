import uuid
import pytest
from unittest.mock import patch
from django.db import connection
from django.test.utils import CaptureQueriesContext
from tests.test_discounts import shop
from apps.discounts.models import Attempt, Batch
from apps.discounts.services import execute_price_group
from apps.discounts.provider import DiscountAdapter

@pytest.mark.parametrize("platform", ["shopee","tiktok","lazada"])
@pytest.mark.parametrize("noop", [True, False])
def test_results(shop,platform,noop):
    user, store, _=shop
    batch=Batch.objects.create(tenant=user.tenant,user=user,platform=platform,source="quick",status="running",request_id=uuid.uuid4())
    targets=[dict(source_scope="quick",external_id="1",auth_id=1,activity_before={"status":"ongoing"},
        product_id=str(i//10+1),sku_id=str(i+1),seller_sku=f"S-{i}",before={"price":"20","original_price":"50"},after={"price":"15"}) for i in range(40)]
    Attempt.objects.bulk_create([Attempt(batch=batch,store=store,target=t) for t in targets])
    rows=list(batch.attempts.order_by("pk"))
    ad=DiscountAdapter(store,platform)
    sent=set()
    def fetch(activity,selected=None):
        return {"status":"ongoing","kind":"FIXED_PRICE"},[{**t,"price":"15" if noop or t["sku_id"] in sent else "20","original_price":"50"} for t in selected or targets]
    def submit(ts):
        for t in ts:
            assert t["sku_id"] not in sent
            sent.add(t["sku_id"])
        return set()
    with patch.object(ad,"detail_for_targets",fetch),patch.object(ad,"detail",fetch),patch.object(ad,"write_prices",submit),CaptureQueriesContext(connection) as q:
        execute_price_group(ad,rows)
    assert len(sent)==(0 if noop else 40)
    assert batch.attempts.filter(status="noop" if noop else "succeeded").count()==40
    if not noop:
        assert all(t["readback_price"]=="15" for t in batch.attempts.values_list("target",flat=True))
    print(platform,noop,len(q))
    assert len(q)<12

@pytest.mark.parametrize("fallback",[True,False])
def test_tk_scope(fallback):
    ad=DiscountAdapter(None,"tiktok")
    ts=[dict(product_id=str(i),sku_id="2",seller_sku="sku",auth_id=1,source_scope="quick") for i in range(1,6)]
    def fetch(path,*args,**kwargs):
        assert not kwargs.get("write")
        if path.endswith("/search"):
            return {"products":[{"id":t["product_id"],"skus":[{"id":"2","seller_sku":"sku","price":{"sale_price":"50"}}]} for t in ts[int(fallback):]]}
        if path.endswith("/100"):
            return {"id":"100","activity_type":"FIXED_PRICE","products":[{"id":t["product_id"],"skus":[{"id":"2","activity_price_amount":"15"}]} for t in ts]}
        return {"id":path.split("/")[-1],"skus":[{"id":"2","seller_sku":"sku","price":{"sale_price":"50"}}]}
    with patch.object(ad,"call",side_effect=fetch) as calls:
        _,rows=ad.detail_for_targets("100",ts)
    assert len(rows)==5 and all((x["price"],x["original_price"],x["seller_sku"])==("15","50","sku") for x in rows)
    assert calls.call_count==2+int(fallback)
