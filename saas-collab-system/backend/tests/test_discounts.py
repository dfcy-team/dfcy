import copy
import json
import time
import tracemalloc
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.discounts.domain import digest, matches, money, quick_targets
from apps.discounts.models import Activity, Attempt, Batch, Item, StoreLease
from apps.discounts.permissions import require_stores
from apps.discounts.provider import DiscountAdapter, PlatformFailure, TK_BASE, authorization, normalized_items
from apps.discounts.services import (edit_targets, heartbeat, preview, recover, retry, run_batch, save_activity, submit, sync)
from apps.integrations.models import (MarketplaceStoreAuthorization, PlatformIntegrationConfig,
    authorization_service_write, marketplace_identity_key, marketplace_store_binding_key)
from apps.masterdata.models import PlatformMaster, StoreMaster
from apps.tenants.models import Tenant


@pytest.fixture
def shop(db):
    tenant = Tenant.objects.create(name="Synthetic discounts", code="synthetic-discount")
    user = CustomUser.objects.create_user(username="synthetic-discounts", tenant=tenant, user_type="internal", is_superuser=True)
    platform = PlatformMaster.objects.create(tenant=tenant, code="SP", name="Shopee", platform_type="shopee")
    store = StoreMaster.objects.create(tenant=tenant, platform=platform, code="SP1", name="Synthetic store", country_code="PH", currency="PHP", timezone="Asia/Manila")
    client = APIClient(); client.force_authenticate(user)
    return user, store, client


def authorize(user, store):
    config = PlatformIntegrationConfig.objects.create(tenant=user.tenant, platform="shopee", account_alias="synthetic", status="verified", environment="pilot", regions=["PH"], platform_config={"api_type": "marketplace"}, created_by=user)
    identity = marketplace_identity_key("shopee", "PH", "900000001")
    with authorization_service_write():
        return MarketplaceStoreAuthorization.objects.create(tenant=user.tenant, store=store, integration_config=config,
            platform="shopee", region="PH", platform_store_id="900000001", platform_identity_key=identity,
            active_platform_identity_key=identity, active_store_binding_key=marketplace_store_binding_key(user.tenant_id, "shopee", store.pk),
            merchant_subject_id="synthetic", credential_id="synthetic-ref", token_id="synthetic-ref",
            status="active", expires_at=timezone.now() + timedelta(hours=4), created_by=user, updated_by=user)


def item(sku="2", spec1="black", spec2="L", price="20"):
    return {"product_id": "1", "sku_id": sku, "seller_sku": "ABC-black-L", "spu": "ABC", "spec1": spec1, "spec2": spec2,
            "original_price": "100", "price": price, "discount": None, "purchase_limit": 1, "start": "", "end": ""}


def activity(store, items=None, platform="shopee"):
    metadata = {"external_id": "100", "name": "Synthetic", "kind": "FIXED_PRICE", "product_level": "VARIATION", "status": "ongoing",
                "start": int(time.time()) - 3600, "end": int(time.time()) + 7200}
    return save_activity(store, platform, metadata, items or [item()], uuid.uuid4())


def request_for(store, activity):
    return {"source": "quick", "configs": [{"store_id": store.pk, "activity_ids": [activity.pk], "spu": "ABC", "spec1": "", "spec2": "", "price": "10"}]}


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "1.999", "0.001", "bad", True])
def test_invalid_money(value):
    with pytest.raises(ValueError): money(value, "PHP")


@pytest.mark.parametrize("value,currency", [("10.25", "PHP"), ("1000", "VND"), ("99.99", "MYR")])
def test_money(value, currency):
    assert money(value, currency) == value


def resolve(rules):
    a = {"id": 1, "store_id": 1, "external_id": "100", "name": "Test", "kind": "FIXED_PRICE", "status": "ongoing"}
    rules = [{"store_id": 1, "activity_ids": [1], "spu": "ABC", "price": "10", **r} for r in rules]
    return quick_targets(rules, {1: a}, [{"activity_id": 1, **item()}], {1: SimpleNamespace(currency="PHP")}, "shopee")


def test_specific_wins_over_spu():
    targets = resolve([{}, {"spec1": "black", "price": "9"}, {"spec1": "black", "spec2": "L", "price": "8"}])
    assert targets[0]["after"]["price"] == "8"
    assert targets[0]["rows"] == [3]


