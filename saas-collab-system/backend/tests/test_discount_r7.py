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

@pytest.mark.parametrize("scope", ["full", None])
@pytest.mark.parametrize("progress", [
    {"activities": 1, "checkpoint": {"seen": ["1"], "index": 1}},
    {"checkpoint": {"rows": [], "more": False}},
    {"checkpoint": {"detail": {"page": 2}}}, {"sync_slices": 1},
    {"sync_generation": str(uuid.uuid4())},
])
def test_unbound_sync_cannot_resume(shop, scope, progress):
    from tests.test_discount_sync_checkpoint import batch_for
    from apps.discounts.services import run_batch

    user, store, _ = shop
    authorize(user, store)
    batch, attempt = batch_for(user, store)
    if scope:
        attempt.target["scope"] = scope
    attempt.target.update(progress)
    attempt.save(update_fields=["target"])
    previous = activity(store)
    with patch.object(DiscountAdapter, "call", return_value={"discount_list": [], "more": False}) as call:
        run_batch(batch.pk)
    attempt.refresh_from_db()
    assert attempt.status == "failed"
    assert "重新同步" in attempt.message
    call.assert_not_called()
    previous.refresh_from_db()


@pytest.mark.parametrize("change", ["store", "rebind", "scope", "renew"])
def test_bound_sync_resume(shop, change):
    from apps.discounts.provider import sp_binding
    from apps.discounts.services import run_batch
    from apps.discounts.sync_checkpoint import SyncSliceExpired
    from tests.test_discount_sync_checkpoint import batch_for

    user, store, _ = shop
    auth = authorize(user, store)
    batch, attempt = batch_for(user, store)
    attempt.target["scope"] = "full"
    attempt.save(update_fields=["target"])
    with patch.object(DiscountAdapter, "call", side_effect=SyncSliceExpired("slice")):
        run_batch(batch.pk)
    attempt.refresh_from_db()
    assert attempt.status == "queued"
    assert attempt.target["sp_binding_v1"] == sp_binding(auth)
    if change == "store":
        auth.store_id += 1
    elif change == "rebind":
        auth.authorized_at = timezone.now() + timedelta(minutes=1)
    elif change == "scope":
        auth.scopes = ["changed"]
    else:
        auth.expires_at += timedelta(hours=1)
        auth.updated_at = timezone.now()
        auth.token_id = "renewed-synthetic-ref"
    with patch("apps.discounts.provider.authorization", return_value=auth), \
            patch.object(DiscountAdapter, "call", return_value={"discount_list": [], "more": False}) as call:
        run_batch(batch.pk)
    attempt.refresh_from_db()
    if change == "renew":
        assert attempt.status == "succeeded"
        call.assert_called_once()
    else:
        assert attempt.status == "failed"
        assert "授权已变化" in attempt.message
        call.assert_not_called()


def test_shopee_binding_changes_between_pages(shop):
    from apps.discounts.provider import sp_binding
    from apps.discounts.sync_checkpoint import SyncCheckpoint
    from rest_framework.exceptions import ValidationError
    from tests.test_discount_sync_checkpoint import batch_for

    user, store, _ = shop
    auth = authorize(user, store)
    _, attempt = batch_for(user, store)
    attempt.target["sp_binding_v1"] = sp_binding(auth)
    adapter = DiscountAdapter(store, "shopee")
    adapter.sync_checkpoint = SyncCheckpoint(attempt)
    auth.platform_store_id = "900000002"
    with patch("apps.discounts.provider.authorization", return_value=auth), \
            pytest.raises(ValidationError, match="授权已变化"):
        adapter.call("/api/v2/discount/get_discount_list", query={"page_no": 2})

@pytest.mark.parametrize("platform", ["tiktok", "lazada"])
@pytest.mark.parametrize("stage", ["missing", "rebind", "page", "persist", "cleanup", "renew"])
def test_platform_resume_identity(shop, platform, stage):
    from apps.discounts.services import execute_target
    from apps.discounts.sync_checkpoint import SyncCheckpoint
    from apps.discounts.provider import sp_binding, TK_BASE
    from rest_framework.exceptions import ValidationError
    from tests.test_discount_sync_checkpoint import batch_for

    user, store, _ = shop
    auth = authorize(user, store)
    auth.platform = platform
    _, attempt = batch_for(user, store)
    adapter = DiscountAdapter(store, platform)
    attempt.target["sync_generation"] = str(uuid.uuid4())
    if stage != "missing":
        attempt.target["sync_binding_v1"] = sp_binding(auth)
    if stage == "rebind":
        auth.platform_store_id = "another-store"
    if stage == "renew":
        auth.expires_at += timedelta(hours=1)
        auth.token_id = "synthetic-renewal"

    def pages(cp, current):
        if stage in ("page", "persist", "cleanup"):
            auth.authorized_at = timezone.now() + timedelta(minutes=1)
        if stage == "page":
            if platform == "tiktok":
                current.call(TK_BASE + "/search", "POST", body={"page_size": 100})
            else:
                current.call("/products/get", query={"offset": 20, "limit": 20})
        if stage == "persist":
            yield {}, []

    with patch("apps.discounts.provider.authorization", return_value=auth), \
            patch.object(SyncCheckpoint, "activities", pages), \
            patch("apps.discounts.services.save_activity") as save, \
            patch("apps.discounts.services.Activity.objects.filter") as cleanup:
        if stage == "renew":
            assert execute_target(adapter, attempt)[0] == "succeeded"
        else:
            with pytest.raises(ValidationError, match="授权"):
                execute_target(adapter, attempt)
            save.assert_not_called()
            cleanup.assert_not_called()
