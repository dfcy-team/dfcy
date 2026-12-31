from unittest.mock import patch, Mock

import pytest
from django.utils import timezone

from apps.sales_reviews.models import ProductReview, ReviewSettings, ReviewReply, ReviewPolicy
from apps.sales_reviews.service import READ, MANAGE, decision
from tests.test_sales_management import create_scope, user_for, grant, client_for

pytestmark = pytest.mark.django_db
BASE = "/api/internal/sales-management/reviews/"


def enable_test_channel(user, store, key):
    ReviewPolicy.objects.create(store=store, editor=user, overrides=[], delivery={
        key: {"enabled": True, "since": "2020-01-01T00:00:00+00:00"}
    })


@pytest.fixture
def shop():
    tenant, _, store, _ = create_scope("reviews")
    user = user_for(tenant, "reviewer")
    grant(user, READ)
    return user, store, client_for(user), f"{BASE}{store.pk}/"


def test_scope_and_no_write(shop):
    user, store, client, url = shop
    other = create_scope("other")[2]
    assert [s["id"] for s in client.get(BASE).data["data"]["stores"]] == [store.pk]
    assert client.get(f"{BASE}{other.pk}/").status_code == 404
    assert client.post(url+"sync/").status_code == 403
    assert not ReviewSettings.objects.exists()


def test_rules_and_backlog(shop):
    user, store, client, url = shop
    grant(user, MANAGE)
    old = timezone.now()
    data = dict(scheduled=True, auto_enabled=True, templates=[dict(name="EN", language="en", content="Thanks")],
                rules=[dict(template="EN", stars=[4, 5], priority=1, enabled=True, include=[], exclude=[])])
    from apps.sales_reviews.workspace import config_data
    assert client.post(url+"settings/", data, format="json").status_code == 400
    trial = {**config_data(store), **data, "stars":5, "text":"Great"}
    result = client.post(url+"trial/", trial, format="json").data["data"]
    assert result["mode"] == "auto" and not result["outbound"]
    data["trial_proof"] = result["trial_proof"]
    assert client.post(url+"settings/", data, format="json").status_code == 200
    config = ReviewSettings.objects.get()
    review = ProductReview(store=store, platform="shopee", stars=5, text="Great", posted=old, replied=False)
    assert decision(review, config) == ("confirm", "Thanks")
    review.posted = timezone.now()
    assert decision(review, config) == ("auto", "Thanks")
    data["templates"] = []
    assert client.post(url+"settings/", data, format="json").status_code == 400
    assert client.get(url).data["data"]["settings"]["templates"][0]["name"] == "EN"


@pytest.mark.parametrize("status", ["sent", "unknown", "rejected"])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_single_attempt(shop, status):
    user, store, client, url = shop
    grant(user, MANAGE)
    enable_test_channel(user, store, "manual")
    row = ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id="12",
                                       first_seen_at=timezone.now(), imported_history=False,
                                       stars=5, posted=timezone.now(), replied=False)
    payload = dict(id=row.pk, content="Thanks")
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.post_reply") as post:
        factory.return_value.authorization = Mock(pk=11, platform_store_id="1", platform="shopee")
        factory.return_value._request.return_value = {"response":{"more":False, "item_comment_list":[
            dict(comment_id=12, item_id="", rating_star=5, create_time=int(row.posted.timestamp()))]}}
        confirmation = client.post(url+"confirm-preview/", payload, format="json").data["data"]
        payload.update(proof=confirmation["proof"], confirmed=True)
        post.return_value = status
        if status == "unknown":
            post.side_effect = TimeoutError
        assert client.post(url+"reply/", payload, format="json").data["data"]["status"] == status
        assert client.post(url+"reply/", payload, format="json").status_code == 400
        post.assert_called_once()
    assert ReviewReply.objects.get().status == status
    assert client.get(url+"?state=history").data["data"]["count"] == 1


def test_repeated_shopee_sync_and_pagination(shop):
    from apps.sales_reviews.service import synchronize
    user, store, _, _ = shop
    config = ReviewSettings.objects.create(store=store, editor=user)
    row = dict(comment_id=15, item_id=34, rating_star=5, comment="Great", create_time=1700000000)
    pages = [{"response": {"more": True, "next_cursor": "next", "item_comment_list": [row]}},
             {"response": {"more": False, "item_comment_list": []}}]
    with patch("apps.sales_reviews.service.client_for") as factory:
        client = factory.return_value
        client.authorization = Mock(platform="shopee", platform_store_id="123", store_id=store.pk)
        client._request.side_effect = pages * 2
        result = synchronize(config)
        assert result["sync_kind"] == "首次导入"
        assert result["earliest"] == result["latest"] == "2023-11-14T22:13:20+00:00"
        config.refresh_from_db()
        assert synchronize(config)["sync_kind"] == "例行增量"
        assert client._request.call_args_list[1].args[1]["cursor"] == "next"
    assert ProductReview.objects.get().text == "Great"
    assert not ReviewReply.objects.exists()


