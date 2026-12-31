from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.sales_reviews.models import ProductReview, ReviewEvent, ReviewReply
from apps.sales_reviews.service import MANAGE
from tests.test_sales_management import grant
from tests.test_sales_reviews import BASE, shop

pytestmark = pytest.mark.django_db


def config(client, store, mode=""):
    return client.get(BASE, {"view": "config", "store": store.pk, "mode": mode}).data["data"]


def test_scope_and_delivery_epochs(shop):
    user, store, client, url = shop
    initial = client.get(BASE).data["data"]
    assert not initial["can_set_defaults"] and initial["stores"][0]["readonly_reason"]
    assert client.get(BASE, {"view": "config", "store": store.pk, "mode": "defaults"}).status_code == 403
    grant(user, MANAGE)
    assert client.get(BASE).data["data"]["can_set_defaults"]
    data = config(client, store, "defaults")
    assert len(data["delivery"]) == 6 and not any(data["delivery"].values())
    data.update(mode="defaults", sections=[], update_delivery=True)
    data["delivery"]["manual"] = True
    save = lambda d: client.post(url+"configure/", d, format="json")
    assert save(data).status_code == 200
    assert save(data).status_code == 400
    old = timezone.now()
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="x",
                                       posted=old, first_seen_at=old, imported_history=False, stars=5, replied=False)
    from apps.sales_reviews.delivery import eligible_since
    assert eligible_since(store, "manual", row) and not eligible_since(store, "auto", row)
    data = config(client, store)
    assert data["delivery"]["manual"] is None and data["delivery_defaults"]["manual"]
    data["delivery"]["manual"] = False
    assert save(data).status_code == 200
    assert not eligible_since(store, "manual", row)
    data = config(client, store)
    data["delivery"]["manual"] = None
    assert save(data).status_code == 200
    assert not eligible_since(store, "manual", row)
    row.posted = row.first_seen_at = timezone.now()
    assert eligible_since(store, "manual", row)
    row.imported_history = True
    assert not eligible_since(store, "manual", row)
    row.imported_history = False
    row.posted = old - timedelta(days=1)
    assert not eligible_since(store, "manual", row)
    with patch("apps.sales_reviews.service.client_for") as factory:
        assert client.post(url+"reply/", {"id": row.pk, "content": "preview"}, format="json").status_code == 403
        factory.assert_not_called()
    assert not ReviewReply.objects.exists()
    assert ReviewEvent.objects.filter(kind="config", action__contains="外发").count() == 3
    assert not ReviewEvent.objects.filter(status__in=["queued", "pending"]).exists()


def test_restricted_shop_cannot_publish_or_edit_peer(shop):
    from apps.masterdata.models import StoreMaster
    from apps.permissions.models import DataScope
    user, store, client, url = shop
    peer = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="peer", name="peer")
    grant(user, MANAGE, DataScope.ScopeType.CUSTOM, {"store_ids": [store.pk]})
    initial = client.get(BASE).data["data"]
    assert not initial["can_set_defaults"]
    assert {s["id"]: s["manage"] for s in initial["stores"]} == {store.pk: True, peer.pk: False}
    data = config(client, store)
    data["delivery"]["alert"] = True
    assert client.post(f"{BASE}{peer.pk}/configure/", data, format="json").status_code == 404
    assert client.post(url+"configure/", dict(data, mode="defaults", sections=[], update_delivery=True),
                       format="json").status_code == 403
    assert not ReviewEvent.objects.exists()
    assert client.post(url+"configure/", data, format="json").status_code == 200
    assert not any(config(client, peer)["delivery_defaults"].values())


def test_reactivation_is_per_channel_and_never_replays(shop):
    from apps.sales_reviews.delivery import eligible_since
    from apps.sales_reviews.models import ReviewDefaults
    user, store, client, url = shop
    grant(user, MANAGE)

    def publish(**flags):
        data = config(client, store, "defaults")
        data["delivery"].update(flags)
        data.update(mode="defaults", sections=[], update_delivery=True)
        return client.post(url+"configure/", data, format="json").status_code

    assert publish(manual=1) == 400
    assert not ReviewDefaults.objects.exists()
    assert publish(auto=True, alert=True, timeout=True, daily=True, weekly=True) == 200
    now = timezone.now()
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="test",
        posted=now, first_seen_at=now, imported_history=False, stars=5, replied=False)
    assert eligible_since(store, "auto", row)
    assert eligible_since(store, "alert", row)
    assert eligible_since(store, "daily", start=now)
    assert not eligible_since(store, "weekly", start=now - timedelta(days=7))
    assert publish(auto=False, alert=False, daily=False) == 200
    assert publish(auto=True, alert=True, daily=True) == 200
    assert not eligible_since(store, "alert", row)
    assert not eligible_since(store, "daily", start=now)
    assert eligible_since(store, "timeout", row)
    assert eligible_since(store, "weekly", start=now)
    from apps.sales_reviews.service import send
    with patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True), patch("apps.sales_reviews.service.client_for") as factory:
        for _ in range(2):
            assert send(row.pk, store, user) is None
        factory.assert_not_called()
    assert not ReviewReply.objects.exists()
    assert not ReviewEvent.objects.exclude(kind="config").exists()



