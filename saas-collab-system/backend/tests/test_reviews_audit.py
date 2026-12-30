from datetime import timedelta
from unittest.mock import patch

import pytest

from apps.sales_reviews.alerts import DEFAULT, detect
from apps.sales_reviews.models import ProductReview, ReviewReply
from tests.test_reviews_v3 import BASE, setup  # noqa: F401
from tests.test_reviews_v4 import FRIDAY, WORK

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("holidays, minutes", [([], 120), (["2026-12-28"], 30)])
def test_report_counts_work_minutes_from_cycle_calendar(setup, holidays, minutes):
    client, actor, _, row = setup
    row.first_seen_at = FRIDAY
    issue = detect(row, dict(DEFAULT, enabled=True, owner=actor.pk, auto_assign=True,
                             calendar=dict(WORK, holidays=holidays)))
    issue.state = "resolved"
    issue.resolved = FRIDAY.replace(day=28, hour=10, minute=30)
    issue.save()
    with patch("apps.sales_reviews.workspace.timezone.now", return_value=FRIDAY.replace(day=29)):
        result = client.get(BASE, {"view": "report"}).data["data"]
    assert result["owners"][0]["minutes"] == minutes


def test_reply_breakdown_and_filtered_ids(setup):
    client, actor, store, first = setup
    def add(key, replied):
        return ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=key,
                                            posted=first.posted, stars=2, replied=replied)
    answered = add("sent", True)
    unknown = add("unknown", None)
    blocked = add("blocked", False)
    ReviewReply.objects.create(review=blocked, operator=actor, status="rejected", content="test")
    def read(**extra):
        return client.get(BASE, dict(view="list", quick_counts="1", **extra)).data["data"]
    assert read()["reply_counts"] == dict(sent=1, open=1, restricted=1, unknown=1, denominator=2)
    for key, item in [("sent", answered), ("open", first), ("restricted", blocked), ("unknown", unknown)]:
        assert [r["id"] for r in read(state=key)["rows"]] == [item.pk]
    assert read(state="sent")["reply_counts"] == read()["reply_counts"]
    assert read(stars=5)["reply_counts"]["denominator"] == 0


def test_next_reply_skips_two_pages_and_stays_in_order(setup):
    client, _, store, first = setup
    for index in range(1, 66):
        last = ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=str(1000+index),
            posted=first.posted+timedelta(seconds=index), stars=1, replied=None if index<65 else False)
    def read(pk):
        return client.get(BASE, dict(view="list", sort="posted", next_reply=pk)).data["data"]
    assert read(first.pk) == {"id": last.pk, "page": 3}
    assert read(last.pk) == {"id": None, "page": None}
