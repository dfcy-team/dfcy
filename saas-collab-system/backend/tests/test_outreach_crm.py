import pytest
from unittest.mock import Mock
from uuid import uuid4
from apps.influencers.management.commands import import_outreach_crm as importer
from django.core.management.base import CommandError
from apps.influencers.management.commands.import_outreach_crm import import_rows
from apps.influencers.models import OutreachCRMRow
from apps.tenants.models import Tenant
from tests.test_influencer_fulfillment import store_for, user_with_permissions

pytestmark = pytest.mark.django_db
URL = "/api/internal/influencers/outreach-crm/"
VIEW, MANAGE = "influencers.outreach.view", "influencers.outreach.manage"


def test_read_view_does_not_accept_truncated_or_looping_pages(monkeypatch):
    service = Mock()
    monkeypatch.setattr(importer, "FeishuIdentityService", lambda: service)
    page = dict(total=3, items=[{"record_id":"r1"}], has_more=True, page_token=uuid4().hex)
    service._get_pages.return_value = [page, page]
    with pytest.raises(CommandError):
        importer.fetch_view(1)
    service._get_pages.return_value = [page, dict(page, has_more=False)]
    with pytest.raises(CommandError):
        import_rows(importer.fetch_view(1), 1, True)


@pytest.fixture
def crm():
    tenant = Tenant.objects.create(name="CRM", code="crm")
    store = store_for(tenant, "shop1")
    _, client = user_with_permissions(tenant, "editor", VIEW, MANAGE)
    return tenant, store, client


def test_edit_and_scope(crm):
    tenant, store, client = crm
    plan = {"store":store.pk, "fields":{"建联次数":"500","建联话术":"Hello","商品ID":"1730934384725494271",
                                      "GMV":["10K+"],"是否过滤X天内的消息":""}}
    saved = client.post(URL, plan, format="json")
    assert saved.status_code == 200, saved.data
    row = saved.data["data"]
    assert row["success"] is None and row["planned"] == 500
    data = client.get(URL).data["data"]
    assert len(data["columns"]) == 28 and data["items"][0]["fields"]["商品ID"] == "1730934384725494271"
    plan.update(id=row["id"], version=1)
    assert client.post(URL, plan, format="json").status_code == 200
    assert client.post(URL, plan, format="json").status_code == 400
    _, viewer = user_with_permissions(tenant, "reader", VIEW)
    assert viewer.post(URL, plan, format="json").status_code == 403
    other = Tenant.objects.create(name="Other", code="other")
    _, foreign = user_with_permissions(other, "other", VIEW, MANAGE)
    assert foreign.get(URL).data["data"]["items"] == []
    assert foreign.post(URL, plan, format="json").status_code == 404


def test_invitation_channel_and_rates(crm):
    tenant, store, client = crm
    raw = {"店铺名":store.name, "创建时间":1798595491000, "佣金百分百":"0.07", "广告佣金百分百":"0.03",
           "邀约内容":"Hello", "商品ID":"1730934384725494271", "邀约有效期":"15", "建联次数":"500",
           "发送成功次数":"3*50"}
    source = {"table":"tblGNOc49KZ7gjhi", "view":"vewcG8Lbie", "total":1,
              "items":[{"record_id":"invite-id","fields":raw}]}
    with pytest.raises(CommandError):
        import_rows(source, tenant.pk, True)
    assert import_rows(source, tenant.pk, True, "invite")["created"] == 1
    assert client.get(URL).data["data"]["items"] == []
    data = client.get(URL, {"channel":"invite"}).data["data"]
    assert len(data["columns"]) == 27
    record = data["items"][0]
    assert record["success"] == 150
    query = {"channel":"invite", "store":store.pk, "product":raw["商品ID"]}
    assert client.get(URL, query).data["data"]["items"] == [record]
    assert client.get(URL, dict(query, product="99")).data["data"]["items"] == []
    assert client.get(URL, dict(query, store=store.pk+1)).data["data"]["items"] == []
    fields = {c["name"]:record["fields"][c["name"]] for c in data["columns"]
              if not c["readonly"] and record["fields"].get(c["name"])}
    assert fields["佣金百分百"] == "7" and fields["广告佣金百分百"] == "3"
    body = {"channel":"invite", "store":store.pk, "fields":fields}
    result = client.post(URL, body, format="json")
    assert result.status_code == 200, result.data
    assert result.data["data"]["success"] is None
    for key, value in [("佣金百分百","101"), ("邀约有效期","0"), ("建联话术","invalid")]:
        assert client.post(URL, dict(body,fields={**fields,key:value}),format="json").status_code == 400


def test_no_forged_results(crm):
    _, store, client = crm
    for key, value in [("发送成功次数","100"),("建联次数","0"),("商品ID","1.234E+17"),("GMV","10K+"),
                       ("商品ID2","22"),("是否过滤X天内的消息","31")]:
        fields = {"建联次数":"1","商品ID":"123","建联话术":"Hi",key:value}
        assert client.post(URL, {"store":store.pk,"fields":fields},format="json").status_code == 400
    assert not OutreachCRMRow.objects.exists()


def test_import_repeat_and_empty(crm):
    tenant, store, client = crm
    raw = {"店铺名":store.name,"创建时间":1798595491000,"发送成功次数":"0","下发人":{"name":"A","email":"hidden"},
           "商品ID":"1730934384725494271","建联话术":"Hello","建联次数":"500"}
    snapshot = {"table":"tbldTJ6Oe5Q0BmEh","view":"vewB3cWsie","total":2,
                "items":[{"record_id":"a","fields":raw},{"record_id":"b","fields":{}}]}
    assert import_rows(snapshot, tenant.pk, False)["missing_store"] == 1
    assert not OutreachCRMRow.objects.exists()
    assert import_rows(snapshot, tenant.pk, True)["created"] == 1
    assert import_rows(snapshot, tenant.pk, True)["unchanged"] == 1
    row = client.get(URL).data["data"]["items"][0]
    assert row["fields"]["下发人"] == "A" and row["success"] == 0
    assert client.post(URL, {"id":row["id"],"store":store.pk,"fields":{
        "建联次数":"5","商品ID":"123","建联话术":"hello"}},format="json").status_code == 400
    raw["发送成功次数"] = "3*4"
    assert import_rows(snapshot, tenant.pk, True)["updated"] == 1
    assert client.get(URL).data["data"]["items"][0]["success"] == 12
    snapshot["items"][1]["record_id"] = "a"
    with pytest.raises(CommandError):
        import_rows(snapshot, tenant.pk, True)
    assert OutreachCRMRow.objects.count() == 1
