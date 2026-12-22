from tests.test_discount_sync_checkpoint import shop, batch_for, authorize, run_batch, patch, DiscountAdapter, SyncSliceExpired
from apps.discounts.models import Activity
import pytest

@pytest.mark.parametrize("platform", ["tiktok","lazada"])
def test_resume(shop,platform):
    user,store,_=shop
    auth=authorize(user,store)
    auth.platform=platform
    batch,attempt=batch_for(user,store)
    batch.platform=platform
    batch.save()
    calls=[]
    def call(adapter,path,method="GET",**kw):
        assert not kw.get("write")
        calls.append(path)
        if platform=="lazada":
            offset=kw["query"]["offset"]
            assert kw["query"]["limit"]==20
            if offset and len(calls)==2:
                raise SyncSliceExpired("slice")
            return {"total_products":21,"products":[{"item_id":str(i),"skus":[{"SkuId":"2","special_price":"3","price":"5"}]} for i in range(offset,min(offset+20,21))]}
        if path.endswith("/search"):
            return {"activities":[{"id":"9","activity_type":"FIXED_PRICE"}]}
        if path.endswith("/9"):
            return {"id":"9","status":"ONGOING","activity_type":"FIXED_PRICE","products":[{"id":str(i),"skus":[{"id":"22","activity_price":{"amount":"3"}}]} for i in [1,2]]}
        if path.endswith("/2") and len(calls)==4:
            raise SyncSliceExpired("slice")
        return {"id":path[-1],"skus":[{"id":"22","seller_sku":"sku","price":{"amount":"7"}}]}
    with patch("apps.discounts.provider.authorization",return_value=auth),patch.object(DiscountAdapter,"call",call),patch("apps.discounts.services.require_stores"):
        run_batch(batch.pk)
        attempt.refresh_from_db()
        assert attempt.status=="queued",attempt.message
        assert Activity.objects.count()==(0 if platform=="tiktok" else 20)
        run_batch(batch.pk)
    attempt.refresh_from_db()
    assert attempt.status=="succeeded",attempt.message
    assert "checkpoint" not in attempt.target
    assert attempt.target["items"]==(2 if platform=="tiktok" else 21)
    assert len(calls)==(5 if platform=="tiktok" else 3)

from rest_framework.exceptions import ValidationError
from apps.discounts.sync_checkpoint import SyncCheckpoint

def test_tk_cursor_resume(shop):
    user, store, _ = shop
    _, a = batch_for(user,store)
    adapter = DiscountAdapter(store, "tiktok")
    pages = [{"activities":[{"id":"1","status":"EXPIRED"}],"next_page_token":"next"},SyncSliceExpired("test"),
             {"activities":[{"id":"2","status":"ONGOING"}],"total_count":2}]
    with patch.object(adapter,"call",side_effect=pages) as call, patch.object(adapter,"detail",side_effect=lambda key: ({"external_id":key,"kind":"FIXED_PRICE"},[])):
        with pytest.raises(SyncSliceExpired):
            list(SyncCheckpoint(a).activities(adapter))
        a.refresh_from_db()
        assert [m["external_id"] for m,i in SyncCheckpoint(a).activities(adapter)]==["2","1"]
        assert [c.kwargs["body"].get("page_token") for c in call.call_args_list]==[None,"next","next"]

@pytest.mark.parametrize("platform,response",[("tiktok",{"activities":[{"id":"7"},{"id":"7"}]}),("tiktok",{"activities":[],"total_count":2}),("lazada",{"products":[],"total_products":2})])
def test_bad_page(shop,platform,response):
    user,store,_=shop
    _,a=batch_for(user,store)
    adapter=DiscountAdapter(store,platform)
    with patch.object(adapter,"call",return_value=response),pytest.raises(ValidationError):
        list(SyncCheckpoint(a).activities(adapter))

@pytest.mark.parametrize("state",["EXPIRED","DEACTIVATED","ONGOING","NOT_START"])
def test_tk_history_mismatch(shop,state):
    user,store,_=shop
    _,a=batch_for(user,store)
    adapter=DiscountAdapter(store,'tiktok')
    from apps.discounts.provider import sp_binding
    auth=authorize(user,store)
    auth.platform="tiktok"
    a.target["sync_binding_v1"]=sp_binding(auth)
    adapter.sync_checkpoint=SyncCheckpoint(a)
    adapter.save_checkpoint=adapter.sync_checkpoint.save
    pages=[{"activities":[{"id":"9"}]}, {"id":"9","status":state,"activity_type":"FIXED_PRICE","products":[{"id":"8","skus":[{"id":"2","activity_price_amount":"9"}]}]}, {"id":"8","skus":[{"id":"3"}]}]
    with patch('apps.discounts.provider.authorization',return_value=auth),patch.object(adapter,'call',side_effect=pages):
        if state in ["EXPIRED","DEACTIVATED"]:
            [(m,items)]=list(adapter.activities())
            assert m["items_available"] is False and not items
        else:
            with pytest.raises(ValidationError):
                list(adapter.activities())
