from datetime import date, timedelta
from decimal import Decimal

import pytest

from apps.influencers.outreach_cycle_metrics import (
    ApplicationEvidence, CycleScope, SampleCapture, capture_dates, collect_product_capture, summarize_cycle,
)


START = date(2026, 10, 11)
SCOPE = CycleScope(1, 2, 3, "product")


def capture(day, *rows, complete=True):
    return SampleCapture(SCOPE, START + timedelta(days=day), complete, rows)


@pytest.mark.parametrize("duration,days", [(0, [0]), (6, [6]), (7, [7]), (13, [7, 13]),
                                            (14, [7, 14]), (20, [7, 14, 20]), (36, [7, 14, 21, 28, 35, 36])])
def test_weekly_and_completion_capture_dates(duration, days):
    end = START + timedelta(days=duration)
    assert capture_dates(START, end, through=end) == tuple(START + timedelta(days=day) for day in days)


def test_deduplicates_repeated_creators_and_keeps_open_applications():
    old = ApplicationEvidence("old", "creator-a", True)
    pending = ApplicationEvidence("a", "creator-a", False)
    later = ApplicationEvidence("a", "creator-a", True)
    repeat = ApplicationEvidence("b", "creator-a", False)
    organic = ApplicationEvidence("c", "creator-organic", False)
    taken = [capture(7, old, pending), capture(10, later, repeat, organic)]
    result = summarize_cycle(scope=SCOPE, started_on=START, baseline=capture(0, old), captures=taken,
                             required_dates=[row.business_date for row in taken],
                             invited_creators={"creator-a", "creator-b", "creator-c"})
    assert (result["invited"], result["applications"], result["approved"]) == (3, 2, 1)
    assert result["creator_response_rate"] == Decimal("66.67")
    assert result["sample_approval_rate"] == Decimal("50.00")
    assert result["outreach_conversion_rate"] == Decimal("33.33")


def test_missing_history_and_ambiguous_approval_are_not_zero():
    taken = capture(7, ApplicationEvidence("a", "creator-a", None))
    base = dict(scope=SCOPE, started_on=START, required_dates=[taken.business_date], invited_creators={"creator-a"})
    assert summarize_cycle(**base, baseline=None, captures=[taken])["applications"] is None
    assert summarize_cycle(**base, baseline=capture(6), captures=[taken])["applications"] is None
    assert summarize_cycle(**base, baseline=capture(0), captures=[])["missing_capture_dates"] == (taken.business_date,)
    result = summarize_cycle(**base, baseline=capture(0), captures=[taken])
    assert result["applications"] == 1 and result["approved"] is None


def test_no_capture_from_another_store_is_accepted():
    foreign = SampleCapture(CycleScope(1, 2, 4, "product"), START, True, ())
    with pytest.raises(ValueError, match="same task, store"):
        summarize_cycle(scope=SCOPE, started_on=START, baseline=foreign, captures=[], required_dates=[], invited_creators=None)


def test_product_capture_follows_cursor_and_preserves_unclear_approval():
    def row(application_id, status):
        return {"id": application_id, "status": status, "creator": {"creator_open_id": "a"},
                "product": {"id": "product"}}

    pages = {"": {"total_count": 2, "sample_applications": [row("1", "OPS_CANCELLED")], "next_page_token": "next"},
             "next": {"sample_applications": [row("2", "SHIPPED")], "next_page_token": ""}}

    def fetch(product, cursor):
        assert product == "product"
        return pages[cursor]

    result = collect_product_capture(SCOPE, START, fetch)
    assert result.complete
    assert [r.approved for r in result.applications] == [None, True]
    assert not collect_product_capture(SCOPE, START, fetch, max_pages=1).complete


def test_empty_listing_without_explicit_total_is_incomplete():
    result = collect_product_capture(SCOPE, START, lambda *_: {"sample_applications": []})
    assert not result.complete


@pytest.mark.parametrize("payload", [
    None,
    {"total_count": 0, "sample_applications": [], "next_page_token": {}},
    {"total_count": 1, "sample_applications": [None]},
    {"total_count": 1, "sample_applications": [{"product": [], "creator": {}}]},
    {"total_count": 1, "sample_applications": [{
        "id": "a", "product": {"id": "product"}, "creator": {"creator_open_id": "c"}, "status": [],
    }]},
])
def test_malformed_sample_payload_is_rejected_cleanly(payload):
    with pytest.raises(ValueError, match="Invalid sample application"):
        collect_product_capture(SCOPE, START, lambda *_: payload)
