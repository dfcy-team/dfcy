"""Read-model rules for collecting TikTok outreach funnel evidence."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class CycleScope:
    tenant_id: int
    task_id: int
    store_id: int
    product_id: str


@dataclass(frozen=True)
class ApplicationEvidence:
    application_id: str
    creator_open_id: str
    approved: bool | None


@dataclass(frozen=True)
class SampleCapture:
    scope: CycleScope
    business_date: date
    complete: bool
    applications: tuple[ApplicationEvidence, ...]


def collect_product_capture(scope, business_date, fetch_page, *, max_pages=20, created_between=None, pending_only=False):
    """Read a bounded, complete product listing; never interpret an unknown total as zero."""
    token = ""
    cursors = set()
    rows = {}
    pending = set()
    in_window = set()
    totals = set()
    if created_between is not None:
        start, end = created_between
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise ValueError("Invalid application time window")
        start, end = start.timestamp(), end.timestamp()
    passed = {"AWAITING_SHIPMENT", "SHIPPED", "CONTENT_PENDING", "COMPLETED",
              "SELLER_NOT_SHIP_CANCELLED", "UNFULFILL_CANCELLED"}
    not_passed = {"PENDING", "REJECT_CANCELLED", "WITHDRAW_CANCELLED"}
    for _ in range(max_pages):
        data = fetch_page(scope.product_id, token)
        if not isinstance(data, dict):
            raise ValueError("Invalid sample application response")
        total = data.get("total_count")
        if type(total) is int and total >= 0:
            totals.add(total)
        items = data.get("sample_applications")
        token = data.get("next_page_token")
        if token is None:
            token = ""
        if not isinstance(token, str):
            raise ValueError("Invalid sample application cursor")
        if not isinstance(items, list):
            break
        for row in items:
            if (not isinstance(row, dict) or not isinstance(row.get("product"), dict)
                    or not isinstance(row.get("creator"), dict)):
                raise ValueError("Invalid sample application row")
            product = row["product"].get("id")
            creator = row["creator"].get("creator_open_id")
            key = row.get("id")
            if (product != scope.product_id or not isinstance(key, str) or not key
                    or not isinstance(creator, str) or not creator or key in rows):
                raise ValueError("Unexpected product or unresolved application identity")
            status = row.get("status")
            if status is not None and not isinstance(status, str):
                raise ValueError("Invalid sample application status")
            if pending_only and not status:
                raise ValueError("Missing sample application status")
            if status == "PENDING":
                pending.add(key)
            order_id = row.get("order_id")
            has_order = (isinstance(order_id, str) and order_id.isascii()
                         and order_id.isdecimal() and bool(order_id.lstrip("0")))
            if status in passed:
                approved = True
            elif status in not_passed:
                approved = None if has_order else False
            else:
                approved = True if has_order else None
            rows[key] = ApplicationEvidence(key, creator, approved)
            if created_between is not None and (not pending_only or key in pending):
                created = row.get("create_time")
                if type(created) is not int or not 946684800 <= created < 4102444800:
                    raise ValueError("Missing or invalid sample application create_time")
                if (start <= created if pending_only else start < created) and created <= end:
                    in_window.add(key)
        if not token:
            complete = totals == {len(rows)}
            if pending_only:
                keys = pending if created_between is None else pending & in_window
                return SampleCapture(scope, business_date, complete,
                                     tuple(row for key, row in rows.items() if complete and key in keys))
            if created_between is not None:
                return SampleCapture(scope, business_date, complete,
                                     tuple(row for key, row in rows.items() if complete and key in in_window))
            return SampleCapture(scope, business_date, complete, tuple(rows.values()))
        if token in cursors:
            break
        cursors.add(token)
    return SampleCapture(scope, business_date, False, tuple(rows.values()) if created_between is None and not pending_only else ())


def count_sample_creators(capture):
    if not capture.complete:
        raise ValueError("Incomplete product capture")
    creators = {row.creator_open_id for row in capture.applications}
    approved = {row.creator_open_id for row in capture.applications if row.approved is True}
    unresolved = {row.creator_open_id for row in capture.applications if row.approved is None} - approved
    return len(creators), len(approved), len(unresolved)


def capture_dates(start: date, end: date | None, *, through: date) -> tuple[date, ...]:
    """Use local calendar dates. Completion supersedes a weekly capture that day."""
    if end is not None and end < start:
        raise ValueError("Task completion is earlier than its start")
    stop = min(end, through) if end is not None else through
    point = start + timedelta(days=7)
    dates = []
    while point <= stop:
        dates.append(point)
        point += timedelta(days=7)
    if end is not None and end <= through and (not dates or dates[-1] != end):
        dates.append(end)
    return tuple(dates)


def _percent(numerator, denominator):
    if numerator is None or not denominator:
        return None
    return (Decimal(numerator) * 100 / denominator).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def summarize_cycle(*, scope, started_on, baseline, captures, required_dates, invited_creators):
    """Combine complete product snapshots without counting pre-cycle applications."""
    if baseline is not None and baseline.scope != scope:
        raise ValueError("Baseline must belong to the same task, store, and product")
    by_date = {}
    for capture in captures:
        if capture.scope != scope or capture.business_date in by_date:
            raise ValueError("Unexpected or duplicate task capture")
        by_date[capture.business_date] = capture
    missing = tuple(day for day in required_dates if day not in by_date or not by_date[day].complete)
    invited = len(set(invited_creators)) if invited_creators is not None else None
    if invited_creators is not None and '' in invited_creators:
        raise ValueError("Missing invited creator identity")
    applications = approved = None
    baseline_complete = bool(baseline is not None and baseline.complete and baseline.business_date == started_on)
    if baseline_complete and required_dates and not missing:
        baseline_ids = {row.application_id for row in baseline.applications}
        if '' in baseline_ids:
            raise ValueError("Missing baseline application ID")
        seen = {}
        approvals = set()
        uncertain = set()
        for day in required_dates:
            for row in by_date[day].applications:
                if not row.application_id or not row.creator_open_id:
                    raise ValueError("Missing sample application identity")
                if row.application_id in baseline_ids:
                    continue
                previous = seen.setdefault(row.application_id, row.creator_open_id)
                if previous != row.creator_open_id:
                    raise ValueError("Sample application changed creator identity")
                if row.approved is True:
                    approvals.add(row.creator_open_id)
                elif row.approved is None:
                    uncertain.add(row.creator_open_id)
        applications = len(set(seen.values()))
        if not uncertain - approvals:
            approved = len(approvals)
    return {
        "invited": invited,
        "applications": applications,
        "approved": approved,
        "missing_capture_dates": missing,
        "baseline_complete": baseline_complete,
        "creator_response_rate": _percent(applications, invited),
        "sample_approval_rate": _percent(approved, applications),
        "outreach_conversion_rate": _percent(approved, invited),
    }
