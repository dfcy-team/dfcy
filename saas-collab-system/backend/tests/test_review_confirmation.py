from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
from django.utils import timezone

from apps.sales_reviews.models import ProductReview, ReviewReply
from apps.sales_reviews.service import MANAGE
from tests.test_sales_management import grant
from tests.test_sales_reviews import shop, enable_test_channel, BASE

pytestmark = pytest.mark.django_db


@pytest.fixture
def historical(shop):
    user, store, client, url = shop
    grant(user, MANAGE)
    enable_test_channel(user, store, "manual")
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="121",
        product="7", stars=2, posted=timezone.now()-timedelta(days=10), imported_history=True,
        text="Old", replied=False)
    return client, url, row


def test_protected_manual_history_no_dispatch(historical):
    client, url, row = historical
    payload = dict(id=row.pk, content="Thanks")
    with patch("apps.sales_reviews.service.client_for", side_effect=AssertionError):
        result = client.post(url+"confirm-preview/", payload, format="json").data["data"]
        assert result["historical"] and not result["outbound"] and not result.get("proof")
        assert client.post(url+"reply/", payload, format="json").status_code == 403
    assert not ReviewReply.objects.exists()
    assert client.get(BASE, {"view":"list","export":"xlsx"}).status_code == 403


@pytest.mark.parametrize("change", ["content","review","platform","duplicate","toggle","expired","revoked","overlap","none"])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_manual_history_confirmation_bound_to_current_state(historical, change):
    client, url, row = historical
    payload = dict(id=row.pk, content="Thanks")
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.post_reply") as post:
        remote = factory.return_value
        remote.authorization = Mock(pk=5, platform_store_id="1", platform="shopee")
        item = dict(item_id=7, comment_id=121, rating_star=2, comment="Old", create_time=int(row.posted.timestamp()))
        remote._request.return_value = {"response": {"item_comment_list":[item], "more":False}}
        post.return_value = "sent"
        assert client.post(url+"reply/", payload, format="json").status_code == 400
        preview = client.post(url+"confirm-preview/", payload, format="json").data["data"]
        payload.update(proof=preview["proof"], confirmed=True)
        if change == "overlap":
            from apps.sales_reviews.service import READ
            from tests.test_sales_management import user_for, client_for
            peer = user_for(row.store.tenant, "second-reviewer")
            for code in (READ, MANAGE):
                grant(peer, code)
            other = client_for(peer)
            second = dict(id=row.pk, content="Another reply")
            second["proof"] = other.post(url+"confirm-preview/", second, format="json").data["data"]["proof"]
            second["confirmed"] = True
            attempts = []

            def overlapping_request(*args, **kwargs):
                attempts.append(other.post(url+"reply/", second, format="json").status_code)
                return "sent"

            post.side_effect = overlapping_request
            assert client.post(url+"reply/", payload, format="json").data["data"]["status"] == "sent"
            assert attempts == [400] and ReviewReply.objects.filter(review=row).count() == 1
            post.assert_called_once()
            return
        if change == "content":
            payload["content"] = "Other"
        elif change == "review":
            ProductReview.objects.filter(pk=row.pk).update(stars=3)
        elif change == "platform":
            item["comment_reply"] = {"reply":"Done"}
        elif change == "duplicate":
            ReviewReply.objects.create(review=row, operator=row.store.reviewpolicy.editor, content="Earlier", automatic=False, status="unknown")
        elif change == "revoked":
            operator = row.store.reviewpolicy.editor
            operator.is_active = False
            operator.save()
        elif change == "expired":
            with patch("django.core.signing.time.time", return_value=timezone.now().timestamp()+181):
                assert client.post(url+"reply/", payload, format="json").status_code == 400
                post.assert_not_called()
            payload["proof"] = client.post(url+"confirm-preview/", payload, format="json").data["data"]["proof"]
            change = "none"
        elif change == "toggle":
            policy = row.store.reviewpolicy
            policy.delivery = {}
            policy.save()
        response = client.post(url+"reply/", payload, format="json")
        if change == "none":
            assert response.status_code == 200
            assert client.post(url+"reply/", payload, format="json").status_code == 400
            post.assert_called_once()
        else:
            assert response.status_code in (400,403)
            post.assert_not_called()