def test_lazada_detail_and_sku(shop):
    from apps.sales_reviews.platforms import lazada_rows
    from tests.test_sales_management import create_order
    _, store, _, _ = shop
    create_order(store.tenant, store, "review")
    client = Mock()
    review = dict(id=18, product_id="PRODUCT-review", order_id="ORDER-review", review_type="PRODUCT_REVIEW",
                  ratings={"product_rating": 4}, review_content="Nice", submit_time=1700000000000,
                  seller_reply="", can_reply=False)
    client._request.side_effect = [{"data": {"id_list": [18], "page_size": 10, "total": 1}},
                                   {"data": {"review_list": [review]}}]
    (key, data), = lazada_rows(client, store, None)
    assert key == "18" and data["replied"] is None and data["sku"] == "SKU-review"


@pytest.mark.parametrize("platform,payload,expected", [
    ("shopee", {"response": {"result_list": [{"comment_id": 27, "fail_error": ""}]}}, "sent"),
    ("shopee", {"response": {"result_list": [{"comment_id": 27, "fail_error": "invalid"}]}}, "rejected"),
    ("shopee", {"response": {"result_list": [{"comment_id": 28, "fail_error": ""}]}}, "unknown"),
    ("lazada", {"success": True, "data": True}, "sent"),
    ("lazada", {"success": False}, "rejected"),
    ("lazada", {}, "unknown"),
])
@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_reply_receipt(shop, platform, payload, expected):
    user, store, _, _ = shop
    grant(user, MANAGE)
    enable_test_channel(user, store, "manual")
    from apps.sales_reviews.platforms import post_reply
    client = Mock(platform_config={"partner_id": 10, "app_key": "example"})
    client.authorization = Mock(platform=platform, platform_store_id="14", store_id=store.pk, status="active",
                                expires_at=None, region="PH")
    client.custody.retrieve_secret.return_value = "example"
    client.custody.retrieve_access_token.return_value = "example"
    client.http.request.return_value.json.return_value = payload
    row = ProductReview(platform=platform, shop="14", store=store, external_id="27",
                        posted=timezone.now(), first_seen_at=timezone.now(), imported_history=False)
    with patch("apps.sales_reviews.platforms.get_runtime_platform_config", return_value={"api_host": "https://example.invalid"}):
        from django.core import signing
        from apps.sales_reviews.service import manual_proof
        proof = signing.dumps(manual_proof(row, user, "Thanks", client), salt="reviews.confirm")
        assert post_reply(client, row, "Thanks", operator=user, automatic=False, proof=proof) == expected
    assert client.http.request.call_count == 1
    assert client.http.request.call_args.kwargs["retry"] is False


@patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True)
def test_automatic_replies_only_for_new_eligible_reviews(shop):
    from datetime import timedelta
    from apps.sales_reviews.service import synchronize
    user, store, _, _ = shop
    grant(user, MANAGE)
    enable_test_channel(user, store, "auto")
    now = timezone.now()
    config = ReviewSettings.objects.create(
        store=store, editor=user, auto_enabled=True, last_sync=now, enabled_since=now-timedelta(minutes=1),
        templates=[dict(name="EN", language="en", content="Thanks")],
        rules=[dict(template="EN", stars=[4, 5], priority=1, enabled=True, include=[], exclude=["late"])],
    )
    base = dict(item_id=34, rating_star=5, comment="Great", create_time=int(now.timestamp()))
    rows = [dict(base, comment_id=1), dict(base, comment_id=2, rating_star=4),
            dict(base, comment_id=3, comment="refund"), dict(base, comment_id=4, comment="late"),
            dict(base, comment_id=5, comment_reply={"reply": "Done"}),
            dict(base, comment_id=6, create_time=1700000000)]
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.post_reply") as post:
        client = factory.return_value
        client.authorization = Mock(platform="shopee", platform_store_id="123", store_id=store.pk)
        client._request.return_value = {"response": {"more": False, "item_comment_list": rows}}
        post.return_value = "sent"
        synchronize(config)
        synchronize(config)
        post.assert_called_once()
    assert ProductReview.objects.count() == 6
    reply = ReviewReply.objects.get()
    assert reply.automatic and reply.review.external_id == "1" and reply.content == "Thanks"
    assert reply.review.replied is True