def test_crossing_same_priority_conflicts_even_same_price():
    assert resolve([{"spec1": "black"}, {"spec2": "L"}])[0]["status"] == "conflict"
    assert resolve([{}, {}])[0]["status"] == "conflict"


def test_invalid_specific_does_not_fall_back():
    assert resolve([{}, {"spec1": "black", "price": "bad"}])[0]["status"] == "blocked"


def test_unchanged_skip():
    assert resolve([{"price": "20"}])[0]["status"] == "noop"


def test_lz_suffix_boundary():
    rule = {"spu": "ABC", "spec1": "5LB"}
    assert matches(rule, {"seller_sku": "ABC-black-5LB"}, "lazada")
    assert not matches(rule, {"seller_sku": "ABC-black-15LB"}, "lazada")
    assert not matches(rule, {"seller_sku": "ABC-black-2.5LB"}, "lazada")


def test_target_bound_fails_not_partial():
    a = {"id": 1, "store_id": 1, "external_id": "100", "name": "Test", "kind": "FIXED_PRICE", "status": "ongoing"}
    rows = ({"activity_id": 1, **item(str(i))} for i in range(2001))
    with pytest.raises(ValidationError, match="2000"):
        quick_targets([{"store_id": 1, "activity_ids": [1], "spu": "ABC", "price": "10"}], {1: a}, rows, {1: SimpleNamespace(currency="PHP")}, "shopee")


def test_workspace_unauthorized_no_secrets_or_calls(shop):
    _, store, client = shop
    with patch.object(DiscountAdapter, "call", side_effect=AssertionError("network forbidden")):
        response = client.get("/api/internal/marketing/discounts/shopee/workspace/")
    assert response.status_code == 200
    assert response.data["data"]["rows"][0]["authorization"]["state"] == "unauthorized"
    assert "token_id" not in json.dumps(response.data)


def test_no_auth_blocks_sync_and_submit(shop):
    user, store, _ = shop
    a = activity(store)
    p = preview(user, "shopee", request_for(store, a))
    with pytest.raises(ValidationError, match="商城"):
        sync(user, "shopee", [store.pk], uuid.uuid4())
    with pytest.raises(ValidationError, match="商城"):
        submit(user, "shopee", p.pk, uuid.uuid4())
    assert Batch.objects.count() == 0


def test_unauthorized_preview_cannot_claim_no_matching_products(shop):
    user, store, _ = shop
    request = {"source": "quick", "configs": [{"store_id": store.pk, "activity_ids": [], "spu": "ABC", "spec1": "", "spec2": "", "price": "10"}]}
    with patch.object(DiscountAdapter, "call", side_effect=AssertionError("network forbidden")):
        result = preview(user, "shopee", request)
    assert result.targets
    assert all(target["status"] == "blocked" for target in result.targets)
    assert all("未授权" in target["message"] and "不能判断是否匹配" in target["message"] for target in result.targets)
    assert Batch.objects.count() == 0


def test_scope_checks_platform_and_tenant(shop):
    user, store, _ = shop
    with pytest.raises(PermissionDenied): require_stores(user, "lazada", [store.pk])
    tenant = Tenant.objects.create(name="Other", code="other-discounts")
    store.tenant = tenant; store.save(update_fields=["tenant"])
    with pytest.raises(PermissionDenied): require_stores(user, "shopee", [store.pk])


def test_anonymous_denied(shop):
    assert APIClient().get("/api/internal/marketing/discounts/shopee/workspace/").status_code in {401, 403}


def test_preview_idempotence_and_drift(shop):
    user, store, _ = shop; authorize(user, store); a = activity(store)
    p = preview(user, "shopee", request_for(store, a))
    first = submit(user, "shopee", p.pk, uuid.uuid4())
    assert submit(user, "shopee", p.pk, uuid.uuid4()).pk == first.pk
    second = preview(user, "shopee", request_for(store, a))
    a.revision = "changed"; a.save(update_fields=["revision"])
    with pytest.raises(ValidationError, match="变化"): submit(user, "shopee", second.pk, uuid.uuid4())


