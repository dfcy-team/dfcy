from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from apps.influencers.outreach_cycle_metrics import (
    ApplicationEvidence, CycleScope, SampleCapture, capture_dates, collect_product_capture,
    count_sample_creators, summarize_cycle,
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


@pytest.mark.parametrize("reported_total,complete", [(1327, True), (1328, False)])
def test_large_pending_capture_requires_all_reported_applications(reported_total, complete):
    start = datetime(2026, 12, 2, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    def fetch(product, cursor):
        offset = int(cursor or 0)
        next_offset = min(offset + 50, 1327)
        return {
            "total_count": reported_total,
            "next_page_token": str(next_offset) if next_offset < 1327 else "",
            "sample_applications": [
                {"id": str(i), "creator": {"creator_open_id": str(i)},
                 "product": {"id": product}, "status": "PENDING", "create_time": int(start.timestamp())}
                for i in range(offset, next_offset)
            ],
        }

    options = {"created_between": (start, end), "pending_only": True}
    assert not collect_product_capture(SCOPE, START, fetch, **options).complete
    result = collect_product_capture(SCOPE, START, fetch, max_pages=40, **options)
    assert result.complete is complete
    assert len(result.applications) == (1327 if complete else 0)


def test_task_window_uses_create_time_and_counts_all_statuses_without_duplicate_creators():
    start = datetime(2026, 12, 2, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    def row(i, creator, offset, status, order_id=""):
        return {"id": str(i), "creator": {"creator_open_id": creator}, "product": {"id": "product"},
                "create_time": int(start.timestamp()) + offset, "status": status, "order_id": order_id}

    records = [
        row(1, "too-early", 0, "COMPLETED"),
        row(2, "a", 1, "PENDING", "0"),
        row(3, "a", 2, "COMPLETED"),
        row(4, "b", 3, "REJECT_CANCELLED"),
        row(5, "c", 4, "WITHDRAW_CANCELLED"),
        row(6, "d", 5, "PENDING", "586123456789012345"),
        row(7, "e", 86400, "AWAITING_SHIPMENT"),
        row(8, "too-late", 86401, "COMPLETED"),
    ]
    fetch = lambda *_: {"total_count": len(records), "sample_applications": records}
    result = collect_product_capture(SCOPE, START, fetch, created_between=(start, end))
    assert [row.application_id for row in result.applications] == ["2", "3", "4", "5", "6", "7"]
    assert count_sample_creators(result) == (5, 2, 1)
    records[0].pop("create_time")
    with pytest.raises(ValueError, match="create_time"):
        collect_product_capture(SCOPE, START, fetch, created_between=(start, end))


def test_task_window_reports_no_partial_counts():
    start = datetime(2026, 12, 2, tzinfo=timezone.utc)
    row = {"id": "a", "creator": {"creator_open_id": "person"}, "product": {"id": "product"},
           "create_time": int(start.timestamp()) + 1, "status": "PENDING"}
    result = collect_product_capture(
        SCOPE, START, lambda *_: {"total_count": 2, "sample_applications": [row], "next_page_token": "more"},
        max_pages=1, created_between=(start, start + timedelta(days=1)),
    )
    assert not result.complete and not result.applications
    with pytest.raises(ValueError, match="Incomplete"):
        count_sample_creators(result)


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
