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


def test_low_rate_is_preserved_in_draft_but_never_dispatched(monkeypatch):
    from rest_framework.exceptions import ValidationError
    from apps.influencers.marketplace import Plan

    plan = Plan(data=dict(channel="invite", limit=500, message="Hello", days=30, rate=700, ads_rate=300))
    assert plan.is_valid(), plan.errors
    assert (plan.data["rate"], plan.data["ads_rate"]) == (700, 300)
    monkeypatch.setattr(d, "approved", lambda token: True)
    monkeypatch.setattr(d, "checked", Mock(return_value=Mock(plan=plan.data, selected=[{}])))
    client = Mock()
    monkeypatch.setattr(d, "client_for", client)
    with pytest.raises(ValidationError, match="10%"):
        d.deliver(None, None, "test")
    client.assert_not_called()