def test_activity_store_mismatch_denied(shop):
    user, store, _ = shop; a = activity(store)
    req = request_for(store, a); req["configs"][0]["store_id"] = 999999
    with pytest.raises(PermissionDenied): preview(user, "shopee", req)


def test_metadata_only_does_not_rewrite_sku(shop):
    user, store, _ = shop; a = activity(store)
    p = preview(user, "shopee", {"source": "manage", "store_id": store.pk, "activity_id": a.pk, "op": "edit", "after": {"name": "Renamed"}, "items": []})
    assert len(p.targets) == 1 and p.targets[0]["op"] == "metadata"


def test_lz_no_clear_date(shop):
    _, store, _ = shop; a = activity(store, [dict(item(), start="2026-11-01", end="2026-12-01")], "lazada")
    with pytest.raises(ValidationError, match="清空"):
        edit_targets(a, {"items": [{"product_id": "1", "sku_id": "2", "price": "10", "end": ""}]}, store)


def test_tk_percent_not_quick():
    a = {"id": 1, "store_id": 1, "external_id": "100", "name": "Test", "kind": "DIRECT_DISCOUNT", "status": "ongoing"}
    result = quick_targets([{"store_id": 1, "activity_ids": [1], "spu": "ABC", "price": "10"}], {1:a}, [{"activity_id":1, **item()}], {1:SimpleNamespace(currency="PHP")}, "tiktok")
    assert result[0]["status"] == "blocked"


def test_shopee_paging_repeated_page_rejected():
    adapter = DiscountAdapter(None, "shopee")
    adapter.call = lambda *a, **kw: {"item_list": [{"item_id": 1, "item_sku": "ABC", "model_list": [{"model_id": 2, "model_promotion_price": 20}]}], "more": True}
    with pytest.raises(ValidationError, match="重复"): adapter.detail("100")


def test_tiktok_cursor_repeat_rejected():
    adapter = DiscountAdapter(None, "tiktok")
    adapter.call = lambda *a, **kw: {"activities": [{"id": "100"}], "next_page_token": "same"}
    adapter.detail = lambda key: ({"external_id":key,"kind":"FIXED_PRICE"}, [])
    with pytest.raises(ValidationError, match="重复"): list(adapter.activities())


def test_sync_reads_more_than_one_page():
    adapter = DiscountAdapter(None, "shopee")
    calls = []
    def call(path, **kw):
        calls.append(kw["query"]["page_no"])
        return {"discount_list": [{"discount_id": kw["query"]["page_no"]}], "more": len(calls) < 6}
    adapter.call = call; adapter.detail = lambda key: ({"external_id": key}, [])
    assert len(list(adapter.activities())) == 6 and calls == [1,2,3,4,5,6]


def test_transport_allowlist_never_allows_arbitrary_write():
    adapter = DiscountAdapter(None, "tiktok")
    assert adapter.allowed(TK_BASE + "/123/products", "PUT", True)
    assert not adapter.allowed("/other/123/products", "PUT", True)
    assert not adapter.allowed(TK_BASE + "/search", "POST", True)


def test_price_request_combines_models_once():
    adapter = DiscountAdapter(None, "shopee"); captured = []
    adapter.call = lambda *args, **kwargs: captured.append((args,kwargs)) or {"error_list": []}
    targets=[{"external_id":"100","product_id":"1","sku_id":str(i),"after":{"price":"10","purchase_limit":1}} for i in (2,3)]
    adapter.write_prices(targets)
    assert len(captured)==1
    assert len(captured[0][1]["body"]["item_list"])==1
    assert len(captured[0][1]["body"]["item_list"][0]["model_list"])==2


def test_lz_write_excludes_stock_and_base_price():
    adapter = DiscountAdapter(None,"lazada"); captured=[]
    adapter.call=lambda *a,**kw: captured.append(kw["body"]) or {}
    adapter.write_prices([{"external_id":"100","product_id":"1","sku_id":"2","seller_sku":"ABC", "before":{"start":""},"after":{"price":"10","start":"","end":""}}])
    sku=captured[0]["Request"]["Product"]["Skus"]["Sku"][0]
    assert set(sku)=={"ItemId","SkuId","SellerSku","SalePrice"}


