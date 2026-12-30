import pytest
from uuid import uuid4
from django.core.cache.backends.locmem import LocMemCache
from apps.tenants.models import Tenant
from apps.influencers import marketplace as market
from apps.influencers.services import create_outreach_task
from tests.test_influencer_fulfillment import store_for, user_with_permissions, make_bd_owner, platform_product

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup_market(monkeypatch):
    monkeypatch.setattr(market.MarketplaceThrottle, "cache", LocMemCache(str(uuid4()), {}))
    tenant = Tenant.objects.create(name="Market", code="market")
    user, client = user_with_permissions(tenant, "bdmarket", "influencers.outreach.view", "influencers.outreach.manage")
    make_bd_owner(tenant, user)
    store = store_for(tenant,"ph-test")
    platform_product(store, product_id="1738746262694823447")
    task = create_outreach_task(user=user, validated_data={
        "task_name":"BD test", "store":store, "owners":[user], "target_count":1,
        "external_product_id":"1738746262694823447"})
    calls = []

    def fake(task,path,params,body):
        calls.append((path,params,body))
        row = dict(creator_open_id="first", username="alpha", follower_count=1000, category_ids=["600154"],
                   avg_ec_video_view_count=100)
        return {"creators":[row,row,dict(row,creator_open_id="second",username="excluded"),
                            dict(row,creator_open_id="low",avg_ec_video_view_count=99)],
                "next_page_token":"page2", "search_key":"scope"}
    monkeypatch.setattr(market,"query",fake)
    monkeypatch.setattr(market,"cache",LocMemCache(str(uuid4()), {}))
    monkeypatch.setattr(market,"market_request",lambda task: None)
    monkeypatch.setattr(market,"fetch",lambda *args: [])
    assert market.blocked(task) == set()
    monkeypatch.setattr(market,"blocked",lambda task: {"excluded"})
    return client, f"/api/internal/influencers/outreach-tasks/{task.pk}/marketplace/", calls, task


def test_platform_results_checked_against_complete_invite_history(setup_market, monkeypatch):
    client,url,_,task = setup_market
    attempts = []
    def history(request, product, start, end):
        attempts.append(product)
        assert end-start == 90*86400
        yield end, {"first":"alpha"}
        if len(attempts) == 1:
            raise ValueError("partial_recipients")
    monkeypatch.setattr(market,"fetch",history)
    payload = {"filters":{"no_invite":True}}
    assert client.post(url+"search/",payload,format="json").status_code >= 400
    for _ in range(2):
        data = client.post(url+"search/",payload,format="json").data["data"]
        assert not data["items"] and data["excluded"] == 1
    assert attempts == [task.external_product_id]*2


def test_search_select_save_no_delivery(setup_market):
    client,url,calls,task = setup_market
    filters = {"categories":["600154"], "no_invite": True, "post_rate": "BETTER"}
    response = client.post(url+"search/",{"filters":filters},format="json")
    assert response.status_code == 200, response.data
    data = response.data["data"]
    assert len(data["items"]) == 1 and data["items"][0]["username"] == "alpha"
    assert calls[0][2]["gmv_ranges"] == ["GMV_RANGE_10000_AND_ABOVE"]
    assert calls[0][2]["affiliate_data"] == {"not_invited_l90_days": True, "post_rate": "BETTER"}
    assert calls[0][2]["units_sold_ranges"] == ["UNITS_SOLD_RANGE_1000_AND_ABOVE"]
    ticket = data["items"][0]["ticket"]
    context = client.post(url+"load/",{},format="json").data["data"]["context_token"]
    payload = {"context_token":context,"revision":0,"selected":[ticket,ticket],"filters":filters,
               "plan":{"limit":500,"channel":"im","message":"Hello","days":30}}
    assert client.post(url+"save/",dict(payload,selected=["tampered"]),format="json").status_code == 400
    assert client.post(url+"save/",dict(payload,filters={}),format="json").status_code == 400
    result = client.post(url+"save/",payload,format="json")
    assert result.status_code == 200, result.data
    assert client.post(url+"save/",payload,format="json").status_code == 400
    draft = client.post(url+"load/",{},format="json").data["data"]
    assert draft["revision"] == 1 and len(draft["selected"]) == 1 and draft["plan"]["days"] == 30
    assert client.post(url+"send/",payload,format="json").status_code == 400
    assert len(calls)==1
    saved = market.OutreachDraft.objects.get(task=task)
    saved.filters.pop("post_rate")
    saved.filters.pop("no_invite")
    legacy = market.present(task, saved)
    assert legacy["filters"]["post_rate"] == "" and not legacy["filters"]["no_invite"]
    assert market.decode(task, legacy["filters"], legacy["selected"][0]["ticket"], "person") == saved.selected[0]
    task.external_product_id = "123456789"
    stale = market.present(task, saved)
    assert stale["warning"] and "selected" not in stale
    payload["context_token"] = market.signed(task, {}, None, "context")
    assert client.post(url+"save/",dict(payload,selected=[],revision=1),format="json").status_code == 400


def test_scope_and_pagination(setup_market):
    client,url,calls,task = setup_market
    _, viewer = user_with_permissions(task.tenant, "viewer", "influencers.outreach.view")
    assert viewer.post(url+"search/",{"filters":{}},format="json").status_code in (403,404)
    assert not calls
    payload = {"filters":{}}
    page = client.post(url+"search/",payload,format="json").data["data"]
    payload["cursor"] = page["cursor"]
    assert client.post(url+"search/",payload,format="json").status_code >= 400
    assert calls[-1][1]["page_token"] == "page2" and calls[-1][2]["search_key"] == "scope"
    payload["filters"] = {"followers":2000}
    assert client.post(url+"search/",payload,format="json").status_code == 400
    assert len(calls)==2