def test_shopee_media_and_non_editable(shop):
    from apps.sales_reviews.platforms import shopee_rows
    client = Mock()
    client._request.return_value = {"response": {"more": False, "item_comment_list": [
        dict(comment_id=1, item_id=45, rating_star=5, comment="", create_time=1700000000,
             editable=False, media={"image_url_list": ["https://example.invalid/review.jpg"]})]}}
    (_, data), = shopee_rows(client)
    assert data["images"] == ["https://example.invalid/review.jpg"]
    assert data["replied"] is None


@pytest.mark.parametrize("flag, replied, restricted", [
    ("true", False, False), ("false", None, True), (None, None, None), ("unexpected", None, None),
])
def test_lazada_documented_string_fields(shop, flag, replied, restricted):
    from apps.sales_reviews.platforms import lazada_rows
    from tests.test_sales_management import create_order
    _, store, _, _ = shop
    create_order(store.tenant, store, "flags")
    client = Mock()
    row = dict(id="9", product_id="22", review_type="PRODUCT_REVIEW",
               ratings={"product_rating":"5"}, submit_time="1700000000000", can_reply=flag)
    client._request.side_effect = [{"data":{"id_list":["9"],"page_size":10,"total":1}},
                                   {"data":{"review_list":[row]}}]
    (_, data), = lazada_rows(client, store, None)
    assert data["replied"] is replied and data["reply_restricted"] is restricted


def test_lazada_rating_without_optional_fields(shop):
    from apps.sales_reviews.platforms import lazada_rows
    from tests.test_sales_management import create_order
    _, store, _, _ = shop
    create_order(store.tenant, store, "stars")
    client = Mock()
    row = dict(id=9, product_id=22, order_id=13, review_type="PRODUCT_REVIEW",
               ratings={"product_rating": 5}, submit_time=1700000000000, can_reply=False)
    client._request.side_effect = [{"data": {"id_list": [9], "page_size": 10, "total": 1}},
                                   {"data": {"review_list": [row]}}]
    (_, data), = lazada_rows(client, store, None)
    assert data["text"] == data["response"] == ""
    assert data["replied"] is None


def test_review_dispatch_isolated_from_shared_workers(shop):
    from django.conf import settings
    from apps.sales_reviews.tasks import dispatch_review_sync
    user, store, client, url = shop
    grant(user, MANAGE)
    config = ReviewSettings.objects.create(store=store, editor=user, scheduled=True)
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        assert client.post(url+"sync/").status_code == 200
        from apps.sales_reviews.models import ReviewEvent
        event = ReviewEvent.objects.get()
        enqueue.assert_called_once_with(args=[config.pk, user.pk, event.pk], queue="sales-reviews", retry=False)
        event.status = "success"
        event.save()
        enqueue.reset_mock()
        dispatch_review_sync()
        ReviewEvent.objects.filter(kind="sync").update(status="success")
        dispatch_review_sync()
        enqueue.assert_called_once_with(args=[config.pk, None, ReviewEvent.objects.latest("pk").pk], queue="sales-reviews", retry=False)
    assert settings.CELERY_BEAT_SCHEDULE["dispatch-review-sync"]["options"]["queue"] == "sales-reviews"
    assert settings.CELERY_BEAT_SCHEDULE["dispatch-review-sync"]["schedule"] == 60

def test_lazada_empty_history_without_ids_or_total(shop):
    from apps.sales_reviews.platforms import lazada_rows, ReviewUnavailable
    from tests.test_sales_management import create_order
    _, store, _, _ = shop
    create_order(store.tenant, store, "empty")
    client = Mock()
    page = {"current": 1, "page_size": 10}
    client._request.return_value = {"success": True, "data": page}
    assert list(lazada_rows(client, store, None)) == []
    for response in ({"success": False, "data": page}, {"success": True, "data": {**page, "total": 1}}):
        client._request.return_value = response
        with pytest.raises(ReviewUnavailable):
            list(lazada_rows(client, store, None))


def test_production_review_consumer():
    from pathlib import Path
    compose = Path(__file__).resolve().parents[2] / "deploy/production-control/production-compose.yml"
    assert "  celery-sales-reviews:\n    <<: *sync-worker\n    command: celery -A config worker --queues=sales-reviews --concurrency=1" in compose.read_text(encoding="utf-8")