def test_task_retry_retains_original_attempts(shop):
    user,store,_=shop; authorize(user,store); a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    batch.status="failed";batch.save(update_fields=["status"]);batch.attempts.update(status="failed",message="first failure")
    next_batch=retry(user,"shopee",batch.pk,uuid.uuid4())
    assert next_batch.parent_id==batch.pk and batch.attempts.get().message=="first failure"
    batch.attempts.update(status="uncertain")
    with pytest.raises(ValidationError, match="待核对"): retry(user,"shopee",batch.pk,uuid.uuid4())


class FakeAdapter:
    platform="shopee"
    def __init__(self,store,platform):
        self.store=store;self.platform=platform;self.items=[item()];self.reads=0;self.writes=0
    def detail(self,key):
        self.reads+=1
        metadata={k:getattr(Activity.objects.get(store=self.store,external_id=key),k) for k in ("external_id","name","kind","product_level","status","start","end")}
        return metadata,copy.deepcopy(self.items)
    def write_prices(self,targets):
        self.writes+=1
        for t in targets:
            for i in self.items:
                if i["sku_id"]==t["sku_id"]:i.update(t["after"])
        return set()


def test_batch_group_readback_and_no_reexecution(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    adapter=FakeAdapter(store,"shopee")
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk);run_batch(batch.pk)
    assert adapter.writes==1 and adapter.reads==2
    assert batch.attempts.get().status=="succeeded"
    assert StoreLease.objects.get(store=store).batch_id is None


def test_write_timeout_not_retryable(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    adapter=FakeAdapter(store,"shopee")
    adapter.write_prices=lambda targets: (_ for _ in ()).throw(PlatformFailure("uncertain",uncertain=True))
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk)
    batch.refresh_from_db()
    assert batch.status=="uncertain" and batch.attempts.get().status=="uncertain"
    with pytest.raises(ValidationError):retry(user,"shopee",batch.pk,uuid.uuid4())


def test_source_changed_does_not_write(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    adapter=FakeAdapter(store,"shopee");adapter.items[0]["price"]="19"
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk)
    assert adapter.writes==0 and batch.attempts.get().status=="changed"


def test_records_are_paginated_and_scope_checked(shop):
    user,store,client=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    response=client.get(f"/api/internal/marketing/discounts/shopee/batches/{batch.pk}/",{"page_size":1})
    assert response.status_code==200 and len(response.data["data"]["rows"])==1
    assert client.get(f"/api/internal/marketing/discounts/lazada/batches/{batch.pk}/").status_code==400


def test_preview_performance_bounded_queries_and_memory(shop):
    user,store,_=shop
    a=activity(store,[item(str(i)) for i in range(1500)])
    tracemalloc.start();started=time.perf_counter()
    with CaptureQueriesContext(connection) as queries:p=preview(user,"shopee",request_for(store,a))
    elapsed=time.perf_counter()-started;peak=tracemalloc.get_traced_memory()[1];tracemalloc.stop()
    assert len(p.targets)==1500
    assert len(queries)<30
    assert peak<40*1024*1024
    print(f"discount-preview synthetic SQLite: targets=1500 sql={len(queries)} elapsed_s={elapsed:.3f} peak_mib={peak/1024/1024:.2f}")


@pytest.mark.parametrize("payload", [
    {"source":"quick","configs":[{}]}, {"source":"quick","configs":[None]},
    {"source":"manage","store_id":1,"op":"bad"}, {"source":"other"},
])
def test_invalid_payload_is_400_not_500(shop,payload):
    _,_,client=shop
    assert client.post("/api/internal/marketing/discounts/shopee/preview/",payload,format="json").status_code==400


def test_catalog_is_bounded_and_store_scoped(shop):
    _,store,client=shop;a=activity(store,[item(str(i)) for i in range(101)])
    response=client.get("/api/internal/marketing/discounts/shopee/catalog/",{"store_id":store.pk,"activity_ids":str(a.pk),"page_size":100})
    assert response.status_code==200
    assert len(response.data["data"]["rows"])==100 and response.data["data"]["more"]
    assert client.get("/api/internal/marketing/discounts/shopee/catalog/",{"store_id":99999}).status_code==403