@pytest.mark.parametrize("retry", [False, True])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_pre_activation_sync_and_retry_only_ingest(shop, retry):
    from unittest.mock import Mock
    from apps.sales_reviews.models import ReviewSettings
    from apps.sales_reviews.service import synchronize

    user, store, client, url = shop
    grant(user, MANAGE)
    prior = timezone.now() - timedelta(minutes=10)
    cfg = ReviewSettings.objects.create(store=store, editor=user, auto_enabled=True,
        enabled_since=prior, last_sync=prior, templates=[dict(name="EN", language="en", content="Thanks")],
        rules=[dict(template="EN", stars=[5], priority=1, enabled=True, include=[], exclude=[])])
    data = config(client, store, "defaults")
    data.update(mode="defaults", sections=[], update_delivery=True)
    data["delivery"]["auto"] = True
    assert client.post(url+"configure/", data, format="json").status_code == 200
    event = ReviewEvent.objects.create(store=store, actor=user, kind="sync", status="running",
                                       data={"retry_of": 100} if retry else {})
    if not retry:
        event.created = prior
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.send") as send:
        remote = factory.return_value
        remote.authorization = Mock(platform="shopee", platform_store_id="123", store_id=store.pk)
        remote._request.return_value = {"response": {"more": False, "item_comment_list": [
            dict(item_id=1, comment_id=2, rating_star=5, comment="Good",
                 create_time=int(timezone.now().timestamp()) + 1)]}}
        synchronize(cfg, event=event)
        send.assert_not_called()
    assert ProductReview.objects.filter(store=store, replied=False).count() == 1
    assert not ReviewReply.objects.exists()



def test_alert_timeout_and_report_previews_do_not_enqueue(shop):
    from apps.audit.models import NotificationMessage
    from apps.sales_reviews.alerts import DEFAULT, detect, record_stage
    from apps.sales_reviews.models import ReviewPolicy
    from apps.sales_reviews.reports import mark_reports
    from apps.sales_reviews.worktime import BJ

    user, store, client, url = shop
    grant(user, MANAGE)
    now = timezone.now().astimezone(BJ)
    cfg = dict(DEFAULT, enabled=True, auto_assign=True, owner=user.pk, channels=["feishu"],
               reports_enabled=True, report_time="09:00", weekly_time="09:00",
               weekly_day=1, report_scopes=["store"])
    ReviewPolicy.objects.create(store=store, editor=user, alerts=cfg, delivery={
        k: {"enabled": True, "since": (now - timedelta(days=10)).isoformat()} for k in ("alert", "daily")
    })
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="test",
        posted=now, first_seen_at=now, imported_history=False, stars=1, replied=False)
    monday = (now + timedelta(days=8-now.isoweekday())).replace(hour=9, minute=0)
    with patch("apps.integrations.feishu_delivery.enqueue_rule", side_effect=AssertionError):
        issue = detect(row, cfg)
        for _ in range(2):
            record_stage(issue, "到期升级")
            mark_reports(monday)
            mark_reports((now + timedelta(days=1)).replace(hour=9, minute=0))
    events = ReviewEvent.objects.filter(kind__in=["alert", "report"])
    assert events.get(action="首次预警").data["in_window"]
    assert not events.get(action="到期升级").data["in_window"]
    assert not events.get(action="周报").data["in_window"]
    assert events.filter(action="日报", data__in_window=True).exists()
    assert not events.exclude(status__in=["preview", "skipped"]).exists()
    assert not NotificationMessage.objects.exists()
    assert not ReviewReply.objects.exists()



def test_defaults_do_not_erase_store_overrides_or_stale_form(shop):
    from apps.masterdata.models import StoreMaster
    user, store, client, url = shop
    peer = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="peer", name="peer")
    grant(user, MANAGE)
    local = config(client, store)
    local["delivery"].update(manual=False, weekly=True)
    assert client.post(url+"configure/", local, format="json").status_code == 200
    stale = config(client, store)
    base = config(client, peer, "defaults")
    base.update(mode="defaults", sections=[], update_delivery=True)
    base["delivery"].update(manual=True, daily=True)
    assert client.post(f"{BASE}{peer.pk}/configure/", base, format="json").status_code == 200
    stale["delivery"]["weekly"] = False
    assert client.post(url+"configure/", stale, format="json").status_code == 400
    result = client.get(BASE).data["data"]
    settings = {row["id"]: row["delivery"] for row in result["stores"]}
    assert not result["outbound"]
    assert settings[peer.pk]["manual"] and not settings[peer.pk]["weekly"]
    assert not settings[store.pk]["manual"] and settings[store.pk]["weekly"]
    assert all(row["daily"] for row in settings.values())
    assert not ReviewReply.objects.exists()
