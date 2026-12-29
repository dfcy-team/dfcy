from datetime import datetime, timedelta, timezone

import pytest

from apps.sales_reviews.alerts import DEFAULT, detect, phase, warning_at
from tests.test_reviews_v3 import setup  # noqa: F401

BJ = timezone(timedelta(hours=8))
FRIDAY = datetime(2026, 12, 25, 17, 30, tzinfo=BJ)
WORK = dict(days=[1, 2, 3, 4, 5], slots=[["09:00", "18:00"]], holidays=[], extra=[])
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("changes,day", [({}, 28), ({"holidays": ["2026-12-28"]}, 29),
                                         ({"extra": ["2026-12-26"]}, 26)])
def test_calendar(setup, changes, day):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.posted = FRIDAY - timedelta(days=1)
    row.stars = 1
    issue = detect(row, dict(DEFAULT, calendar={**WORK, **changes}))
    assert issue.started == FRIDAY
    assert issue.due == FRIDAY.replace(day=day, hour=10)
    assert warning_at(issue) == issue.due - timedelta(minutes=24)
    assert phase(issue, issue.due)[0] == "到期升级"
    assert phase(issue, issue.due + timedelta(hours=4))[0] == "超时提醒 1"


@pytest.mark.parametrize("stars,text,hours", [(5, "urgent", 1), (1, "", 2), (2, "", 4),
                                               (3, "", 8), (5, "bad", 8)])
def test_priority(setup, stars, text, hours):
    row = setup[-1]
    row.first_seen_at = FRIDAY.replace(hour=10, minute=0)
    row.posted = row.first_seen_at - timedelta(days=1)
    row.stars, row.text = stars, text
    issue = detect(row, dict(DEFAULT, negative=["bad"], severe=["urgent"]))
    assert issue.due == row.first_seen_at + timedelta(hours=hours)
    assert row.stars == stars


def test_history_and_neutral(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.imported_history = True
    row.stars = 1
    assert detect(row, DEFAULT, historical=True) is None
    row.imported_history = False
    row.stars = 3
    assert detect(row, dict(DEFAULT, stars=[1, 2])) is None


def test_calendar_snapshot(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.stars = 1
    original = detect(row, dict(DEFAULT, calendar=WORK))
    changed = dict(DEFAULT, hours=[1, 2, 3, 4])
    assert detect(row, changed).due == original.due
    row.pk = None
    row.external_id = "9999888"
    row.save()
    assert detect(row, changed).due == FRIDAY + timedelta(hours=1)


def test_calendar_boundaries():
    from apps.sales_reviews.workspace import CalendarInput
    from apps.sales_reviews.worktime import advance
    for slots in ([], [["09:00", "09:00"]], [["22:00", "03:00"], ["02:00", "07:00"]]):
        assert not CalendarInput(data=dict(WORK, slots=slots)).is_valid()
    overnight = CalendarInput(data=dict(WORK, slots=[["22:00", "03:00"]]))
    assert overnight.is_valid()
    assert advance(FRIDAY, timedelta(hours=4), overnight.validated_data) == FRIDAY.replace(
        day=26, hour=2, minute=0)


def test_neutral_drill_and_open_scope(setup):
    from apps.sales_reviews.models import ReviewPolicy
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.stars = 3
    row.first_seen_at = FRIDAY
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts={"stars": [1, 2], "good": [4, 5]})
    stats = client.get(BASE, {"view": "stats"}).data["data"]
    assert stats["low"] == stats["good"] == stats["open"] == 0
    assert len(stats["trend"]) == 30
    for metric, expected in (("neutral", 1), ("good", 0), ("low", 0)):
        assert client.get(BASE, {"view": "list", "metric": metric}).data["data"]["count"] == expected


def test_workday_escalation(setup):
    from unittest.mock import patch
    from apps.sales_reviews.alerts import scan_due
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewReply
    actor, store, row = setup[1:]
    policy = dict(DEFAULT, calendar=WORK, enabled=True, recipients=[actor.pk])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.first_seen_at = FRIDAY
    row.stars = 1
    row.save()
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=FRIDAY):
        issue = detect(row, policy)
    at = FRIDAY.replace(day=30, hour=16, minute=30)
    from apps.sales_reviews.workspace import priority
    from apps.sales_reviews.models import ProductReview
    pending = priority(ProductReview.objects.filter(pk=row.pk))
    assert not pending.filter(escalation_at__lt=at).exists()
    assert pending.filter(escalation_at=at).exists()
    assert phase(issue, at - timedelta(seconds=1))[0] == "超时提醒 5"
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=at):
        scan_due()
        scan_due()
    events = ReviewEvent.objects.filter(kind="alert").exclude(action="首次预警")
    assert list(events.values_list("action", "status")) == [("超时24小时升级", "preview")]
    assert not ReviewReply.objects.exists()


def test_date_source_and_quick_filters(setup):
    from tests.test_reviews_v3 import BASE
    client, _, _, row = setup
    row.first_seen_at = FRIDAY.replace(hour=0, minute=0)
    row.posted = row.first_seen_at - timedelta(seconds=1)
    row.text = "urgent"
    row.stars = 5
    row.images = ["https://example.invalid/photo.jpg"]
    row.save()
    detect(row, dict(DEFAULT, severe=["urgent"]))

    def count(**params):
        return client.get(BASE, dict(view="list", **params)).data["data"]["count"]

    stats = client.get(BASE, {"view": "stats", "start": "2026-12-25", "end": "2026-12-25"}).data["data"]
    assert stats["total"] == 0
    assert stats["open"] == stats["badge"] == 1
    assert count(start="2026-12-25") == 0
    assert count(start="2026-12-25", date_field="first_seen") == 1
    assert count(end="2026-12-24", date_field="first_seen") == 0
    assert count(metric="good", quick="risk", content="images") == 1
    assert count(quick="open", content="text") == 1
    assert count(content="empty") == count(metric="low") == 0


def test_weighted_spu_and_unknown_variant(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE
    client, _, store, row = setup
    tenant = store.tenant
    second = StoreMaster.objects.create(tenant=tenant, platform=store.platform, code="other", name="other",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="WEIGHT", product_name="Test")
    row.product, row.sku = "p", "small"
    row.save()
    for shop, code in [(store, "small"), (second, "large")]:
        sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=code, product_name="Test")
        PlatformProductDetail.objects.create(tenant=tenant, store=shop, platform=shop.platform,
            platform_product_id="p", platform_variant_id=code, platform_sku=code, internal_sku=sku)
    for i in range(3):
        ProductReview.objects.create(store=second, product="p", sku="large", posted=row.posted,
                                     external_id=str(i), shop="other", platform="shopee", stars=5)
    def products(group):
        return client.get(BASE, {"view": "stats", "group": group}).data["data"]["products"]["rows"]
    result = products("spu")
    assert len(result) == 1 and result[0]["avg"] == 4
    assert len(result[0]["variants"]) == 2
    assert client.get(BASE, {"view": "list", "spu": spu.pk}).data["data"]["count"] == 4
    assert len(products("sku")) == 2
    ProductReview.objects.create(store=second, product="p", sku="", posted=row.posted,
                                 external_id="unknown", shop="other", platform="shopee", stars=2)
    assert sum(x["total"] for x in products("spu")) == 5
    assert sum(x["total"] for x in products("unmapped")) == 1
    assert len(products("platform")) == 2