def test_lazada_list_is_one_row_per_promotion_sku(shop):
    user,store,client=shop
    store.platform.platform_type="lazada";store.platform.save(update_fields=["platform_type"])
    activity(store,[item("2"),item("3")],"lazada")
    response=client.get("/api/internal/marketing/discounts/lazada/activities/")
    assert response.status_code==200
    rows=response.data["data"]["rows"]
    assert len(rows)==2 and rows[0]["row_key"]!=rows[1]["row_key"]
    assert all(row["status"]=="ongoing" and row["sale_start"]=="" for row in rows)


def test_readonly_verification_never_writes(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    batch.status="uncertain";batch.save(update_fields=["status"]);batch.attempts.update(status="uncertain")
    check=retry(user,"shopee",batch.pk,uuid.uuid4(),verify=True)
    adapter=FakeAdapter(store,"shopee");adapter.items[0]["price"]="10"
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(check.pk)
    assert adapter.writes==0 and check.attempts.get().status=="succeeded"
    assert batch.attempts.get().status=="uncertain"


def test_activity_membership_drift_blocks_old_preview(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    adapter=FakeAdapter(store,"shopee");adapter.items.append(item("3"))
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk)
    assert adapter.writes==0 and batch.attempts.get().status=="changed"


def test_many_skus_use_one_read_and_one_readback_per_chunk(shop):
    user,store,_=shop;authorize(user,store);a=activity(store,[item(str(i)) for i in range(41)])
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    adapter=FakeAdapter(store,"shopee");adapter.items=[item(str(i)) for i in range(41)]
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk)
    assert adapter.writes==3 and adapter.reads==4
    assert batch.attempts.filter(status="succeeded").count()==41


def test_non_admin_store_scope_is_enforced(shop):
    user,store,_=shop
    user.is_superuser=False;user.save(update_fields=["is_superuser"])
    with patch("apps.discounts.permissions.check_user_permission",return_value=True),patch("apps.discounts.permissions.get_permission_data_scopes",return_value=[{"scope_type":"custom","config":{"store_ids":[store.pk]}}]):
        assert require_stores(user,"shopee",[store.pk])[0].pk==store.pk
        with pytest.raises(PermissionDenied):require_stores(user,"shopee",[999999])


def test_lz_invalid_date_rejected(shop):
    _,store,_=shop;a=activity(store,[item()],"lazada")
    with pytest.raises(ValidationError,match="时间格式"):
        edit_targets(a,{"items":[{"product_id":"1","sku_id":"2","price":"10","start":"nonsense"}]},store)


@pytest.mark.parametrize("platform,path,method,write", [
    ("shopee","/api/v2/discount/get_discount_list","GET",False),
    ("shopee","/api/v2/discount/update_discount_item","POST",True),
    ("tiktok",TK_BASE+"/search","POST",False),
    ("tiktok",TK_BASE+"/100/products","PUT",True),
    ("lazada","/product/price_quantity/update","POST",True),
])
def test_signing_transport_is_single_attempt_and_server_owned(settings, platform,path,method,write):
    settings.DISCOUNTS_LIVE_ENABLED=True;settings.DISCOUNTS_WRITE_ENABLED=True
    settings.DISCOUNTS_APPROVED_PLATFORMS=(platform,)
    config=SimpleNamespace(network_enabled=True,sync_read_enabled=True,status="verified",platform_config={"partner_id":"synthetic-app","app_key":"synthetic-app"})
    auth=SimpleNamespace(integration_config=config,scopes=["seller.promotion.info","seller.promotion.write"],region="PH",shop_cipher="synthetic-shop-cipher",platform_store_id="900000001")
    store=SimpleNamespace(business_model="local")
    captured=[]
    class Http:
        def __init__(self,**kw):assert kw["max_retries"]==0
        def request(self,method,url,**kwargs):
            captured.append((method,url,kwargs))
            return SimpleNamespace(json=lambda: {"response":{}} if platform=="shopee" else {"code":0,"data":{}})
    host={"shopee":"https://partner.shopeemobile.com","tiktok":"https://open-api.tiktokglobalshop.com","lazada":"unused"}[platform]
    with patch("apps.discounts.provider.authorization",return_value=auth),patch("apps.discounts.provider.require_live_mode"),patch("apps.discounts.provider.get_runtime_platform_config",return_value={"api_host":host}),patch.object(DiscountAdapter,"_pace"),patch("apps.discounts.provider.retrieve_marketplace_credentials",return_value=("synthetic-signing-key","synthetic-access-value")),patch("apps.discounts.provider.PlatformHttpClient",Http):
        adapter=DiscountAdapter(store,platform)
        adapter.call(path,method,body={"products":[]} if method!="GET" else None,write=write)
    assert len(captured)==1
    _,url,kwargs=captured[0]
    assert kwargs["retry"] is False
    if platform=="lazada":
        assert "sign" in kwargs["form_body"] and "payload" in kwargs["form_body"]
        assert "access_token" not in url
    else:
        assert "sign=" in url
    if platform=="tiktok":
        assert kwargs["raw_body"]==b'{"products":[]}'
        assert kwargs["headers"]["x-tts-access-token"]=="synthetic-access-value"