def test_review_beijing_date_bounds(shop):
    from datetime import datetime, UTC, timedelta
    _, store, client, url = shop
    midnight = datetime(2026, 12, 20, 16, tzinfo=UTC)
    for i, offset in enumerate([-1, 0, 86399, 86400]):
        ProductReview.objects.create(store=store, platform="shopee", shop="1", external_id=str(i),
                                     product=str(i), stars=5, posted=midnight + timedelta(seconds=offset))
    def products(**params):
        return {r["product"] for r in client.get(url, params).data["data"]["rows"]}
    assert products(start="2026-12-21", end="2026-12-21") == {"1", "2"}
    assert products(start="2026-12-21") == {"1", "2", "3"}
    assert products(end="2026-12-21") == {"0", "1", "2"}


def test_shopee_sku_uses_order_identity(shop, django_assert_num_queries):
    from apps.sales_reviews.platforms import shopee_rows
    from tests.test_sales_management import create_order
    _, store, _, _ = shop
    create_order(store.tenant, store, "lookup")
    client = Mock()
    client.authorization = Mock(store_id=store.pk, store=store)
    row = dict(comment_id=15, item_id="PRODUCT-lookup", order_sn="ORDER-lookup",
               rating_star=5, create_time=1700000000)
    client._request.return_value = {"response": {"more": False, "item_comment_list": [row]}}
    with django_assert_num_queries(1) as queries:
        (_, data), = shopee_rows(client)
    assert data["sku"] == "SKU-lookup"
    sql = queries.captured_queries[0]["sql"].lower()
    assert all(field in sql for field in ("tenant_id", "platform_id", "store_id", "external_order_id"))



def test_lazada_history_parallel_bounded_and_paginated(shop):
    import json
    from threading import Barrier, get_ident
    from apps.sales_reviews.platforms import lazada_rows
    from tests.test_sales_management import create_order

    _, store, _, _ = shop
    for index in range(5):
        create_order(store.tenant, store, str(index))
    main = get_ident()
    first_batch = Barrier(4, timeout=3)
    calls = []
    client = Mock()

    def request(path, query):
        if path == "/rest/review/seller/history/list":
            item, page = query["item_id"], query["current"]
            calls.append((item, page, get_ident()))
            if page == 1 and len(calls) <= 4:
                first_batch.wait()
            if item != "PRODUCT-0":
                return {"success": True, "data": {"current": 1, "page_size": 10}}
            return {"data": {"id_list": [page], "page_size": 1, "total": 2}}
        assert path == "/rest/review/seller/list/v2" and get_ident() == main
        assert json.loads(query["id_list"]) == [1, 2]
        row = dict(id=1, product_id="PRODUCT-0", order_id="ORDER-0",
                   review_type="PRODUCT_REVIEW", ratings={"product_rating": 5},
                   submit_time=1700000000000, can_reply=True)
        return {"data": {"review_list": [row, dict(row, id=2)]}}

    client._request.side_effect = request
    assert [(key, data["sku"]) for key, data in lazada_rows(client, store, None)] == [
        ("1", "SKU-0"), ("2", "SKU-0")]
    assert len({thread for _, _, thread in calls}) == 4
    assert sorted((item, page) for item, page, _ in calls) == sorted(
        [(f"PRODUCT-{i}", 1) for i in range(5)] + [("PRODUCT-0", 2)])


def test_lazada_history_error_preserves_sync_watermark(shop):
    from apps.sales_reviews.service import synchronize, ReviewUnavailable
    from tests.test_sales_management import create_order

    user, store, _, _ = shop
    create_order(store.tenant, store, "failed")
    previous = timezone.now()
    config = ReviewSettings.objects.create(store=store, editor=user, last_sync=previous)
    with patch("apps.sales_reviews.service.client_for") as factory:
        factory.return_value.authorization.platform = "lazada"
        factory.return_value._request.side_effect = ReviewUnavailable("history unavailable")
        metrics = {}
        with pytest.raises(ReviewUnavailable):
            synchronize(config, metrics=metrics)
        assert metrics["requested_from"] and metrics["requested_until"]
        assert metrics["coverage_complete"] is False
    config.refresh_from_db()
    assert config.last_sync == previous
    assert not ReviewReply.objects.exists()


@pytest.mark.parametrize("limited", [1, 3])
def test_lazada_retries_only_throttled_read_page(shop, limited):
    from rest_framework.exceptions import ValidationError
    from apps.sales_reviews.platforms import lazada_rows, ReviewUnavailable
    from tests.test_sales_management import create_order

    _, store, _, _ = shop
    create_order(store.tenant, store, "limited")
    client = Mock()
    error = ValidationError("limited")
    error.controlled_code = "ApiCallLimit"
    client._request.side_effect = [error] * limited + [{"success": True, "data": {"current": 1, "page_size": 10}}]
    with patch("time.sleep") as sleep:
        if limited == 1:
            assert list(lazada_rows(client, store, None)) == []
        else:
            with pytest.raises(ReviewUnavailable, match="限流"):
                list(lazada_rows(client, store, None))
    assert [c.args[0] for c in sleep.call_args_list] == [2, 4][:limited]
    assert client._request.call_count == sleep.call_count + 1
    assert all(c == client._request.call_args_list[0] for c in client._request.call_args_list)


