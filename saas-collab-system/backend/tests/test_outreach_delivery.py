from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.influencers import outreach_delivery as d
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_RATE_LIMITED
from tests.test_outreach_market import setup_market

pytestmark = pytest.mark.django_db


@pytest.fixture
def pilot(setup_market, monkeypatch):
    client, url, calls, task = setup_market
    started = client.post(url.replace("marketplace/", "status/"), {"status": "in_progress"},
                          format="json", HTTP_IF_MATCH=str(task.version))
    assert started.status_code == 200, started.data
    history, send = Mock(return_value=False), Mock()
    monkeypatch.setattr(d, "existing", history)
    monkeypatch.setattr(d, "send", send)
    monkeypatch.setattr(d, "client_for", Mock(return_value=object()))
    def call(action, **params):
        return client.post(url+action+"/", params, format="json")
    ticket = call("search", filters={}).data["data"]["items"][0]["ticket"]
    plan = dict(message="Hello", channel="both", limit=500, days=30, rate=1500, email="test@example.com",
                expires=int(timezone.now().timestamp())+604800, free_sample=True)
    saved = call("save", context_token=call("load").data["data"]["context_token"],
                 filters={}, revision=0, selected=[ticket], plan=plan)
    assert saved.status_code == 200
    token = call("load").data["data"]["approval"]
    assert token
    assert call("deliver", approval=token).status_code == 403
    monkeypatch.setenv("DFCY_OUTREACH_PILOT_SHA256", token)
    return lambda: call("deliver", approval=token), history, send


def test_independent_receipts_and_repeat(pilot):
    run, history, send = pilot
    send.side_effect = [{"code": 0, "data": {"message_id": "123"}, "request_id": "log1"},
                        {"code": 0, "data": {"target_collaboration": {"id": "456"}}}]
    result = run()
    assert result.status_code == 200, result.data
    assert {r["receipt"] for r in result.data["data"]["deliveries"]} == {"123", "456"}
    run()
    assert send.call_count == 2


def test_history_and_uncertain_are_not_resent(pilot):
    run, history, send = pilot
    history.side_effect = [True, False]
    send.side_effect = TimeoutError
    run()
    run()
    assert set(d.OutreachDelivery.objects.values_list("status", flat=True)) == {"skipped","unknown"}
    assert send.call_count == 1


def test_backoff_only_retries_rate_limit(pilot):
    run, history, send = pilot
    send.side_effect = [OAuthFlowError(OAUTH_RATE_LIMITED),
                        {"code": 0, "data": {"target_collaboration": {"id": "456"}}},
                        {"code": 0, "data": {"message_id": "123"}}]
    run()
    run()
    assert send.call_count == 2
    d.OutreachDelivery.objects.update(updated_at=timezone.now()-timedelta(minutes=3))
    run()
    assert send.call_count == 3
    assert d.OutreachDelivery.objects.filter(status="accepted").count() == 2


def test_history_and_payload(monkeypatch):
    person = {"uid":"one"}
    plan = {"approval":"sample", "days":30, "message":"Hello"}
    post = Mock(return_value={"code":0,"data":{"conversation_id":"123"}})
    monkeypatch.setattr(d, "post", post)
    monkeypatch.setattr(d, "read", Mock(side_effect=[
        {"messages":[], "has_more":True, "next_page_token":"next"},
        {"messages":[{"message_body":{"create_time":int(timezone.now().timestamp())}}],"has_more":False}]))
    assert d.existing(None,None,person,"im",plan)
    d.send(None,None,person,"im",plan)
    assert post.call_args.args[2].endswith("/123/messages")
    assert post.call_args.args[3]["msg_type"] == "TEXT"
    monkeypatch.setattr(d, "fetch", lambda *args: [(1, {"one": "user"})])
    task = Mock(external_product_id="42",task_no="DRJL")
    assert d.existing(None,task,person,"invite",plan)
    d.send(None,task,person,"invite",dict(plan,invite_message="",rate=1500,email="test@example.com",
                                          expires=1988888888,free_sample=True))
    body = post.call_args.args[3]
    assert body["creator_user_open_ids"] == ["one"]
    assert body["free_sample_rule"] == {"has_free_sample":True, "is_sample_approval_exempt":False}
    assert body["products"] == [{"id":"42","target_commission_rate":1500}]
    d.send(None,task,person,"invite",dict(plan,invite_message="",rate=1500,ads_rate=300,
                                         email="test@example.com",expires=1988888888,free_sample=True))
    assert post.call_args.args[3]["products"][0]["shop_ads_commission_rate"] == 300