def test_failed_sync_does_not_delete_previous_sources(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=sync(user,"shopee",[store.pk],uuid.uuid4())
    adapter=FakeAdapter(store,"shopee")
    def activities():
        raise ValidationError("分页不完整")
        yield
    adapter.activities=activities
    with patch("apps.discounts.services.DiscountAdapter",return_value=adapter):run_batch(batch.pk)
    assert Activity.objects.filter(pk=a.pk).exists()
    assert batch.attempts.get().status=="failed"


def test_expired_authorization_never_calls_network(shop):
    user,store,_=shop;auth=authorize(user,store)
    with authorization_service_write():
        auth.expires_at=timezone.now()-timedelta(seconds=1);auth.save(update_fields=["expires_at"])
    with patch("apps.discounts.provider.PlatformHttpClient",side_effect=AssertionError("network forbidden")):
        with pytest.raises(ValidationError):DiscountAdapter(store,"shopee").call("/api/v2/discount/get_discount_list")


def test_shared_shopee_app_cooldown_is_not_bypassed(db):
    import hashlib
    from apps.flash_sales.models import AppPacer
    key=hashlib.sha256(b"shopee:cooldown:synthetic-app:app").hexdigest()
    AppPacer.objects.create(key=key,next_request_at=timezone.now()+timedelta(seconds=300))
    with pytest.raises(PlatformFailure,match="共享限流"):
        DiscountAdapter(None,"shopee")._pace("synthetic-app")


def test_tk_old_history_does_not_claim_zero_products():
    adapter=DiscountAdapter(None,"tiktok")
    adapter.call=lambda *a,**kw:{"id":"100","activity_type":"FIXED_PRICE","status":"EXPIRED","end_time":int(time.time())-181*86400}
    meta,items=adapter.detail("100")
    assert meta["items_available"] is False and items==[]


def test_lz_quick_date_only_is_a_real_change():
    a={"id":1,"store_id":1,"external_id":"100","name":"Test","kind":"FIXED_PRICE","status":"configured"}
    rows=[{"activity_id":1,**item()}]
    rule={"store_id":1,"spu":"ABC","price":"20","time_mode":"set","start":"2026-12-01T10:00","end":"2026-12-02T10:00"}
    targets=quick_targets([rule],{1:a},rows,{1:SimpleNamespace(currency="PHP",timezone="Asia/Manila")},"lazada")
    assert targets[0]["status"]=="ready" and targets[0]["after"]["start"]==rule["start"]


def test_lz_quick_blank_date_does_not_clear_existing_date():
    a={"id":1,"store_id":1,"external_id":"100","name":"Test","kind":"FIXED_PRICE","status":"configured"}
    rule={"store_id":1,"spu":"ABC","price":"10","time_mode":"set","start":"","end":"2026-12-02T10:00"}
    rows=[{"activity_id":1,**item(),"start":"2026-12-01T10:00"}]
    target=quick_targets([rule],{1:a},rows,{1:SimpleNamespace(currency="PHP",timezone="Asia/Manila")},"lazada")[0]
    assert target["after"]["start"]=="2026-12-01T10:00"


def test_recovery_requires_stale_heartbeat_and_fences_old_worker(shop):
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    Batch.objects.filter(pk=batch.pk).update(status="running",created_at=timezone.now()-timedelta(minutes=20))
    StoreLease.objects.create(store=store,batch=batch,claimed_at=timezone.now())
    with pytest.raises(ValidationError,match="近期执行心跳"):recover(user,"shopee",batch.pk)
    StoreLease.objects.filter(store=store).update(claimed_at=timezone.now()-timedelta(minutes=20))
    assert recover(user,"shopee",batch.pk).status=="uncertain"
    assert batch.attempts.get().status=="dispatch_failed"
    assert StoreLease.objects.get(store=store).batch_id is None
    with pytest.raises(ValidationError):heartbeat(batch.pk,store.pk)


def test_missing_original_price_is_not_zero_or_executable():
    a={"id":1,"store_id":1,"external_id":"100","name":"Test","kind":"FIXED_PRICE","status":"ongoing"}
    rows=[{"activity_id":1,**item(),"original_price":None}]
    result=quick_targets([{"store_id":1,"activity_ids":[1],"spu":"ABC","price":"10"}],{1:a},rows,{1:SimpleNamespace(currency="PHP")},"shopee")
    assert result[0]["status"]=="blocked"


def test_disabled_worker_is_not_left_queued(shop,settings):
    from apps.discounts.services import queue
    user,store,_=shop;authorize(user,store);a=activity(store)
    batch=submit(user,"shopee",preview(user,"shopee",request_for(store,a)).pk,uuid.uuid4())
    settings.DISCOUNTS_WORKERS_ENABLED=False
    with patch("apps.discounts.tasks.execute.apply_async",side_effect=AssertionError("must not dispatch")):queue(batch)
    batch.refresh_from_db()
    assert batch.status=="dispatch_failed" and batch.attempts.get().status=="dispatch_failed"


def test_discount_permissions_are_registered_in_runtime_catalog():
    from apps.permissions.catalog import runtime_permission_definitions
    codes={d["code"] for d in runtime_permission_definitions()}
    assert {"marketing.discounts.view","marketing.discounts.sync","marketing.discounts.execute"} <= codes


def test_endpoint_manifest_has_no_unreviewed_discount_routes():
    from pathlib import Path
    manifest=json.loads((Path(__file__).parents[1]/"apps/permissions/permission_manifest.json").read_text(encoding="utf-8"))
    rows=[r for r in manifest["endpoints"] if "/discounts/" in r["route"]]
    assert rows and all(r["policy"] in {"framework_options_exemption","specialized_catalog_permission"} for r in rows)


def test_create_requires_products_and_preserves_item_changes(shop):
    user, store, _ = shop
    after = {"name": "New", "start": int(time.time()) + 3600, "end": int(time.time()) + 7200}
    request = {"source": "manage", "store_id": store.pk, "op": "create", "after": after, "items": []}
    with pytest.raises(ValidationError, match="商品"):
        preview(user, "shopee", request)
    request["items"] = [{"product_id": "1", "sku_id": "2", "op": "add", "price": "10", "purchase_limit": 2}]
    result = preview(user, "shopee", request)
    assert result.targets[0]["children"][0]["after"] == {"price": "10", "purchase_limit": 2}


def test_record_summary_and_scoped_history(shop):
    user, store, client = shop
    parent = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="quick", request_id=uuid.uuid4(), status="failed")
    Attempt.objects.create(batch=parent, store=store, target={"op": "price", "product_id": "1", "sku_id": "2"}, status="failed")
    child = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="quick", request_id=uuid.uuid4(), parent=parent)
    Attempt.objects.create(batch=child, store=store, target={"op": "price", "product_id": "1", "sku_id": "2"}, status="succeeded")
    listed = client.get("/api/internal/marketing/discounts/shopee/batches/?source=quick").data["data"]["rows"]
    original = next(row for row in listed if str(row["id"]) == str(parent.pk))
    assert original["actor"] == user.username
    assert original["counts"] == {"failed": 1}
    assert (original["store_count"], original["sku_count"], original["target_count"]) == (1, 1, 1)
    detail = client.get(f"/api/internal/marketing/discounts/shopee/batches/{parent.pk}/").data["data"]
    assert str(detail["history"][0]["id"]) == str(child.pk)