@pytest.mark.parametrize("age,status,reused", [
    (250, "已同步 0 条", True), (300, "已同步 1 条", False),
    (20, "同步未完成", False), (-1, "已同步 1 条", False),
])
def test_lazada_manual_sync_reuses_only_recent_success(shop, age, status, reused):
    from datetime import timedelta

    user, store, client, url = shop
    grant(user, MANAGE)
    store.platform.platform_type = "lazada"
    store.platform.save(update_fields=["platform_type"])
    previous = timezone.now() - timedelta(seconds=age)
    config = ReviewSettings.objects.create(store=store, editor=user, last_sync=previous, status=status)
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        result = client.post(url+"sync/", {"reuse_recent": True}, format="json")
        assert result.status_code == 200
        if reused:
            enqueue.assert_not_called()
            assert result.data["data"]["reused_at"] == previous
        else:
            enqueue.assert_called_once()
    config.refresh_from_db()
    assert config.last_sync == previous and config.status == status


def test_lazada_partial_detail_batch_does_not_advance_sync(shop):
    from apps.sales_reviews.service import synchronize, ReviewUnavailable
    from tests.test_sales_management import create_order

    user, store, _, _ = shop
    create_order(store.tenant, store, "partial")
    config = ReviewSettings.objects.create(store=store, editor=user)
    with patch("apps.sales_reviews.service.client_for") as factory:
        client = factory.return_value
        client.authorization.platform = "lazada"
        client._request.side_effect = [
            {"data": {"id_list": [1, 2], "page_size": 10, "total": 2}},
            {"data": {"review_list": [{"id": 1}]}},
        ]
        with pytest.raises(ReviewUnavailable, match="详情不完整"):
            synchronize(config)
    config.refresh_from_db()
    assert config.last_sync is None and not ProductReview.objects.exists()


def test_lazada_review_read_scope_expires_and_spaces_requests():
    from apps.sales_reviews.platforms import _LazadaReviewReads

    client = Mock()
    client.custody.retrieve_access_token.side_effect = [object(), object(), object()]
    client.custody.retrieve_secret.return_value = object()
    scope = _LazadaReviewReads(client)
    with patch("apps.sales_reviews.platforms.time.monotonic", return_value=100) as clock, patch("time.sleep") as sleep:
        first = scope.retrieve_access_token("example")
        assert scope.retrieve_access_token("example") is first
        assert scope.retrieve_secret("example") is not first
        assert scope.retrieve_access_token("different") is not first
        scope.request("GET", "https://example.invalid")
        scope.request("GET", "https://example.invalid")
        sleep.assert_called_once_with(0.25)
        clock.return_value += 31
        scope.retrieve_access_token("different")
    assert client.custody.retrieve_access_token.call_count == 3
    assert client.http.request.call_count == 2


def test_lazada_review_overlapping_pages_fetch_each_detail_once(shop):
    from apps.sales_reviews.platforms import lazada_rows
    from tests.test_sales_management import create_order

    _, store, _, _ = shop
    create_order(store.tenant, store, "overlap")
    client = Mock()
    client._request.side_effect = [
        {"data": {"id_list": [1, 2], "page_size": 2, "total": 4}},
        {"data": {"id_list": [2, 3], "page_size": 2, "total": 4}},
        {"data": {"review_list": [dict(id=i, review_type="OTHER") for i in (1, 2, 3)]}},
    ]
    assert list(lazada_rows(client, store, None)) == []
    assert client._request.call_args.args[1] == {"id_list": "[1, 2, 3]"}


def test_lazada_scoped_client_is_discarded_on_error(shop):
    from apps.sales_reviews.platforms import lazada_rows, ReviewUnavailable
    from tests.test_sales_management import create_order

    _, store, _, _ = shop
    create_order(store.tenant, store, "cleanup")
    used = []

    class Client:
        custody = Mock()
        http = Mock()

        def _request(self, path, query):
            used.append(self)
            self.custody.retrieve_access_token("example")
            raise ReviewUnavailable("stop")

    original = Client()
    with pytest.raises(ReviewUnavailable, match="stop"):
        list(lazada_rows(original, store, None))
    assert used[0] is not original
    assert used[0].custody._values == {}
    assert original.custody is Client.custody and original.http is Client.http
