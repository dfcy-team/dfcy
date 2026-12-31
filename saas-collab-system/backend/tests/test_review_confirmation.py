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


@pytest.mark.parametrize("condition", ["normal", "revoked", "disabled", "ambiguous", "history", 30, 60, 90, 300, "resolved", "reopened"])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_fresh_event_only_and_one_attempt(shop, condition, django_capture_on_commit_callbacks, settings):
    settings.FEISHU_SYSTEM_BASE_URL = "https://example.invalid"
    from apps.integrations.models import FeishuConfigRule, FeishuConnection, FeishuIdentity
    from apps.sales_reviews.alerts import DEFAULT, SCENE, detect
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.sales_reviews.notifications import _deliver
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
        imported_history=condition=="history", text="sample", replied=False)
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