@pytest.mark.parametrize("missing_id", [False, True])
def test_create_records_children_only_after_unique_id(shop, missing_id):
    from apps.discounts.services import execute_target
    user, store, _ = shop
    after = {"name": "New", "start": int(time.time()) + 3600, "end": int(time.time()) + 7200}
    request = {"source": "manage", "store_id": store.pk, "op": "create", "after": after,
        "items": [{"product_id": "1", "sku_id": "2", "op": "add", "price": "10", "purchase_limit": 2}]}
    target = preview(user, "shopee", request).targets[0]
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="shopee", source="manage", request_id=uuid.uuid4())
    attempt = Attempt.objects.create(batch=batch, store=store, target=target)
    writes = []
    def enrich(items):
        for row in items: row["original_price"] = "100"
    adapter = SimpleNamespace(platform="shopee", store=store, enrich=enrich, write=lambda target: writes.append(target) or ({} if missing_id else {"discount_id": 123}))
    state, _ = execute_target(adapter, attempt)
    assert len(writes) == 1
    assert state == ("uncertain" if missing_id else "succeeded")
    children = list(batch.attempts.exclude(pk=attempt.pk))
    assert len(children) == (0 if missing_id else 1)
    if children:
        assert children[0].target["external_id"] == "123"
        assert children[0].target["after"] == {"price": "10", "purchase_limit": 2}