def test_translation_is_scoped_cached_and_recoverable(shop, historical, settings):
    from apps.sales_reviews.translation import fill, translate
    from apps.sales_reviews.models import ReviewTranslation
    from rest_framework.exceptions import PermissionDenied
    user, store, *_ = shop
    row = historical[2]
    provider = Mock()
    settings.SALES_REVIEW_TRANSLATORS = {(store.tenant_id+1, store.pk): provider}
    with pytest.raises(PermissionDenied):
        translate(store, user, "sample", "zh", "en")
    provider.translate_general.assert_not_called()
    settings.SALES_REVIEW_TRANSLATORS = {(store.tenant_id, store.pk): provider}
    provider.translate_general.return_value = {"Code": "200", "Data": {"Translated": "样本"}}
    other = ProductReview.objects.get(pk=row.pk)
    other.pk, other.external_id = None, "122"
    other.save()
    ids = [row.pk, other.pk]
    assert fill(store, user, ids, False)["translated"] == 2
    assert fill(store, user, ids, False)["cached"] == 2
    provider.translate_general.assert_called_once()
    provider.translate_general.side_effect = TimeoutError()
    assert fill(store, user, ids[:1], True)["failed"] == 1
    assert ReviewTranslation.objects.get(review=row).chinese == "样本"
    row.text = "changed"
    row.save()
    assert fill(store, user, ids[:1], False)["failed"] == 1
    provider.translate_general.side_effect = None
    assert fill(store, user, ids[:1], False)["translated"] == 1
    assert translate(store, user, "你好", "zh", "en") == "样本"
    assert provider.translate_general.call_args.kwargs["TargetLanguage"] == "en"


@pytest.fixture
def notice(shop, settings):
    settings.FEISHU_SYSTEM_BASE_URL = "https://example.invalid"
    from apps.integrations.models import FeishuConfigRule, FeishuConnection, FeishuIdentity
    from apps.sales_reviews.alerts import DEFAULT, SCENE, detect
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    user, store, *_ = shop
    grant(user, MANAGE)
    enable_test_channel(user, store, "alert")
    cfg = dict(DEFAULT, enabled=True, auto_assign=True, owner=user.pk, channels=["feishu"])
    ReviewPolicy.objects.filter(store=store).update(alerts=cfg)
    store.refresh_from_db()
    audit = dict(tenant=store.tenant, created_by=user, updated_by=user)
    FeishuConnection.objects.create(**audit, enabled=True, app_id="fixture", app_secret_ref="TEST_ONLY")
    FeishuIdentity.objects.create(tenant=store.tenant, user=user, open_id="fixture")
    FeishuConfigRule.objects.create(**audit, kind="notification", name="fixture", code="fixture",
        enabled=True, config={"scene": SCENE, "recipient_user_ids": [user.pk]})
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="121",
        product="7", stars=1, posted=timezone.now(), first_seen_at=timezone.now(),
        imported_history=False, text="sample", replied=False)
    return user, store, row, cfg