@pytest.mark.parametrize("failure", ["limit", "timeout", "none"])
def test_reviewed_pilot_then_batches(setup_market, pilot, monkeypatch, failure):
    from tests.test_influencer_fulfillment import user_with_permissions
    client, url, _, task = setup_market
    _, history, send = pilot
    draft = d.OutreachDraft.objects.get(task=task)
    draft.plan.update(rate=700, ads_rate=300, historical=148)
    draft.selected += [{"uid":str(i),"username":"user"+str(i)} for i in range(351)]
    draft.save()
    def call(actor, action, **params):
        return actor.post(url+action+"/", params, format="json")
    token = call(client,"load").data["data"]["approval"]
    assert call(client,"approve",approval=token).status_code == 403
    reviewer, admin = user_with_permissions(task.tenant, "other", "influencers.outreach.manage")
    assert call(admin,"approve",approval=token).status_code == 403
    reviewer.is_superuser = True
    reviewer.save()
    assert call(admin,"approve",approval=token).status_code == 200
    assert call(client,"batch",approval=token).status_code == 403
    assert call(admin,"deliver",approval=token).status_code == 403
    send.side_effect = lambda *args: {"code":0, "data":{"message_id":"123", "target_collaboration":{"id":"456"}}}
    assert call(client,"deliver",approval=token).data["data"]["can_batch"]
    assert [a.args[3] for a in send.call_args_list] == ["im","invite"]
    assert send.call_args.args[4]["rate"] == 700
    monkeypatch.setattr(d, "read", Mock(return_value={"target_collaboration":{
        "id":"456", "creators":[{"creator_open_id":"first"}],
        "products":[{"id":task.external_product_id,"commission":{"rate":700,"shop_ads_commission_rate":300}}]}}))
    monkeypatch.setattr(d, "fetch", lambda *args: [(1, {"0":"user0"})])
    if failure != "none":
        success = send.side_effect
        send.side_effect = OAuthFlowError(OAUTH_RATE_LIMITED) if failure == "limit" else TimeoutError()
        first = call(client,"batch",approval=token).data["data"]
        assert first["retry_after"] == (120 if failure == "limit" else 0)
        assert first["batch_status"] == ("retry" if failure == "limit" else "unknown")
        send.side_effect = success
        assert call(client,"batch",approval=token).status_code == 400
        assert send.call_count == 3
        if failure == "timeout":
            return
        d.OutreachDelivery.objects.filter(status="retry").update(updated_at=timezone.now()-timedelta(minutes=3))
        send.reset_mock()
    for _ in range(7):
        result = call(client,"batch",approval=token)
        assert result.status_code == 200, result.data
        assert result.data["data"]["batch_count"] == 50
    assert call(client,"batch",approval=token).data["data"]["batch_count"] == 0
    recipients = [uid for a in send.call_args_list[-7:] for uid in a.args[4]["uids"]]
    assert len(set(recipients)) == len(recipients) == 350 and "0" not in recipients
    assert all(a.args[3] == "invite" for a in send.call_args_list[2:])
    assert d.OutreachDelivery.objects.filter(channel="invite",status="accepted").count() == 351
    draft.refresh_from_db()
    draft.plan["rate"] = 800
    draft.save()
    assert call(client,"batch",approval=token).status_code == 403


@pytest.mark.parametrize("key", ["target_collaboration_conflicts","invalid_open_id_list","invalid_product_id_list"])
def test_zero_code_with_invalid_items_is_not_success(key):
    row = d.OutreachDelivery(channel="invite")
    d.record([row], {"code":0, "data":{"target_collaboration":{"id":"42"},key:["invalid"]}})
    assert row.status == "failed" and not row.receipt


def test_history_scope_and_dedup(setup_market, monkeypatch):
    from datetime import datetime
    _, _, _, task = setup_market
    crm = d.OutreachCRMRow.objects.create(tenant=task.tenant, store=task.store, channel="invite",
        created_at=datetime(2026,12,29,17,23,tzinfo=d.BJ),
        fields={"商品ID":task.external_product_id,"任务名":"HY154","邀约内容":"Hello","发送成功次数":"3*50"})
    def history(request, product, start, end):
        for i in range(4):
            request(str(i),{},None)
            yield start, {str(j) for j in range(i*49,i*49+50)}
    def read(path, params, body):
        return {"target_collaboration":{"name":"HY154+2026-12-29","message":"Other" if path=="3" else "Hello"}}
    monkeypatch.setattr(d, "api", lambda task: read)
    monkeypatch.setattr(d, "fetch", history)
    assert d.historical_count(task, crm.pk) == 148
    monkeypatch.setattr(d, "fetch", lambda *args: [])
    with pytest.raises(d.ValidationError):
        d.historical_count(task, crm.pk)


def test_full_batch_payload_preserves_rate(monkeypatch):
    post = Mock()
    monkeypatch.setattr(d, "post", post)
    uids = [str(i) for i in range(50)]
    d.send(None,Mock(task_no="DRJL", external_product_id="1737884917968700700"),{"uid":"0"},"invite",
           dict(approval="test",uids=uids,invite_message="Hello",rate=700,ads_rate=300,
                email="test@example.com",expires=1988888888,free_sample=True))
    body = post.call_args.args[3]
    assert body["creator_user_open_ids"] == uids
    assert body["products"] == [{"id":"1737884917968700700","target_commission_rate":700,"shop_ads_commission_rate":300}]