def test_create_invalid_product_does_not_create_platform_activity(shop):
    from apps.discounts.services import execute_target
    user, store, _ = shop
    batch = Batch.objects.create(tenant=user.tenant,user=user,platform="shopee",source="manage",request_id=uuid.uuid4())
    target = {"op":"create","children":[{"product_id":"1","sku_id":"2","after":{"price":"10"}}]}
    attempt = Attempt.objects.create(batch=batch,store=store,target=target)
    adapter = SimpleNamespace(platform="shopee",store=store,enrich=lambda items:None,write=lambda target:pytest.fail("must not write"))
    with pytest.raises(ValidationError,match="原价"):
        execute_target(adapter,attempt)
    attempt.refresh_from_db()
    assert attempt.status == "queued"



@pytest.mark.parametrize("reject_first_add", [False, True])
def test_created_activity_adds_products_once_and_rechecks_each_result(shop, reject_first_add):
    user, store, _ = shop; authorize(user,store)
    after = {"name":"New", "start":int(time.time())+3600,"end":int(time.time())+7200}
    request={"source":"manage","store_id":store.pk,"op":"create","after":after,"items":[{"product_id":"1","sku_id":"2","op":"add","price":"10","purchase_limit":2}]}
    batch=submit(user,"shopee",preview(user,"shopee",request).pk,uuid.uuid4())
    writes=[]
    class Adapter:
        def __init__(self, selected_store, platform):
            self.store,self.platform=selected_store,platform
            self.items=[]
        def enrich(self, items):
            for row in items:row["original_price"]="100"
        def detail(self, external):
            return {"external_id":external,**after,"kind":"FIXED_PRICE","product_level":"VARIATION","status":"upcoming"}, self.items
        def write(self,target):
            writes.append(target["op"])
            if target["op"]=="create":return {"discount_id":123}
            if reject_first_add and writes.count("add") == 1:
                raise PlatformFailure("Synthetic explicit rejection")
            self.items=[{**item(),"price":"10","purchase_limit":2}]
            return {}
    # Every target gets a new adapter: state belongs to the synthetic platform, not an instance.
    platform=Adapter(store,"shopee")
    with patch("apps.discounts.services.DiscountAdapter",return_value=platform):
        run_batch(batch.pk);run_batch(batch.pk)
    batch.refresh_from_db()
    assert writes==["create","add"]
    assert batch.status == ("partial" if reject_first_add else "succeeded")
    assert list(batch.attempts.order_by("pk").values_list("status",flat=True)) == ["succeeded", "failed" if reject_first_add else "succeeded"]
    if reject_first_add:
        child = retry(user,"shopee",batch.pk,uuid.uuid4())
        with patch("apps.discounts.services.DiscountAdapter",return_value=platform):run_batch(child.pk)
        child.refresh_from_db()
        assert child.status == "succeeded"
        assert writes == ["create", "add", "add"]
        assert batch.attempts.filter(status="failed").count() == 1