@pytest.mark.parametrize("condition", ["normal", "revoked", "disabled", "ambiguous", "history", 30, 60, 90, 300, "resolved", "reopened"])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_fresh_event_only_and_one_attempt(notice, condition, django_capture_on_commit_callbacks, settings):
    from apps.sales_reviews.alerts import detect
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.sales_reviews.notifications import _deliver
    user, store, row, cfg = notice
    if condition == "history":
        row.imported_history = True
        row.save()
    with patch("apps.sales_reviews.notifications.FeishuMessageService") as service:
        send = service.return_value.send
        if condition == "ambiguous":
            send.side_effect = TimeoutError()
        with django_capture_on_commit_callbacks(execute=True):
            issue = detect(row, cfg)
            if isinstance(condition, int):
                ReviewEvent.objects.filter(kind="alert").update(created=timezone.now()-timedelta(seconds=condition))
            if condition == "resolved":
                issue.state = "resolved"
                issue.save()
            if condition == "reopened":
                ReviewPolicy.objects.filter(store=store).update(delivery={
                    "alert":{"enabled":True,"since":timezone.now().isoformat()}})
            if condition == "revoked":
                user.is_active = False
                user.save()
            if condition == "disabled":
                ReviewPolicy.objects.filter(store=store).update(delivery={})
        if isinstance(condition, int) or condition in ("normal", "ambiguous"):
            event = ReviewEvent.objects.get(kind="alert")
            assert event.data["in_window"] and event.data["channel"] == "feishu", event.data
            send.assert_called_once()
            _deliver(event.pk, "alert", user.pk)
            send.assert_called_once()
            assert ReviewEvent.objects.get(kind="delivery").status == ("unknown" if condition=="ambiguous" else "sent")
        else:
            send.assert_not_called()
            if condition != "history":
                assert ReviewEvent.objects.get(kind="delivery", status="skipped").data["reason"]


@pytest.mark.parametrize("kind", ["delivery", "reply"])
def test_verify_unknown_receipt_without_resend(shop, historical, kind):
    from apps.sales_reviews.models import ReviewEvent
    user, store, client, url = shop
    row = historical[2]
    if kind == "delivery":
        item = ReviewEvent.objects.create(store=store, kind=kind, action="首次预警", status="unknown")
    else:
        item = ReviewReply.objects.create(review=row, operator=user, content="sample", status="unknown")
    data = dict(kind=kind, id=item.pk, note="外部回执尚待核实")
    with patch("apps.sales_reviews.service.post_reply") as post, patch("apps.sales_reviews.notifications.FeishuMessageService") as feishu:
        assert client.post(url+"check-receipt/", data, format="json").status_code == 200
        assert client.post(url+"check-receipt/", data, format="json").status_code == 400
        item.refresh_from_db()
        assert item.status == "unknown"
        assert ReviewEvent.objects.get(kind="receipt").actor_id == user.pk
        found = client.get(BASE, {"view":"logs", "kind":kind, "status":"unknown"}).data["data"]["rows"]
        assert found[0]["checked"] == data["note"]
        assert client.get(BASE, {"view":"logs","kind":"receipt"}).data["data"]["count"] == 1
        post.assert_not_called()
        feishu.assert_not_called()


@pytest.mark.parametrize("scenario", ["crash", "offline", "race", "closed", "30min", "2h", "owner", "unknown", "protection"])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_notification_recovery(notice, django_capture_on_commit_callbacks, scenario):
    from apps.sales_reviews import notifications as n
    from apps.sales_reviews.alerts import detect
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    user, store, row, cfg = notice
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        issue = detect(row, cfg)
    record = ReviewEvent.objects.get(kind="delivery")
    assert record.status == "unattempted"
    assert len(callbacks) == 1
    now = timezone.now()
    if scenario == "owner":
        issue.owner = None
        issue.state = "unassigned"
        issue.save()
    if scenario == "unknown":
        ReviewEvent.objects.filter(pk=record.pk).update(status="unknown")
    if scenario in ("30min", "2h"):
        now += timedelta(minutes=30 if scenario=="30min" else 120)
    with patch.object(n, "FeishuMessageService") as service, patch.object(timezone, "now", return_value=now):
        send = service.return_value.send
        if scenario == "offline":
            with patch.object(n, "card", side_effect=ValueError()):
                n.recover_notifications()
            record.refresh_from_db()
            assert record.status == "unattempted" and "未通知" in record.data["reason"]
            send.assert_not_called()
            now += timedelta(minutes=3)
            timezone.now.return_value = now
        if scenario == "closed":
            from apps.integrations.feishu_delivery import card
            def close_after_check(*args):
                ReviewPolicy.objects.filter(store=store).update(delivery={})
                return card(*args)
            service.return_value.send.side_effect = AssertionError
            with patch.object(n, "card", side_effect=close_after_check):
                n.recover_notifications()
        if scenario == "race":
            send.side_effect = lambda *a, **kw: (n.recover_notifications(), "receipt")[1]
        if scenario == "protection":
            with patch.object(n.rules, "OUTBOUND_ALLOWED", False):
                n.recover_notifications()
        n.recover_notifications()
        callbacks[0]()
        n.recover_notifications()
        record.refresh_from_db()
        if scenario in ("crash","race","30min","offline"):
            send.assert_called_once()
            assert record.status == "sent"
        else:
            send.assert_not_called()
            assert record.status == ("unknown" if scenario=="unknown" else "skipped")


