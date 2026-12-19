import uuid
from unittest.mock import patch
from datetime import timedelta
import pytest
from django.utils import timezone
from tests.test_discounts import shop, authorize, activity, item
from apps.discounts.provider import DiscountAdapter
from apps.discounts.models import Attempt, Batch

@pytest.mark.parametrize("mode",["refresh","rebind","scope"])
def test_guarded_filter(shop,mode):
    user,store,_=shop
    auth=authorize(user,store)
    now=timezone.now()
    type(auth).objects.filter(pk=auth.pk).update(updated_at=now-timedelta(hours=2))
    a=activity(store,[dict(item(),product_id=str(i),seller_sku="YES-2" if i==1 else "NO-2") for i in range(1,7)])
    batch=Batch.objects.create(tenant=user.tenant,user=user,platform="shopee",source="sync",request_id=uuid.uuid4(),status="succeeded")
    at=Attempt.objects.create(batch=batch,store=store,status="succeeded",finished_at=now,target={"scope":"full","sync_generation":str(a.generation)})
    Attempt.objects.filter(pk=at.pk).update(created_at=now-timedelta(hours=25 if mode=="stale" else 1))
    from apps.discounts.provider import sp_binding
    auth.refresh_from_db()
    if mode=="scope":
        auth.scopes=["changed"]
    if mode=="rebind":
        auth.authorized_at=now+timedelta(seconds=5)
    at.target["sp_binding_v1"] = sp_binding(auth)
    at.save(update_fields=["target"])
    if mode=="refresh":
        type(auth).objects.filter(pk=auth.pk).update(updated_at=now)
    if mode=="blank":
        a.items.filter(product_id="2").update(seller_sku="")
    if mode=="incomplete":
        a.items_available=False
        a.save()
    ad=DiscountAdapter(store,"shopee")
    hits=[]
    def call(path,query):
        if path.endswith("get_discount"):
            return {"discount_id":100,"status":"ONGOING","more":False,"item_list":[{"item_id":i,"model_list":[{"model_id":3 if mode=="new_model" and i==2 else 2,"model_original_price":100,"model_promotion_price":15}]} for i in range(1,7)]}
        if path.endswith("get_item_base_info"):
            return {"item_list":[{"item_id":int(k),"item_status":"NORMAL","has_model":True,"update_time":int(now.timestamp())-(0 if k=="2" and mode=="changed" else 10000)} for k in query["item_id_list"].split(",") if k!="2" or mode!="missing"]}
        pid=str(query["item_id"]);hits.append(pid)
        return {"model":[{"model_id":3 if mode=="new_model" and pid=="2" else 2,"model_sku":"YES-2" if (pid=="1" and mode!="mismatch") or (pid=="2" and mode in ["changed","new_model","blank","missing"]) else "NO-2"}]}
    with patch.object(ad,"call",side_effect=call):
        if mode=="target":
            ad.detail_for_targets("100",[{"product_id":str(i),"sku_id":"2"} for i in range(1,7)])
        else:
            _,rows=ad.detail_for_rules("100",[{"spu":"ZZ" if mode=="no_match" else "YES"}]+([{"spu":"OTHER"}] if mode=="partial" else []))
            assert len(rows)==(0 if mode in ["no_match","mismatch"] else 2 if mode in ["changed","blank","new_model","missing"] else 1)
    assert len(hits)==(1 if mode=="refresh" else 2 if mode in ["changed","blank","new_model","missing"] else 6)

def test_binding_checkpoint(shop):
    from types import SimpleNamespace
    from apps.discounts.provider import sp_binding
    from rest_framework.exceptions import ValidationError
    user,store,_=shop
    auth=authorize(user,store)
    ad=DiscountAdapter(store,"shopee")
    target={"scope":"full","checkpoint":{}}
    ad.sync_checkpoint=SimpleNamespace(attempt=SimpleNamespace(target=target),activities=lambda _: iter([]))
    assert list(ad.activities())==[]
    assert target["sp_binding_v1"]==sp_binding(auth)
    target["sp_binding_v1"]="old"
    with pytest.raises(ValidationError,match="授权已变化"):
        list(ad.activities())
    target.pop("sp_binding_v1")
    target["activities"]=1
    assert list(ad.activities())==[]
    assert "sp_binding_v1" not in target