@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_workday_timeout_recovery_and_dedup(notice, django_capture_on_commit_callbacks):
    from apps.sales_reviews.alerts import detect, scan_due
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from apps.sales_reviews.notifications import recover_notifications
    from tests.test_reviews_v4 import FRIDAY, WORK
    user, store, row, cfg = notice
    cfg["calendar"] = WORK
    row.first_seen_at = row.posted = FRIDAY
    row.save()
    ReviewPolicy.objects.filter(store=store).update(alerts=cfg, delivery={
        "timeout": {"enabled": True, "since": (FRIDAY-timedelta(days=1)).isoformat()}})
    store.refresh_from_db()
    with patch("apps.sales_reviews.notifications.FeishuMessageService") as service, patch.object(
            timezone, "now", return_value=FRIDAY) as clock:
        with django_capture_on_commit_callbacks(execute=False):
            issue = detect(row, cfg)
            assert issue.due.weekday() == 0
            clock.return_value = FRIDAY + timedelta(days=1)
            scan_due()
            assert not ReviewEvent.objects.filter(kind="delivery").exists()
            clock.return_value = issue.due
            scan_due()
            scan_due()
        recover_notifications()
        recover_notifications()
        service.return_value.send.assert_called_once()
        assert ReviewEvent.objects.get(kind="delivery", status="sent").action == "到期升级"


@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_auth_failure_and_last_gate(notice, django_capture_on_commit_callbacks, shop):
    from apps.sales_reviews import notifications as n
    from apps.sales_reviews.alerts import detect
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    user, store, row, cfg = notice
    with django_capture_on_commit_callbacks(execute=False):
        detect(row, cfg)
    http = Mock()
    def disable(*args):
        ReviewPolicy.objects.filter(store=store).update(delivery={})
        return "fixture"
    with patch.object(n.MessageService, "_tenant_token", side_effect=[TimeoutError()]) as auth, patch(
            "apps.integrations.feishu_identity_service.PlatformHttpClient", return_value=http), patch(
            "apps.integrations.feishu_identity_service.get_custody_backend"):
        n.recover_notifications()
        assert ReviewEvent.objects.get(kind="delivery").status == "unattempted"
        assert shop[2].get(BASE, {"initial":"1"}).data["data"]["overview"]["notification_gaps"] == 1
        auth.side_effect = disable
        n.recover_notifications()
        assert ReviewEvent.objects.get(kind="delivery").status == "skipped"
        http.request.assert_not_called()


@pytest.mark.django_db(transaction=True)
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_two_workers_claim_one_delivery(notice):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from django.db import connections
    from apps.sales_reviews import notifications as n
    from apps.sales_reviews.alerts import detect
    from apps.sales_reviews.models import ReviewEvent
    user, store, row, cfg = notice
    with patch.object(n.transaction, "on_commit"):
        detect(row, cfg)
    event = ReviewEvent.objects.get(kind="alert")
    entered, released = Event(), Event()
    original = n._dispatch

    def pause(*args):
        entered.set()
        assert released.wait(10)
        original(*args)

    def consume():
        try:
            n._deliver(event.pk, "alert", user.pk)
        finally:
            connections.close_all()

    with patch.object(n, "_dispatch", side_effect=pause), patch.object(
            n, "FeishuMessageService") as service, ThreadPoolExecutor(2) as workers:
        first = workers.submit(consume)
        try:
            assert entered.wait(10)
            workers.submit(consume).result(timeout=10)
        finally:
            released.set()
        first.result(timeout=10)
        service.return_value.send.assert_called_once()
        assert ReviewEvent.objects.get(kind="delivery").status == "sent"
